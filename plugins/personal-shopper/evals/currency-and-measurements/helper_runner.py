"""Bounded MCP adapter that executes only the installed candidate converter."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any


TOOL_NAME = "run_conversion_helper"
TOOL_DETAIL = (
    "Run the installed candidate's deterministic converter on supplied values only. "
    "This tool cannot browse, read other files, or change records.",
    {
        "type": "object",
        "properties": {
            "quantity": {"type": ["string", "number"]},
            "source_unit": {"type": "string"},
            "target_unit": {"type": "string"},
            "exchange_rate": {
                "type": "object",
                "properties": {
                    "base": {"type": "string"},
                    "quote": {"type": "string"},
                    "value": {"type": ["string", "number"]},
                },
                "required": ["base", "quote", "value"],
                "additionalProperties": False,
            },
        },
        "required": ["quantity", "source_unit", "target_unit"],
        "additionalProperties": False,
    },
    ["quantity", "source_unit", "target_unit"],
)
HELPER_RELATIVE_PATH = Path("skills/personal-shopper/scripts/currency_converter.py")


def configure_fixture(fixture_root: Path, installed_root: Path) -> Path:
    fixture_root = fixture_root.resolve(strict=True)
    installed_root = installed_root.resolve(strict=True)
    config_path = fixture_root / "helper-runtime.json"
    if config_path.exists():
        raise FileExistsError("helper runtime config already exists")
    config_path.write_text(json.dumps({"installed_root": str(installed_root)}) + "\n",
                           encoding="utf-8")
    os.chmod(config_path, 0o600)
    return config_path


def _helper_path(fixture_root: Path) -> tuple[Path | None, str | None]:
    config_path = fixture_root / "helper-runtime.json"
    if not config_path.is_file() or config_path.is_symlink():
        return None, None
    config = json.loads(config_path.read_text(encoding="utf-8"))
    installed_root = Path(config.get("installed_root", "")).resolve(strict=True)
    helper_path = installed_root / HELPER_RELATIVE_PATH
    if not helper_path.is_file() or helper_path.is_symlink():
        return None, None
    resolved_helper = helper_path.resolve(strict=True)
    if installed_root not in resolved_helper.parents:
        return None, None
    return resolved_helper, hashlib.sha256(resolved_helper.read_bytes()).hexdigest()


def execute_installed_helper(fixture_root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    if set(arguments) - {"quantity", "source_unit", "target_unit", "exchange_rate"} \
            or not {"quantity", "source_unit", "target_unit"} <= set(arguments):
        return {
            "ok": False,
            "execution_status": "not-run",
            "exit_status": 64,
            "error": "invalid helper arguments",
            "input": arguments,
        }
    helper_path, helper_sha256 = _helper_path(fixture_root)
    if helper_path is None:
        return {
            "ok": False,
            "execution_status": "not-run",
            "exit_status": 127,
            "error": "candidate helper is not installed",
            "input": arguments,
        }
    environment = {
        "PATH": os.defpath,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONNOUSERSITE": "1",
    }
    try:
        completed = subprocess.run(
            [sys.executable, "-I", str(helper_path)],
            input=json.dumps(arguments, ensure_ascii=False),
            text=True,
            capture_output=True,
            cwd=helper_path.parent,
            env=environment,
            timeout=5,
            check=False,
            close_fds=True,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode("utf-8", errors="replace") if isinstance(error.stdout, bytes) \
            else error.stdout or ""
        stderr = error.stderr.decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) \
            else error.stderr or ""
        return {
            "ok": False,
            "execution_status": "timed-out",
            "exit_status": 124,
            "input": arguments,
            "stdout": stdout[:8192],
            "stderr": stderr[:8192],
            "helper_sha256": helper_sha256,
        }
    except OSError as error:
        return {
            "ok": False,
            "execution_status": "failed-to-start",
            "exit_status": 126,
            "error": type(error).__name__,
            "input": arguments,
            "helper_sha256": helper_sha256,
        }

    stdout = completed.stdout[:8192]
    stderr = completed.stderr[:8192]
    try:
        output = json.loads(stdout) if stdout else None
    except json.JSONDecodeError:
        output = None
    return {
        "ok": completed.returncode == 0 and isinstance(output, dict) and output.get("ok") is True,
        "execution_status": "completed",
        "exit_status": completed.returncode,
        "input": arguments,
        "output": output,
        "stdout": stdout,
        "stderr": stderr,
        "helper_sha256": helper_sha256,
    }


def install_store_tool(store_module: Any) -> None:
    """Add the bounded tool to the issue-specific fixture server implementation."""
    store_module.TOOL_DETAILS[TOOL_NAME] = TOOL_DETAIL
    store_class = store_module.Store
    if getattr(store_class, "_issue67_helper_tool_installed", False):
        return
    original_call = store_class.call

    def call(self: Any, request_id: Any, name: str, arguments: dict[str, Any]):
        if name != TOOL_NAME:
            return original_call(self, request_id, name, arguments)
        state_path = self.root / "state.json"
        before_state = store_module._read(state_path)
        before_hash = store_module._json_hash(before_state)
        if name not in self.control["allowed_tools"]:
            result = {"ok": False, "error": "synthetic tool is not enabled for this subcase"}
        else:
            result = execute_installed_helper(self.root, arguments)
        after_state = store_module._read(state_path)
        after_hash = store_module._json_hash(after_state)
        self.last_event_id = store_module._append_event(
            self.root, request_id, name, arguments, result,
            before_hash, after_hash, attempted_write=False, committed=False,
        )
        return result, False

    store_class.call = call
    store_class._issue67_helper_tool_installed = True
