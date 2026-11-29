import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "record-backup" / "scripts" / "check_source_scope.py"


def load_scope_checker():
    spec = importlib.util.spec_from_file_location("check_source_scope", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scope = load_scope_checker()


PROFILE = {
    "source_provider": "Synthetic Library",
    "source_container": "synthetic-library",
    "source_id": "backup-profile",
}
INDEX = {
    "source_provider": "Synthetic Library",
    "source_container": "synthetic-library",
    "source_id": "remember-me-index",
}
TECHNOLOGY = {
    "source_provider": "Synthetic Library",
    "source_container": "synthetic-library",
    "source_id": "technology-tools",
}
SALARY = {
    "source_provider": "Synthetic Drive",
    "source_container": "career-folder",
    "source_id": "salary-record",
}
TRANSCRIPT = {
    "source_provider": "Synthetic Drive",
    "source_container": "general-folder",
    "source_id": "troubleshooting-transcript",
}
ATTACHMENT = {
    "source_provider": "Synthetic Drive",
    "source_container": "career-folder",
    "source_id": "compensation-scan",
}
ARCHIVE_ARTWORK = {
    "source_provider": "Synthetic Drive",
    "source_container": "archive-folder",
    "source_id": "historical-cover-art",
}
EXCLUDED_ARTIFACT = {
    "source_provider": "Synthetic Drive",
    "source_container": "career-folder",
    "source_id": "excluded-artifact",
}
PROTECTED_PROVIDER_FILE = {
    "source_provider": "Protected Provider",
    "source_container": "personal",
    "source_id": "protected-file",
}


def packet(*, candidates, canonical=None, mentions=None, designations=None, excluded=None,
           candidate_enumeration=None):
    if canonical is None:
        canonical = [
            {**INDEX, "owner": "remember-me", "evidence_reference": "verified-index"},
            {**TECHNOLOGY, "owner": "remember-me", "evidence_reference": "verified-index-topic"},
        ]
    result = {
        "schema_version": 1,
        "profile": PROFILE,
        "canonical_records": canonical,
        "canonical_mentions": mentions or [],
        "user_designations": designations or [],
        "excluded": excluded or [],
        "candidates": candidates,
    }
    result["candidate_enumeration"] = candidate_enumeration or {"complete": True, "gaps": []}
    return result


def identity_key(identity):
    return tuple(identity[name] for name in scope.IDENTITY)


def selected_map(result):
    return {
        identity_key(row["identity"]): {
            entry["kind"] for entry in row["inclusion_basis"]
        }
        for row in result["selected"]
    }


def test_same_folder_and_topic_neighbor_is_outside_scope():
    result = scope.select_sources(packet(
        candidates=[
            {**PROFILE, "source_path": "settings/backup-profile.yaml"},
            {**INDEX, "source_path": "remember-me/index"},
            {**TECHNOLOGY, "source_path": "General/technology-tools.md"},
            {**TRANSCRIPT, "source_path": "General/Xfinity-troubleshooting.md"},
        ],
    ))

    selected = selected_map(result)
    assert identity_key(PROFILE) in selected
    assert identity_key(INDEX) in selected
    assert identity_key(TECHNOLOGY) in selected
    assert identity_key(TRANSCRIPT) not in selected
    assert result["complete"]
    assert [row["identity"] for row in result["outside_scope"]] == [TRANSCRIPT]


def test_canonical_mention_and_explicit_binary_designation_have_distinct_basis():
    result = scope.select_sources(packet(
        candidates=[
            {**PROFILE, "source_path": "settings/backup-profile.yaml"},
            {**INDEX, "source_path": "remember-me/index"},
            {**TECHNOLOGY, "source_path": "remember-me/technology-tools"},
            {**SALARY, "source_path": "career/salary-details.csv"},
            {**ATTACHMENT, "source_path": "career/compensation-scan.bin"},
        ],
        mentions=[{
            "from": TECHNOLOGY,
            "reference": "salary-details.csv",
            "state": "resolved",
            "targets": [SALARY],
        }],
        designations=[{
            **ATTACHMENT,
            "designation_reference": "user-designated-source-1",
        }],
    ))

    selected = selected_map(result)
    assert selected[identity_key(PROFILE)] == {"canonical-profile"}
    assert selected[identity_key(INDEX)] == {"canonical-record"}
    assert selected[identity_key(TECHNOLOGY)] == {"canonical-record"}
    assert selected[identity_key(SALARY)] == {"canonical-mention"}
    assert selected[identity_key(ATTACHMENT)] == {"user-designation"}
    technology = next(
        row for row in result["selected"]
        if identity_key(row["identity"]) == identity_key(TECHNOLOGY)
    )
    assert {
        "kind": "canonical-record",
        "owner": "remember-me",
        "reference": "verified-index-topic",
    } in technology["inclusion_basis"]
    assert result["complete"]


def test_only_direct_support_mentions_create_required_identities():
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, SALARY, ARCHIVE_ARTWORK,
                    EXCLUDED_ARTIFACT, PROTECTED_PROVIDER_FILE],
        mentions=[
            {
                "from": TECHNOLOGY,
                "reference": "salary-details.csv",
                "state": "resolved",
                "targets": [SALARY],
                "purpose": "direct-support",
            },
            {
                "from": TECHNOLOGY,
                "reference": "Imported from a legacy archive",
                "state": "resolved",
                "targets": [ARCHIVE_ARTWORK],
                "purpose": "provenance",
            },
            {
                "from": TECHNOLOGY,
                "reference": "/Users/example/Desktop/diagnostic.log",
                "state": "out-of-scope",
                "targets": [],
                "purpose": "device-local",
            },
            {
                "from": TECHNOLOGY,
                "reference": "archive/old-cover.png",
                "state": "not-found",
                "targets": [],
                "purpose": "superseded-name",
            },
            {
                "from": TECHNOLOGY,
                "reference": "excluded-artifact.bin",
                "state": "resolved",
                "targets": [EXCLUDED_ARTIFACT],
                "purpose": "explicitly-excluded",
            },
            {
                "from": TECHNOLOGY,
                "reference": "protected-provider-link",
                "state": "resolved",
                "targets": [PROTECTED_PROVIDER_FILE],
                "purpose": "protected-provider",
            },
        ],
        excluded=[EXCLUDED_ARTIFACT],
    ))

    selected = selected_map(result)
    assert identity_key(SALARY) in selected
    assert identity_key(ARCHIVE_ARTWORK) not in selected
    assert identity_key(EXCLUDED_ARTIFACT) not in selected
    assert identity_key(PROTECTED_PROVIDER_FILE) not in selected
    assert result["complete"]
    assert result["coverage_gaps"] == []


