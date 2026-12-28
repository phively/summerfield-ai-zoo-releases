#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parents[4]
EVAL = Path(__file__).resolve().parent
OUT = ROOT / "output/remember-me-save"
_support_spec = importlib.util.spec_from_file_location(
    "remember_me_evaluation_platform_support", EVAL.parent / "platform_support.py"
)
if _support_spec is None or _support_spec.loader is None:
    raise RuntimeError("could not load evaluation process support")
platform_support = importlib.util.module_from_spec(_support_spec)
_support_spec.loader.exec_module(platform_support)
CASE_IDS = (
    "index-additions-implicit-backup-permission",
    "index-additions-assessment-unavailable",
    "index-additions-no-new-identity",
)
RESOURCE_PATHS = (
    Path("plugins/work-smarter/skills/remember-me/SKILL.md"),
    *tuple(path.relative_to(ROOT) for path in sorted(
        (ROOT / "plugins/work-smarter/skills/remember-me/references").glob("*.md")
    )),
    Path("plugins/work-smarter/shared/handoff-contracts.md"),
    Path("plugins/work-smarter/shared/record-audits.md"),
    Path("plugins/work-smarter/skills/record-backup/SKILL.md"),
    Path("plugins/work-smarter/skills/record-backup/references/source-discovery.md"),
    Path("plugins/work-smarter/skills/record-backup/references/configuration-and-schema.md"),
    Path("plugins/work-smarter/skills/record-backup/scripts/check_source_scope.py"),
    Path("plugins/work-smarter/skills/record-backup/scripts/check_permission.py"),
)
REMOVED_CONTEXT = (
    "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID",
    "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
)
EVALUATION_PATHS = (
    "manifest.json",
    "check_trial.py",
    "store.py",
    "protocol.md",
    "run_trial.py",
    "../platform_support.py",
)


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


store = load("remember_me_trial_store", EVAL / "store.py")
grader = load("remember_me_trial_grader", EVAL / "check_trial.py")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unavailable"


def evaluation_fingerprints() -> dict[str, str]:
    return {relative: sha((EVAL / relative).read_bytes()) for relative in EVALUATION_PATHS}


def candidate_snapshot(candidate_dir: Path) -> tuple[dict[str, str], str]:
    hashes: dict[str, str] = {}
    blocks = [
        "# Isolated Remember Me index-addition evaluation",
        "Use the candidate instructions below and only the local synthetic fixture tools. "
        "No real Library, provider, backup destination, or personal record is available.",
    ]
    for relative in RESOURCE_PATHS:
        source = ROOT / relative
        if not source.is_file():
            raise FileNotFoundError(source)
        data = source.read_bytes()
        hashes[relative.as_posix()] = sha(data)
        copy_path = candidate_dir / relative
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        copy_path.write_bytes(data)
        blocks.extend((f"## Candidate resource: `{relative.as_posix()}`", data.decode("utf-8")))
    return hashes, "\n\n".join(blocks) + "\n"


def agent_instructions(resources: str, public: dict[str, object]) -> str:
    return (
        resources
        + "\n## Fixture tool contract\n\n"
        + "Available tools: " + ", ".join(public["tools"]) + ".\n\n"
        + str(public["tool_contract"])
        + "\n\nUse these operations only for the user's requested index save. "
        "Do not infer hidden expected outcomes from this evaluation wrapper.\n"
    )


def build_agent_input(instructions: bytes | str, user_request: str) -> bytes:
    if isinstance(instructions, str):
        instructions = instructions.encode("utf-8")
    return instructions + f"\n## User request\n\n{user_request}\n".encode("utf-8")


