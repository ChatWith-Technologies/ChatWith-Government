#!/usr/bin/env python3
"""Build a standalone static HTML preview for domains/osha_inspections."""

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

from domains.osha_inspections.loader.osha_inspections import parse as parse_osha
from engine.loaders.common import atomic_publish_dir
from engine.reader.html_shell import copy_reader_assets, escape, render_page
from evidence.models import DataOrigin, FICTIONAL_WARNING

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "osha_inspections_sample.json"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "dist"
FICTIONAL_ACTIVITY_NRS = frozenset({"1742089", "1789412", "1795103"})

SITE_NAME = "OSHA Workplace Inspections Reader"
SITE_TAGLINE = "Workplace safety inspection & citation snapshots (offline demonstration preview)"
ATTRIBUTION_LINE = (
    "U.S. Department of Labor (OSHA Enforcement Data). Initial citations may be contested or amended. "
    "Open cases or unretrieved penalties are never rendered as $0."
)
FICTIONAL_BANNER_HTML = (
    '    <section class="coverage-banner caution" role="alert" aria-label="Fictional demonstration notice">\n'
    '      <p class="coverage-note"><strong>FICTIONAL DEMONSTRATION — NOT REAL GOVERNMENT RECORDS.</strong> '
    'These sample inspections use fabricated OSHA activity numbers for offline testing only. '
    'Live links to osha.gov are disabled so fictional IDs never collide with real establishments.</p>\n'
    '    </section>'
)


def _osha_url(activity_nr: str) -> str:
    return f"https://www.osha.gov/ords/imis/establishment.inspection_detail?id={activity_nr}"


def _fmt_money(v: float | None) -> str:
    return "Open / Not reported in snapshot" if v is None else f"${v:,.2f}"


def _fmt_int(v: int | None) -> str:
    return "Open / Not reported in snapshot" if v is None else str(v)


def _is_fictional_record(rec: dict[str, Any], payload_is_fictional: bool) -> bool:
    return payload_is_fictional or str(rec.get("activity_nr") or "") in FICTIONAL_ACTIVITY_NRS


def load_from_fixture(fixture_path: Path) -> dict[str, Any]:
    raw = fixture_path.read_bytes()
    blob_sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    meta = data.get("meta", {})
    rows = parse_osha(data, source_file=fixture_path.name)
    is_fictional = (
        fixture_path.resolve() == DEFAULT_FIXTURE.resolve()
        or str(meta.get("data_origin") or "").lower() == DataOrigin.FICTIONAL_EXAMPLE.value
        or bool(meta.get("is_fictional_sample"))
        or any(str(r.get("activity_nr") or "") in FICTIONAL_ACTIVITY_NRS for r in rows)
    )
    for r in rows:
        r["blob_sha256"] = blob_sha
        r["observed_at"] = meta.get("retrieved_at", "unknown")
        r["data_origin"] = DataOrigin.FICTIONAL_EXAMPLE.value if _is_fictional_record(r, is_fictional) else DataOrigin.OFFICIAL_RECORD.value
    rows.sort(key=lambda r: (r["open_date"], r["activity_nr"]), reverse=True)
    return {
        "dataset_mode": "fictional_osha_demo" if is_fictional else "official_osha_snapshot",
        "dataset_label": (
            "OSHA workplace inspections fictional demonstration sample (not real government records)"
            if is_fictional
            else "OSHA workplace inspections snapshot"
        ),
        "data_origin": DataOrigin.FICTIONAL_EXAMPLE.value if is_fictional else DataOrigin.OFFICIAL_RECORD.value,
        "is_fictional_sample": is_fictional,
        "fictional_warning": FICTIONAL_WARNING if is_fictional else None,
        "last_updated": meta.get("last_updated", "unknown"),
        "retrieved_at": meta.get("retrieved_at", "unknown"),
        "disclaimer": meta.get("disclaimer", ""),
        "terms_url": meta.get("terms_url", "https://www.dol.gov/general/aboutdol/website-policies"),
        "inspections": rows,
    }


