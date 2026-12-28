#!/usr/bin/env python3
"""Serve installed-resource reads with the established allowlist."""

from pathlib import Path
import sys


SHOPPING_ROOT = Path(__file__).resolve().parent.parent / "shopping"
sys.path.insert(0, str(SHOPPING_ROOT))

import skill_resources


if __name__ == "__main__":
    skill_resources.serve(Path(sys.argv[1]))
