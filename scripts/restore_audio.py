#!/usr/bin/env python3
"""Restore the audio defaults if DeepSeek Voice was killed and left AEC routing behind."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.aec import cleanup_stale, _get_default  # noqa: E402


def main() -> int:
    cleanup_stale(restore=True)
    print("default source:", _get_default("source") or "(unknown)")
    print("default sink:  ", _get_default("sink") or "(unknown)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
