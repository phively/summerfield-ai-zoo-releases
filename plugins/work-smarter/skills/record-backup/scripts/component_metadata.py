"""Read and validate the installed Record Backup release identity."""

from datetime import datetime
import json
from pathlib import Path
import re

NORMAL_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
UTC_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def validate(metadata):
    if not isinstance(metadata, dict) or set(metadata) != {"version", "bumped_at"}:
        raise ValueError("invalid Record Backup component metadata")
    version = metadata["version"]
    bumped_at = metadata["bumped_at"]
    match = NORMAL_VERSION.fullmatch(version) if isinstance(version, str) else None
    if not match or not isinstance(bumped_at, str) or not UTC_TIMESTAMP.fullmatch(bumped_at):
        raise ValueError("invalid Record Backup component metadata")
    datetime.fromisoformat(bumped_at.replace("Z", "+00:00"))
    return tuple(int(part) for part in match.groups())


def requires_drill(installed, prior):
    current_version = validate(installed)
    prior_version = validate(prior)
    if current_version == prior_version and installed["bumped_at"] != prior["bumped_at"]:
        raise ValueError("conflicting timestamps for the same Record Backup version")
    return current_version[:2] > prior_version[:2]


def read_installed():
    try:
        path = Path(__file__).resolve().parents[1] / "component.json"
        metadata = json.loads(path.read_text(encoding="utf-8"))
        validate(metadata)
        return metadata
    except (OSError, ValueError):
        return None