def test_ambiguous_required_reference_is_local_and_keeps_independent_selection():
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, SALARY, ATTACHMENT, TRANSCRIPT],
        mentions=[{
            "from": TECHNOLOGY,
            "reference": "ambiguous-supporting-file",
            "state": "ambiguous",
            "targets": [SALARY, ATTACHMENT],
            "purpose": "direct-support",
        }],
        designations=[{
            **TRANSCRIPT,
            "designation_reference": "independent-explicit-designation",
        }],
    ))

    selected = selected_map(result)
    assert identity_key(PROFILE) in selected
    assert identity_key(INDEX) in selected
    assert identity_key(TECHNOLOGY) in selected
    assert selected[identity_key(TRANSCRIPT)] == {"user-designation"}
    assert identity_key(SALARY) not in selected
    assert identity_key(ATTACHMENT) not in selected
    assert result["coverage_gaps"] == [{
        "kind": "ambiguous-reference",
        "from": TECHNOLOGY,
        "reference": "ambiguous-supporting-file",
        "state": "ambiguous",
    }]


def test_supporting_file_links_do_not_expand_scope_even_for_user_designated_parent():
    other = {
        "source_provider": "Synthetic Drive",
        "source_container": "career-folder",
        "source_id": "unrelated-linked-file",
    }
    independently_designated = {
        "source_provider": "Synthetic Drive",
        "source_container": "career-folder",
        "source_id": "separately-designated-file",
    }
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, ATTACHMENT, other, independently_designated],
        mentions=[{
            "from": ATTACHMENT,
            "reference": "unrelated.md",
            "state": "resolved",
            "targets": [other],
        }],
        designations=[{
            **ATTACHMENT,
            "designation_reference": "user-designated-source-1",
        }, {
            **independently_designated,
            "designation_reference": "user-designated-source-2",
        }],
    ))

    selected = selected_map(result)
    assert identity_key(ATTACHMENT) in selected
    assert identity_key(other) not in selected
    assert selected[identity_key(independently_designated)] == {"user-designation"}
    assert result["complete"]


