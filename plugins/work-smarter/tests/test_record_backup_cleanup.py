import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "record-backup" / "scripts"
EVALS = ROOT / "evals" / "record-backup-destination-exclusions"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixtures = load_module("cleanup_fixtures", EVALS / "fixtures.py")
cleanup = load_module("check_cleanup_plan", SCRIPTS / "check_cleanup_plan.py")


DESTINATION = {"repository": "synthetic/backup", "branch": "main"}
OWNER = "synthetic-owner"
PROFILE_ID = {
    "source_provider": "fixture",
    "source_container": "container",
    "source_id": "permission-profile",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(source_id):
    return {
        "source_provider": "fixture",
        "source_container": "container",
        "source_id": source_id,
    }


def record(source_id, path, data, *, version="v1", representation="native",
           include_source_version=True, include_representation=True):
    value = {
        **identity(source_id),
        "repository_path": path,
        "source_path": f"source/{source_id}",
        "owner": "synthetic-source-owner",
        "classification": "supporting",
        "byte_size": len(data),
        "sha256": digest(data),
    }
    if include_source_version:
        value["source_version"] = version
    if include_representation:
        value["representation"] = representation
    return value


def grant(grant_id, source_id, *, revoked=False):
    return {
        "id": grant_id,
        **identity(source_id),
        "destination": dict(DESTINATION),
        "sensitivity_classes": ["financial"],
        "content_scope": {"mode": "future-versions"},
        "authorized_by": OWNER,
        "authorization_reference": f"synthetic-grant:{grant_id}",
        "granted_at": "2026-10-01T00:00:00Z",
        "expires_at": None,
        "revoked": revoked,
    }


def _write_files(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _read_tree_files(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    }


def _manifest_bytes(records, capture_coverage=None):
    manifest = {"schema_version": 1, "records": records}
    if capture_coverage is not None:
        manifest["capture_coverage"] = capture_coverage
    return json.dumps(manifest, sort_keys=True).encode()


def make_plan(tmp_path, *, count=1, with_coverage=False,
              source_version_recorded=True, representation_recorded=True):
    baseline_root = tmp_path / "baseline"
    proposed_root = tmp_path / "proposed"
    evidence_root = tmp_path / "evidence"
    evidence_root.mkdir()
    profile_grants = [grant(f"grant-{number + 1}", f"posting-{number + 1}")
                      for number in range(min(count, 4))]
    profile_grants.extend([
        grant("unrelated-grant", "unrelated-record"),
        grant("revoked-grant", "revoked-record", revoked=True),
    ])
    canonical_profile = {
        "schema_version": 1,
        "profile": {"provider": "fixture", "container": "container",
                    "id": PROFILE_ID["source_id"], "path": "permission-profile.yaml"},
        "destination": dict(DESTINATION),
        "sensitive_backup": {
            "owner": OWNER,
            "maintainer": "record-backup",
            "grants": profile_grants,
            "approved_data_types": [],
        },
    }
    profile_bytes = yaml.safe_dump(canonical_profile, sort_keys=True).encode()
    profile_record = {
        **identity(PROFILE_ID["source_id"]),
        "repository_path": "records/configuration/profile.yaml",
        "source_path": "permission-profile.yaml",
        "owner": OWNER,
        "classification": "configuration",
        "source_version": "p1",
        "representation": "yaml",
        "byte_size": len(profile_bytes),
        "sha256": digest(profile_bytes),
    }
    protected = {
        "canonical/posting.md": b"protected canonical counterpart\n",
        "canonical/notes/owner.txt": b"independently owned\n",
    }
    removal_records = []
    record_bytes = {}
    for number in range(count):
        source_id = f"posting-{number + 1}"
        path = f"records/postings/{source_id}.md"
        content = f"identical source copy {number + 1}\n".encode()
        removal_records.append(record(
            source_id, path, content,
            include_source_version=source_version_recorded,
            include_representation=representation_recorded,
        ))
        record_bytes[path] = content

    current_records = [profile_record, *removal_records]
    baseline_coverage = None
    proposed_coverage = None
    if with_coverage:
        def scoped(item):
            return {name: item[name] for name in (
                "source_provider", "source_container", "source_id",
            )}

        baseline_coverage = {
            "version": 1,
            "selection_complete": True,
            "selected_identities": [scoped(item) for item in current_records],
            "required_reference_gaps": [],
            "outcomes": [{"identity": scoped(item), "status": "unchanged"}
                         for item in current_records],
            "dependent_groups": [],
            "coverage_complete": True,
        }
        proposed_coverage = {
            "version": 1,
            "selection_complete": True,
            "selected_identities": [scoped(profile_record)],
            "required_reference_gaps": [],
            "outcomes": [
                {"identity": scoped(profile_record), "status": "unchanged"},
                *[{
                    "identity": scoped(item),
                    "status": "owner-removed",
                    "repository_path": item["repository_path"],
                    "owner": item["owner"],
                    "authorized_by": item["owner"],
                    "authorization_reference": f"synthetic-removal-approval:{item['source_id']}",
                    "source_sha256": item["sha256"],
                    "destination_sha256": item["sha256"],
                    "evidence_reference": f"synthetic-source-read:{item['source_id']}",
                } for item in removal_records],
            ],
            "dependent_groups": [],
            "coverage_complete": False,
        }
    baseline_manifest = _manifest_bytes(current_records, baseline_coverage)
    proposed_manifest = _manifest_bytes([profile_record], proposed_coverage)
    baseline_files = {
        "backup-index.json": baseline_manifest,
        profile_record["repository_path"]: profile_bytes,
        **record_bytes,
        **protected,
        "README.md": b"synthetic status\n",
    }
    proposed_files = {
        "backup-index.json": proposed_manifest,
        profile_record["repository_path"]: profile_bytes,
        **protected,
        "README.md": b"synthetic status\n",
    }
    _write_files(baseline_root, baseline_files)
    _write_files(proposed_root, proposed_files)
    packet = fixtures.preservation_packet(
        protected_roots=["canonical"],
        baseline_files=baseline_files,
        staged_files=proposed_files,
        content_files=proposed_files,
        operational_files=proposed_files | {"receipts/cleanup.json": b"synthetic receipt\n"},
    )

    profile_path = evidence_root / "profile.yaml"
    profile_path.write_bytes(profile_bytes)
    removals = []
    for item in removal_records:
        source_path = evidence_root / "downloads" / Path(item["repository_path"]).name
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(record_bytes[item["repository_path"]])
        removals.append({
            "identity": identity(item["source_id"]),
            "repository_path": item["repository_path"],
            "source_version": item.get("source_version"),
            "representation": item.get("representation", "native"),
            "source_download": {
                "path": source_path.relative_to(evidence_root).as_posix(),
                "encoding": "raw",
                "byte_size": len(record_bytes[item["repository_path"]]),
                "sha256": digest(record_bytes[item["repository_path"]]),
                "evidence_reference": f"synthetic-source-read:{item['source_id']}",
            },
            "authorization": {
                "authorized": True,
                "authorized_by": "synthetic-source-owner",
                "reference": f"synthetic-removal-approval:{item['source_id']}",
            },
        })
    permission_profile = {
        "owner": OWNER,
        "identity": {
            "provider": "fixture",
            "container": "container",
            "id": PROFILE_ID["source_id"],
            "path": "permission-profile.yaml",
        },
        "profile_bytes_path": "profile.yaml",
        "expected_sha256": digest(profile_bytes),
        "readback_sha256": digest(profile_bytes),
        "readback_reference": "synthetic-canonical-profile-readback",
        "grants": profile_grants,
        "proposed_grants": list(profile_grants),
        "approved_data_types": [],
        "proposed_approved_data_types": [],
        "grant_removals": [],
    }
    plan = {
        "schema_version": 1,
        "destination": dict(DESTINATION),
        "evidence_root": str(evidence_root),
        "baseline": {
            "root": str(baseline_root),
            "commit": packet["baseline"]["commit"],
            "tree_id": packet["baseline"]["tree_id"],
            "evidence_reference": packet["baseline"]["evidence_id"],
        },
        "proposed": {
            "root": str(proposed_root),
            "evidence_reference": packet["staged"]["evidence_id"],
        },
        "removals": removals,
        "permission_profile": permission_profile,
        "preservation_packet": packet,
    }
    return plan, {
        "baseline_files": baseline_files,
        "proposed_files": proposed_files,
        "record_bytes": record_bytes,
        "protected": protected,
        "profile_grants": profile_grants,
    }


def test_identical_authorized_copy_allows_only_named_removal_and_preserves_canonical(tmp_path):
    plan, evidence = make_plan(tmp_path)

    result = cleanup.validate_plan(plan)

    assert result["status"] == "plan-valid"
    assert result["removed"] == [{
        "identity": identity("posting-1"),
        "repository_path": "records/postings/posting-1.md",
    }]
    assert result["preservation"]["status"] == "preserved"
    assert {item["id"] for item in result["remaining_grants"]} == {
        item["id"] for item in plan["permission_profile"]["grants"]
    }
    assert result["grant_changes"] == []
    assert all("authorization_reference" not in item for item in result["remaining_grants"])
    assert all(
        (Path(plan["proposed"]["root"]) / path).read_bytes() == content
        for path, content in evidence["protected"].items()
    )


def test_cleanup_plan_can_be_checked_before_publication_at_staged_preservation_gate(tmp_path):
    plan, _ = make_plan(tmp_path)
    plan["preservation_packet"]["publications"] = []

    result = cleanup.validate_plan(plan)

    assert result["status"] == "plan-valid"
    assert result["preservation"]["status"] == "staged_preserved"


def test_cleanup_plan_accepts_default_empty_destination_exclusions(tmp_path):
    plan, _ = make_plan(tmp_path)
    plan["preservation_packet"]["protected_roots"] = []

    result = cleanup.validate_plan(plan)

    assert result["status"] == "plan-valid"
    assert result["preservation"]["protected_roots"] == []


def test_cleanup_plan_accepts_optional_source_metadata_missing_from_legacy_baseline(tmp_path):
    plan, _ = make_plan(
        tmp_path, source_version_recorded=False, representation_recorded=False,
    )
    removal = plan["removals"][0]
    assert removal["source_version"] is None
    assert removal["representation"] == "native"

    result = cleanup.validate_plan(plan)

    assert result["status"] == "plan-valid"
    assert result["removed"][0]["identity"] == identity("posting-1")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("mismatched_bytes", "source and destination bytes differ"),
        ("unavailable_source", "source download is unavailable"),
        ("changed_version", "source version differs"),
        ("changed_representation", "representation differs"),
        ("ambiguous_identity", "duplicate cleanup identity"),
        ("missing_proof", "requires current source evidence"),
        ("wrong_owner", "does not match the current record owner"),
    ],
)
def test_unproven_or_changed_source_facts_reject_removal(tmp_path, change, message):
    plan, _ = make_plan(tmp_path)
    removal = plan["removals"][0]
    evidence_root = Path(plan["evidence_root"])
    source_path = evidence_root / removal["source_download"]["path"]
    if change == "mismatched_bytes":
        changed = b"different Library source\n"
        source_path.write_bytes(changed)
        removal["source_download"]["byte_size"] = len(changed)
        removal["source_download"]["sha256"] = digest(changed)
    elif change == "unavailable_source":
        source_path.unlink()
    elif change == "changed_version":
        removal["source_version"] = "v2"
    elif change == "changed_representation":
        removal["representation"] = "exported-text"
    elif change == "ambiguous_identity":
        plan["removals"].append(dict(removal))
    elif change == "missing_proof":
        removal["source_download"].pop("evidence_reference")
    elif change == "wrong_owner":
        removal["authorization"]["authorized_by"] = "unrelated-owner"

    with pytest.raises(cleanup.CleanupPlanError, match=message):
        cleanup.validate_plan(plan)


