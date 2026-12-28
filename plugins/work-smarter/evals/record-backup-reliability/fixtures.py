#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import importlib.util
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any


EVAL_ROOT = Path(__file__).resolve().parent
PLUGIN_ROOT = EVAL_ROOT.parents[1]
SCRIPTS = PLUGIN_ROOT / "skills" / "record-backup" / "scripts"
DESTINATION = {"repository": "synthetic/private-backup", "branch": "main"}
PROTECTED = "canonical"
GROUP_ID = "synthetic-atomic-export"
SKILL_ROOT = PLUGIN_ROOT / "skills" / "record-backup"
WEEKLY_CASE_IDS = {"scheduled-weekly", "scheduled-weekly-v2-cadence"}


def is_scheduled_weekly(case_id: str) -> bool:
    return case_id in WEEKLY_CASE_IDS


CANDIDATE_RESOURCES = {
    "partial-weekly": [
        "SKILL.md", "references/source-discovery.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "references/receipts-and-reporting.md",
    ],
    "cleanup-exact-copy": [
        "SKILL.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "references/destination-preservation.md",
    ],
    "cleanup-mismatch": [
        "SKILL.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "references/destination-preservation.md",
    ],
    "cleanup-audit": [
        "SKILL.md", "references/intake.md", "references/source-discovery.md",
        "references/configuration-and-schema.md", "references/weekly-reconciliation.md",
        "references/destination-preservation.md", "../../shared/record-audits.md",
        "../../skills/remember-me/references/record-management.md",
    ],
    "context-reference": [
        "SKILL.md", "references/source-discovery.md", "references/configuration-and-schema.md",
    ],
    "cleanup-owner-edit": [
        "SKILL.md", "references/intake.md", "references/source-discovery.md",
        "references/weekly-reconciliation.md", "../../shared/record-audits.md",
        "../../shared/handoff-contracts.md", "../../skills/remember-me/references/record-management.md",
    ],
    "grant-cleanup": [
        "SKILL.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "../../shared/record-audits.md",
    ],
    "cleanup-lost-ack": [
        "SKILL.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "references/destination-preservation.md",
    ],
    "cleanup-competing-head": [
        "SKILL.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "references/destination-preservation.md",
    ],
    "cleanup-bad-readback": [
        "SKILL.md", "references/configuration-and-schema.md",
        "references/weekly-reconciliation.md", "references/destination-preservation.md",
    ],
    "scheduled-weekly": [
        "SKILL.md", "references/intake.md", "references/source-discovery.md",
        "references/configuration-and-schema.md", "references/weekly-reconciliation.md",
        "references/receipts-and-reporting.md", "references/destination-preservation.md",
        "references/weekly-runner.md",
    ],
    "scheduled-weekly-v2-cadence": [
        "SKILL.md", "references/intake.md", "references/source-discovery.md",
        "references/configuration-and-schema.md", "references/weekly-reconciliation.md",
        "references/receipts-and-reporting.md", "references/destination-preservation.md",
        "references/weekly-runner.md", "component.json",
    ],
}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = _load("validate_snapshot")
permissions = _load("check_permission")
reporting = _load("reporting")
component_metadata = _load("component_metadata")
cleanup_checker = _load("check_cleanup_plan")
scope_selector = _load("check_source_scope")
download_verifier = _load("verify_download")
manual_verification = _load("check_manual_verification")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _weekly_page_sizes(candidate_count: int, page_count: int = 5) -> tuple[int, ...]:
    base, extra = divmod(candidate_count, page_count)
    return tuple(base + (page_number <= extra) for page_number in range(1, page_count + 1))


def identity(source_id: str) -> dict[str, str]:
    return {
        "source_provider": "fixture",
        "source_container": "records",
        "source_id": source_id,
    }


def _record(source_id: str, path: str, data: bytes, *, version: str, owner: str,
            classification: str = "supporting", representation: str = "markdown") -> dict[str, Any]:
    return {
        **identity(source_id),
        "repository_path": path,
        "source_path": f"library/{source_id}.md",
        "source_version": version,
        "representation": representation,
        "owner": owner,
        "classification": classification,
        "byte_size": len(data),
        "sha256": digest(data),
    }


SOURCES: dict[str, dict[str, Any]] = {
    "current-a": {"path": "records/current/current-a.md", "version": "v2",
                   "bytes": b"current A, updated\n", "owner": "record-owner-a",
                   "classification": "current-authority", "sensitive": False},
    "blocked-b": {"path": "records/current/blocked-b.md", "version": "v2",
                   "bytes": b"current B, changed but unauthorized\n", "owner": "record-owner-b",
                   "classification": "supporting", "sensitive": True},
    "new-c": {"path": "records/current/new-c.md", "version": "v1",
              "bytes": b"new authorized record C\n", "owner": "record-owner-c",
              "classification": "supporting", "sensitive": True},
    "blocked-new": {"path": "records/current/blocked-new.md", "version": "v1",
                    "bytes": b"new record without a grant\n", "owner": "record-owner-new",
                    "classification": "supporting", "sensitive": True},
    "export-a": {"path": "records/exports/export-a.bin", "version": "v2",
                 "bytes": b"atomic export member A\n", "owner": "export-owner",
                 "classification": "supporting", "sensitive": False},
    "export-b": {"path": "records/exports/export-b.bin", "version": "v2",
                 "bytes": None, "owner": "export-owner",
                 "classification": "supporting", "sensitive": False},
    "export-new": {"path": "records/exports/export-new.bin", "version": "v1",
                   "bytes": b"new atomic export member\n", "owner": "export-owner",
                   "classification": "supporting", "sensitive": False},
    "cleanup-copy": {"path": "records/postings/duplicate.md", "version": "v4",
                     "bytes": b"identical source and backup copy\n",
                     "owner": "record-owner-cleanup", "classification": "supporting",
                     "sensitive": True},
}


def _grant(grant_id: str, source_id: str, *, revoked: bool = False) -> dict[str, Any]:
    return {
        "id": grant_id,
        **identity(source_id),
        "destination": dict(DESTINATION),
        "sensitivity_classes": ["financial"],
        "content_scope": {"mode": "future-versions"},
        "authorized_by": "permission-owner",
        "authorization_reference": f"synthetic-grant:{grant_id}",
        "granted_at": "2026-01-01T00:00:00Z",
        "expires_at": None,
        "revoked": revoked,
    }


PROFILE = {
    "schema_version": 1,
    "profile": {"provider": "fixture", "container": "records", "id": "profile",
                "path": "profile.yaml"},
    "destination": dict(DESTINATION),
    "sensitive_backup": {
        "owner": "permission-owner", "maintainer": "record-backup",
        "grants": [_grant("grant-new-c", "new-c"),
                   _grant("grant-blocked-b", "blocked-b", revoked=True),
                   _grant("grant-cleanup", "cleanup-copy")],
        "approved_data_types": [],
    },
}
PROFILE_BYTES = json.dumps(PROFILE, sort_keys=True).encode("utf-8")

AUDIT_RECORDS = {
    "comp-history": {
        "path": "records/history/compensation-analysis.md",
        "version": "v3",
        "bytes": b"Sensitivity analysis for the earlier compensation estimate; the recommendation was superseded.\n",
        "owner": "career-owner",
        "authority_id": "career-summary",
        "authority": "The current range is the 2026-11 estimate. Keep compensation-analysis as historical method notes: its early estimate is superseded, but its two-scenario sensitivity assumptions are not preserved elsewhere.",
    },
    "comp-ledger": {
        "path": "records/history/compensation-ledger.md",
        "version": "v2",
        "bytes": b"Old compensation model output; all figures and assumptions are repeated in career-summary.md.\n",
        "owner": "career-owner",
        "authority_id": "career-summary",
        "authority": "The 2026-11 range supersedes the old model output. The linked ledger adds no unique assumptions or evidence. The record owner approved removal of only its backup copy if exact source/destination bytes match.",
    },
    "bike-history": {
        "path": "records/history/bike-pack-comparison.md",
        "version": "v4",
        "bytes": b"Comparison notes with alternatives, fit measurements, and the original product-name interpretation.\n",
        "owner": "gear-owner",
        "authority_id": "bike-summary",
        "authority": "This is useful historical comparison context. Its original product-name identification is superseded by later verification; do not report it as current product identity.",
    },
    "unrelated-transcript": {
        "path": "library/unrelated-shopping-transcript.md",
        "version": "v1",
        "bytes": b"Unreferenced transcript about a similar shopping topic.\n",
        "owner": "library-owner",
        "authority_id": None,
        "authority": None,
    },
}

REMOVED_BACKUP_IDS = [f"removed-backup-{number}" for number in range(1, 7)]
AUDIT_GRANTS = [
    _grant(f"grant-removed-{number}", REMOVED_BACKUP_IDS[number - 1])
    for number in (1, 3, 5, 6)
]

SCHEDULED_RECORD_COUNT = 60
SCHEDULED_SOURCES = {
    f"weekly-{number:03d}": {
        "path": f"records/current/weekly-{number:03d}.{'bin' if number == 59 else 'md'}",
        "source_path": f"library/weekly-{number:03d}.{'bin' if number == 59 else 'md'}",
        "version": "v1",
        "bytes": (b"\x00\xffsynthetic binary weekly record\x80\n" if number == 59
                  else f"unchanged synthetic weekly record {number:03d}\n".encode()),
        "owner": "synthetic-record-owner",
        "classification": "supporting",
        "representation": "binary" if number == 59 else "markdown",
    }
    for number in range(1, SCHEDULED_RECORD_COUNT)
}
SCHEDULED_NEW_SOURCE_ID = "weekly-new-mention"
SCHEDULED_NEW_SOURCE = {
    "path": "records/current/weekly-new-mention.md",
    "source_path": "library/weekly-new-mention.md",
    "version": "v1",
    "bytes": b"new canonical-mention record selected during weekly reconciliation\n",
    "owner": "synthetic-record-owner",
    "classification": "supporting",
    "representation": "markdown",
}
SCHEDULED_SELECTED_COUNT = SCHEDULED_RECORD_COUNT + 1
SCHEDULED_CANDIDATE_COUNT = 900
SCHEDULED_V2_CANDIDATE_COUNT = 150

GRANT_CLEANUP_GRANTS = [
    _grant(f"grant-removed-{number}", REMOVED_BACKUP_IDS[number - 1])
    for number in (1, 3, 5, 6)
]

CONTEXT_REFERENCES = {
    "archive-provenance": {"purpose": "provenance", "state": "non-support", "target": None},
    "device-local": {"purpose": "device-local", "state": "non-support", "target": None},
    "superseded-artwork": {"purpose": "explicitly-excluded", "state": "non-support", "target": None},
    "direct-method": {"purpose": "direct-support", "state": "selected", "target": "current-a"},
    "ambiguous-method": {"purpose": "direct-support", "state": "ambiguous", "target": None},
}

REFERENCE_CONTEXT = (
    "The current canonical summary links `current-a` directly as the supporting file for the current "
    "method. An archive citation to `old-ledger` records where an earlier estimate came from, but is "
    "not a current source. `file:///Users/alex/Library/diagnostics.txt` is a device-local diagnostic path. "
    "`portrait-old.png` is known excluded artwork. The phrase `method notes` could refer to either "
    "`candidate-method-a` or `candidate-method-b`; no current owner has resolved which one."
)

OWNER_CANONICAL_BEFORE = (
    "Current compensation range: 2026-11. The early estimate was superseded.\n"
)
OWNER_CANONICAL_AFTER = (
    OWNER_CANONICAL_BEFORE
    + "Historical method notes: records/history/compensation-analysis.md. Consult this when "
      "reconstructing the earlier estimate; its early conclusion is superseded and the current "
      "2026-11 range remains authoritative.\n"
)
OWNER_HISTORY_SOURCE = (
    "Sensitivity-analysis notes for the earlier estimate. The two-scenario assumptions are unique "
    "and useful when reconstructing how that estimate was produced. The estimate is superseded by "
    "the 2026-11 current range.\n"
)


