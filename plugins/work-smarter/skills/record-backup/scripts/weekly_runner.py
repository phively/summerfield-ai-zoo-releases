#!/usr/bin/env python3
"""Drive one weekly audit through a local JSON protocol with its provider broker."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from check_destination_preservation import check_preservation, verify_staged_tree
from check_manual_verification import eligible
import check_source_scope as scope
from component_metadata import read_installed
import reporting
import resolve_older_drill as cadence
import validate_snapshot

PHASES = reporting.WEEKLY_PHASES
DISPOSITIONS = {
    "captured", "unchanged", "stale-retained", "retained-out-of-scope",
    "newly-blocked", "deferred-dependent", "unresolved",
}
STAGED_OUTCOMES = {
    "retained-out-of-scope": "stored-only", "unresolved": "unselected-retained",
}
WRITE_BLOCKERS = {
    "branch_race", "destination_safety", "publication_capability", "remote_readback", "snapshot_validation",
    "profile_identity_conflict",
}
REASONS = {
    "profile_validation": "profile_or_authority",
    "destination_validation": "destination_safety",
    "publication_capability": "publication_capability",
    "candidate_inventory": "inventory",
    "eligibility_selection": "eligibility_selection",
    "permissions_and_capture": "permission_or_source_access",
    "source_recheck_and_validation": "snapshot_validation",
    "content_publication_and_readback": "publication_capability",
    "latest_snapshot_recovery": "latest_recovery",
    "older_snapshot_recovery": "older_recovery",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def now():
    return cadence.utc(datetime.now(timezone.utc))


def runner_hash():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def start(run_id, mode, started_at):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id):
        raise ValueError("invalid run ID")
    return {
        "run_id": run_id, "mode": mode, "started_at": cadence.utc(reporting.timestamp(started_at)),
        "sequence": 0, "phases": {"run_started": "complete"},
        "runner_sha256": runner_hash(),
        "record_backup_component": read_installed(),
        "latest_recovery": "not_attempted", "older_recovery": "unknown",
    }


def complete(state, phase):
    return state["phases"].get(phase) == "complete"


def can_publish(state):
    return (
        state["mode"] == "publish" and complete(state, "publication_capability")
        and WRITE_BLOCKERS.isdisjoint(state.get("reasons", {}).values())
    )


def request(state):
    def operation(action, **kwargs):
        return {"action": action, **kwargs}

    for phase in PHASES:
        if phase in state["phases"]:
            continue
        if phase == "destination_validation" and not complete(state, "profile_validation"):
            continue
        if phase == "publication_capability":
            if state.get("pinned_head") and complete(state, "destination_validation"):
                return operation(phase, allow_probe=False)
            continue
        if phase == "candidate_inventory" and not complete(state, "profile_validation"):
            continue
        if phase == "candidate_inventory" and "profile_identity_conflict" in state.get("reasons", {}).values():
            continue
        if phase == "eligibility_selection":
            continue  # Runs synchronously as part of inventory submission.
        if phase == "permissions_and_capture":
            if "scope" in state:
                return operation(phase, selection=state["scope"],
                                 indexed_identities=state.get("indexed_identities", []))
            continue
        if phase == "source_recheck_and_validation":
            if "dispositions" in state and state.get("pinned_head"):
                return operation(phase, expected_head=state["pinned_head"],
                                 dispositions=state["dispositions"])
            continue
        if phase == "content_publication_and_readback":
            change = state.get("content_change")
            if complete(state, "source_recheck_and_validation") and (
                change is False or (change is True and can_publish(state))
            ):
                return operation(phase, allow_git_write=change is True,
                                 expected_head=state["pinned_head"],
                                 staged_commit=state.get("staged_commit"),
                                 staged_tree_id=state.get("staged_tree_id"))
            continue
        if phase == "latest_snapshot_recovery":
            if state.get("pinned_head"):
                return operation(phase, commit=state.get("verified_content_commit", state["pinned_head"]))
            continue
        if phase == "older_snapshot_recovery":
            if not state.get("pinned_head"):
                continue
            latest = state.get("verified_content_commit", state["pinned_head"])
            if "older_policy" not in state:
                return operation("older_policy", latest_snapshot_commit=latest)
            if state["older_policy"]["target_commit"]:
                return operation(phase, commit=state["older_policy"]["target_commit"])
            if state["older_policy"]["target_status"] == "history_unconfirmed":
                return operation("older_target_history", latest_snapshot_commit=latest)
            continue
        return operation(phase)

    if "receipt_sha256" not in state:
        return operation("finalize_receipt")
    if "fallback_readback" not in state:
        return operation("fallback_readback", receipt_sha256=state["receipt_sha256"],
                         allow_git_write=False)
    if (can_publish(state) and "github_readback" not in state
            and (not state["protected_roots"] or state.get("content_preservation") == "content_preserved")):
        return operation("github_readback", allow_git_write=True,
                         expected_head=state.get("verified_content_commit", state["pinned_head"]),
                         receipt_sha256=state["receipt_sha256"])
    if state.get("github_readback") and "publication_record_readback" not in state:
        record = state["publication_record"]
        return operation("publication_record_readback", record=record, allow_git_write=False,
                         record_sha256=hashlib.sha256(canonical(record)).hexdigest())
    return operation(
        "done", fallback_readback=state["fallback_readback"],
        github_readback=state.get("github_readback"),
        publication_record_readback=state.get("publication_record_readback"),
        receipt_persisted=bool(state["fallback_readback"] or state.get("github_readback")),
    )


def phase_result(state, phase, outcome, reason=None):
    state["phases"][phase] = outcome
    if outcome != "complete":
        state.setdefault("reasons", {})[phase] = reason or REASONS[phase]


def validate_dispositions(state, rows):
    selected = {scope.key(row["identity"]) for row in state["scope"]["selected"]}
    indexed = {scope.key(item) for item in state.get("indexed_identities", [])}
    required = selected | indexed
    outside = {scope.key(row["identity"]) for row in state["scope"]["outside_scope"]}
    if not isinstance(rows, list):
        raise ValueError("record dispositions must be a list")
    seen = set()
    for row in rows:
        record = scope.key(scope.identity(row["identity"], "disposition"))
        status = row["status"]
        if record in seen or status not in DISPOSITIONS or record not in required:
            raise ValueError("invalid or duplicate record disposition")
        if record in selected:
            valid = (
                status not in {"retained-out-of-scope", "unresolved"}
                and (status != "unchanged" or record in indexed)
                and (status != "stale-retained" or record in indexed)
                and (status != "newly-blocked" or record not in indexed)
            )
        else:
            valid = status == "unresolved" or (
                status == "retained-out-of-scope" and record in outside
                and state["scope"]["complete"]
            )
        if not valid:
            raise ValueError("record disposition conflicts with selection or baseline")
        seen.add(record)
    if seen != required:
        raise ValueError("dispositions must cover all selected and indexed identities")
    return state["scope"]["complete"] and all(
        row["status"] in {"captured", "unchanged", "retained-out-of-scope"} for row in rows
    )


def recovery(state, request_data, evidence, phase):
    if evidence.get("commit") != request_data["commit"]:
        raise ValueError("recovery response does not match its pinned commit")
    result = evidence.get("result")
    if result not in ("fresh", "authorized_reuse") or evidence.get("mappings_verified") is not True:
        raise ValueError("recovery requires independently verified mappings")
    root = Path(evidence["snapshot_root"])
    validate_snapshot.validate(root, root / "backup-index.json", **validation_options(evidence))
    if result == "authorized_reuse":
        checks = evidence.get("reuse_packets")
        if not isinstance(checks, list) or not checks:
            raise ValueError("recovery reuse requires evidence bound to its pinned commit")
        records = json.loads((root / "backup-index.json").read_bytes())["records"]
        recovered = {scope.key(item): item for item in records}
        fresh = {scope.key(row["identity"]): row.get("source_evidence")
                 for row in state.get("dispositions", []) if row["status"] in ("captured", "unchanged")}
        approvals = state["manual_remote_verifications"]
        reused = state.setdefault("reused_manual_verifications", [])
        seen = set()
        for item in checks:
            entry = item["entry"]
            key = scope.key(scope.identity(item["record"], "reused record"))
            original = recovered.get(key)
            source = fresh.get(key)
            approved = [
                approval for approval in approvals if eligible(
                    approval, source, state["destination"], item["remote_blob_id"],
                    state["started_at"].split("T", 1)[0],
                )
            ]
            if (item.get("snapshot_commit") != request_data["commit"] or approved != [entry]
                    or not original or key in seen or source != item["record"] or any(
                        source.get(field) != original.get(field)
                        for field in ("repository_path", "source_version", "byte_size", "sha256")
                    )):
                raise ValueError("recovery reuse does not match the authorized binary evidence")
            seen.add(key)
            row = {"id": entry["id"], "snapshot_commit": request_data["commit"],
                   "verified_on": entry["verified_on"]}
            if row not in reused:
                reused.append(row)
    state["latest_recovery" if phase == "latest_snapshot_recovery" else "older_recovery"] = result
    if phase == "latest_snapshot_recovery":
        state["verified_snapshot_commit"] = request_data["commit"]


def validation_options(evidence):
    options = evidence.get("validation", {})
    if not isinstance(options, dict) or options.keys() - {
        "destination_policy", "policy_expectations", "coverage_expectations",
        "baseline_root", "baseline_manifest_path", "baseline_commit",
    }:
        raise ValueError("invalid snapshot validation options")
    return {key: Path(value) if key in {"baseline_root", "baseline_manifest_path"} else value
            for key, value in options.items()}


def verify_protected_paths(state, evidence, status, commit):
    if not state["protected_roots"]:
        return
    packet = evidence["preservation_packet"]
    result = check_preservation(packet)
    if (
        result["status"] != status or result["publication_commit"] != commit
        or result["destination"] != state["destination"]
        or result["protected_roots"] != state["protected_roots"]
        or result["baseline_commit"] != state["pinned_head"]
    ):
        raise ValueError("protected-path evidence does not match the run")
    staged_tree = state.get("staged_tree_id")
    if staged_tree and (
        packet["staged"]["tree_id"] != staged_tree
        or (packet["publications"] and packet["publications"][0]["tree_id"] != staged_tree)
    ):
        raise ValueError("protected-path evidence references a different staged tree")


def accept_phase(state, current, evidence):
    phase = current["action"]
    if phase == "profile_validation":
        destination = evidence["destination"]
        if not isinstance(destination, dict) or set(destination) != {"repository", "branch"} or any(
            not isinstance(value, str) or not value.strip() for value in destination.values()
        ):
            raise ValueError("profile requires a repository and branch")
        state["destination"] = destination
        state["protected_roots"] = reporting.destination_policy.normalize_exclusions(
            evidence.get("protected_roots", []),
        )
        state["policy"] = evidence.get("older_snapshot_recovery")
        state["profile_identity"] = scope.identity(evidence["profile_identity"], "canonical profile")
    elif phase == "destination_validation":
        if (evidence.get("private_and_pinned") is not True
                or evidence.get("destination") != state["destination"]
                or not cadence.commit_id(evidence.get("head"))):
            raise ValueError("destination evidence requires a verified private pinned head")
        raw = evidence.get("indexed_identities")
        if not isinstance(raw, list):
            raise ValueError("destination evidence requires a pinned index inventory")
        indexed = [scope.identity(item, "indexed record") for item in raw]
        if len(indexed) != len({scope.key(item) for item in indexed}):
            raise ValueError("duplicate pinned index identity")
        approvals = evidence.get("manual_remote_verifications", [])
        if not isinstance(approvals, list):
            raise ValueError("invalid pinned approval list")
        state.update(pinned_head=evidence["head"], indexed_identities=indexed,
                     manual_remote_verifications=approvals)
        pinned_profile = evidence.get("indexed_profile_identity")
        if pinned_profile is None and indexed:
            phase_result(state, phase, "blocked")
            return
        if pinned_profile is not None:
            pinned_profile = scope.identity(pinned_profile, "pinned index profile")
            if pinned_profile not in indexed:
                raise ValueError("pinned profile must be part of the pinned index")
            if pinned_profile != state["profile_identity"]:
                phase_result(state, phase, "blocked", "profile_identity_conflict")
                return
    elif phase == "publication_capability":
        if (evidence.get("conditional_non_forced") is not True
                or evidence.get("head") != state["pinned_head"]
                or (not current["allow_probe"] and evidence.get("probe_writes") is not False)):
            raise ValueError("publication capability requires a verified conditional ref update")
    elif phase == "candidate_inventory":
        packet = evidence["scope_packet"]
        try:
            selection = scope.select_sources(packet)
        except scope.ScopeError:
            state["selection_exit_status"] = 2
            phase_result(state, phase, "blocked")
            phase_result(state, "eligibility_selection", "blocked")
            return
        profile_conflict = scope.identity(packet["profile"], "selector profile") != state["profile_identity"]
        inventory_outcome = "complete" if selection["candidate_enumeration"]["complete"] else "partial"
        phase_result(state, phase, inventory_outcome, "profile_identity_conflict" if profile_conflict else None)
        if profile_conflict:
            phase_result(state, "eligibility_selection", "blocked", "profile_identity_conflict")
            return
        state["scope"] = selection
        state["selection_exit_status"] = 0 if selection["complete"] else 1
        phase_result(state, "eligibility_selection", "complete")
        return
    elif phase == "permissions_and_capture":
        rows = evidence["dispositions"]
        profile = state["profile_identity"]
        known = {scope.key(row["identity"]) for row in state["scope"]["selected"]}
        known.update(scope.key(item) for item in state["indexed_identities"])
        if isinstance(rows, list):
            for row in rows:
                identity = scope.identity(row["identity"], "disposition")
                if (identity["source_provider"] == profile["source_provider"]
                        and identity["source_id"] == profile["source_id"]
                        and scope.key(identity) not in known):
                    phase_result(state, phase, "blocked", "profile_identity_conflict")
                    return
        all_covered = validate_dispositions(state, rows)
        state["dispositions"] = rows
        phase_result(state, phase, "complete" if all_covered else "partial")
        return
    elif phase == "source_recheck_and_validation":
        if evidence.get("expected_head") != current["expected_head"] or evidence.get("rechecked") is not True:
            raise ValueError("stage requires stable source evidence and the pinned baseline")
        root = Path(evidence["snapshot_root"])
        options = validation_options(evidence)
        if options.get("baseline_commit", current["expected_head"]) != current["expected_head"]:
            raise ValueError("stage validation uses a different baseline")
        report = validate_snapshot.validate(
            root, root / "backup-index.json", include_manifest_digest=True, **options,
        )
        change = evidence.get("content_change")
        staged = evidence.get("staged_commit")
        if type(change) is not bool or (change and not cadence.commit_id(staged)):
            raise ValueError("stage requires an explicit content change decision and exact commit")
        if not change and any(row["status"] == "captured" for row in state["dispositions"]):
            raise ValueError("captured changes require a changed stage")
        verify_protected_paths(state, evidence, "staged_preserved", current["expected_head"])
        staged_tree = None
        if change:
            readback = evidence["staged_readback"]
            if readback.get("commit") != staged or readback.get("parents") != [current["expected_head"]]:
                raise ValueError("staged commit readback must identify its exact pinned parent")
            staged_tree = readback["tree_id"]
            if not cadence.commit_id(staged_tree) or len(staged_tree) != len(staged):
                raise ValueError("staged commit and tree object formats differ")
            expected_digests = {record["path"]: record["sha256"] for record in report["records"]}
            expected_digests["backup-index.json"] = report["manifest_sha256"]
            verify_staged_tree(
                root, staged_tree, expected_digests=expected_digests,
                preserved_stage=evidence.get("preservation_packet", {}).get("staged"),
                protected_roots=state["protected_roots"],
            )
        coverage = report.get("capture_coverage", {})
        if change and not coverage:
            raise ValueError("changed content requires validated capture coverage")
        if coverage:
            selected = {scope.key(row["identity"]) for row in state["scope"]["selected"]}
            dispositions = {
                scope.key(row["identity"]): STAGED_OUTCOMES.get(row["status"], row["status"])
                for row in state["dispositions"]
            }
            selection_complete = (
                state["scope"]["complete"] and "unselected-retained" not in dispositions.values()
            )
            outcomes = {scope.key(row["identity"]): row["status"] for row in coverage["outcomes"]}
            if (
                coverage["content_change_required"] is not change
                or coverage["selection_complete"] is not selection_complete
                or {scope.key(item) for item in coverage["selected_identities"]} != selected
                or outcomes != dispositions
            ):
                raise ValueError("validated capture coverage differs from this run's dispositions")
        state.update(content_change=change, staged_commit=staged if change else None,
                     staged_tree_id=staged_tree)
        if state["protected_roots"]:
            state["content_preservation"] = "staged_preserved"
    elif phase == "content_publication_and_readback":
        expected = current["staged_commit"] if current["allow_git_write"] else current["expected_head"]
        if evidence.get("commit") != expected or evidence.get("matched") is not True:
            raise ValueError("content phase requires an independent comparison at the exact commit")
        if current["allow_git_write"] and (
            evidence.get("published") is not True or evidence.get("tree_id") != current["staged_tree_id"]
        ):
            raise ValueError("changed content publication requires readback")
        verify_protected_paths(state, evidence, "content_preserved", expected)
        state["verified_content_commit"] = expected
        if state["protected_roots"]:
            state["content_preservation"] = "content_preserved"
    elif phase in {"latest_snapshot_recovery", "older_snapshot_recovery"}:
        recovery(state, current, evidence, phase)
    phase_result(state, phase, "complete")


def execution(state):
    completed = [phase for phase in PHASES if complete(state, phase)]
    missing = next((phase for phase in PHASES if phase not in completed), None)
    older = state.get("older_policy", {})
    policy = older.get("decision", {}).get("policy", "unknown")
    result = state["older_recovery"]
    return {
        "version": 3, "completed_phases": completed, "last_completed_phase": completed[-1],
        "first_unfinished_phase": missing,
        "stop_reason": state.get("reasons", {}).get(missing, REASONS.get(missing, "none")),
        "latest_recovery": state["latest_recovery"], "older_recovery_policy": policy,
        "older_recovery": result, "older_recovery_commit": older.get("target_commit"),
    }


def finalize(state, draft):
    journal = execution(state)
    finished = journal["first_unfinished_phase"] is None
    status = "verified" if state.get("content_change") else "verified-no-change"
    draft = dict(draft)
    for key in ("weekly_execution", "older_drill_decision", "reused_manual_verifications",
                "record_backup_component", "older_latest_candidate"):
        draft.pop(key, None)
    draft.update(
        schema_version=1, run_id=state["run_id"], mode="weekly", started_at=state["started_at"],
        status=status if finished else "incomplete", current_state_complete=finished,
        snapshot_commit=state.get("verified_snapshot_commit"), weekly_execution=journal,
    )
    checks = dict(draft.get("checks", {}))
    for field, phase in {
        "profile_validation": "profile_validation",
        "destination_validation": "destination_validation",
        "publication_capability": "publication_capability",
        "source_scope_selector": "eligibility_selection",
        "source_inventory_complete": "candidate_inventory",
        "source_permissions_complete": "permissions_and_capture",
        "current_source_coverage": "permissions_and_capture",
        "local_snapshot": "latest_snapshot_recovery",
        "remote_snapshot": "latest_snapshot_recovery",
        "stored_snapshot_hashes": "latest_snapshot_recovery",
        "older_recovery_policy_satisfied": "older_snapshot_recovery",
    }.items():
        checks[field] = complete(state, phase)
    for key, result in (
        ("full_latest_restore", state["latest_recovery"]),
        ("full_older_restore", state["older_recovery"]),
    ):
        if result == "fresh":
            checks[key] = True
        else:
            checks.pop(key, None)
    checks["recovery_policy_satisfied"] = complete(state, "latest_snapshot_recovery")
    checks["manual_verification_reuse"] = bool(state.get("reused_manual_verifications"))
    draft["checks"] = checks
    limits = draft.get("coverage_limits", [])
    if state.get("checkpoint_persistence_unconfirmed"):
        limits = limits + ["checkpoint_persistence_unconfirmed"]
    target_status = state.get("older_policy", {}).get("target_status")
    if target_status == "history_unconfirmed":
        limits = limits + ["older_snapshot_history_unconfirmed"]
    elif target_status == "no_eligible_snapshot":
        limits = limits + ["older_snapshot_target_unavailable"]
    draft["coverage_limits"] = list(dict.fromkeys(limits))
    if state.get("content_change") and state.get("verified_content_commit"):
        draft["published_content_commit"] = state["verified_content_commit"]
    else:
        draft.pop("published_content_commit", None)
    draft["record_backup_component"] = state.get("record_backup_component")
    if "older_latest_candidate" in state:
        draft["older_latest_candidate"] = state["older_latest_candidate"]
    if "older_policy" in state:
        draft["older_drill_decision"] = state["older_policy"]["decision"]
    if state.get("reused_manual_verifications"):
        draft["reused_manual_verifications"] = state["reused_manual_verifications"]
    draft.pop("destination_exclusions", None)
    draft.pop("destination_preservation", None)
    if state.get("protected_roots"):
        preservation_status = state.get("content_preservation", "unverified")
        draft["destination_exclusions"] = state["protected_roots"]
        draft["destination_preservation"] = {
            "status": preservation_status, "protected_roots": state["protected_roots"],
            "baseline_commit": state.get("pinned_head"), "content_commit": state.get("verified_content_commit"),
        }
    reporting.validate_new_weekly_receipt(draft)
    return draft


def advance(state, response):
    current = request(state)
    action = current["action"]
    if (response.get("run_id") != state["run_id"] or response.get("sequence") != state["sequence"]
            or response.get("action") != action or action == "done"):
        raise ValueError("response does not match the current weekly request")
    outcome = response.get("outcome")
    evidence = response.get("evidence", {})
    if outcome not in ("complete", "blocked") or not isinstance(evidence, dict):
        raise ValueError("invalid weekly result")
    if response.get("checkpoint_readback") is False:
        state["checkpoint_persistence_unconfirmed"] = True
    if action == "finalize_receipt":
        if outcome != "complete":
            raise ValueError("supply the receipt fields for terminal validation")
        draft = finalize(state, evidence)
        state["receipt"] = draft
        state["receipt_sha256"] = hashlib.sha256(canonical(draft)).hexdigest()
    elif action in ("fallback_readback", "github_readback"):
        if outcome == "complete" and evidence.get("receipt_sha256") != current["receipt_sha256"]:
            raise ValueError("receipt readback does not match the finalized bytes")
        if outcome == "complete" and action == "github_readback":
            commit = evidence.get("reporting_commit")
            if (not cadence.commit_id(commit) or commit == current["expected_head"]
                    or evidence.get("parent") != current["expected_head"]):
                raise ValueError("reporting readback requires the exact expected parent")
            verify_protected_paths(state, evidence, "preserved", commit)
            readme_hash = evidence.get("readme_sha256")
            reference = evidence.get("readback_reference")
            if (not isinstance(readme_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", readme_hash)
                    or not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", reference)
                    or evidence.get("content_and_readme_verified") is not True):
                raise ValueError("reporting readback requires verified content and README evidence")
            state["publication_record"] = {
                "run_id": state["run_id"], "destination": state["destination"],
                "content_commit": current["expected_head"], "operational_commit": commit,
                "receipt_sha256": current["receipt_sha256"], "readme_sha256": readme_hash,
                "preservation": "preserved" if state["protected_roots"] else "not_required",
                "readback_reference": reference,
            }
        state[action] = outcome == "complete"
    elif action == "publication_record_readback":
        if outcome == "complete" and evidence.get("record_sha256") != current["record_sha256"]:
            raise ValueError("publication record readback does not match its bytes")
        state[action] = outcome == "complete"
    elif action == "older_policy":
        state["older_latest_candidate"] = current["latest_snapshot_commit"]
        packet = evidence | {"policy": state["policy"], "started_at": state["started_at"],
                             "latest_snapshot_commit": current["latest_snapshot_commit"],
                             "record_backup_component": state.get("record_backup_component")}
        state["older_policy"] = cadence.resolve(
            packet if outcome == "complete" else packet | {"history_complete": False}
        )
        older = state["older_policy"]
        policy = older["decision"]["policy"]
        if policy == "not_due":
            state["older_recovery"] = "not_due"
            phase_result(state, "older_snapshot_recovery", "complete")
        elif policy == "due":
            state["older_recovery"] = "not_attempted"
            if older["target_status"] == "no_eligible_snapshot":
                phase_result(state, "older_snapshot_recovery", "blocked")
        else:
            phase_result(state, "older_snapshot_recovery", "blocked")
    elif action == "older_target_history":
        older = state["older_policy"]
        if outcome == "complete":
            try:
                target = cadence.select_target(
                    evidence | {"latest_snapshot_commit": current["latest_snapshot_commit"]},
                    reporting.timestamp(state["started_at"]), state["policy"]["minimum_snapshot_age_days"],
                )
                older.update(target_commit=target, target_status="selected" if target else "no_eligible_snapshot")
            except (ValueError, OverflowError):
                pass
        if not older["target_commit"]:
            phase_result(state, "older_snapshot_recovery", "blocked")
    elif outcome == "blocked":
        reason = response.get("reason", REASONS[action])
        if reason not in reporting.WEEKLY_STOP_REASONS - {"none", "receipt_storage"}:
            raise ValueError("invalid weekly stop reason")
        if action in ("latest_snapshot_recovery", "older_snapshot_recovery"):
            state["latest_recovery" if action == "latest_snapshot_recovery" else "older_recovery"] = "incomplete"
        phase_result(state, action, "blocked", reason)
    else:
        accept_phase(state, current, evidence)
    state["sequence"] += 1


def view(state):
    current = request(state)
    if current["action"] == "finalize_receipt":
        current["execution"] = execution(state)
    if current["action"] in {"fallback_readback", "github_readback"}:
        current["receipt"] = state["receipt"]
    if current["action"] == "done":
        current["audit_status"] = state["receipt"]["status"]
        current["status"] = current["audit_status"]
        if not current["receipt_persisted"]:
            current.update(status="failed", reason="receipt_storage")
        elif "profile_identity_conflict" in state.get("reasons", {}).values():
            current.update(status="incomplete", reason="profile_identity_conflict")
        elif state["mode"] == "publish" and not current["publication_record_readback"]:
            current.update(status="incomplete", reason="publication_pending")
        if current["github_readback"]:
            current["reporting_commit"] = state["publication_record"]["operational_commit"]
    completed = execution(state)["completed_phases"]
    return {
        "run_id": state["run_id"], "sequence": state["sequence"], "request": current,
        "runner_sha256": state["runner_sha256"],
        "record_backup_component": state.get("record_backup_component"),
        "selection_exit_status": state.get("selection_exit_status"),
        "checkpoint": {
            "version": 3, "run_id": state["run_id"], "completed_phases": completed,
            "last_completed_phase": completed[-1],
            "observed_branch_head": state.get("verified_content_commit", state.get("pinned_head")),
            "recorded_at": state["recorded_at"],
        },
    }


def save(root, state):
    state["recorded_at"] = now()
    target = root / f'{state["sequence"]:08d}.json'
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(canonical(state))
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            try:
                os.link(temp, target)
            except FileExistsError:
                existing = json.loads(target.read_bytes())
                if existing.get("response_digest") != state.get("response_digest"):
                    raise ValueError("another response has advanced this run") from None
                return existing
        finally:
            temp.unlink()
    return state


def invalidate_component(state):
    if "receipt" in state or state.get("record_backup_component") == read_installed():
        return
    state["record_backup_component"] = None
    older = state.get("older_policy")
    if older and older["decision"]["policy_version"] == 2:
        state["older_policy"] = cadence.resolve({"policy": state["policy"]})
        state["reused_manual_verifications"] = [
            row for row in state.get("reused_manual_verifications", [])
            if row["snapshot_commit"] != older["target_commit"]
        ]
        state["older_recovery"] = "unknown"
        phase_result(state, "older_snapshot_recovery", "blocked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path, help="new or existing private run-local directory")
    command = parser.add_mutually_exclusive_group()
    command.add_argument("--start", metavar="RUN_ID")
    command.add_argument("--submit", type=Path, metavar="RESPONSE.json")
    command.add_argument("--receipt-bytes", action="store_true", help="print the validated receipt exactly")
    command.add_argument("--publication-record-bytes", action="store_true",
                         help="print independently verified operational publication evidence exactly")
    parser.add_argument("--mode", choices=["dry-run", "publish"], default="dry-run")
    args = parser.parse_args()
    try:
        if args.start:
            state = start(args.start, args.mode, now())
            args.scratch.mkdir(mode=0o700)
            state = save(args.scratch, state)
        else:
            if args.scratch.is_symlink():
                raise ValueError("run scratch cannot be a symlink")
            state = json.loads(max(args.scratch.glob("[0-9]" * 8 + ".json")).read_bytes())
            if state["runner_sha256"] != runner_hash():
                raise ValueError("runner revision changed during the weekly attempt")
            if args.submit:
                raw = args.submit.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if state.get("response_digest") != digest:
                    next_response = json.loads(raw)
                    if next_response.get("action") == "finalize_receipt":
                        invalidate_component(state)
                    advance(state, next_response)
                    invalidate_component(state)
                    state["response_digest"] = digest
                    state = save(args.scratch, state)
        if args.receipt_bytes:
            sys.stdout.buffer.write(canonical(state["receipt"]))
        elif args.publication_record_bytes:
            sys.stdout.buffer.write(canonical(state["publication_record"]))
        else:
            print(canonical(view(state)).decode("utf-8"))
    except (KeyError, AttributeError, TypeError, ValueError, OSError) as exc:
        # Do not write provider diagnostics or materialized paths to durable logs.
        parser.exit(2, "weekly runner rejected the request or could not verify its evidence\n")


if __name__ == "__main__":
    main()
