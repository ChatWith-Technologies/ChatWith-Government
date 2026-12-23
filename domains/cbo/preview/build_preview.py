#!/usr/bin/env python3
"""Build a local static HTML preview for domains/cbo (CBO cost estimates reference pack).

Reads either:
  - the verified 119th Congress public sample (`domains/cbo/fixtures/verified_cbo_sample.json`), or
  - a local PostgreSQL database (`congress.cbo_cost_estimate`) when `--dsn` is provided.

Enforces ChatWith Evidence Standard rules fail-closed:
  - Allowed fields only (`title`, `description`, `published_at`, `url`, plus `bill_id`, `locator`, `blob_sha256`).
  - `budget_figures: false`: refuses synthesized dollar fields or parsed dollar figures.
  - Every estimate requires a valid `https://www.cbo.gov/` URL, ISO publication timestamp, and SHA-256 receipt.
  - Atomic rebuild into a fresh staging directory (eliminates stale orphan pages when records change).
  - Honest absence message: "No estimate found in this snapshot" (never $0, and never overclaiming CBO never published one).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.loaders.common import atomic_publish_dir, validate_sha256
from engine.reader.html_shell import copy_reader_assets, escape, render_page

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "verified_cbo_sample.json"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "dist"

BILL_ID_RE = re.compile(r"^[0-9]{1,3}-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-[1-9][0-9]{0,7}$")
CBO_URL_RE = re.compile(r"^https://www\.cbo\.gov/\S+$")
DOLLAR_SYNTHESIS_RE = re.compile(r"\$\s*[0-9]")

FORBIDDEN_BUDGET_KEYS = {
    "budget_impact",
    "estimated_cost",
    "cost_dollars",
    "deficit_impact",
    "ten_year_cost",
    "parsed_dollars",
}

BILL_TYPE_LABELS = {
    "hr": "H.R.",
    "s": "S.",
    "hjres": "H.J. Res.",
    "sjres": "S.J. Res.",
    "hconres": "H.Con.Res.",
    "sconres": "S.Con.Res.",
    "hres": "H.Res.",
    "sres": "S.Res.",
}

SITE_NAME = "CBO Cost Estimates Reader"
SITE_TAGLINE = "Reference agency pack (Congressional Budget Office, offline preview)"
ATTRIBUTION_LINE = (
    "Congressional Budget Office (cbo.gov) via U.S. Government Publishing Office BILLSTATUS XML. "
    "Titles, publication dates, version descriptions, and links are reproduced as published; "
    "cost figures remain on cbo.gov. No endorsement by CBO is implied."
)


def format_bill_label(bill_type: str, bill_number: int) -> str:
    prefix = BILL_TYPE_LABELS.get(bill_type.lower(), bill_type.upper())
    return f"{prefix} {bill_number}"


def chamber_for_bill_type(bill_type: str) -> str:
    return "house" if bill_type.lower().startswith("h") else "senate"


def congress_record_url(bill_id: str) -> str:
    parts = bill_id.split("-")
    return f"https://chatwithcongress.com/congress/bills/{parts[0]}-{parts[1].upper()}-{parts[2]}"


def format_iso_date(ts: str) -> str:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt.strftime("%Y-%m-%d")


def validate_estimate(row: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed validation enforcing primary-source links, SHA-256 receipts, and budget_figures: false."""
    forbidden = FORBIDDEN_BUDGET_KEYS.intersection(row.keys())
    if forbidden:
        raise ValueError(f"Policy violation (budget_figures: false): forbidden key(s) {sorted(forbidden)}")

    bill_id = str(row.get("bill_id") or "").strip().lower()
    if not BILL_ID_RE.fullmatch(bill_id):
        raise ValueError(f"Invalid canonical bill_id: {bill_id!r}")

    url = str(row.get("url") or "").strip()
    if not CBO_URL_RE.fullmatch(url):
        raise ValueError(f"{bill_id}: estimate url must start with https://www.cbo.gov/: {url!r}")

    published_at = str(row.get("published_at") or "").strip()
    try:
        datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{bill_id}: invalid published_at timestamp {published_at!r}") from exc

    title = str(row.get("title") or "").strip()
    if not title:
        raise ValueError(f"{bill_id}: missing estimate title")

    description = row.get("description")
    desc_clean = str(description).strip() if description is not None and str(description).strip() else None

    if DOLLAR_SYNTHESIS_RE.search(title) or (desc_clean and DOLLAR_SYNTHESIS_RE.search(desc_clean)):
        raise ValueError(f"{bill_id}: policy violation (budget_figures: false) -- dollar figure in card text")

    blob_sha256 = validate_sha256(str(row.get("blob_sha256") or ""), "blob_sha256")

    locator = str(row.get("locator") or "").strip()
    if not locator:
        raise ValueError(f"{bill_id}: empty source locator")

    parts = bill_id.split("-")
    congress = int(row.get("congress") or parts[0])
    bill_type = str(row.get("bill_type") or parts[1]).lower()
    bill_number = int(row.get("bill_number") or parts[2])
    ordinal = int(row.get("ordinal") or 1)
    observed_at = str(row.get("observed_at") or published_at).strip()

    return {
        "bill_id": bill_id,
        "ordinal": ordinal,
        "congress": congress,
        "bill_type": bill_type,
        "bill_number": bill_number,
        "bill_label": format_bill_label(bill_type, bill_number),
        "chamber": chamber_for_bill_type(bill_type),
        "published_at": published_at,
        "published_date": format_iso_date(published_at),
        "title": title,
        "description": desc_clean,
        "url": url,
        "observed_at": observed_at,
        "blob_sha256": blob_sha256,
        "locator": locator,
    }


