#!/usr/bin/env python3
"""Build the offline Phase 1 Flagship Investigation + Interactive Knowledge Graph Explorer."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.reader.graph_explorer import publish_investigation_preview
from engine.reader.html_shell import escape
from evidence.models import DataOrigin, FICTIONAL_WARNING
from investigations.runner import InvestigationRunner

DEFAULT_SAMPLE = Path(__file__).resolve().parent / "bill_lobbying_pac_sample.json"
DEFAULT_OUT = Path(__file__).resolve().parent / "dist"

_MAIN_OPEN_MARKER = '<main id="main-content" class="container">'
_FABRICATED_AGENCY_LINK_RE = re.compile(
    r'<a\b[^>]*href="https://(?:apps\.irs\.gov|echo\.epa\.gov|www\.osha\.gov|osha\.gov)[^"]*"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)


def _fictional_banner_html(warning: str) -> str:
    return (
        '\n    <section class="coverage-banner caution" role="alert" aria-label="Fictional demonstration notice">\n'
        f'      <p class="coverage-note"><strong>FICTIONAL DEMONSTRATION — NOT REAL GOVERNMENT RECORDS.</strong> '
        f'{escape(warning)}</p>\n'
        '    </section>'
    )


def _apply_fictional_guard(html_path: Path, warning: str) -> None:
    if not html_path.is_file():
        return
    html_text = html_path.read_text(encoding="utf-8")
    if "FICTIONAL DEMONSTRATION — NOT REAL GOVERNMENT RECORDS" not in html_text and _MAIN_OPEN_MARKER in html_text:
        html_text = html_text.replace(
            _MAIN_OPEN_MARKER,
            _MAIN_OPEN_MARKER + _fictional_banner_html(warning),
            1,
        )
    html_text = _FABRICATED_AGENCY_LINK_RE.sub(
        r'<span class="pill" aria-disabled="true">\1 (fictional fixture link disabled)</span>',
        html_text,
    )
    html_path.write_text(html_text, encoding="utf-8")


def build_flagship_preview(*, out_dir: Path = DEFAULT_OUT, sample_path: Path = DEFAULT_SAMPLE) -> dict[str, Any]:
    inputs = json.loads(sample_path.read_text(encoding="utf-8"))
    runner = InvestigationRunner()
    result = runner.run(
        "bill_lobbying_pac",
        inputs,
        investigation_id="flagship-119-hr-1968",
        question=inputs.get("question"),
    )
    summary = publish_investigation_preview(result, out_dir=out_dir)
    is_fictional = result.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value
    if is_fictional:
        warning = result.fictional_warning or FICTIONAL_WARNING
        _apply_fictional_guard(out_dir / "index.html", warning)
        _apply_fictional_guard(out_dir / "graph.html", warning)
    summary["data_origin"] = result.data_origin
    summary["is_fictional_sample"] = is_fictional
    summary["fictional_warning"] = result.fictional_warning
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Phase 1 flagship investigation + interactive graph preview.")
    parser.add_argument("--sample", type=Path, default=DEFAULT_SAMPLE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    summary = build_flagship_preview(out_dir=args.out, sample_path=args.sample)
    kind = "fictional demonstration finding(s)" if summary.get("is_fictional_sample") else "finding(s)"
    print(
        f"Flagship investigation preview built: {summary['record_count']} {kind}, "
        f"{summary['graph_nodes']} graph nodes, {summary['graph_edges']} edges -> {summary['index_path']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