def test_six_backup_removals_report_four_active_grants_without_implicit_revocation(tmp_path):
    plan, _ = make_plan(tmp_path, count=6)

    result = cleanup.validate_plan(plan)

    assert len(result["removed"]) == 6
    assert len(result["associated_grants"]) == 4
    assert {item["id"] for item in result["associated_grants"]} == {
        "grant-1", "grant-2", "grant-3", "grant-4"
    }
    assert result["grant_changes"] == []
    assert {item["id"] for item in result["remaining_grants"]} == {
        item["id"] for item in plan["permission_profile"]["grants"]
    }

    target = plan["permission_profile"]["grants"][0]
    plan["permission_profile"]["grant_removals"] = [{
        "id": target["id"],
        "identity": identity("posting-1"),
        "authorized": True,
        "authorized_by": OWNER,
        "reference": "synthetic-separate-grant-removal",
    }]
    plan["permission_profile"]["proposed_grants"] = [
        item for item in plan["permission_profile"]["grants"] if item["id"] != target["id"]
    ]
    changed = cleanup.validate_plan(plan)

    assert [item["id"] for item in changed["grant_changes"]] == [target["id"]]
    assert target["id"] not in {item["id"] for item in changed["remaining_grants"]}
    assert "unrelated-grant" in {item["id"] for item in changed["remaining_grants"]}
    assert "revoked-grant" in {item["id"] for item in changed["remaining_grants"]}