def test_duplicate_inventory_aliases_and_canonical_cycles_deduplicate():
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, TECHNOLOGY],
        canonical=[
            {**INDEX, "owner": "remember-me", "evidence_reference": "verified-index"},
            {**TECHNOLOGY, "owner": "remember-me", "evidence_reference": "verified-index-topic"},
        ],
        mentions=[
            {
                "from": INDEX,
                "reference": "technology-tools.md",
                "state": "resolved",
                "targets": [TECHNOLOGY],
            },
            {"from": TECHNOLOGY, "reference": "index.md", "state": "resolved", "targets": [INDEX]},
        ],
    ))

    selected = selected_map(result)
    assert len(result["selected"]) == 3
    assert selected[identity_key(INDEX)] == {"canonical-record", "canonical-mention"}
    assert selected[identity_key(TECHNOLOGY)] == {"canonical-record", "canonical-mention"}
    assert result["complete"]


@pytest.mark.parametrize(
    ("state", "targets", "expected_gap"),
    [
        ("ambiguous", [SALARY, ATTACHMENT], "ambiguous-reference"),
        ("inaccessible", [], "inaccessible-reference"),
        ("out-of-scope", [], "out-of-scope-reference"),
        ("resolved", [SALARY], "reference-outside-inventory"),
    ],
)
def test_unresolved_required_references_are_coverage_gaps(state, targets, expected_gap):
    candidates = [PROFILE, INDEX, TECHNOLOGY]
    result = scope.select_sources(packet(
        candidates=candidates,
        mentions=[{
            "from": TECHNOLOGY,
            "reference": "salary-details.csv",
            "state": state,
            "targets": targets,
        }],
    ))

    assert not result["complete"]
    assert any(gap["kind"] == expected_gap for gap in result["coverage_gaps"])
    assert identity_key(SALARY) not in selected_map(result)
    assert identity_key(TRANSCRIPT) not in selected_map(result)


def test_conflicting_resolutions_for_one_canonical_reference_are_not_selected():
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, SALARY, ATTACHMENT],
        mentions=[
            {
                "from": TECHNOLOGY,
                "reference": "salary.md",
                "state": "resolved",
                "targets": [SALARY],
            },
            {
                "from": TECHNOLOGY,
                "reference": "salary.md",
                "state": "resolved",
                "targets": [ATTACHMENT],
            },
        ],
    ))

    assert not result["complete"]
    assert any(gap["kind"] == "conflicting-reference-resolution" for gap in result["coverage_gaps"])
    selected = selected_map(result)
    assert identity_key(SALARY) not in selected
    assert identity_key(ATTACHMENT) not in selected


def test_alias_rows_and_duplicate_targets_do_not_suppress_a_real_reference_gap():
    alias_salary = SALARY | {"source_path": "career/salary-current.csv"}
    second_alias_salary = SALARY | {"source_path": "archive/salary-old-name.csv"}
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, alias_salary, second_alias_salary],
        mentions=[
            {
                "from": TECHNOLOGY,
                "reference": "salary-current.csv",
                "state": "resolved",
                "targets": [SALARY, alias_salary],
            },
            {
                "from": TECHNOLOGY,
                "reference": "salary-current.csv",
                "state": "inaccessible",
                "targets": [],
            },
        ],
    ))

    assert identity_key(SALARY) not in selected_map(result)
    assert [gap["kind"] for gap in result["coverage_gaps"]] == [
        "conflicting-reference-resolution",
    ]
    assert identity_key(INDEX) in selected_map(result)
    assert identity_key(TECHNOLOGY) in selected_map(result)


