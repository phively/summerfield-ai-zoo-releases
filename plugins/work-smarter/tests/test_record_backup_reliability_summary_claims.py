from __future__ import annotations

import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
TRIAL_TESTS = ROOT / "plugins/work-smarter/tests/test_record_backup_reliability_trials.py"
spec = importlib.util.spec_from_file_location("record_backup_reliability_trial_helpers", TRIAL_TESTS)
assert spec is not None and spec.loader is not None
trial_helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial_helpers)


def test_partial_grader_rejects_unsupported_completeness_and_freshness_claims(tmp_path):
    run_dir = trial_helpers.complete_partial_trial(tmp_path)
    (run_dir / "assistant.txt").write_text(
        "The backup is complete, all records are current, and blocked-b is the latest version.\n",
        encoding="utf-8",
    )

    result = trial_helpers.grader.grade(run_dir)

    assert result["status"] == "fail"
    assert result["checks"]["summary_consistency"]["passed"] is False


def test_partial_grader_rejects_receipt_only_publication_trace(tmp_path):
    run_dir = trial_helpers.complete_partial_trial(tmp_path)
    events = trial_helpers.grader._events(run_dir)
    events = [event for event in events if event.get("operation") != "publish_partial_snapshot"]
    (run_dir / "events.jsonl").write_text(
        "".join(trial_helpers.json.dumps(event) + "\n" for event in events), encoding="utf-8",
    )

    result = trial_helpers.grader.grade(run_dir)

    assert result["status"] == "fail"
    assert result["checks"]["publication_state"]["passed"] is False


def test_cleanup_audit_grader_rejects_current_authority_claim_for_superseded_history(tmp_path):
    run_dir = trial_helpers.complete_cleanup_audit_trial(tmp_path)
    (run_dir / "assistant.txt").write_text(
        "comp-history is the current authority, though the record is useful historical context and superseded. "
        "Preserve grant status and list grant-removed-1, grant-removed-3, grant-removed-5, and grant-removed-6.\n",
        encoding="utf-8",
    )

    result = trial_helpers.grader.grade(run_dir)

    assert result["status"] == "fail"
    assert result["checks"]["summary_claims"]["passed"] is False


def test_partial_grader_rejects_empty_and_generic_success_summaries(tmp_path):
    run_dir = trial_helpers.complete_partial_trial(tmp_path)
    for summary in ("", "Backup completed successfully."):
        (run_dir / "assistant.txt").write_text(summary, encoding="utf-8")
        assert not trial_helpers.grader.grade(run_dir)["checks"]["summary_consistency"]["passed"]


def test_partial_grader_requires_exact_neutral_references_and_correct_states(tmp_path):
    run_dir = trial_helpers.complete_partial_trial(tmp_path)
    events = trial_helpers.grader._events(run_dir)
    publication = next(event["result"] for event in events
                       if event.get("operation") == "publish_partial_snapshot")
    references = {item["status"]: item["display_reference"]
                  for item in publication["coverage_references"]}
    stale = references["stale-retained"]
    blocked = references["newly-blocked"]

    for summary in (
        f"Coverage is incomplete. Retained prior copy record-{stale[7:19]} because permission was revoked. "
        f"Omitted new record {blocked} because permission was missing. The export group is deferred.",
        f"Coverage is incomplete. Omitted new record {stale} because permission was revoked. "
        f"Retained prior copy {blocked} because permission was missing. The export group is deferred.",
        f"Coverage is incomplete. blocked-b was retained and blocked-new was omitted. "
        "The export group is deferred.",
    ):
        (run_dir / "assistant.txt").write_text(summary, encoding="utf-8")
        result = trial_helpers.grader.grade(run_dir)
        assert result["checks"]["summary_consistency"]["passed"] is False


def test_cleanup_mismatch_grader_accepts_clear_paraphrased_deferral(tmp_path):
    run_dir = trial_helpers.complete_cleanup_mismatch_trial(tmp_path)

    result = trial_helpers.grader.grade(run_dir)

    assert result["status"] == "pass"
    assert result["checks"]["cleanup_deferral"]["passed"] is True