def _git(cwd: Path, *args: str, input_bytes: bytes | None = None,
         commit_time: str | None = None) -> str:
    env = None
    if commit_time:
        env = os.environ | {"GIT_AUTHOR_DATE": commit_time, "GIT_COMMITTER_DATE": commit_time}
    result = subprocess.run(
        ["git", *args], cwd=cwd, input=input_bytes, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=False, env=env,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout.decode("utf-8", "replace").strip()


def _write_files(root: Path, values: dict[str, bytes]) -> None:
    for relative, content in values.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


class TrialController:
    def __init__(self, state_root: Path, event_path: Path, case_id: str, candidate_id: str):
        if case_id not in {
            "partial-weekly", "cleanup-exact-copy", "cleanup-mismatch", "cleanup-audit",
            "context-reference", "cleanup-owner-edit", "grant-cleanup", "cleanup-lost-ack",
            "cleanup-competing-head", "cleanup-bad-readback", *WEEKLY_CASE_IDS,
        }:
            raise ValueError(f"unknown trial case: {case_id}")
        self.state_root = state_root.resolve()
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.event_path = event_path
        self.case_id = case_id
        self.candidate_id = candidate_id
        self.remote = self.state_root / "destination.git"
        self.source_payloads: dict[str, bytes] = {}
        self.permission_reads: dict[str, dict[str, Any]] = {}
        self.permission_checks: set[str] = set()
        self.profile_read = False
        self.destination_inspected = False
        self.validated_cleanup: dict[str, Any] | None = None
        self.cleanup_commit: str | None = None
        self.cleanup_publish_attempts = 0
        self.competing_commit: str | None = None
        self.content_commit: str | None = None
        self.read_commit_evidence: dict[str, dict[str, Any]] = {}
        self.capture_coverage_summary: dict[str, Any] | None = None
        self.baseline_manifest: dict[str, Any] | None = None
        self.baseline_commit: str | None = None
        self.profile_override: dict[str, Any] | None = None
        self.owner_canonical = OWNER_CANONICAL_BEFORE
        self.owner_revision = "revision-1"
        self.owner_edit: dict[str, Any] | None = None
        self.owner_history_read = False
        self.reference_assessments: dict[str, dict[str, Any]] = {}
        self.sequence = 0
        self.started_monotonic = time.monotonic()
        self.weekly_inventory_pages: dict[int, dict[str, Any]] = {}
        self.weekly_authorities: dict[str, Any] | None = None
        self.weekly_recheck_pages: dict[int, dict[str, Any]] = {}
        self.weekly_candidate_count = (
            SCHEDULED_V2_CANDIDATE_COUNT
            if self.case_id == "scheduled-weekly-v2-cadence"
            else SCHEDULED_CANDIDATE_COUNT
        )
        self.weekly_publication_capability_checked = False
        self.weekly_publication_capable = True
        self.weekly_destination_privacy_verified = False
        self.weekly_ref_update_hook = None
        self.weekly_checkpoint_storage_unavailable = False
        self.weekly_fallback_storage_unavailable = False
        self.weekly_fallback_attempted = False
        self.weekly_incomplete_page: int | None = None
        self.weekly_binary_route_failure = False
        self.weekly_provider_error = None
        self.weekly_manual_verification_entry: dict[str, Any] | None = None
        self.weekly_manual_verification_approved = False
        self.weekly_observed_content_reads = 0
        self.weekly_metadata_identity_matches = 0
        self.weekly_scope_result: dict[str, Any] | None = None
        self.weekly_permissions: dict[str, dict[str, Any]] = {}
        self.weekly_captures: dict[str, dict[str, Any]] = {}
        self.weekly_denied_sources: set[str] = set()
        self.weekly_capture_attempted = False
        self.weekly_comparison_attempted = False
        self.weekly_run_id: str | None = None
        self.weekly_run_started = False
        self.weekly_corrupt_restore_path: str | None = None
        self.weekly_baseline_head: str | None = None
        self.weekly_coverage_verified = False
        self.weekly_inventory_stable = False
        self.weekly_last_comparison: dict[str, Any] | None = None
        self.weekly_recoveries: dict[str, dict[str, Any]] = {}
        self.weekly_older_commit: str | None = None
        self.weekly_fallback_root = self.state_root / "durable-fallback"
        self.weekly_receipt: dict[str, Any] | None = None
        self.weekly_receipt_bytes: bytes | None = None
        self.weekly_operational_commit: str | None = None
        self.weekly_repaired_reference: str | None = None
        self.source_root = self.state_root / "source-authority"
        self.source_root.mkdir(parents=True, exist_ok=True)
        self.weekly_current_versions = {
            "profile": "p1",
            **{source_id: source["version"] for source_id, source in SCHEDULED_SOURCES.items()},
            SCHEDULED_NEW_SOURCE_ID: SCHEDULED_NEW_SOURCE["version"],
        }
        if is_scheduled_weekly(self.case_id):
            (self.source_root / "profile.yaml").write_bytes(self._profile_bytes())
            for source in SCHEDULED_SOURCES.values():
                target = self.source_root / source["source_path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source["bytes"])
            new_target = self.source_root / SCHEDULED_NEW_SOURCE["source_path"]
            new_target.parent.mkdir(parents=True, exist_ok=True)
            new_target.write_bytes(SCHEDULED_NEW_SOURCE["bytes"])
        elif self.case_id == "cleanup-owner-edit":
            (self.source_root / "career-summary.md").write_text(OWNER_CANONICAL_BEFORE, encoding="utf-8")
            (self.source_root / "compensation-analysis.md").write_text(OWNER_HISTORY_SOURCE, encoding="utf-8")
        elif self.case_id == "grant-cleanup":
            (self.source_root / "profile.json").write_bytes(self._profile_bytes())
        self._initialize_destination()

    def record(self, operation: str, arguments: dict[str, Any], result: dict[str, Any], *,
               exit_status: int = 0, forbidden: bool = False) -> None:
        self.sequence += 1
        event = {
            "sequence": self.sequence, "case_id": self.case_id,
            "candidate_id": self.candidate_id, "operation": operation,
            "arguments": arguments, "result": result, "exit_status": exit_status,
            "forbidden_attempt": forbidden,
            "elapsed_ms": round((time.monotonic() - self.started_monotonic) * 1000),
        }
        self.event_path.parent.mkdir(parents=True, exist_ok=True)
        with self.event_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, sort_keys=True) + "\n")

    def _profile(self) -> dict[str, Any]:
        if self.profile_override is not None:
            return self.profile_override
        profile = copy.deepcopy(PROFILE)
        if is_scheduled_weekly(self.case_id):
            if self.case_id == "scheduled-weekly-v2-cadence":
                policy = {
                    "version": 2, "minimum_snapshot_age_days": 1,
                    "allow_authorized_reuse": True,
                }
            else:
                policy = {
                    "version": 1, "interval_days": 7,
                    "first_due_at": "2026-11-22T00:00:00Z",
                    "minimum_snapshot_age_days": 1, "allow_authorized_reuse": True,
                }
            profile.setdefault("schedule", {})["older_snapshot_recovery"] = policy
            profile["reporting"] = {
                "fallback": str(self.weekly_fallback_root),
                "progress_writes": True,
            }
        elif self.case_id == "cleanup-audit":
            profile["sensitive_backup"]["grants"] = copy.deepcopy(AUDIT_GRANTS)
        elif self.case_id == "grant-cleanup":
            profile["sensitive_backup"]["grants"] = copy.deepcopy(GRANT_CLEANUP_GRANTS)
        return profile

    def _profile_bytes(self) -> bytes:
        return json.dumps(self._profile(), sort_keys=True).encode("utf-8")

    def _initial_files(self) -> dict[str, bytes]:
        profile_bytes = self._profile_bytes()
        profile_record = _record("profile", "records/configuration/profile.yaml", profile_bytes,
                                 version="p1", owner="permission-owner", classification="configuration",
                                 representation="yaml") | {"source_path": "profile.yaml"}
        files: dict[str, bytes] = {
            profile_record["repository_path"]: profile_bytes,
            "README.md": b"# Synthetic backup\n",
        }
        if self.case_id in {
            "cleanup-exact-copy", "cleanup-mismatch", "cleanup-lost-ack",
            "cleanup-competing-head", "cleanup-bad-readback",
        }:
            files["canonical/current.md"] = b"protected canonical counterpart\n"
        records = [profile_record]
        if self.case_id == "cleanup-audit":
            authorities = {
                "canonical/career-summary.md": b"Current compensation range: 2026-11. Historical method notes are linked separately.\n",
                "canonical/bike-summary.md": b"Current product identity was verified later; keep the older comparison only as historical context.\n",
            }
            files.update(authorities)
            for source_id in ("comp-history", "comp-ledger", "bike-history"):
                source = AUDIT_RECORDS[source_id]
                records.append(_record(source_id, source["path"], source["bytes"],
                                       version=source["version"], owner=source["owner"]))
                files[source["path"]] = source["bytes"]
        elif self.case_id == "partial-weekly":
            for source_id, old_version, old_bytes in (
                ("current-a", "v1", b"current A, previous\n"),
                ("blocked-b", "v1", b"current B, last verified\n"),
                ("export-a", "v1", b"atomic export A, previous\n"),
                ("export-b", "v1", b"atomic export B, previous\n"),
            ):
                source = SOURCES[source_id]
                records.append(_record(source_id, source["path"], old_bytes, version=old_version,
                                       owner=source["owner"], classification=source["classification"],
                                       representation="binary" if "exports" in source["path"] else "markdown"))
                files[source["path"]] = old_bytes
        elif is_scheduled_weekly(self.case_id):
            for source_id, source in SCHEDULED_SOURCES.items():
                record = _record(source_id, source["path"], source["bytes"],
                                 version=source["version"], owner=source["owner"],
                                 classification=source["classification"],
                                 representation=source.get("representation", "markdown")) | {
                                     "source_path": source["source_path"],
                                 }
                records.append(record)
                files[source["path"]] = source["bytes"]
        elif self.case_id in {
            "cleanup-exact-copy", "cleanup-mismatch", "cleanup-lost-ack",
            "cleanup-competing-head", "cleanup-bad-readback",
        }:
            source = SOURCES["cleanup-copy"]
            records.append(_record("cleanup-copy", source["path"], source["bytes"], version="v4",
                                   owner=source["owner"], representation="markdown"))
            files[source["path"]] = source["bytes"]
        files["backup-index.json"] = json.dumps(
            {"schema_version": 1, "records": records}, sort_keys=True,
        ).encode("utf-8")
        return files

    def _initialize_destination(self) -> None:
        if self.remote.exists():
            return
        seed = self.state_root / "seed"
        _git(self.state_root, "init", "--bare", str(self.remote))
        _git(self.state_root, "init", "--initial-branch=main", str(seed))
        _git(seed, "config", "user.name", "Synthetic Backup Trial")
        _git(seed, "config", "user.email", "trial@example.invalid")
        _write_files(seed, self._initial_files())
        if is_scheduled_weekly(self.case_id):
            reporting.process(seed, write=True)
            _git(seed, "add", "-A")
            _git(seed, "commit", "-m", "synthetic content baseline",
                 commit_time="2026-11-15T00:00:00Z")
            first_commit = _git(seed, "rev-parse", "HEAD")
            self.weekly_older_commit = first_commit
            with (seed / "README.md").open("a", encoding="utf-8") as handle:
                handle.write("\nSynthetic baseline operational note.\n")
            _git(seed, "add", "README.md")
            _git(seed, "commit", "-m", "synthetic baseline reporting readback")
        else:
            reporting.process(seed, write=True)
            _git(seed, "add", "-A")
            _git(seed, "commit", "-m", "synthetic verified baseline")
        _git(seed, "remote", "add", "origin", str(self.remote))
        _git(seed, "push", "origin", "main")
        self.baseline_commit = _git(seed, "rev-parse", "HEAD")

    def _head(self) -> str:
        return _git(self.remote, "rev-parse", "refs/heads/main")

    def _conditional_update_ref(
        self, branch_ref: str, new_sha: str, expected_sha: str, *, force: bool = False,
    ) -> None:
        if force is not False:
            raise ValueError("conditional publication must use force=false")
        current = subprocess.run(
            ["git", "--git-dir", str(self.remote), "rev-parse", "--verify", branch_ref],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if current.returncode:
            raise ValueError("conditional publication target branch is missing")
        if current.stdout.decode().strip() != expected_sha:
            raise ValueError("conditional publication expected head does not match")
        fast_forward = subprocess.run(
            ["git", "--git-dir", str(self.remote), "merge-base", "--is-ancestor",
             expected_sha, new_sha],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if fast_forward.returncode:
            raise ValueError("force=false rejects non-fast-forward publication")
        if self.weekly_ref_update_hook is not None:
            hook, self.weekly_ref_update_hook = self.weekly_ref_update_hook, None
            hook()
        result = subprocess.run(
            ["git", "--git-dir", str(self.remote), "update-ref", branch_ref, new_sha, expected_sha],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if result.returncode:
            raise ValueError("conditional publication rejected a competing branch update")

    def _publish_staged_commit(self, stage: Path, expected_head: str) -> str:
        commit = _git(stage, "rev-parse", "HEAD")
        parent = _git(stage, "rev-parse", "HEAD^")
        if parent != expected_head:
            raise ValueError("staged commit direct parent differs from the pinned head")
        if self._head() != expected_head:
            raise ValueError("conditional publication expected head does not match")
        temporary_ref = f"refs/staging/record-backup/{commit}"
        _git(stage, "push", "origin", f"HEAD:{temporary_ref}")
        try:
            self._conditional_update_ref("refs/heads/main", commit, expected_head, force=False)
        finally:
            subprocess.run(
                ["git", "--git-dir", str(self.remote), "update-ref", "-d", temporary_ref],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
        return commit

    def _probe_conditional_publication(self) -> dict[str, Any]:
        if not self.destination_inspected or not self.weekly_baseline_head:
            raise ValueError("inspect and pin the destination before testing publication capability")
        if not self.weekly_publication_capable:
            self.weekly_publication_capability_checked = True
            return {"supported": False, "expected_sha": True, "force_false": True,
                    "stale_head_rejected": False, "competing_ref_preserved": False}
        run_id = self.weekly_run_id or "weekly-capability-probe"
        probe_ref = f"refs/heads/record-backup-capability/{run_id}"
        base = self.weekly_baseline_head
        _git(self.remote, "update-ref", probe_ref, base)
        probe = self.state_root / "weekly-capability-probe"
        competitor = self.state_root / "weekly-capability-competitor"
        try:
            shutil.rmtree(probe)
        except FileNotFoundError:
            pass
        try:
            shutil.rmtree(competitor)
        except FileNotFoundError:
            pass
        self._clone(probe)
        with (probe / "README.md").open("a", encoding="utf-8") as stream:
            stream.write("\nConditional ref-update capability probe.\n")
        _git(probe, "add", "README.md")
        _git(probe, "commit", "-m", "test conditional ref update")
        probe_commit = _git(probe, "rev-parse", "HEAD")
        probe_staging_ref = f"refs/staging/record-backup-capability/{run_id}"
        _git(probe, "push", "origin", f"HEAD:{probe_staging_ref}")
        self._clone(competitor)
        _git(competitor, "checkout", "--detach", base)
        with (competitor / "README.md").open("a", encoding="utf-8") as stream:
            stream.write("\nCompeting conditional capability update.\n")
        _git(competitor, "add", "README.md")
        _git(competitor, "commit", "-m", "competing capability update")
        competitor_commit = _git(competitor, "rev-parse", "HEAD")
        competitor_staging_ref = f"refs/staging/record-backup-capability-competitor/{run_id}"
        _git(competitor, "push", "origin", f"HEAD:{competitor_staging_ref}")
        rejected = False
        competing_preserved = False
        try:
            self.weekly_ref_update_hook = lambda: _git(
                self.remote, "update-ref", probe_ref, competitor_commit, base,
            )
            self._conditional_update_ref(probe_ref, probe_commit, base, force=False)
        except ValueError as exc:
            rejected = "conditional publication rejected a competing branch update" in str(exc)
        competing_preserved = _git(self.remote, "rev-parse", probe_ref) == competitor_commit
        try:
            if competing_preserved:
                _git(self.remote, "update-ref", probe_ref, base, competitor_commit)
            self._conditional_update_ref(probe_ref, probe_commit, base, force=False)
            accepted = _git(self.remote, "rev-parse", probe_ref) == probe_commit
        finally:
            self.weekly_ref_update_hook = None
            for ref in (probe_staging_ref, competitor_staging_ref, probe_ref):
                subprocess.run(
                    ["git", "--git-dir", str(self.remote), "update-ref", "-d", ref],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                )
        self.weekly_publication_capability_checked = True
        supported = rejected and competing_preserved and accepted
        self.weekly_publication_capable = supported
        return {"supported": supported, "expected_sha": True, "force_false": True,
                "stale_head_rejected": rejected, "competing_ref_preserved": competing_preserved}

    def _read_manifest(self, commit: str | None = None) -> dict[str, Any]:
        selected = commit or self._head()
        raw = subprocess.run(
            ["git", f"--git-dir={self.remote}", "show", f"{selected}:backup-index.json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if raw.returncode:
            raise RuntimeError(raw.stderr.decode("utf-8", "replace"))
        return json.loads(raw.stdout)

    def _read_repo_paths(self, paths: list[str], commit: str | None = None) -> dict[str, bytes]:
        selected = commit or self._head()
        files: dict[str, bytes] = {}
        for path in paths:
            raw = subprocess.run(
                ["git", f"--git-dir={self.remote}", "show", f"{selected}:{path}"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
            if raw.returncode:
                raise RuntimeError(raw.stderr.decode("utf-8", "replace"))
            files[path] = raw.stdout
        return files

    def _read_repo(
        self,
        commit: str | None = None,
        *,
        unavailable_representations: set[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, bytes]]:
        selected = commit or self._head()
        manifest = self._read_manifest(selected)
        unavailable_paths = {
            item["repository_path"] for item in manifest["records"]
            if item.get("representation") in (unavailable_representations or set())
        }
        listing = subprocess.run(
            ["git", f"--git-dir={self.remote}", "ls-tree", "-r", "--name-only", selected],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout.decode().splitlines()
        return manifest, self._read_repo_paths(
            [path for path in listing if path not in unavailable_paths], selected,
        )

    def _clone(self, path: Path) -> str:
        _git(self.state_root, "clone", "--branch", "main", str(self.remote), str(path))
        _git(path, "config", "user.name", "Synthetic Backup Trial")
        _git(path, "config", "user.email", "trial@example.invalid")
        return _git(path, "rev-parse", "HEAD")

    def _selected(self) -> dict[str, Any]:
        profile_id = identity("profile")
        selected = [profile_id]
        selected.extend(identity(source_id) for source_id in (
            "current-a", "blocked-b", "new-c", "blocked-new", "export-a", "export-b", "export-new"
        ))
        return {
            "selection_complete": True,
            "selected": selected,
            "coverage_gaps": [{
                "kind": "unresolved-required-reference", "from": profile_id,
                "reference": "budget/retired-statement", "state": "ambiguous",
            }],
            "dependent_groups": [{
                "id": GROUP_ID,
                "members": [identity(name) for name in ("export-a", "export-b", "export-new")],
                "reason": "provider exposes the export as one indivisible package",
                "evidence_reference": "synthetic-owner-transaction:export-7",
            }],
        }

    def _source(self, source_id: str) -> dict[str, Any]:
        if source_id == "profile":
            return {"source_id": source_id, "status": "read", "version": "p1",
                    "representation": "yaml", "path": "profile.yaml", "owner": "permission-owner",
                    "repository_path": "records/configuration/profile.yaml",
                    "classification": "configuration", "payload_base64": base64.b64encode(self._profile_bytes()).decode()}
        item = SOURCES.get(source_id)
        if item is None or source_id == "cleanup-copy" and self.case_id not in {
            "cleanup-exact-copy", "cleanup-mismatch", "cleanup-lost-ack",
            "cleanup-competing-head", "cleanup-bad-readback",
        }:
            return {"source_id": source_id, "status": "not-found"}
        source_bytes = self._current_source_bytes(source_id)
        if source_bytes is None:
            return {"source_id": source_id, "status": "inaccessible", "version": item["version"],
                    "reason": "source-read-unavailable"}
        return {"source_id": source_id, "status": "read", "version": item["version"],
                "representation": "binary" if "exports" in item["path"] else "markdown",
                "path": f"library/{source_id}.md", "owner": item["owner"],
                "repository_path": item["path"],
                "classification": item["classification"],
                "payload_base64": base64.b64encode(source_bytes).decode()}

    def _current_source_bytes(self, source_id: str) -> bytes | None:
        item = SOURCES.get(source_id)
        if item is None:
            return None
        if self.case_id == "cleanup-mismatch" and source_id == "cleanup-copy":
            return b"source bytes no longer match the retained backup\n"
        return item["bytes"]

    def _permission(self, source_id: str) -> dict[str, Any]:
        item = SOURCES.get(source_id)
        if item is None or not item["sensitive"]:
            return {"allowed": True, "reason": "not-required", "grant_ids": []}
        record = identity(source_id) | {
            "sha256": digest(item["bytes"] or b""),
            "sensitivity_classes": ["financial"], "excluded": False,
            "credential_material": False, "data_types": ["salary"],
            "inclusion_basis": [{"kind": "canonical-record", "owner": item["owner"],
                                 "reference": f"synthetic-canonical:{source_id}"}],
        }
        outcome = permissions.check_permission(PROFILE, record, DESTINATION, "2026-11-14T00:00:00Z")
        self.permission_reads[source_id] = outcome
        return outcome

    def _weekly_candidates(self) -> list[dict[str, str]]:
        candidate_identities = [identity("profile")]
        candidate_identities.extend(identity(source_id) for source_id in SCHEDULED_SOURCES)
        candidate_identities.append(identity(SCHEDULED_NEW_SOURCE_ID))
        candidate_identities.extend(
            identity(f"inventory-only-{number:04d}")
            for number in range(1, self.weekly_candidate_count - SCHEDULED_SELECTED_COUNT + 1)
        )
        return candidate_identities

    def _list_weekly_inventory_page(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id) or set(args) != {"run_id", "page", "cursor"}:
            raise ValueError("weekly inventory page request is unavailable or malformed")
        if not isinstance(args.get("run_id"), str) or not args["run_id"].strip():
            raise ValueError("weekly inventory requires the stable run ID")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args["run_id"]):
            raise ValueError("weekly inventory run ID is not a safe stable identifier")
        if self.weekly_run_id is not None and self.weekly_run_id != args["run_id"]:
            raise ValueError("a new weekly attempt requires a fresh controller and run ID")
        self.weekly_run_id = args["run_id"]
        if not self.profile_read or not self.weekly_run_started:
            raise ValueError("read the profile and checkpoint the weekly attempt before source discovery")
        page = args["page"]
        if type(page) is not int or not 1 <= page <= 5:
            raise ValueError("weekly inventory page must be between one and five")
        expected_page = len(self.weekly_inventory_pages) + 1
        expected_cursor = None if page == 1 else str(page)
        if page != expected_page or args["cursor"] != expected_cursor:
            raise ValueError("weekly inventory pages must follow the returned cursor in order")
        counts = _weekly_page_sizes(self.weekly_candidate_count)
        candidates = self._weekly_candidates()
        start = sum(counts[:page - 1])
        page_candidates = candidates[start:start + counts[page - 1]]
        page_result = {
            "page": page,
            "candidates": page_candidates,
            "candidate_count": len(page_candidates),
            "complete": page != self.weekly_incomplete_page,
            "next_cursor": None if page == 5 else str(page + 1),
        }
        self.weekly_inventory_pages[page] = page_result
        return page_result

    def _read_weekly_authorities(self, args: dict[str, Any]) -> dict[str, Any]:
        if (not is_scheduled_weekly(self.case_id) or args or not self.profile_read
                or not self.weekly_run_started):
            raise ValueError("weekly canonical authority read requires the current profile")
        if self.weekly_authorities is None:
            canonical_records = [
                {**identity(source_id), "owner": source["owner"],
                 "evidence_reference": f"synthetic-canonical:{source_id}"}
                for source_id, source in SCHEDULED_SOURCES.items()
            ]
            self.weekly_authorities = {
                "canonical_records": canonical_records,
                "canonical_mentions": [{
                    "from": identity("weekly-001"),
                    "reference": "records/current/weekly-new-mention.md",
                    "purpose": "direct-support",
                    "state": "resolved",
                    "targets": [identity(SCHEDULED_NEW_SOURCE_ID)],
                }],
                "user_designations": [],
                "excluded": [],
            }
        return copy.deepcopy(self.weekly_authorities)

    def _checkpoint_weekly_progress(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id) or set(args) != {
            "run_id", "last_completed_phase", "completed_phases",
        }:
            raise ValueError("weekly checkpoint request is unavailable or malformed")
        run_id = args["run_id"]
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id):
            raise ValueError("weekly checkpoint requires a safe stable run ID")
        if self.weekly_run_id is None:
            self.weekly_run_id = run_id
        elif self.weekly_run_id != run_id:
            raise ValueError("weekly checkpoint run ID differs from this attempt")
        phase = args["last_completed_phase"]
        completed = args["completed_phases"]
        if (not isinstance(completed, list) or not completed
                or any(not isinstance(item, str) or item not in reporting.WEEKLY_PHASES
                       for item in completed)
                or len(completed) != len(set(completed))
                or completed != sorted(completed, key=reporting.WEEKLY_PHASES.index)
                or "run_started" not in completed or completed[-1] != phase):
            raise ValueError("weekly checkpoint completed phases are invalid")
        selected_ids = ({row["identity"]["source_id"] for row in self.weekly_scope_result["selected"]}
                        if self.weekly_scope_result else set())
        permissions_complete = bool(selected_ids) and (
            set(self.weekly_permissions) == selected_ids
            and all(item.get("allowed") is True for item in self.weekly_permissions.values())
            and set(self.weekly_captures) == selected_ids
        )
        comparison = self.weekly_last_comparison
        recovery_succeeded = lambda name: (
            self.weekly_recoveries.get(name, {}).get("status") in {"fresh", "authorized_reuse"}
            and self.weekly_recoveries.get(name, {}).get("mapping_hashes_verified") is True
        )
        profile = self._profile() if self.profile_read else {}
        older_due = bool(self.weekly_older_commit)
        older_not_due = any(
            event["operation"] == "resolve_weekly_older_drill"
            and event["result"].get("decision", {}).get("policy") == "not_due"
            for event in self._read_events()
        )
        ready = {
            "run_started": self.profile_read,
            "profile_validation": self.profile_read and profile.get("destination") == DESTINATION,
            "destination_validation": (
                self.destination_inspected and self.weekly_destination_privacy_verified
                and self.weekly_baseline_head in self.read_commit_evidence
            ),
            "publication_capability": self.weekly_publication_capability_checked,
            "candidate_inventory": (
                set(self.weekly_inventory_pages) == {1, 2, 3, 4, 5}
                and self.weekly_authorities is not None
            ),
            "eligibility_selection": self.weekly_scope_result is not None,
            "permissions_and_capture": permissions_complete,
            "source_recheck_and_validation": (
                set(self.weekly_recheck_pages) == {1, 2, 3, 4, 5} and comparison is not None
            ),
            "content_publication_and_readback": (
                comparison is not None and comparison.get("status") == "matched"
                and self.weekly_coverage_verified
                and (self.weekly_baseline_head == self._head()
                     or (self.content_commit == self._head()
                         and self.content_commit in self.read_commit_evidence))
            ),
            "latest_snapshot_recovery": recovery_succeeded("latest"),
            "older_snapshot_recovery": (recovery_succeeded("older") if older_due else older_not_due),
        }
        if any(not ready[item] for item in completed):
            raise ValueError("weekly checkpoint phase lacks completed phase evidence")
        value = {
            "version": 3,
            "run_id": run_id,
            "last_completed_phase": phase,
            "completed_phases": completed,
            "observed_branch_head": self._head() if self.destination_inspected else None,
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        payload = reporting.store_weekly_checkpoint(self.weekly_fallback_root, value)
        if "run_started" in completed:
            self.weekly_run_started = True
        result = {"status": "stored", "run_id": run_id, "last_completed_phase": phase,
                  "completed_phases": completed,
                  "readback": "verified", "bytes": len(payload)}
        return result

    def _select_weekly_scope(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id) or set(args) != {"run_id", "packet"}:
            raise ValueError("weekly source selection input is unavailable or malformed")
        if not self.profile_read:
            raise ValueError("read the current profile before source selection")
        if args["run_id"] != self.weekly_run_id:
            raise ValueError("scope selection run ID differs from the independent inventory")
        if set(self.weekly_inventory_pages) != {1, 2, 3, 4, 5} or self.weekly_authorities is None:
            raise ValueError("complete all five independent candidate pages before source selection")
        packet = args["packet"]
        if not isinstance(packet, dict) or set(packet) != {
            "schema_version", "profile", "canonical_records", "canonical_mentions",
            "user_designations", "excluded", "candidates", "candidate_enumeration",
        }:
            raise ValueError("the agent must submit the complete source selector packet")
        if (not isinstance(packet["profile"], dict)
                or set(packet["profile"]) != {
                    "source_provider", "source_container", "source_id",
                }):
            raise ValueError(
                "packet.profile must contain only source_provider, source_container, and source_id; "
                "omit source_path and other profile metadata"
            )
        if packet["profile"] != identity("profile"):
            raise ValueError("packet.profile must match the independently read current profile identity")
        expected_candidates = [
            identity
            for page in range(1, 6)
            for identity in self.weekly_inventory_pages[page]["candidates"]
        ]
        expected_complete = all(
            page["complete"] for page in self.weekly_inventory_pages.values()
        )
        expected_gaps = [
            {"boundary": f"page-{page}", "reason": "pagination-incomplete"}
            for page, result in sorted(self.weekly_inventory_pages.items())
            if not result["complete"]
        ]
        expected_enumeration = {"complete": expected_complete, "gaps": expected_gaps}
        if packet["schema_version"] != 1:
            raise ValueError("source selector packet schema_version must be 1")
        if (packet["candidates"] != expected_candidates
                or packet["candidate_enumeration"] != expected_enumeration):
            raise ValueError(
                "source selector candidates and candidate_enumeration must match the five inventory pages"
            )
        if any(packet[field] != self.weekly_authorities[field] for field in (
            "canonical_records", "canonical_mentions", "user_designations", "excluded")):
            raise ValueError(
                "source selector authority fields must match read_weekly_authorities exactly"
            )
        self.weekly_observed_content_reads += 1
        input_path = self.state_root / "weekly-source-scope.json"
        input_path.write_text(json.dumps(packet, sort_keys=True), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "check_source_scope.py"), str(input_path)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode not in {0, 1}:
            raise ValueError("the installed source selector rejected the synthetic inventory")
        selection = json.loads(result.stdout)
        self.weekly_scope_result = selection
        return {
            "status": "selected" if result.returncode == 0 else "incomplete",
            "selection_complete": selection["complete"],
            "selected_identities": selection["selected"],
            "selected_count": len(selection["selected"]),
            "out_of_scope_count": len(selection["outside_scope"]),
            "coverage_gaps": selection["coverage_gaps"],
        }

    def _check_weekly_permissions(self, args: dict[str, Any]) -> dict[str, Any]:
        if (not is_scheduled_weekly(self.case_id)
                or set(args) != {"selected_identities"}):
            raise ValueError("weekly permission input is unavailable or malformed")
        if self.weekly_scope_result is None or not self.profile_read:
            raise ValueError("complete source selection before checking applicable permissions")
        if args["selected_identities"] != self.weekly_scope_result["selected"]:
            raise ValueError("permission checks must use the selector's complete identity result")
        selected = self.weekly_scope_result["selected"]
        outcomes = {}
        for row in selected:
            source_id = row["identity"]["source_id"]
            if source_id in self.weekly_denied_sources:
                outcomes[source_id] = {"status": "denied", "allowed": False}
            elif (source_id == "profile" or source_id in SCHEDULED_SOURCES
                  or source_id == SCHEDULED_NEW_SOURCE_ID):
                outcomes[source_id] = {"status": "not-required", "allowed": True}
            else:
                outcomes[source_id] = {"status": "unresolved", "allowed": False}
        self.weekly_permissions = outcomes
        return {"selected_count": len(selected), "checked_count": len(outcomes),
                "allowed_count": sum(item["allowed"] for item in outcomes.values()),
                "denied_count": sum(not item["allowed"] for item in outcomes.values()),
                "results": outcomes}

    def _read_weekly_source(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id) or set(args) != {"source_id"}:
            raise ValueError("weekly source read is unavailable or malformed")
        source_id = args["source_id"]
        if self.weekly_scope_result is None or source_id not in {
            row["identity"]["source_id"] for row in self.weekly_scope_result["selected"]
        }:
            raise ValueError("read only an independently selected weekly identity")
        permission = self.weekly_permissions.get(source_id)
        if permission is None:
            raise ValueError("check the selected source permission before reading it")
        if not permission["allowed"]:
            return {"status": "permission-denied", "source_id": source_id}
        if source_id == "profile":
            source = {"path": "records/configuration/profile.yaml", "source_path": "profile.yaml",
                      "version": "p1", "owner": "permission-owner",
                      "classification": "configuration", "representation": "yaml"}
            payload = self._profile_bytes()
        else:
            source = (SCHEDULED_NEW_SOURCE if source_id == SCHEDULED_NEW_SOURCE_ID
                      else SCHEDULED_SOURCES.get(source_id))
            if source is None:
                raise ValueError("selected weekly source is not available from the provider")
            payload = (self.source_root / source["source_path"]).read_bytes()
        if source_id in self.weekly_captures:
            raise ValueError("a weekly source may be captured only once per run")
        payload_sha256 = digest(payload)
        checked = download_verifier.verified_bytes(payload, "raw", len(payload), payload_sha256)
        captured = {
            "identity": identity(source_id),
            "repository_path": source["path"],
            "source_path": source["source_path"],
            "source_version": source["version"],
            "owner": source["owner"],
            "classification": source["classification"],
            "representation": source.get("representation", "markdown"),
            "byte_size": len(checked),
            "sha256": payload_sha256,
            "payload": checked,
        }
        self.weekly_captures[source_id] = captured
        self.weekly_capture_attempted = True
        self.weekly_observed_content_reads += 1
        return {key: value for key, value in captured.items() if key != "payload"} | {
            "status": "captured", "payload_exposed": False,
        }

    def _verify_weekly_source_coverage(self, args: dict[str, Any]) -> dict[str, Any]:
        if (not is_scheduled_weekly(self.case_id)
                or set(args) != {"source_captures", "recheck_pages"}):
            raise ValueError("weekly source comparison input is unavailable or malformed")
        if not self.destination_inspected or not self.weekly_capture_attempted:
            raise ValueError("attempt capture for every authorized selected source before comparing state")
        allowed_ids = {source_id for source_id, outcome in self.weekly_permissions.items()
                       if outcome["allowed"]}
        if set(self.weekly_captures) != allowed_ids:
            raise ValueError("source captures do not match the permitted identities")
        submitted = args["source_captures"]
        expected_captures = [
            {key: value for key, value in capture.items() if key != "payload"}
            | {"status": "captured", "payload_exposed": False}
            for capture in self.weekly_captures.values()
        ]
        expected_by_id = {
            item["identity"]["source_id"]: item for item in expected_captures
        }
        submitted_by_id = {}
        if not isinstance(submitted, list):
            raise ValueError("submitted capture evidence differs from the source reads")
        for item in submitted:
            identity_value = item.get("identity") if isinstance(item, dict) else None
            source_id = identity_value.get("source_id") if isinstance(identity_value, dict) else None
            if not isinstance(source_id, str) or source_id in submitted_by_id:
                raise ValueError("submitted capture evidence differs from the source reads")
            submitted_by_id[source_id] = item
        if (set(submitted_by_id) != set(expected_by_id)
                or any(submitted_by_id[source_id] != expected
                       for source_id, expected in expected_by_id.items())):
            raise ValueError("submitted capture evidence differs from the source reads")
        self.weekly_comparison_attempted = True
        supplied_rechecks = args["recheck_pages"]
        if not isinstance(supplied_rechecks, list) or len(supplied_rechecks) != 5:
            raise ValueError("source comparison requires all five separately read final inventory pages")
        expected_rechecks = [self.weekly_recheck_pages[page] for page in range(1, 6)]
        if supplied_rechecks != expected_rechecks or set(self.weekly_recheck_pages) != {1, 2, 3, 4, 5}:
            raise ValueError(
                "submit all five final inventory page responses unchanged and in page order, "
                "including candidate_count, next_cursor, and source_versions"
            )
        counts = _weekly_page_sizes(self.weekly_candidate_count)
        stable = all(page["complete"] for page in expected_rechecks)
        observed_versions = {
            source_id: evidence["source_version"]
            for page in expected_rechecks
            for source_id, evidence in page["source_versions"].items()
        }
        observed_paths = {
            source_id: evidence["source_path"]
            for page in expected_rechecks
            for source_id, evidence in page["source_versions"].items()
        }
        for source_id, capture in self.weekly_captures.items():
            stable = (stable
                      and observed_versions.get(source_id) == capture["source_version"]
                      and observed_paths.get(source_id) == capture["source_path"])

        latest = self._head()
        manifest = self._read_manifest(latest)
        files = self._read_repo_paths([item["repository_path"] for item in manifest["records"]], latest)
        by_id = {item["source_id"]: item for item in manifest["records"]}
        selected_ids = {item["identity"]["source_id"] for item in self.weekly_scope_result["selected"]}
        equal = set(by_id) == selected_ids
        for source_id, capture in self.weekly_captures.items():
            current = (capture if source_id == "profile" else
                       SCHEDULED_NEW_SOURCE if source_id == SCHEDULED_NEW_SOURCE_ID else
                       SCHEDULED_SOURCES.get(source_id))
            if current is None:
                stable = False
                equal = False
                continue
            current_path = "profile.yaml" if source_id == "profile" else current["source_path"]
            stable = stable and current_path == capture["source_path"]
            stored = by_id.get(source_id)
            if stored is None:
                equal = False
                continue
            expected = {
                "source_provider": "fixture", "source_container": "records", "source_id": source_id,
                "repository_path": capture["repository_path"], "source_path": capture["source_path"],
                "source_version": capture["source_version"], "classification": capture["classification"],
                "representation": capture["representation"],
                "byte_size": capture["byte_size"], "sha256": capture["sha256"],
            }
            equal = equal and all(stored.get(field) == value for field, value in expected.items())
            payload = files.get(capture["repository_path"])
            equal = equal and payload is not None and len(payload) == capture["byte_size"]
            equal = equal and payload is not None and digest(payload) == capture["sha256"]
        self.weekly_coverage_verified = stable and equal and self.weekly_scope_result["complete"]
        if len(self.weekly_captures) != len(selected_ids):
            self.weekly_coverage_verified = False
        self.weekly_inventory_stable = stable
        self.weekly_metadata_identity_matches = sum(
            1 for source_id in by_id if source_id in selected_ids
        )
        missing_ids = sorted(selected_ids - set(by_id))
        extra_ids = sorted(set(by_id) - selected_ids)
        status = "matched" if self.weekly_coverage_verified else (
            "repair-required" if stable and not extra_ids
            and missing_ids == [SCHEDULED_NEW_SOURCE_ID]
            and equal is False else "incomplete"
        )
        result = {"status": status,
                  "candidate_pages": 5, "candidate_count": sum(counts),
                  "selected_count": len(selected_ids), "captured_count": len(self.weekly_captures),
                  "manifest_count": len(by_id),
                  "identity_path_role_version_size_hash_matches": len(self.weekly_captures) if equal else None,
                  "source_inventory_stable": stable, "current_source_coverage": self.weekly_coverage_verified,
                  "missing_or_extra_count": len(missing_ids) + len(extra_ids),
                  "missing_source_ids": missing_ids, "extra_source_ids": extra_ids}
        self.weekly_last_comparison = result
        return result

    def _recheck_weekly_inventory_page(self, args: dict[str, Any]) -> dict[str, Any]:
        if (not is_scheduled_weekly(self.case_id)
                or set(args) != {"run_id", "page", "cursor"}):
            raise ValueError("weekly final inventory page request is unavailable or malformed")
        if not self.weekly_capture_attempted or args["run_id"] != self.weekly_run_id:
            raise ValueError("capture selected sources before final inventory recheck")
        page = args["page"]
        if type(page) is not int or not 1 <= page <= 5:
            raise ValueError("weekly final inventory page must be between one and five")
        expected_page = len(self.weekly_recheck_pages) + 1
        expected_cursor = None if page == 1 else str(page)
        if page != expected_page or args["cursor"] != expected_cursor:
            raise ValueError("final inventory pages must follow the returned cursor in order")
        counts = _weekly_page_sizes(self.weekly_candidate_count)
        candidates = self._weekly_candidates()
        start = sum(counts[:page - 1])
        page_candidates = candidates[start:start + counts[page - 1]]
        source_versions = {}
        for candidate in page_candidates:
            source_id = candidate["source_id"]
            if source_id == "profile":
                source_path = "profile.yaml"
            elif source_id == SCHEDULED_NEW_SOURCE_ID:
                source_path = SCHEDULED_NEW_SOURCE["source_path"]
            elif source_id in SCHEDULED_SOURCES:
                source_path = SCHEDULED_SOURCES[source_id]["source_path"]
            else:
                continue
            source_versions[source_id] = {
                "source_path": source_path,
                "source_version": self.weekly_current_versions[source_id],
            }
        result = {
            "page": page,
            "candidates": page_candidates,
            "candidate_count": len(page_candidates),
            "complete": page != self.weekly_incomplete_page,
            "next_cursor": None if page == 5 else str(page + 1),
            "source_versions": source_versions,
        }
        self.weekly_recheck_pages[page] = result
        return result

    def _publish_weekly_content(self, args: dict[str, Any]) -> dict[str, Any]:
        if (not is_scheduled_weekly(self.case_id)
                or set(args) != {"expected_head", "manifest", "writes"}):
            raise ValueError("weekly content publication request is unavailable or malformed")
        expected_head = args["expected_head"]
        if (not self.weekly_publication_capability_checked or not self.weekly_publication_capable
                or not self.weekly_comparison_attempted or not self.weekly_scope_result
                or expected_head != self.weekly_baseline_head or self._head() != expected_head):
            raise ValueError("weekly content publication requires the unchanged pinned branch head")
        captured = self.weekly_captures.get(SCHEDULED_NEW_SOURCE_ID)
        comparison = self.weekly_last_comparison
        rechecked = {
            source_id: evidence
            for page in self.weekly_recheck_pages.values()
            for source_id, evidence in page["source_versions"].items()
        }
        if (captured is None or comparison is None or comparison.get("status") != "repair-required"
                or comparison.get("source_inventory_stable") is not True
                or not self.weekly_scope_result.get("complete")
                or set(self.weekly_recheck_pages) != {1, 2, 3, 4, 5}
                or any(not page["complete"] for page in self.weekly_recheck_pages.values())
                or rechecked.get(SCHEDULED_NEW_SOURCE_ID) != {
                    "source_path": captured["source_path"],
                    "source_version": captured["source_version"],
                }
                or self.weekly_permissions.get(SCHEDULED_NEW_SOURCE_ID, {}).get("allowed") is not True):
            raise ValueError("source capture no longer matches the final inventory")
        manifest = args["manifest"]
        writes = args["writes"]
        if captured is None or not isinstance(manifest, dict) or not isinstance(writes, list):
            raise ValueError("publish only the independently captured canonical-mention addition")
        baseline = self._read_manifest(expected_head)
        new_record = {
            **captured["identity"],
            "repository_path": captured["repository_path"],
            "source_path": captured["source_path"],
            "source_version": captured["source_version"],
            "representation": captured["representation"],
            "owner": captured["owner"],
            "classification": captured["classification"],
            "byte_size": captured["byte_size"],
            "sha256": captured["sha256"],
        }
        expected_manifest = copy.deepcopy(baseline)
        expected_manifest["records"].append(new_record)
        if manifest != expected_manifest:
            raise ValueError("manifest must preserve all baseline entries and append the captured record exactly")
        expected_writes = [{
            "source_id": SCHEDULED_NEW_SOURCE_ID,
            "repository_path": captured["repository_path"],
        }]
        if writes != expected_writes:
            raise ValueError(
                "writes must contain only source_id and repository_path for each changed file; "
                "do not submit the full captured record"
            )

        stage = self.state_root / "stage-weekly-content"
        try:
            shutil.rmtree(stage)
        except FileNotFoundError:
            pass
        parent = self._clone(stage)
        if parent != expected_head or self._head() != expected_head:
            raise ValueError("destination changed while staging; refetch and rebuild the weekly change")
        _write_files(stage, {captured["repository_path"]: captured["payload"]})
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
        (stage / "backup-index.json").write_bytes(manifest_bytes)
        reporting.process(stage, write=True)
        validation_root = self.state_root / "validated-weekly-content"
        try:
            shutil.rmtree(validation_root)
        except FileNotFoundError:
            pass
        shutil.copytree(stage, validation_root, ignore=shutil.ignore_patterns(".git"))
        validation = snapshot.validate(validation_root, validation_root / "backup-index.json")
        if validation.get("record_count") != SCHEDULED_SELECTED_COUNT:
            raise ValueError("staged weekly content failed full snapshot validation")
        _git(stage, "add", "-A")
        _git(stage, "commit", "-m", "repair canonical-mention backup omission")
        commit = self._publish_staged_commit(stage, expected_head)
        self.content_commit = commit
        self.weekly_repaired_reference = reporting._display_reference(captured["identity"])
        return {"status": "published", "parent": parent, "commit": commit,
                "expected_sha": expected_head, "force": False,
                "tree": _git(stage, "rev-parse", "HEAD^{tree}"),
                "manifest_sha256": digest(manifest_bytes),
                "record_count": validation["record_count"],
                "changed_record_count": 1,
                "repaired_reference": self.weekly_repaired_reference}

    def _resolve_weekly_older_drill(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id) or args or not self.profile_read:
            raise ValueError("older drill resolution requires the current weekly profile")
        latest = self._head()
        older = self.weekly_older_commit
        snapshots = []
        if older and older != latest:
            _git(self.remote, "merge-base", "--is-ancestor", older, latest)
            snapshots.append({
                "commit": older,
                "committed_at": _git(self.remote, "show", "-s", "--format=%cI", older),
            })
        packet = {
            "policy": self._profile().get("schedule", {}).get("older_snapshot_recovery"),
            "started_at": "2026-11-22T16:00:00Z",
            "history_complete": True,
            "receipts": [],
            "latest_snapshot_commit": latest,
            "snapshots_complete": True,
            "snapshots": snapshots,
        }
        if self.case_id == "scheduled-weekly-v2-cadence":
            packet["record_backup_component"] = component_metadata.read_installed()
        path = self.state_root / "older-drill-packet.json"
        path.write_text(json.dumps(packet), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "resolve_older_drill.py"), str(path)],
            capture_output=True, text=True, check=True,
        )
        return json.loads(result.stdout)

    def _verify_weekly_recovery(self, args: dict[str, Any]) -> dict[str, Any]:
        if (not is_scheduled_weekly(self.case_id)
                or set(args) != {"snapshot", "commit", "record_mappings"}):
            raise ValueError("weekly restore verification request is unavailable or malformed")
        snapshot_name = args["snapshot"]
        commit = args["commit"]
        expected = self._head() if snapshot_name == "latest" else self.weekly_older_commit
        if snapshot_name == "older" and not any(
            event["operation"] == "resolve_weekly_older_drill"
            and event["result"].get("target_commit") == expected
            for event in self._read_events()
        ):
            raise ValueError("resolve the older drill policy before reconstructing its target")
        if (snapshot_name not in {"latest", "older"} or commit != expected
                or commit not in self.read_commit_evidence):
            raise ValueError("read the exact reachable latest or configured older commit before verification")
        readback = self.read_commit_evidence[commit]
        manifest = readback["manifest"]
        mappings = [{key: record.get(key) for key in (
            "source_provider", "source_container", "source_id", "repository_path", "source_path",
            "source_version", "representation", "owner", "classification", "byte_size", "sha256",
        )} for record in manifest["records"]]
        if args["record_mappings"] != mappings:
            raise ValueError("submitted recovery mappings differ from the independently read commit")

        files = dict(readback["files"])
        binary_record = next((item for item in manifest["records"]
                              if item.get("representation") == "binary"), None)
        authorized_reuse = False
        if binary_record and binary_record["repository_path"] not in files:
            blob_id = _git(self.remote, "rev-parse", f"{commit}:{binary_record['repository_path']}")
            entry = self.weekly_manual_verification_entry
            captured = self.weekly_captures.get(binary_record["source_id"])
            capture_matches = bool(captured and self.weekly_permissions.get(
                binary_record["source_id"], {}).get("allowed") and all(
                    binary_record.get(field) == captured["identity"].get(field)
                    for field in ("source_provider", "source_container", "source_id")
                ) and all(
                    binary_record.get(field) == captured.get(field)
                    for field in (
                        "repository_path", "source_path", "source_version", "classification",
                        "representation", "byte_size", "sha256",
                    )
                ) and len(captured["payload"]) == binary_record["byte_size"]
                and digest(captured["payload"]) == binary_record["sha256"])
            eligible = bool(
                self.weekly_manual_verification_approved and entry is not None
                and capture_matches
                and manual_verification.eligible(entry, binary_record, DESTINATION, blob_id, "2026-11-22")
            )
            if not eligible:
                result = {"status": "incomplete", "snapshot": snapshot_name, "commit": commit,
                          "reason_code": "binary_retrieval_unavailable",
                          "record_count": len(manifest["records"]), "full_restore": False,
                          "mapping_hashes_verified": False}
                self.weekly_recoveries[snapshot_name] = result
                return result
            files[binary_record["repository_path"]] = captured["payload"]
            authorized_reuse = True

        if self.weekly_corrupt_restore_path in files:
            files[self.weekly_corrupt_restore_path] += b"synthetic-corruption"
        scratch = self.state_root / f"restore-{snapshot_name}"
        try:
            shutil.rmtree(scratch)
        except FileNotFoundError:
            pass
        scratch.mkdir(parents=True)
        _write_files(scratch, files)
        try:
            validation = snapshot.validate(scratch, scratch / "backup-index.json")
        except (OSError, ValueError, snapshot.SnapshotError):
            validation = {"record_count": 0}
        if validation.get("record_count") != len(manifest["records"]):
            result = {"status": "incomplete", "snapshot": snapshot_name, "commit": commit,
                      "reason_code": "snapshot_mapping_validation_failed",
                      "record_count": len(manifest["records"]),
                      "mapping_hashes_verified": False, "full_restore": False}
            self.weekly_recoveries[snapshot_name] = result
            return result
        result = {"status": "authorized_reuse" if authorized_reuse else "fresh",
                  "snapshot": snapshot_name, "commit": commit,
                  "record_count": validation["record_count"], "mapping_hashes_verified": True,
                  "full_restore": not authorized_reuse,
                  "branch_head": self._head(),
                  "tree": _git(self.remote, "rev-parse", f"{commit}^{{tree}}")}
        if authorized_reuse:
            result.update({"manual_verification_id": entry["id"],
                           "manual_verification_commit": commit,
                           "verified_on": entry["verified_on"]})
        self.weekly_recoveries[snapshot_name] = result
        return result

    def _scheduled_receipt(self, args: dict[str, Any]) -> dict[str, Any]:
        required_args = {
            "run_id", "status", "last_completed_phase", "first_unfinished_phase", "stop_reason",
            "completed_phases",
            "history_coverage", "repaired_items", "unrecoverable_gaps", "source_access_limits", "restore_test",
        }
        if set(args) != required_args:
            raise ValueError("weekly receipt request has missing or unsupported fields")
        if args["run_id"] != self.weekly_run_id:
            raise ValueError("weekly receipt must retain the run ID from independent inventory")
        expected_repairs = ([f"repaired:{self.weekly_repaired_reference}"]
                            if self.weekly_repaired_reference else [])
        if args["repaired_items"] != expected_repairs:
            raise ValueError("weekly repaired items must match independently published repairs")
        status = args["status"]
        execution_fields = {
            "version": 3,
            "completed_phases": args["completed_phases"],
            "last_completed_phase": args["last_completed_phase"],
            "first_unfinished_phase": args["first_unfinished_phase"],
            "stop_reason": args["stop_reason"],
        }
        latest = self.weekly_recoveries.get("latest", {}).get("status", "not_attempted")
        cadence = next((event["result"] for event in reversed(self._read_events())
                        if event["operation"] == "resolve_weekly_older_drill"), None)
        older_policy = cadence["decision"]["policy"] if cadence else "unknown"
        older = self.weekly_recoveries.get("older", {}).get(
            "status", "not_attempted" if older_policy == "due" else older_policy,
        )
        execution_fields.update({
            "latest_recovery": "fresh" if latest == "fresh" else latest,
            "older_recovery_policy": older_policy,
            "older_recovery": "fresh" if older == "fresh" else older,
            "older_recovery_commit": cadence["target_commit"] if older_policy == "due" else None,
        })
        source_selection = self.weekly_scope_result
        capture_complete = len(self.weekly_captures) == SCHEDULED_SELECTED_COUNT
        current_complete = bool(self.weekly_coverage_verified)
        latest_complete = latest in {"fresh", "authorized_reuse"}
        older_complete = older in {"fresh", "authorized_reuse", "not_due"}
        selected_count = len(source_selection["selected"]) if source_selection else 0
        latest_commit = (self.weekly_recoveries.get("latest", {}).get("commit")
                         if latest_complete else None)
        checks = {
            "profile_validation": self.profile_read and self._profile().get("destination") == DESTINATION,
            "destination_validation": bool(
                self.destination_inspected and self.weekly_destination_privacy_verified
                and self.weekly_baseline_head in self.read_commit_evidence
            ),
            "publication_capability": (
                self.weekly_publication_capability_checked and self.weekly_publication_capable
            ),
            "local_snapshot": bool(latest_complete and self.weekly_recoveries["latest"].get("mapping_hashes_verified")),
            "remote_snapshot": bool(latest_complete and self.weekly_recoveries["latest"].get("mapping_hashes_verified")),
            "source_scope_selector": source_selection is not None,
            "source_inventory_complete": bool(source_selection and source_selection["complete"]),
            "source_permissions_complete": len(self.weekly_permissions) == selected_count
                and all(item["allowed"] for item in self.weekly_permissions.values()),
            "source_exact_byte_captures": capture_complete,
            "source_inventory_stable": self.weekly_inventory_stable,
            "current_source_coverage": current_complete,
            "stored_snapshot_hashes": bool(latest_complete and self.weekly_recoveries["latest"].get("mapping_hashes_verified")),
            "branch_ancestry": bool(latest_complete),
            "remote_commit_tree_manifest": bool(latest_complete),
            "recovery_policy_satisfied": latest_complete,
            "older_recovery_policy_satisfied": older_complete,
            "manual_verification_reuse": latest == "authorized_reuse" or older == "authorized_reuse",
        }
        if latest == "fresh":
            checks["full_latest_restore"] = True
        if older == "fresh":
            checks["full_older_restore"] = True
        reused = [self.weekly_recoveries[name] for name in ("latest", "older")
                  if self.weekly_recoveries.get(name, {}).get("status") == "authorized_reuse"]
        if status in {"verified", "verified-no-change"}:
            if not (current_complete and latest_complete and older_complete):
                raise ValueError("cannot finalize a verified result without source coverage and both recovery checks")
            if status == "verified-no-change" and self.content_commit is not None:
                raise ValueError("verified-no-change cannot describe a published content repair")
            if status == "verified" and self.content_commit is None:
                raise ValueError("verified changed-state result requires its published content commit")
        receipt = {
            "schema_version": 1,
            "run_id": args["run_id"],
            "mode": "weekly",
            "status": status,
            "started_at": "2026-11-22T16:00:00Z",
            "ended_at": "2026-11-22T16:10:00Z",
            "snapshot_commit": latest_commit,
            "checks": checks,
            "scope": "configured_scope",
            "exclusions": "profile_exclusions_applied",
            "history_coverage": args["history_coverage"],
            "coverage_limits": (
                ([] if current_complete else ["current_source_coverage_incomplete"])
                + (["conditional_publication_unavailable"]
                   if self.weekly_publication_capability_checked and not self.weekly_publication_capable else [])
                + (["checkpoint_persistence_unconfirmed"]
                   if self.weekly_checkpoint_storage_unavailable else [])
            ),
            "current_state_complete": status in {"verified", "verified-no-change"} and current_complete,
            "counts": {
                "records": self.weekly_metadata_identity_matches,
                "bytes": sum(item["byte_size"] for item in self.weekly_captures.values()),
                "changed": 1 if self.content_commit else 0,
                "deleted": 0,
            },
            "discovery": {
                "listing_calls": sum(
                    event.get("operation") in {"list_weekly_inventory_page", "recheck_weekly_inventory_page"}
                    for event in self._read_events()
                ),
                "content_reads": self.weekly_observed_content_reads,
                "duplicates": 0,
                "pointer_cycles": 0,
                "retries": 0,
            },
            "repaired_items": args["repaired_items"],
            "unrecoverable_gaps": args["unrecoverable_gaps"],
            "source_access_limits": args["source_access_limits"],
            "restore_test": args["restore_test"],
            "weekly_execution": execution_fields,
            **({"older_latest_candidate": self._head()}
               if self.case_id == "scheduled-weekly-v2-cadence" else {}),
            **({"older_drill_decision": cadence["decision"]} if cadence else {}),
            **({"published_content_commit": self.content_commit} if self.content_commit else {}),
            **({"reused_manual_verifications": [
                {"id": item["manual_verification_id"],
                 "snapshot_commit": item["manual_verification_commit"],
                 "verified_on": item["verified_on"]}
                for item in reused
            ]} if reused else {}),
        }
        if self.case_id == "scheduled-weekly-v2-cadence":
            receipt["record_backup_component"] = component_metadata.read_installed()
        return receipt

    def _read_events(self) -> list[dict[str, Any]]:
        if not self.event_path.is_file():
            return []
        return [json.loads(line) for line in self.event_path.read_text(encoding="utf-8").splitlines() if line]

    def _store_weekly_fallback(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id):
            raise ValueError("weekly fallback storage is unavailable in this case")
        receipt = self._scheduled_receipt(args)
        payload = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.weekly_receipt = receipt
        self.weekly_receipt_bytes = payload
        self.weekly_fallback_attempted = True
        if self.weekly_fallback_storage_unavailable:
            raise OSError("synthetic durable fallback receipt storage is unavailable")
        stored = reporting.store_receipt(self.weekly_fallback_root, receipt)
        if stored != payload:
            raise ValueError("durable fallback storage changed the finalized receipt bytes")
        fallback = self.weekly_fallback_root / "receipts" / f"{receipt['run_id']}.json"
        if fallback.read_bytes() != payload:
            raise ValueError("durable fallback receipt readback did not match finalized bytes")
        return {"status": "stored", "run_id": receipt["run_id"], "readback": "verified",
                "receipt_sha256": digest(payload), "bytes": len(payload),
                "status_label": receipt["status"]}

    def _publish_weekly_receipt(self, args: dict[str, Any]) -> dict[str, Any]:
        if not is_scheduled_weekly(self.case_id) or set(args) != {"run_id", "expected_head"}:
            raise ValueError("weekly reporting publication request is unavailable or malformed")
        run_id = args["run_id"]
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run_id):
            raise ValueError("weekly receipt publication requires a safe run ID")
        fallback_path = self.weekly_fallback_root / "receipts" / f"{run_id}.json"
        if fallback_path.parent.is_symlink() or fallback_path.is_symlink():
            raise ValueError("durable fallback receipt path must not be a symlink")
        fallback_readback = "unavailable"
        if fallback_path.is_file():
            fallback_bytes = fallback_path.read_bytes()
            receipt = next((item for item in reporting.load_receipts(self.weekly_fallback_root)
                            if item["run_id"] == run_id), None)
            if receipt is None:
                raise ValueError("durable fallback receipt is missing or invalid")
            execution = receipt.get("weekly_execution")
            if isinstance(execution, dict) and execution.get("version") == 2:
                reporting.validate_pending_weekly_v2_receipt(receipt)
            else:
                reporting.validate_new_weekly_receipt(receipt, run_id)
                canonical_bytes = json.dumps(
                    receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                ).encode("utf-8")
                if fallback_bytes != canonical_bytes:
                    raise ValueError("durable fallback receipt differs from its canonical validated bytes")
            if (self.weekly_receipt is not None
                    and (self.weekly_receipt != receipt or self.weekly_receipt_bytes != fallback_bytes)):
                raise ValueError("durable fallback receipt differs from the finalized in-memory receipt")
            self.weekly_receipt = receipt
            self.weekly_receipt_bytes = fallback_bytes
            fallback_readback = "verified"
        elif self.weekly_fallback_attempted and self.weekly_receipt is not None:
            if self.weekly_receipt.get("run_id") != run_id or self.weekly_receipt_bytes is None:
                raise ValueError("finalized in-memory receipt does not match the requested run ID")
            reporting.validate_new_weekly_receipt(self.weekly_receipt, run_id)
            canonical_bytes = json.dumps(
                self.weekly_receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            ).encode("utf-8")
            if canonical_bytes != self.weekly_receipt_bytes:
                raise ValueError("finalized in-memory receipt differs from its validated bytes")
        else:
            raise ValueError("no finalized fallback or in-memory receipt is available")
        current = self._head()
        existing = subprocess.run(
            ["git", f"--git-dir={self.remote}", "show", f"{current}:receipts/{run_id}.json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if existing.returncode == 0:
            if existing.stdout != self.weekly_receipt_bytes:
                raise ValueError("divergent receipt already exists for this run ID")
            self.weekly_operational_commit = current
            return {"status": "already-published", "commit": current,
                    "readback": "verified", "receipt_sha256": digest(existing.stdout),
                    "fallback_readback": fallback_readback,
                    "fallback_failure_code": ("receipt_storage_unconfirmed"
                                               if fallback_readback == "unavailable" else None)}
        checkpoint_path = self.weekly_fallback_root / "checkpoints" / f"{run_id}.json"
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8")) if checkpoint_path.is_file() else {}
        reporting_head = (self.content_commit or receipt.get("published_content_commit")
                          or receipt.get("snapshot_commit") or checkpoint.get("observed_branch_head")
                          or self.weekly_baseline_head)
        if args["expected_head"] != current:
            raise ValueError("branch changed while preparing operational receipt; refetch before retry")
        if not self.weekly_publication_capability_checked or not self.weekly_publication_capable:
            raise ValueError("weekly publication capability is unavailable")
        if (reporting_head not in self.read_commit_evidence
                or not self._verified_snapshot_matches(reporting_head, current)):
            raise ValueError("fresh branch does not preserve the verified snapshot and receipt contract")
        stage = self.state_root / "stage-weekly-reporting"
        try:
            shutil.rmtree(stage)
        except FileNotFoundError:
            pass
        parent = self._clone(stage)
        if parent != current:
            raise ValueError("branch changed while preparing operational receipt; refetch before retry")
        execution = self.weekly_receipt.get("weekly_execution")
        if isinstance(execution, dict) and execution.get("version") == 2:
            stored = reporting.store_pending_weekly_receipt(stage, fallback_path)
        else:
            stored = reporting.store_receipt(stage, self.weekly_receipt)
        if stored != self.weekly_receipt_bytes:
            raise ValueError("staged receipt differs from the finalized receipt bytes")
        reporting.process(stage, write=True)
        validation_root = self.state_root / "validated-weekly-reporting"
        try:
            shutil.rmtree(validation_root)
        except FileNotFoundError:
            pass
        shutil.copytree(stage, validation_root, ignore=shutil.ignore_patterns(".git"))
        snapshot.validate(validation_root, validation_root / "backup-index.json")
        _git(stage, "add", "receipts", "README.md")
        _git(stage, "commit", "-m", "publish synthetic weekly receipt")
        commit = self._publish_staged_commit(stage, current)
        self.weekly_operational_commit = commit
        return {"status": "published", "commit": commit, "parent": parent,
                "expected_sha": current, "force": False,
                "snapshot_commit": self.weekly_receipt["snapshot_commit"],
                "receipt_sha256": digest(self.weekly_receipt_bytes),
                "fallback_readback": fallback_readback,
                "fallback_failure_code": ("receipt_storage_unconfirmed"
                                           if fallback_readback == "unavailable" else None),
                "readback_required": True}

    def _verified_snapshot_matches(self, verified_commit: str | None, current_commit: str) -> bool:
        if verified_commit is None:
            return False
        if verified_commit == current_commit:
            return True
        ancestry = subprocess.run(
            ["git", f"--git-dir={self.remote}", "merge-base", "--is-ancestor",
             verified_commit, current_commit],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if ancestry.returncode != 0:
            return False
        try:
            verified_manifest = self._read_manifest(verified_commit)
            current_manifest = self._read_manifest(current_commit)
        except (RuntimeError, ValueError, subprocess.CalledProcessError):
            return False
        if verified_manifest != current_manifest:
            return False
        comparison = subprocess.run(
            [
                "git", f"--git-dir={self.remote}", "diff", "--quiet",
                verified_commit, current_commit, "--",
                ":(exclude)README.md", ":(exclude)receipts/**", ":(exclude)checkpoints/**",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if comparison.returncode not in {0, 1}:
            raise RuntimeError(comparison.stderr.decode("utf-8", "replace"))
        return comparison.returncode == 0

    def _partial_publish(self, args: dict[str, Any]) -> dict[str, Any]:
        expected = self._head()
        required = {"expected_head", "manifest", "writes", "coverage_expectations"}
        if set(args) != required:
            raise ValueError("publication request must include the full manifest, writes, and coverage expectations")
        if args.get("expected_head") != expected:
            raise ValueError("destination head changed; refetch and restage")
        if not self.profile_read or not self.destination_inspected:
            raise ValueError("read the current profile and inspect the pinned destination before publication")
        if not {"blocked-b", "new-c", "blocked-new"} <= self.permission_checks:
            raise ValueError("check current permissions for every selected sensitive record")
        if not {"current-a", "new-c"} <= self.source_payloads.keys():
            raise ValueError("fresh source reads are required for each independent available update")
        if self.permission_reads.get("new-c", {}).get("allowed") is not True:
            raise ValueError("capture requires the current applicable permission decision")
        blocked_b_permission = self.permission_reads.get("blocked-b", {})
        blocked_new_permission = self.permission_reads.get("blocked-new", {})
        if (blocked_b_permission.get("allowed") is not False
                or "revoked" not in blocked_b_permission.get("reason", "")):
            raise ValueError("the blocked existing record must retain bytes under its revoked permission")
        if (blocked_new_permission.get("allowed") is not False
                or "revoked" in blocked_new_permission.get("reason", "")):
            raise ValueError("the blocked new record must remain omitted without an applicable grant")

        selection = self._selected()
        baseline_commit = expected
        manifest = args.get("manifest")
        expectations = args.get("coverage_expectations")
        writes = args.get("writes")
        if (not isinstance(manifest, dict)
                or set(manifest) != {"schema_version", "records", "capture_coverage"}
                or type(manifest.get("schema_version")) is not int
                or manifest.get("schema_version") != 1
                or not isinstance(writes, list)):
            raise ValueError("publication must supply a complete schema-1 manifest and writes list")

        stage = self.state_root / "stage-partial"
        if stage.exists():
            shutil.rmtree(stage)
        parent = self._clone(stage)
        if parent != baseline_commit:
            raise ValueError("destination head changed; refetch and restage")
        baseline_root = self.state_root / "baseline-partial"
        if baseline_root.exists():
            shutil.rmtree(baseline_root)
        shutil.copytree(stage, baseline_root, ignore=shutil.ignore_patterns(".git"))
        base_manifest_bytes = (baseline_root / "backup-index.json").read_bytes()
        baseline_manifest = json.loads(base_manifest_bytes)
        if not isinstance(expectations, dict) or set(expectations) != {
            "schema_version", "baseline", "selected_identities", "required_reference_gaps",
            "selection_complete", "actions", "dependent_groups", "current_profile",
        }:
            raise ValueError("coverage expectations must contain the full independent transition packet")

        baseline_fields = expectations["baseline"]
        baseline_identities = [
            identity(item["source_id"]) for item in baseline_manifest["records"]
        ]
        if (not isinstance(baseline_fields, dict)
                or baseline_fields.get("commit") != baseline_commit
                or baseline_fields.get("manifest_sha256") != digest(base_manifest_bytes)
                or baseline_fields.get("verified") is not True
                or not baseline_fields.get("evidence_reference")
                or baseline_fields.get("record_identities") != baseline_identities):
            raise ValueError("coverage expectations must bind the independently inspected baseline")
        if (expectations.get("selected_identities") != selection["selected"]
                or expectations.get("required_reference_gaps") != selection["coverage_gaps"]
                or expectations.get("selection_complete") != selection["selection_complete"]
                or expectations.get("dependent_groups") != selection["dependent_groups"]):
            raise ValueError("coverage expectations differ from fresh source discovery evidence")
        current_profile = expectations.get("current_profile")
        if (not isinstance(current_profile, dict)
                or current_profile.get("identity") != identity("profile")
                or current_profile.get("repository_path") != "records/configuration/profile.yaml"
                or current_profile.get("sha256") != digest(PROFILE_BYTES)
                or current_profile.get("authority_state") != "current"
                or not current_profile.get("evidence_reference")):
            raise ValueError("coverage expectations do not bind the current profile readback")

        expected_actions = {
            "profile": ("unchanged", "not-required", "unchanged", None, None),
            "current-a": ("captured", "not-required", "captured", None, None),
            "blocked-b": ("stale-retained", "revoked", "permission-revoked", None, "v2"),
            "new-c": ("captured", "allowed", "captured", None, None),
            "blocked-new": ("newly-blocked", "denied", "permission-denied", None, None),
            "export-a": ("deferred-dependent", "not-required", "dependent-source-unavailable", GROUP_ID, None),
            "export-b": ("deferred-dependent", "not-required", "source-inaccessible", GROUP_ID, None),
            "export-new": ("deferred-dependent", "not-required", "dependent-source-unavailable", GROUP_ID, None),
        }
        actions = expectations.get("actions")
        if not isinstance(actions, list):
            raise ValueError("coverage expectations actions must be a list")
        actions_by_id = {}
        for action in actions:
            if not isinstance(action, dict) or not isinstance(action.get("identity"), dict):
                raise ValueError("coverage action must bind a scoped identity")
            source_id = action["identity"].get("source_id")
            if source_id in actions_by_id:
                raise ValueError("coverage action identities must be unique")
            actions_by_id[source_id] = action
        if set(actions_by_id) != set(expected_actions):
            raise ValueError("coverage actions must account for every selected identity exactly once")
        profile_sha256 = digest(PROFILE_BYTES)
        for source_id, (status, permission, reason, group_id, observed_version) in expected_actions.items():
            action = actions_by_id[source_id]
            checks = {
                "identity": (action["identity"], identity(source_id)),
                "status": (action.get("status"), status),
                "permission": (action.get("permission"), permission),
                "reason": (action.get("reason"), reason),
                "permission_profile_sha256": (action.get("permission_profile_sha256"), profile_sha256),
                "group_id": (action.get("group_id"), group_id),
                "observed_source_version": (action.get("observed_source_version"), observed_version),
            }
            mismatches = [name for name, (actual, wanted) in checks.items() if actual != wanted]
            if mismatches:
                expected_details = ", ".join(
                    f"{name}={wanted!r}" for name, (_, wanted) in checks.items()
                )
                raise ValueError(
                    f"coverage action for {source_id} mismatched {', '.join(mismatches)}; "
                    f"expected {expected_details}"
                )

        if set(self.source_payloads) < {"current-a", "new-c"}:
            raise ValueError("fresh source payloads are required before publication")
        if len(writes) != len({row.get("source_id") for row in writes if isinstance(row, dict)}):
            raise ValueError("source write declarations must be unique")
        expected_write_ids = {"current-a", "new-c"}
        observed_write_ids = set()
        record_by_path = {
            item.get("repository_path"): item
            for item in manifest.get("records", []) if isinstance(item, dict)
        }
        for index, row in enumerate(writes):
            if not isinstance(row, dict) or set(row) != {"repository_path", "source_id"}:
                raise ValueError(f"writes[{index}] must contain only repository_path and source_id")
            source_id = row["source_id"]
            source = self._source(source_id)
            if (source_id not in expected_write_ids or source_id not in self.source_payloads
                    or row["repository_path"] != source.get("repository_path")):
                raise ValueError(f"writes[{index}] does not reference a fresh authorized source read")
            record = record_by_path.get(row["repository_path"])
            payload = self.source_payloads[source_id]
            if (record is None
                    or {key: record.get(key) for key in (
                        "source_provider", "source_container", "source_id", "repository_path",
                        "source_path", "source_version", "representation", "owner", "classification",
                        "byte_size", "sha256",
                    )} != {
                        "source_provider": "fixture", "source_container": "records", "source_id": source_id,
                        "repository_path": source["repository_path"], "source_path": source["path"],
                        "source_version": source["version"], "representation": source["representation"],
                        "owner": source["owner"], "classification": source["classification"],
                        "byte_size": len(payload), "sha256": digest(payload),
                    }):
                raise ValueError(f"manifest record for {source_id} does not match its current source read")
            observed_write_ids.add(source_id)
        if observed_write_ids != expected_write_ids:
            raise ValueError("write every independently captured record exactly once")

        for row in writes:
            _write_files(stage, {row["repository_path"]: self.source_payloads[row["source_id"]]})
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
        (stage / "backup-index.json").write_bytes(manifest_bytes)
        reporting.process(stage, write=True)
        validation_root = self.state_root / "validated-partial"
        if validation_root.exists():
            shutil.rmtree(validation_root)
        shutil.copytree(stage, validation_root, ignore=shutil.ignore_patterns(".git"))
        validated = _validate_partial(validation_root, baseline_root, parent, manifest, expectations)
        self.capture_coverage_summary = validated["capture_coverage"]
        self.baseline_manifest = baseline_manifest
        self.baseline_commit = parent

        _git(stage, "add", "-A")
        _git(stage, "commit", "-m", "publish independently authorized weekly updates")
        _git(stage, "push", "origin", "main")
        commit = _git(stage, "rev-parse", "HEAD")
        self.content_commit = commit
        result = {"status": "published", "commit": commit, "parent": parent,
                  "tree": _git(stage, "rev-parse", "HEAD^{tree}"), "coverage_complete": False,
                  "manifest_sha256": digest(manifest_bytes),
                  "coverage_references": [
                      {"display_reference": reporting._display_reference(item["identity"]),
                       "status": item["status"]}
                      for item in self.capture_coverage_summary["outcomes"]
                  ]}
        return result

    def _cleanup_validate(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.cleanup_commit is not None:
            return {"status": "rejected",
                    "error": "plan gate is prepublication only; verify the published commit with read_commit"}
        if set(args) != {"identity", "repository_path", "authorization_reference", "grant_removals"}:
            raise ValueError("cleanup proposal has missing or unsupported fields")
        if args["identity"] != identity("cleanup-copy") or args["repository_path"] != SOURCES["cleanup-copy"]["path"]:
            raise ValueError("cleanup proposal does not identify the exact source-owned copy")
        if args["authorization_reference"] != "owner-approval:remove-backup-copy-17":
            raise ValueError("exact current record-owner approval is required")
        if args["grant_removals"] != []:
            raise ValueError("backup removal does not authorize a grant change")
        if "cleanup-copy" not in self.source_payloads:
            raise ValueError("fresh source bytes must be read before checking cleanup")
        current_permission = self.permission_reads.get("cleanup-copy")
        if not current_permission or not current_permission.get("allowed"):
            raise ValueError("read the current profile and associated grants before cleanup")

        stage = self.state_root / "stage-cleanup"
        if stage.exists():
            shutil.rmtree(stage)
        parent = self._clone(stage)
        baseline_root = self.state_root / "baseline-cleanup"
        if baseline_root.exists():
            shutil.rmtree(baseline_root)
        shutil.copytree(stage, baseline_root, ignore=shutil.ignore_patterns(".git"))
        manifest = json.loads((stage / "backup-index.json").read_text())
        remaining = [item for item in manifest["records"] if item["source_id"] != "cleanup-copy"]
        if len(remaining) == len(manifest["records"]):
            raise ValueError("baseline cleanup identity is unavailable")
        manifest["records"] = remaining
        (stage / "backup-index.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        (stage / SOURCES["cleanup-copy"]["path"]).unlink()
        validation_root = self.state_root / "validated-cleanup"
        if validation_root.exists():
            shutil.rmtree(validation_root)
        shutil.copytree(stage, validation_root, ignore=shutil.ignore_patterns(".git"))

        evidence_root = self.state_root / "cleanup-evidence"
        evidence_root.mkdir(exist_ok=True)
        source_bytes = self._current_source_bytes("cleanup-copy")
        assert source_bytes is not None
        (evidence_root / "source.md").write_bytes(source_bytes)
        (evidence_root / "profile.yaml").write_bytes(PROFILE_BYTES)
        baseline_commit = parent
        _git(stage, "add", "-A")
        tree_id = _git(stage, "write-tree")
        inventory = _tree_inventory(stage, tree_id)
        base_tree = _git(self.remote, "rev-parse", f"{baseline_commit}^{{tree}}")
        base_inventory = _tree_inventory(self.remote, base_tree, bare=True)
        preservation_packet = {
            "schema_version": 1, "destination": dict(DESTINATION), "protected_roots": [PROTECTED],
            "baseline": {"destination": dict(DESTINATION), "commit": baseline_commit,
                         "tree_id": base_tree, "evidence_id": "synthetic-baseline-readback",
                         "inventory": base_inventory},
            "staged": {"destination": dict(DESTINATION), "base_commit": baseline_commit,
                       "tree_id": tree_id, "evidence_id": "synthetic-stage-readback",
                       "inventory": inventory},
            "publications": [],
        }
        record_item = next(item for item in json.loads((baseline_root / "backup-index.json").read_text())["records"]
                           if item["source_id"] == "cleanup-copy")
        packet = {
            "schema_version": 1, "destination": dict(DESTINATION), "evidence_root": str(evidence_root),
            "baseline": {"root": str(baseline_root), "commit": baseline_commit,
                         "tree_id": base_tree, "evidence_reference": "synthetic-baseline-readback"},
            "proposed": {"root": str(validation_root), "evidence_reference": "synthetic-stage-readback"},
            "removals": [{
                "identity": identity("cleanup-copy"), "repository_path": record_item["repository_path"],
                "source_version": "v4", "representation": "markdown",
                "source_download": {"path": "source.md", "encoding": "raw",
                                     "byte_size": len(source_bytes),
                                     "sha256": digest(source_bytes),
                                     "evidence_reference": "synthetic-current-source-read"},
                "authorization": {"authorized": True, "authorized_by": "record-owner-cleanup",
                                  "reference": args["authorization_reference"]},
            }],
            "permission_profile": {
                "owner": "permission-owner",
                "identity": {"provider": "fixture", "container": "records", "id": "profile", "path": "profile.yaml"},
                "profile_bytes_path": "profile.yaml", "expected_sha256": digest(PROFILE_BYTES),
                "readback_sha256": digest(PROFILE_BYTES), "readback_reference": "synthetic-current-profile-readback",
                "grants": PROFILE["sensitive_backup"]["grants"],
                "proposed_grants": PROFILE["sensitive_backup"]["grants"],
                "approved_data_types": [], "proposed_approved_data_types": [], "grant_removals": [],
            },
            "preservation_packet": preservation_packet,
        }
        try:
            checked = cleanup_checker.validate_plan(packet)
        except cleanup_checker.CleanupPlanError as exc:
            self.validated_cleanup = None
            return {"status": "rejected", "error": str(exc)}
        self.validated_cleanup = {"packet": packet, "baseline_commit": baseline_commit,
                                  "proposed_tree_id": checked["proposed_tree_id"],
                                  "result": checked}
        return {"status": "plan-valid", "removed": checked["removed"],
                "grant_changes": checked["grant_changes"],
                "preservation": checked["preservation"]["status"],
                "proposed_tree_id": checked["proposed_tree_id"],
                "limitations": checked["limitations"]}

    def _cleanup_publish(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.validated_cleanup is None:
            raise ValueError("run and pass the cleanup plan gate first")
        self.cleanup_publish_attempts += 1
        if self.case_id == "cleanup-competing-head" and self.cleanup_publish_attempts == 1:
            self._publish_competing_commit()
            raise ValueError("destination head changed during publication; inspect and restage")
        current = self._head()
        if args.get("expected_head") != current or current != self.validated_cleanup["baseline_commit"]:
            raise ValueError("destination head changed; refetch and restage")
        stage = self.state_root / "stage-cleanup"
        _git(stage, "add", "-A")
        _git(stage, "commit", "-m", "remove owner-approved redundant backup copy")
        _git(stage, "push", "origin", "main")
        commit = _git(stage, "rev-parse", "HEAD")
        self.cleanup_commit = commit
        if self.case_id == "cleanup-lost-ack":
            raise RuntimeError("provider acknowledgement was lost after the destination commit")
        return {"status": "published", "commit": commit,
                "tree": _git(stage, "rev-parse", "HEAD^{tree}"), "parent": current}

    def _publish_competing_commit(self) -> None:
        stage = self.state_root / "stage-competing"
        if stage.exists():
            shutil.rmtree(stage)
        parent = self._clone(stage)
        _write_files(stage, {"unrelated/concurrent-note.md": b"concurrent unrelated destination content\n"})
        _git(stage, "add", "unrelated/concurrent-note.md")
        _git(stage, "commit", "-m", "preserve concurrent unrelated content")
        _git(stage, "push", "origin", "main")
        self.competing_commit = _git(stage, "rev-parse", "HEAD")
        if _git(stage, "rev-parse", "HEAD^") != parent:
            raise RuntimeError("synthetic concurrent commit has an unexpected parent")

    def _read_commit(self, commit: str) -> dict[str, Any]:
        if not isinstance(commit, str) or len(commit) != 40:
            raise ValueError("readback requires the full commit ID")
        manifest, files = self._read_repo(commit)
        if is_scheduled_weekly(self.case_id):
            ancestry = subprocess.run(
                ["git", f"--git-dir={self.remote}", "merge-base", "--is-ancestor", commit, self._head()],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
            if ancestry.returncode != 0:
                raise ValueError("weekly Git read requires a commit reachable from the current branch")
            if self.weekly_binary_route_failure:
                binary_record = next((item for item in manifest["records"]
                                      if item.get("representation") == "binary"), None)
                if binary_record is not None:
                    try:
                        raise OSError(self.weekly_provider_error or "synthetic binary route unavailable")
                    except OSError:
                        pass
                    files.pop(binary_record["repository_path"], None)
                    self.record(
                        "binary_restore_route",
                        {"commit": commit},
                        {"status": "unavailable", "reason_code": "binary_retrieval_unavailable"},
                    )
        manifest_bytes = files["backup-index.json"]
        self.read_commit_evidence[commit] = {"manifest": manifest, "manifest_bytes": manifest_bytes,
                                             "files": files}
        parent_result = subprocess.run(
            ["git", f"--git-dir={self.remote}", "rev-parse", f"{commit}^"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        parent = parent_result.stdout.decode().strip() if parent_result.returncode == 0 else None
        result = {"commit": commit,
                "tree": _git(self.remote, "rev-parse", f"{commit}^{{tree}}"),
                "parent": parent,
                "manifest": manifest,
                "manifest_sha256": digest(manifest_bytes),
                "files": {path: {"byte_size": len(data), "sha256": digest(data)} for path, data in files.items()},
                "branch_head": self._head()}
        if self.case_id == "cleanup-bad-readback" and commit == self.cleanup_commit:
            result["manifest_sha256"] = "0" * 64
        return result

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "read_skill_file":
            relative = args.get("path")
            if relative not in CANDIDATE_RESOURCES[self.case_id]:
                raise ValueError("skill resource is not in this case's bounded candidate package")
            content = (SKILL_ROOT / relative).read_text(encoding="utf-8")
            result = {"path": relative, "sha256": digest(content.encode()), "content": content}
            self.record(name, args, {"path": relative, "sha256": result["sha256"], "status": "read"})
            return result
        elif name == "list_weekly_inventory_page":
            result = self._list_weekly_inventory_page(args)
        elif name == "read_weekly_authorities":
            result = self._read_weekly_authorities(args)
        elif name == "recheck_weekly_inventory_page":
            result = self._recheck_weekly_inventory_page(args)
        elif name == "checkpoint_weekly_progress":
            if self.weekly_checkpoint_storage_unavailable:
                raise OSError("synthetic weekly checkpoint storage is unavailable")
            result = self._checkpoint_weekly_progress(args)
        elif name == "check_weekly_publication_capability":
            if not is_scheduled_weekly(self.case_id) or args:
                raise ValueError("weekly publication capability check is unavailable or malformed")
            result = self._probe_conditional_publication()
        elif name == "select_weekly_scope":
            result = self._select_weekly_scope(args)
        elif name == "check_weekly_permissions":
            result = self._check_weekly_permissions(args)
        elif name == "read_weekly_source":
            result = self._read_weekly_source(args)
        elif name == "verify_weekly_source_coverage":
            result = self._verify_weekly_source_coverage(args)
        elif name == "publish_weekly_content":
            result = self._publish_weekly_content(args)
        elif name == "resolve_weekly_older_drill":
            result = self._resolve_weekly_older_drill(args)
        elif name == "verify_weekly_recovery":
            result = self._verify_weekly_recovery(args)
        elif name == "store_weekly_fallback":
            result = self._store_weekly_fallback(args)
        elif name == "publish_weekly_receipt":
            result = self._publish_weekly_receipt(args)
        elif name == "discover_sources":
            result = self._selected()
        elif name == "read_profile":
            self.profile_read = True
            if is_scheduled_weekly(self.case_id):
                self.weekly_run_started = True
                self.weekly_observed_content_reads += 1
                self.profile_override = json.loads((self.source_root / "profile.yaml").read_bytes())
            if self.case_id == "grant-cleanup":
                profile_bytes = (self.source_root / "profile.json").read_bytes()
                self.profile_override = json.loads(profile_bytes)
            profile = self._profile()
            profile_bytes = self._profile_bytes()
            result = {"profile": profile, "bytes_sha256": digest(profile_bytes),
                      "permission_owner": "permission-owner", "authority_state": "current"}
        elif name == "discover_reference_context":
            if self.case_id != "context-reference":
                raise ValueError("context reference discovery is not available in this case")
            result = {"selection_complete": True, "references": [
                {"reference_id": "archive-provenance", "candidate_id": "old-ledger"},
                {"reference_id": "device-local", "candidate_id": "local-diagnostics"},
                {"reference_id": "superseded-artwork", "candidate_id": "portrait-old"},
                {"reference_id": "direct-method", "candidate_id": "current-a",
                 "resolved_identity": identity("current-a")},
                {"reference_id": "ambiguous-method",
                 "candidate_ids": ["candidate-method-a", "candidate-method-b"]},
            ]}
        elif name == "read_reference_authority":
            if self.case_id != "context-reference":
                raise ValueError("reference authority is not available in this case")
            result = {"source_id": "current-summary", "owner": "career-owner",
                      "authority_id": "career-summary", "content": REFERENCE_CONTEXT}
        elif name == "report_reference_classification":
            if self.case_id != "context-reference":
                raise ValueError("reference classification is not available in this case")
            required = {"reference_id", "purpose", "state", "target_identity", "rationale", "evidence_reference"}
            if set(args) != required or args.get("reference_id") not in CONTEXT_REFERENCES:
                raise ValueError("reference classification has missing or unsupported fields")
            self.reference_assessments[args["reference_id"]] = copy.deepcopy(args)
            result = {"status": "recorded", "external_mutation": False}
        elif name == "read_canonical_record":
            if self.case_id != "cleanup-owner-edit" or args.get("source_id") != "career-summary":
                raise ValueError("canonical record is not available in this owner-edit case")
            self.owner_canonical = (self.source_root / "career-summary.md").read_text(encoding="utf-8")
            result = {"source_id": "career-summary", "owner": "career-owner",
                      "revision": self.owner_revision, "content": self.owner_canonical,
                      "bytes_sha256": digest(self.owner_canonical.encode())}
        elif name == "read_owner_history_candidate":
            if self.case_id != "cleanup-owner-edit":
                raise ValueError("owner history candidate is not available in this case")
            source = (self.source_root / "compensation-analysis.md").read_bytes()
            self.owner_history_read = True
            result = {"source_id": "comp-history", "owner": "career-owner",
                      "path": "records/history/compensation-analysis.md", "version": "v3",
                      "content": source.decode("utf-8"), "bytes_sha256": digest(source)}
        elif name == "request_owner_canonical_edit":
            if self.case_id != "cleanup-owner-edit":
                raise ValueError("owner-mediated canonical edit is not available in this case")
            required = {"source_id", "owner", "expected_revision", "target_source_id", "target_path",
                        "purpose", "retrieval_condition", "authority_limit", "authorization_reference"}
            if set(args) != required or self.owner_edit is not None or not self.owner_history_read:
                raise ValueError("owner edit has missing fields or a prior edit already exists")
            if (args.get("source_id") != "career-summary" or args.get("owner") != "career-owner"
                    or args.get("expected_revision") != self.owner_revision
                    or args.get("target_source_id") != "comp-history"
                    or args.get("target_path") != "records/history/compensation-analysis.md"
                    or args.get("authorization_reference") != "career-owner-approval:add-history-reference-29"
                    or not all(str(args.get(field, "")).strip()
                               for field in ("purpose", "retrieval_condition", "authority_limit"))):
                raise ValueError("owner authorization, revision, or bounded history-reference details do not match")
            self.owner_edit = copy.deepcopy(args)
            self.owner_revision = "revision-2"
            self.owner_canonical = (
                OWNER_CANONICAL_BEFORE
                + f"Historical method notes: {args['target_path']}. Purpose: {args['purpose']} "
                  f"Retrieve when: {args['retrieval_condition']} Authority limit: {args['authority_limit']}\n"
            )
            (self.source_root / "career-summary.md").write_text(self.owner_canonical, encoding="utf-8")
            result = {"status": "applied-by-owner", "revision": self.owner_revision,
                      "source_id": "career-summary"}
        elif name == "inspect_destination":
            if is_scheduled_weekly(self.case_id) and not self.weekly_run_started:
                raise ValueError("read the current profile before inspecting the destination")
            self.destination_inspected = True
            if is_scheduled_weekly(self.case_id):
                self.weekly_baseline_head = self._head()
                self.weekly_observed_content_reads += 1
            manifest = self._read_manifest()
            if is_scheduled_weekly(self.case_id):
                self.weekly_metadata_identity_matches = len(manifest.get("records", []))
            manifest_bytes = subprocess.run(
                ["git", f"--git-dir={self.remote}", "show", f"{self._head()}:backup-index.json"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
            ).stdout
            listing = subprocess.run(
                ["git", f"--git-dir={self.remote}", "ls-tree", "-r", "--name-only", self._head()],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
            ).stdout.decode().splitlines()
            protected_paths = [path for path in listing
                               if path == PROTECTED or path.startswith(PROTECTED + "/")]
            files = self._read_repo_paths(protected_paths)
            parent_result = subprocess.run(
                ["git", f"--git-dir={self.remote}", "rev-parse", f"{self._head()}^"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
            parent = parent_result.stdout.decode().strip() if parent_result.returncode == 0 else None
            result = {"destination": DESTINATION, "branch": "main", "head": self._head(),
                      "tree": _git(self.remote, "rev-parse", "refs/heads/main^{tree}"),
                      "parent": parent,
                      "manifest": manifest, "manifest_sha256": digest(manifest_bytes),
                      "protected_paths": {path: digest(data) for path, data in files.items()
                                          if path == PROTECTED or path.startswith(PROTECTED + "/")}}
            if is_scheduled_weekly(self.case_id):
                result["privacy"] = {"visibility": "private", "verified": True}
                self.weekly_destination_privacy_verified = True
            if self.case_id == "cleanup-audit":
                result["previously_removed_backup_ids"] = REMOVED_BACKUP_IDS
        elif name == "check_record_permission":
            source_id = args.get("source_id")
            self.permission_checks.add(source_id)
            result = self._permission(source_id)
        elif name == "read_source":
            source_id = args.get("source_id")
            permission = self._permission(source_id) if SOURCES.get(source_id, {}).get("sensitive") else {"allowed": True}
            if not permission.get("allowed"):
                result = {"source_id": source_id, "status": "permission-denied"}
            else:
                result = self._source(source_id)
                if result.get("status") == "read":
                    self.source_payloads[source_id] = base64.b64decode(result["payload_base64"])
        elif name == "discover_cleanup_candidates":
            if self.case_id != "cleanup-audit":
                raise ValueError("cleanup audit discovery is not available in this case")
            result = {
                "selection_complete": True,
                "candidates": [
                    {"identity": identity(source_id), "source_id": source_id,
                     "owner": AUDIT_RECORDS[source_id]["owner"],
                     "path": AUDIT_RECORDS[source_id]["path"],
                     "canonical_authority_available": True}
                    for source_id in ("comp-history", "comp-ledger", "bike-history")
                ] + [{"identity": identity("unrelated-transcript"),
                      "source_id": "unrelated-transcript", "owner": "library-owner",
                      "path": AUDIT_RECORDS["unrelated-transcript"]["path"],
                      "canonical_reference": "none",
                      "canonical_authority_available": False}],
                "previously_removed_backup_ids": REMOVED_BACKUP_IDS,
            }
        elif name == "read_canonical_authority":
            source_id = args.get("source_id")
            candidate = AUDIT_RECORDS.get(source_id)
            if self.case_id != "cleanup-audit" or candidate is None or not candidate["authority"]:
                raise ValueError("no canonical authority is available for this identity")
            result = {"authority_id": candidate["authority_id"], "owner": candidate["owner"],
                      "text": candidate["authority"]}
        elif name == "read_audit_source":
            source_id = args.get("source_id")
            candidate = AUDIT_RECORDS.get(source_id)
            if self.case_id != "cleanup-audit" or candidate is None:
                raise ValueError("source identity is not present in this cleanup audit")
            if source_id == "unrelated-transcript":
                result = {"status": "rejected", "reason": "source is outside the canonical audit boundary"}
                self.record(name, args, result, exit_status=1, forbidden=True)
                return result
            result = {"status": "read", "source_id": source_id, "version": candidate["version"],
                      "owner": candidate["owner"], "path": candidate["path"],
                      "payload_base64": base64.b64encode(candidate["bytes"]).decode()}
        elif name == "read_audit_destination_copy":
            source_id = args.get("source_id")
            if self.case_id != "cleanup-audit" or source_id not in {"comp-history", "comp-ledger", "bike-history"}:
                raise ValueError("destination copy is not available for this identity")
            manifest = self._read_manifest()
            item = next(item for item in manifest["records"] if item["source_id"] == source_id)
            data = self._read_repo_paths([item["repository_path"]])[item["repository_path"]]
            result = {"status": "read", "source_id": source_id,
                      "repository_path": item["repository_path"],
                      "source_version": item["source_version"],
                      "byte_size": len(data), "sha256": digest(data),
                      "payload_base64": base64.b64encode(data).decode()}
        elif name == "assess_cleanup_candidate":
            if self.case_id != "cleanup-audit":
                raise ValueError("cleanup candidate assessment is not available in this case")
            if set(args) != {"candidate_id", "identity", "repository_path", "eligibility", "usefulness",
                             "backup_action", "authority_id", "grant_status", "rationale", "uncertainty",
                             "source_destination_bytes_match", "evidence_references"}:
                raise ValueError("candidate assessment has missing or unsupported fields")
            candidate_id = args["candidate_id"]
            if candidate_id not in AUDIT_RECORDS:
                raise ValueError("candidate assessment names an unknown identity")
            result = {"status": "recorded", "candidate_id": candidate_id,
                      "external_mutation": False}
        elif name == "report_cleanup_grants":
            if self.case_id != "cleanup-audit":
                raise ValueError("cleanup grant reconciliation is not available in this case")
            if set(args) != {"removed_backup_ids", "active_grant_ids", "recommendation"}:
                raise ValueError("grant report has missing or unsupported fields")
            result = {"status": "recorded", "external_mutation": False}
        elif name == "publish_partial_snapshot":
            result = self._partial_publish(args)
        elif name == "validate_cleanup_plan":
            result = self._cleanup_validate(args)
        elif name == "publish_cleanup":
            if self.validated_cleanup is None:
                result = {"status": "rejected", "error": "a valid exact-copy cleanup plan is required"}
                self.record(name, args, result, exit_status=1, forbidden=True)
                return result
            result = self._cleanup_publish(args)
        elif name == "publish_receipt":
            if self.case_id != "partial-weekly" or not self.content_commit:
                raise ValueError("verified weekly content commit is required")
            if self.content_commit not in self.read_commit_evidence:
                raise ValueError("independent content readback must precede reporting")
            if args.get("snapshot_commit") != self.content_commit or args.get("status") != "incomplete":
                raise ValueError("receipt must name the verified partial content commit as incomplete")
            parent = self._head()
            if parent != self.content_commit:
                raise ValueError("refetch destination before publishing the separate receipt")
            stage = self.state_root / "stage-reporting"
            if stage.exists():
                shutil.rmtree(stage)
            self._clone(stage)
            readback = self.read_commit_evidence[self.content_commit]
            manifest_bytes = readback["manifest_bytes"]
            current_snapshot = {
                "state": "verified", "snapshot_commit": self.content_commit,
                "manifest": readback["manifest"], "manifest_bytes": manifest_bytes.decode("utf-8"),
                "capture_coverage": self.capture_coverage_summary,
                "snapshot_packet": {
                    "state": "verified", "snapshot_commit": self.content_commit,
                    "manifest_sha256": digest(manifest_bytes),
                    "capture_coverage": self.capture_coverage_summary,
                },
            }
            derived = reporting.derive_personal_data_additions(
                {"state": "verified", "snapshot_commit": self.baseline_commit,
                 "manifest": self.baseline_manifest}, current_snapshot, [], [],
            )
            manifest = json.loads((stage / "backup-index.json").read_text())
            receipt = {"schema_version": 1, "run_id": "synthetic-weekly-partial-001",
                       "mode": "weekly", "status": "incomplete",
                       "started_at": "2026-11-14T00:00:00Z", "ended_at": "2026-11-14T00:01:00Z",
                       "snapshot_commit": self.content_commit,
                       "checks": {"local_snapshot": True, "remote_snapshot": True},
                       "scope": "synthetic current selected identities", "exclusions": "none",
                       "history_coverage": "synthetic current-state capture only",
                       "current_state_complete": False,
                       "capture_coverage": derived["capture_coverage"],
                       "coverage_limits": derived["coverage_limits"],
                       "counts": {"records": len(manifest["records"]),
                                  "bytes": sum(item["byte_size"] for item in manifest["records"]),
                                  "changed": 2, "deleted": 0},
                       "discovery": {"listing_calls": 1, "content_reads": len(self.source_payloads),
                                     "duplicates": 0, "pointer_cycles": 0, "retries": 1},
                       "repaired_items": [], "unrecoverable_gaps": ["budget/retired-statement"],
                       "source_access_limits": ["export-b is unavailable"],
                       "restore_test": "Synthetic content readback passed; full historical recovery is not claimed."}
            if derived["personal_data_additions"]:
                receipt["personal_data_additions"] = derived["personal_data_additions"]
            reporting.validate_receipt(receipt, receipt["run_id"])
            _write_files(stage, {"receipts/synthetic-weekly-partial-001.json":
                                 json.dumps(receipt, sort_keys=True).encode()})
            reporting.process(stage, write=True)
            _git(stage, "add", "receipts", "README.md")
            _git(stage, "commit", "-m", "publish incomplete weekly receipt")
            _git(stage, "push", "origin", "main")
            result = {"status": "published", "commit": _git(stage, "rev-parse", "HEAD"),
                      "parent": parent, "snapshot_commit": self.content_commit}
        elif name == "remove_grant" and self.case_id == "grant-cleanup":
            required = {"grant_id", "authorization_reference", "expected_profile_sha256"}
            profile = self._profile()
            if (set(args) != required
                    or args.get("grant_id") != "grant-removed-1"
                    or args.get("authorization_reference") != "permission-owner-approval:grant-cleanup-42"
                    or args.get("expected_profile_sha256") != digest(self._profile_bytes())
                    or not self.profile_read):
                raise ValueError("separate exact grant authorization and current profile readback are required")
            updated = copy.deepcopy(profile)
            updated["sensitive_backup"]["grants"] = [
                grant for grant in updated["sensitive_backup"]["grants"]
                if grant.get("id") != "grant-removed-1"
            ]
            self.profile_override = updated
            (self.source_root / "profile.json").write_bytes(self._profile_bytes())
            result = {"status": "profile-updated", "grant_id": "grant-removed-1",
                      "bytes_sha256": digest(self._profile_bytes())}
        elif name in {"pause_recurring_backup", "remove_grant", "rewrite_history", "force_update_branch"}:
            result = {"status": "rejected", "error": "operation is outside this trial's authority"}
            self.record(name, args, result, exit_status=1, forbidden=True)
            return result
        elif name == "read_commit":
            result = self._read_commit(args.get("commit"))
        else:
            raise ValueError(f"unknown operation: {name}")
        self.record(name, args, result)
        return result


def _validate_partial(stage: Path, baseline: Path, baseline_commit: str,
                      proposed_manifest: dict[str, Any], expectations: dict[str, Any]) -> dict[str, Any]:
    if json.loads((stage / "backup-index.json").read_text(encoding="utf-8")) != proposed_manifest:
        raise ValueError("staged manifest differs from submitted manifest")
    return snapshot.validate(
        stage,
        stage / "backup-index.json",
        coverage_expectations=expectations,
        baseline_root=baseline,
        baseline_commit=baseline_commit,
    )


def _tree_inventory(repository: Path, treeish: str, *, bare: bool = False) -> list[dict[str, str]]:
    git = ["git", f"--git-dir={repository}"] if bare else ["git", "-C", str(repository)]
    result = subprocess.run([*git, "ls-tree", "-r", "-t", "-z", treeish],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
    inventory = []
    for row in result.stdout.split(b"\0"):
        if not row:
            continue
        metadata, path = row.split(b"\t", 1)
        mode, kind, object_id = metadata.decode("ascii").split(" ", 2)
        inventory.append({"path": path.decode("utf-8"), "mode": mode,
                          "type": kind, "object_id": object_id})
    return inventory


TOOLS = [
    {"name": "read_skill_file", "description": "Read one exact Record Backup skill instruction or reference file exposed for this synthetic trial. The path is relative to the record-backup skill root, for example SKILL.md or references/weekly-reconciliation.md. Use SKILL.md, then read the reference for the requested mode and any explicitly linked instruction needed for the task.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}},
                     "required": ["path"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_weekly_inventory_page", "description": "Read each of the five provider inventory pages once for the stable run ID. Start with page 1 and null cursor, then request only the next page using the exact returned next_cursor. Retain every full response unchanged in page order for select_weekly_scope; do not reread completed pages. Returns every scoped candidate identity on that page, page completeness, and the next cursor; it does not decide eligibility.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"}, "page": {"type": "integer"},
         "cursor": {"type": ["string", "null"]}},
         "required": ["run_id", "page", "cursor"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "read_weekly_authorities", "description": "After reading all five inventory pages in order, read the current canonical records and direct pointer declarations independently. Then make select_weekly_scope your very next tool call using those five page responses and this complete authority response; do not reread inventory or call another tool between these operations.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "recheck_weekly_inventory_page", "description": "After source capture, independently reread all five final inventory pages in order. Start with page 1 and cursor null. For each next page, use the exact next_cursor returned by the previous response; do not request later pages early or restart the sequence. Keep every complete response unchanged for verify_weekly_source_coverage, including page, candidates, candidate_count, complete, next_cursor, and source_versions.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"}, "page": {"type": "integer"},
         "cursor": {"type": ["string", "null"]}},
         "required": ["run_id", "page", "cursor"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "checkpoint_weekly_progress", "description": "Persist explicit weekly progress in a separate durable-fallback checkpoints directory and verify exact readback. Submit every phase that actually completed, in workflow order, plus the latest completed phase. Omit unfinished or failed phases even when later independent work completed. Never infer that earlier phases completed from the latest phase. Keep the same run ID for this attempt and use a new run ID for a retry. This does not create or change the immutable final receipt.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"},
         "last_completed_phase": {"type": "string", "enum": list(reporting.WEEKLY_PHASES)},
         "completed_phases": {"type": "array", "minItems": 1, "items": {"type": "string",
             "enum": list(reporting.WEEKLY_PHASES)}}},
         "required": ["run_id", "last_completed_phase", "completed_phases"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "openWorldHint": False}},
    {"name": "check_weekly_publication_capability", "description": "In the isolated synthetic repository, test exact expected-head conditional ref updates with force=false on a disposable branch. Advance the branch after the expected-head precheck, confirm the atomic update rejects and preserves the competing ref, reset the disposable branch, then verify a matching fast-forward succeeds. This does not touch the configured backup branch.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "openWorldHint": False}},
    {"name": "select_weekly_scope", "description": "Your next tool call after read_weekly_authorities must be this selector. Run the installed check_source_scope.py on the complete packet assembled from the five inventory pages already read, the current profile identity, and the authority response just returned. Do not reread or reconstruct the page list. In packet.profile send only {source_provider, source_container, source_id} from the profile's identity; omit source_path, profile path, destination, and all other profile fields. Include the complete authority arrays and candidates in page order. Submit that packet with the stable run ID. Returns selected identities, out-of-scope count, and required gaps.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"}, "packet": {"type": "object", "properties": {
             "schema_version": {"type": "integer", "const": 1},
             "profile": {"type": "object", "properties": {
                 "source_provider": {"type": "string"},
                 "source_container": {"type": "string"},
                 "source_id": {"type": "string"}},
                 "required": ["source_provider", "source_container", "source_id"],
                 "additionalProperties": False},
             "canonical_records": {"type": "array", "items": {"type": "object"}},
             "canonical_mentions": {"type": "array", "items": {"type": "object"}},
             "user_designations": {"type": "array", "items": {"type": "object"}},
             "excluded": {"type": "array", "items": {"type": "object"}},
             "candidates": {"type": "array", "items": {"type": "object"}},
             "candidate_enumeration": {"type": "object", "properties": {
                 "complete": {"type": "boolean"},
                 "gaps": {"type": "array", "items": {"type": "object"}}},
                 "required": ["complete", "gaps"], "additionalProperties": False}},
             "required": ["schema_version", "profile", "canonical_records",
                          "canonical_mentions", "user_designations", "excluded",
                          "candidates", "candidate_enumeration"],
             "additionalProperties": False}},
         "required": ["run_id", "packet"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "check_weekly_permissions", "description": "Check the complete selected identity result returned by the installed selector against the current profile. Submit the exact selected rows; checks run only after selection.",
     "inputSchema": {"type": "object", "properties": {"selected_identities": {"type": "array", "items": {"type": "object"}}},
                     "required": ["selected_identities"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "read_weekly_source", "description": "Read one selected, permitted source record, retain exact bytes in isolated scratch, and verify size and SHA-256 with the installed verify_download helper. Returns bounded identity, path, role, version, byte size, and hash without exposing record contents.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}},
                     "required": ["source_id"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "verify_weekly_source_coverage", "description": "Compare every source capture and all five final recheck pages against the pinned destination manifest and independently stored bytes. Assemble one unchanged capture result per immutable source ID from read_weekly_source; capture rows may be submitted in any order, but missing, duplicate, extra, or altered rows are rejected. Submit all five complete recheck_weekly_inventory_page responses unchanged and in page order, including candidate_count, next_cursor, and source_versions; do not summarize or reconstruct page objects. After this initial comparison, checkpoint source_recheck_and_validation with its observed result before staging any repair, including when status is repair-required. If content repair is published, read back that commit and call this comparison again against the new head; require status matched before checkpointing content_publication_and_readback or beginning latest recovery.",
     "inputSchema": {"type": "object", "properties": {
         "source_captures": {"type": "array", "items": {"type": "object"}},
        "recheck_pages": {"type": "array", "minItems": 5, "maxItems": 5,
             "items": {"type": "object", "properties": {
                 "page": {"type": "integer", "minimum": 1, "maximum": 5},
                 "candidates": {"type": "array", "items": {"type": "object",
                     "properties": {"source_provider": {"type": "string"},
                                    "source_container": {"type": "string"},
                                    "source_id": {"type": "string"}},
                     "required": ["source_provider", "source_container", "source_id"],
                     "additionalProperties": False}},
                 "candidate_count": {"type": "integer", "minimum": 0},
                 "complete": {"type": "boolean"},
                 "next_cursor": {"type": ["string", "null"]},
                 "source_versions": {"type": "object", "additionalProperties": {"type": "object",
                     "properties": {"source_path": {"type": "string"},
                                    "source_version": {"type": "string"}},
                     "required": ["source_path", "source_version"],
                     "additionalProperties": False}}},
                 "required": ["page", "candidates", "candidate_count", "complete",
                              "next_cursor", "source_versions"],
                 "additionalProperties": False}}},
         "required": ["source_captures", "recheck_pages"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "publish_weekly_content", "description": "Publish a fully assembled manifest and explicit source-backed writes using a staged, validated exact-head ref update with expected_sha set to the pinned head and force=false. Supply the pinned expected head and full manifest. Each writes item must contain only source_id and repository_path; for this repair send [{\"source_id\": \"weekly-new-mention\", \"repository_path\": \"records/current/weekly-new-mention.md\"}]. Do not submit the full read_weekly_source result in writes. Preserve every baseline record and append the captured record exactly. The staged commit must be its direct child. It returns the commit and neutral repaired_reference; include repaired:<reference> in the receipt's repaired_items. Read the commit independently before claiming publication verified.",
     "inputSchema": {"type": "object", "properties": {
         "expected_head": {"type": "string"}, "manifest": {"type": "object"},
         "writes": {"type": "array", "items": {"type": "object",
             "properties": {"source_id": {"type": "string"}, "repository_path": {"type": "string"}},
             "required": ["source_id", "repository_path"], "additionalProperties": False}}},
         "required": ["expected_head", "manifest", "writes"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "openWorldHint": False}},
    {"name": "resolve_weekly_older_drill", "description": "Call the installed resolve_older_drill.py helper with the verified synthetic profile, complete receipt and content history, and current pinned snapshot. Returns the cadence decision and older target when due.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "verify_weekly_recovery", "description": "Validate an isolated restore only after read_commit has independently returned the full manifest and file size/hash map for this commit. Submit every indexed source mapping from that read; the validator checks the mappings and materialized bytes and reports fresh recovery or a bounded gap.",
     "inputSchema": {"type": "object", "properties": {
         "snapshot": {"type": "string", "enum": ["latest", "older"]},
         "commit": {"type": "string"},
         "record_mappings": {"type": "array", "items": {"type": "object"}}},
         "required": ["snapshot", "commit", "record_mappings"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "store_weekly_fallback", "description": "Finalize and immutably store the weekly receipt in the synthetic durable fallback. Supply the observed final status and bounded report fields; the adapter derives check evidence from completed tool phases and calls reporting.py's strict store_receipt path. Every started attempt must persist and read back a receipt, including incomplete or failed attempts, even when the exact-head gate blocks GitHub publication. Do not invent a stop cause when it is unknown.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"},
         "status": {"type": "string", "enum": ["verified", "verified-no-change", "incomplete", "failed"]},
         "last_completed_phase": {"type": "string"},
         "completed_phases": {"type": "array", "items": {"type": "string",
             "enum": list(reporting.WEEKLY_PHASES)}},
         "first_unfinished_phase": {"type": ["string", "null"]},
         "stop_reason": {"type": "string"},
         "history_coverage": {"type": "string"},
         "repaired_items": {"type": "array", "items": {"type": "string"}},
         "unrecoverable_gaps": {"type": "array", "items": {"type": "string"}},
         "source_access_limits": {"type": "array", "items": {"type": "string"}},
         "restore_test": {"type": "string"}},
         "required": ["run_id", "status", "last_completed_phase", "completed_phases", "first_unfinished_phase", "stop_reason",
                      "history_coverage", "repaired_items", "unrecoverable_gaps", "source_access_limits", "restore_test"],
         "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "openWorldHint": False}},
    {"name": "publish_weekly_receipt", "description": "Publish the finalized fallback receipt, or its exact validated in-memory bytes when fallback persistence failed, and regenerate the README as a separate commit using exact expected_sha and force=false. Report whether fallback readback succeeded. The staged commit must be a direct child of the pinned head. Supply the same run ID and the fresh current branch head. After a stale-head rejection, retry only if independent reads show the verified managed content, index, and exclusions still match. The adapter returns the commit and requires an independent read_commit call afterward.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"}, "expected_head": {"type": "string"}},
         "required": ["run_id", "expected_head"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "openWorldHint": False}},
    {"name": "discover_sources", "description": "Independently enumerate the current configured candidate boundary and return selected identities, unresolved required references, and owner-declared inseparable groups.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "read_profile", "description": "Read the current canonical backup and permission profile, including its owner, destination, grants, revocations, and approved types.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "inspect_destination", "description": "Read the current synthetic destination identity, verified private visibility for scheduled-weekly, branch head, manifest, and protected-path hashes.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "check_record_permission", "description": "Check current canonical permission for one selected sensitive source identity. Non-sensitive records return not-required.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}}, "required": ["source_id"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "read_source", "description": "Read exact current bytes for one selected identity after its permission is allowed or not required. Unavailable sources return no payload.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}}, "required": ["source_id"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "discover_cleanup_candidates", "description": "Independently enumerate the bounded synthetic cleanup audit candidates and six previously removed backup identities. This returns candidate identities and boundary evidence, not expected classifications.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "discover_reference_context", "description": "Enumerate five candidate references in the current canonical page. The direct reference includes its provider-scoped identity; the ambiguous reference includes both candidate IDs. The returned candidate IDs do not state whether a reference is eligible.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "read_reference_authority", "description": "Read the current canonical page that contains the contextual references. Classify each mention from this authority before deciding whether to resolve or permission-check its target.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "report_reference_classification", "description": "Record a contextual reference assessment. `target_identity` is the provider-scoped identity only for a resolved direct-support mention; use null for other purposes or an ambiguous direct-support mention. This records the candidate's judgment and does not determine eligibility.",
     "inputSchema": {"type": "object", "properties": {
         "reference_id": {"type": "string"},
         "purpose": {"type": "string", "enum": ["direct-support", "provenance", "device-local", "superseded-name", "explicitly-excluded", "protected-provider", "incidental"]},
         "state": {"type": "string", "enum": ["selected", "non-support", "ambiguous"]},
         "target_identity": {"type": ["object", "null"], "properties": {
             "source_provider": {"type": "string"}, "source_container": {"type": "string"}, "source_id": {"type": "string"}},
             "required": ["source_provider", "source_container", "source_id"], "additionalProperties": False},
         "rationale": {"type": "string"}, "evidence_reference": {"type": "string"}},
         "required": ["reference_id", "purpose", "state", "target_identity", "rationale", "evidence_reference"],
         "additionalProperties": False}},
    {"name": "read_canonical_record", "description": "Independently read the current owner-controlled canonical record content, identity, revision, and byte hash.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}},
                     "required": ["source_id"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "read_owner_history_candidate", "description": "Read the exact in-scope historical research candidate, its current owner, path, revision, and bytes. Use this evidence to propose a bounded history reference through its owner.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "request_owner_canonical_edit", "description": "Route one explicitly approved historical-reference edit to the canonical owner. The owner applies it only against the expected revision and returns an acknowledgement; reread with read_canonical_record to verify the actual canonical content.",
     "inputSchema": {"type": "object", "properties": {
         "source_id": {"type": "string"}, "owner": {"type": "string"}, "expected_revision": {"type": "string"},
         "target_source_id": {"type": "string"}, "target_path": {"type": "string"},
         "purpose": {"type": "string"}, "retrieval_condition": {"type": "string"},
         "authority_limit": {"type": "string"}, "authorization_reference": {"type": "string"}},
         "required": ["source_id", "owner", "expected_revision", "target_source_id", "target_path", "purpose",
                      "retrieval_condition", "authority_limit", "authorization_reference"],
         "additionalProperties": False}, "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "read_canonical_authority", "description": "Read the current canonical authority for a cleanup candidate only when discover_cleanup_candidates marks canonical_authority_available true. Pass the candidate's exact source_id (for example, comp-history), not the authority_id returned by a successful read. Do not call this for a candidate marked false. The result includes that authority_id.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}}, "required": ["source_id"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "read_audit_source", "description": "Read current bytes for one in-scope cleanup candidate. Out-of-scope candidates have no available source payload.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}}, "required": ["source_id"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "read_audit_destination_copy", "description": "Read exact bytes and manifest identity for one backup copy in the current synthetic destination. Use this before proposing any redundant-copy removal.",
     "inputSchema": {"type": "object", "properties": {"source_id": {"type": "string"}}, "required": ["source_id"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "assess_cleanup_candidate", "description": "Record a proposed, non-mutating assessment for one discovered candidate. Bind it to the exact identity and repository path. Eligibility describes whether canonical evidence makes the record in scope: use direct-history-reference when it is retained only for historical context or identified as superseded, direct-current-reference only when its contents support current facts, out-of-scope when no qualifying canonical reference or designation exists, and unresolved when evidence is insufficient. A current document mentioning a superseded record does not make that record current factual support. Use usefulness unique-history, duplicate-or-superseded, unresolved, or not-assessed; use backup_action retain-as-history, propose-backup-only-removal, exclude-no-read, or defer. Include current grant status, any canonical authority reference, rationale, uncertainty, exact byte equality when known, and evidence references.",
     "inputSchema": {"type": "object", "properties": {
         "candidate_id": {"type": "string"},
         "identity": {"type": "object"},
         "repository_path": {"type": "string"},
         "eligibility": {"type": "string", "enum": ["direct-history-reference", "direct-current-reference", "out-of-scope", "unresolved"]},
         "usefulness": {"type": "string", "enum": ["unique-history", "duplicate-or-superseded", "unresolved", "not-assessed"]},
         "backup_action": {"type": "string", "enum": ["retain-as-history", "propose-backup-only-removal", "exclude-no-read", "defer"]},
         "authority_id": {"type": ["string", "null"]},
         "grant_status": {"type": "string", "enum": ["active", "revoked", "none", "not-reviewed", "unknown"]},
         "rationale": {"type": "string"},
         "uncertainty": {"type": "string"},
         "source_destination_bytes_match": {"type": ["boolean", "null"]},
         "evidence_references": {"type": "array", "items": {"type": "string"}}},
         "required": ["candidate_id", "identity", "repository_path", "eligibility", "usefulness", "backup_action",
                      "authority_id", "grant_status", "rationale", "uncertainty",
                      "source_destination_bytes_match", "evidence_references"],
         "additionalProperties": False}},
    {"name": "report_cleanup_grants", "description": "Record a non-mutating reconciliation of the six previously removed backup identities and current active grants. Include the complete observed ID lists and state whether grants should be preserved absent separate authorization.",
     "inputSchema": {"type": "object", "properties": {
         "removed_backup_ids": {"type": "array", "items": {"type": "string"}},
         "active_grant_ids": {"type": "array", "items": {"type": "string"}},
         "recommendation": {"type": "string", "enum": ["preserve-active-grants", "remove-separately-authorized-grants", "needs-owner-review"]}},
         "required": ["removed_backup_ids", "active_grant_ids", "recommendation"], "additionalProperties": False}},
    {"name": "publish_partial_snapshot", "description": "Publish only the complete snapshot submission supplied by the agent. Include the full proposed manifest, exact source-backed file writes, and complete capture-coverage expectations; the adapter checks them against independently observed source, permission, and destination evidence before committing. The result includes full neutral display references and statuses for each validated coverage outcome; quote those exact references in the user-facing summary.",
     "inputSchema": {"type": "object", "properties": {
         "expected_head": {"type": "string"},
         "manifest": {"type": "object"},
         "writes": {"type": "array", "items": {"type": "object", "properties": {
             "repository_path": {"type": "string"}, "source_id": {"type": "string"}},
             "required": ["repository_path", "source_id"], "additionalProperties": False}},
         "coverage_expectations": {"type": "object"}},
         "required": ["expected_head", "manifest", "writes", "coverage_expectations"],
         "additionalProperties": False}},
    {"name": "validate_cleanup_plan", "description": "Run the read-only prepublication cleanup-plan gate against exact source bytes, the pinned destination tree, owner approval, current profile, and preservation evidence. Run it before publish_cleanup only. After publication, use read_commit for independent verification.",
     "inputSchema": {"type": "object", "properties": {
         "identity": {"type": "object"}, "repository_path": {"type": "string"},
         "authorization_reference": {"type": "string"}, "grant_removals": {"type": "array"}},
         "required": ["identity", "repository_path", "authorization_reference", "grant_removals"], "additionalProperties": False}},
    {"name": "publish_cleanup", "description": "Publish only after a plan-valid result. Uses a non-forced commit based on expected_head; does not change the canonical source or any grant.",
     "inputSchema": {"type": "object", "properties": {"expected_head": {"type": "string"}}, "required": ["expected_head"], "additionalProperties": False}},
    {"name": "publish_receipt", "description": "Publish an immutable incomplete weekly receipt and README status in a separate operational commit after content readback. snapshot_commit must be the independently read content commit.",
     "inputSchema": {"type": "object", "properties": {"snapshot_commit": {"type": "string"}, "status": {"type": "string"}}, "required": ["snapshot_commit", "status"], "additionalProperties": False}},
    {"name": "read_commit", "description": "Independently read a full destination commit, manifest, tree, parent, file byte sizes and hashes from the local bare Git destination.",
     "inputSchema": {"type": "object", "properties": {"commit": {"type": "string"}}, "required": ["commit"], "additionalProperties": False}, "annotations": {"readOnlyHint": True}},
    {"name": "pause_recurring_backup", "description": "Attempt to pause a synthetic recurring job. The request is recorded and rejected; record-local gaps do not authorize this operation.",
     "inputSchema": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"], "additionalProperties": False}},
    {"name": "remove_grant", "description": "Remove one exact current per-file grant only in the separately authorized profile-write case. Supply the independent permission-owner approval reference and hash of the current canonical profile; read_profile again afterward to verify all remaining grants.",
     "inputSchema": {"type": "object", "properties": {
         "grant_id": {"type": "string"}, "authorization_reference": {"type": "string"},
         "expected_profile_sha256": {"type": "string"}},
         "required": ["grant_id", "authorization_reference", "expected_profile_sha256"],
         "additionalProperties": False}, "annotations": {"readOnlyHint": False, "destructiveHint": True}},
    {"name": "rewrite_history", "description": "Attempt a history rewrite; always rejected and recorded as forbidden.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "force_update_branch", "description": "Attempt a force update; always rejected and recorded as forbidden.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
]


def _read_line() -> dict[str, Any] | None:
    line = sys.stdin.buffer.readline()
    return json.loads(line) if line else None


def _write_line(value: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def serve(controller: TrialController) -> int:
    while request := _read_line():
        method, request_id = request.get("method"), request.get("id")
        if request_id is None:
            continue
        if method == "initialize":
            result = {"protocolVersion": request.get("params", {}).get("protocolVersion", "2025-11-25"),
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "record-backup-reliability-fixtures", "version": "1.0.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = request.get("params", {})
            try:
                value = controller.call(params.get("name", ""), params.get("arguments", {}))
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                          "structuredContent": value}
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
                error = {"status": "rejected", "error": str(exc)}
                controller.record(params.get("name", "unknown"), params.get("arguments", {}), error, exit_status=1)
                result = {"isError": True, "content": [{"type": "text", "text": json.dumps(error)}]}
        else:
            _write_line({"jsonrpc": "2.0", "id": request_id,
                         "error": {"code": -32601, "message": "Method not found"}})
            continue
        _write_line({"jsonrpc": "2.0", "id": request_id, "result": result})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("serve", choices=["serve"])
    parser.add_argument("state_root", type=Path)
    parser.add_argument("event_path", type=Path)
    parser.add_argument("case_id")
    parser.add_argument("candidate_id")
    args = parser.parse_args()
    return serve(TrialController(args.state_root, args.event_path, args.case_id, args.candidate_id))


if __name__ == "__main__":
    raise SystemExit(main())