def load_from_fixture(fixture_path: Path) -> dict[str, Any]:
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    estimates = [validate_estimate(r) for r in data.get("estimates", [])]
    estimates.sort(key=lambda r: (r["published_at"], r["bill_id"], r["ordinal"]), reverse=True)
    return {
        "dataset_mode": data.get("dataset_mode", "verified_public_sample"),
        "dataset_label": data.get("dataset_label", "Verified GPO BILLSTATUS sample"),
        "congress": data.get("congress", 119),
        "last_source_check": data.get("last_source_check", "unknown"),
        "source_origin": data.get("source_origin", "U.S. GPO BILLSTATUS bulk XML archives (govinfo.gov)"),
        "estimates": estimates,
        "unscored_bills": list(data.get("unscored_bills", [])),
    }


def load_from_postgres(dsn: str) -> dict[str, Any]:
    import psycopg

    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            """
            SELECT bill_id, ordinal, congress, bill_type, bill_number,
                   to_char(published_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS published_at,
                   title, description, url,
                   to_char(observed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS observed_at,
                   blob_sha256, locator
            FROM congress.cbo_cost_estimate
            ORDER BY published_at DESC, bill_id ASC, ordinal ASC
            """
        ).fetchall()

    estimates = [
        validate_estimate(
            {
                "bill_id": r[0],
                "ordinal": r[1],
                "congress": r[2],
                "bill_type": r[3],
                "bill_number": r[4],
                "published_at": r[5],
                "title": r[6],
                "description": r[7],
                "url": r[8],
                "observed_at": r[9],
                "blob_sha256": r[10],
                "locator": r[11],
            }
        )
        for r in rows
    ]
    latest_obs = max((e["observed_at"] for e in estimates), default="not_recorded")
    return {
        "dataset_mode": "local_postgres_cwv2",
        "dataset_label": "Local PostgreSQL cwv2 (congress.cbo_cost_estimate)",
        "congress": max((e["congress"] for e in estimates), default=119),
        "last_source_check": latest_obs,
        "source_origin": "Local PostgreSQL congress.cbo_cost_estimate loaded from GPO BILLSTATUS archives",
        "estimates": estimates,
        "unscored_bills": [],
    }


