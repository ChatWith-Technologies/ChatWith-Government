#!/usr/bin/env python3
"""Agency-agnostic pre-switch public page panel checker.

Fails when a public page that should carry verified records silently falls back
to empty or held copy while still answering HTTP 200.

Usage:
  python3 ops/check_site_panels.py --self-check
  python3 ops/check_site_panels.py --base http://127.0.0.1:8088 --spec panels.json

Each entry in --spec JSON is:
  {"path": "/", "status": 200, "present": ["expected text"], "absent": ["forbidden fallback"]}
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


def fetch(base: str, host: str, path: str) -> tuple[int, str]:
    headers = {"User-Agent": "ChatWithGovernment-PanelCheck/1.0"}
    if host:
        headers["Host"] = host
    request = urllib.request.Request(base.rstrip("/") + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")


def problems(status: int, body: str, want_status: int, present: list[str], absent: list[str]) -> list[str]:
    """Return a list of short problem strings for one fetched page."""
    if status != want_status:
        return [f"answered {status}, expected {want_status}"]
    text = re.sub(r"\s+", " ", html.unescape(body.replace("<!-- -->", "")).replace('\\"', '"'))
    return [f"missing: {t!r}" for t in present if t not in text] + [f"says: {t!r}" for t in absent if t in text]


def _self_check() -> int:
    held = "<h3>Records</h3><p>Verified totals are not available yet.</p>"
    assert problems(200, held, 200, [">Records<"], ["Verified totals are not available"]) == [
        "says: 'Verified totals are not available'"
    ]
    assert problems(200, 'x \\"Snapshot date\\" y', 200, ["Snapshot date"], []) == []
    assert problems(200, "", 200, ["Snapshot date"], []) == ["missing: 'Snapshot date'"]
    assert problems(200, "ok", 503, [], []) == ["answered 200, expected 503"]
    print("self-check ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify public static/web pages carry expected data panels.")
    ap.add_argument("--self-check", action="store_true", help="Run built-in unit self-check and exit")
    ap.add_argument("--base", default="http://127.0.0.1:8088", help="Base URL to check")
    ap.add_argument("--host", default="", help="Optional Host header for loopback targets")
    ap.add_argument("--spec", type=Path, help="Path to JSON list of page expectations")
    a = ap.parse_args(argv)

    if a.self_check:
        return _self_check()
    if not a.spec:
        print("ERROR: provide --spec <panels.json> or --self-check", file=sys.stderr)
        return 2

    expectations = json.loads(a.spec.read_text(encoding="utf-8-sig"))
    failed = 0
    for item in expectations:
        path = item["path"]
        want_status = int(item.get("status", 200))
        present = list(item.get("present", []))
        absent = list(item.get("absent", []))
        found: list[str] = []
        for _ in range(3):
            try:
                found = problems(*fetch(a.base, a.host, path), want_status, present, absent)
            except OSError as err:
                found = [f"not reachable: {err}"]
            if not found:
                break
        for line in found:
            failed += 1
            print(f"{path}: {line}")
    print(f"site panels: {len(expectations)} page(s) checked, {failed} problem(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
