#!/usr/bin/env python3
"""Build a standalone static HTML preview for domains/fda_recalls (non-Congress reference pack).

Demonstrates true multi-agency reuse of `engine/reader/` and `engine/loaders/common.py`
with zero Congress concepts (`bill_id`, `chamber`, or `chatwithcongress.com` links).
"""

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

from domains.fda_recalls.loader.fda_recalls import parse as parse_fda
from engine.loaders.common import atomic_publish_dir
from engine.reader.html_shell import copy_reader_assets, escape, render_page

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "openfda_drug_enforcement_sample.json"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "dist"

SITE_NAME = "FDA Drug Recalls Reader"
SITE_TAGLINE = "Non-Congress reference agency pack (openFDA Drug Enforcement, offline preview)"
ATTRIBUTION_LINE = (
    "U.S. Food and Drug Administration (openFDA Drug Enforcement API, CC0 1.0). "
    "Do not rely on openFDA to make decisions regarding medical care; always consult a health provider."
)


def _class_slug(classification: str) -> str:
    return classification.lower().replace(" ", "-")


def _fda_lookup_url(event_id: str) -> str:
    return f"https://www.accessdata.fda.gov/scripts/ires/?Event={event_id}"


def load_from_fixture(fixture_path: Path) -> dict[str, Any]:
    raw = fixture_path.read_bytes()
    blob_sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    meta = data.get("meta", {})
    rows = parse_fda(data, source_file=fixture_path.name)
    for r in rows:
        r["blob_sha256"] = blob_sha
        r["observed_at"] = meta.get("retrieved_at", "unknown")
    rows.sort(key=lambda r: (r["report_date"], r["recall_number"]), reverse=True)
    return {
        "dataset_mode": "verified_openfda_sample",
        "dataset_label": "Verified openFDA Drug Enforcement sample (Class I, II, III)",
        "last_updated": meta.get("last_updated", "unknown"),
        "retrieved_at": meta.get("retrieved_at", "unknown"),
        "disclaimer": meta.get("disclaimer", ""),
        "terms_url": meta.get("terms", "https://open.fda.gov/terms/"),
        "recalls": rows,
    }


def load_from_postgres(dsn: str) -> dict[str, Any]:
    import psycopg

    with psycopg.connect(dsn) as conn:
        rows_raw = conn.execute(
            """
            SELECT recall_number, event_id, classification, status,
                   to_char(report_date, 'YYYY-MM-DD') AS report_date,
                   to_char(recall_initiation_date, 'YYYY-MM-DD') AS recall_initiation_date,
                   recalling_firm, state, country, voluntary_mandated,
                   product_description, reason_for_recall, distribution_pattern,
                   source_url,
                   to_char(observed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS observed_at,
                   blob_sha256, locator
            FROM fda.drug_recall
            ORDER BY report_date DESC, recall_number ASC
            """
        ).fetchall()

    rows = [
        {
            "recall_number": r[0], "event_id": r[1], "classification": r[2], "status": r[3],
            "report_date": r[4], "recall_initiation_date": r[5], "recalling_firm": r[6],
            "state": r[7], "country": r[8], "voluntary_mandated": r[9],
            "product_description": r[10], "reason_for_recall": r[11], "distribution_pattern": r[12],
            "source_url": r[13], "observed_at": r[14], "blob_sha256": r[15], "locator": r[16],
        }
        for r in rows_raw
    ]
    latest_obs = max((r["observed_at"] for r in rows), default="not_recorded")
    return {
        "dataset_mode": "local_postgres_cwv2",
        "dataset_label": "Local PostgreSQL cwv2 (fda.drug_recall)",
        "last_updated": max((r["report_date"] for r in rows), default="unknown"),
        "retrieved_at": latest_obs,
        "disclaimer": "Do not rely on openFDA to make decisions regarding medical care.",
        "terms_url": "https://open.fda.gov/terms/",
        "recalls": rows,
    }


