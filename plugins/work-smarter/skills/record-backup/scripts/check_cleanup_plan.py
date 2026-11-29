#!/usr/bin/env python3
"""Validate a proposed backup-copy removal and separate permission actions."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - depends on the user's Python environment
    yaml = None


IDENTITY_FIELDS = ("source_provider", "source_container", "source_id")
OBJECT_ID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _load_script(name: str):
    path = Path(__file__).with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"record_backup_{name}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {name} helper")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


capture_coverage = _load_script("capture_coverage")
destination_preservation = _load_script("check_destination_preservation")
permission_checker = _load_script("check_permission")
verify_download = _load_script("verify_download")
destination_policy = _load_script("destination_policy")


class CleanupPlanError(ValueError):
    """Raised when cleanup evidence does not support the exact proposed plan."""


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CleanupPlanError(f"{field} must be non-empty text")
    return value


def _identity(value: object, field: str) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(IDENTITY_FIELDS):
        raise CleanupPlanError(
            f"{field} must contain exactly {', '.join(IDENTITY_FIELDS)}"
        )
    if any(not isinstance(value[name], str) or not value[name].strip()
           for name in IDENTITY_FIELDS):
        raise CleanupPlanError(f"{field} requires non-empty identity fields")
    return {name: value[name] for name in IDENTITY_FIELDS}


def _identity_key(value: object, field: str) -> tuple[str, str, str]:
    normalized = _identity(value, field)
    return tuple(normalized[name] for name in IDENTITY_FIELDS)


def _safe_relative_path(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise CleanupPlanError(f"{field} must be a safe relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or value != path.as_posix() or ".." in path.parts:
        raise CleanupPlanError(f"{field} must be a safe relative path")
    return path.as_posix()


def _snapshot(root_value: object, field: str, algorithm: str):
    try:
        tree_id, inventory, files = destination_preservation.hash_snapshot_tree(root_value, field, algorithm)
    except destination_preservation.PreservationError as exc:
        raise CleanupPlanError(str(exc)) from exc
    root = Path(root_value)
    manifest_path = root / "backup-index.json"
    try:
        manifest, manifest_bytes = capture_coverage._read_manifest(
            manifest_path, f"{field} backup-index.json"
        )
        if "capture_coverage" in manifest:
            capture_coverage._extension(manifest, field)
        records = capture_coverage._record_index(manifest, root, field)
    except (capture_coverage.CaptureCoverageError, OSError, ValueError, TypeError) as exc:
        raise CleanupPlanError(f"invalid {field} snapshot: {exc}") from exc
    return {
        "root": root,
        "tree_id": tree_id,
        "inventory": inventory,
        "files": files,
        "manifest": manifest,
        "manifest_bytes": manifest_bytes,
        "records": records,
    }


def _evidence_file(evidence_root: Path, value: object, field: str) -> Path:
    relative = _safe_relative_path(value, field)
    if evidence_root.is_symlink() or not evidence_root.is_dir():
        raise CleanupPlanError("evidence_root is missing or unsafe")
    path = evidence_root / relative
    if path.is_symlink() or not path.is_file():
        raise CleanupPlanError(f"{field} is unavailable")
    try:
        path.resolve().relative_to(evidence_root.resolve())
    except (OSError, ValueError) as exc:
        raise CleanupPlanError(f"{field} escapes evidence_root") from exc
    return path


def _version(value: object, field: str) -> object:
    if isinstance(value, str) and value.strip():
        return value
    if type(value) is int:
        return value
    raise CleanupPlanError(f"{field} must be a non-empty string or integer")


def _canonical_profile(profile_bytes: bytes) -> dict[str, Any]:
    if yaml is None:
        raise CleanupPlanError("PyYAML is required to parse the canonical permission profile")

    class UniqueKeyLoader(yaml.SafeLoader):
        pass

    def construct_mapping(loader, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as exc:
                raise CleanupPlanError("canonical permission profile contains an invalid mapping key") from exc
            if duplicate:
                raise CleanupPlanError("canonical permission profile contains a duplicate YAML key")
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping
    )
    try:
        profile = yaml.load(profile_bytes, Loader=UniqueKeyLoader)
    except (yaml.YAMLError, UnicodeDecodeError, CleanupPlanError) as exc:
        raise CleanupPlanError(f"canonical permission profile is invalid YAML: {exc}") from exc
    if not isinstance(profile, dict):
        raise CleanupPlanError("canonical permission profile must be a YAML object")
    return profile


def _validate_removals(
    values: object,
    baseline_records: dict[tuple[str, str, str], dict[str, Any]],
    baseline_root: Path,
    evidence_root: Path,
    protected_roots: list[str],
) -> tuple[list[dict[str, Any]], set[tuple[str, str, str]]]:
    if not isinstance(values, list) or not values:
        raise CleanupPlanError("removals must be a non-empty list")
    normalized: list[dict[str, Any]] = []
    identities: set[tuple[str, str, str]] = set()
    paths: set[str] = set()
    for index, item in enumerate(values):
        label = f"removals[{index}]"
        fields = {
            "identity", "repository_path", "source_version", "representation",
            "source_download", "authorization",
        }
        if not isinstance(item, dict) or set(item) != fields:
            raise CleanupPlanError(f"{label} has missing or unsupported fields")
        key = _identity_key(item["identity"], f"{label}.identity")
        if key in identities:
            raise CleanupPlanError("duplicate cleanup identity makes the removal ambiguous")
        identities.add(key)
        record = baseline_records.get(key)
        if record is None:
            raise CleanupPlanError(f"{label} identity is not present in the verified baseline")
        repository_path = _safe_relative_path(item["repository_path"], f"{label}.repository_path")
        path_key = repository_path.casefold()
        if path_key in paths:
            raise CleanupPlanError("duplicate cleanup path makes the removal ambiguous")
        paths.add(path_key)
        if repository_path != record.get("repository_path"):
            raise CleanupPlanError(f"{label} repository path differs from the baseline")
        for protected in protected_roots:
            if (repository_path == protected or repository_path.startswith(protected + "/")
                    or protected.startswith(repository_path + "/")):
                raise CleanupPlanError(f"{label} path overlaps a protected destination root")

        baseline_has_version = "source_version" in record
        raw_version = item.get("source_version")
        if raw_version is None:
            if baseline_has_version:
                raise CleanupPlanError(
                    f"{label} source version is unavailable but the verified baseline records one"
                )
            current_version = None
        else:
            current_version = _version(raw_version, f"{label}.source_version")
            if baseline_has_version and current_version != record["source_version"]:
                raise CleanupPlanError(f"{label} source version differs from the verified baseline")
        representation = _text(item.get("representation"), f"{label}.representation")
        if "representation" in record and record["representation"] != representation:
            raise CleanupPlanError(f"{label} representation differs from the verified baseline")
        download = item.get("source_download")
        download_fields = {"path", "encoding", "byte_size", "sha256", "evidence_reference"}
        if not isinstance(download, dict) or set(download) != download_fields:
            raise CleanupPlanError(f"{label} requires current source evidence")
        download_path = _evidence_file(evidence_root, download.get("path"), f"{label} source download")
        _text(download.get("evidence_reference"), f"{label}.source_download.evidence_reference")
        try:
            source_bytes = verify_download.verified_bytes(
                download_path.read_bytes(),
                download.get("encoding"),
                download.get("byte_size"),
                download.get("sha256"),
            )
        except (OSError, ValueError) as exc:
            raise CleanupPlanError(f"{label} source download is not verified: {exc}") from exc
        try:
            destination_bytes = capture_coverage._record_file_path(
                baseline_root, repository_path, "baseline"
            ).read_bytes()
        except (capture_coverage.CaptureCoverageError, OSError) as exc:
            raise CleanupPlanError(
                f"{label} verified destination copy is unavailable: {exc}"
            ) from exc
        if source_bytes != destination_bytes:
            raise CleanupPlanError("source and destination bytes differ")

        if not isinstance(item.get("authorization"), dict):
            raise CleanupPlanError(f"{label} requires explicit removal authorization")
        authorization = item["authorization"]
        if set(authorization) != {"authorized", "authorized_by", "reference"}:
            raise CleanupPlanError(f"{label} authorization has missing or unsupported fields")
        if authorization.get("authorized") is not True:
            raise CleanupPlanError(f"{label} removal is not explicitly authorized")
        authorized_by = _text(
            authorization.get("authorized_by"), f"{label}.authorization.authorized_by"
        )
        if authorized_by != record.get("owner"):
            raise CleanupPlanError(
                f"{label} removal authorization does not match the current record owner"
            )
        authorization_reference = _text(
            authorization.get("reference"), f"{label}.authorization.reference"
        )
        source_evidence_reference = _text(
            download.get("evidence_reference"), f"{label}.source_download.evidence_reference"
        )
        normalized.append({
            "identity": {name: item["identity"][name] for name in IDENTITY_FIELDS},
            "key": key,
            "repository_path": repository_path,
            "source_version": current_version,
            "representation": representation,
            "owner": record["owner"],
            "authorized_by": authorized_by,
            "authorization_reference": authorization_reference,
            "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
            "destination_sha256": hashlib.sha256(destination_bytes).hexdigest(),
            "evidence_reference": source_evidence_reference,
        })
    return normalized, identities


def _validate_permission_profile(
    value: object,
    evidence_root: Path,
    proposed_root: Path,
    baseline_records: dict[tuple[str, str, str], dict[str, Any]],
    proposed_records: dict[tuple[str, str, str], dict[str, Any]],
    destination: dict[str, str],
    removal_keys: set[tuple[str, str, str]],
) -> dict[str, Any]:
    required = {
        "owner", "identity", "profile_bytes_path", "expected_sha256",
        "readback_sha256", "readback_reference", "grants", "proposed_grants",
        "approved_data_types", "proposed_approved_data_types", "grant_removals",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise CleanupPlanError("permission_profile has missing or unsupported fields")
    owner = _text(value.get("owner"), "permission_profile.owner")
    identity = value.get("identity")
    if not isinstance(identity, dict) or set(identity) != {"provider", "container", "id", "path"}:
        raise CleanupPlanError("permission_profile.identity is incomplete")
    for name, item in identity.items():
        _text(item, f"permission_profile.identity.{name}")
    profile_key = _identity_key({
        "source_provider": identity["provider"],
        "source_container": identity["container"],
        "source_id": identity["id"],
    }, "permission_profile.identity")
    if profile_key not in baseline_records or profile_key not in proposed_records:
        raise CleanupPlanError("canonical permission profile is missing from the snapshot transition")
    if profile_key in removal_keys:
        raise CleanupPlanError("cleanup plan cannot remove the canonical permission profile")
    profile_record = proposed_records[profile_key]
    if (profile_record.get("classification") != "configuration"
            or profile_record.get("source_path") != identity["path"]):
        raise CleanupPlanError("proposed permission-profile record does not match its canonical identity")
    if profile_record.get("owner") != owner:
        raise CleanupPlanError("permission-profile owner differs from its indexed canonical owner")
    profile_path = _evidence_file(
        evidence_root, value.get("profile_bytes_path"), "permission_profile.profile_bytes_path"
    )
    try:
        profile_bytes = profile_path.read_bytes()
    except OSError as exc:
        raise CleanupPlanError(f"canonical permission profile is unavailable: {exc}") from exc
    actual_hash = hashlib.sha256(profile_bytes).hexdigest()
    expected_hash = value.get("expected_sha256")
    readback_hash = value.get("readback_sha256")
    if not isinstance(expected_hash, str) or not SHA256.fullmatch(expected_hash):
        raise CleanupPlanError("expected permission-profile hash is invalid")
    if not isinstance(readback_hash, str) or not SHA256.fullmatch(readback_hash):
        raise CleanupPlanError("current permission-profile readback hash is invalid")
    if actual_hash != readback_hash or actual_hash != expected_hash:
        raise CleanupPlanError("permission profile changed; require fresh owner readback")
    _text(value.get("readback_reference"), "permission_profile.readback_reference")
    try:
        proposed_profile_bytes = capture_coverage._record_file_path(
            proposed_root, profile_record["repository_path"], "proposed"
        ).read_bytes()
    except (capture_coverage.CaptureCoverageError, OSError, KeyError) as exc:
        raise CleanupPlanError(f"proposed permission profile is unavailable: {exc}") from exc
    if proposed_profile_bytes != profile_bytes:
        raise CleanupPlanError("proposed snapshot does not contain the current permission profile bytes")

    canonical = _canonical_profile(profile_bytes)
    profile_config = canonical.get("profile")
    sensitive = canonical.get("sensitive_backup")
    if not isinstance(profile_config, dict) or not isinstance(sensitive, dict):
        raise CleanupPlanError("canonical permission profile is missing profile or sensitive_backup data")
    expected_identity = {
        "provider": profile_config.get("provider"),
        "container": profile_config.get("container"),
        "id": profile_config.get("id"),
        "path": profile_config.get("path"),
    }
    if expected_identity != identity:
        raise CleanupPlanError("permission-profile identity differs from canonical profile bytes")
    if sensitive.get("owner") != owner:
        raise CleanupPlanError("permission-profile owner differs from canonical profile bytes")

    grants = value.get("grants")
    proposed_grants = value.get("proposed_grants")
    approvals = value.get("approved_data_types")
    proposed_approvals = value.get("proposed_approved_data_types")
    grant_removals = value.get("grant_removals")
    if not all(isinstance(items, list) for items in (
        grants, proposed_grants, approvals, proposed_approvals, grant_removals
    )):
        raise CleanupPlanError("permission profile grant and approval collections must be lists")
    canonical_grants = sensitive.get("grants", [])
    canonical_approvals = sensitive.get("approved_data_types", [])
    if not isinstance(canonical_grants, list) or not isinstance(canonical_approvals, list):
        raise CleanupPlanError("canonical permission profile grant and approval collections must be lists")
    by_id: dict[str, dict[str, Any]] = {}
    try:
        for entry in grants:
            permission_checker.validate_grant(entry)
        for entry in approvals:
            permission_checker.validate_data_type_approval(entry)
    except (ValueError, TypeError, KeyError) as exc:
        raise CleanupPlanError(f"current permission-profile entry is invalid: {exc}") from exc
    for entry in [*grants, *approvals]:
        grant_id = _text(entry.get("id"), "permission profile authorization id")
        if grant_id in by_id:
            raise CleanupPlanError("permission profile contains duplicate authorization IDs")
        by_id[grant_id] = entry
    try:
        for entry in proposed_grants:
            permission_checker.validate_grant(entry)
    except (ValueError, TypeError, KeyError) as exc:
        raise CleanupPlanError(f"proposed grant is invalid: {exc}") from exc
    try:
        for entry in proposed_approvals:
            permission_checker.validate_data_type_approval(entry)
    except (ValueError, TypeError, KeyError) as exc:
        raise CleanupPlanError(f"proposed data-type approval is invalid: {exc}") from exc

    grant_action_ids: set[str] = set()
    for index, action in enumerate(grant_removals):
        label = f"permission_profile.grant_removals[{index}]"
        fields = {"id", "identity", "authorized", "authorized_by", "reference"}
        if not isinstance(action, dict) or set(action) != fields:
            raise CleanupPlanError(f"{label} has missing or unsupported fields")
        grant_id = _text(action.get("id"), f"{label}.id")
        if grant_id in grant_action_ids:
            raise CleanupPlanError("duplicate permission-removal action")
        grant_action_ids.add(grant_id)
        current = by_id.get(grant_id)
        if current is None or "content_scope" not in current:
            raise CleanupPlanError(f"{label} does not name an existing per-file grant")
        action_identity = _identity_key(action.get("identity"), f"{label}.identity")
        if action_identity not in removal_keys:
            raise CleanupPlanError(
                f"{label} grant is not associated with an approved backup removal"
            )
        if action_identity != _identity_key(
            {name: current.get(name) for name in IDENTITY_FIELDS}, f"{label} grant identity"
        ):
            raise CleanupPlanError(f"{label} identity differs from the current grant")
        if current.get("revoked") is True:
            raise CleanupPlanError("explicit revocations must remain in the canonical profile")
        if current.get("destination") != destination:
            raise CleanupPlanError(f"{label} grant belongs to a different destination")
        if action.get("authorized") is not True or action.get("authorized_by") != owner:
            raise CleanupPlanError(f"{label} requires separate exact owner authorization")
        _text(action.get("reference"), f"{label}.reference")

    if grants != canonical_grants or approvals != canonical_approvals:
        raise CleanupPlanError(
            "permission profile grants and approvals differ from the verified canonical profile bytes"
        )

    expected_grants = [entry for entry in grants if entry.get("id") not in grant_action_ids]
    if proposed_grants != expected_grants:
        raise CleanupPlanError(
            "proposed grants differ from the separately authorized exact removals"
        )
    if proposed_approvals != approvals:
        raise CleanupPlanError("approved data-type exceptions cannot change in this cleanup plan")

    associated = [
        entry for entry in grants
        if _identity_key(
            {name: entry.get(name) for name in IDENTITY_FIELDS},
            "permission_profile.grants identity",
        ) in removal_keys and entry.get("destination") == destination
    ]

    def grant_summary(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": entry["id"],
            "identity": {name: entry[name] for name in IDENTITY_FIELDS},
            "destination": dict(entry["destination"]),
            "sensitivity_classes": list(entry["sensitivity_classes"]),
            "content_scope": dict(entry["content_scope"]),
            "revoked": entry["revoked"],
        }

    return {
        "owner": owner,
        "identity": dict(identity),
        "sha256": actual_hash,
        "remaining_grants": [grant_summary(entry) for entry in proposed_grants],
        "grant_changes": [
            {"id": action["id"], "identity": action["identity"]}
            for action in grant_removals
        ],
        "associated_grants": [grant_summary(entry) for entry in associated],
        "readback_reference": value["readback_reference"],
    }


def validate_plan(packet: object) -> dict[str, Any]:
    """Check supplied removal, permission, and preservation evidence without writes."""
    fields = {
        "schema_version", "destination", "evidence_root", "baseline", "proposed",
        "removals", "permission_profile", "preservation_packet",
    }
    if not isinstance(packet, dict) or set(packet) != fields:
        raise CleanupPlanError("cleanup plan has missing or unsupported fields")
    if type(packet.get("schema_version")) is not int or packet["schema_version"] != 1:
        raise CleanupPlanError("unsupported cleanup-plan version")
    destination = packet.get("destination")
    if not isinstance(destination, dict) or set(destination) != {"repository", "branch"}:
        raise CleanupPlanError("destination must contain repository and branch")
    destination = {
        name: _text(destination[name], f"destination.{name}")
        for name in ("repository", "branch")
    }
    evidence_root = Path(_text(packet.get("evidence_root"), "evidence_root"))
    if evidence_root.is_symlink() or not evidence_root.is_dir():
        raise CleanupPlanError("evidence_root is missing or unsafe")

    preservation_packet = packet.get("preservation_packet")
    try:
        preservation_result = destination_preservation.check_preservation(preservation_packet)
    except (destination_preservation.PreservationError, TypeError) as exc:
        raise CleanupPlanError(f"complete preservation evidence is invalid: {exc}") from exc
    if preservation_result.get("destination") != destination:
        raise CleanupPlanError("preservation evidence is bound to a different destination")

    baseline_packet = packet.get("baseline")
    baseline_fields = {"root", "commit", "tree_id", "evidence_reference"}
    if not isinstance(baseline_packet, dict) or set(baseline_packet) != baseline_fields:
        raise CleanupPlanError("baseline must bind a root, commit, tree, and evidence reference")
    proposed_packet = packet.get("proposed")
    if not isinstance(proposed_packet, dict) or set(proposed_packet) != {"root", "evidence_reference"}:
        raise CleanupPlanError("proposed stage must bind a root and evidence reference")
    commit = baseline_packet.get("commit")
    tree_id = baseline_packet.get("tree_id")
    if not isinstance(commit, str) or not OBJECT_ID.fullmatch(commit):
        raise CleanupPlanError("baseline commit must be a full Git object ID")
    if not isinstance(tree_id, str) or not OBJECT_ID.fullmatch(tree_id):
        raise CleanupPlanError("baseline tree_id must be a full Git object ID")
    if len(commit) != len(tree_id):
        raise CleanupPlanError("baseline commit and tree object formats differ")
    _text(baseline_packet.get("evidence_reference"), "baseline.evidence_reference")
    _text(proposed_packet.get("evidence_reference"), "proposed.evidence_reference")
    preservation_baseline = preservation_packet.get("baseline", {})
    preservation_stage = preservation_packet.get("staged", {})
    if (baseline_packet["commit"] != preservation_baseline.get("commit")
            or baseline_packet["tree_id"] != preservation_baseline.get("tree_id")
            or baseline_packet["evidence_reference"] != preservation_baseline.get("evidence_id")):
        raise CleanupPlanError("baseline differs from destination-preservation evidence")
    if proposed_packet["evidence_reference"] != preservation_stage.get("evidence_id"):
        raise CleanupPlanError("proposed stage differs from destination-preservation evidence")
    publications = preservation_packet.get("publications", [])
    if publications and publications[0].get("tree_id") != preservation_stage.get("tree_id"):
        raise CleanupPlanError("cleanup content commit does not bind to the proposed staged tree")

    algorithm = "sha1" if len(tree_id) == 40 else "sha256"
    baseline = _snapshot(baseline_packet.get("root"), "baseline", algorithm)
    proposed = _snapshot(proposed_packet.get("root"), "proposed", algorithm)
    if baseline["tree_id"] != tree_id:
        raise CleanupPlanError("baseline root differs from independently verified tree")
    if proposed["tree_id"] != preservation_stage.get("tree_id"):
        raise CleanupPlanError("proposed root differs from preservation staged tree")

    protected_roots = preservation_result["protected_roots"]
    normalized_removals, removal_keys = _validate_removals(
        packet.get("removals"), baseline["records"], baseline["root"],
        evidence_root, protected_roots,
    )

    old_records = baseline["records"]
    new_records = proposed["records"]
    if set(old_records) - set(new_records) != removal_keys:
        raise CleanupPlanError("proposed manifest edits do not match the approved removals")
    if set(new_records) - set(old_records):
        raise CleanupPlanError("cleanup plan cannot add manifest identities")
    for key in set(old_records) & set(new_records):
        if old_records[key] != new_records[key]:
            raise CleanupPlanError("cleanup plan changed an unapproved manifest record")
    baseline_metadata = {
        name: value for name, value in baseline["manifest"].items()
        if name not in {"records", "capture_coverage"}
    }
    proposed_metadata = {
        name: value for name, value in proposed["manifest"].items()
        if name not in {"records", "capture_coverage"}
    }
    if baseline_metadata != proposed_metadata:
        raise CleanupPlanError("cleanup plan changed unrelated manifest metadata")
    coverage_result = None
    if ("capture_coverage" in baseline["manifest"]
            or "capture_coverage" in proposed["manifest"]):
        coverage_removals = [
            {name: item[name] for name in (
                "identity", "repository_path", "owner", "authorized_by",
                "authorization_reference", "source_sha256", "destination_sha256",
                "evidence_reference",
            )}
            for item in normalized_removals
        ]
        try:
            coverage_result = capture_coverage.validate_cleanup_transition(
                baseline_root=baseline["root"],
                baseline_manifest=baseline["manifest"],
                proposed_root=proposed["root"],
                proposed_manifest=proposed["manifest"],
                authorized_removals=coverage_removals,
            )
        except capture_coverage.CaptureCoverageError as exc:
            raise CleanupPlanError(f"invalid capture-coverage cleanup transition: {exc}") from exc

    old_files = baseline["files"]
    new_files = proposed["files"]
    removed_files = set(old_files) - set(new_files)
    added_files = set(new_files) - set(old_files)
    changed_files = {path for path in set(old_files) & set(new_files)
                     if old_files[path] != new_files[path]}
    expected_paths = {item["repository_path"] for item in normalized_removals}
    if removed_files != expected_paths:
        raise CleanupPlanError("cleanup stage contains unrelated or missing file deletions")
    if added_files:
        raise CleanupPlanError("cleanup stage adds unrelated files")
    if changed_files != {"backup-index.json"}:
        raise CleanupPlanError("cleanup stage must edit only the backup manifest")
    if baseline["manifest_bytes"] == proposed["manifest_bytes"]:
        raise CleanupPlanError("cleanup manifest does not record the approved removals")

    permission = _validate_permission_profile(
        packet.get("permission_profile"), evidence_root, proposed["root"],
        baseline["records"], proposed["records"], destination, removal_keys,
    )
    removed = sorted(
        ({"identity": item["identity"], "repository_path": item["repository_path"]}
         for item in normalized_removals),
        key=lambda item: (item["repository_path"].casefold(), item["repository_path"]),
    )
    return {
        "status": "plan-valid",
        "capture_coverage": coverage_result,
        "destination": destination,
        "baseline_commit": commit,
        "baseline_tree_id": tree_id,
        "proposed_tree_id": proposed["tree_id"],
        "removed": removed,
        "preservation": preservation_result,
        "permission_profile": {
            "identity": permission["identity"],
            "sha256": permission["sha256"],
            "readback_reference": permission["readback_reference"],
        },
        "associated_grants": permission["associated_grants"],
        "remaining_grants": permission["remaining_grants"],
        "grant_changes": permission["grant_changes"],
        "limitations": [
            "evidence references and authorization provenance are not authenticated",
            "this check does not publish removals or write the canonical permission profile",
            "fresh source, owner, profile, and destination reads are required immediately before publication",
        ],
    }


def _load_packet(path: Path) -> object:
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=destination_policy.unique_object,
        )
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise CleanupPlanError(f"invalid cleanup-plan input: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="run-local JSON cleanup evidence packet")
    args = parser.parse_args(argv)
    try:
        result = validate_plan(_load_packet(args.input))
    except (ValueError, TypeError, OSError) as exc:
        print(json.dumps({"status": "rejected", "reason": str(exc)}, sort_keys=True))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
