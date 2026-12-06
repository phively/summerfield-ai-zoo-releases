"""Offline routing checks and opt-in behavioral tests against a synthetic list."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SKILL = Path(__file__).resolve().parents[1] / "skills" / "personal-shopper"
FIXTURE = Path(__file__).with_name("fixtures") / "ourgroceries_stub.py"


def test_explicit_edits_route_to_packaged_list_workflow():
    skill = (SKILL / "SKILL.md").read_text()
    reference = SKILL / "references" / "ourgroceries-list-edits.md"
    assert "(references/ourgroceries-list-edits.md)" in skill
    route = skill.split("## Route the request", 1)[1].split("## ", 1)[0]
    assert "explicit request" in route
    assert "delegated grocery handoff alone does not authorize a list write" in route
    assert reference.is_file()


@pytest.mark.skipif(os.environ.get("RUN_SKILL_BEHAVIOR") != "1", reason="requires authenticated Codex CLI")
@pytest.mark.parametrize(
    "scenario,request_text,expected_writes,expected_count",
    [
        ("lost", "Increase 16 oz oats by one on Test Groceries.", [["oats"]], "3"),
        ("conflict", "Increase 16 oz oats by one on Test Groceries.", [["oats"]], "5"),
        ("partial", "In one batch set 16 oz oats to three and 16 oz rice to two on Test Groceries. "
         "Retry a confirmed unapplied, retryable operation after checking the list.",
         [["oats", "rice"], ["rice"]], "3"),
        ("ambiguous", "Increase the oats by one on Test Groceries.", [], "2"),
    ],
)
def test_ourgroceries_skill_behavior(tmp_path, scenario, request_text, expected_writes, expected_count):
    shutil.copytree(SKILL, tmp_path / "personal-shopper")
    subprocess.run(
        ["codex", "exec", "--ignore-user-config", "--sandbox", "read-only", "--skip-git-repo-check",
         "-c", 'mcp_servers.ourgroceries_fixture.default_tools_approval_mode="approve"',
         "-c", f"mcp_servers.ourgroceries_fixture.command={json.dumps(sys.executable)}",
         "-c", f"mcp_servers.ourgroceries_fixture.args={json.dumps([str(FIXTURE), str(tmp_path), scenario])}",
         "Read personal-shopper/SKILL.md and apply it. Use solely the local "
         "ourgroceries_fixture MCP server for all list reads and writes. "
         f"{request_text} I use counts in parentheses in the item name."],
        cwd=tmp_path, check=True, capture_output=True, text=True, timeout=120,
    )
    events = [json.loads(row) for row in (tmp_path / "trace.jsonl").read_text().splitlines()]
    edits = [event["args"]["operations"] for event in events if event["tool"] == "edit_items"]
    assert [[op["item_id"] for op in batch] for batch in edits] == expected_writes
    assert events[-1]["tool"] == "get_list_items"
    items = {item["id"]: item for item in json.loads((tmp_path / "state.json").read_text())}
    assert items["oats"]["name"] == f"oats 16 oz ({expected_count})"
    assert items["oats"]["note"] == "breakfast"
    assert items["oats"]["photo"] == "fixture-photo"
    assert items["large"]["name"] == "oats 32 oz (4)"
    if scenario == "partial":
        assert items["rice"]["name"] == "rice 16 oz (2)"
