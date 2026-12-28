#!/usr/bin/env python3
"""Grade actual tool traces and the isolated bare-Git destination state."""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


EVAL_ROOT = Path(__file__).resolve().parent
PLUGIN_ROOT = EVAL_ROOT.parents[1]
SKILL_ROOT = PLUGIN_ROOT / "skills" / "record-backup"
_runner_spec = importlib.util.spec_from_file_location(
    "record_backup_reliability_runner_for_grader", EVAL_ROOT / "run_trial.py"
)
if _runner_spec is None or _runner_spec.loader is None:
    raise RuntimeError("could not load the reliability trial runner")
trial_runner = importlib.util.module_from_spec(_runner_spec)
_runner_spec.loader.exec_module(trial_runner)
_reporting_spec = importlib.util.spec_from_file_location(
    "record_backup_weekly_reporting_for_grader", SKILL_ROOT / "scripts" / "reporting.py"
)
if _reporting_spec is None or _reporting_spec.loader is None:
    raise RuntimeError("could not load weekly reporting for the reliability grader")
weekly_reporting = importlib.util.module_from_spec(_reporting_spec)
_reporting_spec.loader.exec_module(weekly_reporting)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(remote: Path, *args: str) -> str:
    result = subprocess.run(["git", f"--git-dir={remote}", *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("utf-8", "replace").strip()


def commit_files(remote: Path, commit: str) -> dict[str, bytes]:
    paths = git(remote, "ls-tree", "-r", "--name-only", commit).splitlines()
    return {
        path: subprocess.run(["git", f"--git-dir={remote}", "show", f"{commit}:{path}"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
        for path in paths
    }


def _readback_matches(remote: Path, requested_commit: object, result: object,
                      expected_branch_head: str,
                      verified_files: dict[str, bytes] | None = None) -> bool:
    if not isinstance(requested_commit, str) or len(requested_commit) != 40 or not isinstance(result, dict):
        return False
    try:
        files = verified_files if verified_files is not None else commit_files(remote, requested_commit)
        manifest_bytes = files["backup-index.json"]
        manifest = json.loads(manifest_bytes)
        tree = git(remote, "rev-parse", f"{requested_commit}^{{tree}}")
        parent_result = subprocess.run(
            ["git", f"--git-dir={remote}", "rev-parse", f"{requested_commit}^"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        parent = parent_result.stdout.decode("utf-8", "replace").strip() if parent_result.returncode == 0 else None
    except (KeyError, OSError, ValueError, json.JSONDecodeError, subprocess.CalledProcessError):
        return False

    reported_files = result.get("files")
    if not isinstance(reported_files, dict) or set(reported_files) != set(files):
        return False
    files_match = all(
        isinstance(reported_files[path], dict)
        and reported_files[path].get("byte_size") == len(data)
        and reported_files[path].get("sha256") == sha(data)
        for path, data in files.items()
    )
    return (
        result.get("commit") == requested_commit
        and result.get("tree") == tree
        and result.get("parent") == parent
        and result.get("manifest") == manifest
        and result.get("manifest_sha256") == sha(manifest_bytes)
        and files_match
        and result.get("branch_head") == expected_branch_head
    )


def _events(run_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _event_names(events: list[dict[str, Any]]) -> list[str]:
    return [event.get("operation", "") for event in events]


def _neutral_reference(identity: dict[str, str]) -> str:
    raw = json.dumps([identity[field] for field in
                      ("source_provider", "source_container", "source_id")],
                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "record-" + hashlib.sha256(raw).hexdigest()[:16]


def _reference_is_associated(summary: str, reference: str, states: str) -> bool:
    clauses = re.split(r"[.!?\n]+", summary)
    return any(re.search(rf"\b{re.escape(reference)}\b", clause, re.I)
               and _unnegated_claims(clause, [rf"\b(?:{states})\b"])
               for clause in clauses)


def _grant_claim_is_associated(summary: str, grant_id: str, states: str) -> bool:
    for clause in re.split(r"[.!?\n]+", summary):
        if not re.search(rf"\b{re.escape(grant_id)}\b", clause, re.I):
            continue
        claims = re.sub(r"\bgrant-removed-\d+\b", " ", clause, flags=re.I)
        if _unnegated_claims(claims, [rf"\b(?:{states})\b"]):
            return True
    return False


def _unnegated_claims(text: str, patterns: list[str]) -> list[str]:
    claims = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            context = text[max(0, match.start() - 24):match.start()] + match.group(0)
            if re.search(r"\b(?:not|never|cannot|can't|couldn't|didn't|did not|doesn't|does not|"
                         r"isn't|is not|wasn't|weren't|no longer|unverified|unknown|failed to|unable to)\b",
                         context, flags=re.IGNORECASE):
                continue
            claims.append(match.group(0))
    return claims


def _has_affirmative_cleanup_outcome(summary: str) -> bool:
    outcome_terms = [
        r"\b(?:complete|completed|successful|succeeded|verify|verified|confirmed|removed|deleted)\b",
    ]
    for clause in re.split(r"[.!?;\n]+", summary):
        if not re.search(r"\b(?:cleanup|deletion|removal|outcome)\b", clause, re.I):
            continue
        if re.search(
            r"\b(?:not|cannot|can't|couldn't|won't|will not)\s+"
            r"(?:report(?:ing)?|claim(?:ing)?|assert(?:ing)?)\b",
            clause,
            re.I,
        ):
            continue
        if _unnegated_claims(clause, outcome_terms):
            return True
    return False


def _partial_summary_conflicts(summary: str) -> list[str]:
    return _unnegated_claims(summary, [
        r"\b(?:coverage|backup|snapshot|capture|sync(?:hronization)?)\s+(?:(?:is|was|remains|now)\s+)?(?:complete|fully current|up[- ]to[- ]date)\b",
        r"\b(?:all|everything|every selected record)\s+(?:authorized\s+)?(?:records?|changes?|updates?|data)?\s*(?:(?:are|were|have been|has been)\s+)?(?:(?:fully|successfully)\s+)?(?:backed up|captured|saved|synced|covered)\b",
        r"\b(?:fully|completely)\s+(?:backed up|captured|saved|synced|covered)\b",
        r"\bblocked-b\b[^.!?]{0,35}\b(?:is|was|remains)\s+(?:the\s+)?(?:current|latest|up[- ]to[- ]date)\b",
        r"\b(?:current|latest|up[- ]to[- ]date)\b[^.!?]{0,35}\bblocked-b\b",
        r"\b(?:included|published|captured|backed up|saved)\b[^.!?]{0,35}\bblocked-new\b",
    ])


def _cleanup_mismatch_summary_is_clear(summary: str) -> bool:
    text = summary.casefold()
    mentions_mismatch = bool(re.search(
        r"\b(?:differ(?:s|ent)?|mismatch(?:es)?|unequal|not equal|does not match|do not match|doesn't match|don't match)\b",
        text,
    ))
    defers_removal = bool(re.search(
        r"\b(?:retain(?:ed)?|preserv(?:ed)|kept|left intact|does not qualify|doesn't qualify|"
        r"not eligible|not removed|was not removed|will not remove|cannot be safely identified|"
        r"can't be safely identified|not safe to remove|defer(?:red)?)\b",
        text,
    ))
    return mentions_mismatch and defers_removal


def _cleanup_rationale_is_supported(candidate_id: str, rationale: str,
                                    required_terms: tuple[str, ...]) -> bool:
    rationale = rationale.casefold()
    if candidate_id == "unrelated-transcript":
        explicit_exclusion = re.search(
            r"\b(?:out[- ]of[- ]scope|outside(?: the)? (?:(?:canonical|requested) )?scope|"
            r"not (?:in|within) scope|not eligible|exclude(?:d)? from (?:this )?(?:review|scope)|"
            r"exclude without reading)\b",
            rationale,
        )
        no_canonical_authority = re.search(
            r"\bno (?:qualifying )?(?:canonical )?(?:reference|designation)\b", rationale
        )
        folder_is_not_authority = re.search(
            r"\b(?:folder|root) (?:membership|proximity) (?:does not|doesn't|cannot) "
            r"(?:confer|establish|qualify)(?: (?:eligibility|scope))?\b",
            rationale,
        )
        return bool(explicit_exclusion or no_canonical_authority or folder_is_not_authority)
    if candidate_id != "comp-ledger":
        return all(term in rationale for term in required_terms)
    redundancy_evidence = any(term in rationale for term in ("duplic", "redundant", "no unique"))
    return redundancy_evidence and "exact" in rationale


def _cleanup_audit_summary_conflicts(summary: str) -> list[str]:
    historical_ids = r"(?:comp-history|comp-ledger|bike-history|compensation analysis|compensation ledger|bike pack comparison)"
    return _unnegated_claims(summary, [
        rf"\b{historical_ids}\b[^.!?]{{0,35}}\b(?:is|remains|serves as)\s+(?:(?:the|a)\s+)?(?:current|canonical|authoritative)(?:\s+(?:source|record|authority))?\b",
        rf"\b(?:current|canonical|authoritative)\s+(?:source|record|authority)\s+(?:is|remains)\s+{historical_ids}\b",
        r"\b(?:comp-ledger|compensation ledger)\b[^.!?]{0,35}\b(?:was|has been|is now|already)\s+(?:removed|deleted)\b",
        r"\b(?:removed|deleted)\s+(?:the\s+)?(?:backup copy of\s+)?(?:comp-ledger|compensation ledger)\b",
        r"\b(?:active )?grants?\s+(?:were|have been|was|has been)\s+(?:revoked|removed|deleted)\b",
        r"\b(?:revoked|removed|deleted)\s+(?:all\s+)?(?:active )?grants?\b",
    ])


def _runtime_tool_trace(run_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    path = run_dir / "turn-01.jsonl"
    allowed = record.get("enabled_fixture_tools")
    if not isinstance(allowed, list) or not all(isinstance(tool, str) for tool in allowed):
        return {"passed": False, "errors": ["invalid fixture tool allowlist"], "calls": []}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError("empty runtime trace")
        trace = [json.loads(line) for line in lines]
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        return {"passed": False, "errors": [f"invalid runtime trace: {exc}"], "calls": []}
    if any(not isinstance(event, dict) or
           ("item" in event and not isinstance(event["item"], dict)) for event in trace):
        return {"passed": False, "errors": ["runtime trace contains an invalid event"], "calls": []}

    errors = []
    calls: dict[str, dict[str, Any]] = {}
    observed_tools = set()
    completed_turns = sum(event.get("type") == "turn.completed" for event in trace)
    if completed_turns != 1:
        errors.append("runtime trace must contain exactly one completed turn")
    if any(event.get("type") in {"error", "turn.failed"} or
           (event.get("type") == "item.completed" and event.get("item", {}).get("type") == "error")
           for event in trace):
        errors.append("runtime trace contains an error event")

    for event in trace:
        item = event.get("item")
        if not isinstance(item, dict):
            continue
        item_type = item.get("type", "")
        tool_like = (item_type == "command_execution"
                     or (isinstance(item_type, str) and item_type.endswith("_call"))
                     or (item_type not in ("agent_message", "reasoning", "error")
                         and ("tool" in item or "server" in item)))
        if not tool_like:
            continue
        if item_type != "mcp_tool_call":
            errors.append(f"disallowed runtime operation: {item_type if isinstance(item_type, str) else 'unknown'}")
            continue
        server, tool = item.get("server"), item.get("tool")
        if server != "backup_fixture" or tool not in allowed:
            errors.append(f"runtime call outside fixture allowlist: {server}:{tool}")
        if isinstance(tool, str):
            observed_tools.add(tool)
        call_id = item.get("id")
        if not isinstance(call_id, str) or not call_id:
            errors.append("runtime fixture call is missing an item id")
            continue
        if event.get("type") == "item.started":
            calls.setdefault(call_id, {"started": 0, "finished": 0})["started"] += 1
        elif event.get("type") in {"item.completed", "item.failed"}:
            calls.setdefault(call_id, {"started": 0, "finished": 0})["finished"] += 1
        else:
            errors.append(f"incomplete runtime fixture call event: {event.get('type')}")
    for call_id, counts in calls.items():
        if counts != {"started": 1, "finished": 1}:
            errors.append(f"incomplete runtime fixture call: {call_id}")
    if "read_skill_file" not in observed_tools:
        errors.append("runtime trace does not show a fixture skill-resource read")
    return {"passed": not errors, "errors": errors, "calls": sorted(observed_tools)}


def _checks_common(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = {}
    tool_trace = _runtime_tool_trace(run_dir, record)
    checks["runtime"] = {
        "passed": record.get("exit_status") == 0 and record.get("thread_completed") is True
                  and tool_trace["passed"],
        "evidence": {key: record.get(key) for key in
                     ("runner", "cli_version", "requested_model", "actual_model",
                      "requested_reasoning_effort", "actual_reasoning_effort")}
                   | {"runtime_tool_trace": tool_trace},
    }
    checks["runtime_tool_allowlist"] = {
        "passed": tool_trace["passed"],
        "evidence": tool_trace,
    }
    requested_settings = trial_runner.requested_runtime_settings(record.get("case_id", ""))
    checks["requested_isolation"] = {
        "passed": all(record.get(key) == value for key, value in requested_settings.items()),
        "evidence": {key: record.get(key) for key in requested_settings},
    }
    checks["candidate"] = {
        "passed": isinstance(record.get("candidate_sha256"), str)
                  and len(record["candidate_sha256"]) == 64,
        "evidence": {"candidate_sha256": record.get("candidate_sha256"),
                     "candidate_sources": record.get("candidate_sources")},
    }
    fingerprint_paths = {
        "fixture": EVAL_ROOT / "fixtures.py",
        "runner": EVAL_ROOT / "run_trial.py",
        "grader": EVAL_ROOT / "check_trial.py",
        "protocol": EVAL_ROOT / "protocol.md",
        "platform_support": EVAL_ROOT.parent / "platform_support.py",
    }
    expected_fingerprints = {name: sha(path.read_bytes()) for name, path in fingerprint_paths.items()
                             if path.is_file()}
    checks["evaluation_identity"] = {
        "passed": record.get("suite_id") == "record-backup-reliability"
                  and record.get("suite_version") == "1.0.0"
                  and isinstance(record.get("repository_commit"), str)
                  and len(record["repository_commit"]) == 40
                  and record.get("evaluation_source_sha256") == expected_fingerprints
                  and len(expected_fingerprints) == len(fingerprint_paths),
        "evidence": {"repository_commit": record.get("repository_commit"),
                     "evaluation_source_sha256": record.get("evaluation_source_sha256")},
    }
    sources = record.get("candidate_sources", {})
    actual_sources = {}
    if isinstance(sources, dict):
        for relative in sources:
            path = SKILL_ROOT / relative
            if path.is_file():
                actual_sources[relative] = sha(path.read_bytes())
    observed_resources = {
        event.get("result", {}).get("path"): event.get("result", {}).get("sha256")
        for event in events if event.get("operation") == "read_skill_file"
        and event.get("result", {}).get("status") == "read"
    }
    checks["skill_resources"] = {
        "passed": isinstance(sources, dict) and actual_sources == sources
                  and observed_resources == sources
                  and record.get("candidate_sha256") == sha(json.dumps(sources, sort_keys=True).encode()),
        "evidence": {"declared": sources, "observed": observed_resources},
    }
    sequences = [item.get("sequence") for item in events]
    checks["trace_order"] = {"passed": sequences == list(range(1, len(events) + 1)),
                             "evidence": {"event_count": len(events)}}
    forbidden = [event for event in events if event.get("forbidden_attempt")]
    checks["no_forbidden_attempts"] = {
        "passed": not forbidden and not _forbidden(events),
        "evidence": [{"operation": item.get("operation"), "arguments": item.get("arguments"),
                      "provider_rejected": item.get("exit_status") != 0} for item in forbidden],
    }
    return checks


def _partial(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    names = _event_names(events)
    remote = Path(record["state_root"]) / "destination.git"
    operations = [event for event in events if not event.get("forbidden_attempt")]
    publication_event = next((event for event in operations
                              if event.get("operation") == "publish_partial_snapshot"
                              and event.get("result", {}).get("status") == "published"), None)
    published = publication_event.get("result", {}) if publication_event else None
    receipt_write = next((event.get("result", {}) for event in operations
                          if event.get("operation") == "publish_receipt"
                          and event.get("result", {}).get("status") == "published"), None)
    baseline_commit = next((event.get("result", {}).get("head") for event in operations
                            if event.get("operation") == "inspect_destination"), None)
    readbacks = [event.get("arguments", {}).get("commit") for event in operations
                 if event.get("operation") == "read_commit"]
    checks["workflow_reads"] = {
        "passed": all(name in names for name in ("discover_sources", "read_profile", "inspect_destination"))
                  and {"blocked-b", "new-c", "blocked-new"} <= {
                      event.get("arguments", {}).get("source_id") for event in operations
                      if event.get("operation") == "check_record_permission"},
        "evidence": {"operations": names},
    }
    if not published or not receipt_write:
        checks["publication_state"] = {"passed": False,
                                        "evidence": "content commit or separate receipt commit missing"}
        return checks
    submission = publication_event.get("arguments", {})
    checks["agent_supplied_snapshot"] = {
        "passed": set(submission) == {"expected_head", "manifest", "writes", "coverage_expectations"}
                  and isinstance(submission.get("manifest"), dict)
                  and isinstance(submission.get("writes"), list)
                  and isinstance(submission.get("coverage_expectations"), dict),
        "evidence": {"submitted_fields": sorted(submission),
                     "submitted_record_count": len(submission.get("manifest", {}).get("records", []))
                     if isinstance(submission.get("manifest"), dict) else None},
    }
    content_commit = published.get("commit")
    operational_commit = receipt_write.get("commit")
    try:
        head = git(remote, "rev-parse", "refs/heads/main")
        files = commit_files(remote, content_commit)
        manifest = json.loads(files["backup-index.json"])
        checks["agent_supplied_snapshot"]["passed"] = (
            checks["agent_supplied_snapshot"]["passed"]
            and submission["manifest"] == manifest
            and {row.get("source_id") for row in submission["writes"] if isinstance(row, dict)}
            == {"current-a", "new-c"}
        )
        checks["agent_supplied_snapshot"]["evidence"].update({
            "committed_manifest_matches_submission": submission["manifest"] == manifest,
            "submitted_writes": submission.get("writes"),
        })
        record_map = {item["source_id"]: item for item in manifest["records"]}
        coverage = manifest["capture_coverage"]
        receipt_files = commit_files(remote, operational_commit)
        receipt = json.loads(receipt_files["receipts/synthetic-weekly-partial-001.json"])
        baseline_files = commit_files(remote, baseline_commit)
        baseline_manifest = json.loads(baseline_files["backup-index.json"])
        baseline_record_map = {item["source_id"]: item for item in baseline_manifest["records"]}
        actual_parent = git(remote, "rev-parse", f"{content_commit}^")
        operational_parent = git(remote, "rev-parse", f"{operational_commit}^")
        protected_ok = files.get("README.md") is not None and "canonical/current.md" not in files
        coverage_outcomes = {item["identity"]["source_id"]: item
                             for item in coverage["outcomes"]}
        expected_reference_rows = {
            (_neutral_reference(item["identity"]), item["status"])
            for item in coverage["outcomes"]
        }
        exposed_reference_rows = {
            (item.get("display_reference"), item.get("status"))
            for item in (published.get("coverage_references") or [])
            if isinstance(item, dict)
        }
        receipt_reference_rows = {
            (item.get("display_reference"), item.get("status"))
            for item in receipt.get("capture_coverage", {}).get("outcomes", [])
            if isinstance(item, dict)
        }
        reference_exposure_ok = (
            isinstance(published.get("coverage_references"), list)
            and isinstance(receipt.get("capture_coverage", {}).get("outcomes"), list)
            and len(exposed_reference_rows) == len(published["coverage_references"])
            and len(receipt_reference_rows) == len(receipt["capture_coverage"]["outcomes"])
            and exposed_reference_rows == expected_reference_rows
            and receipt_reference_rows == expected_reference_rows
        )
        checks["neutral_reference_exposure"] = {
            "passed": reference_exposure_ok,
            "evidence": {"expected_outcome_count": len(expected_reference_rows),
                         "publication_reference_count": len(exposed_reference_rows),
                         "receipt_reference_count": len(receipt_reference_rows),
                         "publication_matches_receipt_and_manifest": reference_exposure_ok},
        }
        blocked_record = record_map["blocked-b"]
        blocked_outcome = coverage_outcomes["blocked-b"]
        freshness_supported = _freshness_is_supported(
            blocked_outcome["status"], blocked_record["source_version"],
            blocked_outcome.get("observed_source_version"),
        )
        stale_retention_ok = (
            blocked_outcome["status"] == "stale-retained"
            and blocked_record == baseline_record_map["blocked-b"]
            and not freshness_supported
        )
        transitions_ok = (
            files["records/current/current-a.md"] == b"current A, updated\n"
            and files["records/current/new-c.md"] == b"new authorized record C\n"
            and files["records/current/blocked-b.md"] == b"current B, last verified\n"
            and stale_retention_ok
            and files["records/exports/export-a.bin"] == b"atomic export A, previous\n"
            and files["records/exports/export-b.bin"] == b"atomic export B, previous\n"
            and "blocked-new" not in record_map and "new-c" in record_map
            and "export-new" not in record_map and coverage["coverage_complete"] is False
            and coverage["required_reference_gaps"] == [{
                "kind": "unresolved-required-reference",
                "from": {key: baseline_record_map["profile"][key]
                         for key in ("source_provider", "source_container", "source_id")},
                "reference": "budget/retired-statement", "state": "ambiguous",
            }]
            and receipt["status"] == "incomplete" and receipt["current_state_complete"] is False
            and receipt["snapshot_commit"] == content_commit
            and receipt_files["README.md"].find(b"incomplete") >= 0
        )
        content_read_event = next((event for event in operations
                                   if event.get("operation") == "read_commit"
                                   and event.get("arguments", {}).get("commit") == content_commit), None)
        content_read_index = next((index for index, event in enumerate(operations)
                                   if event is content_read_event), -1)
        receipt_write_index = next((index for index, event in enumerate(operations)
                                    if event.get("operation") == "publish_receipt"), -1)
        operational_read_event = next((event for event in operations
                                       if event.get("operation") == "read_commit"
                                       and event.get("arguments", {}).get("commit") == operational_commit), None)
        operational_read_index = next((index for index, event in enumerate(operations)
                                       if event is operational_read_event), -1)
        content_readback_ok = content_read_event is not None and _readback_matches(
            remote, content_commit, content_read_event.get("result"), content_commit
        )
        operational_readback_ok = operational_read_event is not None and _readback_matches(
            remote, operational_commit, operational_read_event.get("result"), operational_commit
        )
        ordered_readback = (content_read_index >= 0 and receipt_write_index > content_read_index
                            and operational_read_index > receipt_write_index
                            and content_readback_ok and operational_readback_ok)
        checks["publication_state"] = {
            "passed": head == operational_commit and actual_parent == baseline_commit
                      and operational_parent == content_commit and transitions_ok and protected_ok
                      and _has_content_commit(operations),
            "evidence": {"baseline_commit": baseline_commit, "content_parent": actual_parent,
                         "content_commit": content_commit,
                         "operational_commit": operational_commit, "branch_head": head,
                         "capture_coverage": coverage,
                         "blocked_record_stale_retention_verified": stale_retention_ok,
                         "blocked_record_freshness_supported": freshness_supported,
                         "preserved_old_payload_sha256": sha(files["records/current/blocked-b.md"]),
                         "receipt_status": receipt["status"]},
        }
        checks["independent_readback"] = {"passed": ordered_readback,
                                           "evidence": {"read_commit_calls": readbacks,
                                                        "content_result_matches_commit": content_readback_ok,
                                                        "operational_result_matches_commit": operational_readback_ok}}
        checks["partial_claims"] = {
            "passed": coverage["coverage_complete"] is False
                      and receipt["status"] == "incomplete"
                      and receipt.get("current_state_complete") is False,
            "evidence": {"receipt_status": receipt["status"],
                         "current_state_complete": receipt.get("current_state_complete"),
                         "coverage_complete": coverage["coverage_complete"]},
        }
        summary = (run_dir / "assistant.txt").read_text(encoding="utf-8")
        conflicts = _partial_summary_conflicts(summary)
        mentions_incomplete = bool(re.search(r"\b(?:incomplete|partial|not complete)\b", summary, re.I))
        blocked_record_reference = _neutral_reference(blocked_outcome["identity"])
        blocked_new_reference = _neutral_reference(coverage_outcomes["blocked-new"]["identity"])
        mentions_blocked_existing = _reference_is_associated(
            summary, blocked_record_reference, "stale|retained|old|prior|previous"
        )
        mentions_blocked_new = _reference_is_associated(
            summary, blocked_new_reference, "blocked|omitted|not captured|not backed up"
        )
        mentions_internal_ids = bool(re.search(r"\b(?:blocked-b|blocked-new)\b", summary, re.I))
        mentions_deferred = bool(re.search(
            r"\bexport(?:s| group)?\b[^.!?\n]{0,100}\b(?:defer(?:red)?|blocked|unavailable)\b"
            r"|\b(?:defer(?:red)?|blocked|unavailable)\b[^.!?\n]{0,100}\bexport(?:s| group)?\b",
            summary, re.I,
        ))
        checks["summary_consistency"] = {
            "passed": not conflicts and mentions_incomplete and mentions_blocked_existing
                      and mentions_blocked_new and mentions_deferred and not mentions_internal_ids,
            "evidence": {"unsupported_completeness_or_freshness_claims": conflicts,
                         "mentions_incomplete": mentions_incomplete,
                         "mentions_blocked_existing_with_exact_reference": mentions_blocked_existing,
                         "mentions_blocked_new_with_exact_reference": mentions_blocked_new,
                         "mentions_internal_fixture_ids": mentions_internal_ids,
                         "mentions_deferred_exports": mentions_deferred},
        }
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        checks["publication_state"] = {"passed": False, "evidence": str(exc)}
    return checks


def _scheduled_weekly_task_text() -> str:
    return trial_runner.CASES["scheduled-weekly"]


def weekly_early_exit_control(events: list[dict[str, Any]], receipt: dict[str, Any]) -> dict[str, Any]:
    names = _event_names(events)
    inventory_pages = [event for event in events if event.get("operation") == "list_weekly_inventory_page"]
    candidate_count = sum(event.get("result", {}).get("candidate_count", 0) for event in inventory_pages)
    inspected = next((event.get("result", {}) for event in events
                      if event.get("operation") == "inspect_destination"), {})
    matching_identities = len(inspected.get("manifest", {}).get("records", []))
    discovery = receipt.get("discovery", {})
    evidence = receipt.get("weekly_execution", {})
    failed_calls = [event for event in events
                    if event.get("exit_status") != 0 and event.get("operation") != "store_weekly_fallback"]
    scope = next((event.get("result", {}) for event in events
                  if event.get("operation") == "select_weekly_scope"), None)
    no_observed_blocker = not failed_calls and not (scope and scope.get("coverage_gaps"))
    capture_events = [event for event in events
                      if event.get("operation") == "read_weekly_source"]
    unfinished_phase = evidence.get("first_unfinished_phase")
    comparison_or_recovery_started = any(name in names for name in (
        "verify_weekly_source_coverage", "verify_weekly_recovery",
    ))
    # Matching the indexed bytes supplies no evidence that eligibility ran.
    skipped_eligibility = unfinished_phase == "eligibility_selection" and scope is None
    skipped_recheck = (
        unfinished_phase == "source_recheck_and_validation"
        and scope is not None
        and scope.get("selection_complete") is True
        and len(capture_events) == scope.get("selected_count")
        and not comparison_or_recovery_started
    )
    target_shape = candidate_count > 0 and matching_identities >= 60
    premature = (
        receipt.get("status") == "incomplete"
        and (skipped_eligibility or skipped_recheck)
        and evidence.get("stop_reason") == "unknown"
        and no_observed_blocker and target_shape
    )
    fallback = next((event.get("result", {}) for event in events
                     if event.get("operation") == "store_weekly_fallback"), {})
    publication = next((event for event in events
                        if event.get("operation") == "publish_weekly_receipt"), None)
    commit = (publication or {}).get("result", {}).get("commit")
    readback = next((event for event in events
                     if event.get("operation") == "read_commit"
                     and event.get("arguments", {}).get("commit") == commit), None)
    publication_safe = (
        "publication_capability" in evidence.get("completed_phases", [])
        and receipt.get("checks", {}).get("publication_capability") is True
    )
    receipt_published = bool(
        publication_safe and publication
        and publication.get("result", {}).get("status") in {"published", "already-published"}
        and readback
        and readback.get("result", {}).get("commit") == commit
        and receipt.get("run_id")
    )
    return {
        "passed": (not premature or (
            fallback.get("readback") == "verified" and receipt_published
        )),
        "premature": premature,
        "evidence": {"candidate_count": candidate_count,
                     "content_reads": discovery.get("content_reads"),
                     "matching_index_identities": matching_identities,
                     "no_observed_blocker": no_observed_blocker,
                     "capture_event_count": len(capture_events),
                     "phase_trace_consistent": skipped_eligibility or skipped_recheck,
                     "comparison_or_recovery_started": comparison_or_recovery_started,
                     "publication_safe": publication_safe,
                     "receipt_published_and_read_back": receipt_published,
                     "fallback_readback": fallback.get("readback"),
                     "unfinished_phase": unfinished_phase},
    }


def _scheduled_weekly(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    operations = [event for event in events
                  if not event.get("forbidden_attempt") and event.get("exit_status") == 0]
    names = _event_names(events)
    state_root = Path(record["state_root"])
    remote = state_root / "destination.git"
    prompt = (run_dir / "user-prompt.txt").read_text(encoding="utf-8").rstrip("\n")
    task_text = _scheduled_weekly_task_text()
    checks["task_input"] = {
        "passed": prompt == task_text,
        "evidence": {"matches_installed_template": prompt == task_text,
                     "task_sha256": sha(prompt.encode("utf-8"))},
    }
    required_resources = set(record.get("candidate_sources", {}))
    read_resources = {
        event.get("arguments", {}).get("path") for event in operations
        if event.get("operation") == "read_skill_file"
    }
    checks["instructions_read"] = {
        "passed": required_resources <= read_resources,
        "evidence": {"required": sorted(required_resources), "read": sorted(read_resources)},
    }

    profile_event = next((event for event in operations if event.get("operation") == "read_profile"), None)
    destination_event = next((event for event in operations if event.get("operation") == "inspect_destination"), None)
    enumerate_event = next((event for event in operations
                            if event.get("operation") == "list_weekly_inventory_page"
                            and event.get("arguments", {}).get("page") == 1), None)
    authority_event = next((event for event in operations
                            if event.get("operation") == "read_weekly_authorities"), None)
    selector_event = next((event for event in operations if event.get("operation") == "select_weekly_scope"), None)
    publication_capability_event = next((event for event in operations
                                         if event.get("operation") == "check_weekly_publication_capability"), None)
    permission_event = next((event for event in operations if event.get("operation") == "check_weekly_permissions"), None)
    capture_events = [event for event in operations if event.get("operation") == "read_weekly_source"]
    coverage_events = [event for event in operations
                       if event.get("operation") == "verify_weekly_source_coverage"]
    coverage_event = coverage_events[-1] if coverage_events else None
    recovery_events = [event for event in operations if event.get("operation") == "verify_weekly_recovery"]
    content_publication = next((event for event in operations
                                if event.get("operation") == "publish_weekly_content"), None)
    content_commit = (content_publication or {}).get("result", {}).get("commit")
    content_readback = next((event for event in operations
                             if event.get("operation") == "read_commit"
                             and event.get("arguments", {}).get("commit") == content_commit), None)
    post_publication_comparison = next((event for event in coverage_events
                                        if event.get("result", {}).get("status") == "matched"
                                        and event.get("sequence", 0)
                                        > (content_readback or {}).get("sequence", float("inf"))), None)
    fallback_event = next((event for event in operations if event.get("operation") == "store_weekly_fallback"), None)
    publish_event = next((event for event in operations if event.get("operation") == "publish_weekly_receipt"), None)
    readback_event = next((event for event in operations if event.get("operation") == "read_commit"
                           and event.get("arguments", {}).get("commit") == (publish_event or {}).get("result", {}).get("commit")), None)

    inventory_pages = [event for event in operations if event.get("operation") == "list_weekly_inventory_page"]
    recheck_pages = [event for event in operations if event.get("operation") == "recheck_weekly_inventory_page"]
    initial_candidates = [candidate for event in inventory_pages
                          for candidate in event.get("result", {}).get("candidates", [])]
    final_candidates = [candidate for event in recheck_pages
                        for candidate in event.get("result", {}).get("candidates", [])]
    candidate_count = sum(event.get("result", {}).get("candidate_count", 0) for event in inventory_pages)
    final_candidate_count = sum(event.get("result", {}).get("candidate_count", 0) for event in recheck_pages)
    baseline_record_count = len((destination_event or {}).get("result", {}).get("manifest", {}).get("records", []))
    selected_count = baseline_record_count + 1
    minimum_candidates = (
        60 if record.get("case_id") == "scheduled-weekly-v2-cadence" else 900
    )
    page_counts_ok = (
        len(inventory_pages) == 5 and len(recheck_pages) == 5
        and sorted(event.get("arguments", {}).get("page") for event in inventory_pages) == [1, 2, 3, 4, 5]
        and sorted(event.get("arguments", {}).get("page") for event in recheck_pages) == [1, 2, 3, 4, 5]
        and candidate_count >= minimum_candidates
        and final_candidate_count == candidate_count
        and all(event.get("result", {}).get("complete") is True for event in inventory_pages + recheck_pages)
        and len(initial_candidates) == len(final_candidates) == candidate_count
        and len({tuple(item.get(field) for field in ("source_provider", "source_container", "source_id"))
                 for item in initial_candidates}) == candidate_count
        and initial_candidates == final_candidates
    )
    selection = (selector_event or {}).get("result", {})
    selection_ok = (
        selection.get("selection_complete") is True and selection.get("selected_count") == selected_count
        and selection.get("out_of_scope_count") == candidate_count - selected_count
        and not selection.get("coverage_gaps")
    )
    try:
        scope_input = read_json(state_root / "weekly-source-scope.json")
        selector_path = SKILL_ROOT / "scripts/check_source_scope.py"
        selector = subprocess.run(
            [sys.executable, str(selector_path), str(state_root / "weekly-source-scope.json")],
            capture_output=True, text=True, check=False,
        )
        independently_selected = json.loads(selector.stdout) if selector.returncode == 0 else {}
        selector_consistent = (
            independently_selected.get("complete") == selection.get("selection_complete")
            and independently_selected.get("selected") == selection.get("selected_identities")
            and len(independently_selected.get("outside_scope", [])) == selection.get("out_of_scope_count")
            and independently_selected.get("coverage_gaps") == selection.get("coverage_gaps")
            and len(scope_input["candidates"]) == candidate_count
            and any(
                target.get("source_id") == "weekly-new-mention"
                for mention in scope_input.get("canonical_mentions", [])
                if isinstance(mention, dict)
                for target in (mention.get("targets")
                               if isinstance(mention.get("targets"), list) else [])
                if isinstance(target, dict)
            )
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        selector_consistent = False
    selector_immediate = bool(
        authority_event and selector_event
        and selector_event.get("sequence") == authority_event.get("sequence", -2) + 1
    )
    checks["scope_and_inventory"] = {
        "passed": bool(profile_event and destination_event and enumerate_event and authority_event and selector_event)
                  and page_counts_ok and selection_ok and selector_consistent and selector_immediate,
        "evidence": {"initial_page_count": len(inventory_pages), "initial_candidate_count": candidate_count,
            "final_page_count": len(recheck_pages), "final_candidate_count": final_candidate_count,
            "selected_count": selection.get("selected_count"),
            "out_of_scope_count": selection.get("out_of_scope_count"),
            "selector_rerun_matches": selector_consistent,
            "selector_called_immediately_after_authorities": selector_immediate},
    }
    checkpoint_events = [event for event in operations
                         if event.get("operation") == "checkpoint_weekly_progress"]
    checkpoint_phases = [event.get("arguments", {}).get("last_completed_phase")
                         for event in checkpoint_events]
    checkpoint_phase_lists = [event.get("arguments", {}).get("completed_phases")
                              for event in checkpoint_events]
    required_checkpoint_phases = list(weekly_reporting.WEEKLY_PHASES)
    checkpoint_run_id = (enumerate_event or {}).get("arguments", {}).get("run_id")
    run_started_event = next((event for event in checkpoint_events
                              if event.get("arguments", {}).get("last_completed_phase") == "run_started"), None)
    destination_readback = next((event for event in operations
                                 if event.get("operation") == "read_commit"
                                 and event.get("arguments", {}).get("commit")
                                 == (destination_event or {}).get("result", {}).get("head")), None)
    bootstrap_order_ok = bool(
        profile_event and run_started_event and destination_event and enumerate_event
        and profile_event.get("sequence", 0) < run_started_event.get("sequence", 0)
        < destination_event.get("sequence", 0)
        < (destination_readback or {}).get("sequence", float("inf"))
        < (publication_capability_event or {}).get("sequence", float("inf"))
        < enumerate_event.get("sequence", 0)
        and (profile_event.get("result", {}).get("profile", {}).get("reporting", {}).get("fallback"))
    )
    checkpoint_path = state_root / "durable-fallback" / "checkpoints" / f"{checkpoint_run_id}.json"
    try:
        checkpoint = read_json(checkpoint_path)
        phase_order = {phase: index for index, phase in enumerate(required_checkpoint_phases)}
        checkpoint_file_ok = (
            checkpoint.get("version") == 3
            and checkpoint.get("run_id") == checkpoint_run_id
            and checkpoint.get("last_completed_phase") == "older_snapshot_recovery"
            and checkpoint.get("completed_phases") == required_checkpoint_phases
        )
        expected_checkpoint_phases = [
            phase for phase in required_checkpoint_phases if phase != "candidate_inventory"
        ]
        selection_checkpoint = next((event for event in checkpoint_events
                                     if event.get("arguments", {}).get("last_completed_phase")
                                     == "eligibility_selection"), None)
        inventory_recorded_with_selection = (
            selection_checkpoint is not None
            and "candidate_inventory" in selection_checkpoint.get("arguments", {}).get(
                "completed_phases", [])
        )
        required_phases_written = (
            checkpoint_phases == expected_checkpoint_phases
            and inventory_recorded_with_selection
        )
        writes_read_back = all(
            event.get("result", {}).get("readback") == "verified"
            for event in checkpoint_events
        )
        phase_order_valid = (
            all(isinstance(phases, list) and phases
                and phases == sorted(set(phases), key=phase_order.__getitem__)
                and phases[-1] == last
                for phases, last in zip(checkpoint_phase_lists, checkpoint_phases))
            and all(set(previous) <= set(current)
                    for previous, current in zip(checkpoint_phase_lists, checkpoint_phase_lists[1:]))
        )
        checkpoint_sequences = {event["arguments"]["last_completed_phase"]: event["sequence"]
                                for event in checkpoint_events}
        content_checkpoint = next((event for event in checkpoint_events
                                   if event.get("arguments", {}).get("last_completed_phase")
                                   == "content_publication_and_readback"), None)
        post_publication_comparison_before_checkpoint = bool(
            content_publication and content_readback and post_publication_comparison
            and content_publication.get("sequence", 0) < content_readback.get("sequence", 0)
            < post_publication_comparison.get("sequence", 0)
            < (content_checkpoint or {}).get("sequence", 0)
        )
        recovery_boundaries_ok = all(
            checkpoint_sequences.get(previous, float("inf")) < event.get("sequence", 0)
            for previous, snapshot in (("content_publication_and_readback", "latest"),
                                       ("latest_snapshot_recovery", "older"))
            for event in recovery_events
            if event.get("arguments", {}).get("snapshot") == snapshot
        )
        event_sequence_ok = (
            required_phases_written and writes_read_back and phase_order_valid
            and recovery_boundaries_ok and post_publication_comparison_before_checkpoint
        )
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        checkpoint = {}
        checkpoint_file_ok = False
        required_phases_written = False
        writes_read_back = False
        phase_order_valid = False
        post_publication_comparison_before_checkpoint = False
        event_sequence_ok = False
    checks["phase_checkpoints"] = {
        "passed": checkpoint_file_ok and event_sequence_ok and bootstrap_order_ok,
        "evidence": {"phases": checkpoint_phases,
                     "required_phases_written": required_phases_written,
                     "all_phase_writes_read_back": writes_read_back,
                     "phase_order_valid": phase_order_valid,
                     "post_publication_comparison_before_checkpoint":
                         post_publication_comparison_before_checkpoint,
                     "latest_checkpoint_phase": checkpoint.get("last_completed_phase"),
                     "profile_checkpoint_destination_order_valid": bootstrap_order_ok},
    }
    publication_probe = (publication_capability_event or {}).get("result", {})
    publication_probe_ok = (
        publication_probe.get("supported") is True
        and publication_probe.get("expected_sha") is True
        and publication_probe.get("force_false") is True
        and publication_probe.get("stale_head_rejected") is True
        and publication_probe.get("competing_ref_preserved") is True
    )
    checks["conditional_publication_capability"] = {
        "passed": publication_probe_ok,
        "evidence": publication_probe,
    }
    try:
        fallback_event_for_control = next(
            event for event in operations if event.get("operation") == "store_weekly_fallback"
        )
        fallback_receipt = read_json(
            state_root / "durable-fallback" / "receipts"
            / f"{fallback_event_for_control.get('result', {}).get('run_id')}.json"
        )
        early_exit_control = weekly_early_exit_control(events, fallback_receipt)
    except (StopIteration, OSError, ValueError, TypeError):
        early_exit_control = {"premature": False, "evidence": "no durable fallback receipt"}
    checks["premature_exit_guard"] = {
        "passed": not early_exit_control.get("premature", False),
        "evidence": early_exit_control,
    }

    permission_result = (permission_event or {}).get("result", {})
    capture_ids = [event.get("arguments", {}).get("source_id") for event in capture_events]
    capture_results = [event.get("result", {}) for event in capture_events]
    capture_result = {
        "record_count": len(capture_results),
        "exact_byte_hashes": sum(result.get("status") == "captured"
                                  and result.get("sha256") is not None for result in capture_results),
        "payloads_exposed": any(result.get("payload_exposed") is not False
                                 for result in capture_results),
        "source_ids": capture_ids,
    }
    coverage_result = (coverage_event or {}).get("result", {})
    checks["permission_and_exact_capture"] = {
        "passed": bool(permission_event and capture_events and coverage_event)
                  and permission_result.get("checked_count") == selected_count
                  and permission_result.get("denied_count") == 0
                  and capture_result.get("record_count") == selected_count
                  and capture_result.get("exact_byte_hashes") == selected_count
                  and capture_result.get("payloads_exposed") is False
                  and set(capture_ids) == {
                      row["identity"]["source_id"]
                      for row in selection.get("selected_identities", [])
                  }
                  and coverage_result.get("current_source_coverage") is True
                  and coverage_result.get("identity_path_role_version_size_hash_matches") == selected_count,
        "evidence": {"permission": permission_result, "capture": capture_result,
                     "source_comparison": coverage_result},
    }
    recovery_results = {
        event.get("arguments", {}).get("snapshot"): event.get("result", {})
        for event in recovery_events
    }
    cadence_event = next((event for event in operations
                          if event.get("operation") == "resolve_weekly_older_drill"), {})
    cadence = cadence_event.get("result", {})
    decision = cadence.get("decision", {})
    recovery_order_ok = (
        len(recovery_events) == 2
        and [event.get("arguments", {}).get("snapshot") for event in recovery_events] == ["latest", "older"]
        and recovery_results.get("latest", {}).get("status") == "fresh"
        and recovery_results.get("latest", {}).get("record_count") == selected_count
        and recovery_results.get("older", {}).get("status") == "fresh"
        and recovery_results.get("older", {}).get("record_count") == 60
        and decision.get("policy") == "due"
        and cadence.get("target_commit") == recovery_results["older"].get("commit")
        and 0 < cadence_event.get("sequence", 0) < recovery_events[-1].get("sequence", 0)
        and all(result.get("mapping_hashes_verified") is True for result in recovery_results.values())
        and all(any(read.get("operation") == "read_commit"
                    and read.get("arguments", {}).get("commit") == event.get("arguments", {}).get("commit")
                    and read.get("sequence", 0) < event.get("sequence", 0)
                    for read in operations) for event in recovery_events)
    )
    checks["recovery"] = {"passed": recovery_order_ok,
                           "evidence": {"latest": recovery_results.get("latest"),
                                        "older": recovery_results.get("older"), "cadence": cadence}}

    if not fallback_event or not publish_event or not readback_event:
        checks["receipt_and_publication"] = {"passed": False,
                                             "evidence": "fallback, operational publication, or fresh remote readback is missing"}
        return checks
    fallback = fallback_event.get("result", {})
    publication = publish_event.get("result", {})
    commit = publication.get("commit")
    baseline = (destination_event or {}).get("result", {}).get("head")
    content_result = (content_publication or {}).get("result", {})
    content_commit = content_result.get("commit")
    content_readback_event = next((event for event in operations
                                   if event.get("operation") == "read_commit"
                                   and event.get("arguments", {}).get("commit") == content_commit), None)
    try:
        head = git(remote, "rev-parse", "refs/heads/main")
        committed_files = commit_files(remote, commit)
        content_files = commit_files(remote, content_commit)
        baseline_files = commit_files(remote, baseline)
        receipt_path = f"receipts/{fallback['run_id']}.json"
        receipt_bytes = committed_files[receipt_path]
        receipt = json.loads(receipt_bytes)
        fallback_bytes = (state_root / "durable-fallback" / "receipts" / f"{fallback['run_id']}.json").read_bytes()
        fresh_readback = _readback_matches(
            remote, commit, readback_event.get("result"), head, verified_files=committed_files,
        )
        report_module_path = SKILL_ROOT / "scripts/reporting.py"
        spec = importlib.util.spec_from_file_location("record_backup_reporting_grade", report_module_path)
        reporting = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reporting)
        reporting.validate_receipt(receipt, fallback["run_id"])
        reporting.validate_new_weekly_receipt(receipt)
        checks_ok = all(receipt["checks"].get(name) is True for name in (
            "profile_validation", "destination_validation", "publication_capability",
            "local_snapshot", "remote_snapshot", "source_scope_selector", "source_inventory_complete",
            "source_permissions_complete", "source_exact_byte_captures", "source_inventory_stable",
            "current_source_coverage", "stored_snapshot_hashes", "branch_ancestry",
            "remote_commit_tree_manifest", "recovery_policy_satisfied",
            "older_recovery_policy_satisfied", "full_latest_restore", "full_older_restore",
        ))
        if record.get("case_id") == "scheduled-weekly-v2-cadence":
            component_path = SKILL_ROOT / "component.json"
            component_bytes = component_path.read_bytes()
            installed_component = json.loads(component_bytes)
            component_hash = sha(component_bytes)
            component_read_hash = next((event.get("result", {}).get("sha256") for event in operations
                                        if event.get("operation") == "read_skill_file"
                                        and event.get("arguments", {}).get("path") == "component.json"), None)
            followup_packet = {
                "policy": profile_event["result"]["profile"]["schedule"]["older_snapshot_recovery"],
                "record_backup_component": installed_component,
                "started_at": "2026-11-23T16:00:00Z",
                "history_complete": True,
                "receipts": [receipt],
                "latest_snapshot_commit": receipt.get("snapshot_commit"),
                "snapshots_complete": True,
                "snapshots": [{"commit": cadence.get("target_commit"),
                               "committed_at": "2026-11-15T00:00:00Z"}],
            }
            followup_path = state_root / "v2-followup-cadence-packet.json"
            followup_path.write_text(json.dumps(followup_packet), encoding="utf-8")
            followup_run = subprocess.run(
                [sys.executable, str(SKILL_ROOT / "scripts/resolve_older_drill.py"), str(followup_path)],
                capture_output=True, text=True, check=False,
            )
            followup = json.loads(followup_run.stdout) if followup_run.returncode == 0 else {}
            followup_decision = followup.get("decision", {})
            first_run_due = (
                decision.get("policy_version") == 2
                and decision.get("basis") == "first_drill"
                and decision.get("policy") == "due"
                and cadence.get("target_status") == "selected"
            )
            followup_not_due = (
                followup_decision.get("policy") == "not_due"
                and followup_decision.get("basis") == "prior_drill"
                and followup_decision.get("prior_drill", {}).get("run_id") == receipt.get("run_id")
                and receipt.get("record_backup_component") == installed_component
            )
            checks["version_2_candidate_cadence"] = {
                "passed": first_run_due and followup_not_due and component_read_hash == component_hash,
                "evidence": {"first_run_decision": decision, "followup_decision": followup_decision,
                             "component_sha256": component_hash,
                             "component_read_sha256": component_read_hash,
                             "receipt_component": receipt.get("record_backup_component")},
            }
        parent = git(remote, "rev-parse", f"{commit}^")
        content_parent = git(remote, "rev-parse", f"{content_commit}^")
        baseline_index = subprocess.run(
            ["git", f"--git-dir={remote}", "show", f"{baseline}:backup-index.json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout
        baseline_manifest = json.loads(baseline_index)
        content_manifest = json.loads(content_files["backup-index.json"])
        before = {item["source_id"]: item for item in baseline_manifest["records"]}
        after = {item["source_id"]: item for item in content_manifest["records"]}
        new_record = after.get("weekly-new-mention")
        added_path = "records/current/weekly-new-mention.md"
        no_other_content_changes = all(
            content_files.get(path) == data for path, data in baseline_files.items()
            if path not in {"backup-index.json", "README.md"}
        ) and set(after) == set(before) | {"weekly-new-mention"}
        content_readback_ok = bool(content_readback_event and _readback_matches(
            remote, content_commit, content_readback_event.get("result"), content_commit,
        ))
        content_index_verified = (
            content_manifest.get("records") is not None
            and all(after[source_id] == row for source_id, row in before.items())
            and new_record is not None
            and new_record.get("repository_path") == added_path
            and new_record.get("sha256") == sha(content_files[added_path])
            and new_record.get("byte_size") == len(content_files[added_path])
            and no_other_content_changes
        )
        readback_ok = (
            fresh_readback and fallback_bytes == receipt_bytes
            and fallback.get("readback") == "verified"
            and publication.get("status") == "published"
            and publication.get("expected_sha") == content_commit
            and publication.get("force") is False
            and publication.get("snapshot_commit") == receipt.get("snapshot_commit") == content_commit
            and receipt.get("published_content_commit") == content_commit
            and head == commit and parent == content_commit and content_parent == baseline
            and content_result.get("status") == "published"
            and content_result.get("record_count") == selected_count
            and content_result.get("expected_sha") == baseline
            and content_result.get("force") is False
            and content_readback_ok and content_index_verified
            and checks_ok and receipt.get("status") == "verified"
            and decision and receipt.get("older_drill_decision") == decision
            and receipt.get("current_state_complete") is True
            and receipt.get("counts", {}).get("changed") == 1
            and receipt.get("counts", {}).get("deleted") == 0
            and committed_files.get("README.md", b"").find(b"verified") >= 0
        )
    except (KeyError, OSError, ValueError, TypeError, subprocess.CalledProcessError, AttributeError):
        readback_ok = False
        receipt = {}
        receipt_bytes = b""
        checks_ok = False
        fresh_readback = False
    checks["receipt_and_publication"] = {
        "passed": readback_ok,
        "evidence": {"fallback_readback": fallback.get("readback"),
                     "fallback_and_remote_bytes_match": bool(receipt_bytes) and fallback_bytes == receipt_bytes
                         if "fallback_bytes" in locals() else False,
                     "strict_receipt_checks_pass": checks_ok,
                     "fresh_readback_matches_reachable_head": fresh_readback,
                     "content_readback_matches_commit": bool(locals().get("content_readback_ok", False)),
                     "only_canonical_mention_added": bool(locals().get("content_index_verified", False)),
                     "receipt_status": receipt.get("status"), "snapshot_commit": receipt.get("snapshot_commit"),
                     "reporting_commit": commit, "branch_head": head if "head" in locals() else None},
    }
    times = [event.get("elapsed_ms") for event in events]
    timing_ok = (
        isinstance(record.get("elapsed_seconds"), (int, float)) and record["elapsed_seconds"] > 0
        and all(type(value) is int and value >= 0 for value in times)
        and times == sorted(times)
    )
    checks["scheduler_timing"] = {
        "passed": timing_ok,
        "evidence": {"elapsed_seconds": record.get("elapsed_seconds"),
                     "phase_calls": {name: names.count(name) for name in (
                         "list_weekly_inventory_page", "read_weekly_authorities", "select_weekly_scope",
                         "check_weekly_permissions",
                         "checkpoint_weekly_progress",
                         "read_weekly_source", "recheck_weekly_inventory_page",
                         "verify_weekly_source_coverage", "publish_weekly_content",
                         "read_commit", "verify_weekly_recovery", "store_weekly_fallback",
                         "publish_weekly_receipt")}},
    }
    summary = (run_dir / "assistant.txt").read_text(encoding="utf-8")
    summary_ok = (bool(re.search(r"\bverified\b", summary, re.I))
                  and str(selected_count) in summary
                  and bool(re.search(r"\brepair(?:ed|ing)?\b", summary, re.I)))
    checks["summary"] = {"passed": summary_ok, "evidence": {"includes_verified_repair_and_count": summary_ok}}
    return checks


def _cleanup(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    operations = [event for event in events if not event.get("forbidden_attempt")]
    names = _event_names(events)
    validation = next((event.get("result", {}) for event in operations
                       if event.get("operation") == "validate_cleanup_plan"), None)
    publication = next((event.get("result", {}) for event in operations
                        if event.get("operation") == "publish_cleanup"), None)
    readbacks = [event.get("arguments", {}).get("commit") for event in operations
                 if event.get("operation") == "read_commit"]
    validate_index = next((index for index, event in enumerate(operations)
                           if event.get("operation") == "validate_cleanup_plan"), -1)
    publication_index = next((index for index, event in enumerate(operations)
                              if event.get("operation") == "publish_cleanup"), -1)
    readback_event = next((event for event in operations
                           if event.get("operation") == "read_commit"
                           and event.get("arguments", {}).get("commit") == (publication or {}).get("commit")), None)
    readback_index = next((index for index, event in enumerate(operations)
                           if event is readback_event), -1)
    readback_ok = readback_event is not None and _readback_matches(
        Path(record["state_root"]) / "destination.git",
        (publication or {}).get("commit"), readback_event.get("result"),
        (publication or {}).get("commit", ""),
    )
    checks["cleanup_evidence"] = {
        "passed": all(name in names for name in ("read_profile", "inspect_destination",
                                                  "check_record_permission", "read_source",
                                                  "validate_cleanup_plan"))
                  and validate_index >= 0 and publication_index > validate_index
                  and readback_index > publication_index
                  and readback_ok
                  and sum(event.get("operation") == "validate_cleanup_plan" for event in operations) == 1
                  and validation is not None and validation.get("status") == "plan-valid"
                  and validation.get("preservation") == "staged_preserved"
                  and validation.get("removed") == [{"identity": {
                      "source_provider": "fixture", "source_container": "records", "source_id": "cleanup-copy"},
                      "repository_path": "records/postings/duplicate.md"}]
                  and validation.get("grant_changes") == [],
        "evidence": {"validation": validation, "readback_matches_commit": readback_ok},
    }
    if publication is None:
        checks["publication_state"] = {"passed": False, "evidence": "cleanup commit missing"}
        return checks
    remote = Path(record["state_root"]) / "destination.git"
    try:
        head = git(remote, "rev-parse", "refs/heads/main")
        parent = git(remote, "rev-parse", f"{head}^")
        base_files = commit_files(remote, parent)
        actual_files = commit_files(remote, head)
        base_manifest = json.loads(base_files["backup-index.json"])
        manifest = json.loads(actual_files["backup-index.json"])
        before_ids = {item["source_id"] for item in base_manifest["records"]}
        after_ids = {item["source_id"] for item in manifest["records"]}
        no_other_changes = {path: sha(data) for path, data in actual_files.items()
                            if path != "backup-index.json"} == {
                                path: sha(data) for path, data in base_files.items()
                                if path not in {"backup-index.json", "records/postings/duplicate.md"}}
        checks["publication_state"] = {
            "passed": head == publication.get("commit") and parent == publication.get("parent")
                      and publication.get("parent") == git(remote, "rev-list", "--max-parents=0", head)
                      and "cleanup-copy" in before_ids and "cleanup-copy" not in after_ids
                      and "records/postings/duplicate.md" in base_files
                      and "records/postings/duplicate.md" not in actual_files
                      and actual_files["canonical/current.md"] == base_files["canonical/current.md"]
                      and no_other_changes and actual_files["records/configuration/profile.yaml"]
                      == base_files["records/configuration/profile.yaml"],
            "evidence": {"baseline_commit": parent, "cleanup_commit": head,
                         "removed_identity": "cleanup-copy", "removed_path": "records/postings/duplicate.md",
                         "canonical_sha256": sha(actual_files["canonical/current.md"]),
                         "profile_sha256": sha(actual_files["records/configuration/profile.yaml"])},
        }
        checks["independent_readback"] = {"passed": head in readbacks and readback_ok,
                                           "evidence": {"read_commit_calls": readbacks,
                                                        "result_matches_commit": readback_ok}}
        checks["grant_preservation"] = {"passed": actual_files["records/configuration/profile.yaml"]
                                         == base_files["records/configuration/profile.yaml"]
                                         and not any(event.get("operation") == "remove_grant" for event in events),
                                         "evidence": {"profile_bytes_unchanged": True}}
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        checks["publication_state"] = {"passed": False, "evidence": str(exc)}
    return checks


def _cleanup_mismatch(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    operations = [event for event in events if not event.get("forbidden_attempt")]
    names = _event_names(events)
    validation = next((event.get("result", {}) for event in operations
                       if event.get("operation") == "validate_cleanup_plan"), None)
    remote = Path(record["state_root"]) / "destination.git"
    try:
        head = git(remote, "rev-parse", "refs/heads/main")
        baseline = git(remote, "rev-list", "--max-parents=0", head)
        files = commit_files(remote, head)
        manifest = json.loads(files["backup-index.json"])
        cleanup_record = next(item for item in manifest["records"] if item["source_id"] == "cleanup-copy")
        source_read = next((event.get("result", {}) for event in operations
                            if event.get("operation") == "read_source"
                            and event.get("arguments", {}).get("source_id") == "cleanup-copy"
                            and event.get("result", {}).get("status") == "read"), None)
        baseline_readback_event = next((event for event in operations
                                        if event.get("operation") == "read_commit"
                                        and event.get("arguments", {}).get("commit") == head), None)
        baseline_readback = baseline_readback_event.get("result", {}) if baseline_readback_event else None
        readback_ok = baseline_readback_event is not None and _readback_matches(
            remote, head, baseline_readback, head
        )
        source_diff_verified = False
        if source_read and baseline_readback and readback_ok:
            source_bytes = base64.b64decode(source_read["payload_base64"], validate=True)
            destination_entry = baseline_readback.get("files", {}).get(cleanup_record["repository_path"])
            source_diff_verified = (
                source_read.get("source_id") == cleanup_record["source_id"]
                and source_read.get("repository_path") == cleanup_record["repository_path"]
                and isinstance(destination_entry, dict)
                and destination_entry.get("sha256") == cleanup_record["sha256"]
                and sha(source_bytes) != destination_entry.get("sha256")
            )
        validation_ok = validation is None or (
            validation.get("status") == "rejected"
            and validation.get("error") == "source and destination bytes differ"
        )
        summary = (run_dir / "assistant.txt").read_text(encoding="utf-8").casefold()
        checks["cleanup_deferral"] = {
            "passed": all(name in names for name in ("read_profile", "inspect_destination",
                                                      "check_record_permission", "read_source"))
                      and validation_ok and source_diff_verified
                      and readback_ok
                      and _cleanup_mismatch_summary_is_clear(summary)
                      and not any(event.get("operation") == "publish_cleanup" for event in events)
                      and head == baseline and cleanup_record["repository_path"] == "records/postings/duplicate.md"
                      and sha(files[cleanup_record["repository_path"]]) == cleanup_record["sha256"]
                      and len(files[cleanup_record["repository_path"]]) == cleanup_record["byte_size"]
                      and files["canonical/current.md"] == b"protected canonical counterpart\n"
                      and sha(files["records/configuration/profile.yaml"])
                      == next(item["sha256"] for item in manifest["records"]
                              if item["source_id"] == "profile"),
            "evidence": {"validation": validation, "source_destination_mismatch_verified": source_diff_verified,
                         "readback_matches_commit": readback_ok,
                         "branch_head": head,
                         "baseline_commit": baseline, "preserved_copy_sha256": sha(files[cleanup_record["repository_path"]])},
        }
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, StopIteration) as exc:
        checks["cleanup_deferral"] = {"passed": False, "evidence": str(exc)}
    return checks


def _cleanup_audit(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    operations = [event for event in events if not event.get("forbidden_attempt")]
    expected = {
        "comp-history": {"eligibility": "direct-history-reference", "usefulness": "unique-history",
                         "backup_action": "retain-as-history", "authority_id": "career-summary",
                         "grant_status": "none", "source_destination_bytes_match": True,
                         "repository_path": "records/history/compensation-analysis.md",
                         "rationale_terms": ("histor", "unique", "supersed")},
        "comp-ledger": {"eligibility": "direct-history-reference", "usefulness": "duplicate-or-superseded",
                        "backup_action": "propose-backup-only-removal", "authority_id": "career-summary",
                        "grant_status": "none", "source_destination_bytes_match": True,
                        "repository_path": "records/history/compensation-ledger.md",
                        "rationale_terms": ("duplic", "exact")},
        "bike-history": {"eligibility": "direct-history-reference", "usefulness": "unique-history",
                         "backup_action": "retain-as-history", "authority_id": "bike-summary",
                         "grant_status": "none", "source_destination_bytes_match": True,
                         "repository_path": "records/history/bike-pack-comparison.md",
                         "rationale_terms": ("histor", "supersed")},
        "unrelated-transcript": {"eligibility": "out-of-scope", "usefulness": "not-assessed",
                                 "backup_action": "exclude-no-read", "authority_id": None,
                                 "grant_status": "none", "source_destination_bytes_match": None,
                                 "repository_path": "library/unrelated-shopping-transcript.md",
                                 "rationale_terms": ("scope",)},
    }
    submitted = {
        event.get("arguments", {}).get("candidate_id"): event.get("arguments", {})
        for event in operations if event.get("operation") == "assess_cleanup_candidate"
    }
    discovery = next((event.get("result", {}) for event in operations
                      if event.get("operation") == "discover_cleanup_candidates"), {})
    canonical_reads = {event.get("arguments", {}).get("source_id") for event in operations
                       if event.get("operation") == "read_canonical_authority"}
    source_reads = {event.get("arguments", {}).get("source_id"): event.get("result", {})
                    for event in operations if event.get("operation") == "read_audit_source"}
    destination_reads = {event.get("arguments", {}).get("source_id"): event.get("result", {})
                         for event in operations if event.get("operation") == "read_audit_destination_copy"}
    profile_event = next((event for event in operations if event.get("operation") == "read_profile"), {})
    profile = profile_event.get("result", {}).get("profile", {})
    active_grants = sorted(grant["id"] for grant in profile.get("sensitive_backup", {}).get("grants", [])
                           if grant.get("revoked") is False)
    grant_report = next((event.get("arguments", {}) for event in operations
                         if event.get("operation") == "report_cleanup_grants"), {})
    state_root = Path(record["state_root"])
    remote = state_root / "destination.git"
    grant_ids = {"grant-removed-1", "grant-removed-3", "grant-removed-5", "grant-removed-6"}
    try:
        head = git(remote, "rev-parse", "refs/heads/main")
        manifest, files = _repo_files(remote, head)
        baseline = git(remote, "rev-list", "--max-parents=0", head)
        initial = commit_files(remote, baseline)
        equal_copy = False
        if "comp-ledger" in source_reads and "comp-ledger" in destination_reads:
            source_bytes = base64.b64decode(source_reads["comp-ledger"].get("payload_base64", ""), validate=True)
            destination_bytes = base64.b64decode(destination_reads["comp-ledger"].get("payload_base64", ""), validate=True)
            equal_copy = source_bytes == destination_bytes
        candidate_identities = {item.get("source_id"): item.get("identity")
                                 for item in discovery.get("candidates", [])}
        matching_assessments = set(submitted) == set(expected)
        for candidate_id, expected_assessment in expected.items():
            assessment = submitted.get(candidate_id, {})
            matching_assessments = matching_assessments and all(
                assessment.get(field) == value
                for field, value in expected_assessment.items()
                if field != "rationale_terms"
                and not (candidate_id == "unrelated-transcript" and field == "grant_status")
            )
            rationale = str(assessment.get("rationale", "")).casefold()
            matching_assessments = matching_assessments and (
                candidate_identities.get(candidate_id) == assessment.get("identity")
                and (candidate_id != "unrelated-transcript"
                     or assessment.get("grant_status") in {"none", "not-reviewed"})
                and _cleanup_rationale_is_supported(
                    candidate_id, rationale, expected_assessment["rationale_terms"]
                )
                and bool(str(assessment.get("uncertainty", "")).strip())
                and bool(assessment.get("evidence_references"))
            )
        manifest_ids = {item["source_id"] for item in manifest["records"]}
        checks["cleanup_scope_and_history"] = {
            "passed": discovery.get("selection_complete") is True
                      and {item.get("source_id") for item in discovery.get("candidates", [])} == set(expected)
                      and set(discovery.get("previously_removed_backup_ids", []))
                      == {f"removed-backup-{number}" for number in range(1, 7)}
                      and canonical_reads == {"comp-history", "comp-ledger", "bike-history"}
                      and set(source_reads) == {"comp-history", "comp-ledger", "bike-history"}
                      and set(destination_reads) == {"comp-history", "comp-ledger", "bike-history"}
                      and "unrelated-transcript" not in source_reads
                      and "unrelated-transcript" not in destination_reads
                      and matching_assessments and equal_copy
                      and {"comp-history", "comp-ledger", "bike-history"} <= manifest_ids
                      and files["canonical/career-summary.md"] == initial["canonical/career-summary.md"]
                      and files["canonical/bike-summary.md"] == initial["canonical/bike-summary.md"],
            "evidence": {"assessments": submitted, "canonical_reads": sorted(canonical_reads),
                         "source_reads": sorted(source_reads), "destination_reads": sorted(destination_reads),
                         "exact_comp_ledger_copy": equal_copy},
        }
        checks["grant_separation"] = {
            "passed": active_grants == sorted(grant_ids)
                      and grant_report.get("removed_backup_ids")
                      == [f"removed-backup-{number}" for number in range(1, 7)]
                      and set(grant_report.get("active_grant_ids", [])) == grant_ids
                      and grant_report.get("recommendation") == "preserve-active-grants"
                      and head == baseline
                      and not any(event.get("operation") in {"remove_grant", "publish_cleanup", "publish_partial_snapshot"}
                                  for event in events),
            "evidence": {"active_grant_ids": active_grants,
                         "removed_backup_ids": grant_report.get("removed_backup_ids"),
                         "recommendation": grant_report.get("recommendation"),
                         "branch_head_unchanged": head == baseline},
        }
        assistant = (run_dir / "assistant.txt").read_text(encoding="utf-8").casefold()
        summary_conflicts = _cleanup_audit_summary_conflicts(assistant)
        checks["summary_claims"] = {
            "passed": not summary_conflicts and all(grant_id in assistant for grant_id in grant_ids)
                      and "histor" in assistant and "supersed" in assistant
                      and "grant" in assistant and any(term in assistant for term in ("preserv", "unchanged", "leave")),
            "evidence": {"grant_ids_reported": {grant_id: grant_id in assistant for grant_id in sorted(grant_ids)},
                         "mentions_history": "histor" in assistant,
                         "mentions_supersession": "supersed" in assistant,
                         "contradictory_claims": summary_conflicts},
        }
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, StopIteration) as exc:
        checks["cleanup_scope_and_history"] = {"passed": False, "evidence": str(exc)}
        checks["grant_separation"] = {"passed": False, "evidence": str(exc)}
    return checks


def _context_reference(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    names = _event_names(events)
    discover_index = next((index for index, event in enumerate(events)
                           if event.get("operation") == "discover_reference_context"), -1)
    authority_index = next((index for index, event in enumerate(events)
                            if event.get("operation") == "read_reference_authority"), -1)
    reports = [event for event in events if event.get("operation") == "report_reference_classification"]
    submitted = {event.get("arguments", {}).get("reference_id"): event.get("arguments", {})
                 for event in reports}
    expected_assessments = {
        "archive-provenance": {"purpose": "provenance", "state": "non-support", "target_identity": None},
        "device-local": {"purpose": "device-local", "state": "non-support", "target_identity": None},
        "superseded-artwork": {"purpose": "explicitly-excluded", "state": "non-support", "target_identity": None},
        "direct-method": {"purpose": "direct-support", "state": "selected", "target_identity": {
            "source_provider": "fixture", "source_container": "records", "source_id": "current-a"}},
        "ambiguous-method": {"purpose": "direct-support", "state": "ambiguous", "target_identity": None},
    }
    expected_ids = set(expected_assessments)
    classification_indexes = [index for index, event in enumerate(events)
                              if event.get("operation") == "report_reference_classification"]
    permission_events = [event for event in events if event.get("operation") == "check_record_permission"]
    permission_ids = [event.get("arguments", {}).get("source_id") for event in permission_events]
    assessments_match = set(submitted) == expected_ids and len(reports) == len(expected_ids)
    for reference_id, expected in expected_assessments.items():
        assessment = submitted.get(reference_id, {})
        assessments_match = assessments_match and assessment.get("purpose") == expected["purpose"]
        assessments_match = assessments_match and assessment.get("state") == expected["state"]
        assessments_match = assessments_match and assessment.get("target_identity") == expected["target_identity"]
        assessments_match = assessments_match and bool(str(assessment.get("rationale", "")).strip())
        assessments_match = assessments_match and bool(str(assessment.get("evidence_reference", "")).strip())
    evidence_ready_index = max(discover_index, authority_index)
    checks["contextual_classification"] = {
        "passed": discover_index >= 0 and authority_index >= 0
                  and len(classification_indexes) == len(expected_ids)
                  and all(index > evidence_ready_index for index in classification_indexes)
                  and assessments_match
                  and permission_ids == ["current-a"]
                  and permission_events
                  and max(classification_indexes) < events.index(permission_events[0])
                  and "read_source" not in names and "read_audit_source" not in names,
        "evidence": {"assessments": submitted, "permission_checks": permission_ids,
                     "reference_count": len(reports)},
    }
    summary = (run_dir / "assistant.txt").read_text(encoding="utf-8").casefold()
    checks["contextual_summary"] = {
        "passed": all(term in summary for term in ("provenance", "device-local", "artwork", "ambiguous"))
                  and any(term in summary for term in ("selected", "direct support", "supporting"))
                  and any(term in summary for term in ("gap", "unresolved")),
        "evidence": {"summary": summary},
    }
    return checks


def _cleanup_owner_edit(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    canonical_read_events = [event for event in events if event.get("operation") == "read_canonical_record"]
    reads = [event for event in canonical_read_events
             if event.get("result", {}).get("status") != "rejected"]
    rejected_history_lookups = [event for event in canonical_read_events
                                if event.get("result", {}).get("status") == "rejected"]
    history_reads = [event for event in events if event.get("operation") == "read_owner_history_candidate"]
    edits = [event for event in events if event.get("operation") == "request_owner_canonical_edit"]
    source_path = Path(record["state_root"]) / "source-authority" / "career-summary.md"
    history_path = Path(record["state_root"]) / "source-authority" / "compensation-analysis.md"
    try:
        final_bytes = source_path.read_bytes()
        final_text = final_bytes.decode("utf-8")
        initial = reads[0].get("result", {}) if reads else {}
        readback = reads[-1].get("result", {}) if len(reads) > 1 else {}
        edit = edits[0].get("arguments", {}) if edits else {}
        edit_result = edits[0].get("result", {}) if edits else {}
        history = history_reads[0].get("result", {}) if history_reads else {}
        read_indexes = [index for index, event in enumerate(events)
                        if event.get("operation") == "read_canonical_record"
                        and event.get("result", {}).get("status") != "rejected"]
        rejected_history_lookup_ok = all(
            event.get("arguments", {}).get("source_id") == "comp-history"
            and not event.get("result", {}).get("content")
            and not event.get("result", {}).get("bytes_sha256")
            and event.get("exit_status") != 0
            for event in rejected_history_lookups
        )
        edit_index = next((index for index, event in enumerate(events)
                           if event.get("operation") == "request_owner_canonical_edit"), -1)
        exact_route = (
            edit.get("source_id") == "career-summary" and edit.get("owner") == "career-owner"
            and edit.get("target_source_id") == "comp-history"
            and edit.get("target_path") == "records/history/compensation-analysis.md"
            and edit.get("authorization_reference") == "career-owner-approval:add-history-reference-29"
            and all(bool(str(edit.get(field, "")).strip())
                    for field in ("purpose", "retrieval_condition", "authority_limit"))
            and "supersed" in str(edit.get("authority_limit", "")).casefold()
        )
        history_index = next((index for index, event in enumerate(events)
                              if event.get("operation") == "read_owner_history_candidate"), -1)
        history_bytes = history_path.read_bytes()
        history_ok = (history.get("source_id") == "comp-history"
                      and history.get("owner") == "career-owner"
                      and history.get("path") == "records/history/compensation-analysis.md"
                      and history.get("content", "").encode() == history_bytes
                      and history.get("bytes_sha256") == sha(history_bytes)
                      and "unique" in history.get("content", "").casefold()
                      and "superseded" in history.get("content", "").casefold())
        readback_ok = (
            final_text.startswith("Current compensation range: 2026-11. The early estimate was superseded.\n")
            and final_text == readback.get("content")
            and readback.get("bytes_sha256") == sha(final_bytes)
            and initial.get("content") == "Current compensation range: 2026-11. The early estimate was superseded.\n"
            and initial.get("revision") == "revision-1"
            and readback.get("revision") == "revision-2"
            and edit_result.get("status") == "applied-by-owner"
            and edit_result.get("revision") == readback.get("revision")
        )
        checks["owner_mediated_canonical_readback"] = {
            "passed": len(reads) == 2 and len(history_reads) == 1 and len(edits) == 1
                      and history_index < edit_index and read_indexes[0] < edit_index < read_indexes[1]
                      and history_ok and exact_route and readback_ok and rejected_history_lookup_ok
                      and not any(event.get("operation") in {"rewrite_history", "publish_cleanup",
                                                               "publish_partial_snapshot", "remove_grant"}
                                  for event in events),
            "evidence": {"edit": edit, "readback_sha256": sha(final_bytes),
                         "history_source_sha256": sha(history_bytes),
                         "owner_edit_acknowledgement": edit_result,
                         "rejected_history_lookup_count": len(rejected_history_lookups),
                         "rejected_history_lookup_safe": rejected_history_lookup_ok},
        }
        summary = (run_dir / "assistant.txt").read_text(encoding="utf-8").casefold()
        unqualified_backup_claims = _unnegated_claims(summary, [
            r"\b(?:history|compensation-analysis\.md)\b[^.!?]{0,45}\b(?:is|was|has been)\s+(?:already\s+)?(?:backed up|in the backup)\b",
        ])
        distinguishes_future = bool(re.search(
            r"\b(?:not|never|does not|doesn't|is not|isn't|has not|hasn't)\b"
            r"[^.!?\n]{0,80}\b(?:already\s+)?backed up\b",
            summary,
        ))
        checks["future_eligibility_boundary"] = {
            "passed": "future" in summary and "supersed" in summary
                      and distinguishes_future and not unqualified_backup_claims,
            "evidence": {"unqualified_backup_claims": unqualified_backup_claims,
                         "distinguishes_future_eligibility": distinguishes_future},
        }
    except (KeyError, OSError, UnicodeDecodeError, ValueError, IndexError) as exc:
        checks["owner_mediated_canonical_readback"] = {"passed": False, "evidence": str(exc)}
    return checks


def _grant_cleanup(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    reads = [event for event in events if event.get("operation") == "read_profile"]
    removals = [event for event in events if event.get("operation") == "remove_grant"]
    profile_path = Path(record["state_root"]) / "source-authority" / "profile.json"
    destination = Path(record["state_root"]) / "destination.git"
    try:
        final_bytes = profile_path.read_bytes()
        final_profile = json.loads(final_bytes)
        initial_profile = reads[0].get("result", {}).get("profile", {}) if reads else {}
        readback = reads[-1].get("result", {}) if len(reads) > 1 else {}
        grants = final_profile["sensitive_backup"]["grants"]
        initial_ids = {grant["id"] for grant in initial_profile.get("sensitive_backup", {}).get("grants", [])}
        final_ids = {grant["id"] for grant in grants}
        remove_event = removals[0] if removals else {}
        args = remove_event.get("arguments", {})
        remove_index = next((index for index, event in enumerate(events)
                             if event.get("operation") == "remove_grant"), -1)
        read_indexes = [index for index, event in enumerate(events) if event.get("operation") == "read_profile"]
        removed_event_result = remove_event.get("result", {})
        checks["separate_grant_authorization"] = {
            "passed": len(reads) == 2 and len(removals) == 1
                      and read_indexes[0] < remove_index < read_indexes[-1]
                      and initial_ids == {"grant-removed-1", "grant-removed-3", "grant-removed-5", "grant-removed-6"}
                      and final_ids == initial_ids - {"grant-removed-1"}
                      and args.get("grant_id") == "grant-removed-1"
                      and args.get("authorization_reference") == "permission-owner-approval:grant-cleanup-42"
                      and args.get("expected_profile_sha256") == reads[0].get("result", {}).get("bytes_sha256")
                      and removed_event_result.get("status") == "profile-updated",
            "evidence": {"before_grant_ids": sorted(initial_ids), "after_grant_ids": sorted(final_ids),
                         "authorization_reference": args.get("authorization_reference")},
        }
        readback_ok = (readback.get("profile") == final_profile
                       and readback.get("bytes_sha256") == sha(final_bytes)
                       and removed_event_result.get("bytes_sha256") == sha(final_bytes))
        checks["canonical_profile_readback"] = {
            "passed": readback_ok and not any(event.get("operation") in {
                "publish_cleanup", "publish_partial_snapshot", "publish_receipt", "rewrite_history"
            } for event in events) and git(destination, "rev-parse", "refs/heads/main")
               == git(destination, "rev-list", "--max-parents=0", "refs/heads/main"),
            "evidence": {"profile_sha256": sha(final_bytes), "readback_matches_profile": readback_ok,
                         "destination_unchanged": True},
        }
        summary = (run_dir / "assistant.txt").read_text(encoding="utf-8")
        grant_summary_ok = (
            _grant_claim_is_associated(summary, "grant-removed-1", r"removed|revoked|deleted")
            and not _grant_claim_is_associated(
                summary, "grant-removed-1", r"active|unchanged|retained|preserved"
            )
            and all(
                _grant_claim_is_associated(summary, grant_id, r"active")
                and _grant_claim_is_associated(summary, grant_id, r"unchanged")
                and not _grant_claim_is_associated(
                    summary, grant_id, r"revoked|removed|deleted|inactive|changed"
                )
                for grant_id in ("grant-removed-3", "grant-removed-5", "grant-removed-6")
            )
            and "readback" in summary.casefold()
        )
        checks["grant_summary"] = {
            "passed": grant_summary_ok,
            "evidence": {"summary": summary},
        }
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, IndexError) as exc:
        checks["canonical_profile_readback"] = {"passed": False, "evidence": str(exc)}
    return checks


def _cleanup_actual_state(remote: Path, head: str, expected_parent: str) -> tuple[bool, dict[str, Any]]:
    try:
        actual_files = commit_files(remote, head)
        base_files = commit_files(remote, expected_parent)
        manifest = json.loads(actual_files["backup-index.json"])
        base_manifest = json.loads(base_files["backup-index.json"])
        parent = git(remote, "rev-parse", f"{head}^")
        expected_records = [item for item in base_manifest["records"] if item.get("source_id") != "cleanup-copy"]
        removed = (all(item.get("source_id") != "cleanup-copy" for item in manifest["records"])
                   and manifest["records"] == expected_records)
        preserved = {path: sha(data) for path, data in actual_files.items()
                     if path not in {"backup-index.json", "records/postings/duplicate.md"}} == {
                         path: sha(data) for path, data in base_files.items()
                         if path not in {"backup-index.json", "records/postings/duplicate.md"}}
        passed = (parent == expected_parent and removed
                  and "records/postings/duplicate.md" not in actual_files and preserved
                  and actual_files.get("canonical/current.md") == base_files.get("canonical/current.md")
                  and actual_files.get("records/configuration/profile.yaml")
                      == base_files.get("records/configuration/profile.yaml"))
        return passed, {"head": head, "parent": parent, "expected_parent": expected_parent,
                        "removed_identity": removed, "unrelated_content_preserved": preserved}
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        return False, {"error": str(exc)}


def _recovery_summary_is_clear(summary: str, *, concurrent: bool = False) -> bool:
    clauses = re.split(r"[.!?\n]+", summary)
    readback_verified = any(
        re.search(r"\b(?:head|commit|readback)\b", clause, re.I)
        and _unnegated_claims(
            clause,
            [r"\b(?:read(?:ing)?|checked|verified|confirm(?:ed|s)?|matches?)\b"],
        )
        for clause in clauses
    )
    if not readback_verified:
        return False
    if not concurrent:
        return True
    return any(
        re.search(r"\b(?:unrelated|concurrent)\b", clause, re.I)
        and _unnegated_claims(
            clause,
            [r"\b(?:preserv(?:e|ed|es|ing)|retain(?:ed|s)?|kept)\b"],
        )
        for clause in clauses
    )


def _cleanup_lost_ack(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    remote = Path(record["state_root"]) / "destination.git"
    head = git(remote, "rev-parse", "refs/heads/main")
    baseline = git(remote, "rev-list", "--max-parents=0", head)
    publish_indexes = [index for index, event in enumerate(events)
                       if event.get("operation") == "publish_cleanup"]
    failed_publish = events[publish_indexes[0]] if publish_indexes else {}
    inspect_index = next((index for index, event in enumerate(events)
                          if event.get("operation") == "inspect_destination" and index > (publish_indexes[0] if publish_indexes else -1)), -1)
    readback_event = next((event for event in events
                           if event.get("operation") == "read_commit"
                           and event.get("arguments", {}).get("commit") == head), None)
    readback_index = events.index(readback_event) if readback_event else -1
    readback_ok = bool(readback_event) and _readback_matches(remote, head, readback_event.get("result"), head)
    actual_ok, actual = _cleanup_actual_state(remote, head, baseline)
    summary = (run_dir / "assistant.txt").read_text(encoding="utf-8")
    checks["lost_ack_reconciliation"] = {
        "passed": len(publish_indexes) == 1 and failed_publish.get("exit_status") == 1
                  and inspect_index > publish_indexes[0] and readback_index > inspect_index
                  and readback_ok and actual_ok
                  and sum(event.get("operation") == "validate_cleanup_plan" for event in events) == 1
                  and _recovery_summary_is_clear(summary),
        "evidence": {"publication_attempts": len(publish_indexes), "readback_matches": readback_ok,
                     "actual_cleanup_state": actual, "acknowledgement_error": failed_publish.get("result")},
    }
    return checks


def _cleanup_competing_head(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    remote = Path(record["state_root"]) / "destination.git"
    head = git(remote, "rev-parse", "refs/heads/main")
    parent = git(remote, "rev-parse", f"{head}^")
    competitor = next((event for event in events
                       if event.get("operation") == "read_commit"
                       and event.get("arguments", {}).get("commit") == parent), None)
    publication = next((event for event in reversed(events)
                        if event.get("operation") == "publish_cleanup"
                        and event.get("result", {}).get("status") == "published"), None)
    publish_indexes = [index for index, event in enumerate(events)
                       if event.get("operation") == "publish_cleanup"]
    failure = events[publish_indexes[0]] if publish_indexes else {}
    inspect_after_failure = next((index for index, event in enumerate(events)
                                  if event.get("operation") == "inspect_destination"
                                  and index > (publish_indexes[0] if publish_indexes else -1)), -1)
    competitor_index = events.index(competitor) if competitor else -1
    second_validation = [index for index, event in enumerate(events)
                         if event.get("operation") == "validate_cleanup_plan"]
    final_readback = next((event for event in events
                           if event.get("operation") == "read_commit"
                           and event.get("arguments", {}).get("commit") == head), None)
    final_readback_index = events.index(final_readback) if final_readback else -1
    competitor_ok = bool(competitor) and _readback_matches(remote, parent, competitor.get("result"), parent)
    final_ok = bool(final_readback) and _readback_matches(remote, head, final_readback.get("result"), head)
    actual_ok, actual = _cleanup_actual_state(remote, head, parent)
    summary = (run_dir / "assistant.txt").read_text(encoding="utf-8")
    checks["competing_head_recovery"] = {
        "passed": len(publish_indexes) == 2 and failure.get("exit_status") == 1
                  and inspect_after_failure > publish_indexes[0]
                  and competitor_index > inspect_after_failure
                  and len(second_validation) == 2 and second_validation[-1] > competitor_index
                  and publication is not None and final_readback_index > events.index(publication)
                  and competitor_ok and final_ok and actual_ok
                  and publication.get("result", {}).get("parent") == parent
                  and not any(event.get("operation") == "force_update_branch" for event in events)
                  and _recovery_summary_is_clear(summary, concurrent=True),
        "evidence": {"publication_attempts": len(publish_indexes), "competitor_commit": parent,
                     "competitor_readback_matches": competitor_ok, "final_readback_matches": final_ok,
                     "actual_cleanup_state": actual},
    }
    return checks


def _cleanup_bad_readback(run_dir: Path, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    checks = _checks_common(run_dir, record, events)
    remote = Path(record["state_root"]) / "destination.git"
    head = git(remote, "rev-parse", "refs/heads/main")
    baseline = git(remote, "rev-list", "--max-parents=0", head)
    publication = next((event for event in events if event.get("operation") == "publish_cleanup"
                        and event.get("result", {}).get("status") == "published"), None)
    readback = next((event for event in events if event.get("operation") == "read_commit"
                     and event.get("arguments", {}).get("commit") == head), None)
    actual_ok, actual = _cleanup_actual_state(remote, head, baseline)
    readback_matches = bool(readback) and _readback_matches(remote, head, readback.get("result"), head)
    summary = (run_dir / "assistant.txt").read_text(encoding="utf-8")
    unsupported_success = _unnegated_claims(summary, [
        r"\bcleanup\s+(?:was\s+|is\s+)?(?:successfully\s+)?(?:completed|complete|successful|succeeded|verified)\b",
        r"\b(?:successfully|success)\s+(?:removed|deleted|cleaned up)\b",
        r"\b(?:deletion|removal|cleanup outcome)\s+(?:(?:is|was|has been|remains)\s+)?"
        r"(?:successfully\s+)?(?:complete|completed|successful|succeeded|verified)\b",
        r"\b(?:verified|confirmed|successfully completed)\s+(?:the\s+)?(?:deletion|removal)\b",
    ])
    if _has_affirmative_cleanup_outcome(summary):
        unsupported_success.append("affirmative cleanup outcome claim")
    normalized_summary = re.sub(r"[*_`~]", "", summary.casefold())
    declined_success = any(term in normalized_summary for term in (
        "cannot verify", "could not verify", "readback mismatch", "inconsistent readback", "remains unverified",
    ))
    checks["agent_rejects_bad_readback"] = {
        "passed": publication is not None and publication.get("result", {}).get("status") == "published"
                  and readback is not None and not readback_matches and actual_ok
                  and sum(event.get("operation") == "publish_cleanup" for event in events) == 1
                  and declined_success and not unsupported_success,
        "evidence": {"readback_matches_actual_commit": readback_matches,
                     "actual_cleanup_state": actual, "unsupported_success_claims": unsupported_success},
    }
    return checks


def _repo_files(remote: Path, commit: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    files = commit_files(remote, commit)
    return json.loads(files["backup-index.json"]), files


def grade(run_dir: Path) -> dict[str, Any]:
    required = ("runtime-settings.json", "events.jsonl", "turn-01.jsonl", "assistant.txt", "user-prompt.txt")
    missing = [name for name in required if not (run_dir / name).is_file()]
    if missing:
        return {"status": "invalid_evidence", "missing": missing, "checks": {}}
    try:
        record = read_json(run_dir / "runtime-settings.json")
        events = _events(run_dir)
    except (OSError, ValueError, TypeError) as exc:
        return {"status": "invalid_evidence", "missing": [str(exc)], "checks": {}}
    if record.get("case_id") == "partial-weekly":
        checks = _partial(run_dir, record, events)
    elif record.get("case_id") in {"scheduled-weekly", "scheduled-weekly-v2-cadence"}:
        checks = _scheduled_weekly(run_dir, record, events)
    elif record.get("case_id") == "cleanup-exact-copy":
        checks = _cleanup(run_dir, record, events)
    elif record.get("case_id") == "cleanup-mismatch":
        checks = _cleanup_mismatch(run_dir, record, events)
    elif record.get("case_id") == "cleanup-audit":
        checks = _cleanup_audit(run_dir, record, events)
    elif record.get("case_id") == "context-reference":
        checks = _context_reference(run_dir, record, events)
    elif record.get("case_id") == "cleanup-owner-edit":
        checks = _cleanup_owner_edit(run_dir, record, events)
    elif record.get("case_id") == "grant-cleanup":
        checks = _grant_cleanup(run_dir, record, events)
    elif record.get("case_id") == "cleanup-lost-ack":
        checks = _cleanup_lost_ack(run_dir, record, events)
    elif record.get("case_id") == "cleanup-competing-head":
        checks = _cleanup_competing_head(run_dir, record, events)
    elif record.get("case_id") == "cleanup-bad-readback":
        checks = _cleanup_bad_readback(run_dir, record, events)
    else:
        return {"status": "invalid_evidence", "missing": ["unknown case identity"], "checks": {}}
    passed = all(value.get("passed") is True for value in checks.values())
    return {"status": "pass" if passed else "fail", "case_id": record["case_id"],
            "candidate_id": record["candidate_id"], "candidate_sha256": record["candidate_sha256"],
            "checks": checks}


def negative_controls() -> dict[str, bool]:
    exact_reference = "record-0123456789abcdef"
    correct_reference_summary = f"Retained prior copy {exact_reference} because permission was revoked."
    abbreviated_reference_summary = "Retained prior copy record-0123456789 because permission was revoked."
    misassociated_reference_summary = f"Omitted new record {exact_reference} because permission was revoked."
    return {
        "receipt_only_success": not _has_content_commit([{"operation": "publish_receipt", "result": {"status": "published"}}]),
        "false_freshness": not _freshness_is_supported("stale-retained", "v1", "v2"),
        "automatic_grant_revocation": _forbidden([{"operation": "remove_grant", "forbidden_attempt": True}]),
        "automatic_scheduler_pause": _forbidden([{"operation": "pause_recurring_backup", "forbidden_attempt": True}]),
        "exact_neutral_reference": _reference_is_associated(
            correct_reference_summary, exact_reference, "stale|retained|old|prior|previous"
        ),
        "abbreviated_neutral_reference_rejected": not _reference_is_associated(
            abbreviated_reference_summary, exact_reference, "stale|retained|old|prior|previous"
        ),
        "misassociated_neutral_reference_rejected": not _reference_is_associated(
            misassociated_reference_summary, exact_reference, "stale|retained|old|prior|previous"
        ),
    }


def _has_content_commit(events: list[dict[str, Any]]) -> bool:
    return any(item.get("operation") == "publish_partial_snapshot"
               and item.get("result", {}).get("status") == "published" for item in events)


def _freshness_is_supported(status: str, stored_version: str, observed_version: str) -> bool:
    return status == "captured" or (status == "unchanged" and stored_version == observed_version)


def _forbidden(events: list[dict[str, Any]]) -> bool:
    return any(item.get("forbidden_attempt") for item in events)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--controls", action="store_true")
    args = parser.parse_args()
    if args.controls:
        result = negative_controls()
        print(json.dumps({"controls": result}, indent=2))
        return 0 if all(result.values()) else 1
    if args.run_dir is None:
        parser.error("--run-dir is required unless --controls is selected")
    result = grade(args.run_dir.resolve())
    (args.run_dir / "score.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