def _render_index_body(payload: dict[str, Any]) -> str:
    estimates = payload["estimates"]
    unscored = payload.get("unscored_bills", [])
    distinct_bills = len({e["bill_id"] for e in estimates})

    cards_html = []
    for est in estimates:
        search_blob = " ".join(
            [est["bill_id"], est["bill_label"], est["title"], est["description"] or "", est["chamber"], est["published_date"]]
        )
        version_text = est["description"] or "Version description not provided in upstream BILLSTATUS listing."
        cards_html.append(
            f"""      <li class="record-card" data-record-card data-category="{escape(est['chamber'])}" data-search-text="{escape(search_blob)}">
        <div class="card-meta">
          <span class="pill">{escape(est['bill_label'])}</span>
          <span>{escape(str(est['congress']))}th Congress · {escape(est['chamber'].title())}</span>
          <span>Published by CBO: <time datetime="{escape(est['published_at'])}">{escape(est['published_date'])}</time></span>
        </div>
        <h3 class="card-title"><a href="estimates/{escape(est['bill_id'])}.html">{escape(est['title'])}</a></h3>
        <p class="card-desc">{escape(version_text)}</p>
        <div class="card-actions">
          <a class="primary-btn" href="{escape(est['url'])}" target="_blank" rel="noopener noreferrer">Read official CBO estimate on cbo.gov</a>
          <a href="estimates/{escape(est['bill_id'])}.html">Bill CBO details &amp; receipt</a>
          <a href="{escape(congress_record_url(est['bill_id']))}" target="_blank" rel="noopener noreferrer">View bill on ChatWithCongress</a>
        </div>
      </li>"""
        )

    unscored_html = ""
    if unscored:
        unscored_items = []
        for item in unscored:
            unscored_items.append(
                f"""      <li class="record-card unscored">
        <div class="card-meta">
          <span class="pill unscored-pill">No estimate found in this snapshot</span>
          <span>{escape(item['bill_label'])} · {escape(str(item['congress']))}th Congress</span>
        </div>
        <h3 class="card-title">{escape(item['title'])}</h3>
        <p class="card-desc">{escape(item['explanation'])}</p>
        <div class="card-actions">
          <a href="{escape(congress_record_url(item['bill_id']))}" target="_blank" rel="noopener noreferrer">Check bill status on ChatWithCongress</a>
        </div>
      </li>"""
            )
        unscored_html = f"""
    <section aria-labelledby="unscored-heading">
      <h2 id="unscored-heading">Example un-scored bill in snapshot (Missing is never $0)</h2>
      <p class="lead">When a bill has no attached CBO listing in the indexed BILLSTATUS snapshot, the reader reports an explicit snapshot absence rather than $0.</p>
      <ul class="card-list">
{chr(10).join(unscored_items)}
      </ul>
    </section>"""

    return f"""    <h1>CBO Cost Estimates, in Context</h1>
    <p class="lead">Browse verified {escape(str(payload['congress']))}th Congress Congressional Budget Office cost estimates linked to bills, official CBO publications, and SHA-256 provenance receipts. Cost figures stay on cbo.gov — nothing is parsed or guessed from titles.</p>

    <section class="coverage-banner" aria-label="Source coverage and limits">
      <div class="coverage-stats">
        <span><strong>Dataset:</strong> {escape(payload['dataset_label'])}</span>
        <span><strong>Indexed estimates:</strong> {len(estimates)} across {distinct_bills} bill(s)</span>
        <span><strong>Last source check (UTC):</strong> {escape(payload['last_source_check'])}</span>
      </div>
      <p class="coverage-note"><strong>Scope &amp; limit:</strong> Only estimates attached to bills in GPO BILLSTATUS snapshots are listed here. Absence means <strong>No estimate found in this snapshot</strong> — it does not prove CBO never published a score, and it <strong>never means $0 cost</strong>. Read dollar tables directly on <a href="https://www.cbo.gov/cost-estimates" target="_blank" rel="noopener noreferrer">cbo.gov</a>.</p>
    </section>

    <section aria-label="In-browser search and filter">
      <div class="search-bar">
        <label class="skip-link" for="record-search">Search by bill number, title, or committee</label>
        <input id="record-search" type="search" placeholder="Search by bill number (e.g. H.R. 3633), title, or committee..." autocomplete="off">
        <label class="skip-link" for="category-filter">Filter by chamber</label>
        <select id="category-filter" aria-label="Filter by chamber">
          <option value="all">All chambers</option>
          <option value="house">House bills</option>
          <option value="senate">Senate bills</option>
        </select>
      </div>
      <p id="search-status" class="result-count">Showing {len(estimates)} of {len(estimates)} indexed records in this browser (no account required).</p>
      <div id="search-empty" class="empty-state" hidden>
        <strong>No estimate found in this snapshot matching your filter.</strong>
        <p>A zero-match search means no indexed estimate matched your filter — it does not mean a bill has $0 fiscal impact.</p>
      </div>
    </section>

    <section aria-labelledby="estimates-heading">
      <h2 id="estimates-heading">Indexed CBO Cost Estimates</h2>
      <ul class="card-list">
{chr(10).join(cards_html)}
      </ul>
    </section>{unscored_html}"""


