"""Validate supplied capture-coverage transition evidence.

This module checks that a proposed snapshot agrees with separately supplied
baseline, selection, permission, and action evidence. It does not fetch source
providers or establish the provenance of those evidence packets.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any


VERSION = 1
IDENTITY_FIELDS = ("source_provider", "source_container", "source_id")
COMMIT_ID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
OUTCOME_STATUSES = {
    "captured",
    "unchanged",
    "stale-retained",
    "newly-blocked",
    "deferred-dependent",
    "stored-only",
    "unselected-retained",
    "owner-removed",
}
CURRENT_STATUSES = {"captured", "unchanged"}
BLOCKED_REASONS = {
    "permission-denied",
    "permission-revoked",
    "source-inaccessible",
    "source-unstable",
    "identity-unresolved",
}


def _load_destination_policy():
    path = Path(__file__).with_name("destination_policy.py")
    spec = importlib.util.spec_from_file_location("record_backup_destination_policy", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load destination policy helper")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


destination_policy = _load_destination_policy()


class CaptureCoverageError(ValueError):
    """Raised when a proposed capture transition is inconsistent."""


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _identity(value: object, field: str) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(IDENTITY_FIELDS):
        raise CaptureCoverageError(
            f"{field} must contain exactly {', '.join(IDENTITY_FIELDS)}"
        )
    if any(not _text(value.get(name)) for name in IDENTITY_FIELDS):
        raise CaptureCoverageError(f"{field} requires non-empty scoped identity fields")
    return {name: value[name] for name in IDENTITY_FIELDS}


def _identity_key(value: object, field: str) -> tuple[str, str, str]:
    normalized = _identity(value, field)
    return tuple(normalized[name] for name in IDENTITY_FIELDS)


def _identity_set(values: object, field: str) -> tuple[list[dict[str, str]], set[tuple[str, str, str]]]:
    if not isinstance(values, list):
        raise CaptureCoverageError(f"{field} must be a list")
    normalized = []
    keys = set()
    for index, value in enumerate(values):
        item = _identity(value, f"{field}[{index}]")
        key = _identity_key(item, f"{field}[{index}]")
        if key in keys:
            raise CaptureCoverageError(f"duplicate identity in {field}")
        keys.add(key)
        normalized.append(item)
    return normalized, keys


def _safe_record_path(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise CaptureCoverageError(f"{field} must be a safe relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise CaptureCoverageError(f"{field} must be a safe relative path")
    if path.parts[:1] != ("records",) or len(path.parts) < 2:
        raise CaptureCoverageError(f"{field} must be under records/")
    return path.as_posix()


def _record_file_path(root: Path, relative: str, field: str) -> Path:
    if root.is_symlink() or not root.is_dir():
        raise CaptureCoverageError(f"{field} root is not a directory: {root}")
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise CaptureCoverageError(f"missing or unsafe {field} record: {relative}")
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError) as exc:
        raise CaptureCoverageError(f"could not read {field} record {relative}: {exc}") from exc
    return path


def _file_digest(root: Path, relative: str, field: str) -> tuple[int, str]:
    path = _record_file_path(root, relative, field)
    try:
        byte_size = 0
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                byte_size += len(chunk)
                hasher.update(chunk)
        return byte_size, hasher.hexdigest()
    except (OSError, ValueError) as exc:
        raise CaptureCoverageError(f"could not read {field} record {relative}: {exc}") from exc


def _record_index(
    manifest: object,
    root: Path,
    field: str,
    validated_digests: dict[str, tuple[int, str]] | None = None,
):
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise CaptureCoverageError(f"{field} manifest schema_version must be 1")
    records = manifest.get("records")
    if not isinstance(records, list):
        raise CaptureCoverageError(f"{field} manifest records must be a list")

    by_identity: dict[tuple[str, str, str], dict[str, Any]] = {}
    paths_by_key: set[str] = set()
    indexed_paths = set()
    for index, record in enumerate(records):
        label = f"{field} manifest records[{index}]"
        if not isinstance(record, dict):
            raise CaptureCoverageError(f"{label} must be an object")
        record_identity = {name: record.get(name) for name in IDENTITY_FIELDS}
        key = _identity_key(record_identity, label)
        if key in by_identity:
            raise CaptureCoverageError(f"duplicate source identity in {field} manifest")
        for name in ("source_path", "owner", "classification"):
            if not _text(record.get(name)):
                raise CaptureCoverageError(f"{label}.{name} must be non-empty")
        if "selection_status" in record and record["selection_status"] != "retained-out-of-scope":
            raise CaptureCoverageError(f"{label}.selection_status is invalid")
        path = _safe_record_path(record.get("repository_path"), f"{label}.repository_path")
        indexed_paths.add(path)
        path_key = path.casefold()
        if path_key in paths_by_key:
            raise CaptureCoverageError(f"duplicate repository path in {field} manifest")
        paths_by_key.add(path_key)
        size = record.get("byte_size")
        digest = record.get("sha256")
        if type(size) is not int or size < 0:
            raise CaptureCoverageError(f"{label}.byte_size must be a non-negative integer")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise CaptureCoverageError(f"{label}.sha256 must be lowercase hexadecimal")
        if validated_digests is None:
            actual_size, actual_digest = _file_digest(root, path, field)
        else:
            _record_file_path(root, path, field)
            evidence = validated_digests.get(path)
            if (not isinstance(evidence, tuple) or len(evidence) != 2
                    or type(evidence[0]) is not int or not isinstance(evidence[1], str)):
                raise CaptureCoverageError(f"{field} validated file digests are incomplete")
            actual_size, actual_digest = evidence
        if actual_size != size or actual_digest != digest:
            raise CaptureCoverageError(f"{field} record content mismatch: {path}")
        by_identity[key] = record
    if validated_digests is not None and set(validated_digests) != indexed_paths:
        raise CaptureCoverageError(f"{field} validated file digests do not match manifest paths")
    return by_identity


def _read_manifest(path: Path, field: str) -> tuple[dict[str, Any], bytes]:
    if path.is_symlink() or not path.is_file():
        raise CaptureCoverageError(f"missing or unsafe {field} manifest: {path}")
    try:
        content = path.read_bytes()
        manifest = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_object)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CaptureCoverageError(f"invalid {field} manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise CaptureCoverageError(f"{field} manifest must be an object")
    return manifest, content


def _verified_empty_baseline(root: Path, manifest_path: Path) -> tuple[dict[str, Any], bytes, dict]:
    if root.is_symlink() or not root.is_dir():
        raise CaptureCoverageError("verified-empty baseline root is missing or unsafe")
    expected_manifest = root / "backup-index.json"
    try:
        if manifest_path.resolve(strict=False) != expected_manifest.resolve(strict=False):
            raise CaptureCoverageError("verified-empty baseline must use its root backup-index.json path")
    except OSError as exc:
        raise CaptureCoverageError(f"could not resolve verified-empty baseline path: {exc}") from exc
    try:
        root_entries = list(root.iterdir())
    except OSError as exc:
        raise CaptureCoverageError(f"could not inspect verified-empty baseline root: {exc}") from exc
    if any(entry.name == "backup-index.json" for entry in root_entries):
        raise CaptureCoverageError("verified-empty baseline already has a backup-index.json")

    records_root = root / "records"
    if records_root.is_symlink():
        raise CaptureCoverageError("verified-empty baseline records path is unsafe")
    if records_root.exists():
        if not records_root.is_dir():
            raise CaptureCoverageError("verified-empty baseline records path is not a directory")
        def onerror(error):
            raise CaptureCoverageError(
                f"could not inspect verified-empty baseline records: {error}"
            ) from error

        for directory, directories, files in os.walk(
            records_root, followlinks=False, onerror=onerror
        ):
            current = Path(directory)
            for name in directories:
                child = current / name
                if child.is_symlink() or not child.is_dir():
                    raise CaptureCoverageError("verified-empty baseline contains an unsafe records path")
            for name in files:
                child = current / name
                if child.is_symlink() or not child.is_file():
                    raise CaptureCoverageError("verified-empty baseline contains an unsafe records path")
                raise CaptureCoverageError("verified-empty baseline already contains managed records")
    manifest = {"schema_version": 1, "records": []}
    return manifest, b"", {}


def _unique_object(pairs):
    try:
        return destination_policy.unique_object(pairs)
    except ValueError as exc:
        message = str(exc).replace("duplicate JSON key:", "duplicate object key:", 1)
        raise ValueError(message) from exc


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _same_source_metadata(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return (
        {name: value for name, value in left.items() if name != "selection_status"}
        == {name: value for name, value in right.items() if name != "selection_status"}
    )


def _gap_list(values: object, field: str) -> tuple[list[dict[str, Any]], set[str]]:
    if not isinstance(values, list):
        raise CaptureCoverageError(f"{field} must be a list")
    normalized = []
    canonical = set()
    allowed = {"kind", "identity", "from", "reference", "state", "boundary"}
    for index, value in enumerate(values):
        label = f"{field}[{index}]"
        if not isinstance(value, dict) or set(value) - allowed:
            raise CaptureCoverageError(f"{label} has unsupported fields")
        item = dict(value)
        if not _text(item.get("kind")):
            raise CaptureCoverageError(f"{label}.kind must be non-empty")
        for name in ("identity", "from"):
            if name in item:
                item[name] = _identity(item[name], f"{label}.{name}")
        for name in ("reference", "state", "boundary"):
            if name in item and not _text(item[name]):
                raise CaptureCoverageError(f"{label}.{name} must be non-empty")
        if not any(name in item for name in ("identity", "from", "reference", "boundary")):
            raise CaptureCoverageError(f"{label} requires a scoped identity or reference")
        key = _canonical(item)
        if key in canonical:
            raise CaptureCoverageError(f"duplicate gap in {field}")
        canonical.add(key)
        normalized.append(item)
    return normalized, canonical


def _groups(values: object, field: str):
    if not isinstance(values, list):
        raise CaptureCoverageError(f"{field} must be a list")
    groups = {}
    group_members = {}
    canonical = set()
    all_members = set()
    for index, value in enumerate(values):
        label = f"{field}[{index}]"
        required = {"id", "members", "reason", "evidence_reference"}
        if not isinstance(value, dict) or set(value) != required:
            raise CaptureCoverageError(f"{label} must contain id, members, reason, and evidence_reference")
        group_id = value.get("id")
        if not _text(group_id) or group_id in groups:
            raise CaptureCoverageError(f"{label}.id must be non-empty and unique")
        members, member_keys = _identity_set(value.get("members"), f"{label}.members")
        if len(members) < 2:
            raise CaptureCoverageError(f"{label}.members must contain at least two identities")
        if not _text(value.get("reason")) or not _text(value.get("evidence_reference")):
            raise CaptureCoverageError(f"{label} requires a reason and evidence_reference")
        if all_members & member_keys:
            raise CaptureCoverageError("dependent group members may appear in only one group")
        all_members |= member_keys
        normalized = {
            "id": group_id,
            "members": members,
            "reason": value["reason"],
            "evidence_reference": value["evidence_reference"],
        }
        groups[group_id] = normalized
        group_members[group_id] = member_keys
        canonical.add(_canonical(normalized))
    return groups, group_members, canonical, all_members


def _extension(manifest: dict[str, Any], field: str) -> dict[str, Any]:
    extension = manifest.get("capture_coverage")
    if not isinstance(extension, dict):
        raise CaptureCoverageError(f"{field} is missing capture_coverage")
    if type(extension.get("version")) is not int or extension["version"] != VERSION:
        raise CaptureCoverageError(f"unsupported capture coverage version in {field}")
    required = {
        "version",
        "selection_complete",
        "selected_identities",
        "required_reference_gaps",
        "outcomes",
        "dependent_groups",
        "coverage_complete",
    }
    if set(extension) != required:
        raise CaptureCoverageError(f"{field} capture_coverage has missing or unsupported fields")
    if type(extension["selection_complete"]) is not bool or type(extension["coverage_complete"]) is not bool:
        raise CaptureCoverageError(f"{field} capture coverage completeness fields must be booleans")
    selected, selected_keys = _identity_set(
        extension["selected_identities"], f"{field} capture_coverage.selected_identities"
    )
    gaps, gap_keys = _gap_list(
        extension["required_reference_gaps"], f"{field} capture_coverage.required_reference_gaps"
    )
    if not isinstance(extension["outcomes"], list):
        raise CaptureCoverageError(f"{field} capture_coverage.outcomes must be a list")
    outcomes = {}
    for index, value in enumerate(extension["outcomes"]):
        label = f"{field} capture_coverage.outcomes[{index}]"
        if not isinstance(value, dict):
            raise CaptureCoverageError(f"{label} must be an object")
        status = value.get("status")
        allowed = {"identity", "status"} | ({"group_id"} if status == "deferred-dependent" else set())
        if status == "owner-removed":
            allowed |= {
                "repository_path", "owner", "authorized_by", "authorization_reference",
                "source_sha256", "destination_sha256", "evidence_reference",
            }
        if set(value) != allowed or not isinstance(status, str) or status not in OUTCOME_STATUSES:
            raise CaptureCoverageError(f"{label} has an invalid status or fields")
        key = _identity_key(value.get("identity"), f"{label}.identity")
        if key in outcomes:
            raise CaptureCoverageError("duplicate capture outcome")
        if status == "deferred-dependent" and not _text(value.get("group_id")):
            raise CaptureCoverageError(f"{label}.group_id must be non-empty")
        if status == "owner-removed":
            _safe_record_path(value.get("repository_path"), f"{label}.repository_path")
            if (not _text(value.get("owner")) or value.get("authorized_by") != value.get("owner")
                    or not _text(value.get("authorization_reference"))
                    or not _text(value.get("evidence_reference"))):
                raise CaptureCoverageError(f"{label} requires exact owner-removal authorization evidence")
            for field in ("source_sha256", "destination_sha256"):
                if not isinstance(value.get(field), str) or not SHA256.fullmatch(value[field]):
                    raise CaptureCoverageError(f"{label}.{field} must be lowercase hexadecimal")
            if value["source_sha256"] != value["destination_sha256"]:
                raise CaptureCoverageError(f"{label} source and destination hashes differ")
        outcomes[key] = {key_name: value[key_name] for key_name in value}
        outcomes[key]["identity"] = _identity(value["identity"], f"{label}.identity")
    groups, group_members, group_keys, _ = _groups(
        extension["dependent_groups"], f"{field} capture_coverage.dependent_groups"
    )
    return {
        "raw": extension,
        "selected": selected,
        "selected_keys": selected_keys,
        "gaps": gaps,
        "gap_keys": gap_keys,
        "outcomes": outcomes,
        "groups": groups,
        "group_members": group_members,
        "group_keys": group_keys,
    }


def _validate_selected_action(value: dict[str, Any], label: str, profile_sha256: str) -> None:
    if value.get("permission_profile_sha256") != profile_sha256:
        raise CaptureCoverageError(
            f"{label} does not reference the current permission profile"
        )
    status = value["status"]
    permission = value["permission"]
    if status in CURRENT_STATUSES:
        if permission not in {"allowed", "not-required"} or value["reason"] != status:
            raise CaptureCoverageError(f"{label} has inconsistent current capture evidence")
    elif status in {"stale-retained", "newly-blocked"}:
        if value["reason"] not in BLOCKED_REASONS:
            raise CaptureCoverageError(f"{label} requires an explicit blocked reason")
        if value["reason"] == "permission-denied" and permission != "denied":
            raise CaptureCoverageError(f"{label} permission reason disagrees with current profile")
        if value["reason"] == "permission-revoked" and permission != "revoked":
            raise CaptureCoverageError(f"{label} permission reason disagrees with current profile")
        if permission not in {"allowed", "denied", "revoked", "not-required"}:
            raise CaptureCoverageError(f"{label} has no current permission decision")
    elif status == "deferred-dependent":
        if not _text(value.get("group_id")):
            raise CaptureCoverageError(f"{label}.group_id is required for a deferred action")
        if permission == "not-evaluated":
            raise CaptureCoverageError(f"{label} requires a current permission decision")
    else:
        raise CaptureCoverageError(f"selected identity has invalid outcome: {status}")


def _validate_unselected_action(value: dict[str, Any], label: str) -> None:
    if "permission_profile_sha256" in value or value["permission"] != "not-evaluated":
        raise CaptureCoverageError(f"{label} must not reuse permission authority out of scope")
    status = value["status"]
    if status == "stored-only":
        if value["reason"] != "confirmed-out-of-scope":
            raise CaptureCoverageError(f"{label} requires confirmed out-of-scope evidence")
    elif status == "unselected-retained":
        if value["reason"] != "outside-requested-selection":
            raise CaptureCoverageError(f"{label} requires an explicit selection limit")
    else:
        raise CaptureCoverageError(f"unselected identity has invalid outcome: {status}")


def _actions(values: object, profile_sha256: str, selected_keys: set[tuple[str, str, str]]):
    if not isinstance(values, list):
        raise CaptureCoverageError("expectations.actions must be a list")
    actions = {}
    for index, value in enumerate(values):
        label = f"expectations.actions[{index}]"
        if not isinstance(value, dict):
            raise CaptureCoverageError(f"{label} must be an object")
        required = {"identity", "status", "permission", "reason", "evidence_reference"}
        optional = {"permission_profile_sha256", "group_id", "observed_source_version"}
        if set(value) - (required | optional) or not required <= set(value):
            raise CaptureCoverageError(f"{label} has missing or unsupported fields")
        key = _identity_key(value["identity"], f"{label}.identity")
        if key in actions:
            raise CaptureCoverageError("duplicate action evidence identity")
        status = value["status"]
        if not isinstance(status, str) or status not in OUTCOME_STATUSES:
            raise CaptureCoverageError(f"{label}.status is unsupported")
        permission = value["permission"]
        if not isinstance(permission, str) or permission not in {"allowed", "denied", "revoked", "not-required", "not-evaluated"}:
            raise CaptureCoverageError(f"{label}.permission is unsupported")
        if not _text(value["reason"]) or not _text(value["evidence_reference"]):
            raise CaptureCoverageError(f"{label} requires a reason and evidence_reference")
        if "observed_source_version" in value:
            observed_version = value["observed_source_version"]
            if not (
                _text(observed_version)
                or (type(observed_version) is int and observed_version >= 0)
            ):
                raise CaptureCoverageError(f"{label}.observed_source_version is invalid")
        if key in selected_keys:
            _validate_selected_action(value, label, profile_sha256)
        else:
            _validate_unselected_action(value, label)
        actions[key] = dict(value, identity=_identity(value["identity"], f"{label}.identity"))
    return actions


def validate_transition(
    *,
    baseline_root: Path,
    baseline_manifest_path: Path,
    baseline_commit: str,
    proposed_root: Path,
    proposed_manifest: object,
    expectations: object,
    validated_proposed_digests: dict[str, tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Validate an opt-in coverage transition against supplied evidence.

    The separately supplied ``baseline_commit`` is the caller's independently
    resolved destination identity. This helper compares it with the commitment
    packet, checks the baseline manifest and record bytes, then reconciles the
    selected identities, gaps, outcomes, and proposed payloads. A snapshot
    validator may supply its already-checked proposed file digests.
    """
    if not isinstance(expectations, dict):
        raise CaptureCoverageError("coverage expectations must be an object")
    expected_fields = {
        "schema_version", "baseline", "selected_identities",
        "required_reference_gaps", "selection_complete", "actions",
        "dependent_groups", "current_profile",
    }
    if set(expectations) != expected_fields:
        raise CaptureCoverageError("coverage expectations have missing or unsupported fields")
    if type(expectations.get("schema_version")) is not int or expectations["schema_version"] != 1:
        raise CaptureCoverageError("coverage expectations schema_version must be 1")

    baseline_packet = expectations["baseline"]
    baseline_fields = {"commit", "manifest_sha256", "verified", "evidence_reference", "record_identities"}
    verified_empty = (
        isinstance(baseline_packet, dict)
        and set(baseline_packet) == baseline_fields | {"state"}
        and baseline_packet.get("state") == "verified-empty"
    )
    if (not isinstance(baseline_packet, dict)
            or (set(baseline_packet) != baseline_fields and not verified_empty)):
        raise CaptureCoverageError("baseline expectations have missing or unsupported fields")
    expected_commit = baseline_packet.get("commit")
    if not isinstance(expected_commit, str) or not COMMIT_ID.fullmatch(expected_commit):
        raise CaptureCoverageError("baseline commit must be a full Git object ID")
    if not isinstance(baseline_commit, str) or not COMMIT_ID.fullmatch(baseline_commit):
        raise CaptureCoverageError("resolved baseline commit must be a full Git object ID")
    if expected_commit != baseline_commit:
        raise CaptureCoverageError("baseline commit differs from independent destination binding")
    if baseline_packet.get("verified") is not True or not _text(baseline_packet.get("evidence_reference")):
        raise CaptureCoverageError("baseline requires verified readback evidence")
    expected_baseline, expected_baseline_keys = _identity_set(
        baseline_packet.get("record_identities"), "expectations.baseline.record_identities"
    )
    if verified_empty:
        if baseline_packet.get("manifest_sha256") is not None or expected_baseline:
            raise CaptureCoverageError("verified-empty baseline must have no manifest hash or record identities")
        baseline, baseline_bytes, old_records = _verified_empty_baseline(
            baseline_root, baseline_manifest_path
        )
        baseline_has_coverage = False
    else:
        baseline, baseline_bytes = _read_manifest(baseline_manifest_path, "baseline")
        baseline_has_coverage = "capture_coverage" in baseline
        if baseline_has_coverage:
            _extension(baseline, "baseline")
        old_records = _record_index(baseline, baseline_root, "baseline")
        baseline_digest = hashlib.sha256(baseline_bytes).hexdigest()
        if baseline_packet.get("manifest_sha256") != baseline_digest:
            raise CaptureCoverageError("baseline manifest hash differs from verified baseline evidence")
        if expected_baseline_keys != set(old_records):
            raise CaptureCoverageError("baseline identity set differs from independently expected identities")

    proposed = proposed_manifest
    if not isinstance(proposed, dict):
        raise CaptureCoverageError("proposed manifest must be an object")
    if "capture_coverage" not in proposed:
        if baseline_has_coverage:
            raise CaptureCoverageError("cannot strip an existing capture coverage contract")
        raise CaptureCoverageError("current transition is missing capture coverage")
    current_extension = _extension(proposed, "proposed")
    if validated_proposed_digests is not None and not isinstance(validated_proposed_digests, dict):
        raise CaptureCoverageError("validated proposed file digests must be an object")
    new_records = _record_index(
        proposed, proposed_root, "proposed", validated_proposed_digests
    )

    selected, selected_keys = _identity_set(
        expectations.get("selected_identities"), "expectations.selected_identities"
    )
    gaps, gap_keys = _gap_list(
        expectations.get("required_reference_gaps"), "expectations.required_reference_gaps"
    )
    selection_complete = expectations.get("selection_complete")
    if type(selection_complete) is not bool:
        raise CaptureCoverageError("expectations.selection_complete must be a boolean")
    if current_extension["selected_keys"] != selected_keys:
        raise CaptureCoverageError("proposed selected identities differ from fresh selection evidence")
    if current_extension["gap_keys"] != gap_keys:
        raise CaptureCoverageError("proposed required-reference gaps differ from independent evidence")
    if current_extension["raw"]["selection_complete"] is not selection_complete:
        raise CaptureCoverageError("proposed selection completeness differs from fresh selection evidence")

    profile = expectations["current_profile"]
    profile_fields = {"identity", "repository_path", "sha256", "authority_state", "evidence_reference"}
    if not isinstance(profile, dict) or set(profile) != profile_fields:
        raise CaptureCoverageError("current permission profile expectations are incomplete")
    profile_key = _identity_key(profile.get("identity"), "current_profile.identity")
    if profile.get("authority_state") != "current" or not _text(profile.get("evidence_reference")):
        raise CaptureCoverageError("a current permission profile readback is required")
    profile_path = _safe_record_path(profile.get("repository_path"), "current_profile.repository_path")
    profile_sha256 = profile.get("sha256")
    if not isinstance(profile_sha256, str) or not SHA256.fullmatch(profile_sha256):
        raise CaptureCoverageError("current_profile.sha256 must be lowercase hexadecimal")
    if profile_key not in selected_keys:
        raise CaptureCoverageError("current permission profile must be in the selected identity set")
    current_profile_record = new_records.get(profile_key)
    if current_profile_record is None or current_profile_record.get("repository_path") != profile_path:
        raise CaptureCoverageError("current permission profile record is missing from the proposed snapshot")
    if current_profile_record.get("classification") != "configuration":
        raise CaptureCoverageError("current permission profile record must be classified as configuration")
    if current_profile_record.get("sha256") != profile_sha256:
        raise CaptureCoverageError("current permission profile hash differs from proposed bytes")

    actions = _actions(expectations.get("actions"), profile_sha256, selected_keys)
    profile_action = actions.get(profile_key)
    if (
        profile_action is None
        or profile_action["status"] not in CURRENT_STATUSES
        or profile_action["permission"] != "not-required"
    ):
        raise CaptureCoverageError("current permission profile must be captured under current authority")
    if not selected_keys <= set(actions):
        raise CaptureCoverageError("a selected identity is missing action outcome evidence")
    prior_keys = set(old_records)
    if not prior_keys <= set(actions):
        raise CaptureCoverageError("a prior identity has no retention or current action evidence")
    if set(actions) - selected_keys - prior_keys:
        raise CaptureCoverageError("action evidence names an identity outside the selection and baseline")

    current_outcomes = current_extension["outcomes"]
    if set(current_outcomes) != set(actions):
        raise CaptureCoverageError("proposed outcomes differ from selected and retained action evidence")
    for key, action in actions.items():
        outcome = current_outcomes[key]
        if outcome["status"] != action["status"]:
            raise CaptureCoverageError("proposed outcome differs from action evidence")
        if action["status"] == "deferred-dependent":
            if outcome.get("group_id") != action.get("group_id"):
                raise CaptureCoverageError("deferred outcome group differs from action evidence")

    expected_groups, expected_group_members, expected_group_keys, all_group_members = _groups(
        expectations.get("dependent_groups"), "expectations.dependent_groups"
    )
    if expected_group_keys != current_extension["group_keys"]:
        raise CaptureCoverageError("proposed dependent groups differ from action evidence")
    deferred_keys = {
        key for key, item in actions.items() if item["status"] == "deferred-dependent"
    }
    if deferred_keys != all_group_members:
        raise CaptureCoverageError("dependent group membership does not cover each deferred identity once")
    for key, item in actions.items():
        if item["status"] == "deferred-dependent":
            group_id = item.get("group_id")
            if group_id not in expected_groups or key not in expected_group_members[group_id]:
                raise CaptureCoverageError("deferred action is missing from its declared dependent group")
        elif "group_id" in item:
            raise CaptureCoverageError("only deferred actions may name a dependent group")

    for key, item in actions.items():
        status = item["status"]
        old_record = old_records.get(key)
        new_record = new_records.get(key)
        if status == "newly-blocked" and old_record is not None:
            raise CaptureCoverageError("an existing blocked identity must be stale-retained")
        if status == "stale-retained" and old_record is None:
            raise CaptureCoverageError("a newly blocked identity cannot claim retained bytes")
        if (
            status == "captured"
            and old_record is not None
            and new_record is not None
            and _same_source_metadata(new_record, old_record)
        ):
            raise CaptureCoverageError("captured identity must differ from its verified baseline")
        if status in {"captured", "unchanged", "stale-retained", "stored-only", "unselected-retained"}:
            if new_record is None:
                raise CaptureCoverageError(f"{status} identity is missing from proposed records")
        if status == "newly-blocked" and new_record is not None:
            raise CaptureCoverageError("newly blocked identity must have no manifest record or payload")
        if status == "unchanged":
            if old_record is None or not _same_source_metadata(new_record, old_record):
                raise CaptureCoverageError("unchanged identity differs from verified baseline record or bytes")
            if new_record.get("selection_status") is not None:
                raise CaptureCoverageError("selected identity cannot be marked out of scope")
        elif status == "stale-retained":
            if not _same_source_metadata(new_record, old_record):
                raise CaptureCoverageError("stale-retained identity differs from exact verified baseline metadata or bytes")
            if new_record.get("selection_status") is not None:
                raise CaptureCoverageError("selected blocked identity cannot be marked out of scope")
        elif status == "deferred-dependent":
            if old_record is None:
                if new_record is not None:
                    raise CaptureCoverageError(
                        "new dependent identity must have no payload until the group is unblocked"
                    )
            else:
                if new_record is None:
                    raise CaptureCoverageError(
                        "deferred existing identity is missing from proposed records"
                    )
                if not _same_source_metadata(new_record, old_record):
                    raise CaptureCoverageError("deferred existing identity differs from verified baseline bytes or metadata")
                if new_record.get("selection_status") is not None:
                    raise CaptureCoverageError("selected identity cannot be marked out of scope")
        elif status in {"stored-only", "unselected-retained"}:
            if old_record is None or new_record is None:
                raise CaptureCoverageError("unselected identity must preserve its verified baseline bytes")
            if status == "stored-only":
                if not selection_complete:
                    raise CaptureCoverageError("stored-only identity requires complete selection")
                if new_record.get("selection_status") != "retained-out-of-scope":
                    raise CaptureCoverageError("stored-only identity requires the eligibility retention marker")
                old_without_marker = {name: value for name, value in old_record.items()
                                      if name != "selection_status"}
                new_without_marker = {name: value for name, value in new_record.items()
                                      if name != "selection_status"}
                if old_without_marker != new_without_marker:
                    raise CaptureCoverageError("stored-only identity changed old metadata")
            else:
                if selection_complete:
                    raise CaptureCoverageError("unselected retained identity requires incomplete selection")
                if new_record != old_record:
                    raise CaptureCoverageError("unselected retained identity changed old metadata")
        elif status in {"captured", "deferred-dependent"} and new_record is not None:
            if new_record.get("selection_status") is not None:
                raise CaptureCoverageError("selected identity cannot be marked out of scope")

    extra_new_keys = set(new_records) - set(actions)
    if extra_new_keys:
        raise CaptureCoverageError("proposed manifest contains identities without selected or retention evidence")
    missing_old_keys = prior_keys - set(new_records)
    if missing_old_keys:
        raise CaptureCoverageError("proposed manifest omitted prior identities without current action evidence")

    expected_complete = (
        selection_complete
        and not gap_keys
        and all(actions[key]["status"] in CURRENT_STATUSES for key in selected_keys)
    )
    if current_extension["raw"]["coverage_complete"] is not expected_complete:
        raise CaptureCoverageError("proposed coverage completeness claim is inconsistent with outcomes")

    outcome_counts = {status: 0 for status in sorted(OUTCOME_STATUSES)}
    outcomes = []
    for key in sorted(actions):
        item = actions[key]
        outcome_counts[item["status"]] += 1
        outcomes.append(dict(item))

    content_change_required = baseline != proposed
    return {
        "version": VERSION,
        "selection_complete": selection_complete,
        "coverage_complete": expected_complete,
        "selected_identities": selected,
        "required_reference_gaps": gaps,
        "outcomes": outcomes,
        "outcome_counts": outcome_counts,
        "dependent_groups": list(expected_groups.values()),
        "content_change_required": content_change_required,
    }


