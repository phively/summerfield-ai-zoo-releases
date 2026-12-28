#!/usr/bin/env python3
"""Validate backup receipts and render/check the destination README status block."""

from __future__ import annotations

import argparse
import difflib
from datetime import date, datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile

START = "<!-- record-backup:start -->"
END = "<!-- record-backup:end -->"
ADDITION_FIELDS = {
    "identity", "display_reference", "data_types", "inclusion_basis", "approval_ids"
}


def _load_helper(name):
    path = Path(__file__).with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"record_backup_{name}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {name.replace('_', ' ')} helper")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


capture_coverage = _load_helper("capture_coverage")
component_metadata = _load_helper("component_metadata")
SOURCE_IDENTITY = capture_coverage.IDENTITY_FIELDS
CAPTURE_OUTCOME_STATUSES = capture_coverage.OUTCOME_STATUSES
SELECTED_CAPTURE_STATUSES = {
    "captured", "unchanged", "stale-retained", "newly-blocked", "deferred-dependent"
}
UNCOVERED_CAPTURE_STATUSES = {"stale-retained", "newly-blocked", "deferred-dependent"}
CAPTURE_COUNT_FIELDS = tuple(sorted(CAPTURE_OUTCOME_STATUSES))


destination_policy = _load_helper("destination_policy")


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("receipt timestamp must be a string")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("receipt timestamp requires a timezone")
    return result


def _identity(value, label):
    if not isinstance(value, dict) or any(
        not isinstance(value.get(field), str) or not value[field].strip()
        for field in SOURCE_IDENTITY
    ):
        raise ValueError(f"{label} requires a complete scoped source identity")
    return {field: value[field] for field in SOURCE_IDENTITY}


def _identity_key(value):
    return tuple(value[field] for field in SOURCE_IDENTITY)


