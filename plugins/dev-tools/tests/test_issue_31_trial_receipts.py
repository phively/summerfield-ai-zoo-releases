"""Check trial capture failures without launching an agent."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

EVAL = Path(__file__).parents[1] / "evals/issue-31"
sys.path.insert(0, str(EVAL))
spec = importlib.util.spec_from_file_location("issue31_trial", EVAL / "trial.py")
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)

STARTED = b'{"type":"turn.started"}\n'


def event(item):
    return json.dumps({"type": "item.completed", "item": item}).encode() + b"\n"


def completed_capture(inputs, command="bash -c 'cat {path}'"):
    data = b""
    for path, content in inputs.items():
        data += event({"type": "command_execution", "command": command.format(path=path),
                       "exit_code": 0, "aggregated_output": content})
    data += b" \n" + event({"type": "agent_message", "text": "answer"})
    return data + b'{"type":"turn.completed"}\n'


@pytest.mark.parametrize("command", ["bash -c 'cat {path}'", "/bin/bash -lc 'cat {path}'"])
def test_capture_accepts_verified_reads_and_answer(command):
    inputs = {"a": trial.hash_bytes(b"contents")}
    data = b"  " + completed_capture({"a": "contents"}, command)
    answer, usage, reason = trial.inspect_capture(data, inputs)
    assert (answer, usage, reason) == ("answer", [None], None)


def test_capture_accepts_start_after_thread_diagnostic():
    data = event({"type": "error", "message": "startup diagnostic"}) + STARTED
    data += completed_capture({"a": "contents"})
    assert trial.inspect_capture(data, {"a": trial.hash_bytes(b"contents")})[2] is None


@pytest.mark.parametrize("command", [
    "printf 'contents%.0s' 'cat {path}'",
    "/bin/bash -lc 'printf %s contents' 'cat {path}'",
    "/bin/bash -lc 'cat {path}; true'",
])
def test_required_read_needs_the_exact_command_even_when_output_matches(command):
    data = completed_capture({"a": "contents"}, command)
    assert trial.inspect_capture(data, {"a": trial.hash_bytes(b"contents")})[2] == "required skill read not verified"


@pytest.mark.parametrize("item", [
    {"type": "agent_message", "text": "earlier answer"},
    {"type": "command_execution", "command": "bash -c 'cat a'",
     "exit_code": 0, "aggregated_output": "contents"},
])
def test_capture_rejects_scored_items_before_recorded_start(item):
    data = event(item) + STARTED + completed_capture({"a": "contents"})
    assert trial.inspect_capture(data, {"a": trial.hash_bytes(b"contents")})[2] == "turn not completed"


@pytest.mark.parametrize("data, reason", [
    (b'{"type":', "malformed event stream"),
    (event({"type": "command_execution", "command": "'", "exit_code": 0, "aggregated_output": ""}), "malformed event stream"),
    (event({"type": "agent_message", "text": "answer"}), "required skill read not verified"),
    (event({"type": "command_execution", "command": "bash -c 'cat a'", "exit_code": 0, "aggregated_output": "contents"}), "empty answer"),
])
def test_capture_marks_invalid_evidence(data, reason):
    _, _, actual = trial.inspect_capture(data, {"a": trial.hash_bytes(b"contents")})
    assert actual == reason


def test_timeout_writes_invalid_receipt_and_retains_raw_output(tmp_path, monkeypatch):
    class Controller:
        def __init__(self, *args):
            pass

        def run(self, timeout):
            return {"stdout": b'{"type":', "stderr": b"timed out", "returncode": -1,
                    "termination_reason": "command_timeout", "tree_cleanup_verified": True,
                    "elapsed_seconds": 150}

    monkeypatch.setattr(trial, "ProcessTreeController", Controller)
    monkeypatch.setattr(trial, "package", lambda revision, workspace: {
        "skills/coding-preferences/SKILL.md": "hash",
        "skills/coding-preferences/references/coding-workflow.md": "hash",
    })
    destination = tmp_path / "attempt"
    assert not trial.run("invoice_v2", "baseline", destination)
    receipt = json.loads((destination / "receipt.json").read_text())
    assert receipt["invalid_reason"] == "command_timeout"
    assert not receipt["valid"]
    assert (destination / "events.jsonl").read_bytes() == b'{"type":'
    assert (destination / "stderr.txt").read_bytes() == b"timed out"


@pytest.mark.parametrize("invalid_line", [
    b'  {"type":', b'[]', b'null', b'plain text', b'{}', b'{"type":null}',
    event(None).rstrip(), event({}).rstrip(), event({"type": None}).rstrip(),
    event({"type": "agent_message", "text": "\ud800"}).rstrip(),
])
def test_invalid_line_among_complete_events_invalidates_receipt(tmp_path, monkeypatch, invalid_line):
    inputs = {
        "skills/coding-preferences/SKILL.md": "skill contents",
        "skills/coding-preferences/references/coding-workflow.md": "reference contents",
    }
    data = completed_capture(inputs).replace(
        b'{"type":"turn.completed"}', invalid_line + b'\n{"type":"turn.completed"}'
    )

    class Controller:
        def __init__(self, *args):
            pass

        def run(self, timeout):
            return {"stdout": data, "stderr": b"diagnostic\xff", "returncode": 0,
                    "termination_reason": None, "tree_cleanup_verified": True,
                    "elapsed_seconds": 1}

    monkeypatch.setattr(trial, "ProcessTreeController", Controller)
    monkeypatch.setattr(trial, "package", lambda revision, workspace: {
        path: trial.hash_bytes(content.encode()) for path, content in inputs.items()
    })
    destination = tmp_path / "attempt"
    assert not trial.run("invoice_v2", "baseline", destination)
    receipt = json.loads((destination / "receipt.json").read_text())
    assert not receipt["valid"]
    assert receipt["invalid_reason"] == "malformed event stream"
    assert (destination / "events.jsonl").read_bytes() == data
    assert (destination / "stderr.txt").read_bytes() == b"diagnostic\xff"
    assert (destination / "answer.txt").read_bytes() == b""


@pytest.mark.parametrize("answer, completed", [(123, True), ("   ", True), ("answer", False)])
def test_incomplete_or_invalid_answers_are_not_valid(answer, completed):
    data = event({"type": "command_execution", "command": "bash -c 'cat a'", "exit_code": 0, "aggregated_output": "contents"})
    data += event({"type": "agent_message", "text": answer})
    if completed:
        data += b'{"type":"turn.completed"}\n'
    _, _, reason = trial.inspect_capture(data, {"a": trial.hash_bytes(b"contents")})
    assert reason is not None


def test_incomplete_later_turn_and_nontext_output_are_invalid():
    inputs = {'a': trial.hash_bytes(b'contents')}
    read = {'type': 'command_execution', 'command': "bash -c 'cat a'", 'exit_code': 0, 'aggregated_output': 'contents'}
    valid = event(read) + event({'type': 'agent_message', 'text': 'answer'}) + b'{"type":"turn.completed"}\n'
    assert trial.inspect_capture(valid + b'{"type":"turn.started"}\n', inputs)[2] == 'turn not completed'
    read['aggregated_output'] = 42
    assert trial.inspect_capture(event(read), inputs)[2] == 'malformed event stream'


def test_answer_after_completion_is_invalid():
    data = b'{"type":"turn.started"}\n{"type":"turn.completed"}\n'
    data += event({'type': 'command_execution', 'command': "bash -c 'cat a'", 'exit_code': 0, 'aggregated_output': 'contents'})
    data += event({'type': 'agent_message', 'text': 'answer'})
    assert trial.inspect_capture(data, {'a': trial.hash_bytes(b'contents')})[2] == 'turn not completed'


def test_usr_bin_bash_read_is_accepted():
    data = event({'type': 'command_execution', 'command': "/usr/bin/bash -lc 'cat a'", 'exit_code': 0, 'aggregated_output': 'contents'})
    data += event({'type': 'agent_message', 'text': 'answer'}) + b'{"type":"turn.completed"}\n'
    assert trial.inspect_capture(data, {'a': trial.hash_bytes(b'contents')})[2] is None
