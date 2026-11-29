"""Focused tests for capture coverage and retained-version transitions."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "record-backup" / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


coverage = load("capture_coverage")
validator = load("validate_snapshot")

BASELINE_COMMIT = "a" * 40
PROFILE_ID = {
    "source_provider": "synthetic-provider",
    "source_container": "synthetic-container",
    "source_id": "permission-profile",
}
PROFILE_PATH = "records/configuration/profile.yaml"
PROFILE_BYTES = b"permission profile: current\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def record(source_id, path, data, *, owner="synthetic", version=1, **changes):
    value = {
        "repository_path": path,
        "source_provider": "synthetic-provider",
        "source_container": "synthetic-container",
        "source_id": source_id,
        "source_path": f"source/{source_id}.md",
        "source_version": version,
        "owner": owner,
        "classification": "configuration" if source_id == PROFILE_ID["source_id"] else "current-authority",
        "byte_size": len(data),
        "sha256": sha(data),
    }
    value.update(changes)
    return value


PROFILE = record(PROFILE_ID["source_id"], PROFILE_PATH, PROFILE_BYTES)


def identity(item):
    return {key: item[key] for key in (
        "source_provider", "source_container", "source_id"
    )}


def write_snapshot(root, manifest, records):
    root.mkdir(parents=True, exist_ok=True)
    for item in records:
        path = root / item["repository_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(item["_bytes"])
    clean_records = [{key: value for key, value in item.items()
                      if key not in {"_bytes", "_test_bytes"}}
                     for item in manifest["records"]]
    manifest = {**manifest, "records": clean_records}
    manifest_path = root / "backup-index.json"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    return root, manifest_path, manifest


def action(item, status, *, permission="allowed", reason=None, group_id=None):
    row = {
        "identity": identity(item),
        "status": status,
        "permission": permission,
        "reason": reason or status,
        "evidence_reference": f"synthetic-evidence:{item['source_id']}:{status}",
    }
    if status not in {"stored-only", "unselected-retained"}:
        row["permission_profile_sha256"] = sha(PROFILE_BYTES)
    if group_id is not None:
        row["group_id"] = group_id
    return row


def transition(
    tmp_path,
    *,
    baseline_records,
    proposed_records,
    selected,
    actions,
    gaps=(),
    selection_complete=True,
    groups=(),
    baseline_coverage=None,
):
    baseline_manifest = {"schema_version": 1, "records": baseline_records}
    if baseline_coverage is not None:
        baseline_manifest["capture_coverage"] = baseline_coverage
    baseline_files = [{**item, "_bytes": item["_test_bytes"]}
                      for item in copy.deepcopy(baseline_records)]
    baseline_root, baseline_manifest_path, baseline_manifest = write_snapshot(
        tmp_path / "baseline", baseline_manifest, baseline_files
    )
    baseline_hash = sha(baseline_manifest_path.read_bytes())

    coverage_outcomes = []
    for item in actions:
        outcome = {"identity": item["identity"], "status": item["status"]}
        if "group_id" in item:
            outcome["group_id"] = item["group_id"]
        coverage_outcomes.append(outcome)
    complete = (
        selection_complete
        and not gaps
        and all(item["status"] in {"captured", "unchanged"}
                for item in actions if item["identity"] in selected)
    )
    extension = {
        "version": 1,
        "selection_complete": selection_complete,
        "selected_identities": selected,
        "required_reference_gaps": list(gaps),
        "outcomes": coverage_outcomes,
        "dependent_groups": list(groups),
        "coverage_complete": complete,
    }
    proposed_manifest = {"schema_version": 1, "records": proposed_records,
                         "capture_coverage": extension}
    proposed_files = [{**item, "_bytes": item["_test_bytes"]}
                      for item in copy.deepcopy(proposed_records)]
    proposed_root, _, proposed_manifest = write_snapshot(
        tmp_path / "proposed", proposed_manifest, proposed_files
    )
    expectations = {
        "schema_version": 1,
        "baseline": {
            "commit": BASELINE_COMMIT,
            "manifest_sha256": baseline_hash,
            "verified": True,
            "evidence_reference": "synthetic-independent-readback",
            "record_identities": [identity(item) for item in baseline_records],
        },
        "selected_identities": selected,
        "required_reference_gaps": list(gaps),
        "selection_complete": selection_complete,
        "actions": actions,
        "dependent_groups": list(groups),
        "current_profile": {
            "identity": PROFILE_ID,
            "repository_path": PROFILE_PATH,
            "sha256": sha(PROFILE_BYTES),
            "authority_state": "current",
            "evidence_reference": "synthetic-current-profile-readback",
        },
    }
    return {
        "baseline_root": baseline_root,
        "baseline_manifest_path": baseline_manifest_path,
        "proposed_root": proposed_root,
        "proposed_manifest": proposed_manifest,
        "expectations": expectations,
    }


def validate(case):
    return coverage.validate_transition(
        baseline_root=case["baseline_root"],
        baseline_manifest_path=case["baseline_manifest_path"],
        baseline_commit=BASELINE_COMMIT,
        proposed_root=case["proposed_root"],
        proposed_manifest=case["proposed_manifest"],
        expectations=case["expectations"],
    )


def profile_action():
    return action(PROFILE, "unchanged", permission="not-required", reason="unchanged")


def test_denied_existing_identity_at_same_version_retains_old_entry_while_other_change_validates(tmp_path):
    old = record("existing", "records/topics/existing.md", b"old bytes\n", version=7)
    new = record("independent", "records/topics/independent.md", b"new bytes\n", version=2)
    current_profile = {**PROFILE, "_test_bytes": PROFILE_BYTES}
    old_file = {**old, "_test_bytes": b"old bytes\n"}
    new_file = {**new, "_test_bytes": b"new bytes\n"}
    selected = [PROFILE_ID, identity(old), identity(new)]
    actions = [
        profile_action(),
        {
            **action(old, "stale-retained", permission="denied", reason="permission-denied"),
            "observed_source_version": 7,
        },
        action(new, "captured", permission="allowed", reason="captured"),
    ]
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}, old_file],
        proposed_records=[current_profile, old_file, new_file],
        selected=selected,
        actions=actions,
    )

    result = validate(case)

    retained = next(item for item in case["proposed_manifest"]["records"]
                    if item["source_id"] == "existing")
    assert retained == old
    assert (case["proposed_root"] / old["repository_path"]).read_bytes() == b"old bytes\n"
    assert result["coverage_complete"] is False
    assert result["outcome_counts"]["captured"] == 1
    assert result["outcome_counts"]["stale-retained"] == 1
    case["proposed_manifest"]["capture_coverage"]["coverage_complete"] = True
    with pytest.raises(coverage.CaptureCoverageError, match="completeness claim"):
        validate(case)


def test_existing_identity_with_unchanged_bytes_and_metadata_cannot_be_labeled_captured(tmp_path):
    existing_bytes = b"same verified bytes\n"
    existing = record("existing", "records/topics/existing.md", existing_bytes)
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes}],
        selected=[PROFILE_ID, identity(existing)],
        actions=[profile_action(), action(existing, "captured", reason="captured")],
    )

    with pytest.raises(coverage.CaptureCoverageError, match="captured identity must differ"):
        validate(case)


def test_new_blocked_identity_is_omitted_and_gap_keeps_selection_incomplete(tmp_path):
    blocked = {
        "kind": "inaccessible-reference",
        "from": PROFILE_ID,
        "reference": "new-source-reference",
        "state": "inaccessible",
    }
    actions = [
        profile_action(),
        action(
            {**PROFILE_ID, "source_id": "new-source"},
            "newly-blocked",
            permission="denied",
            reason="permission-denied",
        ),
    ]
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID, actions[1]["identity"]],
        actions=actions,
        gaps=[blocked],
    )

    result = validate(case)

    assert result["coverage_complete"] is False
    assert result["required_reference_gaps"] == [blocked]
    assert not any(item["source_id"] == "new-source"
                   for item in case["proposed_manifest"]["records"])
    assert not (case["proposed_root"] / "records/topics/new-source.md").exists()
    validator.validate(
        case["proposed_root"],
        case["proposed_root"] / "backup-index.json",
        coverage_expectations=case["expectations"],
        baseline_root=case["baseline_root"],
        baseline_commit=BASELINE_COMMIT,
    )
    unindexed = case["proposed_root"] / "records/topics/new-source.md"
    unindexed.parent.mkdir(parents=True, exist_ok=True)
    unindexed.write_bytes(b"blocked payload must not be staged\n")
    with pytest.raises(validator.SnapshotError, match="unindexed files"):
        validator.validate(
            case["proposed_root"],
            case["proposed_root"] / "backup-index.json",
            coverage_expectations=case["expectations"],
            baseline_root=case["baseline_root"],
            baseline_commit=BASELINE_COMMIT,
        )


@pytest.mark.parametrize("field,value", [
    ("owner", "different-owner"),
    ("source_version", 8),
    ("source_path", "source/renamed.md"),
    ("byte_size", 1),
    ("sha256", "0" * 64),
    ("repository_path", "records/topics/moved.md"),
])
def test_denied_existing_record_rejects_each_retained_metadata_change(tmp_path, field, value):
    old_bytes = b"verified old record\n"
    old = record("existing", "records/topics/existing.md", old_bytes, version=7)
    proposed = {**old, "_test_bytes": old_bytes}
    proposed[field] = value
    if field == "repository_path":
        proposed["_test_bytes"] = old_bytes
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}, proposed],
        selected=[PROFILE_ID, identity(old)],
        actions=[profile_action(), action(old, "stale-retained", permission="denied",
                                          reason="permission-denied")],
    )

    with pytest.raises(coverage.CaptureCoverageError):
        validate(case)


def test_selected_blocked_identity_drops_only_prior_ineligibility_marker(tmp_path):
    old_bytes = b"frozen record is eligible again\n"
    old = record(
        "existing",
        "records/topics/existing.md",
        old_bytes,
        selection_status="retained-out-of-scope",
    )
    current = {key: value for key, value in old.items() if key != "selection_status"}
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**current, "_test_bytes": old_bytes}],
        selected=[PROFILE_ID, identity(old)],
        actions=[profile_action(), action(old, "stale-retained", permission="denied",
                                          reason="permission-denied")],
    )

    result = validate(case)

    retained = next(item for item in case["proposed_manifest"]["records"]
                    if item["source_id"] == "existing")
    assert "selection_status" not in retained
    assert {key: value for key, value in retained.items() if key != "selection_status"} == {
        key: value for key, value in old.items() if key != "selection_status"
    }
    assert (case["proposed_root"] / old["repository_path"]).read_bytes() == old_bytes
    assert result["outcome_counts"]["stale-retained"] == 1


def test_incomplete_selection_preserves_existing_out_of_scope_marker(tmp_path):
    old_bytes = b"verified out-of-scope bytes\n"
    old = record(
        "previously-out-of-scope",
        "records/topics/previously-out-of-scope.md",
        old_bytes,
        selection_status="retained-out-of-scope",
    )
    previous_coverage = {
        "version": 1,
        "selection_complete": True,
        "selected_identities": [PROFILE_ID],
        "required_reference_gaps": [],
        "outcomes": [
            {"identity": PROFILE_ID, "status": "unchanged"},
            {"identity": identity(old), "status": "stored-only"},
        ],
        "dependent_groups": [],
        "coverage_complete": True,
    }
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        selected=[PROFILE_ID],
        actions=[profile_action(), action(old, "unselected-retained",
                                          permission="not-evaluated",
                                          reason="outside-requested-selection")],
        selection_complete=False,
        baseline_coverage=previous_coverage,
    )

    result = validate(case)

    retained = next(item for item in case["proposed_manifest"]["records"]
                    if item["source_id"] == "previously-out-of-scope")
    assert retained == old
    assert (case["proposed_root"] / old["repository_path"]).read_bytes() == old_bytes
    assert result["coverage_complete"] is False
    assert result["outcome_counts"]["unselected-retained"] == 1
    reporting = load("reporting")
    manifest_bytes = (case["proposed_root"] / "backup-index.json").read_text()
    current = {"state": "verified", "snapshot_commit": "b" * 40,
               "manifest": case["proposed_manifest"], "manifest_bytes": manifest_bytes,
               "capture_coverage": result,
               "snapshot_packet": {"state": "verified", "snapshot_commit": "b" * 40,
                                   "manifest_sha256": sha(manifest_bytes.encode()),
                                   "capture_coverage": result}}
    derived = reporting.derive_personal_data_additions(
        {"state": "verified", "snapshot_commit": BASELINE_COMMIT,
         "manifest": json.loads(case["baseline_manifest_path"].read_text())}, current, [], [])
    assert derived["capture_coverage"]["coverage_complete"] is False


def test_owner_authorized_cleanup_is_a_verified_coverage_transition(tmp_path):
    old_bytes = b"exact source and backup copy\n"
    old = record("owner-removed", "records/topics/owner-removed.md", old_bytes)
    removal = {
        "identity": identity(old),
        "repository_path": old["repository_path"],
        "owner": old["owner"],
        "authorized": True,
        "authorized_by": old["owner"],
        "authorization_reference": "owner-approval:remove-exact-copy",
        "source_sha256": sha(old_bytes),
        "destination_sha256": sha(old_bytes),
        "evidence_reference": "cleanup-plan:verified-exact-copy",
    }
    previous_coverage = {
        "version": 1,
        "selection_complete": True,
        "selected_identities": [PROFILE_ID, identity(old)],
        "required_reference_gaps": [],
        "outcomes": [
            {"identity": PROFILE_ID, "status": "unchanged"},
            {"identity": identity(old), "status": "unchanged"},
        ],
        "dependent_groups": [],
        "coverage_complete": True,
    }
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID],
        actions=[profile_action()],
        baseline_coverage=previous_coverage,
    )
    owner_removed_outcome = {
        "identity": identity(old),
        "status": "owner-removed",
        "repository_path": old["repository_path"],
        "owner": old["owner"],
        "authorized_by": old["owner"],
        "authorization_reference": removal["authorization_reference"],
        "source_sha256": sha(old_bytes),
        "destination_sha256": sha(old_bytes),
        "evidence_reference": removal["evidence_reference"],
    }
    case["proposed_manifest"]["capture_coverage"]["outcomes"].append(owner_removed_outcome)
    case["proposed_manifest"]["capture_coverage"]["coverage_complete"] = False
    (case["proposed_root"] / "backup-index.json").write_text(
        json.dumps(case["proposed_manifest"], sort_keys=True), encoding="utf-8"
    )

    result = coverage.validate_cleanup_transition(
        baseline_root=case["baseline_root"],
        baseline_manifest=json.loads(case["baseline_manifest_path"].read_text(encoding="utf-8")),
        proposed_root=case["proposed_root"],
        proposed_manifest=case["proposed_manifest"],
        authorized_removals=[{key: value for key, value in owner_removed_outcome.items()
                              if key != "status"}],
    )

    assert result["coverage_complete"] is False
    assert result["owner_removed_count"] == 1
    assert result["removed_identities"] == [identity(old)]
    assert not any(item["source_id"] == "owner-removed"
                   for item in case["proposed_manifest"]["records"])
    assert not (case["proposed_root"] / old["repository_path"]).exists()


def test_first_publication_accepts_independently_verified_empty_baseline(tmp_path):
    first = {**PROFILE, "_test_bytes": PROFILE_BYTES}
    case = transition(
        tmp_path,
        baseline_records=[],
        proposed_records=[first],
        selected=[PROFILE_ID],
        actions=[action(PROFILE, "captured", permission="not-required", reason="captured")],
    )
    (case["baseline_root"] / "backup-index.json").unlink()
    (case["baseline_root"] / "README.md").write_text("destination initialized\n", encoding="utf-8")
    case["expectations"]["baseline"] = {
        "state": "verified-empty",
        "commit": BASELINE_COMMIT,
        "manifest_sha256": None,
        "verified": True,
        "evidence_reference": "synthetic-verified-empty-destination",
        "record_identities": [],
    }

    result = validate(case)

    assert result["content_change_required"] is True
    assert result["coverage_complete"] is True
    validator.validate(
        case["proposed_root"],
        case["proposed_root"] / "backup-index.json",
        coverage_expectations=case["expectations"],
        baseline_root=case["baseline_root"],
        baseline_commit=BASELINE_COMMIT,
    )


def test_verified_empty_baseline_rejects_existing_managed_record_bytes(tmp_path):
    case = transition(
        tmp_path,
        baseline_records=[],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID],
        actions=[action(PROFILE, "captured", permission="not-required", reason="captured")],
    )
    (case["baseline_root"] / "backup-index.json").unlink()
    (case["baseline_root"] / "records" / "unindexed.md").parent.mkdir(parents=True)
    (case["baseline_root"] / "records" / "unindexed.md").write_bytes(b"existing managed data")
    case["expectations"]["baseline"] = {
        "state": "verified-empty",
        "commit": BASELINE_COMMIT,
        "manifest_sha256": None,
        "verified": True,
        "evidence_reference": "synthetic-verified-empty-destination",
        "record_identities": [],
    }

    with pytest.raises(coverage.CaptureCoverageError, match="already contains managed records"):
        validate(case)


def test_baseline_bytes_are_rechecked_and_expected_identity_set_blocks_empty_baseline(tmp_path):
    old_bytes = b"verified old record\n"
    old = record("existing", "records/topics/existing.md", old_bytes)
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": old_bytes}],
        selected=[PROFILE_ID, identity(old)],
        actions=[profile_action(), action(old, "unchanged", reason="unchanged")],
    )
    (case["baseline_root"] / old["repository_path"]).write_bytes(b"corrupt old record\n")
    with pytest.raises(coverage.CaptureCoverageError, match="baseline.*(content|byte|hash)"):
        validate(case)

    (case["baseline_root"] / old["repository_path"]).write_bytes(old_bytes)
    (case["baseline_root"] / PROFILE_PATH).unlink()
    (case["baseline_root"] / old["repository_path"]).unlink()
    empty_manifest_path = case["baseline_manifest_path"]
    empty_manifest_path.write_text(
        json.dumps({"schema_version": 1, "records": []}, sort_keys=True),
        encoding="utf-8",
    )
    case["expectations"]["baseline"]["manifest_sha256"] = sha(
        empty_manifest_path.read_bytes()
    )
    with pytest.raises(coverage.CaptureCoverageError, match="baseline.*identit"):
        validate(case)


def test_wrong_baseline_commit_is_rejected(tmp_path):
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID],
        actions=[profile_action()],
    )
    case["expectations"]["baseline"]["commit"] = "b" * 40

    with pytest.raises(coverage.CaptureCoverageError, match="baseline commit"):
        validate(case)


def test_duplicate_outcomes_missing_selected_identity_and_omitted_gap_are_rejected(tmp_path):
    missing = {**PROFILE_ID, "source_id": "missing"}
    selected = [PROFILE_ID, missing]
    base_args = {
        "baseline_records": [{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        "proposed_records": [{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        "selected": selected,
        "actions": [profile_action(), action(missing, "newly-blocked", permission="denied",
                                             reason="permission-denied")],
        "gaps": [{"kind": "missing-reference", "reference": "source-missing"}],
    }
    case = transition(tmp_path / "missing", **base_args)
    case["expectations"]["actions"].pop()
    with pytest.raises(coverage.CaptureCoverageError, match="selected.*outcome"):
        validate(case)

    case = transition(tmp_path / "duplicate", **base_args)
    case["proposed_manifest"]["capture_coverage"]["outcomes"].append(
        copy.deepcopy(case["proposed_manifest"]["capture_coverage"]["outcomes"][-1])
    )
    with pytest.raises(coverage.CaptureCoverageError, match="duplicate.*outcome"):
        validate(case)

    case = transition(tmp_path / "gap", **base_args)
    case["proposed_manifest"]["capture_coverage"]["required_reference_gaps"] = []
    with pytest.raises(coverage.CaptureCoverageError, match="gap"):
        validate(case)


def test_dependent_group_has_explicit_unique_members_and_preserves_existing_bytes(tmp_path):
    first_bytes, second_bytes = b"old first\n", b"old second\n"
    first = record("first", "records/topics/first.md", first_bytes)
    second = record("second", "records/topics/second.md", second_bytes)
    group = {
        "id": "synthetic-dependent-group",
        "members": [identity(first), identity(second)],
        "reason": "one captured artifact cannot be interpreted independently",
        "evidence_reference": "synthetic-group-evidence",
    }
    actions = [
        profile_action(),
        action(first, "deferred-dependent", reason="dependent", group_id=group["id"]),
        action(second, "deferred-dependent", reason="dependent", group_id=group["id"]),
    ]
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**first, "_test_bytes": first_bytes},
                          {**second, "_test_bytes": second_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**first, "_test_bytes": first_bytes},
                          {**second, "_test_bytes": second_bytes}],
        selected=[PROFILE_ID, identity(first), identity(second)],
        actions=actions,
        groups=[group],
    )

    result = validate(case)

    assert result["outcome_counts"]["deferred-dependent"] == 2
    assert len(result["outcomes"]) == 3
    assert (case["proposed_root"] / first["repository_path"]).read_bytes() == first_bytes
    assert (case["proposed_root"] / second["repository_path"]).read_bytes() == second_bytes


def test_new_dependent_identity_must_be_omitted_until_group_is_unblocked(tmp_path):
    existing_bytes = b"old member\n"
    new_bytes = b"new member\n"
    existing = record("existing-member", "records/topics/existing.md", existing_bytes)
    new = record("new-member", "records/topics/new.md", new_bytes)
    group_id = "synthetic-dependent-group"
    group = {
        "id": group_id,
        "members": [identity(existing), identity(new)],
        "reason": "the new update depends on the existing member",
        "evidence_reference": "synthetic-group-evidence",
    }
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes},
                          {**new, "_test_bytes": new_bytes}],
        selected=[PROFILE_ID, identity(existing), identity(new)],
        actions=[profile_action(),
                 action(existing, "deferred-dependent", reason="dependent", group_id=group_id),
                 action(new, "deferred-dependent", reason="dependent", group_id=group_id)],
        groups=[group],
    )

    with pytest.raises(coverage.CaptureCoverageError, match="new dependent identity must have no payload"):
        validate(case)


def test_missing_deferred_existing_identity_is_reported_as_coverage_error(tmp_path):
    existing_bytes = b"prior member\n"
    existing = record("existing-member", "records/topics/existing.md", existing_bytes)
    new = record("new-member", "records/topics/new.md", b"new member\n")
    group_id = "synthetic-dependent-group"
    group = {
        "id": group_id,
        "members": [identity(existing), identity(new)],
        "reason": "the new update depends on the existing member",
        "evidence_reference": "synthetic-group-evidence",
    }
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID, identity(existing), identity(new)],
        actions=[profile_action(),
                 action(existing, "deferred-dependent", reason="dependent", group_id=group_id),
                 action(new, "deferred-dependent", reason="dependent", group_id=group_id)],
        groups=[group],
    )

    with pytest.raises(
        coverage.CaptureCoverageError,
        match="deferred existing identity is missing from proposed records",
    ):
        validate(case)


def test_selected_deferred_identity_cannot_keep_out_of_scope_marker(tmp_path):
    existing_bytes = b"previously out-of-scope record\n"
    existing = record(
        "existing-member",
        "records/topics/existing.md",
        existing_bytes,
        selection_status="retained-out-of-scope",
    )
    new = record("new-member", "records/topics/new.md", b"new member\n")
    group_id = "synthetic-dependent-group"
    group = {
        "id": group_id,
        "members": [identity(existing), identity(new)],
        "reason": "the new update depends on the existing member",
        "evidence_reference": "synthetic-group-evidence",
    }
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**existing, "_test_bytes": existing_bytes}],
        selected=[PROFILE_ID, identity(existing), identity(new)],
        actions=[profile_action(),
                 action(existing, "deferred-dependent", reason="dependent", group_id=group_id),
                 action(new, "deferred-dependent", reason="dependent", group_id=group_id)],
        groups=[group],
    )

    with pytest.raises(coverage.CaptureCoverageError, match="selected identity cannot be marked out of scope"):
        validate(case)


def test_current_permission_profile_and_affected_actions_must_use_fresh_profile(tmp_path):
    old_profile_bytes = b"old permission profile\n"
    old_profile = record(PROFILE_ID["source_id"], PROFILE_PATH, old_profile_bytes,
                         classification="configuration")
    old = record("existing", "records/topics/existing.md", b"old\n")
    case = transition(
        tmp_path,
        baseline_records=[{**old_profile, "_test_bytes": old_profile_bytes},
                          {**old, "_test_bytes": b"old\n"}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "_test_bytes": b"old\n"}],
        selected=[PROFILE_ID, identity(old)],
        actions=[profile_action(), action(old, "stale-retained", permission="revoked",
                                          reason="permission-revoked")],
    )
    case["expectations"]["current_profile"]["authority_state"] = "retained"
    with pytest.raises(coverage.CaptureCoverageError, match="current permission profile"):
        validate(case)

    case["expectations"]["current_profile"]["authority_state"] = "current"
    case["expectations"]["actions"][1]["permission_profile_sha256"] = sha(old_profile_bytes)
    with pytest.raises(coverage.CaptureCoverageError, match="permission.*profile"):
        validate(case)


def test_recovered_record_clears_pending_state_and_unchanged_transition_needs_no_content_commit(tmp_path):
    new_id = {**PROFILE_ID, "source_id": "recovered"}
    blocked_action = action(new_id, "newly-blocked", permission="denied",
                            reason="permission-denied")
    pending_coverage = {
        "version": 1,
        "selection_complete": True,
        "selected_identities": [PROFILE_ID, new_id],
        "required_reference_gaps": [],
        "outcomes": [
            {"identity": PROFILE_ID, "status": "unchanged"},
            {"identity": new_id, "status": "newly-blocked"},
        ],
        "dependent_groups": [],
        "coverage_complete": False,
    }
    recovered = record("recovered", "records/topics/recovered.md", b"recovered current\n")
    recovered_case = transition(
        tmp_path / "recovered",
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**recovered, "_test_bytes": b"recovered current\n"}],
        selected=[PROFILE_ID, new_id],
        actions=[profile_action(), action(recovered, "captured", reason="captured")],
        baseline_coverage=pending_coverage,
    )
    recovered_result = validate(recovered_case)
    assert recovered_result["coverage_complete"] is True
    assert recovered_result["outcome_counts"]["newly-blocked"] == 0

    stable_actions = [profile_action()]
    stable_case = transition(
        tmp_path / "stable",
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID],
        actions=stable_actions,
    )
    stable_case["baseline_manifest_path"].write_bytes(
        json.dumps(stable_case["proposed_manifest"], sort_keys=True).encode("utf-8")
    )
    stable_case["expectations"]["baseline"]["manifest_sha256"] = sha(
        stable_case["baseline_manifest_path"].read_bytes()
    )
    result = validate(stable_case)
    assert result["content_change_required"] is False


def test_validator_keeps_legacy_snapshots_readable_but_requires_transition_evidence(tmp_path):
    root = tmp_path / "legacy"
    old_bytes = b"frozen old bytes\n"
    frozen = record("frozen", "records/topics/frozen.md", old_bytes,
                    selection_status="retained-out-of-scope")
    root, manifest_path, manifest = write_snapshot(
        root,
        {"schema_version": 1, "records": [frozen]},
        [{**frozen, "_bytes": old_bytes}],
    )
    assert validator.validate(root, manifest_path)["record_count"] == 1

    manifest["capture_coverage"] = {"version": 2}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(validator.SnapshotError, match="capture coverage"):
        validator.validate(root, manifest_path)

    manifest["capture_coverage"] = {"version": 1}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(validator.SnapshotError, match="expectations|baseline"):
        validator.validate(root, manifest_path)


def test_transition_cannot_strip_existing_coverage_contract(tmp_path):
    previous_coverage = {
        "version": 1,
        "selection_complete": True,
        "selected_identities": [PROFILE_ID],
        "required_reference_gaps": [],
        "outcomes": [{"identity": PROFILE_ID, "status": "unchanged"}],
        "dependent_groups": [],
        "coverage_complete": True,
    }
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}],
        selected=[PROFILE_ID],
        actions=[profile_action()],
        baseline_coverage=previous_coverage,
    )
    case["proposed_manifest"].pop("capture_coverage")

    with pytest.raises(coverage.CaptureCoverageError, match="strip|missing.*capture coverage"):
        validate(case)


def test_incomplete_selection_cannot_classify_prior_identity_as_out_of_scope(tmp_path):
    old_bytes = b"prior record\n"
    old = record("prior", "records/topics/prior.md", old_bytes)
    case = transition(
        tmp_path,
        baseline_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES}, {**old, "_test_bytes": old_bytes}],
        proposed_records=[{**PROFILE, "_test_bytes": PROFILE_BYTES},
                          {**old, "selection_status": "retained-out-of-scope", "_test_bytes": old_bytes}],
        selected=[PROFILE_ID],
        actions=[profile_action(), action(old, "stored-only", permission="not-evaluated",
                                          reason="confirmed-out-of-scope")],
        selection_complete=False,
    )
    with pytest.raises(coverage.CaptureCoverageError, match="requires complete selection"):
        validate(case)