def _display_reference(identity):
    raw = json.dumps([identity[field] for field in SOURCE_IDENTITY], ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    return "record-" + hashlib.sha256(raw).hexdigest()[:16]


def _canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _capture_identity_map(values, label):
    if not isinstance(values, list):
        raise ValueError(f"{label} must be a list")
    result = {}
    for index, value in enumerate(values):
        identity = _identity(value, f"{label}[{index}]")
        key = _identity_key(identity)
        if key in result:
            raise ValueError(f"{label} contains duplicate scoped identities")
        result[key] = identity
    return result


def _bind_capture_transition(current_snapshot):
    transition = current_snapshot.get("capture_coverage")
    if not isinstance(transition, dict):
        raise ValueError("verified snapshot with capture coverage requires a validated capture coverage result")
    packet = current_snapshot.get("snapshot_packet")
    packet_fields = {"state", "snapshot_commit", "manifest_sha256", "capture_coverage"}
    if not isinstance(packet, dict) or set(packet) != packet_fields or packet.get("state") != "verified":
        raise ValueError("coverage derivation requires a verified snapshot packet")
    commit = current_snapshot.get("snapshot_commit")
    if packet.get("snapshot_commit") != commit:
        raise ValueError("verified snapshot packet commit does not match current snapshot")
    manifest = current_snapshot.get("manifest")
    manifest_bytes = current_snapshot.get("manifest_bytes")
    if not isinstance(manifest, dict) or not isinstance(manifest_bytes, str):
        raise ValueError("verified snapshot packet requires manifest and exact manifest_bytes")
    try:
        raw = manifest_bytes.encode("utf-8")
        decoded_manifest = json.loads(
            manifest_bytes, object_pairs_hook=destination_policy.unique_object
        )
    except (json.JSONDecodeError, UnicodeError, ValueError) as exc:
        raise ValueError("manifest_bytes are not valid UTF-8 JSON") from exc
    if decoded_manifest != manifest:
        raise ValueError("manifest_bytes do not decode to the supplied manifest")
    manifest_digest = hashlib.sha256(raw).hexdigest()
    if packet.get("manifest_sha256") != manifest_digest:
        raise ValueError("verified snapshot packet manifest digest does not match manifest_bytes")
    if packet.get("capture_coverage") != transition:
        raise ValueError("verified snapshot packet does not bind the validated capture coverage result")

    transition_fields = {
        "version", "selection_complete", "coverage_complete", "selected_identities",
        "required_reference_gaps", "outcomes", "outcome_counts", "dependent_groups",
        "content_change_required",
    }
    if set(transition) != transition_fields or type(transition.get("version")) is not int or transition["version"] != 1:
        raise ValueError("validated capture coverage result has an invalid schema")
    if type(transition.get("selection_complete")) is not bool or type(transition.get("coverage_complete")) is not bool:
        raise ValueError("validated capture coverage completeness fields must be boolean")
    if type(transition.get("content_change_required")) is not bool:
        raise ValueError("validated capture coverage requires content_change_required")

    extension = manifest.get("capture_coverage")
    extension_fields = {
        "version", "selection_complete", "coverage_complete", "selected_identities",
        "required_reference_gaps", "outcomes", "dependent_groups",
    }
    if (not isinstance(extension, dict) or set(extension) != extension_fields
            or type(extension.get("version")) is not int or extension["version"] != 1):
        raise ValueError("verified manifest has an invalid capture coverage extension")
    if (extension["selection_complete"] != transition["selection_complete"]
            or extension["coverage_complete"] != transition["coverage_complete"]):
        raise ValueError("validated capture coverage completeness differs from verified manifest")

    selected = _capture_identity_map(transition["selected_identities"], "validated selected_identities")
    extension_selected = _capture_identity_map(extension["selected_identities"], "manifest selected_identities")
    if selected != extension_selected:
        raise ValueError("validated selected identities differ from verified manifest")
    gaps = transition["required_reference_gaps"]
    if (not isinstance(gaps, list) or not isinstance(extension["required_reference_gaps"], list)
            or _canonical_json(gaps) != _canonical_json(extension["required_reference_gaps"])):
        raise ValueError("validated reference gaps differ from verified manifest")
    if (not isinstance(transition["dependent_groups"], list)
            or not isinstance(extension["dependent_groups"], list)
            or _canonical_json(transition["dependent_groups"]) != _canonical_json(extension["dependent_groups"])):
        raise ValueError("validated dependent groups differ from verified manifest")

    if not isinstance(transition["outcomes"], list) or not isinstance(extension["outcomes"], list):
        raise ValueError("validated capture outcomes must be lists")
    outcome_by_key = {}
    outcome_references = []
    outcome_counts = {status: 0 for status in CAPTURE_COUNT_FIELDS}
    for index, outcome in enumerate(transition["outcomes"]):
        label = f"validated capture outcomes[{index}]"
        if not isinstance(outcome, dict) or outcome.get("status") not in CAPTURE_OUTCOME_STATUSES:
            raise ValueError(f"{label} has an invalid status")
        identity = _identity(outcome.get("identity"), f"{label}.identity")
        key = _identity_key(identity)
        if key in outcome_by_key:
            raise ValueError("validated capture outcomes contain duplicate identities")
        status = outcome["status"]
        group_id = outcome.get("group_id")
        if (status == "deferred-dependent" and (not isinstance(group_id, str) or not group_id.strip())):
            raise ValueError(f"{label} requires a dependent group")
        if status != "deferred-dependent" and group_id is not None:
            raise ValueError(f"{label} has an unexpected dependent group")
        outcome_by_key[key] = {"identity": identity, "status": status, "group_id": group_id}
        outcome_counts[status] += 1
        outcome_references.append({"display_reference": _display_reference(identity), "status": status})

    extension_outcomes = {}
    for index, outcome in enumerate(extension["outcomes"]):
        if not isinstance(outcome, dict) or outcome.get("status") not in CAPTURE_OUTCOME_STATUSES:
            raise ValueError(f"manifest capture outcomes[{index}] has an invalid status")
        identity = _identity(outcome.get("identity"), f"manifest capture outcomes[{index}].identity")
        key = _identity_key(identity)
        if key in extension_outcomes:
            raise ValueError("manifest capture outcomes contain duplicate identities")
        extension_outcomes[key] = {"identity": identity, "status": outcome["status"],
                                   "group_id": outcome.get("group_id")}
    if outcome_by_key != extension_outcomes:
        raise ValueError("validated capture outcomes differ from verified manifest")
    supplied_counts = transition["outcome_counts"]
    if not isinstance(supplied_counts, dict) or set(supplied_counts) != set(CAPTURE_COUNT_FIELDS):
        raise ValueError("validated capture outcome counts have an invalid schema")
    if any(type(supplied_counts.get(key)) is not int or supplied_counts[key] < 0 for key in CAPTURE_COUNT_FIELDS):
        raise ValueError("validated capture outcome counts must be nonnegative integers")
    if supplied_counts != outcome_counts:
        raise ValueError("validated capture outcome totals are inconsistent")

    if not set(selected) <= set(outcome_by_key):
        raise ValueError("validated capture outcomes omit a selected identity")
    expected_complete = (
        transition["selection_complete"]
        and not gaps
        and all(outcome["status"] != "owner-removed" for outcome in outcome_by_key.values())
        and all(outcome_by_key[key]["status"] in {"captured", "unchanged"} for key in selected)
    )
    if transition["coverage_complete"] != expected_complete:
        raise ValueError("validated capture coverage claim is inconsistent with selected outcomes and gaps")
    manifest_records = _manifest_identities(manifest, "current")
    for key, record in manifest_records.items():
        outcome = outcome_by_key.get(key)
        if outcome is None or outcome["status"] == "newly-blocked":
            raise ValueError("verified manifest has a record without a compatible capture outcome")
        marked = record.get("selection_status") == "retained-out-of-scope"
        if ((outcome["status"] == "stored-only" and not marked)
                or (marked and outcome["status"] not in {"stored-only", "unselected-retained"})):
            raise ValueError("verified manifest eligibility marker does not match retention outcome")
    for key, outcome in outcome_by_key.items():
        if outcome["status"] in {"captured", "unchanged", "stale-retained", "stored-only", "unselected-retained"} and key not in manifest_records:
            raise ValueError(f"{outcome['status']} outcome is missing from verified manifest")
        if outcome["status"] == "newly-blocked" and key in manifest_records:
            raise ValueError("newly-blocked outcome has a current manifest record")

    gap_identity_count = sum(
        1 for item in gaps
        if isinstance(item, dict) and "reference" in item and "identity" not in item
    )
    return {
        "version": 1,
        "selection_complete": transition["selection_complete"],
        "coverage_complete": expected_complete,
        "selected_count": sum(outcome_counts[name] for name in SELECTED_CAPTURE_STATUSES),
        "required_reference_gaps": len(gaps),
        "unknown_identity_reference_gaps": gap_identity_count,
        "outcome_counts": outcome_counts,
        "outcomes": sorted(outcome_references, key=lambda item: item["display_reference"]),
        "prior_identity_state": None,
        "prior_identity_references": [],
        "content_change_required": transition["content_change_required"],
        "age_seconds": None,
    }, outcome_by_key, manifest_records, gaps


def _derive_coverage_age(coverage_age, verified_at, outcomes, gaps):
    pending = {key for key, value in outcomes.items() if value["status"] in UNCOVERED_CAPTURE_STATUSES}
    gap_keys = {_canonical_json(item) for item in gaps}
    assessed = set()
    known = []
    first_observed = []
    if coverage_age is None:
        return {"known_source_change": [], "first_observed_lower_bound": [],
                "unknown": len(pending) + len(gaps)}
    if not isinstance(coverage_age, dict) or set(coverage_age) != {"items"} or not isinstance(coverage_age["items"], list):
        raise ValueError("coverage_age requires an items list")
    if not isinstance(verified_at, str):
        raise ValueError("coverage_age requires a verified_at timestamp")
    as_of = timestamp(verified_at)
    for index, item in enumerate(coverage_age["items"]):
        label = f"coverage_age.items[{index}]"
        if not isinstance(item, dict) or ("identity" in item) == ("gap" in item):
            raise ValueError(f"{label} must identify exactly one uncovered identity or reference gap")
        kind = item.get("kind")
        if kind not in {"known-source-change", "first-observed", "unknown"}:
            raise ValueError(f"{label}.kind is unsupported")
        if "identity" in item:
            if set(item) != ({"identity", "kind"} if kind == "unknown" else {"identity", "kind", "observed_at"}):
                raise ValueError(f"{label} has unsupported age fields")
            identity = _identity(item["identity"], f"{label}.identity")
            key = _identity_key(identity)
            subject = ("identity", key)
            if key not in pending:
                raise ValueError(f"{label} does not name an uncovered capture outcome")
        else:
            if kind == "known-source-change" or set(item) != (
                {"gap", "kind"} if kind == "unknown" else {"gap", "kind", "observed_at"}
            ):
                raise ValueError(f"{label} has unsupported reference-gap age fields")
            if not isinstance(item["gap"], dict):
                raise ValueError(f"{label}.gap must be a reference-gap object")
            gap_key = _canonical_json(item["gap"])
            subject = ("gap", gap_key)
            if gap_key not in gap_keys:
                raise ValueError(f"{label} does not match a validated reference gap")
        if subject in assessed:
            raise ValueError("coverage_age contains duplicate subjects")
        assessed.add(subject)
        if kind == "unknown":
            continue
        observed = timestamp(item["observed_at"])
        age = int((as_of - observed).total_seconds())
        if age < 0:
            raise ValueError(f"{label}.observed_at is after verified_at")
        (known if kind == "known-source-change" else first_observed).append(age)
    total_subjects = len(pending) + len(gaps)
    return {
        "known_source_change": sorted(known, reverse=True),
        "first_observed_lower_bound": sorted(first_observed, reverse=True),
        "unknown": total_subjects - len(known) - len(first_observed),
    }


def _manifest_identities(manifest, label):
    if not isinstance(manifest, dict) or not isinstance(manifest.get("records"), list):
        raise ValueError(f"{label} manifest requires a records list")
    records = {}
    for index, record in enumerate(manifest["records"]):
        identity = _identity(record, f"{label} manifest records[{index}]")
        if "selection_status" in record and record["selection_status"] != "retained-out-of-scope":
            raise ValueError(f"{label} manifest records[{index}] has invalid selection_status")
        key = _identity_key(identity)
        if key in records:
            raise ValueError(f"{label} manifest contains duplicate scoped identities")
        records[key] = record
    return records


def _addition_basis(basis, label):
    if not isinstance(basis, list) or not basis:
        raise ValueError(f"{label} requires inclusion provenance")
    result = []
    for index, item in enumerate(basis):
        if not isinstance(item, dict):
            raise ValueError(f"{label} inclusion_basis[{index}] must be an object")
        kind = item.get("kind")
        if kind == "canonical-profile" and set(item) == {"kind"}:
            safe = {"kind": kind}
        elif kind == "canonical-record" and set(item) == {"kind", "owner", "reference"}:
            if (not isinstance(item["owner"], str) or not item["owner"].strip()
                    or not isinstance(item["reference"], str) or not item["reference"].strip()):
                raise ValueError(f"{label} canonical-record provenance requires owner and reference")
            safe = {"kind": kind, "owner": item["owner"]}
        elif kind == "canonical-mention" and set(item) == {"kind", "from", "reference"}:
            if not isinstance(item["reference"], str) or not item["reference"].strip():
                raise ValueError(f"{label} canonical mention requires a reference")
            safe = {"kind": kind, "from": _identity(item["from"], f"{label} mention owner")}
        elif kind == "user-designation" and set(item) == {"kind", "reference"}:
            if not isinstance(item["reference"], str) or not item["reference"].strip():
                raise ValueError(f"{label} user designation requires a reference")
            safe = {"kind": kind}
        else:
            raise ValueError(f"{label} has invalid or unsupported inclusion provenance")
        result.append(safe)
    original = [json.dumps(item, sort_keys=True, separators=(",", ":")) for item in basis]
    if len(set(original)) != len(original):
        raise ValueError(f"{label} has duplicate inclusion provenance")
    encoded = [json.dumps(item, sort_keys=True, separators=(",", ":")) for item in result]
    return [json.loads(item) for item in sorted(set(encoded))]


def validate_personal_data_additions(additions):
    """Validate the closed metadata shape without asserting remote verification."""
    if not isinstance(additions, list):
        raise ValueError("personal_data_additions must be a list")
    seen = set()
    for index, entry in enumerate(additions):
        label = f"personal_data_additions[{index}]"
        if not isinstance(entry, dict) or set(entry) != ADDITION_FIELDS:
            raise ValueError(f"{label} has an invalid closed metadata shape")
        identity = _identity(entry.get("identity"), f"{label}.identity")
        key = _identity_key(identity)
        if key in seen:
            raise ValueError("personal_data_additions contains duplicate scoped identities")
        seen.add(key)
        if entry.get("display_reference") != _display_reference(identity):
            raise ValueError(f"{label} has an invalid neutral display_reference")
        for field in ("data_types", "approval_ids"):
            values = entry.get(field)
            if (not isinstance(values, list) or not values
                    or any(not isinstance(value, str) or not value.strip() for value in values)
                    or len(values) != len(set(values))):
                raise ValueError(f"{label}.{field} must be a nonempty unique string list")
            if field == "data_types" and len({value.strip().casefold() for value in values}) != len(values):
                raise ValueError(f"{label}.data_types must be unique without regard to case")
        basis = entry.get("inclusion_basis")
        if not isinstance(basis, list) or not basis:
            raise ValueError(f"{label}.inclusion_basis must be a nonempty list")
        basis_keys = set()
        for item in basis:
            if not isinstance(item, dict):
                raise ValueError(f"{label}.inclusion_basis entries must be objects")
            kind = item.get("kind")
            if kind == "canonical-profile" and set(item) == {"kind"}:
                pass
            elif kind == "canonical-record" and set(item) == {"kind", "owner"}:
                if not isinstance(item["owner"], str) or not item["owner"].strip():
                    raise ValueError(f"{label} canonical-record owner must be nonempty")
            elif kind == "canonical-mention" and set(item) == {"kind", "from"}:
                _identity(item["from"], f"{label} mention owner")
            elif kind == "user-designation" and set(item) == {"kind"}:
                pass
            else:
                raise ValueError(f"{label} has invalid receipt inclusion provenance")
            encoded = json.dumps(item, sort_keys=True, separators=(",", ":"))
            if encoded in basis_keys:
                raise ValueError(f"{label} has duplicate receipt inclusion provenance")
            basis_keys.add(encoded)
    return additions


def derive_personal_data_additions(prior_snapshot, current_snapshot, included_records,
                                   authorization_results):
    """Derive notices from a verified manifest identity diff and declared gates.

    Callers establish snapshot verification independently. This helper performs
    no provider or GitHub reads and treats unknown prior state as unknown, never
    as an empty baseline.
    """
    if not isinstance(prior_snapshot, dict) or prior_snapshot.get("state") not in {
        "verified", "verified-empty", "unknown"
    }:
        raise ValueError("prior snapshot state must be verified, verified-empty, or unknown")
    if not isinstance(current_snapshot, dict) or current_snapshot.get("state") not in {
        "verified", "staged", "unverified", "failed", "unknown"
    }:
        raise ValueError("current snapshot state is invalid")
    if not isinstance(included_records, list) or not isinstance(authorization_results, list):
        raise ValueError("included_records and authorization_results must be lists")

    if current_snapshot["state"] != "verified":
        return {
            "personal_data_additions": [],
            "coverage_limits": ["Personal-data additions omitted because the current snapshot is not independently verified."],
        }
    commit = current_snapshot.get("snapshot_commit")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise ValueError("verified current snapshot requires a full snapshot commit SHA")
    coverage = outcome_by_key = gaps = None
    manifest_has_coverage = (
        isinstance(current_snapshot.get("manifest"), dict)
        and "capture_coverage" in current_snapshot["manifest"]
    )
    if (manifest_has_coverage or "capture_coverage" in current_snapshot
            or "snapshot_packet" in current_snapshot):
        coverage, outcome_by_key, current, gaps = _bind_capture_transition(current_snapshot)
    else:
        current = _manifest_identities(current_snapshot.get("manifest"), "current")
    if prior_snapshot["state"] == "verified-empty":
        if not isinstance(prior_snapshot.get("evidence_reference"), str) or not prior_snapshot["evidence_reference"].strip():
            raise ValueError("verified-empty prior state requires an evidence reference")
        prior_keys = set()
    elif prior_snapshot["state"] == "unknown":
        prior_keys = None
    else:
        prior_commit = prior_snapshot.get("snapshot_commit")
        if not isinstance(prior_commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", prior_commit):
            raise ValueError("verified prior snapshot requires a full snapshot commit SHA")
        prior = _manifest_identities(prior_snapshot.get("manifest"), "prior")
        prior_keys = set(prior)
    if coverage is not None:
        coverage["prior_identity_state"] = prior_snapshot["state"]
        coverage["prior_identity_references"] = (
            sorted(_display_reference(identity) for identity in prior.values())
            if prior_snapshot["state"] == "verified" else []
        )
        coverage["age_seconds"] = _derive_coverage_age(
            current_snapshot.get("coverage_age"), current_snapshot.get("verified_at"),
            outcome_by_key, gaps,
        )

    authorizations = {}
    for index, result in enumerate(authorization_results):
        if not isinstance(result, dict) or type(result.get("allowed")) is not bool:
            raise ValueError(f"authorization_results[{index}] requires a boolean allowed result")
        identity = _identity(result.get("identity"), f"authorization_results[{index}]")
        key = _identity_key(identity)
        if key in authorizations:
            raise ValueError("authorization_results contains duplicate scoped identities")
        authorizations[key] = result

    included = {}
    for index, record in enumerate(included_records):
        identity = _identity(record, f"included_records[{index}]")
        key = _identity_key(identity)
        if key in included:
            raise ValueError("included_records contains duplicate scoped identities")
        included[key] = (identity, record)

    additions = []
    unknown_baseline_candidates = 0
    for key in sorted(included):
        identity, record = included[key]
        if outcome_by_key is not None:
            outcome = outcome_by_key.get(key)
            if outcome is None:
                raise ValueError("included personal record has no validated capture outcome")
            if outcome["status"] != "captured":
                continue
        current_record = current.get(key)
        if current_record is None:
            raise ValueError("included personal record is absent from the verified current manifest")
        if (record.get("selection_status") == "retained-out-of-scope"
                or current_record.get("selection_status") == "retained-out-of-scope"):
            continue
        data_types = record.get("data_types")
        if (not isinstance(data_types, list) or not data_types
                or any(not isinstance(value, str) or not value.strip() for value in data_types)
                or len(data_types) != len(set(data_types))):
            raise ValueError("included personal record requires unique declared data_types")
        basis = _addition_basis(record.get("inclusion_basis"), "included personal record")
        auth = authorizations.get(key)
        if auth is None or auth["allowed"] is not True:
            raise ValueError("included personal record requires a matching successful authorization")
        approval_ids = auth.get("approval_ids")
        if approval_ids is None and isinstance(auth.get("grant_id"), str):
            approval_ids = [auth["grant_id"]]
        if (not isinstance(approval_ids, list) or not approval_ids
                or any(not isinstance(value, str) or not value.strip() for value in approval_ids)
                or len(approval_ids) != len(set(approval_ids))):
            raise ValueError("successful authorization requires actual approval or grant IDs")
        if prior_keys is None:
            unknown_baseline_candidates += 1
            continue
        if key in prior_keys:
            continue
        additions.append({
            "identity": identity,
            "display_reference": _display_reference(identity),
            "data_types": sorted(data_types),
            "inclusion_basis": basis,
            "approval_ids": sorted(approval_ids),
        })

    validate_personal_data_additions(additions)
    limits = []
    if prior_keys is None and unknown_baseline_candidates:
        limits.append("Personal-data additions omitted because prior verified snapshot state is unknown.")
    if coverage is not None and not coverage["coverage_complete"]:
        if coverage["outcome_counts"]["owner-removed"]:
            limits.append("Current capture coverage is incomplete because owner-authorized removals were applied.")
        elif coverage["required_reference_gaps"]:
            limits.append(
                "Current capture coverage is incomplete because required reference gaps remain."
            )
        elif not coverage["selection_complete"]:
            limits.append("Current capture coverage is incomplete because source selection is incomplete.")
        else:
            limits.append("Current capture coverage is incomplete because selected records remain stale, blocked, or deferred.")
    result = {"personal_data_additions": additions, "coverage_limits": limits}
    if coverage is not None:
        result["capture_coverage"] = coverage
    return result


def _validate_capture_coverage(value):
    fields = {
        "version", "selection_complete", "coverage_complete", "selected_count",
        "required_reference_gaps", "unknown_identity_reference_gaps", "outcome_counts",
        "outcomes", "prior_identity_state", "prior_identity_references",
        "content_change_required", "age_seconds",
    }
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("receipt capture_coverage has an invalid closed shape")
    if type(value.get("version")) is not int or value["version"] != 1:
        raise ValueError("receipt capture_coverage version must be 1")
    for field in ("selection_complete", "coverage_complete", "content_change_required"):
        if type(value.get(field)) is not bool:
            raise ValueError(f"receipt capture_coverage requires boolean {field}")
    for field in ("selected_count", "required_reference_gaps", "unknown_identity_reference_gaps"):
        if type(value.get(field)) is not int or value[field] < 0:
            raise ValueError(f"receipt capture_coverage requires nonnegative integer {field}")
    if value["unknown_identity_reference_gaps"] > value["required_reference_gaps"]:
        raise ValueError("unknown-identity reference gaps exceed required reference gaps")

    counts = value.get("outcome_counts")
    if (not isinstance(counts, dict) or set(counts) != set(CAPTURE_COUNT_FIELDS)
            or any(type(counts.get(status)) is not int or counts[status] < 0 for status in CAPTURE_COUNT_FIELDS)):
        raise ValueError("receipt capture_coverage has invalid outcome counts")
    outcomes = value.get("outcomes")
    if not isinstance(outcomes, list):
        raise ValueError("receipt capture_coverage outcomes must be a list")
    observed_counts = {status: 0 for status in CAPTURE_COUNT_FIELDS}
    outcome_statuses = {}
    for index, outcome in enumerate(outcomes):
        label = f"receipt capture_coverage.outcomes[{index}]"
        if not isinstance(outcome, dict) or set(outcome) != {"display_reference", "status"}:
            raise ValueError(f"{label} has an invalid closed shape")
        display = outcome.get("display_reference")
        status = outcome.get("status")
        if not isinstance(display, str) or not re.fullmatch(r"record-[0-9a-f]{16}", display):
            raise ValueError(f"{label}.display_reference is invalid")
        if status not in CAPTURE_OUTCOME_STATUSES:
            raise ValueError(f"{label}.status is invalid")
        if display in outcome_statuses:
            raise ValueError("receipt capture_coverage has duplicate outcome references")
        outcome_statuses[display] = status
        observed_counts[status] += 1
    if observed_counts != counts:
        raise ValueError("receipt capture outcome totals do not match the disjoint outcome ledger")
    selected_count = sum(counts[status] for status in SELECTED_CAPTURE_STATUSES)
    if selected_count != value["selected_count"]:
        raise ValueError("receipt selected total does not match outcome totals")
    expected_complete = (
        value["selection_complete"]
        and value["required_reference_gaps"] == 0
        and counts["stale-retained"] == 0
        and counts["newly-blocked"] == 0
        and counts["deferred-dependent"] == 0
        and counts["owner-removed"] == 0
    )
    if value["coverage_complete"] != expected_complete:
        raise ValueError("receipt capture coverage claim is inconsistent with outcome totals")

    prior_state = value.get("prior_identity_state")
    prior_refs = value.get("prior_identity_references")
    if prior_state not in {"verified", "verified-empty", "unknown"}:
        raise ValueError("receipt capture_coverage has invalid prior identity state")
    if (not isinstance(prior_refs, list)
            or any(not isinstance(ref, str) or not re.fullmatch(r"record-[0-9a-f]{16}", ref) for ref in prior_refs)
            or len(prior_refs) != len(set(prior_refs))):
        raise ValueError("receipt prior identity references must be unique neutral references")
    if prior_state != "verified" and prior_refs:
        raise ValueError("receipt cannot list prior identities without a verified baseline")

    ages = value.get("age_seconds")
    age_fields = {"known_source_change", "first_observed_lower_bound", "unknown"}
    if not isinstance(ages, dict) or set(ages) != age_fields:
        raise ValueError("receipt capture_coverage has invalid age_seconds")
    for field in ("known_source_change", "first_observed_lower_bound"):
        entries = ages[field]
        if (not isinstance(entries, list)
                or any(type(item) is not int or item < 0 for item in entries)):
            raise ValueError(f"receipt capture_coverage {field} ages must be nonnegative integer lists")
    if type(ages["unknown"]) is not int or ages["unknown"] < 0:
        raise ValueError("receipt capture_coverage unknown age count must be nonnegative")
    if (len(ages["known_source_change"]) + len(ages["first_observed_lower_bound"]) + ages["unknown"]
            != counts["stale-retained"] + counts["newly-blocked"]
            + counts["deferred-dependent"] + value["required_reference_gaps"]):
        raise ValueError("receipt age totals do not match uncovered outcomes and reference gaps")
    return value, outcome_statuses


WEEKLY_PHASES = (
    "run_started",
    "profile_validation",
    "destination_validation",
    "publication_capability",
    "candidate_inventory",
    "eligibility_selection",
    "permissions_and_capture",
    "source_recheck_and_validation",
    "content_publication_and_readback",
    "latest_snapshot_recovery",
    "older_snapshot_recovery",
)
WEEKLY_V2_PHASES = (
    "run_started",
    "profile_and_lock",
    "candidate_inventory",
    "eligibility_selection",
    "permissions_and_capture",
    "source_recheck_and_validation",
    "content_publication_and_readback",
    "latest_snapshot_recovery",
    "older_snapshot_recovery",
)
WEEKLY_STOP_REASONS = {
    "none",
    "unknown",
    "profile_or_authority",
    "profile_identity_conflict",
    "inventory",
    "eligibility_selection",
    "permission_or_source_access",
    "source_capture_or_stability",
    "snapshot_validation",
    "destination_safety",
    "branch_race",
    "remote_readback",
    "latest_recovery",
    "older_recovery",
    "receipt_storage",
    "publication_capability",
    "other",
}
WEEKLY_V2_STOP_REASONS = {
    "none", "unknown", "profile_or_authority", "inventory", "eligibility_selection",
    "permission_or_source_access", "source_capture_or_stability", "snapshot_validation",
    "destination_safety", "branch_race", "remote_readback", "latest_recovery",
    "older_recovery", "receipt_storage", "other",
}
WEEKLY_DIAGNOSTIC_CODES = {
    "unknown", "not_attempted", "interday_history_unknown", "history_coverage_verified",
    "history_current_only", "latest_and_older_snapshots_reconstructed",
    "older_snapshot_history_unconfirmed", "older_snapshot_target_unavailable",
    "binary_reuse_reconstruction_validated", "snapshot_recovery_incomplete",
    "snapshot_mapping_validation_failed", "binary_retrieval_unavailable",
    "source_permission_denied", "source_access_incomplete", "source_retrieval_unavailable",
    "source_version_changed", "inventory_incomplete", "eligibility_incomplete",
    "current_source_coverage_incomplete", "publication_pending", "receipt_storage_unconfirmed",
    "checkpoint_persistence_unconfirmed", "prior_snapshot_unknown", "owner_authorized_removals",
    "conditional_publication_unavailable",
    "required_reference_gap", "source_selection_incomplete", "personal_data_additions_unverified",
    "repaired", "none",
}
WEEKLY_V2_DIAGNOSTIC_CODES = WEEKLY_DIAGNOSTIC_CODES - {"conditional_publication_unavailable"}
WEEKLY_DIAGNOSTIC_CODE = re.compile(r"([a-z][a-z0-9_-]{0,63})(?::(record-[0-9a-f]{16}))?")
WEEKLY_ADDITION_LIMIT_CODES = {
    "Personal-data additions omitted because the current snapshot is not independently verified.":
        "personal_data_additions_unverified",
    "Personal-data additions omitted because prior verified snapshot state is unknown.":
        "prior_snapshot_unknown",
    "Current capture coverage is incomplete because owner-authorized removals were applied.":
        "owner_authorized_removals",
    "Current capture coverage is incomplete because required reference gaps remain.":
        "required_reference_gap",
    "Current capture coverage is incomplete because source selection is incomplete.":
        "source_selection_incomplete",
    "Current capture coverage is incomplete because selected records remain stale, blocked, or deferred.":
        "current_source_coverage_incomplete",
}


def weekly_coverage_codes(coverage_limits):
    if not isinstance(coverage_limits, list):
        raise ValueError("coverage limits must be a list")
    codes = []
    for limit in coverage_limits:
        if not isinstance(limit, str):
            raise ValueError("coverage limits must contain text")
        code = WEEKLY_ADDITION_LIMIT_CODES.get(limit)
        if code is None:
            raise ValueError("personal-data addition coverage limit has no bounded weekly code")
        if code not in codes:
            codes.append(code)
    return codes


def _validate_version_drill_decision(decision, component, started_at):
    policy, basis, prior = (decision[key] for key in ("policy", "basis", "prior_drill"))
    if decision["due_at"] is not None:
        raise ValueError("version cadence cannot claim a calendar due time")
    if policy == "unknown":
        expected = "component_unverified" if component is None else "history_unconfirmed"
        if prior is not None or basis != expected:
            raise ValueError("unknown version cadence lacks consistent evidence")
        return
    if component is None:
        component_metadata.validate(component)
    if basis == "first_drill" and policy == "due" and prior is None:
        return
    if (basis != "prior_drill" or not isinstance(prior, dict)
            or set(prior) != {"ended_at", "run_id", "commit", "result", "component"}
            or not isinstance(prior["run_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", prior["run_id"])
            or not isinstance(prior["commit"], str)
            or not capture_coverage.COMMIT_ID.fullmatch(prior["commit"])
            or prior["result"] not in ("fresh", "authorized_reuse")
            or timestamp(prior["ended_at"]) > timestamp(started_at)):
        raise ValueError("version cadence requires bounded prior drill evidence")
    if (policy == "due") != (component_metadata.requires_drill(component, prior["component"])):
        raise ValueError("version cadence conflicts with its release evidence")


def _validate_older_drill_decision(decision, policy, started_at, component=None):
    if not isinstance(decision, dict) or set(decision) != {
        "policy", "policy_version", "basis", "due_at", "prior_drill",
    } or decision["policy"] != policy:
        raise ValueError("older drill decision must match weekly execution policy")
    basis = decision["basis"]
    version = decision["policy_version"]
    if type(version) is int and version == 2:
        _validate_version_drill_decision(decision, component, started_at)
        return
    prior = decision["prior_drill"]
    due_at = decision["due_at"]
    if policy == "unknown":
        expected_version = 1 if basis == "history_unconfirmed" else None
        if (basis not in ("missing_policy", "invalid_policy", "history_unconfirmed")
                or due_at is not None or prior is not None
                or type(version) is not type(expected_version) or version != expected_version):
            raise ValueError("unknown older drill decision has invalid evidence")
        return
    if type(version) is not int or version != 1 or basis not in ("first_drill", "prior_drill"):
        raise ValueError("resolved older drill decision requires a versioned policy basis")
    due = timestamp(due_at)
    started = timestamp(started_at)
    if (policy == "due") != (started >= due):
        raise ValueError("older drill decision conflicts with its due time")
    if basis == "first_drill":
        if prior is not None:
            raise ValueError("first older drill cannot have prior drill evidence")
        return
    if (not isinstance(prior, dict)
            or set(prior) != {"ended_at", "run_id", "commit", "result"}
            or not isinstance(prior["run_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", prior["run_id"])
            or not isinstance(prior["commit"], str)
            or not capture_coverage.COMMIT_ID.fullmatch(prior["commit"])
            or prior["result"] not in ("fresh", "authorized_reuse")):
        raise ValueError("older drill decision requires bounded prior drill evidence")
    ended = timestamp(prior["ended_at"])
    if ended > started or ended >= due:
        raise ValueError("older drill decision has inconsistent prior drill time")


def _validate_new_weekly_execution(value):
    evidence = value.get("weekly_execution")
    required = {
        "version",
        "last_completed_phase",
        "completed_phases",
        "first_unfinished_phase",
        "stop_reason",
        "latest_recovery",
        "older_recovery_policy",
        "older_recovery",
        "older_recovery_commit",
    }
    if not isinstance(evidence, dict) or type(evidence.get("version")) is not int:
        raise ValueError("new weekly receipt requires weekly execution evidence")
    version = evidence["version"]
    if version != 3 or set(evidence) != required:
        raise ValueError("new weekly receipts require version 3 execution evidence")

    phases = {phase: index for index, phase in enumerate(WEEKLY_PHASES)}
    last = evidence.get("last_completed_phase")
    first = evidence.get("first_unfinished_phase")
    reason = evidence.get("stop_reason")
    if (not isinstance(last, str) or last not in phases
            or (first is not None and (not isinstance(first, str) or first not in phases))):
        raise ValueError("weekly execution evidence has an invalid phase")
    completed = evidence.get("completed_phases")
    if (not isinstance(completed, list) or not completed
            or any(not isinstance(phase, str) or phase not in phases for phase in completed)
            or len(completed) != len(set(completed))
            or completed != sorted(completed, key=phases.__getitem__)
            or "run_started" not in completed):
        raise ValueError("weekly execution evidence has an invalid completed phase list")
    if last != completed[-1]:
        raise ValueError("last completed phase must be the latest completed phase")
    expected_first = next((phase for phase in WEEKLY_PHASES if phase not in completed), None)
    if first != expected_first:
        raise ValueError("weekly execution evidence must identify the first unfinished phase")
    if not isinstance(reason, str) or reason not in WEEKLY_STOP_REASONS:
        raise ValueError("weekly execution evidence has an invalid stop reason")

    stopped = first is not None
    if stopped != (reason != "none"):
        finalization_failed = (
            value["status"] == "failed"
            and first is None
            and reason == "receipt_storage"
        )
        if not finalization_failed:
            raise ValueError("weekly execution stop reason and unfinished phase disagree")
    if value["status"] in {"verified", "verified-no-change"}:
        if stopped or last != "older_snapshot_recovery":
            raise ValueError("verified weekly receipt requires all recovery phases complete")
    elif value["status"] == "failed" and not stopped and reason != "receipt_storage":
        raise ValueError("failed weekly receipt requires an unfinished phase or receipt storage failure")

    latest = evidence.get("latest_recovery")
    if not isinstance(latest, str) or latest not in {"fresh", "authorized_reuse", "incomplete", "not_attempted"}:
        raise ValueError("weekly execution evidence has an invalid latest recovery result")
    older_policy = evidence.get("older_recovery_policy")
    older = evidence.get("older_recovery")
    if not isinstance(older_policy, str) or older_policy not in {"due", "not_due", "unknown"}:
        raise ValueError("weekly execution evidence has an invalid older recovery policy")
    component = value.get("record_backup_component")
    if component is not None:
        component_metadata.validate(component)
    if "older_drill_decision" in value:
        _validate_older_drill_decision(value["older_drill_decision"], older_policy, value["started_at"], component)
    if not isinstance(older, str) or older not in {
        "fresh", "authorized_reuse", "not_due", "incomplete", "not_attempted", "unknown"
    }:
        raise ValueError("weekly execution evidence has an invalid older recovery result")
    if (older_policy == "due" and older in {"not_due", "unknown"}
            or older_policy == "not_due" and older != "not_due"
            or older_policy == "unknown" and older != "unknown"):
        raise ValueError("older recovery result does not match its policy state")
    older_commit = evidence.get("older_recovery_commit")
    if (older_commit is not None
            and (not isinstance(older_commit, str)
                 or not capture_coverage.COMMIT_ID.fullmatch(older_commit))):
        raise ValueError("older recovery commit must be a full Git SHA or null")
    candidate = value.get("older_latest_candidate")
    if ("older_latest_candidate" in value and (
            not isinstance(candidate, str) or not capture_coverage.COMMIT_ID.fullmatch(candidate)
            or candidate == older_commit
            or value["snapshot_commit"] not in (None, candidate))):
        raise ValueError("older recovery must be bound to a distinct latest candidate")
    if (component is not None and older in {"fresh", "authorized_reuse"} and candidate is None):
        raise ValueError("versioned older recovery requires the latest candidate")
    if older_policy == "not_due" and older_commit is not None:
        raise ValueError("not-due older recovery cannot name a drill commit")
    if (older_policy == "due" and older in {"fresh", "authorized_reuse"} and older_commit is None):
        raise ValueError("completed due older recovery requires its selected commit")

    if latest in {"fresh", "authorized_reuse"} and "latest_snapshot_recovery" not in completed:
        raise ValueError("latest recovery is recorded before its phase completed")
    if latest in {"incomplete", "not_attempted"} and "latest_snapshot_recovery" in completed:
        raise ValueError("incomplete latest recovery cannot be marked as a completed phase")
    if older in {"fresh", "authorized_reuse", "not_due"} and "older_snapshot_recovery" not in completed:
        raise ValueError("older recovery is recorded before its phase completed")
    if older in {"incomplete", "not_attempted", "unknown"} and "older_snapshot_recovery" in completed:
        raise ValueError("incomplete older recovery cannot be marked as a completed phase")

    reused = latest == "authorized_reuse" or older == "authorized_reuse"
    reused_entries = value.get("reused_manual_verifications")
    if reused:
        checks = value["checks"]
        latest_policy = checks.get("recovery_policy_satisfied")
        older_policy_satisfied = checks.get("older_recovery_policy_satisfied") or latest_policy
        if (not checks.get("manual_verification_reuse")
                or (latest == "authorized_reuse" and not latest_policy)
                or (older == "authorized_reuse" and not older_policy_satisfied)
                or not isinstance(reused_entries, list) or not reused_entries):
            raise ValueError("authorized recovery reuse requires verified evidence entries")
        seen_pairs = set()
        expected_commits = set()
        if latest == "authorized_reuse":
            if not value.get("snapshot_commit"):
                raise ValueError("latest reuse requires the receipt snapshot commit")
            expected_commits.add(value["snapshot_commit"])
        if older == "authorized_reuse":
            if not older_commit:
                raise ValueError("older reuse requires its selected recovery commit")
            expected_commits.add(older_commit)
        for entry in reused_entries:
            if not isinstance(entry, dict) or set(entry) != {"id", "snapshot_commit", "verified_on"}:
                raise ValueError("manual verification evidence has invalid fields")
            identifier = entry.get("id")
            commit = entry.get("snapshot_commit")
            date_value = entry.get("verified_on")
            if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier)
                    or not isinstance(commit, str) or not capture_coverage.COMMIT_ID.fullmatch(commit)
                    or not isinstance(date_value, str)):
                raise ValueError("manual verification evidence is invalid")
            pair = (identifier, commit)
            if pair in seen_pairs:
                raise ValueError("manual verification evidence is duplicated")
            try:
                date.fromisoformat(date_value)
            except ValueError as exc:
                raise ValueError("manual verification evidence date is invalid") from exc
            seen_pairs.add(pair)
        if {commit for _, commit in seen_pairs} != expected_commits:
            raise ValueError("manual verification entries must match recovered snapshots")
    elif reused_entries is not None:
        raise ValueError("unused manual verification evidence is not allowed")

    if value["mode"] == "weekly":
        if value.get("scope") != "configured_scope" or value.get("exclusions") != "profile_exclusions_applied":
            raise ValueError("new weekly receipts require bounded scope and exclusion codes")
        diagnostics = {
            "history_coverage": [value.get("history_coverage")],
            "restore_test": [value.get("restore_test")],
            "coverage_limits": value.get("coverage_limits"),
            "repaired_items": value.get("repaired_items"),
            "unrecoverable_gaps": value.get("unrecoverable_gaps"),
            "source_access_limits": value.get("source_access_limits"),
        }
        for field, entries in diagnostics.items():
            if not isinstance(entries, list):
                raise ValueError(f"weekly {field} must contain bounded diagnostic code values")
            for item in entries:
                match = WEEKLY_DIAGNOSTIC_CODE.fullmatch(item) if isinstance(item, str) else None
                if match is None or match.group(1) not in WEEKLY_DIAGNOSTIC_CODES:
                    raise ValueError(f"weekly {field} must contain bounded diagnostic code values")

    if value["status"] in {"verified", "verified-no-change"}:
        required_checks = (
            "profile_validation",
            "destination_validation",
            "publication_capability",
            "source_scope_selector",
            "source_inventory_complete",
            "source_permissions_complete",
            "source_exact_byte_captures",
            "source_inventory_stable",
            "current_source_coverage",
            "stored_snapshot_hashes",
            "branch_ancestry",
            "remote_commit_tree_manifest",
            "recovery_policy_satisfied",
            "older_recovery_policy_satisfied",
        )
        if any(value["checks"].get(name) is not True for name in required_checks):
            raise ValueError("verified weekly receipt is missing a required source or recovery check")
        if older_policy == "unknown":
            raise ValueError("verified weekly receipt cannot claim an unknown older recovery policy")
        if latest == "fresh" and value["checks"].get("full_latest_restore") is not True:
            raise ValueError("fresh latest recovery requires a verified full restore")
        if latest == "authorized_reuse" and "full_latest_restore" in value["checks"]:
            raise ValueError("reused latest recovery cannot claim a fresh full restore")
        if older == "fresh" and value["checks"].get("full_older_restore") is not True:
            raise ValueError("fresh older recovery requires a verified full restore")
        if older == "authorized_reuse" and "full_older_restore" in value["checks"]:
            raise ValueError("reused older recovery cannot claim a fresh full restore")
        if older == "not_due" and "full_older_restore" in value["checks"]:
            raise ValueError("not-due older recovery cannot claim a restore result")
        if latest not in {"fresh", "authorized_reuse"}:
            raise ValueError("verified weekly receipt requires latest snapshot recovery")
        if older not in {"fresh", "authorized_reuse", "not_due"}:
            raise ValueError("verified weekly receipt requires resolved older recovery policy")


def store_receipt(root, value):
    """Create one canonical receipt; allow exact retries and reject rewrites."""
    stem = value.get("run_id") if isinstance(value, dict) else None
    if not isinstance(stem, str):
        raise ValueError("receipt run_id is required")
    validate_receipt(value, stem)
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    directory = Path(root) / "receipts"
    if directory.is_symlink():
        raise ValueError("receipts directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}.json"
    if path.is_symlink():
        raise ValueError("receipt must not be a symlink")
    try:
        existing = path.read_bytes()
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if existing == payload:
            return existing
        raise ValueError("receipt with the same run ID has different bytes")
    if value.get("mode") == "weekly":
        _validate_new_weekly_execution(value)
    return _store_receipt_payload(root, stem, payload)


def _store_receipt_payload(root, stem, payload):
    directory = Path(root) / "receipts"
    if directory.is_symlink():
        raise ValueError("receipts directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}.json"
    if path.is_symlink():
        raise ValueError("receipt must not be a symlink")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = path.read_bytes()
        if existing == payload:
            return existing
        raise ValueError("receipt with the same run ID has different bytes")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        path.unlink(missing_ok=True)
        raise
    readback = path.read_bytes()
    if readback != payload:
        raise ValueError("receipt readback differs from finalized bytes")
    return readback


def validate_pending_weekly_v2_receipt(value):
    evidence = value.get("weekly_execution")
    required = {
        "version", "completed_phases", "last_completed_phase", "first_unfinished_phase",
        "stop_reason", "latest_recovery", "older_recovery_policy", "older_recovery",
        "older_recovery_commit",
    }
    if (value.get("mode") != "weekly"
            or value.get("status") not in {"verified", "verified-no-change", "incomplete", "failed"}
            or not isinstance(evidence, dict) or set(evidence) != required
            or type(evidence.get("version")) is not int or evidence["version"] != 2):
        raise ValueError("pending weekly import accepts only finalized version 2 receipts")
    phase_order = {phase: index for index, phase in enumerate(WEEKLY_V2_PHASES)}
    completed = evidence.get("completed_phases")
    if (not isinstance(completed, list) or not completed
            or any(not isinstance(phase, str) or phase not in phase_order for phase in completed)
            or len(completed) != len(set(completed))
            or completed != sorted(completed, key=phase_order.__getitem__)
            or "run_started" not in completed):
        raise ValueError("pending version 2 weekly receipt has an invalid completed phase list")
    last = evidence.get("last_completed_phase")
    first = evidence.get("first_unfinished_phase")
    if (last != completed[-1]
            or (first is not None and first not in phase_order)
            or first != next((phase for phase in WEEKLY_V2_PHASES if phase not in completed), None)):
        raise ValueError("pending version 2 weekly receipt has inconsistent phase results")
    reason = evidence.get("stop_reason")
    if not isinstance(reason, str) or reason not in WEEKLY_V2_STOP_REASONS:
        raise ValueError("pending version 2 weekly receipt has an invalid stop reason")
    stopped = first is not None
    finalized_failure = value["status"] == "failed" and not stopped and reason == "receipt_storage"
    if stopped != (reason != "none") and not finalized_failure:
        raise ValueError("pending version 2 weekly receipt has inconsistent stop evidence")
    if value["status"] in {"verified", "verified-no-change"}:
        if stopped or last != "older_snapshot_recovery":
            raise ValueError("verified version 2 weekly receipt requires all recovery phases complete")
    elif value["status"] == "incomplete" and not stopped:
        raise ValueError("incomplete version 2 weekly receipt requires an unfinished phase")
    elif value["status"] == "failed" and not stopped and not finalized_failure:
        raise ValueError("failed version 2 weekly receipt requires an unfinished phase or receipt storage failure")
    if value.get("scope") != "configured_scope" or value.get("exclusions") != "profile_exclusions_applied":
        raise ValueError("version 2 weekly receipt requires bounded scope and exclusion codes")
    if evidence.get("latest_recovery") not in {"fresh", "authorized_reuse", "incomplete", "not_attempted"}:
        raise ValueError("pending version 2 weekly receipt has an invalid latest recovery result")
    if evidence.get("older_recovery_policy") not in {"due", "not_due", "unknown"}:
        raise ValueError("pending version 2 weekly receipt has an invalid older recovery policy")
    if evidence.get("older_recovery") not in {
        "fresh", "authorized_reuse", "not_due", "incomplete", "not_attempted", "unknown",
    }:
        raise ValueError("pending version 2 weekly receipt has an invalid older recovery result")
    older_commit = evidence.get("older_recovery_commit")
    if older_commit is not None and (
        not isinstance(older_commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", older_commit)
    ):
        raise ValueError("pending version 2 weekly receipt has an invalid older recovery commit")
    latest = evidence["latest_recovery"]
    older_policy = evidence["older_recovery_policy"]
    older = evidence["older_recovery"]
    if (older_policy == "due" and older in {"not_due", "unknown"}
            or older_policy == "not_due" and older != "not_due"
            or older_policy == "unknown" and older != "unknown"):
        raise ValueError("pending version 2 weekly receipt has inconsistent older recovery evidence")
    if older_policy == "not_due" and older_commit is not None:
        raise ValueError("not-due version 2 older recovery cannot name a drill commit")
    if older_policy == "due" and older in {"fresh", "authorized_reuse"} and older_commit is None:
        raise ValueError("completed version 2 older recovery requires its selected commit")
    if latest in {"fresh", "authorized_reuse"} and "latest_snapshot_recovery" not in completed:
        raise ValueError("version 2 latest recovery is recorded before its phase completed")
    if latest in {"incomplete", "not_attempted"} and "latest_snapshot_recovery" in completed:
        raise ValueError("incomplete version 2 latest recovery cannot be marked complete")
    if older in {"fresh", "authorized_reuse", "not_due"} and "older_snapshot_recovery" not in completed:
        raise ValueError("version 2 older recovery is recorded before its phase completed")
    if older in {"incomplete", "not_attempted", "unknown"} and "older_snapshot_recovery" in completed:
        raise ValueError("incomplete version 2 older recovery cannot be marked complete")

    diagnostics = {
        "history_coverage": [value.get("history_coverage")],
        "restore_test": [value.get("restore_test")],
        "coverage_limits": value.get("coverage_limits"),
        "repaired_items": value.get("repaired_items"),
        "unrecoverable_gaps": value.get("unrecoverable_gaps"),
        "source_access_limits": value.get("source_access_limits"),
    }
    for field, entries in diagnostics.items():
        if not isinstance(entries, list):
            raise ValueError(f"version 2 weekly {field} must contain bounded diagnostic codes")
        for item in entries:
            match = WEEKLY_DIAGNOSTIC_CODE.fullmatch(item) if isinstance(item, str) else None
            if match is None or match.group(1) not in WEEKLY_V2_DIAGNOSTIC_CODES:
                raise ValueError(f"version 2 weekly {field} must contain bounded diagnostic codes")

    if value["status"] in {"verified", "verified-no-change"}:
        required_checks = (
            "source_scope_selector", "source_inventory_complete", "source_permissions_complete",
            "source_exact_byte_captures", "source_inventory_stable", "current_source_coverage",
            "stored_snapshot_hashes", "branch_ancestry", "remote_commit_tree_manifest",
            "recovery_policy_satisfied", "older_recovery_policy_satisfied",
        )
        if any(value["checks"].get(name) is not True for name in required_checks):
            raise ValueError("verified version 2 weekly receipt is missing source or recovery evidence")
        if older_policy == "unknown":
            raise ValueError("verified version 2 weekly receipt cannot claim an unknown older recovery policy")
        if latest == "fresh" and value["checks"].get("full_latest_restore") is not True:
            raise ValueError("fresh version 2 latest recovery requires a verified full restore")
        if latest == "authorized_reuse" and "full_latest_restore" in value["checks"]:
            raise ValueError("reused version 2 latest recovery cannot claim a fresh restore")
        if older == "fresh" and value["checks"].get("full_older_restore") is not True:
            raise ValueError("fresh version 2 older recovery requires a verified full restore")
        if older == "authorized_reuse" and "full_older_restore" in value["checks"]:
            raise ValueError("reused version 2 older recovery cannot claim a fresh restore")
        if older == "not_due" and "full_older_restore" in value["checks"]:
            raise ValueError("not-due version 2 older recovery cannot claim a restore result")
        if latest not in {"fresh", "authorized_reuse"}:
            raise ValueError("verified version 2 weekly receipt requires latest snapshot recovery")
        if older not in {"fresh", "authorized_reuse", "not_due"}:
            raise ValueError("verified version 2 weekly receipt requires resolved older recovery")

    reused = latest == "authorized_reuse" or older == "authorized_reuse"
    reused_entries = value.get("reused_manual_verifications")
    if reused:
        if (not value["checks"].get("manual_verification_reuse")
                or not value["checks"].get("recovery_policy_satisfied")
                or not isinstance(reused_entries, list) or not reused_entries):
            raise ValueError("authorized version 2 recovery reuse requires verified evidence entries")
        expected_commits = set()
        if latest == "authorized_reuse":
            if not value.get("snapshot_commit"):
                raise ValueError("version 2 latest reuse requires its snapshot commit")
            expected_commits.add(value["snapshot_commit"])
        if older == "authorized_reuse":
            if not older_commit:
                raise ValueError("version 2 older reuse requires its selected recovery commit")
            expected_commits.add(older_commit)
        seen_pairs = set()
        for entry in reused_entries:
            if not isinstance(entry, dict) or set(entry) != {"id", "snapshot_commit", "verified_on"}:
                raise ValueError("version 2 manual verification evidence has invalid fields")
            identifier, commit, date_value = (entry.get("id"), entry.get("snapshot_commit"),
                                              entry.get("verified_on"))
            if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier)
                    or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit)
                    or not isinstance(date_value, str)):
                raise ValueError("version 2 manual verification evidence is invalid")
            try:
                date.fromisoformat(date_value)
            except ValueError as exc:
                raise ValueError("version 2 manual verification date is invalid") from exc
            pair = (identifier, commit)
            if pair in seen_pairs:
                raise ValueError("version 2 manual verification evidence is duplicated")
            seen_pairs.add(pair)
        if {commit for _, commit in seen_pairs} != expected_commits:
            raise ValueError("version 2 manual verification does not match recovered snapshots")
    elif reused_entries is not None:
        raise ValueError("unused version 2 manual verification evidence is not allowed")


def store_pending_weekly_receipt(root, source):
    source = Path(source)
    if (source.is_symlink() or source.parent.is_symlink() or not source.is_file()
            or source.parent.name != "receipts"):
        raise ValueError("pending receipt source must be a direct regular file in a receipts directory")
    payload = source.read_bytes()

    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=destination_policy.unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("pending receipt source is not valid UTF-8 JSON") from exc
    except ValueError as exc:
        if str(exc).startswith("duplicate JSON key:"):
            raise ValueError("pending receipt JSON contains duplicate keys") from exc
        raise
    stem = value.get("run_id") if isinstance(value, dict) else None
    if (not isinstance(stem, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", stem)
            or source.name != f"{stem}.json"):
        raise ValueError("pending receipt filename must match its safe run ID")
    validate_receipt(value, stem)
    validate_pending_weekly_v2_receipt(value)
    return _store_receipt_payload(root, stem, payload)


def store_weekly_checkpoint(root, value):
    fields = {
        "version", "run_id", "last_completed_phase", "completed_phases",
        "observed_branch_head", "recorded_at",
    }
    if (not isinstance(value, dict) or set(value) != fields
            or type(value.get("version")) is not int or value["version"] != 3):
        raise ValueError("new weekly checkpoints require version 3")
    run_id = value.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id):
        raise ValueError("weekly checkpoint run_id is invalid")
    phase = value.get("last_completed_phase")
    if not isinstance(phase, str) or phase not in WEEKLY_PHASES:
        raise ValueError("weekly checkpoint phase is invalid")
    completed = value.get("completed_phases")
    if (not isinstance(completed, list) or not completed
            or any(not isinstance(item, str) or item not in WEEKLY_PHASES for item in completed)
            or len(completed) != len(set(completed))
            or completed != sorted(completed, key=WEEKLY_PHASES.index)
            or "run_started" not in completed
            or completed[-1] != phase):
        raise ValueError("weekly checkpoint completed_phases are invalid")
    head = value.get("observed_branch_head")
    if head is not None and (not isinstance(head, str)
                             or not capture_coverage.COMMIT_ID.fullmatch(head)):
        raise ValueError("weekly checkpoint branch head must be a full Git SHA or null")
    timestamp(value.get("recorded_at"))

    directory = Path(root) / "checkpoints"
    if directory.is_symlink():
        raise ValueError("weekly checkpoints directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run_id}.json"
    if path.is_symlink():
        raise ValueError("weekly checkpoint must not be a symlink")
    try:
        previous_payload = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        previous_payload = None
    if previous_payload is not None:
        previous = json.loads(previous_payload)
        if (not isinstance(previous, dict) or previous.get("version") != 3
                or previous.get("run_id") != run_id
                or previous.get("last_completed_phase") not in WEEKLY_PHASES
                or not isinstance(previous.get("completed_phases"), list)
                or previous.get("completed_phases")[-1:] != [previous["last_completed_phase"]]):
            raise ValueError("existing weekly checkpoint is malformed")
        if not set(previous["completed_phases"]) <= set(completed):
            raise ValueError("weekly checkpoint cannot discard completed phases")

    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{run_id}.", suffix=".tmp", dir=directory)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        readback = path.read_bytes()
        if readback != payload:
            raise ValueError("weekly checkpoint readback differs from written bytes")
        return readback
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def validate_receipt(value, stem, *, discovery_keys=None):
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise ValueError("receipt schema_version must be 1")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", stem) or value.get("run_id") != stem:
        raise ValueError("receipt run_id must match its safe filename")
    if value.get("mode") not in {"daily", "weekly", "manual", "restore"}:
        raise ValueError("invalid receipt mode")
    if value.get("status") not in {"verified", "verified-no-change", "incomplete", "failed"}:
        raise ValueError("invalid receipt status")
    if timestamp(value.get("ended_at")) < timestamp(value.get("started_at")):
        raise ValueError("receipt ends before it starts")
    for field in ("scope", "exclusions", "history_coverage"):
        if not isinstance(value.get(field), str) or not value[field].strip():
            raise ValueError(f"receipt requires {field}")
    lists = ["coverage_limits"]
    if value["mode"] == "weekly":
        lists += ["repaired_items", "unrecoverable_gaps", "source_access_limits"]
        if not isinstance(value.get("restore_test"), str) or not value["restore_test"].strip():
            raise ValueError("weekly receipt requires restore_test")
    for field in lists:
        if not isinstance(value.get(field), list) or any(not isinstance(item, str) for item in value[field]):
            raise ValueError(f"receipt requires string list {field}")
    for field, keys in (("counts", ("records", "bytes", "changed", "deleted")),
                        ("discovery", discovery_keys if discovery_keys is not None else
                         ("listing_calls", "content_reads", "duplicates", "pointer_cycles", "retries"))):
        obj = value.get(field)
        if not isinstance(obj, dict) or any(type(obj.get(key)) is not int or obj[key] < 0 for key in keys):
            raise ValueError(f"receipt requires nonnegative integer {field}")
    checks = value.get("checks")
    if not isinstance(checks, dict) or not {"local_snapshot", "remote_snapshot"} <= checks.keys() or any(type(v) is not bool for v in checks.values()):
        raise ValueError("receipt requires boolean snapshot checks")
    destination_exclusions = value.get("destination_exclusions", [])
    try:
        normalized_exclusions = destination_policy.normalize_exclusions(destination_exclusions)
    except destination_policy.DestinationPolicyError as exc:
        raise ValueError(f"invalid destination_exclusions: {exc}") from exc
    if normalized_exclusions != destination_exclusions:
        raise ValueError("destination_exclusions must use normalized literal paths")
    preservation = value.get("destination_preservation")
    if destination_exclusions:
        required_fields = {"status", "protected_roots", "baseline_commit", "content_commit"}
        allowed_fields = required_fields | {"operational_commit"}
        if not isinstance(preservation, dict) or set(preservation) not in (
            required_fields, allowed_fields
        ):
            raise ValueError("destination exclusions require separate preservation evidence")
        if preservation.get("status") not in {
            "staged_preserved", "content_preserved", "preserved", "unverified", "failed"
        }:
            raise ValueError("invalid destination preservation status")
        try:
            roots = destination_policy.normalize_exclusions(preservation.get("protected_roots"))
        except destination_policy.DestinationPolicyError as exc:
            raise ValueError(f"invalid destination preservation roots: {exc}") from exc
        if roots != destination_exclusions:
            raise ValueError("destination preservation roots differ from configured exclusions")
        for field in ("baseline_commit", "content_commit", "operational_commit"):
            commit = preservation.get(field)
            if commit is not None and (not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit)):
                raise ValueError(f"destination preservation {field} must be a full Git SHA or null")
        expected_commit_fields = {
            "staged_preserved": (True, False, False),
            "content_preserved": (True, True, False),
            "preserved": (True, True, True),
        }.get(preservation["status"])
        if expected_commit_fields and tuple(
            preservation.get(field) is not None
            for field in ("baseline_commit", "content_commit", "operational_commit")
        ) != expected_commit_fields:
            raise ValueError("destination preservation commit evidence does not match its status")
    elif preservation is not None:
        raise ValueError("destination preservation evidence requires configured exclusions")
    sha = value.get("snapshot_commit")
    if "snapshot_commit" not in value or (sha is not None and (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha))):
        raise ValueError("receipt requires full snapshot SHA or null")
    published = value.get("published_content_commit")
    if "published_content_commit" in value and (not isinstance(published, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", published)):
        raise ValueError("published_content_commit requires a full Git SHA")
    if bool(sha) != checks["remote_snapshot"]:
        raise ValueError("snapshot SHA and remote verification must agree")
    if type(value.get("current_state_complete")) is not bool:
        raise ValueError("receipt requires current_state_complete")
    capture_coverage = None
    outcome_statuses = None
    if "capture_coverage" in value:
        capture_coverage, outcome_statuses = _validate_capture_coverage(value["capture_coverage"])
        if value["current_state_complete"] and not capture_coverage["coverage_complete"]:
            raise ValueError("receipt cannot claim complete current state with incomplete capture coverage")
    verified = value["status"] in {"verified", "verified-no-change"}
    if verified and (not sha or not all(checks[k] for k in ("local_snapshot", "remote_snapshot")) or not value["current_state_complete"]):
        raise ValueError("verified receipt requires complete, checked snapshot")
    if verified and capture_coverage is not None and not capture_coverage["coverage_complete"]:
        raise ValueError("verified receipt cannot claim incomplete capture coverage")
    if verified and destination_exclusions and preservation["status"] not in {
        "content_preserved", "preserved"
    }:
        raise ValueError("verified receipt requires complete destination preservation evidence")
    if (verified and destination_exclusions
            and preservation["content_commit"] != sha):
        raise ValueError(
            "verified receipt requires destination preservation content_commit to match snapshot_commit"
        )
    if verified and value["mode"] == "weekly" and any(
        checks.get(key) is False for key in ("full_latest_restore", "full_older_restore")
    ):
        raise ValueError("verified weekly receipt cannot contain a failed recovery drill")
    if not verified and value["current_state_complete"]:
        raise ValueError("failed/incomplete receipt cannot claim completeness")
    if value["status"] == "verified-no-change" and (value["counts"]["changed"] or value["counts"]["deleted"]):
        raise ValueError("no-change receipt contains changes")
    if value["status"] == "verified-no-change" and capture_coverage is not None and (
        capture_coverage["content_change_required"]
        or capture_coverage["outcome_counts"]["captured"]
    ):
        raise ValueError("verified-no-change receipt contains capture changes")
    if "personal_data_additions" in value:
        additions = validate_personal_data_additions(value["personal_data_additions"])
        if additions and (
            value["status"] == "failed" or not sha
            or not checks["local_snapshot"] or not checks["remote_snapshot"]
        ):
            raise ValueError("personal-data additions require independently verified snapshot content")
        if additions and capture_coverage is not None:
            prior = set(capture_coverage["prior_identity_references"])
            for entry in additions:
                display = entry["display_reference"]
                if (outcome_statuses.get(display) != "captured"
                        or capture_coverage["prior_identity_state"] == "unknown"
                        or display in prior):
                    raise ValueError("personal-data addition does not match a newly captured outcome")
    return value


def validate_new_weekly_receipt(value, stem=None):
    if not isinstance(value, dict):
        raise ValueError("new weekly receipt must be an object")
    if value.get("mode") != "weekly":
        raise ValueError("new weekly receipt must use weekly mode")
    validate_receipt(value, value.get("run_id") if stem is None else stem)
    _validate_new_weekly_execution(value)


def legacy_entries(root):
    """Read the explicit historical-byte allowlist; never infer it from failures."""
    index = root / "backup-index.json"
    if index.is_symlink():
        raise ValueError("backup index must not be a symlink")
    manifest = json.loads(index.read_text(encoding="utf-8")) if index.exists() else {}
    if not isinstance(manifest, dict):
        raise ValueError("backup index must be an object")
    entries = manifest.get("legacy_receipts", [])
    if not isinstance(entries, list):
        raise ValueError("legacy_receipts must be a list")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("legacy receipt entry must be an object")
        path = entry.get("repository_path")
        if not isinstance(path, str) or not re.fullmatch(r"receipts/[A-Za-z0-9][A-Za-z0-9_-]*\.json", path):
            raise ValueError("legacy receipt requires a direct safe receipt path")
        key = path.casefold()
        if key in result:
            raise ValueError("duplicate legacy receipt path")
        if type(entry.get("byte_size")) is not int or entry["byte_size"] < 0:
            raise ValueError("legacy receipt requires byte_size")
        if not isinstance(entry.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise ValueError("legacy receipt requires sha256")
        if not isinstance(entry.get("provenance"), str) or not entry["provenance"].strip():
            raise ValueError("legacy receipt requires reviewed provenance")
        result[key] = entry
    return result


def validate_legacy_receipt(value, stem):
    """Recognize inspected historical formats without translating their claims."""
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise ValueError("unsupported legacy receipt schema")
    mode = value.get("mode")
    if mode == "daily-missed-recovery":
        # The inspected historical variant may use its original discovery counters.
        discovery = value.get("discovery")
        keys = ("listing_pages", "inventory_items", "configured_records", "stable_rechecks", "pointer_cycles") if (
            isinstance(discovery, dict) and "listing_pages" in discovery
        ) else None
        validate_receipt(value | {"mode": "daily"}, stem, discovery_keys=keys)
        return
    prefix = {"daily-sync": "daily-", "weekly-reconciliation": "weekly-"}.get(mode)
    if prefix is None or "status" in value or stem != prefix + str(value.get("run_id")):
        raise ValueError("unknown incompatible receipt; modern receipts cannot be exempted")
    if value.get("result") not in {"verified", "verified-no-change", "incomplete", "failed"}:
        raise ValueError("invalid historical result")
    if timestamp(value.get("ended_at")) < timestamp(value.get("started_at")):
        raise ValueError("legacy receipt ends before it starts")
    for field in ("source", "destination", "checks"):
        if not isinstance(value.get(field), dict) or not value[field]:
            raise ValueError(f"legacy receipt requires {field}")
    for field in (("reconciliation", "coverage") if mode == "daily-sync" else ("restore_test", "history_coverage")):
        if not value.get(field):
            raise ValueError(f"legacy receipt requires {field}")


def load_receipts(root):
    return _load_receipts(root, legacy_entries(root))


def _load_receipts(root, legacy):
    directory = root / "receipts"
    if directory.is_symlink():
        raise ValueError("receipt directory must not be a symlink")
    result = []
    seen = set()
    if directory.exists():
        for path in sorted(directory.iterdir()):
            if path.is_symlink() or not path.is_file() or path.suffix != ".json":
                raise ValueError("receipts must be direct regular JSON files")
            raw = path.read_bytes()
            value = json.loads(raw.decode("utf-8"))
            key = f"receipts/{path.name}".casefold()
            if key in seen:
                raise ValueError("case-colliding receipt paths")
            seen.add(key)
            if key in legacy:
                entry = legacy[key]
                if f"receipts/{path.name}" != entry["repository_path"] or len(raw) != entry["byte_size"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                    raise ValueError("legacy receipt bytes differ from reviewed evidence")
                validate_legacy_receipt(value, path.stem)
            else:
                result.append(validate_receipt(value, path.stem))
    if legacy.keys() - seen:
        raise ValueError("missing reviewed legacy receipts")
    return sorted(result, key=lambda r: (timestamp(r["ended_at"]), r["run_id"]), reverse=True)


def cell(value):
    # Escape Markdown/HTML so source metadata cannot inject links or table rows.
    text = " ".join(str(value).split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\|`*_[\]])", r"\\\1", text)


def _format_age(seconds):
    if seconds < 60:
        return "under one minute" if seconds == 0 else f"{seconds} seconds"
    units = ((86400, "day"), (3600, "hour"), (60, "minute"))
    remaining = seconds
    parts = []
    for size, label in units:
        count, remaining = divmod(remaining, size)
        if count:
            parts.append(f"{count} {label}{'' if count == 1 else 's'}")
    return " ".join(parts)


def render_block(receipts, legacy_count=0):
    lines = [START, "## Backup status", ""]
    if legacy_count:
        lines += [f"{legacy_count} reviewed historical receipts retained unchanged; excluded from current results.", ""]
    for mode, limit, title in (("weekly", 1, "Latest weekly result"), ("daily", 7, "Latest daily results")):
        lines += [f"### {title}", ""]
        selected = [r for r in receipts if r["mode"] == mode][:limit]
        if not selected:
            lines += [f"No {mode} results recorded.", ""]
            continue
        lines += ["| Completed | Result | Records / bytes | Coverage | Preservation | Receipt |", "| --- | --- | --- | --- | --- | --- |"]
        for r in selected:
            coverage = ("Complete current state" if r["current_state_complete"] else "Incomplete current state")
            coverage += "; history: " + r["history_coverage"]
            if r["coverage_limits"]:
                coverage += "; " + "; ".join(r["coverage_limits"])
            capture = r.get("capture_coverage")
            if capture is not None:
                counts = capture["outcome_counts"]
                coverage += (
                    "; outcomes: "
                    f"backed-up changed/new {counts['captured']}, unchanged {counts['unchanged']}, "
                    f"stale-retained {counts['stale-retained']}, newly-blocked {counts['newly-blocked']}, "
                    f"dependent-deferred {counts['deferred-dependent']}, stored-only {counts['stored-only']}, "
                    f"unselected-retained {counts['unselected-retained']}, "
                    f"owner-removed {counts['owner-removed']}"
                )
                coverage += (
                    f"; required reference gaps {capture['required_reference_gaps']} "
                    f"(unknown-identity reference gaps {capture['unknown_identity_reference_gaps']})"
                )
                ages = capture["age_seconds"]
                if ages["known_source_change"]:
                    coverage += "; known source-change ages: " + ", ".join(
                        _format_age(item) for item in ages["known_source_change"]
                    )
                if ages["first_observed_lower_bound"]:
                    coverage += "; first-observed lower bound: " + ", ".join(
                        "at least " + _format_age(item)
                        for item in ages["first_observed_lower_bound"]
                    )
                coverage += f"; unknown age items: {ages['unknown']}"
            if mode == "weekly":
                coverage += "; restore: " + r["restore_test"]
            preservation = r.get("destination_preservation")
            if preservation is None:
                preservation_label = "not configured" if "destination_exclusions" in r else "not recorded"
            else:
                preservation_label = preservation["status"]
            lines.append(f"| {cell(r['ended_at'])} | {r['status']} | {r['counts']['records']} / {r['counts']['bytes']} | {cell(coverage)} | {cell(preservation_label)} | [{r['run_id']}](receipts/{r['run_id']}.json) |")
        lines.append("")
    return "\n".join(lines + [END])


def update_readme(original, block):
    if START not in original and END not in original:
        return original + ("\n\n" if original else "") + block + "\n"
    if original.count(START) != 1 or original.count(END) != 1 or original.index(START) > original.index(END):
        raise ValueError("README has ambiguous status markers")
    start, end = original.index(START), original.index(END) + len(END)
    return original[:start] + block + original[end:]


def migrate_readme(original, plan):
    """Remove only reviewed byte ranges from an exact README, outside its block."""
    raw = original.encode("utf-8")
    if not isinstance(plan, dict) or plan.get("readme_sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("README differs from reviewed migration source")
    ranges = plan.get("remove_ranges")
    if not isinstance(ranges, list) or not ranges:
        raise ValueError("migration requires explicit remove_ranges")
    # Validate markers even before changing any text.
    update_readme(original, render_block([]))
    block_start = raw.find(START.encode())
    block_end = raw.find(END.encode()) + len(END.encode()) if block_start >= 0 else -1
    previous = 0
    pieces = []
    for item in ranges:
        if not isinstance(item, dict):
            raise ValueError("migration range must be an object")
        start, end = item.get("start"), item.get("end")
        if type(start) is not int or type(end) is not int or not previous <= start < end <= len(raw):
            raise ValueError("migration ranges must be ordered, nonoverlapping byte offsets")
        removed = raw[start:end]
        if (start and raw[start - 1] != 10) or (end < len(raw) and raw[end - 1] != 10):
            raise ValueError("migration ranges must follow line boundaries")
        if block_start >= 0 and start < block_end and end > block_start:
            raise ValueError("migration must not remove the generated status block")
        if hashlib.sha256(removed).hexdigest() != item.get("sha256"):
            raise ValueError("migration range differs from reviewed bytes")
        if not re.match(rb"## (?:Verified structural cutover|(?:Weekly reconciliation|Daily sync(?: retry)?|Missed daily sync) [^\r\n]+)(?:\r?\n)", removed):
            raise ValueError("migration range must start with a reviewed legacy log heading")
        pieces.append(raw[previous:start])
        previous = end
    pieces.append(raw[previous:])
    return b"".join(pieces).decode("utf-8")


def process(root, write=False, migration_plan=None):
    legacy = legacy_entries(root)
    receipts = _load_receipts(root, legacy)
    path = root / "README.md"
    if path.is_symlink():
        raise ValueError("README must not be a symlink")
    original = path.read_bytes().decode("utf-8") if path.exists() else ""
    base = migrate_readme(original, migration_plan) if migration_plan is not None else original
    updated = update_readme(base, render_block(receipts, len(legacy)))
    if write:
        path.write_bytes(updated.encode("utf-8"))
    elif migration_plan is not None:
        return "".join(difflib.unified_diff(original.splitlines(keepends=True), updated.splitlines(keepends=True), fromfile="README.md (before)", tofile="README.md (proposed)"))
    elif original != updated:
        raise ValueError("README status block is missing or stale; run reporting.py ROOT --write")
    return len(receipts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path)
    parser.add_argument("--write", action="store_true", help="replace only the README status block")
    parser.add_argument("--migration-plan", type=Path, help="preview reviewed legacy-log removals; --write applies them locally")
    parser.add_argument("--derive-additions", type=Path, metavar="INPUT.json",
                        help="derive personal-data additions from verified snapshot and authorization context")
    parser.add_argument("--weekly-diagnostic-codes", action="store_true",
                        help="also map derived coverage limits to bounded weekly receipt codes")
    parser.add_argument("--store-receipt", type=Path, metavar="RECEIPT.json",
                        help="create an immutable receipt below ROOT or accept its exact-byte retry")
    parser.add_argument("--import-pending-weekly-receipt", type=Path, metavar="FALLBACK_RECEIPT.json",
                        help="copy exact bytes from a finalized version 2 incomplete/failed weekly receipt")
    parser.add_argument("--store-weekly-checkpoint", type=Path, metavar="CHECKPOINT.json",
                        help="atomically store bounded weekly progress below ROOT")
    args = parser.parse_args()
    try:
        if args.store_weekly_checkpoint is not None:
            if args.root is None:
                parser.error("ROOT is required with --store-weekly-checkpoint")
            if (args.write or args.migration_plan is not None or args.derive_additions is not None
                    or args.store_receipt is not None or args.import_pending_weekly_receipt is not None
                    or args.weekly_diagnostic_codes):
                parser.error("--store-weekly-checkpoint cannot be combined with other reporting actions")
            value = json.loads(args.store_weekly_checkpoint.read_text(encoding="utf-8"))
            payload = store_weekly_checkpoint(args.root, value)
            print(json.dumps({"status": "stored", "run_id": value["run_id"],
                              "bytes": len(payload), "readback": "verified"},
                             sort_keys=True, separators=(",", ":")))
            return
        if args.store_receipt is not None:
            if args.root is None:
                parser.error("ROOT is required with --store-receipt")
            if (args.write or args.migration_plan is not None or args.derive_additions is not None
                    or args.store_weekly_checkpoint is not None or args.weekly_diagnostic_codes
                    or args.import_pending_weekly_receipt is not None):
                parser.error("--store-receipt cannot be combined with other reporting actions")
            value = json.loads(args.store_receipt.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("receipt input must be a JSON object")
            payload = store_receipt(args.root, value)
            print(json.dumps({"status": "stored-or-identical", "run_id": value.get("run_id"),
                              "bytes": len(payload), "readback": "verified"},
                             sort_keys=True, separators=(",", ":")))
            return
        if args.import_pending_weekly_receipt is not None:
            if args.root is None:
                parser.error("ROOT is required with --import-pending-weekly-receipt")
            if (args.write or args.migration_plan is not None or args.derive_additions is not None
                    or args.store_weekly_checkpoint is not None or args.store_receipt is not None
                    or args.weekly_diagnostic_codes):
                parser.error("--import-pending-weekly-receipt cannot be combined with other reporting actions")
            payload = store_pending_weekly_receipt(args.root, args.import_pending_weekly_receipt)
            value = json.loads(payload.decode("utf-8"))
            print(json.dumps({"status": "imported-or-identical", "run_id": value["run_id"],
                              "bytes": len(payload), "readback": "verified"},
                             sort_keys=True, separators=(",", ":")))
            return
        if args.derive_additions is not None:
            if (args.root is not None or args.write or args.migration_plan is not None
                    or args.store_receipt is not None or args.import_pending_weekly_receipt is not None):
                parser.error("--derive-additions cannot be combined with ROOT, --write, --migration-plan, or receipt storage")
            packet = json.loads(args.derive_additions.read_text(encoding="utf-8"))
            if not isinstance(packet, dict) or set(packet) != {
                "prior_snapshot", "current_snapshot", "included_records", "authorization_results"
            }:
                raise ValueError("addition input requires prior_snapshot, current_snapshot, included_records, and authorization_results")
            result = derive_personal_data_additions(
                packet["prior_snapshot"], packet["current_snapshot"],
                packet["included_records"], packet["authorization_results"],
            )
            if args.weekly_diagnostic_codes:
                result["weekly_coverage_codes"] = weekly_coverage_codes(result["coverage_limits"])
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
            return
        if args.weekly_diagnostic_codes:
            parser.error("--weekly-diagnostic-codes requires --derive-additions")
        if args.root is None:
            parser.error("ROOT is required unless --derive-additions is used")
        plan = json.loads(args.migration_plan.read_text(encoding="utf-8")) if args.migration_plan else None
        count = process(args.root, args.write, plan)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"FAIL {exc}\n")
    if args.migration_plan and not args.write:
        print(count, end="")
    else:
        print(json.dumps({"status": "valid", "receipts": count}))


if __name__ == "__main__":
    main()