def _render_index_body(payload: dict[str, Any]) -> str:
    recalls = payload["recalls"]
    cards_html = []
    for rec in recalls:
        cat = _class_slug(rec["classification"])
        search_blob = " ".join(
            [
                rec["recall_number"],
                rec["event_id"],
                rec["classification"],
                rec["recalling_firm"],
                rec["product_description"],
                rec["reason_for_recall"],
                rec["state"] or "",
            ]
        )
        loc = ", ".join(p for p in (rec.get("state"), rec.get("country")) if p) or "Location not reported"
        cards_html.append(
            f"""      <li class="record-card" data-record-card data-category="{escape(cat)}" data-search-text="{escape(search_blob)}">
        <div class="card-meta">
          <span class="pill">{escape(rec['classification'])}</span>
          <span>Recall {escape(rec['recall_number'])} · {escape(rec['status'])}</span>
          <span>Report date: <time datetime="{escape(rec['report_date'])}">{escape(rec['report_date'])}</time></span>
          <span>{escape(loc)}</span>
        </div>
        <h3 class="card-title"><a href="recalls/{escape(rec['recall_number'])}.html">{escape(rec['recalling_firm'])}</a></h3>
        <p class="card-desc"><strong>Reason:</strong> {escape(rec['reason_for_recall'])}</p>
        <div class="card-actions">
          <a class="primary-btn" href="{escape(_fda_lookup_url(rec['event_id']))}" target="_blank" rel="noopener noreferrer">Open FDA Enforcement Event #{escape(rec['event_id'])}</a>
          <a href="recalls/{escape(rec['recall_number'])}.html">Recall details &amp; SHA-256 receipt</a>
        </div>
      </li>"""
        )

    return f"""    <h1>FDA Drug Recall Bulletins, in Context</h1>
    <p class="lead">Non-Congress agency reference pack built on the shared ChatWith Government engine. Filter official openFDA drug recall enforcement bulletins by hazard class, inspect exact primary-source receipts, and verify coverage limits.</p>

    <section class="coverage-banner caution" aria-label="Medical disclaimer and snapshot coverage">
      <div class="coverage-stats">
        <span><strong>Dataset:</strong> {escape(payload['dataset_label'])}</span>
        <span><strong>Indexed recalls:</strong> {len(recalls)}</span>
        <span><strong>openFDA last updated:</strong> {escape(payload['last_updated'])}</span>
        <span><strong>Snapshot retrieved (UTC):</strong> {escape(payload['retrieved_at'])}</span>
      </div>
      <p class="coverage-note"><strong>Disclaimer &amp; coverage limit:</strong> {escape(payload['disclaimer'])} Absence from this snapshot means <strong>No recall found in this snapshot</strong> — it never implies zero recalls or product safety. See <a href="{escape(payload['terms_url'])}" target="_blank" rel="noopener noreferrer">openFDA terms</a>.</p>
    </section>

    <section aria-label="In-browser search and filter">
      <div class="search-bar">
        <label class="skip-link" for="record-search">Search by recall number, firm, product, or reason</label>
        <input id="record-search" type="search" placeholder="Search by recall number (e.g. D-0189-2027), firm, or reason..." autocomplete="off">
        <label class="skip-link" for="category-filter">Filter by recall class</label>
        <select id="category-filter" aria-label="Filter by recall class">
          <option value="all">All recall classes</option>
          <option value="class-i">Class I (highest risk)</option>
          <option value="class-ii">Class II</option>
          <option value="class-iii">Class III</option>
        </select>
      </div>
      <p id="search-status" class="result-count">Showing {len(recalls)} of {len(recalls)} indexed records in this browser (no account required).</p>
      <div id="search-empty" class="empty-state" hidden>
        <strong>No recall found in this snapshot matching your filter.</strong>
        <p>Absence in a bounded snapshot never implies zero recalls or product safety. Always verify directly with FDA.</p>
      </div>
    </section>

    <section aria-labelledby="recalls-heading">
      <h2 id="recalls-heading">Indexed Enforcement Bulletins</h2>
      <ul class="card-list">
{chr(10).join(cards_html)}
      </ul>
    </section>"""


def _render_detail_body(rec: dict[str, Any]) -> str:
    return f"""    <p><a href="../index.html">&larr; Back to all FDA drug recall bulletins</a></p>
    <h1>{escape(rec['recall_number'])} — {escape(rec['recalling_firm'])}</h1>
    <p class="lead">{escape(rec['classification'])} · Status: {escape(rec['status'])} · Enforcement report date: {escape(rec['report_date'])}</p>

    <article class="record-card">
      <h2>Product Description</h2>
      <p class="card-desc">{escape(rec['product_description'])}</p>
      <h2>Reason for Recall</h2>
      <p class="card-desc">{escape(rec['reason_for_recall'])}</p>
      <p class="coverage-note"><strong>Distribution:</strong> {escape(rec.get('distribution_pattern') or 'Not reported in bulletin')}</p>
      <div class="card-actions" style="margin-top: 0.9rem;">
        <a class="primary-btn" href="{escape(_fda_lookup_url(rec['event_id']))}" target="_blank" rel="noopener noreferrer">Open official FDA Event #{escape(rec['event_id'])}</a>
      </div>
      <details class="evidence-box">
        <summary>Source record &amp; provenance receipt</summary>
        <dl class="evidence-grid">
          <dt>Recall number</dt><dd>{escape(rec['recall_number'])}</dd>
          <dt>FDA event ID</dt><dd>{escape(rec['event_id'])}</dd>
          <dt>Report date</dt><dd>{escape(rec['report_date'])}</dd>
          <dt>Initiation date</dt><dd>{escape(rec.get('recall_initiation_date') or 'Not reported')}</dd>
          <dt>API source URL</dt><dd>{escape(rec['source_url'])}</dd>
          <dt>Source locator</dt><dd>{escape(rec['locator'])}</dd>
          <dt>Snapshot SHA-256</dt><dd>{escape(rec['blob_sha256'])}</dd>
          <dt>Observed timestamp</dt><dd>{escape(rec['observed_at'])}</dd>
        </dl>
      </details>
    </article>"""


