#!/usr/bin/env python3
"""Serve the issue #67 fixture set through the established synthetic store."""

from pathlib import Path
import sys


SUITE_ROOT = Path(__file__).resolve().parent
SHOPPING_ROOT = SUITE_ROOT.parent / "shopping"
sys.path.insert(0, str(SHOPPING_ROOT))

import store
import helper_runner

store.FIXTURES = SUITE_ROOT / "fixtures.json"
helper_runner.install_store_tool(store)


if __name__ == "__main__":
    raise SystemExit(store.main())
