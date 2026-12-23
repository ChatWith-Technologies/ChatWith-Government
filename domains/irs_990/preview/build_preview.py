#!/usr/bin/env python3
"""Build a standalone static HTML preview for domains/irs_990."""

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

from domains.irs_990.loader.irs_990 import parse as parse_irs
from engine.loaders.common import atomic_publish_dir
from engine.reader.html_shell import copy_reader_assets, escape, render_page
from evidence.models import DataOrigin, FICTIONAL_WARNING

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "irs_990_sample.json"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "dist"
FICTIONAL_EINS = frozenset({"52-1842109", "47-3109822", "25-0965412"})

SITE_NAME = "IRS Form 990 Nonprofit Filings Reader"
SITE_TAGLINE = "Tax-exempt organization disclosures under IRC 6104 (offline demonstration preview)"
ATTRIBUTION_LINE = (
    "Internal Revenue Service (TEOS Form 990 Bulk Data under IRC 6104). "
    "Individual Schedule B donor PII is excluded; missing schedules are never rendered as $0."
)
FICTIONAL_BANNER_HTML = (
    '    <section class="coverage-banner caution" role="alert" aria-label="Fictional demonstration notice">\n'
    '      <p class="coverage-note"><strong>FICTIONAL DEMONSTRATION — NOT REAL GOVERNMENT RECORDS.</strong> '
    'These sample filings use fabricated EINs for offline testing only. '
    'Live links to apps.irs.gov are disabled so fictional EINs never collide with real nonprofits.</p>\n'
    '    </section>'
)


def _fmt_money(v: float | None) -> str:
    return "Not reported in snapshot" if v is None else f"${v:,.2f}"


def _teos_url(ein: str) -> str:
    clean_ein = ein.replace("-", "")
    return f"https://apps.irs.gov/app/eos/detailsPage?ein={clean_ein}"


def _is_fictional_record(rec: dict[str, Any], payload_is_fictional: bool) -> bool:
    return payload_is_fictional or str(rec.get("ein") or "") in FICTIONAL_EINS


def load_from_fixture(fixture_path: Path) -> dict[str, Any]:
    raw = fixture_path.read_bytes()
    blob_sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    meta = data.get("meta", {})
    rows = parse_irs(data, source_file=fixture_path.name)
    is_fictional = (
        fixture_path.resolve() == DEFAULT_FIXTURE.resolve()
        or str(meta.get("data_origin") or "").lower() == DataOrigin.FICTIONAL_EXAMPLE.value
        or bool(meta.get("is_fictional_sample"))
        or any(str(r.get("ein") or "") in FICTIONAL_EINS for r in rows)
    )
    for r in rows:
        r["blob_sha256"] = blob_sha
        r["observed_at"] = meta.get("retrieved_at", "unknown")
        r["data_origin"] = DataOrigin.FICTIONAL_EXAMPLE.value if _is_fictional_record(r, is_fictional) else DataOrigin.OFFICIAL_RECORD.value
    rows.sort(key=lambda r: (r["tax_period"], r["ein"]), reverse=True)
    return {
        "dataset_mode": "fictional_irs_990_demo" if is_fictional else "official_irs_990_snapshot",
        "dataset_label": (
            "IRS Form 990 fictional demonstration sample (not real government records; Schedule B PII excluded)"
            if is_fictional
            else "IRS Form 990 filings snapshot (Schedule B PII excluded)"
        ),
        "data_origin": DataOrigin.FICTIONAL_EXAMPLE.value if is_fictional else DataOrigin.OFFICIAL_RECORD.value,
        "is_fictional_sample": is_fictional,
        "fictional_warning": FICTIONAL_WARNING if is_fictional else None,
        "last_updated": meta.get("last_updated", "unknown"),
        "retrieved_at": meta.get("retrieved_at", "unknown"),
        "disclaimer": meta.get("disclaimer", ""),
        "terms_url": meta.get("terms_url", "https://www.irs.gov/privacy-disclosure/irs-privacy-policy"),
        "filings": rows,
    }


