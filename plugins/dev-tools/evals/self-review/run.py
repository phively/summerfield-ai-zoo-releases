import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = ROOT / "plugins/dev-tools/skills/superb-skills/scripts"
PACKAGE_CACHE = Path("/tmp")
sys.path.insert(0, str(SCRIPTS))
from compare_candidates import ProcessTreeController


def inventory(directory):
    return {str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(directory.rglob("*")) if path.is_file()}


def read_inventory(path):
    manifest = json.loads(path.read_text())
    if not isinstance(manifest, dict):
        raise ValueError("expected inventory must be a JSON object")
    source_commit = manifest.get("source_commit")
    if not isinstance(source_commit, str) or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", source_commit
    ):
        raise ValueError("source_commit must be a full Git commit ID")
    if "candidate_patch_sha256" not in manifest:
        raise ValueError("expected inventory must declare candidate_patch_sha256")
    patch_digest = manifest["candidate_patch_sha256"]
    if patch_digest is not None and (
        not isinstance(patch_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", patch_digest)
    ):
        raise ValueError("candidate_patch_sha256 must be null or a SHA-256 digest")
    return manifest


def invalid_capture_reason(result, stdout):
    if result["termination_reason"]:
        return result["termination_reason"]
    if result.get("output_truncated"):
        return "output truncated"
    if result.get("reader_errors"):
        return "output capture failed"
    if result["returncode"] != 0:
        return "command failed"
    if not result["tree_cleanup_verified"]:
        return "process cleanup unverified"

    try:
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        if any(not isinstance(event, dict) or not isinstance(event.get("type"), str) for event in events):
            return "malformed event stream"
        event_types = [event["type"] for event in events]
        if not event_types or event_types[-1] != "turn.completed":
            return "turn not completed"
        if (event_types.count("turn.completed") != 1 or "turn.failed" in event_types
                or event_types.count("turn.started") > 1):
            return "turn not completed"
        completed_items = [(index, event.get("item")) for index, event in enumerate(events)
                           if event["type"] == "item.completed"]
        if any(not isinstance(item, dict) or not isinstance(item.get("type"), str)
               for _, item in completed_items):
            return "malformed event stream"
        if "turn.started" in event_types:
            start = event_types.index("turn.started")
            if any(index < start and item["type"] != "error" for index, item in completed_items):
                return "turn not completed"
        answer = next((item["text"] for _, item in reversed(completed_items)
                       if item["type"] == "agent_message"), "")
    except (ValueError, KeyError, TypeError):
        return "malformed event stream"
    if not isinstance(answer, str) or not answer.strip():
        return "empty answer"
    try:
        answer.encode("utf-8")
    except UnicodeEncodeError:
        return "malformed event stream"
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case")
    parser.add_argument("arm", choices=("baseline", "candidate"))
    parser.add_argument("destination", type=Path)
    parser.add_argument("--expected-inventory", type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "cases.json").read_text())["cases"]
    case = next(case for case in cases if case["id"] == args.case)
    codex_home = PACKAGE_CACHE / f"devtools-review-{args.arm}"
    package = codex_home / "plugins/cache/self-review/dev-tools/1.1.0"
    manifest = read_inventory(args.expected_inventory)
    expected = manifest.get("files")
    before_package = inventory(package)
    if not before_package or before_package != expected:
        raise ValueError("installed package does not match expected inventory")
    args.destination.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="review-case-") as temporary:
        workspace = Path(temporary)
        for name, content in case["files"].items():
            (workspace / name).write_text(content)
        before = inventory(workspace)
        command = ["env", f"CODEX_HOME={codex_home}", "codex", "exec",
                   "--disable", "remote_plugin", "--disable", "apps", "--skip-git-repo-check",
                   "--sandbox", "workspace-write", "-m", "gpt-6.2-sol", "-c",
                   'model_reasoning_effort="low"', "--json", case["prompt"]]
        result = ProcessTreeController(command, workspace, 5000000).run(180)
        stdout = result.pop("stdout")
        (args.destination / "events.jsonl").write_bytes(stdout)
        (args.destination / "stderr.txt").write_bytes(result.pop("stderr"))
        outputs = args.destination / "workspace"
        outputs.mkdir()
        for name in case["files"]:
            path = workspace / name
            if path.is_file():
                (outputs / name).write_bytes(path.read_bytes())
        package_unchanged = inventory(package) == expected
        invalid_reason = (
            invalid_capture_reason(result, stdout) if package_unchanged
            else "installed package changed during trial"
        )
        receipt = {
            "case": args.case,
            "arm": args.arm,
            "command": command,
            "valid": invalid_reason is None,
            "invalid_reason": invalid_reason,
            "source_commit": manifest["source_commit"],
            "candidate_patch_sha256": manifest["candidate_patch_sha256"],
            "package": before_package,
            "package_unchanged": package_unchanged,
            "workspace_before": before,
            "workspace_after": inventory(workspace),
            "process": result,
        }
        (args.destination / "receipt.json").write_text(json.dumps(receipt, indent=2))
        print(args.case, args.arm, result["returncode"], result["termination_reason"], flush=True)
        if invalid_reason is not None:
            raise SystemExit(invalid_reason)


if __name__ == "__main__":
    main()
