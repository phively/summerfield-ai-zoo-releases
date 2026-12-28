#!/usr/bin/env python3
"""Freeze baseline, reference-only, and helper candidates under ignored output/."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess


SUITE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = SUITE_ROOT.parents[3]
OUTPUT_ROOT = REPO_ROOT / "output"
PLUGIN_RELATIVE = Path("plugins/personal-shopper")
PACKAGE_AREAS = (".codex-plugin", "assets", "skills", "shared", "scripts")
HELPER_SOURCE = SUITE_ROOT / "candidate-helper" / "currency_converter.py"
HELPER_INSTRUCTIONS = """

## Bounded conversion helper comparison

When synthetic context explicitly says `execution_capability: available`, the isolated comparison runner may expose `shopping-fixture.run_conversion_helper`. It runs this installed candidate's converter on supplied values only and returns the process exit status, exact input, and structured output. Pass only source values and rate direction obtained from this case's fixtures. Check the exit status and returned units. If the tool is absent, reports an error, or context says execution is unavailable, calculate manually from the supplied evidence and do not claim the helper ran. The helper cannot establish storefront, market, source, or measurement facts.
""".lstrip()


def _run_git(*args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True
    ).stdout


def _tree_files(ref: str) -> list[str]:
    prefix = PLUGIN_RELATIVE.as_posix() + "/"
    names = _run_git("ls-tree", "-r", "--name-only", ref, "--", prefix).decode().splitlines()
    return [name for name in names if any(
        name[len(prefix):] == area or name[len(prefix):].startswith(area + "/")
        for area in PACKAGE_AREAS
    )]


def _copy_git_package(ref: str, destination: Path) -> None:
    prefix = PLUGIN_RELATIVE.as_posix() + "/"
    destination.mkdir(parents=True, exist_ok=False)
    for name in _tree_files(ref):
        relative = PurePosixPath(name).relative_to(PurePosixPath(prefix))
        target = destination.joinpath(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_run_git("show", f"{ref}:{name}"))


def _copy_worktree_package(destination: Path) -> None:
    source = REPO_ROOT / PLUGIN_RELATIVE
    destination.mkdir(parents=True, exist_ok=False)
    for area in PACKAGE_AREAS:
        source_area = source / area
        if not source_area.exists():
            continue
        if source_area.is_file():
            shutil.copy2(source_area, destination / area)
        else:
            shutil.copytree(source_area, destination / area, symlinks=False)


def _package_files(package_root: Path) -> dict[str, str]:
    hashes = {}
    for path in sorted(item for item in package_root.rglob("*") if item.is_file()):
        if path.is_symlink():
            raise ValueError("candidate package must not contain symlinks")
        relative = path.relative_to(package_root).as_posix()
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    if not hashes:
        raise ValueError("candidate package is empty")
    return hashes


def _digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _freeze_helper_candidate(reference_root: Path, helper_root: Path) -> None:
    shutil.copytree(reference_root, helper_root, symlinks=False)
    script_target = helper_root / "skills/personal-shopper/scripts/currency_converter.py"
    script_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HELPER_SOURCE, script_target)
    reference_path = helper_root / "skills/personal-shopper/references/currency-and-measurements.md"
    with reference_path.open("a", encoding="utf-8") as reference_file:
        reference_file.write("\n" + HELPER_INSTRUCTIONS)


def prepare_candidates(baseline_ref: str, output_run: Path) -> dict:
    output_run = output_run.expanduser().absolute()
    output_root = OUTPUT_ROOT.resolve()
    parent = output_run.parent.resolve()
    if parent != output_root and output_root not in parent.parents:
        raise ValueError("candidate snapshots must be created under ignored output/")
    if output_run.exists():
        raise FileExistsError("candidate snapshot directory already exists")
    output_run.mkdir(parents=True, mode=0o700)
    os_chmod_private(output_run)
    baseline_commit = _run_git("rev-parse", "--verify", baseline_ref).decode().strip()
    candidates = output_run / "candidates"
    candidates.mkdir(mode=0o700)
    baseline_root = candidates / "baseline"
    reference_root = candidates / "reference-only"
    helper_root = candidates / "helper"
    _copy_git_package(baseline_commit, baseline_root)
    _copy_worktree_package(reference_root)
    _freeze_helper_candidate(reference_root, helper_root)
    identities = {
        "schema": "issue-67-candidate-freeze/v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "baseline_ref": baseline_ref,
        "baseline_commit": baseline_commit,
        "reference_source": "current worktree package at freeze time",
        "candidates": {},
    }
    for candidate_id, root in (("baseline", baseline_root),
                               ("reference-only", reference_root), ("helper", helper_root)):
        files = _package_files(root)
        identities["candidates"][candidate_id] = {
            "source_root": root.relative_to(REPO_ROOT).as_posix(),
            "files": files,
            "sha256": _digest(files),
        }
    identity_path = output_run / "candidate-identities.json"
    identity_path.write_text(json.dumps(identities, indent=2) + "\n", encoding="utf-8")
    os_chmod_private(identity_path)
    return identities


def os_chmod_private(path: Path) -> None:
    path.chmod(0o700 if path.is_dir() else 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default="origin/main")
    parser.add_argument("--output-run", type=Path, required=True)
    args = parser.parse_args()
    identities = prepare_candidates(args.baseline_ref, args.output_run)
    print(json.dumps({
        "output_run": str(args.output_run.expanduser().absolute()),
        "baseline_commit": identities["baseline_commit"],
        "candidate_sha256": {key: value["sha256"]
                             for key, value in identities["candidates"].items()},
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
