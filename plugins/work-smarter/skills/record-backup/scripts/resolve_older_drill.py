#!/usr/bin/env python3
"""Resolve older snapshot recovery from independently obtained weekly evidence."""

import argparse
from datetime import timedelta, timezone
import json
from pathlib import Path

import component_metadata
from reporting import (
    capture_coverage,
    timestamp,
    validate_new_weekly_receipt,
    validate_pending_weekly_v2_receipt,
    validate_receipt,
)


def utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def commit_id(value):
    return isinstance(value, str) and capture_coverage.COMMIT_ID.fullmatch(value) is not None


def last_completed_drill(receipts, started, allow_reuse, *, installed=None):
    if not isinstance(receipts, list):
        raise ValueError("receipt history must be a list")
    seen = {}
    completed = []
    version_bumps = {installed["version"]: installed["bumped_at"]} if installed else {}
    for receipt in receipts:
        if not isinstance(receipt, dict) or not isinstance(receipt.get("run_id"), str):
            raise ValueError("receipt history requires a run ID for every receipt")
        run_id = receipt["run_id"]
        if run_id in seen:
            if receipt != seen[run_id]:
                raise ValueError("conflicting receipt copies")
            continue
        seen[run_id] = receipt

        execution = receipt.get("weekly_execution")
        if receipt.get("mode") not in ("daily", "weekly", "manual", "restore"):
            raise ValueError("invalid receipt mode")
        if receipt["mode"] != "weekly" or execution is None:
            continue
        if not isinstance(execution, dict):
            raise ValueError("invalid weekly execution evidence")
        if execution.get("version") == 2:
            validate_receipt(receipt, run_id)
            validate_pending_weekly_v2_receipt(receipt)
        else:
            validate_new_weekly_receipt(receipt)
        ended = timestamp(receipt["ended_at"])
        if ended > started:
            raise ValueError("receipt ended after the current run began")
        result = execution["older_recovery"]
        older_commit = execution["older_recovery_commit"]
        if result == "fresh":
            if receipt["checks"].get("full_older_restore") is not True:
                raise ValueError("older drill lacks full restore evidence")
        elif result != "authorized_reuse" or not allow_reuse:
            continue
        latest_commit = (
            receipt.get("older_latest_candidate", receipt["snapshot_commit"])
            if execution["version"] == 3 else receipt["snapshot_commit"]
        )
        if not commit_id(older_commit) or older_commit == latest_commit:
            raise ValueError("older drill requires a distinct snapshot commit")
        component = (
            receipt.get("record_backup_component") if installed and execution["version"] == 3 else None
        )
        if installed:
            if component is None:
                continue
            version = component["version"]
            if version_bumps.setdefault(version, component["bumped_at"]) != component["bumped_at"]:
                raise ValueError("conflicting timestamps for the same Record Backup version")
        completed.append((ended, run_id, older_commit, result, component))

    if not completed:
        return None
    ended, run_id, commit, result, component = max(completed, key=lambda drill: drill[:2])
    prior = {"ended_at": utc(ended), "run_id": run_id, "commit": commit, "result": result}
    if installed:
        prior["component"] = component
    return prior


def select_target(packet, started, minimum_age):
    latest = packet.get("latest_snapshot_commit")
    snapshots = packet.get("snapshots")
    if (packet.get("snapshots_complete") is not True or not commit_id(latest)
            or not isinstance(snapshots, list)):
        raise ValueError("snapshot history is unconfirmed")
    cutoff = started - timedelta(days=minimum_age)
    candidates = {}
    for snapshot in snapshots:
        if not isinstance(snapshot, dict) or not commit_id(snapshot.get("commit")):
            raise ValueError("invalid snapshot history")
        commit = snapshot["commit"]
        committed = timestamp(snapshot.get("committed_at"))
        if commit in candidates and committed != candidates[commit]:
            raise ValueError("conflicting snapshot timestamps")
        candidates[commit] = committed
    eligible = ((committed, commit) for commit, committed in candidates.items()
                if commit != latest and committed <= cutoff)
    best = max(eligible, default=None)
    return best[1] if best else None


def resolve(packet):
    decision = {
        "policy": "unknown",
        "policy_version": None,
        "basis": "missing_policy",
        "due_at": None,
        "prior_drill": None,
    }
    result = {"decision": decision, "target_commit": None, "target_status": "not_required"}
    policy = packet.get("policy")
    if policy is None:
        return result
    if not isinstance(policy, dict) or type(policy.get("version")) is not int:
        decision["basis"] = "invalid_policy"
        return result
    version = policy["version"]
    fields = {"version", "minimum_snapshot_age_days", "allow_authorized_reuse"}
    days = ("minimum_snapshot_age_days",)
    if version == 1:
        fields |= {"interval_days", "first_due_at"}
        days += ("interval_days",)
    if (version not in (1, 2) or set(policy) != fields
            or type(policy["allow_authorized_reuse"]) is not bool
            or any(type(policy[key]) is not int or not 1 <= policy[key] <= 36500 for key in days)):
        decision["basis"] = "invalid_policy"
        return result
    if version == 1:
        try:
            first_due = timestamp(policy["first_due_at"])
        except (ValueError, OverflowError):
            decision["basis"] = "invalid_policy"
            return result
    decision.update(policy_version=version, basis="history_unconfirmed")
    installed = None
    if version == 2:
        try:
            installed = packet.get("record_backup_component")
            component_metadata.validate(installed)
        except ValueError:
            decision["basis"] = "component_unverified"
            return result
    if packet.get("history_complete") is not True:
        return result
    try:
        started = timestamp(packet.get("started_at"))
        prior = last_completed_drill(
            packet.get("receipts"), started, policy["allow_authorized_reuse"], installed=installed,
        )
        if version == 1:
            due = timestamp(prior["ended_at"]) + timedelta(days=policy["interval_days"]) if prior else first_due
            decision["due_at"] = utc(due)
            is_due = started >= due
        else:
            is_due = prior is None or component_metadata.requires_drill(installed, prior["component"])
        decision.update(policy="due" if is_due else "not_due",
                        basis="prior_drill" if prior else "first_drill", prior_drill=prior)
    except (ValueError, TypeError, OverflowError):
        return result

    if decision["policy"] == "due":
        try:
            target = select_target(packet, started, policy["minimum_snapshot_age_days"])
            result.update(target_commit=target, target_status="selected" if target else "no_eligible_snapshot")
        except (ValueError, OverflowError):
            result["target_status"] = "history_unconfirmed"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    args = parser.parse_args()
    try:
        packet = json.loads(args.packet.read_text(encoding="utf-8"))
        if not isinstance(packet, dict):
            raise ValueError("packet must be an object")
    except (OSError, ValueError):
        parser.exit(2, "invalid older-drill evidence packet\n")
    print(json.dumps(resolve(packet), sort_keys=True))


if __name__ == "__main__":
    main()
