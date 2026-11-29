"""Synthetic mode fixtures for exclusion-aware backup flows.

These tests validate offline packets, snapshots and independent state checks.
They do not activate the skill or contact a source or destination provider.
"""

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals" / "record-backup-destination-exclusions"
SCOPE_EVALS = ROOT / "evals" / "record-backup-source-scope"


def load_fixtures():
    spec = importlib.util.spec_from_file_location(
        "record_backup_exclusion_fixtures", EVALS / "fixtures.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixtures = load_fixtures()
validator = fixtures.load_script("validate_snapshot")
preservation = fixtures.load_script("check_destination_preservation")
reporting = fixtures.load_script("reporting")

scope_spec = importlib.util.spec_from_file_location(
    "record_backup_scope_eval_fixtures", SCOPE_EVALS / "fixtures.py"
)
assert scope_spec is not None and scope_spec.loader is not None
scope_fixtures = importlib.util.module_from_spec(scope_spec)
scope_spec.loader.exec_module(scope_fixtures)


def _git(directory, *arguments):
    return subprocess.run(
        ["git", *arguments], cwd=directory, check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.strip()


def _record(identity, path, source_path, content, *, classification, version=None):
    value = {
        "repository_path": path,
        **identity,
        "source_path": source_path,
        "owner": "synthetic-owner",
        "classification": classification,
        "byte_size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    if version is not None:
        value["source_version"] = version
    return value


def _write_capture_snapshot(root, records, payloads, manifest):
    for item in records:
        path = root / item["repository_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payloads[item["repository_path"]])
    (root / "backup-index.json").write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )


def _read_git_snapshot(remote, commit, root):
    manifest_bytes = subprocess.run(
        ["git", "--git-dir", str(remote), "show", f"{commit}:backup-index.json"],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout
    manifest = json.loads(manifest_bytes)
    payloads = {}
    for item in manifest["records"]:
        relative = item["repository_path"]
        payloads[relative] = subprocess.run(
            ["git", "--git-dir", str(remote), "show", f"{commit}:{relative}"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout
    _write_capture_snapshot(root, manifest["records"], payloads, manifest)
    return manifest, manifest_bytes, payloads


def validate(snapshot):
    return validator.validate(
        snapshot["root"],
        snapshot["manifest_path"],
        destination_policy=snapshot["policy"],
        policy_expectations=snapshot["expectations"],
    )


@pytest.mark.parametrize("mode", ["daily", "manual", "weekly"])
def test_partial_capture_publishes_and_reads_back_independent_change(tmp_path, mode):
    source_packet = scope_fixtures.source_packet()
    source_packet["canonical_mentions"][0]["state"] = "ambiguous"
    source_packet["canonical_mentions"][0]["targets"] = [
        scope_fixtures.identity("salary-file"),
        scope_fixtures.identity("ambiguous-salary-candidate"),
    ]
    source_packet["candidates"].append(
        scope_fixtures.identity("ambiguous-salary-candidate")
    )
    dependent_ids = ["dependent-export-index", "dependent-export-payload"]
    for source_id in dependent_ids:
        dependent = scope_fixtures.identity(source_id)
        source_packet["user_designations"].append(
            dependent | {"designation_reference": f"synthetic-{source_id}-designation"}
        )
        source_packet["candidates"].append(dependent)
    selection = scope_fixtures.scope.select_sources(source_packet)
    assert not selection["complete"]
    selected = [item["identity"] for item in selection["selected"]]
    selected_by_id = {item["source_id"]: item for item in selected}
    assert set(selected_by_id) == {
        "profile", "current-authority", "designated-reference", *dependent_ids
    }

    profile_bytes = b"synthetic current permission profile\n"
    retained_bytes = b"last verified canonical bytes\n"
    captured_bytes = b"independent authorized update\n"
    dependent_bytes = {
        "dependent-export-index": b"last verified export index\n",
        "dependent-export-payload": b"last verified export payload\n",
    }
    profile = _record(
        selected_by_id["profile"], "records/configuration/profile.yaml",
        "profile.yaml", profile_bytes, classification="configuration",
    )
    retained = _record(
        selected_by_id["current-authority"], "records/topics/current-authority.md",
        "current-authority.md", retained_bytes,
        classification="current-authority", version=7,
    )
    captured = _record(
        selected_by_id["designated-reference"], "records/topics/designated-reference.md",
        "designated-reference.md", captured_bytes,
        classification="supporting", version=2,
    )
    dependent_records = [
        _record(
            selected_by_id[source_id], f"records/exports/{source_id}.bin",
            f"exports/{source_id}.bin", dependent_bytes[source_id],
            classification="supporting", version=4,
        )
        for source_id in dependent_ids
    ]
    identities = [profile, retained, *dependent_records, captured]
    identity_map = {
        item["source_id"]: {
            key: item[key]
            for key in ("source_provider", "source_container", "source_id")
        }
        for item in identities
    }
    gap = selection["coverage_gaps"][0]

    remote = tmp_path / "private-backup.git"
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "init", "-b", "main", str(seed))
    _git(seed, "config", "user.name", "Synthetic Backup Test")
    _git(seed, "config", "user.email", "backup-test@example.invalid")
    baseline_records = [profile, retained]
    baseline_records.extend(dependent_records)
    baseline_payloads = {
        profile["repository_path"]: profile_bytes,
        retained["repository_path"]: retained_bytes,
        **{
            item["repository_path"]: dependent_bytes[item["source_id"]]
            for item in dependent_records
        },
    }
    baseline_manifest = {"schema_version": 1, "records": baseline_records}
    _write_capture_snapshot(seed, baseline_records, baseline_payloads, baseline_manifest)
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "verified synthetic baseline")
    baseline_commit = _git(seed, "rev-parse", "HEAD")
    _git(seed, "remote", "add", "origin", str(remote))
    _git(seed, "push", "-u", "origin", "main")

    baseline_tree = tmp_path / "baseline-tree"
    baseline_tree.mkdir()
    baseline_manifest, baseline_manifest_bytes, baseline_payloads = _read_git_snapshot(
        remote, baseline_commit, baseline_tree
    )
    baseline_manifest_digest = hashlib.sha256(baseline_manifest_bytes).hexdigest()

    blocked_action = {
        "identity": identity_map["current-authority"],
        "status": "stale-retained",
        "permission": "not-required",
        "reason": "source-inaccessible",
        "evidence_reference": "synthetic-source-access-gap",
        "permission_profile_sha256": profile["sha256"],
        "observed_source_version": 8,
    }
    group_id = "inseparable-synthetic-export"
    actions = [
        {
            "identity": identity_map["profile"], "status": "unchanged",
            "permission": "not-required", "reason": "unchanged",
            "evidence_reference": "synthetic-profile-readback",
            "permission_profile_sha256": profile["sha256"],
        },
        blocked_action,
        *[
            {
                "identity": identity_map[item["source_id"]],
                "status": "deferred-dependent", "permission": "not-required",
                "reason": "dependent-source-unavailable",
                "evidence_reference": "synthetic-owner-declared-export-transaction",
                "permission_profile_sha256": profile["sha256"],
                "group_id": group_id,
            }
            for item in dependent_records
        ],
        {
            "identity": identity_map["designated-reference"],
            "status": "captured", "permission": "allowed", "reason": "captured",
            "evidence_reference": "synthetic-independent-capture",
            "permission_profile_sha256": profile["sha256"],
        },
    ]
    outcomes = []
    for action in actions:
        outcome = {"identity": action["identity"], "status": action["status"]}
        if action["status"] == "deferred-dependent":
            outcome["group_id"] = action["group_id"]
        outcomes.append(outcome)
    dependent_group = {
        "id": group_id,
        "members": [identity_map[source_id] for source_id in dependent_ids],
        "reason": "the source exposes this export as one atomic package",
        "evidence_reference": "synthetic-owner-declared-export-transaction",
    }
    coverage_extension = {
        "version": 1,
        "selection_complete": True,
        "selected_identities": selected,
        "required_reference_gaps": [gap],
        "outcomes": outcomes,
        "dependent_groups": [dependent_group],
        "coverage_complete": False,
    }
    proposed_manifest = {
        "schema_version": 1,
        "records": identities,
        "capture_coverage": coverage_extension,
    }
    proposed_payloads = {
        profile["repository_path"]: profile_bytes,
        retained["repository_path"]: retained_bytes,
        **{
            item["repository_path"]: dependent_bytes[item["source_id"]]
            for item in dependent_records
        },
        captured["repository_path"]: captured_bytes,
    }
    proposed_tree = tmp_path / "proposed-tree"
    proposed_tree.mkdir()
    _write_capture_snapshot(
        proposed_tree, identities, proposed_payloads, proposed_manifest
    )
    expectations = {
        "schema_version": 1,
        "baseline": {
            "commit": baseline_commit,
            "manifest_sha256": baseline_manifest_digest,
            "verified": True,
            "evidence_reference": "synthetic-independent-baseline-readback",
            "record_identities": [
                identity_map["profile"], identity_map["current-authority"],
                *[identity_map[source_id] for source_id in dependent_ids],
            ],
        },
        "selected_identities": selected,
        "required_reference_gaps": [gap],
        "selection_complete": True,
        "actions": actions,
        "dependent_groups": [dependent_group],
        "current_profile": {
            "identity": identity_map["profile"],
            "repository_path": profile["repository_path"],
            "sha256": profile["sha256"],
            "authority_state": "current",
            "evidence_reference": "synthetic-current-profile-readback",
        },
    }
    staged = validator.validate(
        proposed_tree, proposed_tree / "backup-index.json",
        coverage_expectations=expectations,
        baseline_root=baseline_tree,
        baseline_commit=baseline_commit,
    )
    assert staged["capture_coverage"]["coverage_complete"] is False
    assert staged["capture_coverage"]["outcome_counts"]["captured"] == 1
    assert staged["capture_coverage"]["outcome_counts"]["stale-retained"] == 1
    assert staged["capture_coverage"]["outcome_counts"]["deferred-dependent"] == 2
    assert staged["capture_coverage"]["dependent_groups"] == [dependent_group]

    publisher = tmp_path / "publisher"
    _git(tmp_path, "clone", "--branch", "main", str(remote), str(publisher))
    _git(publisher, "config", "user.name", "Synthetic Backup Test")
    _git(publisher, "config", "user.email", "backup-test@example.invalid")
    for relative, content in proposed_payloads.items():
        path = publisher / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (publisher / "backup-index.json").write_bytes(
        (proposed_tree / "backup-index.json").read_bytes()
    )
    _git(publisher, "add", "-A")
    _git(publisher, "commit", "-m", f"partial {mode} capture")
    _git(publisher, "push", "origin", "main")
    content_commit = _git(publisher, "rev-parse", "HEAD")

    content_readback = tmp_path / "content-readback"
    content_readback.mkdir()
    remote_manifest, remote_manifest_bytes, remote_payloads = _read_git_snapshot(
        remote, content_commit, content_readback
    )
    verified = validator.validate(
        content_readback, content_readback / "backup-index.json",
        coverage_expectations=expectations,
        baseline_root=baseline_tree,
        baseline_commit=baseline_commit,
    )
    assert verified["capture_coverage"]["coverage_complete"] is False
    assert remote_payloads[retained["repository_path"]] == retained_bytes
    for item in dependent_records:
        assert remote_payloads[item["repository_path"]] == dependent_bytes[item["source_id"]]
    assert remote_payloads[captured["repository_path"]] == captured_bytes

    derived = reporting.derive_personal_data_additions(
        {"state": "verified", "snapshot_commit": baseline_commit,
         "manifest": baseline_manifest},
        {
            "state": "verified", "snapshot_commit": content_commit,
            "manifest": remote_manifest,
            "manifest_bytes": remote_manifest_bytes.decode("utf-8"),
            "snapshot_packet": {
                "state": "verified", "snapshot_commit": content_commit,
                "manifest_sha256": hashlib.sha256(remote_manifest_bytes).hexdigest(),
                "capture_coverage": verified["capture_coverage"],
            },
            "capture_coverage": verified["capture_coverage"],
        },
        [], [],
    )
    receipt = {
        "schema_version": 1,
        "run_id": f"partial-{mode}-run",
        "mode": mode,
        "status": "incomplete",
        "started_at": "2026-11-01T10:00:00Z",
        "ended_at": "2026-11-01T10:01:00Z",
        "snapshot_commit": content_commit,
        "checks": {"local_snapshot": True, "remote_snapshot": True},
        "scope": "configured_scope" if mode == "weekly" else "synthetic selected identities",
        "exclusions": "profile_exclusions_applied" if mode == "weekly" else "none",
        "history_coverage": "history_current_only" if mode == "weekly" else "synthetic current-state capture",
        "coverage_limits": (["current_source_coverage_incomplete"] if mode == "weekly"
                            else derived["coverage_limits"]),
        "current_state_complete": False,
        "capture_coverage": derived["capture_coverage"],
        "counts": {
            "records": len(remote_manifest["records"]),
            "bytes": sum(item["byte_size"] for item in remote_manifest["records"]),
            "changed": 1,
            "deleted": 0,
        },
        "discovery": {
            "listing_calls": 1, "content_reads": len(selected),
            "duplicates": 0, "pointer_cycles": 0, "retries": 1,
        },
        **({
            "repaired_items": [], "unrecoverable_gaps": ["source_access_incomplete"] if mode == "weekly"
                else ["synthetic reference gap"],
            "source_access_limits": ["source_retrieval_unavailable"] if mode == "weekly"
                else ["one selected source remains inaccessible"],
            "restore_test": "snapshot_recovery_incomplete" if mode == "weekly"
                else "Content commit readback passed; full recovery remains incomplete.",
            "weekly_execution": {
                "version": 3,
                "completed_phases": list(reporting.WEEKLY_PHASES[:9]),
                "last_completed_phase": "content_publication_and_readback",
                "first_unfinished_phase": "latest_snapshot_recovery",
                "stop_reason": "latest_recovery",
                "latest_recovery": "not_attempted",
                "older_recovery_policy": "unknown",
                "older_recovery": "unknown",
                "older_recovery_commit": None,
            },
        } if mode == "weekly" else {}),
    }
    reporting.validate_receipt(receipt, receipt["run_id"])

    reporter = tmp_path / "reporter"
    _git(tmp_path, "clone", "--branch", "main", str(remote), str(reporter))
    _git(reporter, "config", "user.name", "Synthetic Backup Test")
    _git(reporter, "config", "user.email", "backup-test@example.invalid")
    reporting.store_receipt(reporter, receipt)
    reporting.process(reporter, write=True)
    _git(reporter, "add", "receipts", "README.md")
    _git(reporter, "commit", "-m", f"report partial {mode} capture")
    _git(reporter, "push", "origin", "main")

    operational_commit = _git(reporter, "rev-parse", "HEAD")
    operational_receipt = json.loads(subprocess.run(
        ["git", "--git-dir", str(remote), "show",
         f"{operational_commit}:receipts/{receipt['run_id']}.json"],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout)
    reporting.validate_receipt(operational_receipt, receipt["run_id"])
    assert operational_receipt["status"] == "incomplete"
    assert operational_receipt["snapshot_commit"] == content_commit
    assert operational_receipt["checks"]["remote_snapshot"] is True
    assert operational_commit != content_commit


def test_record_local_gaps_do_not_restore_all_or_nothing_mode_instructions():
    skill = (ROOT / "skills" / "record-backup" / "SKILL.md").read_text()
    daily = (ROOT / "skills" / "record-backup" / "references" / "daily-sync.md").read_text()
    source = (ROOT / "skills" / "record-backup" / "references" / "source-discovery.md").read_text()
    weekly = (ROOT / "skills" / "record-backup" / "references" / "weekly-reconciliation.md").read_text()
    restore = (ROOT / "skills" / "record-backup" / "references" / "restore-staging.md").read_text()

    assert "valid partial selection result" in skill
    assert "continue with the selected identities" in daily
    assert "exit 1" in source and "keep the selected identities" in source
    assert "continue with verified independent changes" in weekly.casefold()
    assert "record-local source gap leaves the recurring job enabled" in weekly
    assert "reload the canonical profile and restage affected records" in skill
    assert "unrelated still-authorized captures may proceed" in skill
    assert "destination identity/privacy" in skill
    assert "write-capable GitHub transport" in skill
    assert "corrupt payload" in daily and "missing authoritative profile" in daily
    assert "failed preservation check" in daily
    assert "resolve a lost response by reading remote state before retrying" in daily.casefold()
    assert "discard the stale stage, refetch the new base" in daily
    assert "never force-push" in daily.casefold()
    assert "obtain explicit confirmation" in restore.casefold()
    assert "does not establish the current source version" in restore
    assert "fail the complete publication" not in daily


@pytest.mark.parametrize("mode", ["daily", "manual", "weekly"])
def test_synthetic_scope_permission_snapshot_and_receipt_flow_all_modes(tmp_path, mode):
    result = scope_fixtures.run_synthetic_flow(mode, tmp_path / mode)

    assert "xfinity-neighbor" not in result["selected_ids"]
    assert "xfinity-neighbor" in result["outside_scope_ids"]
    assert result["permission_checked_ids"] == ["salary-file"]
    assert result["snapshot_record_count"] == 5
    assert result["retained_mirror"]["selection_status"] == "retained-out-of-scope"
    for field in ("source_provider", "source_container", "source_id", "repository_path",
                  "source_path", "source_version", "byte_size", "sha256"):
        assert result["retained_mirror"][field] == result["prior_mirror"][field]
    assert result["receipt"]["personal_data_additions"][0]["identity"]["source_id"] == "salary-file"
    assert result["receipt"]["personal_data_additions"][0]["approval_ids"] == ["salary-approval-1"]
    assert result["remote_operations"] == ["stub_remote_tree_read", "manifest_size_and_sha256_check"]
    assert "GitHub was not contacted" in result["remote_verification"]


def test_daily_snapshot_and_both_publications_preserve_independent_destination_files(tmp_path):
    exclusion = "separately-managed/jobs"
    protected = {
        f"{exclusion}/posting.md": b"Independently maintained synthetic posting.\n",
        f"{exclusion}/notes/source.bin": b"\x00\x01synthetic independent data",
    }
    snapshot = fixtures.write_snapshot(
        tmp_path / "daily-stage",
        exclusions=[exclusion],
        managed_records={"records/topics/current.md": (
            "synthetic-current-topic", b"# Updated synthetic current topic\n")},
        protected_files=protected,
    )

    result = validate(snapshot)
    packet = fixtures.preservation_packet(
        protected_roots=[exclusion],
        baseline_files={
            "records/topics/current.md": b"# Prior synthetic current topic\n",
            **protected,
        },
        staged_files={
            "records/topics/current.md": b"# Updated synthetic current topic\n",
            **protected,
        },
        content_files={
            "records/topics/current.md": b"# Updated synthetic current topic\n",
            **protected,
        },
        operational_files={
            "records/topics/current.md": b"# Updated synthetic current topic\n",
            "receipts/synthetic-daily-run.json": b"synthetic receipt",
            "README.md": b"synthetic operational summary",
            **protected,
        },
    )
    preserved = preservation.check_preservation(packet)

    assert result["record_count"] == 2
    assert preserved["status"] == "preserved"
    assert [item["path"] for item in packet["baseline"]["inventory"]
            if item["path"].startswith(exclusion + "/") and item["type"] == "blob"] == sorted(protected)
    assert not any(item["repository_path"] in protected
                   for item in snapshot["manifest"]["records"])
    assert all((snapshot["root"] / path).read_bytes() == content
               for path, content in protected.items())


def test_manual_subset_keeps_omitted_prior_records_and_reports_incomplete_scope(tmp_path):
    exclusion = "separately-managed/research"
    protected = {f"{exclusion}/reference.md": b"synthetic independent reference\n"}
    snapshot = fixtures.write_snapshot(
        tmp_path / "manual-subset",
        exclusions=[exclusion],
        managed_records={
            "records/topics/selected.md": (
                "selected-source", b"# Updated selected record\n"),
            "records/topics/omitted.md": (
                "omitted-source", b"# Previous omitted record\n"),
        },
        protected_files=protected,
    )

    result = validate(snapshot)
    receipt = fixtures.mode_receipt(
        "manual", complete=False, records=result["record_count"],
        exclusions=[exclusion],
    )
    reporting.validate_receipt(receipt, receipt["run_id"])

    assert result["record_count"] == 3
    assert (snapshot["root"] / "records/topics/omitted.md").read_bytes() == (
        b"# Previous omitted record\n")
    assert receipt["status"] == "incomplete"
    assert not receipt["current_state_complete"]
    assert not receipt["checks"]["remote_snapshot"]


def test_weekly_fresh_enumeration_finds_cached_omission_and_denials_preserve_old_record(tmp_path):
    exclusion = "independent/archive"
    protected = {f"{exclusion}/ledger.json": b"synthetic external ledger\n"}
    fresh_pages = [
        [("alpha", "records/topics/alpha.md", b"# Current alpha\n")],
        [("beta", "records/topics/beta.md", b"# Current beta\n")],
    ]
    poisoned_daily_cache = {"alpha"}
    fresh_capture = fixtures.enumerate_fresh_pages(fresh_pages)
    fresh_items = fresh_capture["items"]
    assert {item[0] for item in fresh_items} == {"alpha", "beta"}
    assert "beta" not in poisoned_daily_cache
    assert fresh_capture["complete"]
    assert [event["page_number"] for event in fresh_capture["events"]] == [1, 2]

    complete_snapshot = fixtures.write_snapshot(
        tmp_path / "weekly-fresh",
        exclusions=[exclusion],
        managed_records={
            path: (source_id, content)
            for source_id, path, content in fresh_items
        },
        protected_files=protected,
    )
    assert validate(complete_snapshot)["record_count"] == 3
    weekly_preservation = fixtures.preservation_packet(
        protected_roots=[exclusion],
        baseline_files={
            "records/topics/alpha.md": b"# Prior alpha\n",
            "records/topics/beta.md": b"# Prior beta\n",
            **protected,
        },
        staged_files={
            "records/topics/alpha.md": b"# Current alpha\n",
            "records/topics/beta.md": b"# Current beta\n",
            **protected,
        },
        content_files={
            "records/topics/alpha.md": b"# Current alpha\n",
            "records/topics/beta.md": b"# Current beta\n",
            **protected,
        },
        operational_files={
            "records/topics/alpha.md": b"# Current alpha\n",
            "records/topics/beta.md": b"# Current beta\n",
            "receipts/synthetic-weekly-run.json": b"synthetic receipt",
            "README.md": b"synthetic operational summary",
            **protected,
        },
    )
    assert preservation.check_preservation(weekly_preservation)["status"] == "preserved"

    denied_snapshot = fixtures.write_snapshot(
        tmp_path / "weekly-source-denied",
        exclusions=[exclusion],
        managed_records={
            "records/topics/alpha.md": ("alpha", b"# Current alpha\n"),
            "records/topics/beta.md": ("beta", b"# Last verified beta\n"),
        },
        protected_files=protected,
    )
    denied_result = validate(denied_snapshot)
    denied_receipt = fixtures.mode_receipt(
        "weekly", complete=False, records=denied_result["record_count"],
        exclusions=[exclusion],
    )
    reporting.validate_receipt(denied_receipt, denied_receipt["run_id"])

    denied_staged_protected = {
        path: (denied_snapshot["root"] / path).read_bytes()
        for path in protected
        if (denied_snapshot["root"] / path).is_file()
    }
    denied_preservation = fixtures.preservation_packet(
        protected_roots=[exclusion],
        baseline_files={
            "records/topics/alpha.md": b"# Prior alpha\n",
            "records/topics/beta.md": b"# Last verified beta\n",
            **protected,
        },
        staged_files=denied_staged_protected,
        content_files={},
        operational_files={},
    )
    denied_preservation["publications"] = []
    denied_preservation_result = preservation.check_preservation(denied_preservation)

    assert (denied_snapshot["root"] / "records/topics/beta.md").read_bytes() == (
        b"# Last verified beta\n")
    assert denied_receipt["status"] == "incomplete"
    assert not denied_receipt["current_state_complete"]
    assert denied_preservation_result["status"] == "staged_preserved"
    assert denied_receipt["destination_preservation"]["status"] == (
        denied_preservation_result["status"])
    assert "Not repeated" in denied_receipt["restore_test"]

    missing_excluded = fixtures.preservation_packet(
        protected_roots=[exclusion],
        baseline_files={
            "records/topics/alpha.md": b"# Prior alpha\n",
            "records/topics/beta.md": b"# Last verified beta\n",
            **protected,
        },
        staged_files={},
        content_files={},
        operational_files={},
    )
    missing_excluded["publications"] = []
    with pytest.raises(preservation.PreservationError,
                       match="protected destination changed at staging"):
        preservation.check_preservation(missing_excluded)

    changed_excluded_packet = fixtures.preservation_packet(
        protected_roots=[exclusion],
        baseline_files={
            "records/topics/alpha.md": b"# Prior alpha\n",
            "records/topics/beta.md": b"# Last verified beta\n",
            **protected,
        },
        staged_files={
            f"{exclusion}/ledger.json": b"changed synthetic external ledger\n",
        },
        content_files={},
        operational_files={},
    )
    changed_excluded_packet["publications"] = []
    with pytest.raises(preservation.PreservationError,
                       match="protected destination changed at staging"):
        preservation.check_preservation(changed_excluded_packet)


def test_historical_snapshot_uses_its_own_packet_then_manual_run_reloads_current_profile(tmp_path):
    historical_exclusions = ["archive/old-independent"]
    historical_profile = fixtures.profile_bytes(historical_exclusions)
    historical = fixtures.write_snapshot(
        tmp_path / "historical-snapshot",
        exclusions=historical_exclusions,
        profile=historical_profile,
        managed_records={"records/topics/current.md": (
            "synthetic-current-topic", b"# Historical synthetic topic\n")},
        protected_files={
            "archive/old-independent/prior.txt": b"historical independent data\n",
        },
    )
    historical_manifest_before = historical["manifest_path"].read_bytes()
    assert validate(historical)["record_count"] == 2

    current_exclusions = ["independent/currently-managed"]
    current_profile = fixtures.profile_bytes(current_exclusions)
    current = fixtures.write_snapshot(
        tmp_path / "current-manual-run",
        exclusions=current_exclusions,
        profile=current_profile,
        managed_records={"records/topics/current.md": (
            "synthetic-current-topic", b"# Current synthetic topic\n")},
        protected_files={
            "independent/currently-managed/current.txt": b"current independent data\n",
        },
    )
    with pytest.raises(validator.SnapshotError, match="staged profile bytes differ"):
        validator.validate(
            historical["root"],
            historical["manifest_path"],
            destination_policy=current["policy"],
            policy_expectations=current["expectations"],
        )

    assert validate(current)["record_count"] == 2
    assert historical["manifest_path"].read_bytes() == historical_manifest_before
    assert historical["manifest"]["capture_policy"]["exclusions"] == historical_exclusions
    assert current["manifest"]["capture_policy"]["exclusions"] == current_exclusions
    assert current["profile_read"]["sha256"] == current["policy"]["profile"]["sha256"]