def _render_index_body(payload: dict[str, Any]) -> str:
    rows = payload["filings"]
    is_fictional = bool(payload.get("is_fictional_sample"))
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if is_fictional else ""
    cards: list[str] = []
    for rec in rows:
        cat = rec["return_type"].lower()
        search_blob = " ".join([rec["ein"], rec["organization_name"], rec["subsection_code"], rec.get("state") or ""])
        if _is_fictional_record(rec, is_fictional):
            primary_action = '<span class="pill" aria-disabled="true">Live IRS TEOS link disabled (fictional fixture EIN)</span>'
        else:
            primary_action = (
                f'<a class="primary-btn" href="{escape(_teos_url(rec["ein"]))}" '
                f'target="_blank" rel="noopener noreferrer">Open IRS TEOS Profile</a>'
            )
        cards.append(
            f"""      <li class="record-card" data-record-card data-category="{escape(cat)}" data-search-text="{escape(search_blob)}">
        <div class="card-meta">
          <span class="pill">Form {escape(rec['return_type'])}</span>
          <span>EIN {escape(rec['ein'])}</span>
          <span>{escape(rec['subsection_code'])}</span>
          <span>Tax period {escape(rec['tax_period'])} · {escape(rec.get('state') or 'State not reported')}</span>
        </div>
        <h3 class="card-title"><a href="filings/{escape(rec['filing_key'])}.html">{escape(rec['organization_name'])}</a></h3>
        <p class="card-desc">Revenue: {escape(_fmt_money(rec['total_revenue_usd']))} · Expenses: {escape(_fmt_money(rec['total_expenses_usd']))} · Net assets: {escape(_fmt_money(rec['net_assets_usd']))}</p>
        <div class="card-actions">
          {primary_action}
          <a href="filings/{escape(rec['filing_key'])}.html">Filing receipt &amp; SHA-256</a>
        </div>
      </li>"""
        )

    return f"""{banner}    <h1>IRS Form 990 Nonprofit Filings</h1>
    <p class="lead">Inspect organization-level tax-exempt disclosures by EIN, subsection, and tax period with full primary-source receipts.</p>

    <section class="coverage-banner caution" aria-label="Privacy and coverage limits">
      <div class="coverage-stats">
        <span><strong>Dataset:</strong> {escape(payload['dataset_label'])}</span>
        <span><strong>Indexed filings:</strong> {len(rows)}</span>
        <span><strong>Snapshot date:</strong> {escape(payload['last_updated'])}</span>
      </div>
      <p class="coverage-note"><strong>Disclosure limit:</strong> {escape(payload['disclaimer'])} See <a href="{escape(payload['terms_url'])}" target="_blank" rel="noopener noreferrer">IRS policies</a>.</p>
    </section>

    <section aria-label="In-browser search and filter">
      <div class="search-bar">
        <label class="skip-link" for="record-search">Search by EIN, nonprofit name, subsection, or state</label>
        <input id="record-search" type="search" placeholder="Search by EIN, organization name, or subsection..." autocomplete="off">
        <select id="category-filter" aria-label="Filter by return type">
          <option value="all">All Form 990 types</option>
          <option value="990">Form 990</option>
          <option value="990ez">Form 990-EZ</option>
          <option value="990pf">Form 990-PF</option>
        </select>
      </div>
      <p id="search-status" class="result-count">Showing {len(rows)} of {len(rows)} indexed records in this browser (no account required).</p>
      <div id="search-empty" class="empty-state" hidden><strong>No filing found in this snapshot matching your filter.</strong></div>
    </section>

    <ul class="card-list">
{chr(10).join(cards)}
    </ul>"""


