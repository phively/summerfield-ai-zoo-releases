"""Check provenance and capture validity at the trial entry point."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

PATH = Path(__file__).parents[1] / "evals/self-review/run.py"
spec = importlib.util.spec_from_file_location("self_review_run", PATH)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

ANSWER = b'{"type":"item.completed","item":{"type":"agent_message","text":"answer"}}\n'
COMPLETED = b'{"type":"turn.completed"}\n'
STARTED = b'{"type":"turn.started"}\n'


@pytest.fixture
def attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "PACKAGE_CACHE", tmp_path)
    installed = tmp_path / "devtools-review-candidate/plugins/cache/self-review/dev-tools/1.1.0"
    installed.mkdir(parents=True)
    skill = installed / "skill.md"
    skill.write_text("original")

    manifest = {
        "source_commit": "a" * 40,
        "candidate_patch_sha256": "b" * 64,
        "files": runner.inventory(installed),
    }
    manifest_path = tmp_path / "inventory.json"
    destination = tmp_path / "result"
    monkeypatch.setattr(sys, "argv", ["run.py", "supplied-one", "candidate", str(destination),
                                    "--expected-inventory", str(manifest_path)])

    state = SimpleNamespace(skill=skill, manifest=manifest, destination=destination,
                            launched=False, change_package=False,
                            result={"stdout": ANSWER + COMPLETED, "stderr": b"diagnostic",
                                    "returncode": 0, "termination_reason": None,
                                    "tree_cleanup_verified": True})

    class Controller:
        def __init__(self, *args):
            state.launched = True

        def run(self, timeout):
            if state.change_package:
                skill.write_text("changed")
            return state.result.copy()

    def launch():
        manifest_path.write_text(json.dumps(manifest))
        runner.main()

    state.launch = launch
    monkeypatch.setattr(runner, "ProcessTreeController", Controller)
    return state


@pytest.mark.parametrize("patch_digest", ["b" * 64, None])
def test_matching_package_records_provenance(attempt, patch_digest):
    attempt.manifest["candidate_patch_sha256"] = patch_digest
    attempt.launch()
    receipt = json.loads((attempt.destination / "receipt.json").read_text())
    assert receipt["package_unchanged"]
    assert receipt["valid"]
    assert receipt["invalid_reason"] is None
    assert receipt["package"] == attempt.manifest["files"]
    assert receipt["source_commit"] == attempt.manifest["source_commit"]
    assert receipt["candidate_patch_sha256"] == patch_digest


def test_accepts_answer_after_start_with_thread_diagnostic(attempt):
    diagnostic = b'{"type":"item.completed","item":{"type":"error","message":"startup diagnostic"}}\n'
    attempt.result["stdout"] = diagnostic + STARTED + ANSWER + COMPLETED
    attempt.launch()
    receipt = json.loads((attempt.destination / "receipt.json").read_text())
    assert receipt["valid"]


@pytest.mark.parametrize("state", ["missing", "stale"])
def test_rejects_package_mismatch_before_launch(attempt, state):
    if state == "missing":
        attempt.skill.unlink()
    else:
        attempt.skill.write_text("stale")
    with pytest.raises(ValueError, match="installed package does not match"):
        attempt.launch()
    assert not attempt.launched
    assert not attempt.destination.exists()


@pytest.mark.parametrize("field, value", [
    ("source_commit", None),
    ("source_commit", "a" * 7),
    ("source_commit", "z" * 40),
    ("candidate_patch_sha256", "b" * 63),
    ("candidate_patch_sha256", "z" * 64),
])
def test_rejects_invalid_provenance_before_launch(attempt, field, value):
    attempt.manifest[field] = value
    with pytest.raises(ValueError, match=field):
        attempt.launch()
    assert not attempt.launched


@pytest.mark.parametrize("field", ["source_commit", "candidate_patch_sha256"])
def test_requires_provenance_fields_before_launch(attempt, field):
    del attempt.manifest[field]
    with pytest.raises(ValueError, match=field):
        attempt.launch()
    assert not attempt.launched


@pytest.mark.parametrize("process, changed, reason", [
    ({"returncode": -1, "termination_reason": "command_timeout"}, False, "command_timeout"),
    ({"returncode": 1}, False, "command failed"),
    ({"output_truncated": True}, False, "output truncated"),
    ({"reader_errors": ["read failed"]}, False, "output capture failed"),
    ({"tree_cleanup_verified": False}, False, "process cleanup unverified"),
    ({"stdout": ANSWER}, False, "turn not completed"),
    ({"stdout": COMPLETED}, False, "empty answer"),
    ({"stdout": ANSWER + b'  {"type":\n' + COMPLETED}, False, "malformed event stream"),
    ({"stdout": b'{"type":"item.completed","item":null}\n' + ANSWER + COMPLETED}, False, "malformed event stream"),
    ({"stdout": b'{"type":"item.completed","item":{}}\n' + ANSWER + COMPLETED}, False, "malformed event stream"),
    ({"stdout": b'{"type":"item.completed","item":{"type":null}}\n' + ANSWER + COMPLETED}, False, "malformed event stream"),
    ({"stdout": ANSWER + STARTED + COMPLETED}, False, "turn not completed"),
    ({}, True, "installed package changed during trial"),
])
def test_invalid_attempt_exits_unsuccessfully_and_retains_evidence(attempt, process, changed, reason):
    attempt.result.update(process)
    attempt.change_package = changed
    with pytest.raises(SystemExit) as exc:
        attempt.launch()
    assert exc.value.code != 0
    receipt = json.loads((attempt.destination / "receipt.json").read_text())
    assert not receipt["valid"]
    assert receipt["invalid_reason"] == reason
    assert receipt["package_unchanged"] == (not changed)
    assert (attempt.destination / "events.jsonl").read_bytes() == attempt.result["stdout"]
    assert (attempt.destination / "stderr.txt").read_bytes() == attempt.result["stderr"]


def test_failed_turn_cannot_supply_answer_for_later_completion():
    events = b'{"type":"item.completed","item":{"type":"agent_message","text":"answer"}}\n{"type":"turn.failed"}\n{"type":"turn.started"}\n{"type":"turn.completed"}\n'
    result = {'termination_reason': None, 'returncode': 0, 'tree_cleanup_verified': True}
    assert runner.invalid_capture_reason(result, events) == 'turn not completed'


def test_null_event_type_is_malformed():
    data = b'{"type":null}\n{"type":"turn.completed"}\n'
    result = {'termination_reason': None, 'returncode': 0, 'tree_cleanup_verified': True}
    assert runner.invalid_capture_reason(result, data) == 'malformed event stream'


def test_unencodable_answer_is_invalid():
    data = b'{"type":"item.completed","item":{"type":"agent_message","text":"\\ud800"}}\n{"type":"turn.completed"}\n'
    result = {'termination_reason': None, 'returncode': 0, 'tree_cleanup_verified': True}
    assert runner.invalid_capture_reason(result, data) == 'malformed event stream'