def _render_index_body(payload: dict[str, Any]) -> str:
    rows = payload["inspections"]
    is_fictional = bool(payload.get("is_fictional_sample"))
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if is_fictional else ""
    cards: list[str] = []
    for rec in rows:
        cat = rec["insp_type"].lower().replace(" ", "-")
        loc = ", ".join(p for p in (rec.get("site_city"), rec.get("site_state")) if p) or "Location not reported"
        search_blob = " ".join([rec["activity_nr"], rec["estab_name"], loc, rec["insp_type"]])
        if _is_fictional_record(rec, is_fictional):
            primary_action = '<span class="pill" aria-disabled="true">Live OSHA link disabled (fictional fixture Activity ID)</span>'
        else:
            primary_action = (
                f'<a class="primary-btn" href="{escape(_osha_url(rec["activity_nr"]))}" '
                f'target="_blank" rel="noopener noreferrer">Open official OSHA Inspection #{escape(rec["activity_nr"])}</a>'
            )
        cards.append(
            f"""      <li class="record-card" data-record-card data-category="{escape(cat)}" data-search-text="{escape(search_blob)}">
        <div class="card-meta">
          <span class="pill">{escape(rec['insp_type'])}</span>
          <span>Activity #{escape(rec['activity_nr'])}</span>
          <span>Opened: <time datetime="{escape(rec['open_date'])}">{escape(rec['open_date'])}</time></span>
          <span>Closed: {escape(rec.get('close_case_date') or 'Open / not closed in snapshot')}</span>
        </div>
        <h3 class="card-title"><a href="inspections/{escape(rec['activity_nr'])}.html">{escape(rec['estab_name'])}</a></h3>
        <p class="card-desc">{escape(loc)} · Serious violations: {escape(_fmt_int(rec['serious_violations']))} · Current penalties: {escape(_fmt_money(rec['total_current_penalty_usd']))}</p>
        <div class="card-actions">
          {primary_action}
          <a href="inspections/{escape(rec['activity_nr'])}.html">Inspection receipt &amp; SHA-256</a>
        </div>
      </li>"""
        )

    return f"""{banner}    <h1>OSHA Workplace Safety Inspections</h1>
    <p class="lead">Inspect employer safety inspections, case close dates, and current penalties with full primary-source receipts.</p>

    <section class="coverage-banner caution" aria-label="Appeal caveat and coverage limits">
      <div class="coverage-stats">
        <span><strong>Dataset:</strong> {escape(payload['dataset_label'])}</span>
        <span><strong>Indexed inspections:</strong> {len(rows)}</span>
        <span><strong>Snapshot date:</strong> {escape(payload['last_updated'])}</span>
      </div>
      <p class="coverage-note"><strong>Caveat:</strong> {escape(payload['disclaimer'])} See <a href="{escape(payload['terms_url'])}" target="_blank" rel="noopener noreferrer">DOL policies</a>.</p>
    </section>

    <section aria-label="In-browser search and filter">
      <div class="search-bar">
        <label class="skip-link" for="record-search">Search by activity number, employer, city, or state</label>
        <input id="record-search" type="search" placeholder="Search by employer, activity number, or state..." autocomplete="off">
        <select id="category-filter" aria-label="Filter by inspection type">
          <option value="all">All inspection types</option>
          <option value="complaint">Complaint</option>
          <option value="planned">Planned</option>
          <option value="referral">Referral</option>
        </select>
      </div>
      <p id="search-status" class="result-count">Showing {len(rows)} of {len(rows)} indexed records in this browser (no account required).</p>
      <div id="search-empty" class="empty-state" hidden><strong>No inspection found in this snapshot matching your filter.</strong></div>
    </section>

    <ul class="card-list">
{chr(10).join(cards)}
    </ul>"""


