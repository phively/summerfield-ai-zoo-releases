"""Offline backup/reporting invariants; no provider or GitHub writes."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "record-backup" / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def extracted_record_backup_skill(tmp_path_factory):
    plugin_root = Path(__file__).resolve().parents[1]
    package_root = tmp_path_factory.mktemp("work-smarter-package")
    archive = package_root / "work-smarter.zip"
    installed = package_root / "installed"
    with ZipFile(archive, "w", ZIP_DEFLATED) as package:
        for path in sorted(plugin_root.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                package.write(path, path.relative_to(plugin_root).as_posix())
    with ZipFile(archive) as package:
        assert package.testzip() is None
        package.extractall(installed)
    validator = subprocess.run(
        [sys.executable, str(installed / "scripts/validate_plugin.py")],
        capture_output=True, text=True, check=False,
    )
    assert validator.returncode == 0, validator.stderr
    return installed / "skills/record-backup"


reporting = load("reporting")
validator = load("validate_snapshot")
scope = load("check_source_scope")


def receipt(number=1, mode="daily"):
    result = {
        "schema_version": 1, "run_id": f"run-{number}", "mode": mode,
        "status": "verified-no-change", "started_at": f"2026-09-{number:02}T01:00:00Z",
        "ended_at": f"2026-09-{number:02}T01:01:00Z", "snapshot_commit": "a" * 40,
        "checks": {"local_snapshot": True, "remote_snapshot": True},
        "scope": "configured roots", "exclusions": "secrets", "history_coverage": "daily observations only",
        "coverage_limits": [], "current_state_complete": True,
        "counts": {"records": 3, "bytes": 50, "changed": 0, "deleted": 0},
        "discovery": {"listing_calls": 2, "content_reads": 3, "duplicates": 1, "pointer_cycles": 0, "retries": 0},
    }
    if mode == "weekly":
        result["checks"].update({
            "profile_validation": True,
            "destination_validation": True,
            "publication_capability": True,
        })
        result.update(scope="configured_scope", exclusions="profile_exclusions_applied",
                      history_coverage="unknown", repaired_items=[], unrecoverable_gaps=[],
                      source_access_limits=[], restore_test="not_attempted")
    return result


def save(root, value):
    (root / "receipts").mkdir(exist_ok=True)
    (root / "receipts" / f"{value['run_id']}.json").write_text(json.dumps(value), encoding="utf-8")


def snapshot(root):
    records = []
    for path, data, role in (
        ("records/configuration/profile.yaml", b"schema_version: 1\r\n", "configuration"),
        ("records/image.bin", bytes(range(256)), "current-authority"),
        ("records/extensionless", b"\x00\xff", "supporting"),
    ):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        records.append({"repository_path": path, "source_provider": "fixture", "source_container": "root",
                        "source_id": path, "source_path": path, "owner": "fixture", "classification": role,
                        "byte_size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {"schema_version": 1, "operational_layout": 1, "profile_repository_path": records[0]["repository_path"], "records": records}
    (root / "backup-index.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def test_formats_and_profile_round_trip(tmp_path):
    manifest = snapshot(tmp_path)
    reporting.process(tmp_path, write=True)
    assert validator.validate(tmp_path, tmp_path / "backup-index.json")["record_count"] == 3
    for item in manifest["records"]:
        assert hashlib.sha256((tmp_path / item["repository_path"]).read_bytes()).hexdigest() == item["sha256"]
    (tmp_path / manifest["profile_repository_path"]).write_bytes(b"normalized\n")
    with pytest.raises(validator.SnapshotError, match="content mismatch"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")


def test_retained_out_of_scope_snapshot_entry_stays_indexed_and_hash_checked(tmp_path):
    manifest = snapshot(tmp_path)
    manifest["records"][1]["selection_status"] = "retained-out-of-scope"
    (tmp_path / "backup-index.json").write_text(json.dumps(manifest), encoding="utf-8")
    reporting.process(tmp_path, write=True)
    result = validator.validate(tmp_path, tmp_path / "backup-index.json")
    assert result["record_count"] == len(manifest["records"])
    assert (tmp_path / manifest["records"][1]["repository_path"]).is_file()

    manifest["records"][1]["selection_status"] = "deleted"
    (tmp_path / "backup-index.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(validator.SnapshotError, match="invalid selection_status"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")


def test_summary_retains_history_and_surrounding_bytes(tmp_path):
    original = "# User notes\r\nKeep this.\r\n"
    (tmp_path / "README.md").write_bytes(original.encode())
    for number in range(1, 10):
        save(tmp_path, receipt(number))
    failed = receipt(10, "weekly")
    failed.update(status="failed", current_state_complete=False, snapshot_commit=None,
                  checks={"local_snapshot": False, "remote_snapshot": False}, coverage_limits=["Unavailable | <root>"])
    save(tmp_path, failed)
    save(tmp_path, receipt(11, "manual"))
    save(tmp_path, receipt(2, "weekly") | {"run_id": "weekly-old"})
    reporting.process(tmp_path, write=True)
    first = (tmp_path / "README.md").read_bytes()
    assert first.startswith(original.encode())
    text = first.decode()
    assert text.count("](receipts/") == 8
    assert "receipts/run-3.json" in text and "receipts/run-1.json" not in text
    assert "receipts/run-10.json" in text and "receipts/weekly-old.json" not in text
    assert "Unavailable \\| &lt;root&gt;" in text
    assert len(list((tmp_path / "receipts").iterdir())) == 12
    reporting.process(tmp_path, write=True)
    assert (tmp_path / "README.md").read_bytes() == first
    reporting.process(tmp_path)


@pytest.mark.parametrize("change", [
    {"snapshot_commit": None}, {"current_state_complete": False},
    {"checks": {"local_snapshot": True, "remote_snapshot": False}},
    {"ended_at": "2026-08-01T00:00:00Z"}, {"ended_at": "2026-09-01T00:00:00"},
    {"counts": {"records": True, "bytes": 0, "changed": 0, "deleted": 0}},
    {"counts": {"records": 1, "bytes": 0, "changed": 1, "deleted": 0}},
    {"status": "failed"}, {"schema_version": True},
])
def test_receipt_rejects_false_or_inconsistent_success(change):
    value = receipt() | copy.deepcopy(change)
    with pytest.raises(ValueError):
        reporting.validate_receipt(value, "run-1")


def test_destination_exclusions_require_separate_preservation_evidence():
    value = receipt()
    value["destination_exclusions"] = ["separately-managed/research"]
    with pytest.raises(ValueError, match="require separate preservation evidence"):
        reporting.validate_receipt(value, "run-1")

    value["destination_preservation"] = {
        "status": "content_preserved",
        "protected_roots": ["separately-managed/research"],
        "baseline_commit": "b" * 40,
        "content_commit": "a" * 40,
    }
    assert reporting.validate_receipt(value, "run-1")["destination_preservation"]["status"] == "content_preserved"

    legacy = copy.deepcopy(value)
    legacy["destination_preservation"] = {
        "status": "preserved",
        "protected_roots": ["separately-managed/research"],
        "baseline_commit": "b" * 40,
        "content_commit": "a" * 40,
        "operational_commit": "d" * 40,
    }
    assert reporting.validate_receipt(legacy, "run-1")["destination_preservation"]["status"] == "preserved"


def test_verified_receipt_rejects_mismatched_destination_content_commit():
    value = receipt()
    value["destination_exclusions"] = ["separately-managed/research"]
    value["destination_preservation"] = {
        "status": "content_preserved",
        "protected_roots": ["separately-managed/research"],
        "baseline_commit": "b" * 40,
        "content_commit": "c" * 40,
    }

    with pytest.raises(ValueError, match="content_commit to match snapshot_commit"):
        reporting.validate_receipt(value, "run-1")


@pytest.mark.parametrize("preservation_status", ["staged_preserved", "unverified", "failed"])
def test_verified_receipt_rejects_partial_destination_preservation(preservation_status):
    value = receipt()
    value["destination_exclusions"] = ["separately-managed/research"]
    value["destination_preservation"] = {
        "status": preservation_status,
        "protected_roots": ["separately-managed/research"],
        "baseline_commit": "b" * 40,
        "content_commit": "c" * 40 if preservation_status != "staged_preserved" else None,
    }

    with pytest.raises(ValueError, match="verified receipt requires complete destination preservation"):
        reporting.validate_receipt(value, "run-1")


def test_readme_summary_displays_preservation_separately_from_snapshot_status():
    value = receipt()
    value["mode"] = "weekly"
    value["restore_test"] = "synthetic recovery evidence"
    value["destination_exclusions"] = ["separately-managed/research"]
    value["destination_preservation"] = {
        "status": "content_preserved",
        "protected_roots": ["separately-managed/research"],
        "baseline_commit": "b" * 40,
        "content_commit": "a" * 40,
    }
    text = reporting.render_block([value])

    assert "| Preservation |" in text
    assert "| content\\_preserved |" in text


def test_snapshot_rejects_unindexed_files_and_stale_summary(tmp_path):
    snapshot(tmp_path)
    reporting.process(tmp_path, write=True)
    save(tmp_path, receipt())
    with pytest.raises(validator.SnapshotError, match="stale"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")
    reporting.process(tmp_path, write=True)
    validator.validate(tmp_path, tmp_path / "backup-index.json")
    (tmp_path / "unindexed.txt").write_text("extra")
    with pytest.raises(validator.SnapshotError, match="unindexed"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")


def test_cli_and_ambiguous_markers(tmp_path):
    snapshot(tmp_path)
    save(tmp_path, receipt())
    for args in (["reporting.py", str(tmp_path), "--write"], ["reporting.py", str(tmp_path)], ["validate_snapshot.py", str(tmp_path)]):
        result = subprocess.run([sys.executable, str(SCRIPTS / args[0]), *args[1:]], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    with pytest.raises(ValueError, match="ambiguous"):
        reporting.update_readme(reporting.START * 2 + reporting.END, "unused")


def test_legacy_layout_still_validates(tmp_path):
    manifest = snapshot(tmp_path)
    manifest.pop("operational_layout")
    manifest.pop("profile_repository_path")
    (tmp_path / "backup-index.json").write_text(json.dumps(manifest))
    save(tmp_path, {"run_id": "old", "status": "verified"})
    assert validator.validate(tmp_path, tmp_path / "backup-index.json")["record_count"] == 3


def test_order_uses_instants_not_timestamp_strings():
    a, b = receipt(1), receipt(2)
    a["ended_at"] = "2026-09-02T04:00:00+05:00"
    assert reporting.timestamp(a["ended_at"]) < reporting.timestamp(b["ended_at"])


def test_missing_profile_and_invalid_operational_files(tmp_path):
    manifest = snapshot(tmp_path)
    reporting.process(tmp_path, write=True)
    manifest["profile_repository_path"] = "records/not-present.yaml"
    (tmp_path / "backup-index.json").write_text(json.dumps(manifest))
    with pytest.raises(validator.SnapshotError, match="indexed configuration"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")
    snapshot(tmp_path)
    save(tmp_path, {"run_id": "bad", "status": "verified"})
    with pytest.raises(validator.SnapshotError, match="receipt schema_version"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")


def test_incomplete_subset_and_failure_receipts(tmp_path):
    for number, status in ((1, "incomplete"), (2, "failed")):
        value = receipt(number)
        value.update(status=status, current_state_complete=False, coverage_limits=["source access unavailable"])
        if status == "failed":
            value.update(snapshot_commit=None, checks={"local_snapshot": False, "remote_snapshot": False})
        save(tmp_path, value)
    reporting.process(tmp_path, write=True)
    assert reporting.process(tmp_path) == 2
    assert "failed" in (tmp_path / "README.md").read_text()
    assert "incomplete" in (tmp_path / "README.md").read_text()


def test_weekly_schema_and_nested_receipts_rejected(tmp_path):
    value = receipt(mode="weekly")
    value.pop("restore_test")
    with pytest.raises(ValueError, match="restore_test"):
        reporting.validate_receipt(value, "run-1")
    (tmp_path / "receipts" / "nested").mkdir(parents=True)
    with pytest.raises(ValueError, match="direct regular"):
        reporting.load_receipts(tmp_path)


def test_sorting_receipts_and_preserving_suffix(tmp_path):
    a, b = receipt(1), receipt(2)
    a["ended_at"] = "2026-09-02T04:00:00+05:00"
    save(tmp_path, a)
    save(tmp_path, b)
    assert [r["run_id"] for r in reporting.load_receipts(tmp_path)] == ["run-2", "run-1"]
    original = "Before\r\n" + reporting.START + "\nold\n" + reporting.END + "\r\nAfter\r\n"
    result = reporting.update_readme(original, reporting.render_block([]))
    assert result.startswith("Before\r\n") and result.endswith("\r\nAfter\r\n")


def legacy_receipt():
    return {"schema_version": 1, "run_id": "2026-09-17T063048-0500", "mode": "daily-sync",
            "result": "verified", "started_at": "2026-09-17T06:30:48-05:00",
            "ended_at": "2026-09-17T06:56:05-05:00", "source": {"provider": "fixture"},
            "destination": {"repository": "fixture/backup"}, "checks": {"changed_blob_readback": True},
            "reconciliation": {"findings": ["historical fixture"]}, "coverage": {"current_state": "reported complete"}}


def pin_legacy(root, manifest, value, stem):
    (root / "receipts").mkdir(exist_ok=True)
    raw = (json.dumps(value, indent=2) + "\n").encode()
    path = f"receipts/{stem}.json"
    (root / path).write_bytes(raw)
    entry = {"repository_path": path, "byte_size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
             "provenance": "reviewed synthetic historical fixture"}
    manifest["legacy_receipts"] = [entry]
    (root / "backup-index.json").write_text(json.dumps(manifest))
    return root / path, raw


@pytest.mark.parametrize("operational", [True, False])
def test_reviewed_legacy_receipts_preserve_bytes_and_work_in_both_layouts(tmp_path, operational):
    manifest = snapshot(tmp_path)
    if not operational:
        manifest.pop("operational_layout")
        manifest.pop("profile_repository_path")
    path, raw = pin_legacy(tmp_path, manifest, legacy_receipt(), "daily-2026-09-17T063048-0500")
    save(tmp_path, receipt())
    reporting.process(tmp_path, write=True)
    assert "1 reviewed historical receipts retained unchanged" in (tmp_path / "README.md").read_text()
    assert reporting.load_receipts(tmp_path) == [receipt()]
    assert validator.validate(tmp_path, tmp_path / "backup-index.json")["record_count"] == 3
    assert path.read_bytes() == raw
    path.write_bytes(raw + b" ")
    with pytest.raises(validator.SnapshotError, match="reviewed evidence"):
        validator.validate(tmp_path, tmp_path / "backup-index.json")


def test_unknown_and_malformed_modern_receipts_cannot_be_allowlisted(tmp_path):
    manifest = snapshot(tmp_path)
    invalid = receipt() | {"checks": {"local_snapshot": True, "remote_snapshot": False}}
    pin_legacy(tmp_path, manifest, invalid, "run-1")
    with pytest.raises(ValueError, match="modern receipts cannot be exempted"):
        reporting.process(tmp_path, write=True)
    pin_legacy(tmp_path, manifest, legacy_receipt() | {"mode": "unknown"}, "daily-2026-09-17T063048-0500")
    with pytest.raises(ValueError, match="unknown incompatible"):
        reporting.process(tmp_path, write=True)


@pytest.mark.parametrize("mode", ["weekly-reconciliation", "daily-missed-recovery"])
def test_other_inspected_historical_shapes_remain_excluded_from_current_rows(tmp_path, mode):
    manifest = snapshot(tmp_path)
    if mode == "weekly-reconciliation":
        value = legacy_receipt() | {"mode": mode, "restore_test": "historical reported drill", "history_coverage": "unknown"}
        stem = "weekly-" + value["run_id"]
    else:
        value = receipt() | {"mode": mode, "discovery": {
            "listing_pages": 4, "inventory_items": 373, "configured_records": 44,
            "stable_rechecks": 1, "pointer_cycles": 0}}
        stem = value["run_id"]
    path, raw = pin_legacy(tmp_path, manifest, value, stem)
    reporting.process(tmp_path, write=True)
    assert reporting.load_receipts(tmp_path) == []
    assert validator.validate(tmp_path, tmp_path / "backup-index.json")["record_count"] == 3
    assert path.read_bytes() == raw


@pytest.mark.parametrize("key", ["listing_pages", "inventory_items", "configured_records", "stable_rechecks", "pointer_cycles"])
@pytest.mark.parametrize("invalid", [None, True, -1])
def test_historical_discovery_counters_remain_strict(key, invalid):
    value = receipt() | {"mode": "daily-missed-recovery", "discovery": {
        "listing_pages": 4, "inventory_items": 373, "configured_records": 44,
        "stable_rechecks": 1, "pointer_cycles": 0}}
    original = copy.deepcopy(value)
    reporting.validate_legacy_receipt(value, value["run_id"])
    assert value == original
    with pytest.raises(ValueError, match="nonnegative integer discovery"):
        reporting.validate_receipt(value | {"mode": "daily"}, value["run_id"])
    value["discovery"][key] = invalid
    with pytest.raises(ValueError, match="nonnegative integer discovery"):
        reporting.validate_legacy_receipt(value, value["run_id"])


def test_missing_and_unreviewed_historical_receipts_are_rejected(tmp_path):
    manifest = snapshot(tmp_path)
    value = legacy_receipt()
    path, _ = pin_legacy(tmp_path, manifest, value, "daily-2026-09-17T063048-0500")
    path.unlink()
    with pytest.raises(ValueError, match="missing reviewed"):
        reporting.load_receipts(tmp_path)
    manifest.pop("legacy_receipts")
    (tmp_path / "backup-index.json").write_text(json.dumps(manifest))
    pin_legacy(tmp_path, manifest, value, "daily-2026-09-17T063048-0500")
    manifest.pop("legacy_receipts")
    (tmp_path / "backup-index.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="run_id"):
        reporting.load_receipts(tmp_path)


def migration_plan(original, removed):
    raw, block = original.encode(), removed.encode()
    start = raw.index(block)
    return {"readme_sha256": hashlib.sha256(raw).hexdigest(), "remove_ranges": [
        {"start": start, "end": start + len(block), "sha256": hashlib.sha256(block).hexdigest()}]}


def test_legacy_readme_cleanup_is_previewed_and_preserves_user_bytes(tmp_path):
    snapshot(tmp_path)
    save(tmp_path, receipt())
    old = "## Daily sync — 2026-09-15\r\n\r\n- Result: incomplete\r\n\r\n"
    original = "# User notes\r\nKeep café.\r\n\r\n" + old + "## My notes\r\nKeep these too.\r\n"
    (tmp_path / "README.md").write_bytes(original.encode())
    plan = migration_plan(original, old)
    preview = reporting.process(tmp_path, migration_plan=plan)
    assert "-## Daily sync" in preview and "+## Backup status" in preview
    assert (tmp_path / "README.md").read_bytes() == original.encode()
    reporting.process(tmp_path, write=True, migration_plan=plan)
    expected_prefix = (original.replace(old, "")).encode()
    after = (tmp_path / "README.md").read_bytes()
    assert after.startswith(expected_prefix)
    assert len(list((tmp_path / "receipts").iterdir())) == 1
    reporting.process(tmp_path, write=True)
    assert (tmp_path / "README.md").read_bytes() == after
    with pytest.raises(ValueError, match="reviewed migration source"):
        reporting.process(tmp_path, write=True, migration_plan=plan)


def test_cleanup_rejects_changed_ranges_and_status_block_removal():
    old = "## Verified structural cutover\nOld generated notes.\n\n"
    original = "# Keep\n\n" + old + reporting.render_block([]) + "\n"
    bad = migration_plan(original, old)
    bad["remove_ranges"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="reviewed bytes"):
        reporting.migrate_readme(original, bad)
    with pytest.raises(ValueError, match="generated status block"):
        reporting.migrate_readme(original, migration_plan(original, reporting.render_block([]) + "\n"))


@pytest.mark.parametrize("check", ["full_latest_restore", "full_older_restore"])
def test_attestation_cannot_make_a_failed_weekly_recovery_verified(check):
    value = receipt(mode="weekly")
    value["checks"][check] = False
    value["attestation"] = "user says the blob matches"
    with pytest.raises(ValueError, match="failed recovery drill"):
        reporting.validate_receipt(value, "run-1")


def personal_record(source_id="file-1", *, path="records/a.md", basis=None, selection_status=None):
    value = {
        "source_provider": "drive",
        "source_container": "personal",
        "source_id": source_id,
        "data_types": ["salary"],
        "inclusion_basis": [{
            "kind": "canonical-mention",
            "from": {"source_provider": "drive", "source_container": "personal", "source_id": "profile"},
            "reference": "salary-file.md",
        }] if basis is None else basis,
    }
    if selection_status is not None:
        value["selection_status"] = selection_status
    return value


def addition_context(*records, state="verified", commit="b" * 40):
    return {
        "state": state,
        "snapshot_commit": commit if state == "verified" else None,
        "manifest": {"records": [
            {"source_provider": record["source_provider"],
             "source_container": record["source_container"],
             "source_id": record["source_id"],
             "repository_path": record.get("repository_path", f"records/{record['source_id']}.md"),
             **({"selection_status": record["selection_status"]} if "selection_status" in record else {})}
            for record in records
        ]},
    }


def authorization(record, *, allowed=True, approval_ids=None):
    return {
        "identity": {key: record[key] for key in ("source_provider", "source_container", "source_id")},
        "allowed": allowed,
        "approval_ids": approval_ids or ["salary-approval"],
        "authorization_scope": "approved-data-types",
    }


def test_verified_new_personal_identity_produces_closed_metadata_notice():
    record = personal_record()
    result = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [authorization(record)]
    )
    assert result["coverage_limits"] == []
    assert len(result["personal_data_additions"]) == 1
    notice = result["personal_data_additions"][0]
    assert notice == {
        "identity": {"source_provider": "drive", "source_container": "personal", "source_id": "file-1"},
        "display_reference": notice["display_reference"],
        "data_types": ["salary"],
        "inclusion_basis": [{
            "kind": "canonical-mention",
            "from": {"source_provider": "drive", "source_container": "personal", "source_id": "profile"},
        }],
        "approval_ids": ["salary-approval"],
    }
    assert notice["display_reference"].startswith("record-")
    reporting.validate_receipt(receipt() | {"personal_data_additions": [notice]}, "run-1")


def test_addition_derivation_deduplicates_redacted_selector_provenance():
    profile = {"source_provider": "drive", "source_container": "personal", "source_id": "profile"}
    owner = {"source_provider": "drive", "source_container": "personal", "source_id": "current-record"}
    target = {"source_provider": "drive", "source_container": "personal", "source_id": "file-1"}
    selection = scope.select_sources({
        "schema_version": 1,
        "profile": profile,
        "canonical_records": [{**owner, "owner": "remember-me", "evidence_reference": "current-index"}],
        "canonical_mentions": [
            {"from": owner, "reference": "salary-file.md", "state": "resolved", "targets": [target]},
            {"from": owner, "reference": "https://provider.example/salary-file", "state": "resolved", "targets": [target]},
        ],
        "user_designations": [],
        "excluded": [],
        "candidates": [profile, owner, target],
    })
    selected = next(item for item in selection["selected"] if item["identity"] == target)
    record = personal_record(basis=selected["inclusion_basis"])

    additions = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"},
        addition_context(record), [record], [authorization(record)],
    )["personal_data_additions"]

    assert len(additions) == 1
    assert additions[0]["inclusion_basis"] == [{
        "kind": "canonical-mention",
        "from": owner,
    }]


def test_incomplete_verified_subset_can_report_addition_and_retry_is_deterministic():
    record = personal_record()
    args = ({"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [authorization(record)])
    first = reporting.derive_personal_data_additions(*args)
    second = reporting.derive_personal_data_additions(*args)
    assert first == second
    value = receipt() | first | {"status": "incomplete", "current_state_complete": False}
    reporting.validate_receipt(value, "run-1")


def test_unknown_prior_snapshot_does_not_invent_newness():
    record = personal_record()
    result = reporting.derive_personal_data_additions(
        {"state": "unknown"}, addition_context(record), [record], [authorization(record)]
    )
    assert result["personal_data_additions"] == []
    assert any("prior verified" in limit for limit in result["coverage_limits"])


def test_empty_prior_baseline_requires_evidence_and_verified_prior_requires_commit():
    with pytest.raises(ValueError, match="evidence reference"):
        reporting.derive_personal_data_additions(
            {"state": "verified-empty"}, addition_context(), [], []
        )
    with pytest.raises(ValueError, match="full snapshot commit"):
        reporting.derive_personal_data_additions(
            {"state": "verified", "manifest": {"records": []}}, addition_context(), [], []
        )


@pytest.mark.parametrize("state", ["staged", "unverified"])
def test_unverified_current_snapshot_cannot_produce_successful_additions(state):
    record = personal_record()
    result = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record, state=state), [record], [authorization(record)]
    )
    assert result["personal_data_additions"] == []
    assert any("current snapshot" in limit for limit in result["coverage_limits"])


def test_identity_diff_ignores_rename_and_existing_identity_but_finds_copy():
    existing = personal_record("same-id", path="records/renamed.md")
    copied = personal_record("copy-id")
    prior = {"state": "verified", "snapshot_commit": "a" * 40, "manifest": {"records": [
        {"source_provider": "drive", "source_container": "personal", "source_id": "same-id"}
    ]}}
    result = reporting.derive_personal_data_additions(
        prior, addition_context(existing, copied), [existing, copied],
        [authorization(existing), authorization(copied)],
    )
    assert [item["identity"]["source_id"] for item in result["personal_data_additions"]] == ["copy-id"]


def test_retained_legacy_mirror_is_not_a_new_personal_addition():
    record = personal_record("frozen", selection_status="retained-out-of-scope")
    result = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], []
    )
    assert result["personal_data_additions"] == []


@pytest.mark.parametrize("mutation", ["missing-current", "missing-authorization", "denied", "no-basis"])
def test_addition_derivation_requires_verified_selected_authorized_context(mutation):
    record = personal_record()
    current = addition_context(record)
    records = [record]
    authorizations = [authorization(record)]
    if mutation == "missing-current":
        current = addition_context()
    elif mutation == "missing-authorization":
        authorizations = []
    elif mutation == "denied":
        authorizations = [authorization(record, allowed=False)]
    else:
        records = [personal_record(basis=[])]
        authorizations = [authorization(records[0])]
    with pytest.raises(ValueError):
        reporting.derive_personal_data_additions(
            {"state": "verified-empty", "evidence_reference": "checked destination absence"}, current, records, authorizations
        )


@pytest.mark.parametrize("mutation", ["duplicate", "content-field", "bad-display", "duplicate-type"])
def test_receipt_rejects_malformed_or_content_bearing_addition_entries(mutation):
    record = personal_record()
    notice = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [authorization(record)]
    )["personal_data_additions"][0]
    additions = [copy.deepcopy(notice)]
    if mutation == "duplicate":
        additions.append(copy.deepcopy(notice))
    elif mutation == "content-field":
        additions[0]["content"] = "private text"
    elif mutation == "bad-display":
        additions[0]["display_reference"] = "salary-file.md"
    else:
        additions[0]["data_types"] = ["salary", "salary"]
    with pytest.raises(ValueError):
        reporting.validate_receipt(receipt() | {"personal_data_additions": additions}, "run-1")


def test_old_receipts_remain_valid_without_additions_field():
    assert "personal_data_additions" not in reporting.validate_receipt(receipt(), "run-1")


def test_pending_addition_receipt_keeps_stable_bytes_across_reporting_retry(tmp_path):
    record = personal_record()
    additions = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [authorization(record)]
    )["personal_data_additions"]
    value = receipt() | {"personal_data_additions": additions}
    save(tmp_path, value)
    first = (tmp_path / "receipts" / "run-1.json").read_bytes()
    assert reporting.load_receipts(tmp_path)[0]["personal_data_additions"] == additions
    save(tmp_path, value)
    second = (tmp_path / "receipts" / "run-1.json").read_bytes()
    assert first == second


def test_addition_receipt_rejects_unverified_snapshot_checks():
    record = personal_record()
    notice = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [authorization(record)]
    )["personal_data_additions"]
    value = receipt() | {"personal_data_additions": notice}
    value["checks"]["remote_snapshot"] = False
    with pytest.raises(ValueError, match="snapshot SHA"):
        reporting.validate_receipt(value, "run-1")


@pytest.mark.parametrize(
    ("status", "checks"),
    [
        ("incomplete", {"local_snapshot": False, "remote_snapshot": True}),
        ("failed", {"local_snapshot": True, "remote_snapshot": True}),
    ],
)
def test_addition_receipt_requires_independently_verified_snapshot_content(status, checks):
    record = personal_record()
    notice = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [authorization(record)]
    )["personal_data_additions"]
    value = receipt() | {"personal_data_additions": notice}
    value.update(status=status, current_state_complete=False, checks=checks)

    with pytest.raises(
        ValueError,
        match="^personal-data additions require independently verified snapshot content$",
    ):
        reporting.validate_receipt(value, "run-1")


def test_incomplete_receipt_without_additions_remains_valid():
    value = receipt()
    value.update(
        status="incomplete",
        current_state_complete=False,
        checks={"local_snapshot": False, "remote_snapshot": True},
    )

    validated = reporting.validate_receipt(value, "run-1")

    assert validated["status"] == "incomplete"
    assert "personal_data_additions" not in validated


def test_incomplete_weekly_recovery_can_retain_complete_capture_coverage():
    counts = {status: 0 for status in reporting.CAPTURE_COUNT_FIELDS}
    counts["unchanged"] = 1
    coverage = {
        "version": 1,
        "selection_complete": True,
        "coverage_complete": True,
        "selected_count": 1,
        "required_reference_gaps": 0,
        "unknown_identity_reference_gaps": 0,
        "outcome_counts": counts,
        "outcomes": [{"display_reference": "record-0123456789abcdef", "status": "unchanged"}],
        "prior_identity_state": "verified",
        "prior_identity_references": [],
        "content_change_required": False,
        "age_seconds": {
            "known_source_change": [],
            "first_observed_lower_bound": [],
            "unknown": 0,
        },
    }
    value = receipt(mode="weekly") | {"capture_coverage": coverage}
    value.update(
        status="incomplete",
        current_state_complete=False,
        checks={"local_snapshot": True, "remote_snapshot": True, "full_latest_restore": False},
    )

    validated = reporting.validate_receipt(value, "run-1")

    assert validated["capture_coverage"]["coverage_complete"] is True
    assert validated["current_state_complete"] is False


def test_legacy_grant_identifier_is_retained_in_notice():
    record = personal_record()
    auth = authorization(record) | {"grant_id": "legacy-grant"}
    auth.pop("approval_ids")
    result = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"}, addition_context(record), [record], [auth]
    )
    assert result["personal_data_additions"][0]["approval_ids"] == ["legacy-grant"]


def test_additions_cli_uses_supplied_verified_context(tmp_path):
    record = personal_record()
    packet = {
        "prior_snapshot": {"state": "verified-empty", "evidence_reference": "checked destination absence"},
        "current_snapshot": addition_context(record),
        "included_records": [record],
        "authorization_results": [authorization(record)],
    }
    input_path = tmp_path / "additions.json"
    input_path.write_text(json.dumps(packet), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / "reporting.py"), "--derive-additions", str(input_path)],
        capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    output = json.loads(completed.stdout)
    assert len(output["personal_data_additions"]) == 1
    assert output["coverage_limits"] == []


def capture_context():
    profile = {"source_provider": "drive", "source_container": "personal", "source_id": "profile"}
    unchanged = {"source_provider": "drive", "source_container": "personal", "source_id": "unchanged"}
    stale = {"source_provider": "drive", "source_container": "personal", "source_id": "stale"}
    blocked = {"source_provider": "drive", "source_container": "personal", "source_id": "blocked"}
    deferred_a = {"source_provider": "drive", "source_container": "personal", "source_id": "deferred-a"}
    deferred_b = {"source_provider": "drive", "source_container": "personal", "source_id": "deferred-b"}
    stored = {"source_provider": "drive", "source_container": "personal", "source_id": "stored"}
    captured = {"source_provider": "drive", "source_container": "personal", "source_id": "captured"}
    identities = [profile, unchanged, stale, blocked, deferred_a, deferred_b, stored, captured]
    statuses = [
        (profile, "unchanged"), (unchanged, "unchanged"), (stale, "stale-retained"),
        (blocked, "newly-blocked"), (deferred_a, "deferred-dependent"),
        (deferred_b, "deferred-dependent"), (stored, "stored-only"), (captured, "captured"),
    ]
    groups = [{"id": "group-1", "members": [deferred_a, deferred_b],
               "reason": "inseparable synthetic update", "evidence_reference": "synthetic group"}]
    outcomes = [{"identity": identity, "status": status,
                 **({"group_id": "group-1"} if status == "deferred-dependent" else {})}
                for identity, status in statuses]
    outcome_counts = {name: sum(status == name for _, status in statuses) for name in (
        "captured", "unchanged", "stale-retained", "newly-blocked", "deferred-dependent",
        "stored-only", "unselected-retained", "owner-removed",
    )}
    selected = [profile, unchanged, stale, blocked, deferred_a, deferred_b, captured]
    gap = {"kind": "missing-reference", "from": profile, "reference": "private-missing-name"}
    extension = {
        "version": 1, "selection_complete": True, "selected_identities": selected,
        "required_reference_gaps": [gap], "outcomes": outcomes, "dependent_groups": groups,
        "coverage_complete": False,
    }
    manifest_records = [
        {"source_provider": identity["source_provider"],
         "source_container": identity["source_container"], "source_id": identity["source_id"],
         "repository_path": f"records/{identity['source_id']}.md",
         **({"selection_status": "retained-out-of-scope"} if identity == stored else {})}
        for identity, status in statuses if status != "newly-blocked" and status != "deferred-dependent" or identity == deferred_a
    ]
    manifest = {"schema_version": 1, "records": manifest_records, "capture_coverage": extension}
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    validated_transition = {
        "version": 1, "selection_complete": True, "coverage_complete": False,
        "selected_identities": selected, "required_reference_gaps": [gap],
        "outcomes": outcomes, "outcome_counts": outcome_counts, "dependent_groups": groups,
        "content_change_required": True,
    }
    return {
        "profile": profile, "stale": stale, "blocked": blocked, "deferred_a": deferred_a,
        "deferred_b": deferred_b, "stored": stored, "captured": captured,
        "prior_snapshot": {"state": "verified", "snapshot_commit": "b" * 40,
                           "manifest": {"records": [
                               {**identity, "repository_path": f"records/{identity['source_id']}.md"}
                               for identity in (profile, unchanged, stale, deferred_a, stored)
                           ]}},
        "current_snapshot": {
            "state": "verified", "snapshot_commit": "a" * 40, "manifest": manifest,
            "manifest_bytes": manifest_bytes,
            "capture_coverage": validated_transition,
            "snapshot_packet": {"state": "verified", "snapshot_commit": "a" * 40,
                                "manifest_sha256": hashlib.sha256(manifest_bytes.encode("utf-8")).hexdigest(),
                                "capture_coverage": copy.deepcopy(validated_transition)},
        },
    }


def test_partial_verified_snapshot_reports_disjoint_outcomes_and_only_captured_additions():
    context = capture_context()
    current = context["current_snapshot"]
    current["verified_at"] = "2026-09-04T01:00:00Z"
    current["coverage_age"] = {
        "items": [
            {"identity": context["stale"], "kind": "known-source-change", "observed_at": "2026-09-01T01:00:00Z"},
            {"identity": context["deferred_a"], "kind": "first-observed", "observed_at": "2026-09-02T01:00:00Z"},
            {"gap": {"kind": "missing-reference", "from": context["profile"], "reference": "private-missing-name"},
             "kind": "first-observed", "observed_at": "2026-09-03T01:00:00Z"},
        ]
    }
    included = [personal_record(context[name]["source_id"]) for name in ("captured", "stale", "blocked", "deferred_a")]
    result = reporting.derive_personal_data_additions(
        context["prior_snapshot"], current, included,
        [authorization(included[0])],
    )

    assert [entry["identity"]["source_id"] for entry in result["personal_data_additions"]] == ["captured"]
    coverage = result["capture_coverage"]
    assert coverage["outcome_counts"] == {
        "captured": 1, "unchanged": 2, "stale-retained": 1, "newly-blocked": 1,
        "deferred-dependent": 2, "stored-only": 1, "unselected-retained": 0,
        "owner-removed": 0,
    }
    assert coverage["required_reference_gaps"] == 1
    assert coverage["unknown_identity_reference_gaps"] == 1
    assert coverage["coverage_complete"] is False
    assert coverage["age_seconds"]["known_source_change"] == [3 * 24 * 60 * 60]
    assert coverage["age_seconds"]["first_observed_lower_bound"] == [2 * 24 * 60 * 60, 24 * 60 * 60]
    assert coverage["age_seconds"]["unknown"] == 2
    assert "private-missing-name" not in json.dumps(coverage)
    value = receipt() | result
    value.update(status="incomplete", current_state_complete=False, counts={"records": 6, "bytes": 50, "changed": 1, "deleted": 0})
    reporting.validate_receipt(value, "run-1")
    rendered = reporting.render_block([value])
    assert "backed-up changed/new 1" in rendered and "stale-retained 1" in rendered
    assert "unselected-retained 0" in rendered
    assert "first-observed lower bound" in rendered and "unknown age items: 2" in rendered


@pytest.mark.parametrize("mutation", [
    "wrong-commit", "wrong-manifest", "unvalidated-transition", "unverified-packet",
    "complete-with-gap", "stripped-manifest-extension",
])
def test_coverage_derivation_rejects_unbound_or_unvalidated_snapshot_packet(mutation):
    context = capture_context()
    current = copy.deepcopy(context["current_snapshot"])
    if mutation == "wrong-commit":
        current["snapshot_packet"]["snapshot_commit"] = "c" * 40
    elif mutation == "wrong-manifest":
        current["snapshot_packet"]["manifest_sha256"] = "f" * 64
    elif mutation == "unverified-packet":
        current["snapshot_packet"]["state"] = "published"
    elif mutation == "complete-with-gap":
        current["manifest"]["capture_coverage"]["coverage_complete"] = True
        current["capture_coverage"]["coverage_complete"] = True
        current["snapshot_packet"]["capture_coverage"] = copy.deepcopy(current["capture_coverage"])
        current["manifest_bytes"] = json.dumps(current["manifest"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        current["snapshot_packet"]["manifest_sha256"] = hashlib.sha256(current["manifest_bytes"].encode("utf-8")).hexdigest()
    elif mutation == "stripped-manifest-extension":
        current["manifest"].pop("capture_coverage")
        current["manifest_bytes"] = json.dumps(current["manifest"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        current["snapshot_packet"]["manifest_sha256"] = hashlib.sha256(current["manifest_bytes"].encode("utf-8")).hexdigest()
    else:
        current.pop("capture_coverage")
        current["snapshot_packet"].pop("capture_coverage")

    with pytest.raises(ValueError, match="snapshot packet|validated capture coverage|invalid capture coverage"):
        reporting.derive_personal_data_additions(
            context["prior_snapshot"], current, [], [],
        )


def test_receipt_rejects_fabricated_addition_and_inconsistent_capture_totals():
    context = capture_context()
    captured_record = personal_record(context["captured"]["source_id"])
    result = reporting.derive_personal_data_additions(
        context["prior_snapshot"], context["current_snapshot"], [captured_record], [authorization(captured_record)]
    )
    value = receipt() | result
    value.update(status="incomplete", current_state_complete=False)
    stale = personal_record(context["stale"]["source_id"])
    fabricated = reporting.derive_personal_data_additions(
        {"state": "verified-empty", "evidence_reference": "checked destination absence"},
        addition_context(stale), [stale], [authorization(stale)],
    )["personal_data_additions"]
    with pytest.raises(ValueError, match="captured outcome"):
        reporting.validate_receipt(value | {"personal_data_additions": fabricated}, "run-1")

    malformed = copy.deepcopy(value)
    malformed["capture_coverage"]["outcome_counts"]["captured"] += 1
    with pytest.raises(ValueError, match="outcome totals"):
        reporting.validate_receipt(malformed, "run-1")


def test_capture_gap_cannot_be_reported_as_verified_no_change():
    context = capture_context()
    transition = copy.deepcopy(context["current_snapshot"]["capture_coverage"])
    transition["outcomes"] = [
        {"identity": context["profile"], "status": "unchanged"},
        {"identity": context["blocked"], "status": "newly-blocked"},
    ]
    transition["dependent_groups"] = []
    transition["selected_identities"] = [context["profile"], context["blocked"]]
    transition["outcome_counts"] = {name: int(name == "unchanged") + int(name == "newly-blocked") for name in (
        "captured", "unchanged", "stale-retained", "newly-blocked", "deferred-dependent",
        "stored-only", "unselected-retained", "owner-removed",
    )}
    transition["coverage_complete"] = False
    transition["content_change_required"] = False
    current = {
        "state": "verified", "snapshot_commit": "a" * 40,
        "manifest": {"schema_version": 1, "records": [{**context["profile"], "repository_path": "records/profile.md"}],
                     "capture_coverage": {"version": 1, "selection_complete": True,
                                          "selected_identities": transition["selected_identities"],
                                          "required_reference_gaps": [
                                              {"kind": "missing-reference", "from": context["profile"], "reference": "still-missing"}
                                          ],
                                          "outcomes": transition["outcomes"], "dependent_groups": [],
                                          "coverage_complete": False}},
        "capture_coverage": transition,
    }
    current["snapshot_packet"] = {"state": "verified", "snapshot_commit": current["snapshot_commit"],
                                  "manifest_sha256": hashlib.sha256(
                                      json.dumps(current["manifest"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                                  ).hexdigest(),
                                  "capture_coverage": copy.deepcopy(transition)}
    current["capture_coverage"]["required_reference_gaps"] = current["manifest"]["capture_coverage"]["required_reference_gaps"]
    current["snapshot_packet"]["capture_coverage"] = copy.deepcopy(current["capture_coverage"])
    current["manifest_bytes"] = json.dumps(current["manifest"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    current["snapshot_packet"]["manifest_sha256"] = hashlib.sha256(current["manifest_bytes"].encode("utf-8")).hexdigest()
    derived = reporting.derive_personal_data_additions(
        {"state": "verified", "snapshot_commit": "b" * 40, "manifest": {"records": [context["profile"]]}},
        current, [], [],
    )
    value = receipt() | derived
    value.update(status="verified-no-change", current_state_complete=True)
    with pytest.raises(ValueError, match="capture coverage"):
        reporting.validate_receipt(value, "run-1")


def test_receipt_retry_is_immutable_and_later_reporting_keeps_old_bytes(tmp_path):
    first = receipt()
    source = tmp_path / "pending.json"
    source.write_text(json.dumps(first), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / "reporting.py"), str(tmp_path), "--store-receipt", str(source)],
        capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["readback"] == "verified"
    first_bytes = (tmp_path / "receipts" / "run-1.json").read_bytes()
    assert reporting.store_receipt(tmp_path, copy.deepcopy(first)) == first_bytes
    assert (tmp_path / "receipts" / "run-1.json").read_bytes() == first_bytes
    reporting.process(tmp_path, write=True)

    second = receipt(2)
    reporting.store_receipt(tmp_path, second)
    reporting.process(tmp_path, write=True)
    assert (tmp_path / "receipts" / "run-1.json").read_bytes() == first_bytes
    with pytest.raises(ValueError, match="same run ID has different bytes"):
        reporting.store_receipt(tmp_path, first | {"coverage_limits": ["later rewrite"]})


def test_exact_retry_of_historical_weekly_receipt_bypasses_new_storage_contract(tmp_path):
    historical = receipt(mode="weekly")
    payload = json.dumps(historical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    directory = tmp_path / "receipts"
    directory.mkdir()
    (directory / "run-1.json").write_bytes(payload)

    assert reporting.store_receipt(tmp_path, historical) == payload
    assert (directory / "run-1.json").read_bytes() == payload


def test_pending_weekly_v2_incomplete_receipt_import_copies_validated_bytes_only(tmp_path):
    fallback = tmp_path / "fallback"
    destination = tmp_path / "destination"
    source = fallback / "receipts" / "historical-weekly-v2.json"
    source.parent.mkdir(parents=True)
    pending = receipt(mode="weekly") | {
        "run_id": "historical-weekly-v2",
        "status": "incomplete",
        "snapshot_commit": None,
        "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "weekly_execution": {
            "version": 2,
            "completed_phases": ["run_started", "candidate_inventory"],
            "last_completed_phase": "candidate_inventory",
            "first_unfinished_phase": "profile_and_lock",
            "stop_reason": "unknown",
            "latest_recovery": "not_attempted",
            "older_recovery_policy": "unknown",
            "older_recovery": "unknown",
            "older_recovery_commit": None,
        },
    }
    payload = json.dumps(pending, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    source.write_bytes(payload)

    with pytest.raises(ValueError, match="version 3"):
        reporting.store_receipt(destination, pending)

    imported = reporting.store_pending_weekly_receipt(destination, source)

    assert imported == payload
    assert (destination / "receipts" / source.name).read_bytes() == payload
    retried = subprocess.run(
        [sys.executable, str(SCRIPTS / "reporting.py"), str(destination),
         "--import-pending-weekly-receipt", str(source)],
        capture_output=True, text=True, check=False,
    )
    assert retried.returncode == 0, retried.stderr
    assert json.loads(retried.stdout)["readback"] == "verified"
    assert (destination / "receipts" / source.name).read_bytes() == payload


def successful_weekly_v2_receipt():
    value = receipt(mode="weekly")
    value["checks"].update({
        "source_scope_selector": True,
        "source_inventory_complete": True,
        "source_permissions_complete": True,
        "source_exact_byte_captures": True,
        "source_inventory_stable": True,
        "current_source_coverage": True,
        "stored_snapshot_hashes": True,
        "branch_ancestry": True,
        "remote_commit_tree_manifest": True,
        "recovery_policy_satisfied": True,
        "older_recovery_policy_satisfied": True,
        "full_latest_restore": True,
    })
    value["weekly_execution"] = {
        "version": 2,
        "completed_phases": list(reporting.WEEKLY_V2_PHASES),
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": None,
        "stop_reason": "none",
        "latest_recovery": "fresh",
        "older_recovery_policy": "not_due",
        "older_recovery": "not_due",
        "older_recovery_commit": None,
    }
    return value


def test_pending_weekly_import_accepts_valid_successful_v2_receipt_exactly(tmp_path):
    fallback = tmp_path / "fallback"
    destination = tmp_path / "destination"
    source = fallback / "receipts" / "historical-weekly-v2.json"
    source.parent.mkdir(parents=True)
    successful = successful_weekly_v2_receipt() | {"run_id": "historical-weekly-v2"}
    payload = json.dumps(successful, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    source.write_bytes(payload)

    imported = reporting.store_pending_weekly_receipt(destination, source)

    assert imported == payload
    assert (destination / "receipts" / source.name).read_bytes() == payload


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("stop_reason", "provider error: https://user:secret@example.invalid/path"),
        ("source_access_limits", ["provider error: https://user:secret@example.invalid/path"]),
    ],
)
def test_pending_weekly_v2_import_rejects_unbounded_provider_details(tmp_path, field, replacement):
    fallback = tmp_path / "fallback"
    source = fallback / "receipts" / "historical-weekly-v2.json"
    source.parent.mkdir(parents=True)
    pending = receipt(mode="weekly") | {
        "run_id": "historical-weekly-v2",
        "status": "incomplete",
        "snapshot_commit": None,
        "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "weekly_execution": {
            "version": 2,
            "completed_phases": ["run_started", "candidate_inventory"],
            "last_completed_phase": "candidate_inventory",
            "first_unfinished_phase": "profile_and_lock",
            "stop_reason": "unknown",
            "latest_recovery": "not_attempted",
            "older_recovery_policy": "unknown",
            "older_recovery": "unknown",
            "older_recovery_commit": None,
        },
    }
    if field == "stop_reason":
        pending["weekly_execution"][field] = replacement
    else:
        pending[field] = replacement
    source.write_text(json.dumps(pending), encoding="utf-8")

    with pytest.raises(ValueError, match="invalid stop reason|bounded diagnostic"):
        reporting.store_pending_weekly_receipt(tmp_path / "destination", source)


def test_pending_weekly_v2_import_rejects_contradictory_recovery_evidence(tmp_path):
    fallback = tmp_path / "fallback"
    source = fallback / "receipts" / "historical-weekly-v2.json"
    source.parent.mkdir(parents=True)
    pending = receipt(mode="weekly") | {
        "run_id": "historical-weekly-v2",
        "status": "incomplete",
        "snapshot_commit": None,
        "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "weekly_execution": {
            "version": 2,
            "completed_phases": ["run_started", "older_snapshot_recovery"],
            "last_completed_phase": "older_snapshot_recovery",
            "first_unfinished_phase": "profile_and_lock",
            "stop_reason": "unknown",
            "latest_recovery": "not_attempted",
            "older_recovery_policy": "not_due",
            "older_recovery": "fresh",
            "older_recovery_commit": None,
        },
    }
    source.write_text(json.dumps(pending), encoding="utf-8")

    with pytest.raises(ValueError, match="inconsistent older recovery"):
        reporting.store_pending_weekly_receipt(tmp_path / "destination", source)


def test_pending_weekly_v2_incomplete_receipt_requires_unfinished_phase(tmp_path):
    fallback = tmp_path / "fallback"
    source = fallback / "receipts" / "historical-weekly-v2.json"
    source.parent.mkdir(parents=True)
    incomplete = successful_weekly_v2_receipt() | {
        "run_id": "historical-weekly-v2",
        "status": "incomplete",
        "snapshot_commit": None,
        "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "weekly_execution": successful_weekly_v2_receipt()["weekly_execution"],
    }
    source.write_text(json.dumps(incomplete), encoding="utf-8")

    with pytest.raises(ValueError, match="requires an unfinished phase"):
        reporting.store_pending_weekly_receipt(tmp_path / "destination", source)


def test_pending_weekly_import_rejects_invalid_successful_v2_and_divergent_destination(tmp_path):
    fallback = tmp_path / "fallback"
    destination = tmp_path / "destination"
    source = fallback / "receipts" / "historical-weekly-v2.json"
    source.parent.mkdir(parents=True)
    completed = successful_weekly_v2_receipt() | {"run_id": "historical-weekly-v2"}
    completed["checks"].pop("source_inventory_complete")
    source.write_text(json.dumps(completed), encoding="utf-8")

    with pytest.raises(ValueError, match="missing source or recovery evidence"):
        reporting.store_pending_weekly_receipt(destination, source)

    pending = completed | {"status": "incomplete", "current_state_complete": False,
                           "snapshot_commit": None,
                           "checks": {"local_snapshot": False, "remote_snapshot": False},
                           "weekly_execution": completed["weekly_execution"] | {
                               "completed_phases": ["run_started", "candidate_inventory"],
                               "last_completed_phase": "candidate_inventory",
                               "first_unfinished_phase": "profile_and_lock",
                               "stop_reason": "unknown",
                               "latest_recovery": "not_attempted",
                               "older_recovery_policy": "unknown",
                               "older_recovery": "unknown",
                               "older_recovery_commit": None,
                           }}
    source.write_text(json.dumps(pending), encoding="utf-8")
    reporting.store_pending_weekly_receipt(destination, source)
    (destination / "receipts" / source.name).write_bytes(b"different bytes")

    with pytest.raises(ValueError, match="different bytes"):
        reporting.store_pending_weekly_receipt(destination, source)


def test_new_weekly_receipt_accepts_authorized_reuse_without_fresh_restore_claims(tmp_path):
    value = receipt(mode="weekly")
    value["checks"] = {
        "profile_validation": True,
        "destination_validation": True,
        "publication_capability": True,
        "local_snapshot": True,
        "remote_snapshot": True,
        "source_scope_selector": True,
        "source_inventory_complete": True,
        "source_permissions_complete": True,
        "source_exact_byte_captures": True,
        "source_inventory_stable": True,
        "current_source_coverage": True,
        "stored_snapshot_hashes": True,
        "branch_ancestry": True,
        "remote_commit_tree_manifest": True,
        "recovery_policy_satisfied": True,
        "older_recovery_policy_satisfied": True,
        "manual_verification_reuse": True,
    }
    value["reused_manual_verifications"] = [
        {"id": "manual-check-1", "snapshot_commit": "a" * 40, "verified_on": "2026-11-21"}
    ]
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES),
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": None,
        "stop_reason": "none",
        "latest_recovery": "authorized_reuse",
        "older_recovery_policy": "not_due",
        "older_recovery": "not_due",
        "older_recovery_commit": None,
    }

    payload = reporting.store_receipt(tmp_path, value)
    assert json.loads(payload)["weekly_execution"]["latest_recovery"] == "authorized_reuse"
    assert "full_latest_restore" not in json.loads(payload)["checks"]


def test_new_weekly_receipts_require_current_execution_and_recovery_evidence(tmp_path):
    value = receipt(mode="weekly")
    value["checks"] = {
        "profile_validation": True,
        "destination_validation": True,
        "publication_capability": True,
        "local_snapshot": True,
        "remote_snapshot": True,
        "source_scope_selector": True,
        "source_inventory_complete": True,
        "source_permissions_complete": True,
        "source_exact_byte_captures": True,
        "source_inventory_stable": True,
        "current_source_coverage": True,
        "stored_snapshot_hashes": True,
        "branch_ancestry": True,
        "remote_commit_tree_manifest": True,
        "recovery_policy_satisfied": True,
        "older_recovery_policy_satisfied": True,
        "full_latest_restore": True,
        "full_older_restore": True,
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES),
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": None,
        "stop_reason": "none",
        "latest_recovery": "fresh",
        "older_recovery_policy": "due",
        "older_recovery": "fresh",
        "older_recovery_commit": "b" * 40,
    }

    with pytest.raises(ValueError, match="weekly execution evidence"):
        reporting.store_receipt(tmp_path, receipt(mode="weekly"))

    payload = reporting.store_receipt(tmp_path, value)
    stored_path = tmp_path / "receipts" / "run-1.json"
    assert stored_path.read_bytes() == payload

    incomplete = receipt(2, mode="weekly")
    incomplete.update(
        status="incomplete",
        snapshot_commit=None,
        current_state_complete=False,
        checks={"local_snapshot": False, "remote_snapshot": False},
    )
    incomplete["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES[:5]),
        "last_completed_phase": "candidate_inventory",
        "first_unfinished_phase": "eligibility_selection",
        "stop_reason": "unknown",
        "latest_recovery": "not_attempted",
        "older_recovery_policy": "unknown",
        "older_recovery": "unknown",
        "older_recovery_commit": None,
    }
    reporting.store_receipt(tmp_path, incomplete)


def test_failed_weekly_receipt_can_report_storage_failure_after_recovery(tmp_path):
    value = receipt(mode="weekly") | {"status": "failed", "current_state_complete": False}
    value["checks"] = {
        "profile_validation": True,
        "destination_validation": True,
        "publication_capability": True,
        "local_snapshot": True,
        "remote_snapshot": True,
        "source_scope_selector": True,
        "source_inventory_complete": True,
        "source_permissions_complete": True,
        "source_exact_byte_captures": True,
        "source_inventory_stable": True,
        "current_source_coverage": True,
        "stored_snapshot_hashes": True,
        "branch_ancestry": True,
        "remote_commit_tree_manifest": True,
        "recovery_policy_satisfied": True,
        "older_recovery_policy_satisfied": True,
        "full_latest_restore": True,
        "full_older_restore": True,
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES),
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": None,
        "stop_reason": "receipt_storage",
        "latest_recovery": "fresh",
        "older_recovery_policy": "due",
        "older_recovery": "fresh",
        "older_recovery_commit": "b" * 40,
    }

    payload = reporting.store_receipt(tmp_path, value)

    stored = json.loads(payload)
    assert stored["status"] == "failed"
    assert stored["weekly_execution"]["first_unfinished_phase"] is None
    assert stored["weekly_execution"]["stop_reason"] == "receipt_storage"


@pytest.mark.parametrize(
    ("field", "replacement", "error"),
    [
        ("first_unfinished_phase", "private-record-title", "invalid phase"),
        ("stop_reason", "https://user:secret@example.invalid/path", "invalid stop reason"),
        ("older_recovery_policy", "not_due", "older recovery result does not match"),
        ("latest_recovery", "authorized_reuse", "authorized recovery reuse requires"),
    ],
)
def test_new_weekly_receipts_reject_unproven_or_unbounded_recovery_evidence(
    field, replacement, error, tmp_path,
):
    value = receipt(mode="weekly")
    value["checks"] = {
        "profile_validation": True,
        "destination_validation": True,
        "publication_capability": True,
        "local_snapshot": True,
        "remote_snapshot": True,
        "source_scope_selector": True,
        "source_inventory_complete": True,
        "source_permissions_complete": True,
        "source_exact_byte_captures": True,
        "source_inventory_stable": True,
        "current_source_coverage": True,
        "stored_snapshot_hashes": True,
        "branch_ancestry": True,
        "remote_commit_tree_manifest": True,
        "recovery_policy_satisfied": True,
        "older_recovery_policy_satisfied": True,
        "full_latest_restore": True,
        "full_older_restore": True,
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES),
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": None,
        "stop_reason": "none",
        "latest_recovery": "fresh",
        "older_recovery_policy": "due",
        "older_recovery": "fresh",
        "older_recovery_commit": "b" * 40,
    }
    value["weekly_execution"][field] = replacement
    with pytest.raises(ValueError, match=error):
        reporting.store_receipt(tmp_path, value)


def test_incomplete_receipt_can_record_known_not_due_policy_before_scope(tmp_path):
    value = receipt(mode="weekly") | {
        "status": "incomplete", "snapshot_commit": None, "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": [
            "run_started", "profile_validation", "destination_validation",
            "publication_capability", "older_snapshot_recovery",
        ],
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": "candidate_inventory",
        "stop_reason": "unknown",
        "latest_recovery": "not_attempted",
        "older_recovery_policy": "not_due",
        "older_recovery": "not_due",
        "older_recovery_commit": None,
    }

    payload = reporting.store_receipt(tmp_path, value)
    assert json.loads(payload)["weekly_execution"]["older_recovery"] == "not_due"


def test_due_older_recovery_can_be_unattempted_before_a_target_is_selected(tmp_path):
    value = receipt(mode="weekly") | {
        "status": "incomplete", "snapshot_commit": None, "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": ["run_started"],
        "last_completed_phase": "run_started",
        "first_unfinished_phase": "profile_validation",
        "stop_reason": "profile_or_authority",
        "latest_recovery": "not_attempted",
        "older_recovery_policy": "due",
        "older_recovery": "not_attempted",
        "older_recovery_commit": None,
    }

    payload = reporting.store_receipt(tmp_path, value)
    assert json.loads(payload)["weekly_execution"]["older_recovery_commit"] is None


def test_record_local_gap_can_precede_completed_snapshot_recovery(tmp_path):
    value = receipt(mode="weekly") | {
        "status": "incomplete", "snapshot_commit": "a" * 40,
        "current_state_complete": False,
        "checks": {"local_snapshot": True, "remote_snapshot": True},
        "source_access_limits": ["source_permission_denied:" + "record-0123456789abcdef"],
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": [
            "run_started", "profile_validation", "destination_validation",
            "publication_capability", "candidate_inventory", "eligibility_selection",
            "source_recheck_and_validation", "content_publication_and_readback",
            "latest_snapshot_recovery", "older_snapshot_recovery",
        ],
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": "permissions_and_capture",
        "stop_reason": "permission_or_source_access",
        "latest_recovery": "fresh",
        "older_recovery_policy": "due",
        "older_recovery": "fresh",
        "older_recovery_commit": "b" * 40,
    }

    stored = reporting.store_receipt(tmp_path, value)
    execution = json.loads(stored)["weekly_execution"]
    assert execution["first_unfinished_phase"] == "permissions_and_capture"
    assert execution["latest_recovery"] == "fresh"
    assert execution["older_recovery"] == "fresh"


def test_weekly_addition_coverage_limits_map_to_bounded_codes():
    limits = [
        "Personal-data additions omitted because the current snapshot is not independently verified.",
        "Personal-data additions omitted because prior verified snapshot state is unknown.",
        "Current capture coverage is incomplete because owner-authorized removals were applied.",
        "Current capture coverage is incomplete because required reference gaps remain.",
        "Current capture coverage is incomplete because source selection is incomplete.",
        "Current capture coverage is incomplete because selected records remain stale, blocked, or deferred.",
    ]

    assert reporting.weekly_coverage_codes(limits) == [
        "personal_data_additions_unverified", "prior_snapshot_unknown", "owner_authorized_removals",
        "required_reference_gap", "source_selection_incomplete", "current_source_coverage_incomplete",
    ]
    with pytest.raises(ValueError, match="no bounded weekly code"):
        reporting.weekly_coverage_codes(["unrecognized provider text"])


def test_additions_cli_returns_bounded_weekly_codes_for_unverified_snapshot(tmp_path):
    input_path = tmp_path / "additions.json"
    input_path.write_text(json.dumps({
        "prior_snapshot": {"state": "unknown"},
        "current_snapshot": {"state": "unverified"},
        "included_records": [],
        "authorization_results": [],
    }), encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / "reporting.py"), "--derive-additions",
         str(input_path), "--weekly-diagnostic-codes"],
        capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    output = json.loads(completed.stdout)
    assert output["weekly_coverage_codes"] == ["personal_data_additions_unverified"]
    assert "Personal-data additions omitted because the current snapshot is not independently verified." in output["coverage_limits"]


def test_checkpoint_persistence_failure_has_a_bounded_weekly_diagnostic(tmp_path):
    value = receipt(mode="weekly") | {
        "status": "incomplete", "snapshot_commit": None, "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "coverage_limits": ["checkpoint_persistence_unconfirmed"],
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": ["run_started"],
        "last_completed_phase": "run_started",
        "first_unfinished_phase": "profile_validation",
        "stop_reason": "unknown",
        "latest_recovery": "not_attempted",
        "older_recovery_policy": "unknown",
        "older_recovery": "unknown",
        "older_recovery_commit": None,
    }

    payload = reporting.store_receipt(tmp_path, value)
    assert json.loads(payload)["coverage_limits"] == ["checkpoint_persistence_unconfirmed"]


def test_weekly_execution_v3_records_profile_and_publication_gate_separately(tmp_path):
    value = receipt(mode="weekly") | {
        "run_id": "weekly-v3-inventory-only",
        "status": "incomplete",
        "snapshot_commit": None,
        "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "coverage_limits": ["eligibility_incomplete"],
    }
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": [
            "run_started", "profile_validation", "destination_validation",
            "publication_capability", "candidate_inventory",
        ],
        "last_completed_phase": "candidate_inventory",
        "first_unfinished_phase": "eligibility_selection",
        "stop_reason": "unknown",
        "latest_recovery": "not_attempted",
        "older_recovery_policy": "unknown",
        "older_recovery": "unknown",
        "older_recovery_commit": None,
    }

    stored = reporting.store_receipt(tmp_path, value)

    result = json.loads(stored)
    assert result["weekly_execution"]["version"] == 3
    assert result["weekly_execution"]["first_unfinished_phase"] == "eligibility_selection"
    assert "profile_validation" in result["weekly_execution"]["completed_phases"]
    assert "publication_capability" in result["weekly_execution"]["completed_phases"]


def test_historical_weekly_v2_receipt_remains_readable_without_rewrite(tmp_path):
    value = receipt(mode="weekly") | {
        "run_id": "historical-weekly-v2",
        "status": "incomplete",
        "snapshot_commit": None,
        "current_state_complete": False,
        "checks": {"local_snapshot": False, "remote_snapshot": False},
        "weekly_execution": {
            "version": 2,
            "completed_phases": ["run_started", "candidate_inventory"],
            "last_completed_phase": "candidate_inventory",
            "first_unfinished_phase": "profile_and_lock",
            "stop_reason": "unknown",
            "latest_recovery": "not_attempted",
            "older_recovery_policy": "unknown",
            "older_recovery": "unknown",
            "older_recovery_commit": None,
        },
    }
    path = tmp_path / "receipts" / "historical-weekly-v2.json"
    path.parent.mkdir(parents=True)
    original = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    path.write_bytes(original)

    loaded = reporting.load_receipts(tmp_path)

    assert loaded == [value]
    assert path.read_bytes() == original


def test_manual_reuse_is_bound_to_each_recovered_snapshot_commit(tmp_path):
    value = receipt(mode="weekly")
    value["checks"].update({
        "source_scope_selector": True, "source_inventory_complete": True,
        "source_permissions_complete": True, "source_exact_byte_captures": True,
        "source_inventory_stable": True, "current_source_coverage": True,
        "stored_snapshot_hashes": True, "branch_ancestry": True,
        "remote_commit_tree_manifest": True, "recovery_policy_satisfied": True,
        "older_recovery_policy_satisfied": True, "manual_verification_reuse": True,
    })
    value["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES),
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": None, "stop_reason": "none",
        "latest_recovery": "authorized_reuse", "older_recovery_policy": "due",
        "older_recovery": "authorized_reuse", "older_recovery_commit": "b" * 40,
    }
    value["reused_manual_verifications"] = [
        {"id": "manual-check-1", "snapshot_commit": "a" * 40, "verified_on": "2026-11-21"},
        {"id": "manual-check-1", "snapshot_commit": "b" * 40, "verified_on": "2026-11-21"},
    ]
    assert reporting.store_receipt(tmp_path, value)

    mismatch = copy.deepcopy(value)
    mismatch["reused_manual_verifications"][1]["snapshot_commit"] = "c" * 40
    mismatch["run_id"] = "run-2"
    with pytest.raises(ValueError, match="must match recovered snapshots"):
        reporting.store_receipt(tmp_path, mismatch)


@pytest.mark.parametrize("value", [
    "provider_error:https://private.example.invalid/path?X-Amz-Signature=secret",
    "source_access:records/private-title.md",
    "authorization:Bearer private-token",
])
def test_new_weekly_diagnostics_reject_provider_metadata_and_source_details(value, tmp_path):
    receipt_value = receipt(mode="weekly")
    receipt_value.update(
        status="incomplete", snapshot_commit=None, current_state_complete=False,
        checks={"local_snapshot": False, "remote_snapshot": False},
    )
    receipt_value["unrecoverable_gaps"] = [value]
    receipt_value["weekly_execution"] = {
        "version": 3,
        "completed_phases": list(reporting.WEEKLY_PHASES[:7]) + ["older_snapshot_recovery"],
        "last_completed_phase": "older_snapshot_recovery",
        "first_unfinished_phase": "source_recheck_and_validation",
        "stop_reason": "permission_or_source_access", "latest_recovery": "not_attempted",
        "older_recovery_policy": "not_due", "older_recovery": "not_due",
        "older_recovery_commit": None,
    }
    with pytest.raises(ValueError, match="bounded diagnostic code"):
        reporting.store_receipt(tmp_path, receipt_value)


def test_reporting_readback_error_does_not_erase_verified_content_receipt(tmp_path):
    value = receipt()
    reporting.store_receipt(tmp_path, value)
    reporting.process(tmp_path, write=True)
    (tmp_path / "README.md").write_text("stale reporting block", encoding="utf-8")

    with pytest.raises(ValueError, match="README status block is missing or stale"):
        reporting.process(tmp_path)

    assert reporting.load_receipts(tmp_path)[0]["snapshot_commit"] == value["snapshot_commit"]


def test_weekly_checkpoints_are_atomic_bounded_progress_separate_from_receipts(tmp_path):
    first = {
        "version": 3, "run_id": "weekly-attempt-1",
        "last_completed_phase": "latest_snapshot_recovery",
        "completed_phases": [
            "run_started", "profile_validation", "destination_validation",
            "publication_capability", "candidate_inventory",
            "source_recheck_and_validation", "latest_snapshot_recovery",
        ],
        "observed_branch_head": "a" * 40,
        "recorded_at": "2026-11-22T17:00:00Z",
    }
    payload = reporting.store_weekly_checkpoint(tmp_path, first)
    checkpoint = tmp_path / "checkpoints" / "weekly-attempt-1.json"
    assert checkpoint.read_bytes() == payload
    first_receipt = receipt(mode="weekly") | {"run_id": "weekly-attempt-1"}
    first_receipt["status"] = "incomplete"
    first_receipt["current_state_complete"] = False
    first_receipt["snapshot_commit"] = None
    first_receipt["checks"] = {"local_snapshot": False, "remote_snapshot": False}
    first_receipt["weekly_execution"] = {
        "version": 3,
        "completed_phases": first["completed_phases"],
        "last_completed_phase": "latest_snapshot_recovery",
        "first_unfinished_phase": "eligibility_selection", "stop_reason": "unknown",
        "latest_recovery": "fresh", "older_recovery_policy": "unknown",
        "older_recovery": "unknown", "older_recovery_commit": None,
    }
    finalized = reporting.store_receipt(tmp_path, first_receipt)

    advanced = first | {
        "last_completed_phase": "older_snapshot_recovery",
        "completed_phases": first["completed_phases"] + ["older_snapshot_recovery"],
        "recorded_at": "2026-11-22T17:01:00Z",
    }
    reporting.store_weekly_checkpoint(tmp_path, advanced)
    assert checkpoint.read_bytes() != payload
    assert (tmp_path / "receipts" / "weekly-attempt-1.json").read_bytes() == finalized

    new_run = advanced | {
        "run_id": "weekly-attempt-2", "last_completed_phase": "run_started",
        "completed_phases": ["run_started"], "recorded_at": "2026-11-22T17:02:00Z",
    }
    reporting.store_weekly_checkpoint(tmp_path, new_run)
    assert json.loads(checkpoint.read_text(encoding="utf-8"))["run_id"] == "weekly-attempt-1"
    assert json.loads((tmp_path / "checkpoints" / "weekly-attempt-2.json").read_text())[
        "last_completed_phase"
    ] == "run_started"


def test_weekly_checkpoint_rejects_unbounded_data_and_regression(tmp_path):
    value = {
        "version": 3, "run_id": "weekly-attempt",
        "last_completed_phase": "source_recheck_and_validation",
        "completed_phases": ["run_started", "profile_validation", "candidate_inventory",
                             "eligibility_selection", "source_recheck_and_validation"],
        "observed_branch_head": "a" * 40,
        "recorded_at": "2026-11-22T17:00:00Z",
    }
    reporting.store_weekly_checkpoint(tmp_path, value)
    with pytest.raises(ValueError, match="cannot discard completed phases"):
        reporting.store_weekly_checkpoint(tmp_path, value | {
            "last_completed_phase": "candidate_inventory",
            "completed_phases": ["run_started", "profile_validation", "candidate_inventory"],
        })
    with pytest.raises(ValueError, match="completed_phases are invalid"):
        reporting.store_weekly_checkpoint(tmp_path, value | {
            "completed_phases": value["completed_phases"] + ["private source title"],
        })


def test_weekly_checkpoint_cli_persists_to_fallback_and_confirms_readback(tmp_path):
    input_path = tmp_path / "checkpoint.json"
    input_path.write_text(json.dumps({
        "version": 3, "run_id": "weekly-cli-attempt",
        "last_completed_phase": "profile_validation",
        "completed_phases": ["run_started", "profile_validation"],
        "observed_branch_head": "a" * 40,
        "recorded_at": "2026-11-22T17:00:00Z",
    }), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / "reporting.py"), str(tmp_path / "fallback"),
         "--store-weekly-checkpoint", str(input_path)],
        capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["readback"] == "verified"
    saved = tmp_path / "fallback" / "checkpoints" / "weekly-cli-attempt.json"
    assert json.loads(saved.read_text(encoding="utf-8"))["run_id"] == "weekly-cli-attempt"


def older_drill_receipt():
    value = successful_weekly_v2_receipt()
    value["checks"]["full_older_restore"] = True
    value["weekly_execution"].update(
        version=3,
        completed_phases=list(reporting.WEEKLY_PHASES),
        older_recovery_policy="due",
        older_recovery="fresh",
        older_recovery_commit="b" * 40,
    )
    return value


def resolve_older_drill(tmp_path, *, started_at="2026-09-08T01:01:00Z", **overrides):
    packet = {
        "policy": {
            "version": 1,
            "interval_days": 7,
            "first_due_at": "2026-09-03T00:00:00Z",
            "minimum_snapshot_age_days": 1,
            "allow_authorized_reuse": False,
        },
        "started_at": started_at,
        "history_complete": True,
        "receipts": [older_drill_receipt()],
        "latest_snapshot_commit": "a" * 40,
        "snapshots_complete": True,
        "snapshots": [
            {"commit": "a" * 40, "committed_at": "2026-09-07T00:00:00Z"},
            {"commit": "b" * 40, "committed_at": "2026-09-06T00:00:00Z"},
            {"commit": "c" * 40, "committed_at": "2026-09-05T00:00:00Z"},
        ],
    } | overrides
    path = tmp_path / "older-drill.json"
    path.write_text(json.dumps(packet), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "resolve_older_drill.py"), str(path)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_older_drill_resolves_utc_boundary_and_selects_earlier_snapshot(tmp_path):
    before = resolve_older_drill(tmp_path, started_at="2026-09-07T21:00:59-04:00")
    assert before["decision"]["policy"] == "not_due"
    assert before["target_commit"] is None

    due = resolve_older_drill(tmp_path)
    assert due["decision"]["policy"] == "due"
    assert due["decision"]["due_at"] == "2026-09-08T01:01:00Z"
    assert due["decision"]["prior_drill"]["run_id"] == "run-1"
    assert due["target_commit"] == "b" * 40


def test_older_drill_unknown_and_missing_target_are_distinct(tmp_path):
    assert resolve_older_drill(tmp_path, policy=None)["decision"]["basis"] == "missing_policy"
    unknown = resolve_older_drill(tmp_path, history_complete=False)
    assert unknown["decision"]["policy"] == "unknown"
    assert unknown["decision"]["basis"] == "history_unconfirmed"
    no_target = resolve_older_drill(tmp_path, snapshots=[])
    assert no_target["decision"]["policy"] == "due"
    assert no_target["target_status"] == "no_eligible_snapshot"
    partial = resolve_older_drill(tmp_path, snapshots_complete=False)
    assert partial["target_status"] == "history_unconfirmed"


def test_older_drill_deduplicates_receipts_but_rejects_conflicting_copies(tmp_path):
    drill = older_drill_receipt()
    same = resolve_older_drill(tmp_path, receipts=[drill, copy.deepcopy(drill)])
    assert same["decision"]["policy"] == "due"
    conflicting = drill | {"ended_at": "2026-09-01T02:00:00Z"}
    result = resolve_older_drill(tmp_path, receipts=[drill, conflicting])
    assert result["decision"]["basis"] == "history_unconfirmed"
    assert result["target_commit"] is None


def test_older_drill_counts_only_completed_drills_allowed_by_policy(tmp_path):
    latest_only = successful_weekly_v2_receipt() | {"run_id": "latest-only"}
    latest_only["weekly_execution"].update(
        version=3, completed_phases=list(reporting.WEEKLY_PHASES),
    )
    reused = older_drill_receipt() | {"run_id": "older-reuse"}
    reused["weekly_execution"]["older_recovery"] = "authorized_reuse"
    del reused["checks"]["full_older_restore"]
    reused["checks"]["manual_verification_reuse"] = True
    reused["reused_manual_verifications"] = [
        {"id": "approved-binary", "snapshot_commit": "b" * 40, "verified_on": "2026-09-01"},
    ]
    skipped = resolve_older_drill(tmp_path, receipts=[latest_only, reused])
    assert skipped["decision"]["basis"] == "first_drill"
    assert skipped["decision"]["due_at"] == "2026-09-03T00:00:00Z"
    approved = resolve_older_drill(
        tmp_path, receipts=[latest_only, reused],
        policy={"version": 1, "interval_days": 14, "first_due_at": "2026-09-03T00:00:00Z",
                "minimum_snapshot_age_days": 1, "allow_authorized_reuse": True},
    )
    assert approved["decision"]["policy"] == "not_due"
    assert approved["decision"]["prior_drill"]["result"] == "authorized_reuse"
    assert approved["decision"]["due_at"] == "2026-09-15T01:01:00Z"


def test_new_weekly_receipt_validates_older_drill_decision(tmp_path):
    value = older_drill_receipt()
    value["started_at"] = "2026-09-08T01:01:00Z"
    value["ended_at"] = "2026-09-08T01:02:00Z"
    value["older_drill_decision"] = resolve_older_drill(tmp_path)["decision"]
    reporting.validate_new_weekly_receipt(value)

    value["older_drill_decision"]["due_at"] = "2026-09-09T01:01:00Z"
    with pytest.raises(ValueError, match="conflicts with its due time"):
        reporting.validate_new_weekly_receipt(value)


class WeeklyBroker:
    def __init__(self, root, mode="dry-run"):
        self.root = root
        self.current = self.call("--start", "test-weekly-run", "--mode", mode)

    def call(self, *args, allow_error=False):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "weekly_runner.py"), str(self.root), *args],
            capture_output=True, check=False,
        )
        if allow_error:
            return result
        assert result.returncode == 0, result.stderr.decode()
        return json.loads(result.stdout)

    def submit(self, expected, evidence=None, *, outcome="complete", allow_error=False,
               checkpoint_readback=True, reason=None):
        assert self.current["request"]["action"] == expected
        response = {
            "action": expected, "run_id": self.current["run_id"],
            "sequence": self.current["sequence"], "outcome": outcome,
            "evidence": evidence or {}, "checkpoint_readback": checkpoint_readback,
        }
        if reason is not None:
            response["reason"] = reason
        path = self.root / "broker-result.json"
        path.write_text(json.dumps(response), encoding="utf-8")
        result = self.call("--submit", str(path), allow_error=allow_error)
        if not allow_error:
            self.current = result
        return result


RUNNER_DESTINATION = {"repository": "fixture/backup", "branch": "main"}
RUNNER_HEAD = "a" * 40


def bootstrap_runner(tmp_path, mode="dry-run", *, capable=True, reuse=False, policy=None):
    broker = WeeklyBroker(tmp_path / "run", mode)
    stage = tmp_path / "snapshot"
    manifest = snapshot(stage)
    reporting.process(stage, write=True)
    ids = [{key: record[key] for key in reporting.SOURCE_IDENTITY} for record in manifest["records"]]
    if reuse:
        binary = manifest["records"][1]
        approval = reuse_approval(binary)
    broker.submit("profile_validation", {
        "profile_identity": ids[0], "destination": RUNNER_DESTINATION,
        "older_snapshot_recovery": policy if policy is not None else {
            "version": 1, "interval_days": 7, "first_due_at": "2000-01-01T00:00:00Z" if reuse else "2099-01-01T00:00:00Z",
            "minimum_snapshot_age_days": 1, "allow_authorized_reuse": False,
        },
    })
    broker.submit("destination_validation", {
        "private_and_pinned": True, "head": RUNNER_HEAD,
        "destination": RUNNER_DESTINATION, "indexed_identities": ids,
        "indexed_profile_identity": ids[0],
        "manual_remote_verifications": [approval] if reuse else [],
    })
    assert broker.current["request"]["allow_probe"] is False
    broker.submit("publication_capability", {
        "conditional_non_forced": True, "head": RUNNER_HEAD, "probe_writes": False,
    }, outcome="complete" if capable else "blocked")
    packet = {
        "schema_version": 1, "profile": ids[0], "canonical_records": [],
        "canonical_mentions": [], "excluded": [], "candidates": ids,
        "candidate_enumeration": {"complete": True, "gaps": []},
        "user_designations": [
            item | {"designation_reference": "approved-support"} for item in ids[1:]
        ],
    }
    return broker, stage, ids, packet


def runner_receipt_draft():
    value = successful_weekly_v2_receipt()
    value["checks"].pop("full_older_restore", None)
    value["checks"]["full_latest_restore"] = True
    # Use the run start instant to avoid depending on wall-clock normalization.
    value["ended_at"] = "2098-01-01T00:00:00Z"
    return value


@pytest.mark.parametrize("conflict_at", ["pinned_index", "selector", "partial_inventory", "disposition"])
def test_weekly_profile_conflict_blocks_writes_and_preserves_recovery(
        tmp_path, conflict_at, extracted_record_backup_skill, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "SCRIPTS", extracted_record_backup_skill / "scripts")
    if conflict_at == "pinned_index":
        broker = WeeklyBroker(tmp_path / "run", "publish")
        stage = tmp_path / "snapshot"
        manifest = snapshot(stage)
        reporting.process(stage, write=True)
        ids = [{key: row[key] for key in reporting.SOURCE_IDENTITY} for row in manifest["records"]]
        live_profile = ids[0] | {"source_container": "current-profile-container"}
        broker.submit("profile_validation", {
            "profile_identity": live_profile, "destination": RUNNER_DESTINATION,
        })
        broker.submit("destination_validation", {
            "private_and_pinned": True, "head": RUNNER_HEAD, "destination": RUNNER_DESTINATION,
            "indexed_identities": ids, "indexed_profile_identity": ids[0],
        })
        unfinished = "destination_validation"
    else:
        broker, stage, ids, packet = bootstrap_runner(tmp_path, mode="publish")
        wrong_profile = ids[0] | {"source_container": "generic-library"}
        if conflict_at in {"selector", "partial_inventory"}:
            packet.update(profile=wrong_profile, candidates=[wrong_profile, *ids[1:]])
            if conflict_at == "partial_inventory":
                packet["candidate_enumeration"] = {
                    "complete": False,
                    "gaps": [{"boundary": "fixture", "reason": "pagination-incomplete"}],
                }
            broker.submit("candidate_inventory", {"scope_packet": packet})
            unfinished = "candidate_inventory" if conflict_at == "partial_inventory" else "eligibility_selection"
        else:
            broker.submit("candidate_inventory", {"scope_packet": packet})
            broker.submit("permissions_and_capture", {"dispositions": [
                {"identity": identity, "status": "unchanged"}
                for identity in [wrong_profile, *ids[1:]]
            ]})
            unfinished = "permissions_and_capture"

    assert broker.current["request"]["action"] == "latest_snapshot_recovery"
    broker.submit("latest_snapshot_recovery", {
        "commit": RUNNER_HEAD, "snapshot_root": str(stage),
        "mappings_verified": True, "result": "fresh",
    })
    broker.submit("older_policy", {"history_complete": True, "receipts": []})
    broker.submit("finalize_receipt", runner_receipt_draft())
    request = broker.current["request"]
    assert request["action"] == "fallback_readback"
    assert request["allow_git_write"] is False
    journal = request["receipt"]["weekly_execution"]
    assert journal["stop_reason"] == "profile_identity_conflict"
    assert journal["first_unfinished_phase"] == unfinished
    assert journal["latest_recovery"] == "fresh"
    payload = reporting.store_receipt(tmp_path / "fallback", request["receipt"])
    broker.submit("fallback_readback", {"receipt_sha256": hashlib.sha256(payload).hexdigest()})
    assert broker.current["request"]["action"] == "done"
    assert broker.current["request"]["receipt_persisted"] is True
    assert broker.current["request"]["github_readback"] is None
    assert broker.current["request"]["reason"] == "profile_identity_conflict"


def test_denied_profile_read_is_distinct_from_verified_identity_conflict(
        tmp_path, extracted_record_backup_skill, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "SCRIPTS", extracted_record_backup_skill / "scripts")
    broker = WeeklyBroker(tmp_path / "run", "publish")
    broker.submit("profile_validation", outcome="blocked", reason="permission_or_source_access")

    assert broker.current["request"]["action"] == "finalize_receipt"
    broker.submit("finalize_receipt", runner_receipt_draft())
    request = broker.current["request"]

    assert request["action"] == "fallback_readback"
    assert request["allow_git_write"] is False
    assert request["receipt"]["weekly_execution"]["first_unfinished_phase"] == "profile_validation"
    assert request["receipt"]["weekly_execution"]["stop_reason"] == "permission_or_source_access"
    assert set(request["receipt"]["record_backup_component"]) == {"version", "bumped_at"}
    assert request["receipt"]["checks"]["profile_validation"] is False
    assert request["receipt"]["weekly_execution"]["latest_recovery"] == "not_attempted"

    payload = reporting.store_receipt(tmp_path / "fallback", request["receipt"])
    broker.submit("fallback_readback", {"receipt_sha256": hashlib.sha256(payload).hexdigest()})
    assert broker.current["request"]["action"] == "done"
    assert broker.current["request"]["receipt_persisted"] is True
    assert broker.current["request"]["github_readback"] is None
    assert broker.current["request"].get("reason") != "profile_identity_conflict"


@pytest.mark.parametrize("baseline", ["empty", "same_id_in_other_scope", "unconfirmed_profile"])
def test_weekly_checks_only_the_pinned_profile_entry(tmp_path, baseline):
    broker = WeeklyBroker(tmp_path / "run", "publish")
    profile = {
        "source_provider": "library", "source_container": "personal",
        "source_id": "profile",
    }
    broker.submit("profile_validation", {
        "profile_identity": profile, "destination": RUNNER_DESTINATION,
    })
    evidence = {
        "private_and_pinned": True, "head": RUNNER_HEAD, "destination": RUNNER_DESTINATION,
        "indexed_identities": [],
    }
    if baseline != "empty":
        evidence["indexed_identities"] = [profile, profile | {"source_container": "another-scope"}]
    if baseline == "same_id_in_other_scope":
        evidence["indexed_profile_identity"] = profile
    broker.submit("destination_validation", evidence)
    next_action = "candidate_inventory" if baseline == "unconfirmed_profile" else "publication_capability"
    assert broker.current["request"]["action"] == next_action


def finish_runner_recovery(broker, stage):
    broker.submit("latest_snapshot_recovery", {
        "commit": RUNNER_HEAD, "result": "fresh",
        "mappings_verified": True, "snapshot_root": str(stage),
    })
    broker.submit("older_policy", {"history_complete": True, "receipts": []})


def test_weekly_runner_routes_scope_staging_recovery_and_receipt_without_writes(tmp_path):
    broker, stage, ids, packet = bootstrap_runner(tmp_path)
    skipped = broker.current["request"]["action"]
    assert skipped == "candidate_inventory"
    response = broker.root / "early.json"
    response.write_text(json.dumps({
        "action": "finalize_receipt", "run_id": broker.current["run_id"],
        "sequence": broker.current["sequence"], "outcome": "complete",
        "evidence": runner_receipt_draft(),
    }), encoding="utf-8")
    assert broker.call("--submit", str(response), allow_error=True).returncode == 2
    assert broker.call() == broker.current

    broker.submit("candidate_inventory", {"scope_packet": packet})
    assert broker.current["checkpoint"]["completed_phases"][-2:] == [
        "candidate_inventory", "eligibility_selection",
    ]
    assert len(broker.current["request"]["selection"]["selected"]) == 3
    dispositions = [{"identity": item, "status": "unchanged"} for item in ids]
    broker.submit("permissions_and_capture", {"dispositions": dispositions},
                  checkpoint_readback=False)
    broker.submit("source_recheck_and_validation", {
        "expected_head": RUNNER_HEAD, "rechecked": True, "snapshot_root": str(stage),
        "content_change": False,
    })
    assert broker.current["request"]["allow_git_write"] is False
    broker.submit("content_publication_and_readback", {"commit": RUNNER_HEAD, "matched": True})
    finish_runner_recovery(broker, stage)
    broker.submit("finalize_receipt", runner_receipt_draft())
    request = broker.current["request"]
    assert request["receipt"]["status"] == "verified-no-change"
    assert request["receipt"]["weekly_execution"]["older_recovery"] == "not_due"
    assert request["receipt"]["coverage_limits"] == ["checkpoint_persistence_unconfirmed"]
    assert request["allow_git_write"] is False
    exact = broker.call("--receipt-bytes", allow_error=True)
    assert hashlib.sha256(exact.stdout).hexdigest() == request["receipt_sha256"]
    assert broker.submit("fallback_readback", {"receipt_sha256": "wrong"}, allow_error=True).returncode == 2
    broker.submit("fallback_readback", {"receipt_sha256": request["receipt_sha256"]})
    assert broker.current["request"] == {
        "action": "done", "fallback_readback": True, "github_readback": None,
        "publication_record_readback": None, "audit_status": "verified-no-change",
        "receipt_persisted": True, "status": "verified-no-change",
    }


def test_weekly_runner_retains_partial_scope_and_continues_without_publication(tmp_path):
    broker, stage, ids, packet = bootstrap_runner(tmp_path, "publish", capable=False)
    # Incomplete enumeration leaves old records unresolved, even if a subset matched.
    packet["candidate_enumeration"] = {
        "complete": False, "gaps": [{"boundary": "root", "reason": "pagination-incomplete"}],
    }
    packet["user_designations"].pop()
    broker.submit("candidate_inventory", {"scope_packet": packet})
    assert broker.current["request"]["selection"]["complete"] is False
    wrong = [{"identity": item, "status": "unchanged"} for item in ids[:2]]
    wrong += [{"identity": ids[2], "status": "retained-out-of-scope"}]
    assert broker.submit("permissions_and_capture", {"dispositions": wrong},
                         allow_error=True).returncode == 2
    wrong[-1]["status"] = "unresolved"
    broker.submit("permissions_and_capture", {"dispositions": wrong})
    broker.submit("source_recheck_and_validation", {
        "expected_head": RUNNER_HEAD, "rechecked": True, "snapshot_root": str(stage),
        "content_change": False,
    })
    broker.submit("content_publication_and_readback", {"commit": RUNNER_HEAD, "matched": True})
    finish_runner_recovery(broker, stage)
    draft = runner_receipt_draft()
    draft["checks"]["publication_capability"] = False
    broker.submit("finalize_receipt", draft)
    request = broker.current["request"]
    execution = request["receipt"]["weekly_execution"]
    assert request["receipt"]["status"] == "incomplete"
    assert execution["first_unfinished_phase"] == "publication_capability"
    assert execution["latest_recovery"] == "fresh"
    assert execution["older_recovery"] == "not_due"
    broker.submit("fallback_readback", {"receipt_sha256": request["receipt_sha256"]})
    assert broker.current["request"]["action"] == "done"


def test_weekly_runner_preserves_checkpoint_after_invalid_selector_and_attempts_recovery(tmp_path):
    broker, stage, _, packet = bootstrap_runner(tmp_path)
    broker.submit("candidate_inventory", {"scope_packet": packet | {"schema_version": 2}})
    assert "eligibility_selection" not in broker.current["checkpoint"]["completed_phases"]
    assert broker.call() == broker.current

    finish_runner_recovery(broker, stage)
    broker.submit("finalize_receipt", runner_receipt_draft())
    assert broker.current["request"]["receipt"]["status"] == "incomplete"
    broker.submit("fallback_readback", outcome="blocked")
    assert broker.current["request"]["status"] == "failed"
    assert broker.current["request"]["reason"] == "receipt_storage"


def test_weekly_runner_conditional_receipt_publication_and_exact_retry(tmp_path):
    broker, stage, ids, packet = bootstrap_runner(tmp_path, "publish")
    broker.submit("candidate_inventory", {"scope_packet": packet})
    broker.submit("permissions_and_capture", {
        "dispositions": [{"identity": item, "status": "unchanged"} for item in ids],
    })
    assert broker.call("--submit", str(broker.root / "broker-result.json")) == broker.current
    broker.submit("source_recheck_and_validation", {
        "expected_head": RUNNER_HEAD, "rechecked": True, "snapshot_root": str(stage),
        "content_change": False,
    })
    assert broker.current["request"]["allow_git_write"] is False
    broker.submit("content_publication_and_readback", {"commit": RUNNER_HEAD, "matched": True})
    finish_runner_recovery(broker, stage)
    broker.submit("finalize_receipt", runner_receipt_draft())
    broker.submit("fallback_readback", outcome="blocked")
    request = broker.current["request"]
    assert request["allow_git_write"] is True
    assert request["expected_head"] == RUNNER_HEAD
    evidence = {
        "receipt_sha256": request["receipt_sha256"], "reporting_commit": "c" * 40,
        "readme_sha256": "d" * 64, "readback_reference": "synthetic-github-read",
        "content_and_readme_verified": True,
    }
    wrong = broker.submit("github_readback", evidence | {"parent": "b" * 40}, allow_error=True)
    assert wrong.returncode == 2
    assert broker.call() == broker.current
    broker.submit("github_readback", evidence | {"parent": RUNNER_HEAD})
    record = broker.current["request"]
    assert record["record"]["operational_commit"] == "c" * 40
    broker.submit("publication_record_readback", {"record_sha256": record["record_sha256"]})
    assert broker.current["request"]["receipt_persisted"] is True
    assert broker.current["request"]["status"] == "verified-no-change"


def reuse_approval(binary):
    fields = (*reporting.SOURCE_IDENTITY, "repository_path", "sha256", "byte_size")
    return {key: binary[key] for key in fields} | {
        "id": "approved-binary", "basis": "user-reported-github-raw-download",
        "reuse_policy": "until-identity-version-or-content-changes", "revoked": False,
        "destination": RUNNER_DESTINATION, "remote_blob_id": "e" * 40,
        "verified_by": "fixture owner", "evidence_reference": "fixture-readback",
        "verified_on": "2000-01-01",
    }


@pytest.mark.parametrize("branch_race", [True, False])
def test_weekly_runner_reports_incomplete_delivery_separately_from_local_receipt(tmp_path, branch_race):
    broker, stage, ids, packet = bootstrap_runner(tmp_path, "publish")
    broker.submit("candidate_inventory", {"scope_packet": packet})
    broker.submit("permissions_and_capture", {
        "dispositions": [{"identity": item, "status": "unchanged"} for item in ids],
    })
    broker.submit("source_recheck_and_validation", {
        "expected_head": RUNNER_HEAD, "rechecked": True, "snapshot_root": str(stage),
        "content_change": False,
    })
    if branch_race:
        path = broker.root / "stale.json"
        path.write_text(json.dumps({
            "action": "content_publication_and_readback", "run_id": broker.current["run_id"],
            "sequence": broker.current["sequence"], "outcome": "blocked", "reason": "branch_race",
        }), encoding="utf-8")
        broker.current = broker.call("--submit", str(path))
    else:
        broker.submit("content_publication_and_readback", {"commit": RUNNER_HEAD, "matched": True})
    finish_runner_recovery(broker, stage)
    broker.submit("finalize_receipt", runner_receipt_draft())
    broker.submit("fallback_readback", {"receipt_sha256": broker.current["request"]["receipt_sha256"]})
    if not branch_race:
        broker.submit("github_readback", outcome="blocked")
    result = broker.current["request"]
    assert result["action"] == "done"
    assert result["receipt_persisted"] is True
    assert result["status"] == "incomplete"
    assert result["reason"] == "publication_pending"
    assert result["audit_status"] == ("incomplete" if branch_race else "verified-no-change")


def test_weekly_runner_preserves_older_reuse_evidence_when_latest_drill_is_blocked(tmp_path):
    broker, stage, ids, packet = bootstrap_runner(tmp_path, reuse=True)
    binary = json.loads((stage / "backup-index.json").read_bytes())["records"][1]
    broker.submit("candidate_inventory", {"scope_packet": packet})
    broker.submit("permissions_and_capture", {
        "dispositions": [
            {"identity": item, "status": "unchanged", "source_evidence": binary if item == ids[1] else None}
            for item in ids
        ],
    })
    broker.submit("source_recheck_and_validation", {
        "expected_head": RUNNER_HEAD, "rechecked": True, "snapshot_root": str(stage),
        "content_change": False,
    })
    broker.submit("content_publication_and_readback", {"commit": RUNNER_HEAD, "matched": True})
    broker.submit("latest_snapshot_recovery", outcome="blocked")
    broker.submit("older_policy", {"history_complete": True, "receipts": []})
    older = "b" * 40
    broker.submit("older_target_history", {
        "snapshots_complete": True, "snapshots": [{"commit": older, "committed_at": "2000-01-01T00:00:00Z"}],
    })
    entry = reuse_approval(binary)
    packet = {
        "commit": older, "result": "authorized_reuse",
        "mappings_verified": True, "snapshot_root": str(stage),
        "reuse_packets": [{
            "entry": entry, "snapshot_commit": older, "record": binary,
            "remote_blob_id": entry["remote_blob_id"],
        }],
    }
    rejected = copy.deepcopy(packet)
    rejected["reuse_packets"][0]["entry"]["id"] = "not-pinned-in-approvals"
    assert broker.submit("older_snapshot_recovery", rejected, allow_error=True).returncode == 2
    broker.submit("older_snapshot_recovery", packet)
    draft = runner_receipt_draft()
    draft["checks"].update(local_snapshot=False, remote_snapshot=False)
    broker.submit("finalize_receipt", draft)
    result = broker.current["request"]
    assert result["receipt"]["status"] == "incomplete"
    assert result["receipt"]["weekly_execution"]["latest_recovery"] == "incomplete"
    assert result["receipt"]["weekly_execution"]["older_recovery"] == "authorized_reuse"
    payload = reporting.store_receipt(tmp_path / "fallback", result["receipt"])
    broker.submit("fallback_readback", {"receipt_sha256": hashlib.sha256(payload).hexdigest()})
    assert broker.current["request"]["status"] == "incomplete"


@pytest.mark.parametrize("mode", ["dry-run", "publish"])
def test_weekly_runner_gates_independent_repair_and_preserves_denied_bytes(tmp_path, mode):
    spec = importlib.util.spec_from_file_location(
        "coverage_fixture", Path(__file__).with_name("test_record_backup_capture_coverage.py"),
    )
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    profile = fixture.PROFILE | {"_test_bytes": fixture.PROFILE_BYTES}
    old = fixture.record("denied", "records/denied.md", b"prior", version=7) | {"_test_bytes": b"prior"}
    new = fixture.record("added", "records/added.md", b"new", version=2) | {"_test_bytes": b"new"}
    denied_update = fixture.record("denied", "records/denied.md", b"blocked", version=8) | {
        "_test_bytes": b"blocked",
    }
    ids = [fixture.identity(record) for record in (profile, old, new)]
    denied = fixture.action(old, "stale-retained", permission="denied", reason="permission-denied") | {
        "observed_source_version": 7,
    }
    actions = [fixture.profile_action(), denied, fixture.action(new, "captured")]
    safe = fixture.transition(
        tmp_path / "safe", baseline_records=[profile, old], proposed_records=[profile, old, new],
        selected=ids, actions=actions,
    )
    contradictory = fixture.transition(
        tmp_path / "contradictory", baseline_records=[profile, old],
        proposed_records=[profile, denied_update, new], selected=ids,
        actions=[actions[0], fixture.action(denied_update, "captured"), actions[2]],
    )

    repo = tmp_path / "git"
    repo.mkdir()

    def git(*args, allow_failure=False):
        result = subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Backup Fixture",
             "-c", "user.email=fixture@example.invalid", *args],
            capture_output=True, text=True, check=not allow_failure,
        )
        return result.returncode if allow_failure else result.stdout.strip()

    def put_tree(root):
        for path in root.rglob("*"):
            if path.is_file():
                target = repo / path.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(path.read_bytes())
        git("add", "--", "records", "backup-index.json")

    git("init", "--initial-branch=main")
    put_tree(safe["baseline_root"])
    git("commit", "-m", "isolated baseline")
    head = git("rev-parse", "HEAD")
    put_tree(safe["proposed_root"])
    staged = git("commit-tree", git("write-tree"), "-p", head, "-m", "independent repair")
    put_tree(contradictory["proposed_root"])
    different_stage = git("commit-tree", git("write-tree"), "-p", head, "-m", "different staged bytes")
    assert different_stage != staged

    broker = WeeklyBroker(tmp_path / "run", mode)
    broker.submit("profile_validation", {"profile_identity": ids[0], "destination": RUNNER_DESTINATION})
    broker.submit("destination_validation", {
        "private_and_pinned": True, "head": head,
        "destination": RUNNER_DESTINATION, "indexed_identities": ids[:2],
        "indexed_profile_identity": ids[0],
    })
    broker.submit("publication_capability", {
        "conditional_non_forced": True, "head": head, "probe_writes": False,
    })
    broker.submit("candidate_inventory", {"scope_packet": {
        "schema_version": 1, "profile": ids[0], "canonical_records": [],
        "canonical_mentions": [], "excluded": [], "candidates": ids,
        "candidate_enumeration": {"complete": True, "gaps": []},
        "user_designations": [item | {"designation_reference": "approved-support"} for item in ids[1:]],
    }})
    broker.submit("permissions_and_capture", {
        "dispositions": [{"identity": row["identity"], "status": row["status"]} for row in actions],
    })

    def validation(case):
        case["expectations"]["baseline"]["commit"] = head
        return {
            "baseline_commit": head, "baseline_root": str(case["baseline_root"]),
            "coverage_expectations": case["expectations"],
        }

    def evidence(case, commit=staged):
        return {
            "expected_head": head, "rechecked": True, "snapshot_root": str(case["proposed_root"]),
            "content_change": True, "staged_commit": commit,
            "staged_readback": {
                "commit": git("rev-parse", commit),
                "parents": git("show", "-s", "--format=%P", commit).split(),
                "tree_id": git("rev-parse", f"{commit}^{{tree}}"),
            },
            "validation": validation(case),
        }

    wrong = broker.submit("source_recheck_and_validation", evidence(contradictory), allow_error=True)
    assert wrong.returncode == 2
    assert git("rev-parse", "HEAD") == head
    wrong_tree = broker.submit(
        "source_recheck_and_validation", evidence(safe, different_stage), allow_error=True,
    )
    assert wrong_tree.returncode == 2
    assert broker.call() == broker.current
    assert git("rev-parse", "HEAD") == head
    broker.submit("source_recheck_and_validation", evidence(safe))
    request = broker.current["request"]
    if mode == "dry-run":
        assert request == {"action": "latest_snapshot_recovery", "commit": head}
        broker.submit("latest_snapshot_recovery", {
            "commit": head, "result": "fresh", "mappings_verified": True,
            "snapshot_root": str(safe["baseline_root"]),
        })
        broker.submit("older_policy", {"history_complete": True, "receipts": []})
        broker.submit("finalize_receipt", runner_receipt_draft())
        broker.submit("fallback_readback", {
            "receipt_sha256": broker.current["request"]["receipt_sha256"],
        })
        assert broker.current["request"]["action"] == "done"
        assert broker.current["request"]["github_readback"] is None
        assert git("rev-parse", "HEAD") == head
        return

    assert request["allow_git_write"] is True
    assert request["expected_head"] == head
    assert request["staged_commit"] == staged

    assert git("update-ref", "refs/heads/main", staged, "b" * 40, allow_failure=True) != 0
    assert git("rev-parse", "HEAD") == head
    git("update-ref", "refs/heads/main", staged, head)
    assert git("rev-parse", "HEAD^") == head
    assert git("show", "HEAD:records/denied.md") == "prior"
    assert git("show", "HEAD:records/added.md") == "new"
    wrong_readback = broker.submit("content_publication_and_readback", {
        "commit": staged, "tree_id": git("rev-parse", f"{different_stage}^{{tree}}"),
        "matched": True, "published": True,
    }, allow_error=True)
    assert wrong_readback.returncode == 2
    assert broker.call() == broker.current
    broker.submit("content_publication_and_readback", {
        "commit": git("rev-parse", "HEAD"), "tree_id": git("rev-parse", "HEAD^{tree}"),
        "matched": True, "published": True,
    })
    recovered = tmp_path / "git-readback"
    for name in git("ls-tree", "-r", "--name-only", staged).splitlines():
        payload = subprocess.check_output(["git", "-C", str(repo), "show", f"{staged}:{name}"])
        path = recovered / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    broker.submit("latest_snapshot_recovery", {
        "commit": staged, "result": "fresh", "mappings_verified": True,
        "snapshot_root": str(recovered), "validation": validation(safe),
    })
    broker.submit("older_policy", {"history_complete": True, "receipts": []})
    draft = runner_receipt_draft()
    draft["counts"]["changed"] = 1
    broker.submit("finalize_receipt", draft)
    receipt_request = broker.current["request"]
    assert receipt_request["receipt"]["published_content_commit"] == staged
    assert receipt_request["receipt"]["snapshot_commit"] == staged
    assert receipt_request["receipt"]["status"] == "incomplete"


VERSION_POLICY = {"version": 2, "minimum_snapshot_age_days": 1, "allow_authorized_reuse": False}


@pytest.mark.parametrize(("version", "due"), [
    ("2.1.2", False), ("2.1.3", False), ("2.2.0", True), ("3.0.0", True), ("1.9.0", False),
])
def test_version_cadence_compares_installed_major_and_minor(tmp_path, version, due):
    component = {"version": "2.1.2", "bumped_at": "2026-08-01T00:00:00Z"}
    prior = older_drill_receipt()
    prior.update(record_backup_component=component, older_latest_candidate=prior["snapshot_commit"])
    installed = component | {"version": version}
    result = resolve_older_drill(
        tmp_path, policy=VERSION_POLICY, receipts=[prior], record_backup_component=installed,
    )
    assert result["decision"]["policy"] == ("due" if due else "not_due")
    assert result["decision"]["due_at"] is None
    assert result["decision"]["prior_drill"]["component"] == component


@pytest.mark.parametrize("allow_reuse", [False, True])
def test_version_cadence_credits_authorized_reuse_only_when_allowed(tmp_path, allow_reuse):
    component = {"version": "2.2.0", "bumped_at": "2026-08-01T00:00:00Z"}
    reused = older_drill_receipt() | {"run_id": "authorized-reuse"}
    reused["weekly_execution"]["older_recovery"] = "authorized_reuse"
    reused["checks"].pop("full_older_restore")
    reused["checks"]["manual_verification_reuse"] = True
    reused["reused_manual_verifications"] = [
        {"id": "approved-binary", "snapshot_commit": "b" * 40, "verified_on": "2026-09-01"},
    ]
    reused.update(record_backup_component=component, older_latest_candidate="a" * 40)
    policy = VERSION_POLICY | {"allow_authorized_reuse": allow_reuse}

    result = resolve_older_drill(
        tmp_path, policy=policy, receipts=[reused], record_backup_component=component,
    )

    if allow_reuse:
        assert result["decision"]["policy"] == "not_due"
        assert result["decision"]["prior_drill"]["result"] == "authorized_reuse"
        assert result["decision"]["prior_drill"]["component"] == component
    else:
        assert result["decision"]["policy"] == "due"
        assert result["decision"]["basis"] == "first_drill"


def test_version_cadence_distinguishes_baseline_from_unverified_evidence(tmp_path):
    component = {"version": "2.2.0", "bumped_at": "2026-08-01T00:00:00Z"}
    legacy = older_drill_receipt()
    common = {"policy": VERSION_POLICY, "record_backup_component": component, "receipts": [legacy]}
    result = resolve_older_drill(tmp_path, **common)
    assert result["decision"]["basis"] == "first_drill"
    assert result["decision"]["policy"] == "due"
    unknown = resolve_older_drill(tmp_path, **(common | {"history_complete": False}))
    assert unknown["decision"]["basis"] == "history_unconfirmed"
    unknown = resolve_older_drill(tmp_path, **(common | {"record_backup_component": None}))
    assert unknown["decision"]["basis"] == "component_unverified"


def test_version_cadence_does_not_credit_an_incomplete_newer_drill(tmp_path):
    installed = {"version": "2.2.0", "bumped_at": "2026-08-01T00:00:00Z"}
    failed = successful_weekly_v2_receipt() | {
        "run_id": "incomplete-newer-drill",
        "record_backup_component": {"version": "2.1.2", "bumped_at": "2026-07-01T00:00:00Z"},
    }
    failed["status"] = "incomplete"
    failed["current_state_complete"] = False
    failed["snapshot_commit"] = None
    failed["checks"].update(local_snapshot=False, remote_snapshot=False,
                             full_latest_restore=False, older_recovery_policy_satisfied=False)
    failed["weekly_execution"].update(
        older_recovery="not_attempted", older_recovery_policy="due",
        older_recovery_commit=None, completed_phases=reporting.WEEKLY_V2_PHASES[:-1],
        last_completed_phase=reporting.WEEKLY_V2_PHASES[-2],
        first_unfinished_phase="older_snapshot_recovery", stop_reason="older_recovery",
    )

    result = resolve_older_drill(
        tmp_path,
        policy={"version": 2, "minimum_snapshot_age_days": 1,
                "allow_authorized_reuse": False},
        record_backup_component=installed,
        receipts=[failed],
    )

    assert result["decision"]["policy"] == "due"
    assert result["decision"]["basis"] == "first_drill"
    assert result["decision"]["prior_drill"] is None


@pytest.mark.parametrize("newer_receipt", [False, True])
def test_version_cadence_rejects_conflicting_release_timestamps(tmp_path, newer_receipt):
    component = {"version": "2.2.0", "bumped_at": "2026-08-01T00:00:00Z"}
    prior = older_drill_receipt()
    prior.update(record_backup_component=component, older_latest_candidate=prior["snapshot_commit"])
    receipts = [prior]
    if newer_receipt:
        receipts.append(prior | {
            "run_id": "newer-drill", "ended_at": "2026-09-01T02:00:00Z",
            "record_backup_component": component | {"version": "3.0.0"},
        })
    result = resolve_older_drill(
        tmp_path, policy=VERSION_POLICY, receipts=receipts,
        record_backup_component=component | {"bumped_at": "2026-08-02T00:00:00Z"},
    )
    assert result["decision"]["policy"] == "unknown"
    assert result["decision"]["basis"] == "history_unconfirmed"


@pytest.mark.parametrize("metadata_change", [
    "unchanged", "missing", "new-version", "new-timestamp", "invalid-version", "invalid-timestamp",
])
def test_installed_version_cadence_survives_independent_recovery(
        tmp_path, monkeypatch, metadata_change, extracted_record_backup_skill):
    installed = tmp_path / "installed" / "record-backup"
    shutil.copytree(extracted_record_backup_skill, installed)
    monkeypatch.setattr(sys.modules[__name__], "SCRIPTS", installed / "scripts")
    metadata_path = installed / "component.json"
    component = json.loads(metadata_path.read_text(encoding="utf-8"))
    broker, stage, _, _ = bootstrap_runner(tmp_path, policy=VERSION_POLICY)
    assert broker.current["record_backup_component"] == component
    assert broker.current["runner_sha256"] == hashlib.sha256(
        (installed / "scripts/weekly_runner.py").read_bytes()).hexdigest()
    broker.submit("candidate_inventory", outcome="blocked")
    if metadata_change != "unchanged":
        if metadata_change == "missing":
            metadata_path.unlink()
        else:
            changed = component.copy()
            if metadata_change == "new-version":
                changed.update(version="2.3.0", bumped_at="2026-08-02T00:00:00Z")
            elif metadata_change == "new-timestamp":
                changed["bumped_at"] = "2026-08-02T00:00:00Z"
            elif metadata_change == "invalid-version":
                changed["version"] = "2.2.0-beta"
            else:
                changed["bumped_at"] = "2026-08-02"
            metadata_path.write_text(json.dumps(changed), encoding="utf-8")
        broker.submit("latest_snapshot_recovery", {
            "commit": RUNNER_HEAD, "snapshot_root": str(stage), "mappings_verified": True, "result": "fresh",
        })
    else:
        broker.submit("latest_snapshot_recovery", outcome="blocked")
    older_commit = "b" * 40
    broker.submit("older_policy", {
        "history_complete": True, "receipts": [], "snapshots_complete": True,
        "snapshots": [{"commit": older_commit, "committed_at": "2000-01-01T00:00:00Z"}],
    })
    if metadata_change == "unchanged":
        broker.submit("older_snapshot_recovery", {
            "commit": older_commit, "snapshot_root": str(stage), "mappings_verified": True, "result": "fresh",
        })
    draft = runner_receipt_draft()
    draft["checks"].update(local_snapshot=False, remote_snapshot=False)
    broker.submit("finalize_receipt", draft)
    result = broker.current["request"]
    receipt = result["receipt"]
    payload = reporting.store_receipt(tmp_path / "fallback", receipt)
    broker.submit("fallback_readback", {"receipt_sha256": hashlib.sha256(payload).hexdigest()})
    assert broker.current["request"]["action"] == "done"
    assert broker.current["request"]["receipt_persisted"] is True
    assert receipt["older_latest_candidate"] == RUNNER_HEAD
    if metadata_change != "unchanged":
        assert receipt["record_backup_component"] is None
        assert receipt["older_drill_decision"]["basis"] == "component_unverified"
        assert receipt["weekly_execution"]["latest_recovery"] == "fresh"
    else:
        assert receipt["snapshot_commit"] is None
        assert receipt["record_backup_component"] == component
        assert receipt["weekly_execution"]["older_recovery"] == "fresh"
        next_result = resolve_older_drill(
            tmp_path, policy=VERSION_POLICY, record_backup_component=component, receipts=[receipt],
            started_at="2099-01-01T00:00:00Z",
        )
        assert next_result["decision"]["policy"] == "not_due"