def validate_cleanup_transition(
    *,
    baseline_root: Path,
    baseline_manifest: object,
    proposed_root: Path,
    proposed_manifest: object,
    authorized_removals: object,
) -> dict[str, Any]:
    """Validate exact owner-approved removals in an existing coverage ledger."""
    if not isinstance(authorized_removals, list) or not authorized_removals:
        raise CaptureCoverageError("coverage cleanup requires at least one authorized removal")
    if not isinstance(baseline_manifest, dict) or not isinstance(proposed_manifest, dict):
        raise CaptureCoverageError("coverage cleanup requires baseline and proposed manifests")
    if "capture_coverage" not in baseline_manifest or "capture_coverage" not in proposed_manifest:
        raise CaptureCoverageError("coverage cleanup must preserve an existing capture coverage contract")

    baseline_extension = _extension(baseline_manifest, "baseline")
    proposed_extension = _extension(proposed_manifest, "proposed")
    baseline_records = _record_index(baseline_manifest, baseline_root, "baseline")
    proposed_records = _record_index(proposed_manifest, proposed_root, "proposed")

    removal_rows = {}
    removal_fields = {
        "identity", "repository_path", "owner", "authorized_by",
        "authorization_reference", "source_sha256", "destination_sha256",
        "evidence_reference",
    }
    for index, value in enumerate(authorized_removals):
        label = f"authorized_removals[{index}]"
        if not isinstance(value, dict) or set(value) != removal_fields:
            raise CaptureCoverageError(f"{label} has missing or unsupported fields")
        key = _identity_key(value.get("identity"), f"{label}.identity")
        if key in removal_rows:
            raise CaptureCoverageError("duplicate authorized coverage removal")
        old_record = baseline_records.get(key)
        if old_record is None or key in proposed_records:
            raise CaptureCoverageError(f"{label} does not match an exact removed baseline record")
        if value.get("repository_path") != old_record.get("repository_path"):
            raise CaptureCoverageError(f"{label} path differs from the verified baseline record")
        if value.get("owner") != old_record.get("owner"):
            raise CaptureCoverageError(f"{label} owner differs from the verified baseline record")
        if value.get("authorized_by") != old_record.get("owner"):
            raise CaptureCoverageError(f"{label} is not authorized by the record owner")
        if (value.get("source_sha256") != old_record.get("sha256")
                or value.get("destination_sha256") != old_record.get("sha256")):
            raise CaptureCoverageError(f"{label} hashes differ from exact verified source and destination bytes")
        if not _text(value.get("authorization_reference")) or not _text(value.get("evidence_reference")):
            raise CaptureCoverageError(f"{label} requires authorization and byte-evidence references")
        baseline_outcome = baseline_extension["outcomes"].get(key)
        if baseline_outcome is None:
            raise CaptureCoverageError(f"{label} identity has no prior coverage outcome")
        if baseline_outcome.get("status") == "owner-removed":
            raise CaptureCoverageError(f"{label} identity was already recorded as owner-removed")
        identity = _identity(value["identity"], f"{label}.identity")
        removal_rows[key] = {
            "identity": identity,
            "status": "owner-removed",
            **{name: value[name] for name in removal_fields - {"identity"}},
        }

    if set(baseline_records) - set(proposed_records) != set(removal_rows):
        raise CaptureCoverageError("coverage cleanup records differ from the exact authorized removals")
    if set(proposed_records) - set(baseline_records):
        raise CaptureCoverageError("coverage cleanup cannot add records")
    for key in set(proposed_records):
        if baseline_records[key] != proposed_records[key]:
            raise CaptureCoverageError("coverage cleanup changed an unapproved record")

    base_raw = baseline_extension["raw"]
    proposed_raw = proposed_extension["raw"]
    for field in ("version", "selection_complete", "required_reference_gaps", "dependent_groups"):
        if proposed_raw[field] != base_raw[field]:
            raise CaptureCoverageError(f"coverage cleanup changed unrelated {field} metadata")

    removed_keys = set(removal_rows)
    expected_selected = [
        item for item in baseline_extension["selected"]
        if _identity_key(item, "baseline selected identity") not in removed_keys
    ]
    if proposed_extension["selected"] != expected_selected:
        raise CaptureCoverageError("coverage cleanup selected identities differ from exact removals")

    expected_outcomes = dict(baseline_extension["outcomes"])
    expected_outcomes.update(removal_rows)
    actual_outcomes = proposed_extension["outcomes"]
    if actual_outcomes != expected_outcomes:
        raise CaptureCoverageError("coverage cleanup outcomes differ from exact authorized removal evidence")
    if proposed_raw["coverage_complete"] is not False:
        raise CaptureCoverageError("owner-authorized removal must mark capture coverage incomplete")

    outcomes = [actual_outcomes[key] for key in sorted(actual_outcomes)]
    counts = {status: sum(item["status"] == status for item in outcomes)
              for status in sorted(OUTCOME_STATUSES)}
    return {
        "owner_removed_count": len(removal_rows),
        "removed_identities": [removal_rows[key]["identity"] for key in sorted(removal_rows)],
        "version": VERSION,
        "selection_complete": proposed_raw["selection_complete"],
        "coverage_complete": False,
        "selected_identities": proposed_extension["selected"],
        "required_reference_gaps": proposed_extension["gaps"],
        "outcomes": outcomes,
        "outcome_counts": counts,
        "dependent_groups": list(proposed_extension["groups"].values()),
        "content_change_required": baseline_manifest != proposed_manifest,
    }