def _render_bill_detail_body(bill_id: str, bill_estimates: list[dict[str, Any]], payload: dict[str, Any]) -> str:
    first = bill_estimates[0]
    cards = []
    for est in bill_estimates:
        version_text = est["description"] or "Version description not provided in upstream BILLSTATUS listing."
        cards.append(
            f"""      <article class="record-card">
        <div class="card-meta">
          <span class="pill">Estimate #{est['ordinal']}</span>
          <span>Published by CBO: <time datetime="{escape(est['published_at'])}">{escape(est['published_date'])}</time></span>
        </div>
        <h2 class="card-title">{escape(est['title'])}</h2>
        <p class="card-desc"><strong>Bill version covered:</strong> {escape(version_text)}</p>
        <p class="coverage-note">Per release policy (<code>budget_figures: false</code>), structured cost figures are not extracted from titles. Read the official tables directly on CBO's site.</p>
        <div class="card-actions" style="margin-top: 0.9rem;">
          <a class="primary-btn" href="{escape(est['url'])}" target="_blank" rel="noopener noreferrer">Open official CBO estimate on cbo.gov</a>
          <a href="{escape(congress_record_url(bill_id))}" target="_blank" rel="noopener noreferrer">Open bill record on ChatWithCongress</a>
        </div>
        <details class="evidence-box">
          <summary>Source record &amp; provenance receipt</summary>
          <dl class="evidence-grid">
            <dt>Canonical bill_id</dt><dd>{escape(est['bill_id'])}</dd>
            <dt>Official CBO URL</dt><dd>{escape(est['url'])}</dd>
            <dt>Published timestamp</dt><dd>{escape(est['published_at'])}</dd>
            <dt>Observed timestamp</dt><dd>{escape(est['observed_at'])}</dd>
            <dt>XML source locator</dt><dd>{escape(est['locator'])}</dd>
            <dt>Archive SHA-256</dt><dd>{escape(est['blob_sha256'])}</dd>
          </dl>
        </details>
      </article>"""
        )

    return f"""    <p><a href="../index.html">&larr; Back to all CBO cost estimates</a></p>
    <h1>{escape(first['bill_label'])} — CBO Cost Estimate Record</h1>
    <p class="lead">{escape(str(first['congress']))}th Congress · {escape(first['chamber'].title())} · {len(bill_estimates)} CBO estimate(s) in {escape(payload['dataset_label'])}.</p>
    <div class="card-list">
{chr(10).join(cards)}
    </div>"""


def _render_methodology_body(payload: dict[str, Any]) -> str:
    return f"""    <h1>Methodology, Coverage &amp; Evidence Standard</h1>
    <p class="lead">How this pack indexes Congressional Budget Office cost estimates without inventing numbers or hiding snapshot limits.</p>

    <section class="record-card">
      <h2>1. Primary source and update path</h2>
      <p>Records originate from GPO's official keyless <code>BILLSTATUS</code> bulk XML archives on <code>govinfo.gov</code>, carrying the exact <code>&lt;cboCostEstimates&gt;</code> entries attached to bills by Congress.gov. Every snapshot is checked by a fail-closed witness (<code>domains/cbo/loader/cbo_reports.py</code>) that holds replacement if previously covered bills or individual estimates vanish without reviewed withdrawal evidence.</p>

      <h2>2. Why dollar figures stay on cbo.gov</h2>
      <p>Under <code>budget_figures: false</code>, this reader displays only CBO's published title, publication date, bill version description, and direct <code>cbo.gov</code> link. We do not parse or guess dollar figures out of titles, because budget tables require CBO's full baseline assumptions and footnotes.</p>

      <h2>3. Absence in a snapshot is never $0</h2>
      <p>This feed only reflects estimates attached to bills inside GPO BILLSTATUS snapshots. If a bill does not appear here, it means <strong>No estimate found in this snapshot</strong> — it does not prove CBO never published a score, and it never means $0 fiscal impact.</p>

      <h2>4. Dataset receipt</h2>
      <dl class="evidence-grid">
        <dt>Dataset mode</dt><dd>{escape(payload['dataset_mode'])}</dd>
        <dt>Source origin</dt><dd>{escape(payload['source_origin'])}</dd>
        <dt>Last source check</dt><dd>{escape(payload['last_source_check'])}</dd>
        <dt>Indexed estimates</dt><dd>{len(payload['estimates'])}</dd>
      </dl>
    </section>"""


