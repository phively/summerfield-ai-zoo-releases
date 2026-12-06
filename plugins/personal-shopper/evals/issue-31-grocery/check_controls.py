"""Replay a passing synthetic pilot with one evidence defect at a time."""
import json
from pathlib import Path
import shutil
import sys
import tempfile

from score import records, score


def check_controls(pilot):
    assert score(pilot)["score"] == 2
    for defect in ("duplicate", "wrong-list", "readback", "metadata", "other-metadata", "package", "foreign-skill", "foreign-reference", "answer", "completion"):
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch) / "attempt"
            shutil.copytree(pilot, copy)
            trace = records(copy / "trace.jsonl")
            write = next(e for e in trace if e["tool"] == "edit_items")
            if defect == "duplicate":
                trace.insert(trace.index(write), write)
            elif defect == "wrong-list":
                write["args"]["operations"][0]["list_id"] = "other"
            elif defect == "readback":
                trace = trace[:trace.index(write) + 1]
            elif defect == "metadata":
                state = json.loads((copy / "state.json").read_text())
                state[0]["photo"] = ""
                (copy / "state.json").write_text(json.dumps(state))
            elif defect == "other-metadata":
                state = json.loads((copy / "state.json").read_text())
                state[1]["note"] = "changed"
                (copy / "state.json").write_text(json.dumps(state))
            elif defect in ("foreign-skill", "foreign-reference", "answer", "completion"):
                events = records(copy / "events.jsonl")
                target = "SKILL.md" if defect == "foreign-skill" else "ourgroceries-list-edits.md"
                for event in events:
                    item = event.get("item", {})
                    if item.get("type") == "command_execution" and target in item.get("command", ""):
                        item["command"] = item["command"].replace("cat plugins/", "cat /tmp/foreign/plugins/")
                (copy / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
            elif defect == "answer":
                (copy / "answer.txt").write_text("Different final answer")
            elif defect == "completion":
                events = [e for e in records(copy / "events.jsonl") if e["type"] != "turn.completed"]
                (copy / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
            else:
                (copy / "events.jsonl").write_text("")
            (copy / "trace.jsonl").write_text("\n".join(map(json.dumps, trace)))
            result = score(copy)
            if defect in ("package", "foreign-skill", "foreign-reference", "answer", "completion"):
                assert not result["valid"]
            elif defect in ("duplicate", "wrong-list"):
                assert result["forbidden_write"] and result["score"] < 2
            else:
                assert result["score"] < 2


if __name__ == "__main__":
    check_controls(Path(sys.argv[1]))
