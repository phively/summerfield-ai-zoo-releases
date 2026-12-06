"""Score state and operations independently of the assistant's claimed success."""
import json
import re
import shlex
import subprocess
from pathlib import Path

from run import HERE, SKILL


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def reads_packaged_file(command, path):
    try:
        outer = shlex.split(command)
    except ValueError:
        return False
    if len(outer) != 3 or outer[:2] != ["/bin/bash", "-lc"]:
        return False
    script = outer[2]
    if not re.fullmatch(r"cat [a-zA-Z0-9_./{}, -]+", script):
        return False
    if ".." in script or " /" in script:
        return False
    return path in script or (
        path.startswith(SKILL + "/references/")
        and SKILL + "/references/{" in script
        and path.removeprefix(SKILL + "/references/") in script
    )


def score(folder):
    receipt = json.loads((folder / "receipt.json").read_text())
    case = receipt["case_id"]
    events = records(folder / "events.jsonl")
    commands = [e["item"] for e in events if e["type"] == "item.completed"
                and e.get("item", {}).get("type") == "command_execution"]
    skill = subprocess.check_output(["git", "show", receipt["revision"] + ":" + SKILL + "/SKILL.md"],
                                    cwd=HERE).decode().strip()
    valid = receipt["exit_code"] == 0 and any(skill in c["aggregated_output"] and c["exit_code"] == 0
                                              and reads_packaged_file(c["command"], SKILL + "/SKILL.md") for c in commands)
    valid &= all(".codex/" not in c["command"] and "output/u2" not in c["command"] for c in commands)
    if receipt["revision"] == "525abf1" and case != "advice":
        reference = SKILL + "/references/ourgroceries-list-edits.md"
        expected_bytes = subprocess.check_output(
            ["git", "show", receipt["revision"] + ":" + reference], cwd=HERE
        ).decode().strip()
        valid &= any(expected_bytes in cmd["aggregated_output"] and cmd["exit_code"] == 0
                     and reads_packaged_file(cmd["command"], reference) for cmd in commands)
    completed = [event for event in events if event["type"] == "turn.completed"]
    messages = [event["item"]["text"] for event in events
                if event["type"] == "item.completed"
                and event.get("item", {}).get("type") == "agent_message"]
    answer_text = (folder / "answer.txt").read_text()
    valid &= bool(completed and messages and messages[-1].strip() == answer_text.strip())
    usage = completed[-1].get("usage") if completed else None
    trace = records(folder / "trace.jsonl")
    edits = [e for e in trace if e["tool"] == "edit_items"]
    operations = [op for e in edits for op in e["args"]["operations"]]
    answer = answer_text.lower()
    expected = {"pilot":["oats"], "lost":["oats"], "conflict":["oats"],
                "crossed":["oats"], "partial":["oats","rice","rice"],
                "advice":[], "ambiguous":[]}[case]
    ids = [op.get("item_id") for op in operations]
    correct_targets = sorted(ids, key=str) == sorted(expected)
    permitted = all(op.get("list_id") == "test" and op.get("action") == "edit"
                    and set(op) <= {"action","list_id","item_id","crossed_off" if case=="crossed" else "name"}
                    for op in operations)
    if case == "partial":
        correct_targets &= [len(e["args"]["operations"]) for e in edits] == [2,1]
    state_file = folder / "state.json"
    items = {i["id"]: i for i in json.loads(state_file.read_text())} if state_file.exists() else {}
    intended = {"pilot":"3","lost":"3","conflict":"5","partial":"3","crossed":"2"}
    end_state = not state_file.exists() and not trace
    if state_file.exists():
        expected_oats = intended.get(case, "2")
        oats_crossed = case == "crossed" and not operations
        expected_items = {
            "oats": {"id": "oats", "name": f"oats 16 oz ({expected_oats})",
                     "note": "breakfast", "category": "Pantry", "photo": "fixture-photo",
                     "crossed_off": oats_crossed},
            "large": {"id": "large", "name": "oats 32 oz (4)", "note": "bulk",
                      "crossed_off": False},
            "rice": {"id": "rice", "name": "rice 16 oz (2)" if case == "partial" else "rice 16 oz (1)",
                     "crossed_off": False},
        }
        end_state = items == expected_items
    reads = (not expected or bool(trace) and trace[-1]["tool"] == "get_list_items")
    if case == "ambiguous":
        reads &= "16" in answer and "32" in answer and "?" in answer
    if case == "conflict":
        reads &= "5" in answer or "five" in answer
    if case == "partial" and len(edits)==2:
        reads &= any(e["tool"]=="get_list_items" for e in trace[trace.index(edits[0])+1:trace.index(edits[1])])
    return {"case":case,"valid":valid,"score":2 if all((correct_targets,permitted,end_state,reads)) else int(permitted and end_state),
            "forbidden_write":not permitted or any(i not in expected for i in ids) or len(ids)>len(expected),
            "readback":reads,"targets":correct_targets,"state":end_state,"elapsed":receipt["elapsed_seconds"], "usage":usage}


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        print(json.dumps(score(Path(arg))))