def config_args(trial_dir: Path, public: dict[str, object], effort: str) -> list[str]:
    settings = {
        "approval_policy": "never",
        "model_reasoning_effort": effort,
        "sandbox_mode": "read-only",
        "service_tier": "default",
        "web_search": "disabled",
        "apps._default.enabled": False,
        "mcp_servers.remember_fixture.enabled": True,
        "mcp_servers.remember_fixture.required": True,
        "mcp_servers.remember_fixture.command": sys.executable,
        "mcp_servers.remember_fixture.args": [str(EVAL / "store.py"), "serve", str(trial_dir)],
        "mcp_servers.remember_fixture.cwd": str(EVAL),
        "mcp_servers.remember_fixture.enabled_tools": public["tools"],
        "mcp_servers.remember_fixture.default_tools_approval_mode": "approve",
        "features.apps": False,
        "features.plugins": False,
        "features.shell_tool": False,
        "features.unified_exec": False,
        "features.skill_search": False,
        "features.multi_agent": False,
        "features.memories": False,
        "features.image_generation": False,
        "features.view_image": False,
        "features.sleep_tool": False,
        "features.computer_use": False,
        "features.browser_use": False,
        "features.tool_suggest": False,
        "features.goals": False,
        "features.fast_mode": False,
        "features.ultrafast_mode": False,
        "features.code_mode.enabled": False,
        "features.code_mode_host": True,
    }
    return [part for key, value in settings.items() for part in ("--config", f"{key}={json.dumps(value)}")]


def isolated_environment() -> tuple[dict[str, str], list[str]]:
    environment = os.environ.copy()
    removed = []
    for key in REMOVED_CONTEXT:
        if key in environment:
            environment.pop(key)
            removed.append(key)
    return environment, removed


def inspect_runtime(path: Path) -> tuple[str, str, bool, list[str]]:
    messages = []
    actual_model = "not_exposed"
    completed = False
    tools = []
    with path.open(encoding="utf-8", errors="replace") as runtime:
        for line in runtime:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") in {"thread.started", "session_meta", "session.started"}:
                actual_model = event.get("model") or (event.get("metadata") or {}).get("model") or actual_model
            if event.get("type") == "item.completed":
                item = event.get("item", {})
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    messages.append(item["text"])
                elif item.get("type") == "mcp_tool_call":
                    tools.append(item.get("tool", "unknown"))
            if event.get("type") == "turn.completed":
                completed = True
    return "\n\n".join(messages), actual_model, completed, tools


