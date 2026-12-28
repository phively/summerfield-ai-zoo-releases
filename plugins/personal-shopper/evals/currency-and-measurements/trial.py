#!/usr/bin/env python3
"""Run one explicitly authorized issue #67 synthetic comparison case."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile


SUITE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = SUITE_ROOT.parents[3]
SHOPPING_ROOT = REPO_ROOT / "plugins" / "personal-shopper" / "evals" / "shopping"
OUTPUT_ROOT = REPO_ROOT / "output"
sys.path[:0] = [str(SHOPPING_ROOT), str(SUITE_ROOT)]

import run_trial as shopping_trial
import helper_runner


def require_authorization(run: bool, output: bool) -> None:
    if not run or not output:
        raise ValueError("both comparison run and output must be explicitly authorized")


def candidate_manifest(candidate_id: str, candidate_package: Path) -> dict:
    candidate_package = candidate_package.resolve(strict=True)
    output_root = OUTPUT_ROOT.resolve()
    if candidate_package == output_root or output_root not in candidate_package.parents:
        raise ValueError("candidate package must be a frozen snapshot under ignored output/")
    manifest = json.loads((SUITE_ROOT / "manifest.json").read_text(encoding="utf-8"))
    if candidate_id not in manifest.get("candidate_arms", []):
        raise ValueError("candidate id is not declared by the comparison suite")
    manifest["trial_candidate_id"] = candidate_id
    manifest["candidate"]["packages"]["personal-shopper"]["source_root"] = (
        candidate_package.relative_to(REPO_ROOT).as_posix()
    )
    return manifest


def write_attempt_metadata(
    output_dir: Path,
    manifest: dict,
    candidate_id: str,
    candidate_package: Path,
    subcase_id: str,
    *,
    status: str,
    complete: bool = False,
    error_type: str | None = None,
) -> dict:
    manifest_path = output_dir / "trial-manifest.json"
    with manifest_path.open("x", encoding="utf-8") as manifest_file:
        manifest_file.write(json.dumps(manifest, indent=2) + "\n")
    os.chmod(manifest_path, 0o600)
    receipt = {
        "authorization": {"run": True, "output": True},
        "candidate_id": candidate_id,
        "candidate_package": candidate_package.resolve().relative_to(REPO_ROOT).as_posix(),
        "subcase_id": subcase_id,
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "trial_status": status,
        "complete": complete,
        "evidence_dir": str(output_dir),
    }
    if error_type is not None:
        receipt["error_type"] = error_type
    receipt_path = output_dir / "study-receipt.json"
    with receipt_path.open("x", encoding="utf-8") as receipt_file:
        receipt_file.write(json.dumps(receipt, indent=2) + "\n")
    os.chmod(receipt_path, 0o600)
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-id", required=True)
    parser.add_argument("--candidate-package", required=True, type=Path)
    parser.add_argument("--subcase", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--authorize-run", action="store_true", required=True)
    parser.add_argument("--authorize-output", action="store_true", required=True)
    parser.add_argument("--timeout-seconds", type=int, default=900)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--reasoning-effort", choices=("low", "medium", "high", "xhigh"), default="medium")
    parser.add_argument("--use-existing-cli-auth", action="store_true")
    args = parser.parse_args(argv)

    output_dir: Path | None = None
    manifest: dict | None = None
    created_output_dir: Path | None = None

    def mark_output_created(path: Path) -> None:
        nonlocal created_output_dir
        created_output_dir = path

    def configure_fixture_runtime(fixture_root: Path, installed_roots: dict[str, Path],
                                  subcase: dict) -> dict:
        if subcase.get("execution_mode") != "available":
            return {}
        helper_runner.configure_fixture(fixture_root, installed_roots["personal-shopper"])
        return {
            "bounded_helper": {
                "tool": helper_runner.TOOL_NAME,
                "script_relative_path": helper_runner.HELPER_RELATIVE_PATH.as_posix(),
                "candidate_package_root": "installed personal-shopper package",
            }
        }

    try:
        require_authorization(args.authorize_run, args.authorize_output)
        manifest = candidate_manifest(args.candidate_id, args.candidate_package)
        helper_runner.install_store_tool(shopping_trial.fixture_store)
        output_dir = args.output_dir.expanduser().absolute()
        OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
        output_root = OUTPUT_ROOT.resolve(strict=True)
        output_parent = output_dir.parent.resolve()
        if output_dir.exists() or (output_parent != output_root and output_root not in output_parent.parents):
            raise ValueError("trial output must be a new directory under ignored output/")
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        shopping_trial.EVAL_ROOT = SUITE_ROOT
        shopping_trial.MANIFEST_PATH = SUITE_ROOT / "manifest.json"
        shopping_trial.fixture_store.FIXTURES = SUITE_ROOT / "fixtures.json"
        with tempfile.TemporaryDirectory(prefix="issue-67-manifest-") as temporary:
            manifest_path = Path(temporary) / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            shopping_trial.MANIFEST_PATH = manifest_path
            result = shopping_trial.run_trial(
                "shopper-alone", None, output_dir, subcase_id=args.subcase,
                timeout_seconds=args.timeout_seconds, executable=args.codex,
                use_existing_cli_auth=args.use_existing_cli_auth,
                on_output_created=mark_output_created,
                configure_fixture_runtime=configure_fixture_runtime,
                model=args.model,
                reasoning_effort=args.reasoning_effort,
                inspect_global_plugins=False,
            )
        receipt = write_attempt_metadata(
            output_dir,
            manifest,
            args.candidate_id,
            args.candidate_package,
            args.subcase,
            status=result["trial_status"],
            complete=result["complete"],
        )
    except Exception as error:
        if created_output_dir is not None and manifest is not None and created_output_dir.is_dir():
            try:
                write_attempt_metadata(
                    created_output_dir,
                    manifest,
                    args.candidate_id,
                    args.candidate_package,
                    args.subcase,
                    status="blocked",
                    error_type=type(error).__name__,
                )
            except (OSError, ValueError):
                pass
        print(json.dumps({"status": "blocked", "error_type": type(error).__name__, "error": str(error)}))
        return 2

    print(json.dumps(receipt, sort_keys=True))
    return 0 if result["trial_status"] == "captured" and result["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
