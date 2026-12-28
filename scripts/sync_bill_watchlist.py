#!/usr/bin/env python3
"""Sync a congressional bill watchlist to JSON and CSV."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from investigations.bill_watchlist import add_watchlist_arguments, run_watchlist_cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_watchlist_arguments(parser)
    return run_watchlist_cli(parser.parse_args(argv), parser)


if __name__ == "__main__":
    sys.exit(main())
