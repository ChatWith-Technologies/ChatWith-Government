#!/usr/bin/env python3
"""Build a standalone static HTML preview for domains/epa_echo."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from domains.epa_echo.loader.epa_echo import parse as parse_epa
from engine.loaders.common import atomic_publish_dir
from engine.reader.html_shell import copy_reader_assets, escape, render_page
from evidence.models import DataOrigin, FICTIONAL_WARNING

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "epa_echo_sample.json"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "dist"
FICTIONAL_REGISTRY_IDS = frozenset({"110000342101", "110000489215", "110000771904"})

SITE_NAME = "EPA ECHO Compliance Reader"
SITE_TAGLINE = "Environmental facility inspections & enforcement snapshots (offline demonstration preview)"
ATTRIBUTION_LINE = (
    "U.S. Environmental Protection Agency (ECHO). ECHO records are informational and do not "
    "constitute formal legal compliance determinations. Missing penalties are never rendered as $0."
)
FICTIONAL_BANNER_HTML = (
    '    <section class="coverage-banner caution" role="alert" aria-label="Fictional demonstration notice">\n'
    '      <p class="coverage-note"><strong>FICTIONAL DEMONSTRATION — NOT REAL GOVERNMENT RECORDS.</strong> '
    'These sample facilities use fabricated EPA Registry IDs for offline testing only. '
    'Live links to echo.epa.gov are disabled so fictional IDs never collide with real entities.</p>\n'
    '    </section>'
)


def _echo_report_url(registry_id: str) -> str:
    return f"https://echo.epa.gov/detailed-facility-report?fid={registry_id}"


def _fmt_money(value: float | None) -> str:
    return "Not reported in snapshot" if value is None else f"${value:,.2f}"


def _fmt_int(value: int | None) -> str:
    return "Not reported in snapshot" if value is None else str(value)


def _is_fictional_record(rec: dict[str, Any], payload_is_fictional: bool) -> bool:
    return payload_is_fictional or str(rec.get("registry_id") or "") in FICTIONAL_REGISTRY_IDS


def load_from_fixture(fixture_path: Path) -> dict[str, Any]:
    raw = fixture_path.read_bytes()
    blob_sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    meta = data.get("meta", {})
    rows = parse_epa(data, source_file=fixture_path.name)
    is_fictional = (
        fixture_path.resolve() == DEFAULT_FIXTURE.resolve()
        or str(meta.get("data_origin") or "").lower() == DataOrigin.FICTIONAL_EXAMPLE.value
        or bool(meta.get("is_fictional_sample"))
        or any(str(r.get("registry_id") or "") in FICTIONAL_REGISTRY_IDS for r in rows)
    )
    for r in rows:
        r["blob_sha256"] = blob_sha
        r["observed_at"] = meta.get("retrieved_at", "unknown")
        r["data_origin"] = DataOrigin.FICTIONAL_EXAMPLE.value if _is_fictional_record(r, is_fictional) else DataOrigin.OFFICIAL_RECORD.value
    rows.sort(key=lambda r: (r["last_inspection_date"] or "", r["registry_id"]), reverse=True)
    return {
        "dataset_mode": "fictional_epa_echo_demo" if is_fictional else "official_epa_echo_snapshot",
        "dataset_label": (
            "EPA ECHO fictional demonstration sample (not real government records)"
            if is_fictional
            else "EPA ECHO facility compliance snapshot"
        ),
        "data_origin": DataOrigin.FICTIONAL_EXAMPLE.value if is_fictional else DataOrigin.OFFICIAL_RECORD.value,
        "is_fictional_sample": is_fictional,
        "fictional_warning": FICTIONAL_WARNING if is_fictional else None,
        "last_updated": meta.get("last_updated", "unknown"),
        "retrieved_at": meta.get("retrieved_at", "unknown"),
        "disclaimer": meta.get("disclaimer", ""),
        "terms_url": meta.get("terms_url", "https://www.epa.gov/web-policies-and-procedures/epa-disclaimers"),
        "facilities": rows,
    }


def _render_index_body(payload: dict[str, Any]) -> str:
    rows = payload["facilities"]
    is_fictional = bool(payload.get("is_fictional_sample"))
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if is_fictional else ""
    cards: list[str] = []
    for rec in rows:
        cat = "violation" if "violation" in rec["compliance_status"].lower() and "no violation" not in rec["compliance_status"].lower() else (
            "unknown" if "unknown" in rec["compliance_status"].lower() else "no-violation"
        )
        loc = ", ".join(p for p in (rec.get("city"), rec.get("state")) if p) or "Location not reported"
        search_blob = " ".join([rec["registry_id"], rec["facility_name"], loc, rec["programs"], rec["compliance_status"]])
        if _is_fictional_record(rec, is_fictional):
            primary_action = '<span class="pill" aria-disabled="true">Live EPA ECHO link disabled (fictional fixture ID)</span>'
        else:
            primary_action = (
                f'<a class="primary-btn" href="{escape(_echo_report_url(rec["registry_id"]))}" '
                f'target="_blank" rel="noopener noreferrer">Open EPA ECHO Detailed Report</a>'
            )
        cards.append(
            f"""      <li class="record-card" data-record-card data-category="{escape(cat)}" data-search-text="{escape(search_blob)}">
        <div class="card-meta">
          <span class="pill">{escape(rec['compliance_status'])}</span>
          <span>Registry ID {escape(rec['registry_id'])}</span>
          <span>Programs: {escape(rec['programs'])}</span>
          <span>{escape(loc)}</span>
        </div>
        <h3 class="card-title"><a href="facilities/{escape(rec['registry_id'])}.html">{escape(rec['facility_name'])}</a></h3>
        <p class="card-desc">Last inspection: {escape(rec.get('last_inspection_date') or 'Not reported in snapshot')} · 5-year formal actions: {escape(_fmt_int(rec['formal_actions_5yr']))} · 5-year assessed penalties: {escape(_fmt_money(rec['total_penalties_5yr_usd']))}</p>
        <div class="card-actions">
          {primary_action}
          <a href="facilities/{escape(rec['registry_id'])}.html">Facility receipt &amp; SHA-256</a>
        </div>
      </li>"""
        )

    return f"""{banner}    <h1>EPA ECHO Environmental Compliance Snapshots</h1>
    <p class="lead">Inspect facility-level environmental programs, formal enforcement actions, and assessed penalties with explicit primary-source receipts.</p>

    <section class="coverage-banner caution" aria-label="Coverage limits and EPA disclaimer">
      <div class="coverage-stats">
        <span><strong>Dataset:</strong> {escape(payload['dataset_label'])}</span>
        <span><strong>Indexed facilities:</strong> {len(rows)}</span>
        <span><strong>Snapshot date:</strong> {escape(payload['last_updated'])}</span>
      </div>
      <p class="coverage-note"><strong>Disclaimer:</strong> {escape(payload['disclaimer'])} See <a href="{escape(payload['terms_url'])}" target="_blank" rel="noopener noreferrer">EPA disclaimers</a>.</p>
    </section>

    <section aria-label="In-browser search and filter">
      <div class="search-bar">
        <label class="skip-link" for="record-search">Search by facility name, Registry ID, state, or program</label>
        <input id="record-search" type="search" placeholder="Search by facility name, Registry ID, or program..." autocomplete="off">
        <select id="category-filter" aria-label="Filter by compliance status">
          <option value="all">All statuses</option>
          <option value="violation">Violation Identified</option>
          <option value="no-violation">No Violation Identified</option>
          <option value="unknown">Unknown / Not Reported</option>
        </select>
      </div>
      <p id="search-status" class="result-count">Showing {len(rows)} of {len(rows)} indexed records in this browser (no account required).</p>
      <div id="search-empty" class="empty-state" hidden><strong>No facility found in this snapshot matching your filter.</strong></div>
    </section>

    <ul class="card-list">
{chr(10).join(cards)}
    </ul>"""


def _render_detail_body(rec: dict[str, Any], *, is_fictional: bool = False) -> str:
    fict = _is_fictional_record(rec, is_fictional)
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if fict else ""
    if fict:
        action_html = '<span class="pill" aria-disabled="true">Live EPA ECHO link disabled (fictional fixture ID)</span>'
        source_url_text = "Disabled — fictional demonstration fixture (not a live EPA ECHO entity)"
    else:
        action_html = (
            f'<a class="primary-btn" href="{escape(_echo_report_url(rec["registry_id"]))}" '
            f'target="_blank" rel="noopener noreferrer">Open EPA ECHO Detailed Facility Report</a>'
        )
        source_url_text = str(rec["source_url"])
    return f"""{banner}    <p><a href="../index.html">&larr; Back to all EPA ECHO facilities</a></p>
    <h1>{escape(rec['facility_name'])} ({escape(rec['registry_id'])})</h1>
    <p class="lead">{escape(rec['compliance_status'])} · Programs: {escape(rec['programs'])} · NAICS: {escape(rec.get('naics_code') or 'Not reported')}</p>
    <article class="record-card">
      <p class="card-desc"><strong>Last inspection date:</strong> {escape(rec.get('last_inspection_date') or 'Not reported in snapshot')}</p>
      <p class="card-desc"><strong>Formal enforcement actions (5 yr):</strong> {escape(_fmt_int(rec['formal_actions_5yr']))}</p>
      <p class="card-desc"><strong>Assessed penalties (5 yr):</strong> {escape(_fmt_money(rec['total_penalties_5yr_usd']))}</p>
      <div class="card-actions">{action_html}</div>
      <details class="evidence-box">
        <summary>Source record &amp; provenance receipt</summary>
        <dl class="evidence-grid">
          <dt>Data origin</dt><dd>{escape(rec.get('data_origin') or DataOrigin.OFFICIAL_RECORD.value)}</dd>
          <dt>EPA Registry ID</dt><dd>{escape(rec['registry_id'])}</dd>
          <dt>Source URL</dt><dd>{escape(source_url_text)}</dd>
          <dt>Source locator</dt><dd>{escape(rec['locator'])}</dd>
          <dt>Snapshot SHA-256</dt><dd>{escape(rec['blob_sha256'])}</dd>
          <dt>Observed UTC</dt><dd>{escape(rec['observed_at'])}</dd>
        </dl>
      </details>
    </article>"""


def _render_methodology_body(payload: dict[str, Any]) -> str:
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if payload.get("is_fictional_sample") else ""
    return f"""{banner}    <h1>EPA ECHO Methodology &amp; Evidence Limits</h1>
    <section class="record-card">
      <h2>1. Informational compliance records</h2>
      <p>EPA ECHO aggregates inspection and enforcement bulletins across federal and delegated state programs (CAA, CWA, RCRA). It is not a formal legal compliance determination.</p>
      <h2>2. Missing penalties are never $0</h2>
      <p>Facilities with unreported inspection dates, action counts, or penalty totals render explicitly as <strong>Not reported in snapshot</strong> rather than <code>0</code> or <code>$0</code>.</p>
      <h2>3. Fail-closed ingestion</h2>
      <p><code>domains/epa_echo/loader/epa_echo.py</code> validates 12-digit EPA Registry IDs and holds snapshot replacement if previously recorded facilities vanish without reviewed withdrawal evidence.</p>
    </section>"""


def build_preview(*, out_dir: Path = DEFAULT_OUT, fixture_path: Path = DEFAULT_FIXTURE, dsn: str | None = None) -> dict[str, Any]:
    del dsn
    payload = load_from_fixture(fixture_path)

    def _populate(staging: Path) -> dict[str, Any]:
        fac_dir = staging / "facilities"
        fac_dir.mkdir(parents=True, exist_ok=True)
        copy_reader_assets(staging)

        (staging / "index.html").write_text(
            render_page(
                title="EPA ECHO Facility Compliance",
                site_name=SITE_NAME,
                site_tagline=SITE_TAGLINE,
                nav_items=[("Facilities", "index.html", True), ("Methodology & Limits", "methodology.html", False)],
                body_html=_render_index_body(payload),
                attribution_line=ATTRIBUTION_LINE,
            ),
            encoding="utf-8",
        )
        (staging / "methodology.html").write_text(
            render_page(
                title="Methodology & Limits",
                site_name=SITE_NAME,
                site_tagline=SITE_TAGLINE,
                nav_items=[("Facilities", "index.html", False), ("Methodology & Limits", "methodology.html", True)],
                body_html=_render_methodology_body(payload),
                attribution_line=ATTRIBUTION_LINE,
            ),
            encoding="utf-8",
        )
        for rec in payload["facilities"]:
            (fac_dir / f"{rec['registry_id']}.html").write_text(
                render_page(
                    title=f"EPA Facility {rec['registry_id']}",
                    site_name=SITE_NAME,
                    site_tagline=SITE_TAGLINE,
                    nav_items=[("Facilities", "../index.html", False), ("Methodology & Limits", "../methodology.html", False)],
                    body_html=_render_detail_body(rec, is_fictional=bool(payload.get("is_fictional_sample"))),
                    attribution_line=ATTRIBUTION_LINE,
                    asset_prefix="../assets",
                    home_href="../index.html",
                ),
                encoding="utf-8",
            )
        (staging / "facilities.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "epa_echo",
            "out_dir": str(out_dir),
            "dataset_mode": payload["dataset_mode"],
            "data_origin": payload["data_origin"],
            "is_fictional_sample": payload["is_fictional_sample"],
            "record_count": len(payload["facilities"]),
            "index_path": str(out_dir / "index.html"),
        }

    return atomic_publish_dir(out_dir, _populate, required_files=("index.html", "methodology.html", "facilities.json"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build static HTML preview for domains/epa_echo.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    summary = build_preview(out_dir=args.out, fixture_path=args.fixture)
    print(f"EPA ECHO preview built: {summary['record_count']} record(s) -> {summary['index_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
