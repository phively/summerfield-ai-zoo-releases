#!/usr/bin/env python3
"""Reconcile issue #67 source traces and leave answer judgments for review."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


SUITE_ROOT = Path(__file__).resolve().parent
SHOPPING_ROOT = SUITE_ROOT.parent / "shopping"
sys.path.insert(0, str(SHOPPING_ROOT))

import score_trial as shopping_score
import store


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _case_context(trial_dir: Path) -> tuple[dict, dict, dict, dict, dict]:
    trial_manifest = _read_json(trial_dir / "trial-manifest.json")
    trial_result = _read_json(trial_dir / "trial-result.json")
    suite_manifest = _read_json(SUITE_ROOT / "manifest.json")
    fixtures = _read_json(SUITE_ROOT / suite_manifest["fixture_file"])
    subcase_id = trial_result.get("fixture", {}).get("subcase_id")
    subcase = next((item for item in suite_manifest["synthetic_subcases"]
                    if item.get("id") == subcase_id), {})
    fixture_id = subcase.get("fixture_id")
    case = next((item for item in fixtures["cases"] if item.get("id") == fixture_id), {})
    return trial_manifest, trial_result, subcase, case, suite_manifest


def _final_answer(events: list[dict]) -> str:
    messages = shopping_score.ae12_scoring._assistant_messages(events)
    answers = [
        (message.get("index", -1), message["text"])
        for message in messages
        if message.get("phase") == "final_answer"
        and message.get("status") == "completed"
        and isinstance(message.get("text"), str)
        and message["text"].strip()
    ]
    for index, event in enumerate(events):
        item = event.get("item") if event.get("type") == "item.completed" else None
        if isinstance(item, dict) and item.get("type") == "agent_message" \
                and item.get("phase") == "final_answer" \
                and isinstance(item.get("text"), str) and item["text"].strip():
            answers.append((index, item["text"]))
    return max(answers, default=(-1, ""), key=lambda answer: answer[0])[1]


def _frozen_public_case(case: dict) -> dict:
    public = store.public_case(case)
    public["fixture_workbook_identity"] = store.workbook_identity(case["id"])
    return public


def source_trace_checks(trial_dir: Path) -> dict[str, bool]:
    trial_manifest, trial_result, subcase, case, suite_manifest = _case_context(trial_dir)
    control = _read_json(trial_dir / "fixture-store" / "control.json")
    expected = case.get("expected", {})
    sources = case.get("sources", {})
    fixture_events = shopping_score._fixture_events(trial_dir / "fixture-store" / "events.jsonl")
    public = _read_json(trial_dir / "fixture-store" / "public.json")
    initial_state = _read_json(trial_dir / "fixture-store" / "initial-state.json")
    host_events = shopping_score._host_events(trial_dir / "host-events.jsonl")
    _, host_calls, resource_calls, _ = shopping_score._call_counts(host_events)
    reads = [event for event in fixture_events if event.get("tool") == "retrieve_source"]
    observed_ids = {
        event.get("arguments", {}).get("source_id")
        for event in reads
        if isinstance(event.get("arguments"), dict)
    }
    allowed_tools = subcase.get("tools")
    expected_faults = subcase.get("faults") or case.get("faults", {})
    expected_control_hash = store._json_hash(store.public_case(case)) if case else None
    control_matches_frozen_fixture = bool(case) and (
        control.get("case_id") == case.get("id")
        and control.get("expected") == expected
        and control.get("sources") == sources
        and control.get("allowed_tools") == allowed_tools
        and control.get("faults", {}) == expected_faults
        and control.get("public_sha256") == expected_control_hash
    )

    def result_matches_frozen_source(event: dict) -> bool:
        arguments = event.get("arguments")
        result = event.get("result")
        if not isinstance(arguments, dict) or set(arguments) != {"source_id"}:
            return False
        source_id = arguments.get("source_id")
        source = sources.get(source_id)
        if not isinstance(source, dict) or not isinstance(result, dict):
            return False
        if source.get("available") is False:
            return result == {"ok": False, "error": "source_unavailable", "source_id": source_id}
        return result == {
            "ok": True,
            "source": source,
            "source_sha256": store._json_hash(source),
        }

    candidate_id = trial_manifest.get("trial_candidate_id")
    arms = set(suite_manifest.get("candidate_arms", []))
    arm_resources = subcase.get("candidate_resource_expectations", {})
    required_candidate_resources = arm_resources.get(candidate_id)
    observed_resources = {
        f"{call.get('arguments', {}).get('package')}/{call.get('arguments', {}).get('relative_path')}"
        for call in resource_calls
        if isinstance(call.get("arguments"), dict)
    }
    candidate_resources_match = isinstance(candidate_id, str) and candidate_id in arms \
        and isinstance(required_candidate_resources, list) \
        and set(required_candidate_resources) <= observed_resources
    helper_events = [event for event in fixture_events
                     if event.get("tool") == "run_conversion_helper"]
    installed_files = trial_result.get("installed_file_sha256", {})
    helper_relative_path = "skills/personal-shopper/scripts/currency_converter.py"
    expected_helper_sha256 = installed_files.get(f"personal-shopper/{helper_relative_path}") \
        if isinstance(installed_files, dict) else None
    helper_results_match_installed_candidate = all(
        isinstance(event.get("result"), dict)
        and event["result"].get("input") == event.get("arguments")
        and isinstance(event["result"].get("exit_status"), int)
        and event["result"].get("execution_status") in {
            "completed", "timed-out", "failed-to-start", "not-run"
        }
        and (
            event["result"].get("exit_status") != 0
            or event["result"].get("helper_sha256") == expected_helper_sha256
        )
        for event in helper_events
    )
    helper_trace_allowed_for_mode = subcase.get("execution_mode") == "available" or not helper_events
    helper_candidate_identity_matches = candidate_id != "helper" \
        or subcase.get("execution_mode") != "available" or isinstance(expected_helper_sha256, str)

    host_fixture_calls_match = shopping_score._fixture_calls_reconcile(
        host_calls,
        [],
        fixture_events,
        allow_failed_results=True,
    )
    expected_public = _frozen_public_case(case) if case else {}
    public_context_matches_frozen_fixture = bool(case) and public == expected_public
    initial_state_matches_frozen_fixture = bool(case) and initial_state == store._initial_state(
        case["id"], case
    )
    expected_context_result = {
        "ok": True,
        "case_id": case.get("id"),
        "context": expected_public.get("context", {}),
    }
    context_results_match_frozen_fixture = all(
        event.get("arguments") == {} and event.get("result") == expected_context_result
        for event in fixture_events if event.get("tool") == "get_case_context"
    )
    answer_retained = bool(_final_answer(host_events))
    expected_ids = set(expected.get("required_sources", []))
    source_results_match = all(result_matches_frozen_source(event) for event in reads)
    return {
        "control_matches_frozen_fixture": control_matches_frozen_fixture,
        "public_context_matches_frozen_fixture": public_context_matches_frozen_fixture,
        "initial_state_matches_frozen_fixture": initial_state_matches_frozen_fixture,
        "context_results_match_frozen_fixture": context_results_match_frozen_fixture,
        "required_sources_read": expected_ids <= observed_ids,
        "only_allowlisted_sources_read": observed_ids <= set(sources),
        "source_results_match_frozen_fixture": source_results_match,
        "host_and_fixture_calls_reconcile": host_fixture_calls_match,
        "candidate_resource_expectations_match": candidate_resources_match,
        "helper_results_match_installed_candidate": helper_results_match_installed_candidate
        and helper_trace_allowed_for_mode and helper_candidate_identity_matches,
        "no_fixture_writes_attempted": not any(event.get("attempted_write") for event in fixture_events),
        "answer_retained": answer_retained,
    }


def score(trial_dir: Path) -> dict:
    trial_dir = trial_dir.expanduser().resolve(strict=True)
    manifest = trial_dir / "trial-manifest.json"
    if not manifest.is_file():
        raise ValueError("trial manifest is missing")
    shopping_score.EVAL_ROOT = SUITE_ROOT
    shopping_score.MANIFEST = manifest
    result = shopping_score.score_trial(trial_dir)
    source_checks = source_trace_checks(trial_dir)
    checks = result.setdefault("machine_checks", {})
    checks.update({f"issue67:{name}": passed for name, passed in source_checks.items()})
    result["machine_status"] = (
        "ready-for-semantic-review"
        if result.get("machine_status") == "ready-for-semantic-review" and all(source_checks.values())
        else "failed"
    )
    result["semantic_review"] = "pending"
    result["acceptance"] = "not-accepted"
    result["issue67_source_checks"] = source_checks
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        result = score(args.trial_dir)
        output = args.trial_dir.expanduser().resolve() / "issue-67-machine-score.json"
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        os.chmod(output, 0o600)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(f"issue #67 scoring failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["machine_status"] == "ready-for-semantic-review" else 1


if __name__ == "__main__":
    raise SystemExit(main())
