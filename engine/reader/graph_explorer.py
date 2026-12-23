"""Static zero-dependency Interactive Knowledge Graph & Investigation Report Renderer.

Publishes an offline HTML5 bundle (index.html, graph.html, replay.json, assets/) using
atomic_publish_dir so users can inspect every finding, switch across all 3 graph views,
scrub the date timeline slider, filter confirmed/possible/excluded links, and verify
every primary-source receipt without accounts or external network access.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from engine.loaders.common import atomic_publish_dir
from engine.reader.html_shell import ASSETS_DIR, copy_reader_assets, escape, render_page
from investigations.runner import InvestigationResult


def _copy_graph_assets(staging: Path) -> None:
    copy_reader_assets(staging)
    assets_out = staging / "assets"
    for name in ("graph.css", "graph.js"):
        shutil.copy2(ASSETS_DIR / name, assets_out / name)


def _render_investigation_body(result: InvestigationResult) -> str:
    finding_blocks: list[str] = []
    for f, ev in zip(result.findings, result.evaluations):
        receipt_items = "".join(
            f"<li><a href=\"{escape(r.url)}\" target=\"_blank\" rel=\"noopener noreferrer\">{escape(r.label)}</a> "
            f"({escape(r.date_type)}: {escape(r.date)} · Scope: {escape(r.scope)} · "
            f"<code>SHA-256: {escape(r.blob_sha256[:16])}...</code>)</li>"
            for r in f.receipts
        )
        lim_items = "".join(f"<li>{escape(x)}</li>" for x in f.limitations)
        alt_items = "".join(f"<li>{escape(x)}</li>" for x in f.alternative_explanations)
        contra_items = "".join(f"<li>{escape(x)}</li>" for x in f.contradictions) or "<li>None recorded in this snapshot.</li>"
        uq_items = "".join(f"<li>{escape(x)}</li>" for x in f.unresolved_questions) or "<li>None recorded.</li>"

        finding_blocks.append(
            f"""    <article class="record-card">
      <div class="card-meta">
        <span class="pill">{escape(f.level.value)}</span>
        <span>Audience: {escape(f.level.audience)}</span>
        <span>Independent Evaluator: <strong>{escape(ev.status.upper())}</strong></span>
      </div>
      <h2 style="margin-top: 0.4rem;">{escape(f.title)}</h2>
      <p class="card-desc">{escape(f.summary)}</p>
      <h3>Primary-Source Receipts ({len(f.receipts)})</h3>
      <ul>{receipt_items}</ul>
      <h3>Explicit Limitations</h3>
      <ul>{lim_items}</ul>
      <h3>Alternative Explanations</h3>
      <ul>{alt_items}</ul>
      <h3>Conflicting Evidence</h3>
      <ul>{contra_items}</ul>
      <h3>Unresolved Questions</h3>
      <ul>{uq_items}</ul>
    </article>"""
        )

    gap_items = "".join(
        f"<li><strong>{escape(g['name'])}</strong> (<code>{escape(g['source_id'])}</code>, status: {escape(g['status'])})</li>"
        for g in result.coverage_gaps.get("missing_sources", [])
    ) or "<li>All required cataloged sources for this question are collected locally.</li>"

    return f"""    <h1>{escape(result.question)}</h1>
    <p class="lead">Method: <code>{escape(result.method_id)}</code> · Investigation ID: <code>{escape(result.investigation_id)}</code> · Replay SHA-256: <code>{escape(str(result.replay_bundle.get('bundle_sha256', ''))[:16])}...</code></p>

    <section class="coverage-banner" aria-label="Investigation controls">
      <div class="card-actions">
        <a class="primary-btn" href="graph.html">Open Interactive 3-View Knowledge Graph</a>
        <a href="replay.json">Download Verified Replay Bundle (JSON)</a>
      </div>
      <p class="coverage-note" style="margin-top: 0.65rem;">Every claim below is bounded by primary receipts, explicit date scopes, and independent fail-closed evaluation. Missing data is never rendered as $0.</p>
    </section>

    <section aria-label="Verified findings">
{chr(10).join(finding_blocks)}
    </section>

    <section class="record-card" style="margin-top: 1.25rem;">
      <h2 style="margin-top: 0;">Coverage Ledger &amp; Missing Sources</h2>
      <ul>{gap_items}</ul>
    </section>"""


def _render_graph_body(result: InvestigationResult) -> str:
    graph_json = json.dumps(result.graph.to_dict(), ensure_ascii=True).replace("</", "<\\/")
    return f"""    <link rel="stylesheet" href="assets/graph.css">
    <h1>Interactive Knowledge Graph Explorer</h1>
    <p class="lead">Switch between Government Record relationships, Investigation Evidence &amp; Contradictions, and Source Library connections. Click any edge to inspect all four mandatory evidence answers.</p>

    <div class="graph-toolbar" role="region" aria-label="Graph view, visualization mode, and relationship filters">
      <div class="view-tabs" role="group" aria-label="Graph views">
        <button class="view-tab" type="button" data-graph-view="record" aria-pressed="true">Government Records</button>
        <button class="view-tab" type="button" data-graph-view="investigation" aria-pressed="false">Evidence &amp; Contradictions</button>
        <button class="view-tab" type="button" data-graph-view="source" aria-pressed="false">Source Library</button>
      </div>
      <div class="mode-tabs" role="group" aria-label="Visualization mode">
        <button class="mode-tab" type="button" data-graph-mode="2d" aria-pressed="true">2D Graph</button>
        <button class="mode-tab" type="button" data-graph-mode="3d" aria-pressed="false">3D Orbit</button>
        <button class="mode-tab" type="button" data-graph-mode="paths" aria-pressed="false">Evidence Paths</button>
        <button class="mode-tab" type="button" data-graph-mode="table" aria-pressed="false">Accessible Table</button>
      </div>
      <div class="state-filters">
        <label><input id="filter-confirmed" type="checkbox" checked> Verified</label>
        <label><input id="filter-possible" type="checkbox" checked> Possible</label>
        <label><input id="filter-disputed" type="checkbox" checked> Disputed</label>
        <label><input id="filter-excluded" type="checkbox" checked> Set aside</label>
        <button id="demo-mode-toggle" class="action-btn" type="button" aria-pressed="false">Mask names (Demo)</button>
      </div>
    </div>

    <div class="timeline-bar" role="region" aria-label="Temporal date filter and search">
      <label for="graph-search"><strong>Filter:</strong></label>
      <input id="graph-search" type="search" placeholder="Filter entities..." style="padding:0.35rem 0.55rem;border:1px solid var(--rule);border-radius:6px;background:var(--card);color:var(--ink);">
      <label for="timeline-slider"><strong>Timeline:</strong></label>
      <input id="timeline-slider" type="range" min="0" max="0" step="1" value="0">
      <span id="timeline-label" class="pill">All recorded dates</span>
      <button id="timeline-play" class="action-btn" type="button">Replay timeline</button>
      <span id="graph-stats" class="coverage-note"></span>
    </div>

    <div class="graph-layout">
      <div class="graph-canvas-wrap">
        <svg id="graph-svg" class="graph-svg" viewBox="0 0 760 460" role="img" aria-label="Interactive 2D relationship graph"></svg>
        <canvas id="graph-3d-canvas" class="graph-3d-canvas" hidden aria-label="Interactive 3D orbit relationship graph"></canvas>
        <div id="graph-paths-wrap" hidden>
          <div class="path-controls">
            <select id="path-from" aria-label="Start entity"></select>
            <select id="path-to" aria-label="Target entity"></select>
            <button id="path-run" class="primary-btn" type="button">Find evidence path</button>
          </div>
          <div id="path-results"></div>
        </div>
        <div id="graph-table-wrap" hidden></div>
        <h2 style="margin-top: 1rem; font-size: 1.05rem;">Relationships in View</h2>
        <ul id="graph-edge-list" class="edge-list"></ul>
      </div>
      <aside id="graph-inspector" class="inspector-panel" aria-live="polite">
        <h2>Source &amp; Relationship Drawer</h2>
        <p class="coverage-note">Select any node or edge to inspect the plain answer, limits, four mandatory answers, and original primary record.</p>
      </aside>
    </div>

    <script id="graph-data" type="application/json">{graph_json}</script>
    <script src="assets/graph.js" defer></script>"""


def publish_investigation_preview(
    result: InvestigationResult,
    *,
    out_dir: Path,
    site_name: str = "ChatWith Investigations",
    attribution_line: str = "Primary government records (Congress.gov / GovInfo, Senate LDA, FEC, USAspending, EPA, OSHA, IRS). Missing data is never rendered as $0.",
) -> dict[str, Any]:
    """Atomically build standalone HTML report + interactive 3-view Knowledge Graph Explorer."""

    def _populate(staging: Path) -> dict[str, Any]:
        _copy_graph_assets(staging)
        index_html = render_page(
            title=f"Investigation: {result.method_id}",
            site_name=site_name,
            site_tagline="Open-source civic investigation report & verifiable evidence dossier",
            nav_items=[
                ("Investigation Report", "index.html", True),
                ("Knowledge Graph Explorer", "graph.html", False),
            ],
            body_html=_render_investigation_body(result),
            attribution_line=attribution_line,
            asset_prefix="assets",
            home_href="index.html",
        )
        (staging / "index.html").write_text(index_html, encoding="utf-8")

        graph_html = render_page(
            title=f"Knowledge Graph — {result.method_id}",
            site_name=site_name,
            site_tagline="Interactive 3-view temporal graph (Record, Evidence, Source Library)",
            nav_items=[
                ("Investigation Report", "index.html", False),
                ("Knowledge Graph Explorer", "graph.html", True),
            ],
            body_html=_render_graph_body(result),
            attribution_line=attribution_line,
            asset_prefix="assets",
            home_href="index.html",
        )
        (staging / "graph.html").write_text(graph_html, encoding="utf-8")
        (staging / "replay.json").write_text(
            json.dumps(result.replay_bundle, indent=2) + "\n",
            encoding="utf-8",
        )
        return {
            "domain": f"investigation:{result.method_id}",
            "out_dir": str(out_dir),
            "record_count": len(result.findings),
            "graph_nodes": len(result.graph.nodes()),
            "graph_edges": len(result.graph.edges()),
            "index_path": str(out_dir / "index.html"),
            "graph_path": str(out_dir / "graph.html"),
        }

    return atomic_publish_dir(
        out_dir,
        _populate,
        required_files=("index.html", "graph.html", "replay.json"),
    )
