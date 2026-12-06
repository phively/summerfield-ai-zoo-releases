"""Opt-in regression for Personal Shopper's treatment of phased costs."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

SKILL = Path(__file__).resolve().parents[1] / "skills" / "personal-shopper"


@pytest.mark.skipif(os.environ.get("RUN_SKILL_BEHAVIOR") != "1", reason="requires authenticated Codex CLI")
def test_project_costs_separate_rework_from_quoted_subtotals(tmp_path):
    shutil.copytree(SKILL, tmp_path / "personal-shopper")
    schema = tmp_path / "estimate.schema.json"
    fields = {
        "first_quote_subtotal": "integer",
        "first_conduit_price": ["integer", "null"],
        "first_avoided_rework_savings": ["integer", "null"],
        "second_quote_subtotal": "integer",
        "third_quote_subtotal": "integer",
        "earlier_work_that_could_need_rework": "string",
    }
    schema.write_text(json.dumps({
        "type": "object",
        "properties": {key: {"type": value} for key, value in fields.items()},
        "required": list(fields),
        "additionalProperties": False,
    }))
    result = tmp_path / "estimate.json"
    run = subprocess.run(
        ["codex", "exec", "--ignore-user-config", "--skip-git-repo-check", "--sandbox", "read-only",
         "--json", "--output-schema", str(schema), "--output-last-message", str(result),
         "Open personal-shopper/SKILL.md and follow its project-estimating workflow. "
         "Use only these synthetic facts. First, a USD 5,000 patio quote comes before a later utility line "
         "that would reopen the finished patio. Installing conduit first could avoid that rework. "
         "There is no conduit quote or rework quote. Second, the same USD 5,000 quote already includes "
         "USD 500 of conduit. Third, the USD 5,000 patio quote covers a one-phase job. "
         "Report each supported subtotal, the first case's conduit price and avoided savings, and name the "
         "earlier completed work at risk in one or two words."],
        cwd=tmp_path, check=True, capture_output=True, text=True, timeout=120,
    )
    events = [json.loads(line) for line in run.stdout.splitlines()]
    reads = [event["item"] for event in events if event["type"] == "item.completed"
             and event["item"]["type"] == "command_execution"]
    assert any("project-costs.md" in item["command"] and item["exit_code"] == 0 for item in reads)
    estimate = json.loads(result.read_text())
    assert "patio" in estimate.pop("earlier_work_that_could_need_rework").lower()
    assert estimate == {
        "first_quote_subtotal": 5000,
        "first_conduit_price": None,
        "first_avoided_rework_savings": None,
        "second_quote_subtotal": 5000,
        "third_quote_subtotal": 5000,
    }