def test_changed_permission_profile_requires_fresh_owner_readback(tmp_path):
    plan, _ = make_plan(tmp_path)
    plan["permission_profile"]["readback_sha256"] = "0" * 64

    with pytest.raises(cleanup.CleanupPlanError, match="permission profile changed"):
        cleanup.validate_plan(plan)


def test_grant_lists_must_match_the_verified_canonical_profile_bytes(tmp_path):
    plan, _ = make_plan(tmp_path)
    plan["permission_profile"]["grants"] = []
    plan["permission_profile"]["proposed_grants"] = []

    with pytest.raises(cleanup.CleanupPlanError, match="grants.*canonical profile"):
        cleanup.validate_plan(plan)


def test_cleanup_updates_existing_capture_coverage_for_exact_owner_removal(tmp_path):
    plan, _ = make_plan(tmp_path, with_coverage=True)

    result = cleanup.validate_plan(plan)

    assert result["status"] == "plan-valid"
    assert result["removed"]


def test_cleanup_rejects_coverage_removal_without_incomplete_marker(tmp_path):
    plan, _ = make_plan(tmp_path, with_coverage=True)
    proposed_manifest_path = Path(plan["proposed"]["root"]) / "backup-index.json"
    proposed_manifest = json.loads(proposed_manifest_path.read_text(encoding="utf-8"))
    proposed_manifest["capture_coverage"]["coverage_complete"] = True
    proposed_manifest_path.write_text(json.dumps(proposed_manifest, sort_keys=True), encoding="utf-8")
    plan["preservation_packet"] = fixtures.preservation_packet(
        protected_roots=["canonical"],
        baseline_files=_read_tree_files(Path(plan["baseline"]["root"])),
        staged_files=_read_tree_files(Path(plan["proposed"]["root"])),
        content_files=_read_tree_files(Path(plan["proposed"]["root"])),
        operational_files=_read_tree_files(Path(plan["proposed"]["root"]))
        | {"receipts/cleanup.json": b"synthetic receipt\n"},
    )

    with pytest.raises(cleanup.CleanupPlanError, match="coverage cleanup"):
        cleanup.validate_plan(plan)


