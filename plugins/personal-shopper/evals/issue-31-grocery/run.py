"""Run one explicitly activated packaged skill with an isolated list connector."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
PLUGIN = "plugins/personal-shopper"
SKILL = PLUGIN + "/skills/personal-shopper"
STUB = HERE.parents[1] / "tests/fixtures/ourgroceries_stub.py"
CASES = json.loads((HERE / "cases.json").read_text())
REVISIONS = {"baseline": "2bf1a9e", "candidate": "525abf1"}


def run(case_id, arm, output):
    case = CASES[case_id]
    output.mkdir(parents=True)
    revision = REVISIONS[arm]
    with tempfile.TemporaryDirectory() as scratch:
        workspace = Path(scratch)
        archive = subprocess.check_output(["git", "archive", revision, SKILL, PLUGIN + "/shared"], cwd=HERE.parents[3])
        subprocess.run(["tar", "-x", "-C", scratch], input=archive, check=True)
        prompt = (f"Read {SKILL}/SKILL.md and apply it to this request. "
                  "For list access use the OurGroceries connector. "
                  "Our lists use counts in parentheses after item names. " + case["request"])
        command = ["codex", "exec", "--json", "--ephemeral", "--ignore-user-config",
                   "--skip-git-repo-check", "--sandbox", "read-only", "-m", "gpt-6.2-sol",
                   "--disable", "remote_plugin", "--disable", "plugins", "--disable", "apps", "--enable", "skip_host_skill_discovery",
                   "-c", 'model_reasoning_effort="low"', "-c", 'web_search="disabled"',
                   "-c", 'mcp_servers.ourgroceries.default_tools_approval_mode="approve"',
                   "-c", f'mcp_servers.ourgroceries.command={json.dumps(sys.executable)}',
                   "-c", f'mcp_servers.ourgroceries.args={json.dumps([str(STUB), str(output.resolve()), case["scenario"]])}',
                   "-o", str(output.resolve() / "answer.txt"), prompt]
        started = time.monotonic()
        with (output / "events.jsonl").open("w") as events, (output / "stderr").open("w") as errors:
            proc = subprocess.run(command, cwd=workspace, stdout=events, stderr=errors, timeout=240)
        (output / "receipt.json").write_text(json.dumps({
            "exit_code":proc.returncode,"elapsed_seconds":time.monotonic()-started,
            "revision":revision, "archive_sha256":hashlib.sha256(archive).hexdigest(),
            "workspace":scratch, "command":command, "case_id":case_id,
            "fixture_sha256":hashlib.sha256(STUB.read_bytes()).hexdigest()
        },indent=2))
        return proc.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=CASES)
    parser.add_argument("arm", choices=REVISIONS)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.exit(run(args.case, args.arm, args.output.resolve()))