def _render_methodology_body(payload: dict[str, Any]) -> str:
    return f"""    <h1>Methodology, Recall Classes &amp; Coverage Limits</h1>
    <p class="lead">How this non-Congress domain pack ingests and verifies openFDA drug enforcement bulletins.</p>

    <section class="record-card">
      <h2>1. Primary source &amp; license</h2>
      <p>Data comes directly from the U.S. Food and Drug Administration's openFDA Drug Enforcement API (<code>https://api.fda.gov/drug/enforcement.json</code>), published under CC0 1.0 with mandatory medical-care disclaimer (<a href="{escape(payload['terms_url'])}" target="_blank" rel="noopener noreferrer">openFDA terms</a>).</p>

      <h2>2. Absence in a snapshot is never zero recalls</h2>
      <p>This pack indexes a bounded snapshot of FDA enforcement bulletins. If a drug or firm does not appear here, the reader states <strong>No recall found in this snapshot</strong> — it never implies zero recalls or product safety.</p>

      <h2>3. Fail-closed ingestion checks</h2>
      <p><code>domains/fda_recalls/loader/fda_recalls.py</code> validates recall ID format, allowed FDA hazard classes (Class I, II, III), YYYYMMDD dates, and holds snapshot replacement if previously recorded recalls disappear without reviewed withdrawal evidence.</p>
    </section>"""


def build_preview(
    *,
    out_dir: Path = DEFAULT_OUT,
    fixture_path: Path = DEFAULT_FIXTURE,
    dsn: str | None = None,
) -> dict[str, Any]:
    payload = load_from_postgres(dsn) if dsn else load_from_fixture(fixture_path)

    def _populate(staging: Path) -> dict[str, Any]:
        recalls_dir = staging / "recalls"
        recalls_dir.mkdir(parents=True, exist_ok=True)
        copy_reader_assets(staging)

        index_html = render_page(
            title="FDA Drug Recall Enforcement Bulletins",
            site_name=SITE_NAME,
            site_tagline=SITE_TAGLINE,
            nav_items=[
                ("Recalls", "index.html", True),
                ("Methodology & Limits", "methodology.html", False),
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
                ("Recalls", "index.html", False),
                ("Methodology & Limits", "methodology.html", True),
            ],
            body_html=_render_methodology_body(payload),
            attribution_line=ATTRIBUTION_LINE,
            asset_prefix="assets",
            home_href="index.html",
        )
        (staging / "methodology.html").write_text(methodology_html, encoding="utf-8")

        for rec in payload["recalls"]:
            detail_html = render_page(
                title=f"Recall {rec['recall_number']} — {rec['recalling_firm']}",
                site_name=SITE_NAME,
                site_tagline=SITE_TAGLINE,
                nav_items=[
                    ("Recalls", "../index.html", False),
                    ("Methodology & Limits", "../methodology.html", False),
                ],
                body_html=_render_detail_body(rec),
                attribution_line=ATTRIBUTION_LINE,
                asset_prefix="../assets",
                home_href="../index.html",
            )
            (recalls_dir / f"{rec['recall_number']}.html").write_text(detail_html, encoding="utf-8")

        (staging / "recalls.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "fda_recalls",
            "out_dir": str(out_dir),
            "dataset_mode": payload["dataset_mode"],
            "record_count": len(payload["recalls"]),
            "detail_page_count": len(payload["recalls"]),
            "index_path": str(out_dir / "index.html"),
        }

    return atomic_publish_dir(out_dir, _populate, required_files=("index.html", "methodology.html", "recalls.json"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build local static HTML preview for domains/fda_recalls.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--dsn", default=None)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    summary = build_preview(out_dir=args.out, fixture_path=args.fixture, dsn=args.dsn)
    print(
        f"FDA Recalls preview built: {summary['record_count']} verified bulletin(s) "
        f"[{summary['dataset_mode']}] -> {summary['index_path']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