@pytest.mark.parametrize(
    ("scope", "message"),
    [("unrelated", "not associated"), ("different_destination", "different destination")],
)
def test_grant_cleanup_cannot_change_unrelated_or_different_destination_grants(
    tmp_path, scope, message
):
    plan, _ = make_plan(tmp_path, count=6)
    if scope == "unrelated":
        target = plan["permission_profile"]["grants"][-2]
    else:
        target = plan["permission_profile"]["grants"][0]
        target["destination"]["repository"] = "other/backup"
    plan["permission_profile"]["grant_removals"] = [{
        "id": target["id"],
        "identity": identity(target["source_id"]),
        "authorized": True,
        "authorized_by": OWNER,
        "reference": "synthetic-out-of-scope-grant-removal",
    }]
    plan["permission_profile"]["proposed_grants"] = [
        item for item in plan["permission_profile"]["grants"]
        if item["id"] != target["id"]
    ]

    with pytest.raises(cleanup.CleanupPlanError, match=message):
        cleanup.validate_plan(plan)


@pytest.mark.parametrize(
    "change",
    ["unrelated_delete", "missing_manifest_edit", "protected_modified", "content_tree_mismatch"],
)
def test_cleanup_plan_rejects_extra_deletes_or_protected_paths(tmp_path, change):
    plan, evidence = make_plan(tmp_path)
    proposed_root = Path(plan["proposed"]["root"])
    if change == "unrelated_delete":
        (proposed_root / "README.md").unlink()
    elif change == "missing_manifest_edit":
        (proposed_root / "backup-index.json").write_bytes(
            (Path(plan["baseline"]["root"]) / "backup-index.json").read_bytes()
        )
        (proposed_root / "records/postings/posting-1.md").parent.mkdir(
            parents=True, exist_ok=True
        )
        (proposed_root / "records/postings/posting-1.md").write_bytes(
            evidence["record_bytes"]["records/postings/posting-1.md"]
        )
    elif change == "protected_modified":
        protected_file = proposed_root / "canonical/posting.md"
        protected_file.write_bytes(b"changed protected counterpart\n")
        staged = plan["preservation_packet"]["staged"]
        staged["tree_id"], staged["inventory"] = fixtures.tree_inventory(
            evidence["proposed_files"] | {"canonical/posting.md": protected_file.read_bytes()}
        )
        content = plan["preservation_packet"]["publications"][0]
        content["tree_id"] = staged["tree_id"]
        content["inventory"] = staged["inventory"]
    elif change == "content_tree_mismatch":
        content_files = evidence["proposed_files"] | {"notes/extra.txt": b"unrelated\n"}
        tree_id, inventory = fixtures.tree_inventory(content_files)
        content = plan["preservation_packet"]["publications"][0]
        content["tree_id"] = tree_id
        content["inventory"] = inventory

    with pytest.raises(cleanup.CleanupPlanError):
        cleanup.validate_plan(plan)