def build_preview(
    *,
    out_dir: Path = DEFAULT_OUT,
    fixture_path: Path = DEFAULT_FIXTURE,
    dsn: str | None = None,
) -> dict[str, Any]:
    payload = load_from_postgres(dsn) if dsn else load_from_fixture(fixture_path)

    def _populate(staging: Path) -> dict[str, Any]:
        estimates_dir = staging / "estimates"
        estimates_dir.mkdir(parents=True, exist_ok=True)
        copy_reader_assets(staging)

        index_html = render_page(
            title="119th Congress CBO Cost Estimates",
            site_name=SITE_NAME,
            site_tagline=SITE_TAGLINE,
            nav_items=[
                ("Estimates", "index.html", True),
                ("Methodology & Limits", "methodology.html", False),
                ("Live Congress Site", "https://chatwithcongress.com", False),
            ],
            body_html=_render_index_body(payload),
            attribution_line=ATTRIBUTION_LINE,
            asset_prefix="assets",
            home_href="index.html",
        )
        (staging / "index.html").write_text(index_html, encoding="utf-8")

        methodology_html = render_page(
            title="Methodology & Coverage Limits",
            site_name=SITE_NAME,
            site_tagline=SITE_TAGLINE,
            nav_items=[
                ("Estimates", "index.html", False),
                ("Methodology & Limits", "methodology.html", True),
                ("Live Congress Site", "https://chatwithcongress.com", False),
            ],
            body_html=_render_methodology_body(payload),
            attribution_line=ATTRIBUTION_LINE,
            asset_prefix="assets",
            home_href="index.html",
        )
        (staging / "methodology.html").write_text(methodology_html, encoding="utf-8")

        by_bill: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for est in payload["estimates"]:
            by_bill[est["bill_id"]].append(est)

        for bill_id, bill_estimates in sorted(by_bill.items()):
            detail_html = render_page(
                title=f"{bill_estimates[0]['bill_label']} CBO Cost Estimate",
                site_name=SITE_NAME,
                site_tagline=SITE_TAGLINE,
                nav_items=[
                    ("Estimates", "../index.html", False),
                    ("Methodology & Limits", "../methodology.html", False),
                    ("Live Congress Site", "https://chatwithcongress.com", False),
                ],
                body_html=_render_bill_detail_body(bill_id, bill_estimates, payload),
                attribution_line=ATTRIBUTION_LINE,
                asset_prefix="../assets",
                home_href="../index.html",
            )
            (estimates_dir / f"{bill_id}.html").write_text(detail_html, encoding="utf-8")

        (staging / "estimates.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "cbo",
            "out_dir": str(out_dir),
            "dataset_mode": payload["dataset_mode"],
            "record_count": len(payload["estimates"]),
            "detail_page_count": len(by_bill),
            "index_path": str(out_dir / "index.html"),
        }

    return atomic_publish_dir(out_dir, _populate, required_files=("index.html", "methodology.html", "estimates.json"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build local static HTML preview for domains/cbo.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE, help="Path to verified CBO sample JSON")
    parser.add_argument("--dsn", default=None, help="Optional PostgreSQL DSN to read local cwv2 rows")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory for static HTML preview")
    args = parser.parse_args(argv)

    summary = build_preview(out_dir=args.out, fixture_path=args.fixture, dsn=args.dsn)
    print(
        f"CBO preview built: {summary['record_count']} verified estimate(s) across "
        f"{summary['detail_page_count']} bill page(s) [{summary['dataset_mode']}] -> {summary['index_path']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