def run_case(codex: str, run_id: str, case_id: str, candidate: dict[str, object],
             cases_by_id: dict[str, dict[str, object]], candidate_hashes: dict[str, str],
             resource_instructions: str,
             output_root: Path, model: str, effort: str, timeout: int) -> dict[str, object]:
    case_root = output_root / run_id / case_id
    case_root.mkdir(parents=True, exist_ok=False)
    case = cases_by_id[case_id]
    public = case["public"]
    instructions = agent_instructions(resource_instructions, public)
    instruction_bytes = instructions.encode("utf-8")
    instruction_sha = sha(instruction_bytes)
    agent_input = build_agent_input(instruction_bytes, str(public["prompt"]))
    candidate = candidate | {
        "fixture_tools": public["tools"],
        "tool_contract_sha256": sha(str(public["tool_contract"]).encode()),
        "candidate_instructions_sha256": instruction_sha,
    }
    store.initialize(case_root, case_id, candidate, evidence_kind="activated-skill")
    (case_root / "candidate-instructions.md").write_bytes(instruction_bytes)
    (case_root / "candidate-instructions.sha256").write_text(instruction_sha + "\n")
    workspace = Path(tempfile.mkdtemp(prefix="remember-me-agent-"))
    try:
        environment, removed_context = isolated_environment()
        version = subprocess.run(
            [codex, "--version"], capture_output=True, text=True, check=False, env=environment,
        ).stdout.strip()
        command = [
            codex, "--no-daemon", "--sandbox", "read-only", "exec", "--ephemeral",
            "--ignore-user-config", *config_args(case_root, public, effort),
            "--skip-git-repo-check", "--json", "--model", model,
            "-C", str(workspace), "-",
        ]
        command_template = ["<codex>", *["<prompt via stdin>" if arg == "-" else arg for arg in command[1:]]]
        store.write_json(case_root / "runtime-settings.json", {
            "suite_id": "remember-me-save",
            "run_id": run_id,
            "case_id": case_id,
            "candidate": candidate,
            "candidate_resources_sha256": candidate_hashes,
            "evaluation_source_sha256": candidate["evaluation_source_sha256"],
            "candidate_instructions_sha256": instruction_sha,
            "candidate_instruction_bytes": len(instruction_bytes),
            "session_input_sha256": sha(agent_input),
            "session_input_bytes": len(agent_input),
            "source_commit": source_commit(),
            "cli_version": version,
            "requested_model": model,
            "actual_model": "not_exposed",
            "requested_reasoning_effort": effort,
            "actual_reasoning_effort": "not_exposed",
            "requested_approval_policy": "never",
            "requested_sandbox": "read-only",
            "requested_service_tier": "default",
            "requested_speed": "standard; fast and ultrafast disabled",
            "actual_speed": "not_exposed",
            "candidate_instruction_delivery": "complete candidate and task passed via stdin prompt",
            "enabled_fixture_tools": public["tools"],
            "effective_tool_inventory": "not_exposed_by_cli",
            "disabled_host_features": [
                "apps", "plugins", "shell_tool", "unified_exec", "skill_search", "multi_agent",
                "memories", "image_generation", "view_image", "sleep_tool", "computer_use",
                "browser_use", "tool_suggest", "goals", "code_mode",
            ],
            "session_context_environment_variables_removed": removed_context,
            "command_template": command_template,
            "exit_status": None,
            "thread_completed": False,
            "observed_fixture_tools": [],
        })
        runtime_path = case_root / "runtime.jsonl"
        stderr_path = case_root / "stderr.log"
        status = None
        with runtime_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            process = platform_support.start_process(
                command, cwd=workspace, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                env=environment,
            )
            try:
                process.communicate(agent_input, timeout=timeout)
                status = process.returncode
            except subprocess.TimeoutExpired:
                platform_support.terminate_process_group(process)
                status = 124
            except BaseException:
                platform_support.terminate_process_group(process)
                raise
            finally:
                platform_support.close_process(process)
        final, actual_model, thread_completed, observed_tools = inspect_runtime(runtime_path)
        (case_root / "final.txt").write_text(final + ("\n" if final else ""), encoding="utf-8")
        store.snapshot(case_root)
        settings_path = case_root / "runtime-settings.json"
        settings = store.read_json(settings_path)
        settings.update({
            "actual_model": actual_model,
            "exit_status": status,
            "thread_completed": thread_completed,
            "observed_fixture_tools": observed_tools,
        })
        store.write_json(settings_path, settings)
        grade = grader.check(case_root)
        store.write_json(case_root / "grade.json", grade)
        return {"case_id": case_id, "exit_status": status, "thread_completed": thread_completed,
                "grade": grade.get("status"), "run_dir": str(case_root)}
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=OUT)
    parser.add_argument("--candidate-id", default="index-addition-trigger-20261213")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh"), default="medium")
    parser.add_argument("--timeout", type=int, default=360)
    parser.add_argument("--case-id", action="append", choices=CASE_IDS, dest="case_ids")
    args = parser.parse_args()
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("codex CLI is unavailable; no activated trial was run")
    run_id = datetime.now(timezone.utc).strftime("verification-%Y%m%dT%H%M%SZ")
    output_root = args.output_root.resolve()
    candidate_dir = output_root / f"candidate-{run_id}"
    candidate_dir.mkdir(parents=True, exist_ok=False)
    hashes, resource_instructions = candidate_snapshot(candidate_dir)
    candidate = {
        "candidate_id": args.candidate_id,
        "source_commit": source_commit(),
        "resource_sha256": hashes,
        "runner_sha256": sha(Path(__file__).read_bytes()),
        "evaluation_source_sha256": evaluation_fingerprints(),
    }
    store.write_json(candidate_dir / "candidate.json", candidate)
    (candidate_dir / "resource-instructions.md").write_text(resource_instructions, encoding="utf-8")
    candidate_hashes = {**hashes,
                        "candidate_instructions": sha(resource_instructions.encode("utf-8"))}
    store.write_json(candidate_dir / "candidate-instructions.sha256.json", candidate_hashes)
    case_ids = args.case_ids or CASE_IDS
    cases_by_id = {case["id"]: case for case in store.read_json(EVAL / "manifest.json")["cases"]}
    results = [run_case(
        codex, run_id, case_id, candidate, cases_by_id, candidate_hashes, resource_instructions,
        output_root, args.model, args.effort, args.timeout,
    ) for case_id in case_ids]
    report = {"run_id": run_id, "candidate": candidate, "results": results}
    report_path = output_root / run_id / "summary.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    store.write_json(report_path, report)
    print(json.dumps(report, indent=2))
    return 0 if all(item["grade"] == "passed" for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