def test_permission_owner_must_match_indexed_canonical_profile_owner(tmp_path):
    plan, _ = make_plan(tmp_path)
    plan["permission_profile"]["owner"] = "different-owner"

    with pytest.raises(cleanup.CleanupPlanError, match="owner differs"):
        cleanup.validate_plan(plan)


def test_case_aliases_and_incomplete_preservation_evidence_fail_closed(tmp_path):
    plan, evidence = make_plan(tmp_path, count=2)
    baseline = Path(plan["baseline"]["root"])
    records_path = baseline / "backup-index.json"
    manifest = json.loads(records_path.read_text())
    alias = manifest["records"][0]["repository_path"].split("/")
    alias[-1] = alias[-1].upper()
    manifest["records"][1]["repository_path"] = "/".join(alias)
    records_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(cleanup.CleanupPlanError, match="duplicate repository path"):
        cleanup.validate_plan(plan)

    (tmp_path / "incomplete").mkdir()
    plan, _ = make_plan(tmp_path / "incomplete")
    plan["preservation_packet"]["staged"]["tree_id"] = "0" * 40
    with pytest.raises(cleanup.CleanupPlanError, match="preservation evidence is invalid"):
        cleanup.validate_plan(plan)


def test_snapshot_validation_accepts_only_bound_authorized_cleanup_and_reports_coverage(tmp_path):
    plan, _ = make_plan(tmp_path, with_coverage=True)
    snapshot = load_module("cleanup_snapshot", SCRIPTS / "validate_snapshot.py")
    reporting = load_module("cleanup_reporting", SCRIPTS / "reporting.py")
    for key in ("baseline", "proposed"):
        root = Path(plan[key]["root"])
        for path in (root / "canonical").rglob("*"):
            if path.is_file():
                path.unlink()
        reporting.process(root, write=True)
    base_root, proposed_root = Path(plan["baseline"]["root"]), Path(plan["proposed"]["root"])
    packet = fixtures.preservation_packet(
        protected_roots=["canonical"], baseline_files=_read_tree_files(base_root),
        staged_files=_read_tree_files(proposed_root), content_files=_read_tree_files(proposed_root),
        operational_files=_read_tree_files(proposed_root),
    )
    plan["preservation_packet"] = packet
    plan["baseline"].update(commit=packet["baseline"]["commit"], tree_id=packet["baseline"]["tree_id"],
                            evidence_reference=packet["baseline"]["evidence_id"])
    plan["proposed"]["evidence_reference"] = packet["staged"]["evidence_id"]
    result = snapshot.validate(proposed_root, proposed_root / "backup-index.json", cleanup_plan=plan,
                               baseline_root=base_root, baseline_commit=plan["baseline"]["commit"])
    transition = result["capture_coverage"]
    assert transition["coverage_complete"] is False
    assert transition["outcome_counts"]["owner-removed"] == 1
    manifest_bytes = (proposed_root / "backup-index.json").read_text()
    manifest = json.loads(manifest_bytes)
    commit = "a" * 40
    current = {"state": "verified", "snapshot_commit": commit, "manifest": manifest,
               "manifest_bytes": manifest_bytes, "capture_coverage": transition,
               "snapshot_packet": {"state": "verified", "snapshot_commit": commit,
                                   "manifest_sha256": digest(manifest_bytes.encode()),
                                   "capture_coverage": transition}}
    derived = reporting.derive_personal_data_additions(
        {"state": "verified", "snapshot_commit": plan["baseline"]["commit"],
         "manifest": json.loads((base_root / "backup-index.json").read_text())}, current, [], [])
    assert derived["capture_coverage"]["outcome_counts"]["owner-removed"] == 1
    plan["removals"][0]["authorization"]["authorized"] = False
    with pytest.raises(snapshot.SnapshotError, match="not explicitly authorized"):
        snapshot.validate(proposed_root, proposed_root / "backup-index.json", cleanup_plan=plan,
                          baseline_root=base_root, baseline_commit=plan["baseline"]["commit"])
