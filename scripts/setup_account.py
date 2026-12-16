#!/usr/bin/env python3
"""Idempotent one-time Alpaca paper account setup script (PRD §5)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from anchorline.setup_account import run_setup_account  # noqa: E402


def main() -> int:
    summary = run_setup_account()
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