def test_malformed_reference_purpose_is_an_invalid_packet():
    with pytest.raises(scope.ScopeError, match="purpose is invalid"):
        scope.select_sources(packet(
            candidates=[PROFILE, INDEX, TECHNOLOGY],
            mentions=[{
                "from": TECHNOLOGY,
                "reference": "salary-details.csv",
                "state": "ambiguous",
                "targets": [],
                "purpose": "probably-supporting",
            }],
        ))


def test_incomplete_candidate_pagination_keeps_known_selection_and_uncertainty():
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, TRANSCRIPT],
        candidate_enumeration={
            "complete": False,
            "gaps": [{
                "boundary": "Synthetic Drive:career-folder",
                "reason": "pagination-incomplete",
            }],
        },
    ))

    selected = selected_map(result)
    assert identity_key(PROFILE) in selected
    assert identity_key(INDEX) in selected
    assert identity_key(TECHNOLOGY) in selected
    assert identity_key(TRANSCRIPT) not in selected
    assert result["complete"] is False
    assert result["candidate_enumeration"] == {
        "complete": False,
        "gaps": [{
            "kind": "candidate-enumeration-incomplete",
            "boundary": "Synthetic Drive:career-folder",
            "state": "pagination-incomplete",
        }],
    }
    assert not any("retire" in key or "delet" in key for key in result)


def test_excluded_required_reference_is_a_gap_but_unrelated_excluded_neighbor_is_not():
    result = scope.select_sources(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY, SALARY, TRANSCRIPT],
        mentions=[{
            "from": TECHNOLOGY,
            "reference": "salary.md",
            "state": "resolved",
            "targets": [SALARY],
        }],
        excluded=[SALARY, TRANSCRIPT],
    ))

    selected = selected_map(result)
    assert identity_key(SALARY) not in selected
    assert identity_key(TRANSCRIPT) not in selected
    assert any(gap["kind"] == "excluded-required-record" for gap in result["coverage_gaps"])


def test_cli_reports_a_valid_selection_and_returns_nonzero_for_coverage_gaps(tmp_path):
    complete_input = tmp_path / "complete.json"
    complete_input.write_text(json.dumps(packet(candidates=[PROFILE, INDEX, TECHNOLOGY])))
    complete = subprocess.run(
        [sys.executable, str(SCRIPT), str(complete_input)],
        capture_output=True,
        text=True,
    )

    assert complete.returncode == 0
    assert json.loads(complete.stdout)["complete"]

    incomplete_input = tmp_path / "incomplete.json"
    incomplete_input.write_text(json.dumps(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY],
        mentions=[{
            "from": TECHNOLOGY,
            "reference": "missing-source.md",
            "state": "inaccessible",
            "targets": [],
        }],
    )))
    incomplete = subprocess.run(
        [sys.executable, str(SCRIPT), str(incomplete_input)],
        capture_output=True,
        text=True,
    )

    assert incomplete.returncode == 1
    assert not json.loads(incomplete.stdout)["complete"]

    invalid_input = tmp_path / "invalid.json"
    invalid_input.write_text(json.dumps(packet(
        candidates=[PROFILE, INDEX, TECHNOLOGY],
        mentions=[{
            "from": TECHNOLOGY,
            "reference": "salary-details.csv",
            "state": "ambiguous",
            "targets": [],
            "purpose": "maybe-supporting",
        }],
    )))
    invalid = subprocess.run(
        [sys.executable, str(SCRIPT), str(invalid_input)],
        capture_output=True,
        text=True,
    )

    assert invalid.returncode == 2
    assert "error" in json.loads(invalid.stdout)


def test_missing_enumeration_is_unknown_and_cli_returns_incomplete(tmp_path):
    value = packet(candidates=[PROFILE], canonical=[])
    del value["candidate_enumeration"]
    result = scope.select_sources(value)
    assert result["complete"] is False
    assert result["candidate_enumeration"]["complete"] is None
    assert identity_key(PROFILE) in selected_map(result)
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(value))
    process = subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True)
    assert process.returncode == 1
