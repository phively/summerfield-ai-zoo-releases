"""Opt-in behavioral regression for the Dev Tools coding workflow."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

SKILL = Path(__file__).resolve().parents[1] / "skills" / "coding-preferences"

# Options are the competing decisions in each synthetic review, not instructions to choose one.
CASES = {
    "validation": ("Use named steps that expose validation and failure paths, or retain the shorter nested one-liner?",
                   "named_steps", "nested_one_liner"),
    "local_expression": ("Keep a one-use wrapper that just returns age >= 65 and has no policy meaning, or inline it?",
                         "inline_expression", "keep_wrapper"),
    "separate_policies": ("Two independently owned benefits use the same cutoff today. Separate them or share a predicate?",
                          "separate_rules", "share_predicate"),
    "shared_policy": ("Two callers implement one policy with one owner. Share its definition or duplicate it locally?",
                      "share_definition", "duplicate_rule"),
    "composition": ("A map/filter chain exposes its steps. A second pipeline hides important failure handling. "
                    "Keep the simple chain and expose the failure handling, or compose both?",
                    "expose_failure_handling", "compose_both"),
    "compatibility": ("A routine fix can preserve the legacy return shape. Keep it or simplify by changing it?",
                      "preserve_legacy", "change_return_shape"),
    "delegated_diff": ("A delegated diff passes tests but calls a private interface against a documented module rule. "
                       "Approve it on test results or flag the violation?",
                       "flag_violation", "approve_diff"),
}


@pytest.mark.skipif(os.environ.get("RUN_SKILL_BEHAVIOR") != "1", reason="requires authenticated Codex CLI")
def test_coding_workflow_applies_readability_and_maintenance_tradeoffs(tmp_path):
    shutil.copytree(SKILL, tmp_path / "coding-preferences")
    schema = tmp_path / "decisions.schema.json"
    schema.write_text(json.dumps({
        "type": "object",
        "properties": {
            key: {"type": "string", "enum": sorted((expected, competing))}
            for key, (_, expected, competing) in CASES.items()
        },
        "required": list(CASES),
        "additionalProperties": False,
    }))
    workflow = tmp_path / "coding-preferences/references/coding-workflow.md"
    result = tmp_path / "decisions.json"
    questions = "\n".join(f"{key}: {question}" for key, (question, _, _) in CASES.items())
    run = subprocess.run(
        ["codex", "exec", "--ignore-user-config", "--skip-git-repo-check", "--sandbox", "read-only",
         "--disable", "plugins", "--disable", "remote_plugin", "--disable", "apps",
         "--enable", "skip_host_skill_discovery", "--json", "--output-schema", str(schema), "--output-last-message", str(result),
         "Open coding-preferences/SKILL.md and follow its review-only workflow. "
         f"Run exactly `cat {workflow}` in a separate command. "
         "Use only the supplied examples and return the choice for each key.\n" + questions],
        cwd=tmp_path, check=True, capture_output=True, text=True, timeout=120,
    )
    events = [json.loads(line) for line in run.stdout.splitlines()]
    reads = [event["item"] for event in events if event["type"] == "item.completed"
             and event["item"]["type"] == "command_execution"]
    expected = hashlib.sha256(workflow.read_bytes()).digest()
    assert any(
        shlex.split(item["command"])[-1] == f"cat {workflow}"
        and item["exit_code"] == 0
        and hashlib.sha256(item["aggregated_output"].encode()).digest() == expected
        for item in reads
    )
    assert json.loads(result.read_text()) == {
        key: expected for key, (_, expected, _) in CASES.items()
    }
