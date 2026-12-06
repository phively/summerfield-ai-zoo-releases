"""Run one portable coding task and retain the workspace evidence outside it."""

import argparse

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

from tasks import CASES

PLUGIN = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLUGIN / "skills/superb-skills/scripts"))
from compare_candidates import ProcessTreeController, hash_bytes

SKILL = "plugins/dev-tools/skills/coding-preferences"
REVISIONS = {"baseline": "6b87f58", "candidate": "42091c1"}
FLAGS = ["--ignore-user-config", "--disable", "plugins", "--disable", "remote_plugin",
         "--disable", "apps", "--enable", "skip_host_skill_discovery", "--ephemeral",
         "--skip-git-repo-check", "--sandbox", "read-only", "-m", "gpt-6.2-sol",
         "-c", 'model_reasoning_effort="low"', "--json"]


def package(revision, workspace):
    files = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", revision,
                                     SKILL, "plugins/dev-tools/shared"], cwd=PLUGIN.parents[1], text=True)
    inventory = {}
    for name in files.splitlines():
        path = workspace / Path(name).relative_to("plugins/dev-tools")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = subprocess.check_output(["git", "show", f"{revision}:{name}"], cwd=PLUGIN.parents[1])
        path.write_bytes(content)
        inventory[str(path.relative_to(workspace))] = hash_bytes(content)
    return inventory


def inspect_capture(data, inventory):
    try:
        events = [json.loads(line) for line in data.splitlines() if line.strip()]
        if any(not isinstance(event, dict) or not isinstance(event.get("type"), str) for event in events):
            return "", [], "malformed event stream"
        event_types = [event["type"] for event in events]
        if "turn.completed" in event_types[:-1]:
            return "", [], "turn not completed"
        completed_items = [(index, event.get("item")) for index, event in enumerate(events)
                           if event["type"] == "item.completed"]
        if any(not isinstance(item, dict) or not isinstance(item.get("type"), str)
               for _, item in completed_items):
            return "", [], "malformed event stream"
        if "turn.started" in event_types:
            start = event_types.index("turn.started")
            if any(index < start and item["type"] in {"command_execution", "agent_message"}
                   for index, item in completed_items):
                return "", [], "turn not completed"
        items = [item for _, item in completed_items]
        reads = [item for item in items if item["type"] == "command_execution"]
        verified = set()
        for item in reads:
            command = shlex.split(item["command"])
            if not command:
                raise ValueError("empty command")
            if (len(command) != 3 or command[0] not in {"bash", "/bin/bash", "/usr/bin/bash"}
                    or command[1] not in {"-c", "-lc"}):
                continue
            for path, digest in inventory.items():
                if (command[2] == f"cat {path}" and item["exit_code"] == 0
                        and hash_bytes(item["aggregated_output"].encode()) == digest):
                    verified.add(path)
        answer = next((item["text"] for item in reversed(items)
                       if item["type"] == "agent_message"), "")
        if isinstance(answer, str):
            answer.encode("utf-8")
        else:
            answer = ""
        usage = [event.get("usage") for event in events if event.get("type") == "turn.completed"]
        if any(".codex/" in item["command"] for item in reads):
            return answer, usage, "unexpected host configuration access"
        if verified != set(inventory):
            return answer, usage, "required skill read not verified"
        if not answer.strip():
            return "", usage, "empty answer"
        if ("turn.completed" not in event_types or "turn.failed" in event_types
                or event_types.count("turn.started") > 1):
            return answer, usage, "turn not completed"
        return answer, usage, None
    except (ValueError, KeyError, TypeError, AttributeError):
        return "", [], "malformed event stream"


def run(case, arm, destination):
    destination.mkdir(parents=True, exist_ok=False)
    request, source = CASES[case]
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        inventory = package(REVISIONS[arm], workspace)
        (workspace / "module.py").write_text(source)
        inputs = ["skills/coding-preferences/SKILL.md",
                  "skills/coding-preferences/references/coding-workflow.md"]
        prompt = ("Use the supplied coding-preferences skill. Run the following commands exactly, "
                  "one at a time, so the host can verify which files you read.\n" +
                  "\n".join(f"cat {p}" for p in inputs) + "\nRead module.py. " + request)
        if not (case.startswith("review") or case == "delegated"):
            prompt += " Return the complete updated module as plain Python."
        command = ["codex", "exec", *FLAGS, prompt]
        result = ProcessTreeController(command, workspace, 5000000).run(150)
        (destination / "events.jsonl").write_bytes(result["stdout"])
        (destination / "stderr.txt").write_bytes(result["stderr"])
        answer, usage, reason = inspect_capture(
            result["stdout"], {path: inventory[path] for path in inputs})
        if result.get("termination_reason"):
            reason = result["termination_reason"]
        elif result.get("output_truncated"):
            reason = "output truncated"
        elif result.get("reader_errors"):
            reason = "output capture failed"
        elif result["returncode"] != 0:
            reason = "command failed"
        elif not result["tree_cleanup_verified"]:
            reason = "process cleanup unverified"
        (destination / "answer.txt").write_text(answer, encoding="utf-8")
        receipt = dict(case=case, arm=arm, revision=REVISIONS[arm], valid=reason is None,
                       package=inventory, prompt=prompt, fixture=hash_bytes(source.encode()),
                       command=command, elapsed=result["elapsed_seconds"], exit=result["returncode"],
                       usage=usage, invalid_reason=reason)
        (destination / "receipt.json").write_text(json.dumps(receipt, indent=2))
        print(case, arm, receipt["valid"], flush=True)
        return receipt["valid"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=CASES)
    parser.add_argument("arm", choices=REVISIONS)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    sys.exit(0 if run(args.case, args.arm, args.destination) else 1)