def _render_detail_body(rec: dict[str, Any], *, is_fictional: bool = False) -> str:
    fict = _is_fictional_record(rec, is_fictional)
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if fict else ""
    if fict:
        action_html = '<span class="pill" aria-disabled="true">Live OSHA link disabled (fictional fixture Activity ID)</span>'
        source_url_text = "Disabled — fictional demonstration fixture (not a live OSHA establishment)"
    else:
        action_html = (
            f'<a class="primary-btn" href="{escape(_osha_url(rec["activity_nr"]))}" '
            f'target="_blank" rel="noopener noreferrer">Open official OSHA Record</a>'
        )
        source_url_text = str(rec["source_url"])
    return f"""{banner}    <p><a href="../index.html">&larr; Back to all OSHA inspections</a></p>
    <h1>Inspection #{escape(rec['activity_nr'])} — {escape(rec['estab_name'])}</h1>
    <p class="lead">{escape(rec['insp_type'])} · Opened {escape(rec['open_date'])} · Closed: {escape(rec.get('close_case_date') or 'Open / not closed in snapshot')}</p>
    <article class="record-card">
      <p class="card-desc"><strong>Serious violations:</strong> {escape(_fmt_int(rec['serious_violations']))}</p>
      <p class="card-desc"><strong>Total current penalty:</strong> {escape(_fmt_money(rec['total_current_penalty_usd']))}</p>
      <div class="card-actions">{action_html}</div>
      <details class="evidence-box">
        <summary>Source record &amp; provenance receipt</summary>
        <dl class="evidence-grid">
          <dt>Data origin</dt><dd>{escape(rec.get('data_origin') or DataOrigin.OFFICIAL_RECORD.value)}</dd>
          <dt>Activity number</dt><dd>{escape(rec['activity_nr'])}</dd>
          <dt>Source URL</dt><dd>{escape(source_url_text)}</dd>
          <dt>Source locator</dt><dd>{escape(rec['locator'])}</dd>
          <dt>Snapshot SHA-256</dt><dd>{escape(rec['blob_sha256'])}</dd>
          <dt>Observed UTC</dt><dd>{escape(rec['observed_at'])}</dd>
        </dl>
      </details>
    </article>"""


def _render_methodology_body(payload: dict[str, Any]) -> str:
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if payload.get("is_fictional_sample") else ""
    return f"""{banner}    <h1>OSHA Inspections Methodology &amp; Caveats</h1>
    <section class="record-card">
      <h2>1. Contested &amp; open cases</h2>
      <p>Initial OSHA citations may be contested, modified, or vacated on appeal. Open inspections without finalized counts render explicitly as <strong>Open / Not reported in snapshot</strong>, never <code>0</code> or <code>$0</code>.</p>
      <h2>2. Fail-closed ingestion</h2>
      <p><code>domains/osha_inspections/loader/osha_inspections.py</code> validates activity numbers, ISO dates, and refuses snapshot replacement if previously indexed cases disappear without reviewed withdrawal evidence.</p>
    </section>"""


def build_preview(*, out_dir: Path = DEFAULT_OUT, fixture_path: Path = DEFAULT_FIXTURE, dsn: str | None = None) -> dict[str, Any]:
    del dsn
    payload = load_from_fixture(fixture_path)

    def _populate(staging: Path) -> dict[str, Any]:
        insp_dir = staging / "inspections"
        insp_dir.mkdir(parents=True, exist_ok=True)
        copy_reader_assets(staging)

        (staging / "index.html").write_text(
            render_page(
                title="OSHA Workplace Inspections",
                site_name=SITE_NAME,
                site_tagline=SITE_TAGLINE,
                nav_items=[("Inspections", "index.html", True), ("Methodology & Limits", "methodology.html", False)],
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
                nav_items=[("Inspections", "index.html", False), ("Methodology & Limits", "methodology.html", True)],
                body_html=_render_methodology_body(payload),
                attribution_line=ATTRIBUTION_LINE,
            ),
            encoding="utf-8",
        )
        for rec in payload["inspections"]:
            (insp_dir / f"{rec['activity_nr']}.html").write_text(
                render_page(
                    title=f"OSHA Inspection {rec['activity_nr']}",
                    site_name=SITE_NAME,
                    site_tagline=SITE_TAGLINE,
                    nav_items=[("Inspections", "../index.html", False), ("Methodology & Limits", "../methodology.html", False)],
                    body_html=_render_detail_body(rec, is_fictional=bool(payload.get("is_fictional_sample"))),
                    attribution_line=ATTRIBUTION_LINE,
                    asset_prefix="../assets",
                    home_href="../index.html",
                ),
                encoding="utf-8",
            )
        (staging / "inspections.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "osha_inspections",
            "out_dir": str(out_dir),
            "dataset_mode": payload["dataset_mode"],
            "data_origin": payload["data_origin"],
            "is_fictional_sample": payload["is_fictional_sample"],
            "record_count": len(payload["inspections"]),
            "index_path": str(out_dir / "index.html"),
        }

    return atomic_publish_dir(out_dir, _populate, required_files=("index.html", "methodology.html", "inspections.json"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build static HTML preview for domains/osha_inspections.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    summary = build_preview(out_dir=args.out, fixture_path=args.fixture)
    print(f"OSHA preview built: {summary['record_count']} record(s) -> {summary['index_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