def _render_detail_body(rec: dict[str, Any], *, is_fictional: bool = False) -> str:
    fict = _is_fictional_record(rec, is_fictional)
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if fict else ""
    if fict:
        action_html = '<span class="pill" aria-disabled="true">Live IRS TEOS link disabled (fictional fixture EIN)</span>'
        source_url_text = "Disabled — fictional demonstration fixture (not a live IRS entity)"
    else:
        action_html = (
            f'<a class="primary-btn" href="{escape(_teos_url(rec["ein"]))}" '
            f'target="_blank" rel="noopener noreferrer">Open IRS TEOS Organization Profile</a>'
        )
        source_url_text = str(rec["source_url"])
    return f"""{banner}    <p><a href="../index.html">&larr; Back to all IRS Form 990 filings</a></p>
    <h1>{escape(rec['organization_name'])} (EIN {escape(rec['ein'])})</h1>
    <p class="lead">Form {escape(rec['return_type'])} · {escape(rec['subsection_code'])} · Tax period {escape(rec['tax_period'])}</p>
    <article class="record-card">
      <p class="card-desc"><strong>Total revenue:</strong> {escape(_fmt_money(rec['total_revenue_usd']))}</p>
      <p class="card-desc"><strong>Total expenses:</strong> {escape(_fmt_money(rec['total_expenses_usd']))}</p>
      <p class="card-desc"><strong>Net assets:</strong> {escape(_fmt_money(rec['net_assets_usd']))}</p>
      <div class="card-actions">{action_html}</div>
      <details class="evidence-box">
        <summary>Source record &amp; provenance receipt</summary>
        <dl class="evidence-grid">
          <dt>Data origin</dt><dd>{escape(rec.get('data_origin') or DataOrigin.OFFICIAL_RECORD.value)}</dd>
          <dt>Filing key</dt><dd>{escape(rec['filing_key'])}</dd>
          <dt>EIN</dt><dd>{escape(rec['ein'])}</dd>
          <dt>Source URL</dt><dd>{escape(source_url_text)}</dd>
          <dt>Source locator</dt><dd>{escape(rec['locator'])}</dd>
          <dt>Snapshot SHA-256</dt><dd>{escape(rec['blob_sha256'])}</dd>
          <dt>Observed UTC</dt><dd>{escape(rec['observed_at'])}</dd>
        </dl>
      </details>
    </article>"""


def _render_methodology_body(payload: dict[str, Any]) -> str:
    banner = (FICTIONAL_BANNER_HTML + "\n\n") if payload.get("is_fictional_sample") else ""
    return f"""{banner}    <h1>IRS Form 990 Methodology &amp; Privacy Boundaries</h1>
    <section class="record-card">
      <h2>1. Schedule B PII strictly excluded</h2>
      <p>Individual donor names from Schedule B are non-public under IRC 6104. <code>domains/irs_990/loader/irs_990.py</code> fails closed if any input payload contains forbidden donor PII columns.</p>
      <h2>2. Missing schedules are never $0</h2>
      <p>Unreported expense or asset lines render explicitly as <strong>Not reported in snapshot</strong> rather than <code>$0</code>.</p>
    </section>"""


def build_preview(*, out_dir: Path = DEFAULT_OUT, fixture_path: Path = DEFAULT_FIXTURE, dsn: str | None = None) -> dict[str, Any]:
    del dsn
    payload = load_from_fixture(fixture_path)

    def _populate(staging: Path) -> dict[str, Any]:
        f_dir = staging / "filings"
        f_dir.mkdir(parents=True, exist_ok=True)
        copy_reader_assets(staging)

        (staging / "index.html").write_text(
            render_page(
                title="IRS Form 990 Nonprofit Filings",
                site_name=SITE_NAME,
                site_tagline=SITE_TAGLINE,
                nav_items=[("Filings", "index.html", True), ("Methodology & Limits", "methodology.html", False)],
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
                nav_items=[("Filings", "index.html", False), ("Methodology & Limits", "methodology.html", True)],
                body_html=_render_methodology_body(payload),
                attribution_line=ATTRIBUTION_LINE,
            ),
            encoding="utf-8",
        )
        for rec in payload["filings"]:
            (f_dir / f"{rec['filing_key']}.html").write_text(
                render_page(
                    title=f"IRS 990 {rec['filing_key']}",
                    site_name=SITE_NAME,
                    site_tagline=SITE_TAGLINE,
                    nav_items=[("Filings", "../index.html", False), ("Methodology & Limits", "../methodology.html", False)],
                    body_html=_render_detail_body(rec, is_fictional=bool(payload.get("is_fictional_sample"))),
                    attribution_line=ATTRIBUTION_LINE,
                    asset_prefix="../assets",
                    home_href="../index.html",
                ),
                encoding="utf-8",
            )
        (staging / "filings.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "irs_990",
            "out_dir": str(out_dir),
            "dataset_mode": payload["dataset_mode"],
            "data_origin": payload["data_origin"],
            "is_fictional_sample": payload["is_fictional_sample"],
            "record_count": len(payload["filings"]),
            "index_path": str(out_dir / "index.html"),
        }

    return atomic_publish_dir(out_dir, _populate, required_files=("index.html", "methodology.html", "filings.json"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build static HTML preview for domains/irs_990.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    summary = build_preview(out_dir=args.out, fixture_path=args.fixture)
    print(f"IRS 990 preview built: {summary['record_count']} record(s) -> {summary['index_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
