"""Calm, accessible, responsive single-page web application template for ChatWith Government."""

from __future__ import annotations

import json
from typing import Any

from engine.reader.html_shell import escape


def _format_provider_badge(llm_status: dict[str, Any], *, api_offline: bool = False) -> tuple[str, str]:
    provider_mode = str(llm_status.get("provider_mode") or "offline_deterministic")
    model_name = str(llm_status.get("model_name") or "offline-deterministic")
    is_remote = bool(llm_status.get("is_remote") or llm_status.get("data_leaves_machine"))
    if is_remote:
        return (
            "badge-remote",
            f"Remote LLM ({provider_mode} · {model_name}) — Data leaves this machine",
        )
    if provider_mode == "local_llm":
        return (
            "badge-local",
            f"Local LLM ({model_name}) — Local model (private files stay on this machine)",
        )
    if api_offline:
        return (
            "badge-local",
            "Offline deterministic — Offline mode (all queries stay on this machine)",
        )
    return (
        "badge-local",
        "Offline deterministic — Local AI off (private files stay on this machine)",
    )


def render_app_html(
    initial_graph: dict[str, Any],
    initial_snapshot: dict[str, Any],
    *,
    csrf_token: str = "",
) -> str:
    graph_json = json.dumps(initial_graph, ensure_ascii=True).replace("</", "<\\/")
    snap_json = json.dumps(initial_snapshot, ensure_ascii=True).replace("</", "<\\/")
    csrf_json = json.dumps(csrf_token, ensure_ascii=True).replace("</", "<\\/")
    allow_demo = bool(initial_snapshot.get("allow_demo", False))
    llm_status = dict(initial_snapshot.get("llm_status") or {})
    api_tier = dict(initial_snapshot.get("api_tier") or {})
    api_mode = str(api_tier.get("mode") or "free")
    api_pinned = bool(api_tier.get("local_archive_pinned", False))
    api_offline = bool(api_tier.get("offline", False) or api_pinned)
    api_tier_badge = (
        "Pinned local archive (offline)"
        if api_pinned
        else (
            "Offline mode (local only)"
            if api_offline
            else (
                "Live API: Key configured (server-enforced depth)"
                if api_mode == "api_key_configured"
                else "Live API: Free tier (1-hop)"
            )
        )
    )
    badge_cls, badge_text = _format_provider_badge(llm_status, api_offline=api_offline)
    ask_note_html = (
        '<p class="example-note">Example investigation (--demo mode). The bill is real. The lobbying, donations and votes in this example are fictional.</p>'
        if allow_demo
        else (
            '<p class="lead">Pinned local archive active — all queries stay strictly on this computer.</p>'
            if api_pinned
            else (
                '<p class="lead">Offline mode active — questions stay strictly on this computer.</p>'
                if api_offline
                else '<p class="lead">Public questions query read-only records at <strong>chatwithcongress.com/api/v1</strong> (private BYOD files never leave this machine). Check <em>Private / local-only</em> below to keep a question strictly local, or open <a href="/explore">Explore connections</a>.</p>'
            )
        )
    )
    ask_default_val = (
        "Who tried to shape H.R. 1968, who gave campaign money, and how did lawmakers vote?"
        if allow_demo
        else ""
    )
    ask_placeholder = (
        "Ask a civic research question (e.g. 'Which lobbying filings cite 119-hr-1968?' or 'Boeing')"
    )
    flagship_link_html = (
        '<a class="action-btn" href="/api/v1/investigations/flagship" target="_blank" rel="noopener">Export example</a>'
        if allow_demo
        else '<a class="action-btn" href="/explore">Open Live Connection Map</a>'
    )
    graph_note_html = (
        '<p class="example-note">Example graph (--demo mode). Organizations, payments and connections are fictional.</p>'
        if allow_demo
        else '<p class="lead">Inspect your active investigation graph below, or open <a href="/explore">Explore connections</a> to traverse live public records at chatwithcongress.com/api/v1.</p>'
    )
    graph_nl_placeholder = (
        "Ask the graph (e.g. 'Show excluded links', 'Most central organizations', 'Path between Cascade and Jordan Rivera')..."
        if allow_demo
        else "Ask the graph (e.g. 'Show excluded links', 'Most central organizations')..."
    )
    compare_note_html = (
        '<p class="example-note">These are fictional examples (--demo mode). No campaign money is attributed to real people here.</p>'
        if allow_demo
        else '<p class="lead">Compare live public records and record reversible local decisions in <a href="/companies">Company review</a>, or inspect active session comparisons below.</p>'
    )
    examples_controls_html = (
        '<label><input id="record-examples" type="checkbox"> Search examples instead</label>'
        if allow_demo
        else ""
    )
    index_examples_btn_html = (
        '<button id="src-index-all-btn" class="action-btn" type="button">Load offline examples</button>'
        if allow_demo
        else ""
    )
    byod_default_content = (
        "vendor,date,amount\nNorthstar Consulting LLC,2026-01-15,500.00\nNorthstar Consulting LLC,2026-01-15,500.00\nNorthstar Technology Inc.,2026-01-15,500.00"
        if allow_demo
        else ""
    )
    watch_lead_html = (
        "The example below simulates a filing change (--demo mode). Requests stay in draft form."
        if allow_demo
        else "Draft local public-records requests, review saved watches, and submit plain-English public-record feedback into the 7-state Commons review queue."
    )
    watch_rerun_btn_html = (
        '<button id="watch-rerun-btn" class="primary-btn" type="button">Simulate Amended Filing &amp; Rerun Watch</button>'
        if allow_demo
        else ""
    )
    watch_rerun_js = (
        'var watchRerunBtn = document.getElementById("watch-rerun-btn");\n'
        '    if (watchRerunBtn) {\n'
        '      watchRerunBtn.addEventListener("click", function() {\n'
        '        postLocalJson("/api/local/watches/rerun", {})\n'
        '          .then(function() { return fetchJson("/api/local/state"); })\n'
        '          .then(renderWatchesAndPrr)\n'
        '          .catch(function(err) {\n'
        '            document.getElementById("watch-list").innerHTML = renderErrorHtml(err, "Watch rerun failed.");\n'
        '          });\n'
        '      });\n'
        '    }'
        if allow_demo
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="cw-csrf" content="{escape(csrf_token)}">
  <title>ChatWith Government — Open-Source Civic Investigation Platform</title>
  <link rel="stylesheet" href="/assets/reader.css">
  <link rel="stylesheet" href="/assets/graph.css">
  <script>
  (function() {{
    "use strict";
    window.__CW_CSRF__ = {csrf_json};
    if (typeof window.fetch === "function") {{
      var origFetch = window.fetch.bind(window);
      window.fetch = function(input, init) {{
        var url = typeof input === "string" ? input : (input && input.url ? input.url : "");
        var opts = init ? Object.assign({{}}, init) : {{}};
        var method = String(opts.method || (input && input.method) || "GET").toUpperCase();
        if (method === "POST" && url.indexOf("/api/local/") === 0) {{
          var hdrs = new Headers(opts.headers || {{}});
          if (!hdrs.has("X-ChatWith-CSRF") && window.__CW_CSRF__) {{
            hdrs.set("X-ChatWith-CSRF", window.__CW_CSRF__);
          }}
          if (!hdrs.has("Content-Type")) {{
            hdrs.set("Content-Type", "application/json");
          }}
          opts.headers = hdrs;
          if (opts.body === undefined) {{
            opts.body = "{{}}";
          }}
        }}
        return origFetch(input, opts);
      }};
    }}
  }})();
  </script>
  <style>
    .record-card, .coverage-note, .panel-grid > * {{ overflow-wrap:anywhere; min-width:0; }}
    .example-note {{ padding:.7rem .9rem; border-left:3px solid var(--caution-border); background:var(--caution-bg); color:var(--caution-ink); }}
    .error-banner {{ padding:.75rem .9rem; border-left:3px solid #b91c1c; background:#fef2f2; color:#991b1b; border-radius:6px; margin:0.5rem 0; }}
    .badge-local {{ background:#ecfdf5; color:#065f46; border:1px solid #10b981; font-weight:600; }}
    .badge-remote {{ background:#fef2f2; color:#991b1b; border:2px solid #dc2626; font-weight:700; }}
    #record-results {{ margin-top:.8rem; max-height:29rem; overflow:auto; }}
    #record-results:empty {{ display:none; }}
    .app-tabs {{ display:flex; flex-wrap:wrap; gap:0.45rem; margin:0.5rem 0 1.25rem; border-bottom:1px solid var(--rule); padding-bottom:0.65rem; }}
    .app-tab {{ appearance:none; border:1px solid var(--rule); background:var(--surface); color:var(--ink); font:inherit; font-weight:600; font-size:0.88rem; padding:0.48rem 0.85rem; border-radius:6px; cursor:pointer; min-height:2.4rem; }}
    .app-tab[aria-selected="true"] {{ background:var(--accent); color:var(--accent-ink); border-color:var(--accent); }}
    .panel-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(18rem, 1fr)); gap:1rem; }}
    .field-row {{ display:flex; flex-wrap:wrap; gap:0.6rem; margin:0.65rem 0; align-items:center; }}
    .field-row input[type="text"], .field-row input[type="search"], .field-row input[type="number"], .field-row textarea, .field-row select {{ flex:1; min-width:10rem; font:inherit; padding:0.55rem 0.75rem; border:1px solid var(--rule); border-radius:6px; background:var(--card); color:var(--ink); }}
    .field-group {{ display:flex; flex-direction:column; gap:0.2rem; flex:1; min-width:11rem; }}
    .field-group label {{ font-size:0.82rem; font-weight:600; }}
    .mono-out {{ background:var(--surface); border:1px solid var(--rule); border-radius:6px; padding:0.8rem; font-family:ui-monospace,Consolas,monospace; font-size:0.8rem; overflow:auto; max-height:22rem; white-space:pre-wrap; }}
    .pill-row {{ display:flex; flex-wrap:wrap; gap:0.4rem; margin:0.4rem 0; align-items:center; }}
    @media print {{ .site-header, .app-tabs, .action-btn, .primary-btn {{ display:none !important; }} }}
  </style>
</head>
<body>
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header class="site-header">
    <div class="container header-inner">
      <a class="brand" href="/">
        <span class="brand-title">ChatWith Government</span>
        <span class="brand-sub">Explore government records on this computer</span>
      </a>
      <nav class="nav-row" aria-label="Utility">
        <a href="/explore">Explore connections</a>
        <a href="/companies">Company review</a>
        <a href="/cases">Case files</a>
        <span id="api-tier-pill" class="pill badge-local">{escape(api_tier_badge)}</span>
        <a href="/llms.txt" target="_blank" rel="noopener">llms.txt</a>
        <a href="/api/v1/openapi.json" target="_blank" rel="noopener">Read-Only API</a>
        <button id="theme-toggle" class="theme-toggle" type="button" aria-pressed="false">Dark mode</button>
      </nav>
    </div>
  </header>

  <main id="main-content" class="container">
    <div class="app-tabs" role="tablist" aria-label="Workspace sections">
      <button class="app-tab" role="tab" data-panel="ask" aria-selected="true">1. Ask &amp; Investigate</button>
      <button class="app-tab" role="tab" data-panel="graph" aria-selected="false">2. Explore Graph (2D / 3D / Paths / Table)</button>
      <button class="app-tab" role="tab" data-panel="compare" aria-selected="false">3. Compare Groups</button>
      <button class="app-tab" role="tab" data-panel="sources" aria-selected="false">4. Government Data Library</button>
      <button class="app-tab" role="tab" data-panel="byod" aria-selected="false">5. Private Document Workbench</button>
      <button class="app-tab" role="tab" data-panel="watches" aria-selected="false">6. Commons, PRR &amp; Watches</button>
    </div>

    <!-- PANEL 1: ASK & INVESTIGATE -->
    <section id="panel-ask" role="tabpanel">
      <h1>Ask a Government Question</h1>
      {ask_note_html}
      <div class="record-card">
        <div class="field-row">
          <input id="ask-question" type="text" style="min-width:min(24rem,100%);" value="{escape(ask_default_val)}" placeholder="{escape(ask_placeholder)}" aria-label="Civic question">
          <button id="ask-run-btn" class="primary-btn" type="button">Investigate</button>
          <button id="open-library" class="action-btn" type="button">Search official records</button>
        </div>
        <div class="pill-row">
          <span id="llm-provider-badge" class="pill {badge_cls}" role="status" aria-live="polite">{escape(badge_text)}</span>
          <label><input id="opt-include-possible" type="checkbox" checked> Show possible connections separately from verified totals.</label>
          <label><input id="opt-private-byod" type="checkbox"> Private / local-only question (do not query chatwithcongress.com)</label>
          <button id="btn-print-summary" class="action-btn" type="button" onclick="window.print()">Print Summary</button>
          {flagship_link_html}
        </div>
      </div>

      <div id="ask-result-box" class="record-card" style="margin-top:1rem;"></div>
      <div id="ask-plan-box" class="record-card" style="margin-top:1rem;"></div>
    </section>

    <!-- PANEL 2: EXPLORE GRAPH -->
    <section id="panel-graph" role="tabpanel" hidden>
      <h1>Explore connections</h1>
      {graph_note_html}
      <p class="lead">Switch between 2D Graph, 3D Orbit, Evidence Paths, and Accessible Table. Click any connection to open its plain-language answer, limits, and original primary source.</p>

      <div class="record-card" style="margin-bottom:0.85rem;">
        <div class="field-row">
          <input id="graph-nl-input" type="search" placeholder="{escape(graph_nl_placeholder)}" aria-label="Natural language graph query">
          <button id="graph-nl-btn" class="primary-btn" type="button">Ask Graph</button>
        </div>
        <div id="graph-nl-result" class="coverage-note"></div>
      </div>

      <div class="graph-toolbar" role="region" aria-label="Graph controls">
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

      <div class="timeline-bar">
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
          <h2 style="margin-top:1rem;font-size:1.05rem;">Relationships in View</h2>
          <ul id="graph-edge-list" class="edge-list"></ul>
        </div>
        <aside id="graph-inspector" class="inspector-panel" aria-live="polite">
          <h2>Source &amp; Relationship Drawer</h2>
          <p class="coverage-note">Select any node or edge to inspect the plain answer, limits, four mandatory answers, and primary source.</p>
        </aside>
      </div>
    </section>

    <!-- PANEL 3: COMPARE GROUPS -->
    <section id="panel-compare" role="tabpanel" hidden>
      <h1>Are These Groups Connected?</h1>
      {compare_note_html}
      <p class="lead">A political action committee (PAC) raises and spends money to influence elections. A lobbying client is the group a lobbyist represents. Inspect every public comparison with no login required; only <strong>Verified</strong> links attribute dollars.</p>
      <div class="graph-toolbar">
        <div class="view-tabs">
          <button class="view-tab" data-cmp-tab="possible" aria-pressed="true">Possible</button>
          <button class="view-tab" data-cmp-tab="verified" aria-pressed="false">Verified</button>
          <button class="view-tab" data-cmp-tab="set_aside" aria-pressed="false">Set aside</button>
          <button class="view-tab" data-cmp-tab="all" aria-pressed="false">All</button>
        </div>
        <input id="cmp-search" type="search" placeholder="Search committee ID or organization..." style="padding:0.45rem 0.7rem;border:1px solid var(--rule);border-radius:6px;background:var(--card);color:var(--ink);">
      </div>
      <div id="cmp-results"></div>
    </section>

    <!-- PANEL 4: GOVERNMENT DATA LIBRARY -->
    <section id="panel-sources" role="tabpanel" hidden>
      <h1>Search government records</h1>
      <p class="lead">Search records saved on this computer. Refresh checks up to three federal notices and three drug recalls. Your search stays here.</p>
      <div class="record-card">
        <form id="record-form" class="field-row">
          <input id="record-search" type="search" maxlength="200" placeholder="Search words or a record number" aria-label="Search saved records">
          <button id="record-search-btn" class="primary-btn" type="submit">Search</button>
          <button id="record-refresh" class="action-btn" type="button">Refresh from agencies</button>
        </form>
        <div id="record-refresh-status" class="coverage-note" role="status"></div>
        {examples_controls_html}
        <div id="record-count" class="coverage-note" role="status"></div>
        <div id="record-results" class="card-list" aria-label="Search results"></div>
      </div>
      <h2>Browse 25 source descriptions</h2>
      <p>Each description explains what the source covers and its official public-record schedule.</p>
      <div class="record-card">
        <div class="field-row">
          <input id="src-search" type="search" placeholder="Find an agency, topic or place" aria-label="Search source descriptions">
          {index_examples_btn_html}
        </div>
        <div id="src-index-status" class="coverage-note" role="status"></div>
      </div>
      <div id="src-list" class="panel-grid" style="margin-top:1rem;"></div>
    </section>

    <!-- PANEL 5: PRIVATE DOCUMENT WORKBENCH (BYOD) -->
    <section id="panel-byod" role="tabpanel" hidden>
      <h1>Private Document Workbench (Local Only)</h1>
      <p class="lead">Choose a local file or paste a CSV/TSV/JSON/text table to screen privately on this computer. Missing amounts stay missing (never $0) and cardholder names are scrubbed.</p>
      <div class="record-card">
        <div class="field-row">
          <input id="byod-file-input" type="file" accept=".csv,.tsv,.json,.txt" aria-label="Choose local document file">
          <button id="byod-load-denver-btn" class="action-btn" type="button">Load real Denver open P-card sample</button>
        </div>
        <div class="field-row">
          <div class="field-group">
            <label for="byod-filename">Filename</label>
            <input id="byod-filename" type="text" value="municipal_spending.csv" aria-label="Filename">
          </div>
          <div class="field-group">
            <label for="byod-approval-limit">Approval Limit ($)</label>
            <input id="byod-approval-limit" type="number" step="0.01" min="0" placeholder="e.g. 50000" aria-label="Approval Limit ($)">
          </div>
          <div class="field-group">
            <label for="byod-fiscal-end-month">Fiscal End Month</label>
            <select id="byod-fiscal-end-month" aria-label="Fiscal End Month">
              <option value="">None (not set)</option>
              <option value="1">1 — January</option>
              <option value="2">2 — February</option>
              <option value="3">3 — March</option>
              <option value="4">4 — April</option>
              <option value="5">5 — May</option>
              <option value="6">6 — June</option>
              <option value="7">7 — July</option>
              <option value="8">8 — August</option>
              <option value="9">9 — September</option>
              <option value="10">10 — October</option>
              <option value="11">11 — November</option>
              <option value="12">12 — December</option>
            </select>
          </div>
          <div class="field-group">
            <label for="byod-layout">Accounting Layout</label>
            <select id="byod-layout" aria-label="Accounting Layout">
              <option value="standard" selected>standard</option>
              <option value="denver">denver</option>
              <option value="austin">austin</option>
            </select>
          </div>
        </div>
        <div class="field-row">
          <button id="byod-upload-btn" class="primary-btn" type="button">Save private copy &amp; screen</button>
        </div>
        <textarea id="byod-content" rows="6" placeholder="Click 'Load real Denver open P-card sample', choose a local file, or paste CSV/TSV rows (vendor,date,amount)..." style="width:100%;font-family:monospace;padding:0.5rem;border:1px solid var(--rule);border-radius:6px;background:var(--card);color:var(--ink);">{escape(byod_default_content)}</textarea>
        <div id="byod-output" class="mono-out" style="margin-top:0.75rem;">Ready for isolated local ingestion.</div>
      </div>
    </section>

    <!-- PANEL 6: COMMONS, PRR & WATCHES -->
    <section id="panel-watches" role="tabpanel" hidden>
      <h1>Commons Review Queue, Public Records Requests &amp; Watches</h1>
      <p class="lead">{escape(watch_lead_html)}</p>

      <div class="record-card" style="margin-bottom:1rem;" id="commons-drawer" aria-label="ChatWith Commons feedback">
        <h2 style="margin-top:0;">Contribute to ChatWith Commons (4 Plain-English Actions)</h2>
        <p class="coverage-note">Every submission enters the 7-state local review queue (<code>submitted</code> &rarr; <code>automatically_checked</code> &rarr; <code>possible_connection</code> &rarr; <code>verified_connection</code> / <code>disputed</code> / <code>rejected</code> / <code>withdrawn</code>) and is <strong>never auto-imported</strong> to production.</p>
        <div class="pill-row" role="group" aria-label="Commons action type" id="commons-action-buttons">
          <button type="button" class="action-btn" data-commons-action="add_source" aria-pressed="true">Add a source</button>
          <button type="button" class="action-btn" data-commons-action="suggest_connection" aria-pressed="false">Suggest a connection</button>
          <button type="button" class="action-btn" data-commons-action="correct_record" aria-pressed="false">Correct a record</button>
          <button type="button" class="action-btn" data-commons-action="challenge_finding" aria-pressed="false">Challenge a finding</button>
        </div>
        <div class="field-row">
          <div class="field-group">
            <label for="commons-source-url">Primary public-record HTTPS URL</label>
            <input id="commons-source-url" type="text" placeholder="https://www.congress.gov/... or https://www.fec.gov/...">
          </div>
          <div class="field-group">
            <label for="commons-date-type">Date type</label>
            <select id="commons-date-type">
              <option value="checked_date">Checked date</option>
              <option value="filing_date">Filing date</option>
              <option value="event_date">Event date</option>
              <option value="publication_date">Publication date</option>
            </select>
          </div>
        </div>
        <div class="field-row" id="commons-extra-source">
          <input id="commons-source-name" type="text" placeholder="Source name (e.g. State Open Checkbook)">
          <input id="commons-agency" type="text" placeholder="Agency or publisher">
        </div>
        <div class="field-row" id="commons-extra-connection" hidden>
          <input id="commons-from-entity" type="text" placeholder="From entity (e.g. pac:C00142711)">
          <input id="commons-to-entity" type="text" placeholder="To entity (e.g. lobbying:6597:108802)">
          <input id="commons-what" type="text" placeholder="What connects them (from the filing)">
          <input id="commons-when" type="text" placeholder="When (filing date or period)">
          <input id="commons-scope" type="text" placeholder="Scope limit (e.g. Filing record only; does not establish influence)">
        </div>
        <div class="field-row" id="commons-extra-target" hidden>
          <input id="commons-target-id" type="text" placeholder="Record or finding ID to correct or challenge">
        </div>
        <div class="field-row">
          <textarea id="commons-summary" rows="2" placeholder="Plain-English factual summary of what the primary record shows (avoid PII or accusations)..." style="width:100%;font:inherit;padding:0.5rem;border:1px solid var(--rule);border-radius:6px;background:var(--card);color:var(--ink);"></textarea>
        </div>
        <div class="field-row">
          <button id="commons-submit-btn" class="primary-btn" type="button">Submit to Local Review Queue</button>
          <span id="commons-status" class="coverage-note" role="status" aria-live="polite"></span>
        </div>
        <div id="commons-queue-list" style="margin-top:0.75rem;"></div>
      </div>

      <div class="panel-grid">
        <div class="record-card">
          <h2 style="margin-top:0;">Saved Watches &amp; Change Inbox</h2>
          {watch_rerun_btn_html}
          <div id="watch-list" style="margin-top:0.75rem;"></div>
        </div>
        <div class="record-card">
          <h2 style="margin-top:0;">Public Records Request Tracker</h2>
          <div class="field-row">
            <input id="prr-agency" type="text" placeholder="Agency name (e.g. City of Pittsburgh)" value="City of Pittsburgh Office of the Controller">
            <button id="prr-create-btn" class="action-btn" type="button">Create Draft (PA RTKL)</button>
          </div>
          <div id="prr-list" style="margin-top:0.75rem;"></div>
        </div>
      </div>
    </section>
  </main>

  <footer class="site-footer">
    <div class="container">
      <p><strong>Primary-source attribution:</strong> Open-source ChatWith Government platform (Apache 2.0). Missing data is never rendered as $0. Zero telemetry; private uploads stay local.</p>
    </div>
  </footer>

  <script id="graph-data" type="application/json">{graph_json}</script>
  <script id="app-snapshot" type="application/json">{snap_json}</script>
  <script src="/assets/reader.js" defer></script>
  <script src="/assets/graph.js" defer></script>
  <script src="/assets/library.js" defer></script>
  <script>
  (function() {{
    "use strict";
    var snap = JSON.parse(document.getElementById("app-snapshot").textContent || "{{}}");

    function esc(s) {{ return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;"); }}

    function getCsrfToken() {{
      var meta = document.querySelector('meta[name="cw-csrf"]');
      return (meta && meta.getAttribute("content")) || window.__CW_CSRF__ || "";
    }}

    function fetchJson(url, options) {{
      return fetch(url, options).then(function(r) {{
        return r.text().then(function(txt) {{
          var data = {{}};
          try {{ data = txt ? JSON.parse(txt) : {{}}; }} catch (_e) {{ data = {{ error: txt || ("HTTP " + r.status) }}; }}
          if (!r.ok) {{
            var err = new Error(data.error || ("Request failed (HTTP " + r.status + ")"));
            err.status = r.status;
            err.code = data.code || "";
            err.hint = data.hint || "";
            throw err;
          }}
          return data;
        }});
      }});
    }}

    function postLocalJson(url, payload) {{
      return fetchJson(url, {{
        method: "POST",
        headers: {{
          "Content-Type": "application/json",
          "X-ChatWith-CSRF": getCsrfToken()
        }},
        body: JSON.stringify(payload || {{}})
      }});
    }}

    function renderErrorHtml(err, fallback) {{
      var msg = (err && err.message) ? err.message : (fallback || "Request failed.");
      var hint = (err && err.hint) ? ("<div class=\\"coverage-note\\">" + esc(err.hint) + "</div>") : "";
      return "<div class=\\"error-banner\\" role=\\"alert\\"><strong>Error:</strong> " + esc(msg) + hint + "</div>";
    }}

    // Tabs
    var tabs = Array.prototype.slice.call(document.querySelectorAll(".app-tab"));
    tabs.forEach(function(btn) {{
      btn.addEventListener("click", function() {{
        var target = btn.getAttribute("data-panel");
        tabs.forEach(function(b) {{ b.setAttribute("aria-selected", b === btn ? "true" : "false"); }});
        ["ask","graph","compare","sources","byod","watches"].forEach(function(p) {{
          document.getElementById("panel-" + p).hidden = (p !== target);
        }});
      }});
    }});

    function renderActiveFinding(inv) {{
      var box = document.getElementById("ask-result-box");
      var f = (inv.findings || [])[0];
      if (!f) {{ box.innerHTML = "<p>No findings yet.</p>"; return; }}
      var ev = (inv.evaluations || [])[0] || {{}};
      var lims = (f.limitations || []).map(function(x) {{ return "<li>" + esc(x) + "</li>"; }}).join("");
      var contra = (f.contradictions || []).map(function(x) {{ return "<li>" + esc(x) + "</li>"; }}).join("") || "<li>None recorded.</li>";
      box.innerHTML =
        "<div class=\\"card-meta\\"><span class=\\"pill\\">" + esc(f.claim_kind) + " · " + esc(f.confidence) + "</span>" +
        "<span class=\\"pill\\">" + esc(f.level) + "</span><span>Evaluator: <strong>" + esc(ev.status || "checked") + "</strong></span></div>" +
        "<h2 style=\\"margin-top:0.35rem;\\">" + esc(f.title) + "</h2>" +
        "<p class=\\"card-desc\\">" + esc(f.summary) + "</p>" +
        "<h3>Key Limitations</h3><ul>" + lims + "</ul>" +
        "<h3>Conflicting Evidence &amp; Disagreements</h3><ul>" + contra + "</ul>" +
        "<p class=\\"coverage-note\\">Replay SHA-256: <code>" + esc(inv.replay_sha256 || "") + "</code> · Primary receipts: " + (f.receipts || []).length + "</p>";
    }}
    renderActiveFinding(snap.active_investigation || {{}});

    document.getElementById("open-library").onclick = function() {{
      document.querySelector('[data-panel="sources"]').click();
      document.getElementById("record-search").focus();
    }};

    // Ask button
    document.getElementById("ask-run-btn").addEventListener("click", function() {{
      var q = document.getElementById("ask-question").value;
      var incPoss = document.getElementById("opt-include-possible").checked;
      var privByodEl = document.getElementById("opt-private-byod");
      var isPrivate = Boolean(privByodEl && privByodEl.checked);
      document.getElementById("ask-result-box").textContent = isPrivate
        ? "Planning strictly local research (zero external calls)..."
        : "Checking records...";
      postLocalJson("/api/local/ask", {{ question: q, include_possible_paths: incPoss, contains_private_byod: isPrivate, local_only: isPrivate }})
        .then(function(data) {{
          if (data.method_result) {{
            data.method_result.replay_sha256 = data.method_result.replay_bundle.bundle_sha256;
            renderActiveFinding(data.method_result);
          }} else if (data.live_evidence && (data.live_evidence.mode === "bill_ambiguous" || data.live_evidence.mode === "bill_invalid")) {{
            var amb = data.live_evidence;
            var badgeText = amb.mode === "bill_invalid" ? "Invalid bill reference" : "Clarification needed";
            var suggHtml = (amb.suggested_ids || []).map(function(bid) {{
              return "<a class=\\"action-btn\\" style=\\"display:inline-block;text-decoration:none;margin-right:0.5rem;\\" href=\\"/explore#bill:" + esc(bid) + "\\">Open " + esc(bid.toUpperCase()) + " in Connection Map &rarr;</a>";
            }}).join("");
            document.getElementById("ask-result-box").innerHTML =
              "<div class=\\"card-meta\\"><span class=\\"pill badge-possible\\">" + badgeText + "</span><span>" + esc(amb.bill_citation) + "</span></div>" +
              "<p style=\\"margin:0.5rem 0;\\">" + esc(amb.message) + "</p>" +
              "<p class=\\"coverage-note\\">" + esc(amb.non_causality_notice) + "</p>" +
              "<p style=\\"margin:0.65rem 0 0;\\">" + suggHtml + "</p>";
          }} else if (data.live_evidence && data.live_evidence.mode === "bill_trace") {{
            var le = data.live_evidence;
            var bc = le.bill_counts || {{}};
            var renderEdgeList = function(list, badgeCls, badgeLabel) {{
              return (list || []).map(function(e) {{
                var urlHtml = (e.source_url && e.source_url.indexOf("https://") === 0)
                  ? " · <a href=\\"" + esc(e.source_url) + "\\" target=\\"_blank\\" rel=\\"noopener noreferrer\\">Primary source &nearr;</a>"
                  : "";
                return "<li class=\\"edge-list-item\\"><span class=\\"pill " + badgeCls + "\\">" + esc(badgeLabel) + "</span> <strong>" + esc(e.connection_what) + "</strong><div class=\\"coverage-note\\">" +
                  esc(e.connection_when) + urlHtml + "<br>" + esc(e.conclusion_scope) + "</div></li>";
              }}).join("");
            }};
            var verifiedList = le.verified_edges || le.edges || [];
            var uncertainList = le.uncertain_edges || [];
            var verifiedTotal = (le.verified_total != null) ? le.verified_total : verifiedList.length;
            var uncertainTotal = (le.uncertain_total != null) ? le.uncertain_total : uncertainList.length;
            var verifiedHeading = verifiedTotal > verifiedList.length
              ? "Verified public-record connections (showing " + esc(verifiedList.length) + " of " + esc(verifiedTotal) + " returned)"
              : "Verified public-record connections (" + esc(verifiedList.length) + ")";
            var uncertainHeading = uncertainTotal > uncertainList.length
              ? "Possible / unverified connections — separate from verified totals (showing " + esc(uncertainList.length) + " of " + esc(uncertainTotal) + " returned)"
              : "Possible / unverified connections — separate from verified totals (" + esc(uncertainList.length) + ")";
            var verifiedHtml = verifiedList.length
              ? "<h3>" + verifiedHeading + "</h3><ul class=\\"card-list\\">" + renderEdgeList(verifiedList, "badge-confirmed", "Verified") + "</ul>"
              : "<p class=\\"coverage-note\\">No verified direct connections returned in this preview.</p>";
            var uncertainHtml = uncertainList.length
              ? "<h3 style=\\"margin-top:0.85rem;\\">" + uncertainHeading + "</h3><ul class=\\"card-list\\">" + renderEdgeList(uncertainList, "badge-possible", "Possible / unverified") + "</ul>"
              : "";
            var truncatedNote = (le.truncated || (le.counts && le.counts.truncated))
              ? "<p class=\\"coverage-note\\" style=\\"margin-top:0.6rem;\\">Coverage warning: Upstream public-record results were truncated at the query limit; additional connections may exist outside the returned sample.</p>"
              : "";
            var excludedNote = le.excluded_edges_omitted
              ? "<p class=\\"coverage-note\\" style=\\"margin-top:0.6rem;\\">" + esc(le.excluded_edges_omitted) + " excluded/disproved connection(s) omitted from supported findings.</p>"
              : "";
            document.getElementById("ask-result-box").innerHTML =
              "<div class=\\"card-meta\\"><span class=\\"pill badge-confirmed\\">Live public records</span>" +
              "<span>" + esc(le.entity_id) + "</span>" +
              (bc.lobbying_clients != null ? "<span>" + esc(bc.lobbying_clients) + " lobbying clients</span>" : "") +
              (bc.linked_lobbying_pacs != null ? "<span>" + esc(bc.linked_lobbying_pacs) + " linked PACs</span>" : "") +
              "</div>" +
              "<h2 style=\\"margin:0.35rem 0;\\">" + esc(le.label) + "</h2>" +
              "<p class=\\"coverage-note\\">" + esc(le.non_causality_notice) + "</p>" +
              "<p style=\\"margin:0.6rem 0;\\"><a class=\\"primary-btn\\" style=\\"display:inline-block;text-decoration:none;\\" href=\\"" + esc(le.explore_url) + "\\">Open in Connection Map &rarr;</a></p>" +
              verifiedHtml + uncertainHtml + truncatedNote + excludedNote;
          }} else if (data.live_evidence && data.live_evidence.mode === "entity_search") {{
            var es = data.live_evidence;
            var resList = es.results || [];
            var resItems = resList.map(function(it) {{
              var srcHtml = (it.source_url && it.source_url.indexOf("https://") === 0)
                ? " · <a href=\\"" + esc(it.source_url) + "\\" target=\\"_blank\\" rel=\\"noopener noreferrer\\">Source &nearr;</a>"
                : "";
              return "<li class=\\"edge-list-item\\"><strong>" + esc(it.label) + "</strong> <span class=\\"pill\\">" + esc(it.kind) + "</span>" +
                "<div class=\\"coverage-note\\">" + esc(it.subtitle || it.entity_id) + " · <a href=\\"" + esc(it.explore_url) + "\\">Explore connections &rarr;</a>" + srcHtml + "</div></li>";
            }}).join("");
            document.getElementById("ask-result-box").innerHTML =
              "<div class=\\"card-meta\\"><span class=\\"pill badge-confirmed\\">Live public records</span><span>Query: " + esc(es.query) + "</span><span>" + esc(resList.length) + " match" + (resList.length === 1 ? "" : "es") + "</span></div>" +
              "<p class=\\"coverage-note\\" style=\\"margin:0.4rem 0;\\">" + esc(es.non_causality_notice) + "</p>" +
              (resList.length
                ? "<ul class=\\"card-list\\">" + resItems + "</ul>"
                : "<p style=\\"margin:0.5rem 0;\\">Checked live public records at chatwithcongress.com/api/v1 for <strong>" + esc(es.query) + "</strong> — 0 matching records found.</p>");
          }} else {{
            document.getElementById("ask-result-box").textContent = "No findings for this question. The plan below suggests where to look.";
          }}
          var tasks = (data.plan || []).map(function(t) {{
            return "<li><strong>" + esc(t.role_id) + "</strong> [" + esc(t.execution_mode) + " / " + esc(t.model_used) + " / " + esc(t.runtime_ms) + "ms]: " + esc(t.output_summary) + "</li>";
          }}).join("");
          var hasLiveLookup = Boolean(data.live_evidence && (data.live_evidence.mode === "bill_trace" || data.live_evidence.mode === "entity_search"));
          var bm = String(data.backend_mode || "offline_deterministic");
          var plannerModeLabel = bm === "offline_deterministic"
            ? "Offline Method Planner"
            : (bm === "local_openai_compatible" ? "Local AI Method Planner" : "Remote AI Method Planner");
          var planHeading = hasLiveLookup
            ? (plannerModeLabel + " &amp; Source Catalog Coverage")
            : "Research Coordinator Plan &amp; Independent Critic";
          var planIntro = data.planner_note
            ? "<p class=\\"coverage-note\\">" + esc(data.planner_note) + "</p>"
            : "";
          document.getElementById("ask-plan-box").innerHTML =
            "<h2 style=\\"margin-top:0;\\">" + planHeading + "</h2>" +
            planIntro +
            "<p><strong>Session:</strong> " + esc(data.session_status) + " · <strong>Method:</strong> <code>" + esc(data.selected_method_id || "discovery") + "</code> · <strong>Critic:</strong> " + esc((data.critic_review || {{}}).verdict) + "</p>" +
            "<p>" + esc(data.editorial_brief) + "</p><ul>" + tasks + "</ul>";
        }})
        .catch(function(err) {{
          document.getElementById("ask-result-box").innerHTML = renderErrorHtml(err, "Investigation request failed.");
        }});
    }});

    // Graph NL search
    document.getElementById("graph-nl-btn").addEventListener("click", function() {{
      var q = document.getElementById("graph-nl-input").value;
      postLocalJson("/api/local/graph/nl", {{ query: q }})
        .then(function(d) {{
          document.getElementById("graph-nl-result").textContent = "[" + d.intent + "] " + d.summary;
        }})
        .catch(function(err) {{
          document.getElementById("graph-nl-result").innerHTML = renderErrorHtml(err, "Graph query failed.");
        }});
    }});

    // Compare groups
    var cmpTab = "possible";
    function loadCompare() {{
      var q = document.getElementById("cmp-search").value || "";
      fetchJson("/api/v1/compare-groups?tab=" + encodeURIComponent(cmpTab) + "&query=" + encodeURIComponent(q))
        .then(function(data) {{
          var html = "<p class=\\"coverage-note\\">" + esc(data.notice) + " (" + data.count + " shown)</p><ul class=\\"card-list\\" style=\\"margin-top:0.75rem;\\">";
          (data.pairs || []).forEach(function(p) {{
            var badge = p.state === "confirmed" ? "badge-confirmed" : (p.state === "excluded" ? "badge-excluded" : "badge-possible");
            html += "<li class=\\"record-card\\"><div class=\\"card-meta\\"><span class=\\"pill " + badge + "\\">" + esc(p.public_label) + "</span>" +
              "<span>FEC " + esc(p.fec_committee_id) + "</span><span>LDA " + esc(p.lda_client_native_id) + "</span><span>Reviewed " + esc(p.review_date) + "</span></div>" +
              "<h3 class=\\"card-title\\">" + esc(p.fec_committee_name) + " &harr; " + esc(p.lda_client_name) + "</h3>" +
              "<p class=\\"card-desc\\">" + esc(p.reason) + "</p></li>";
          }});
          html += "</ul>";
          document.getElementById("cmp-results").innerHTML = html;
        }})
        .catch(function(err) {{
          document.getElementById("cmp-results").innerHTML = renderErrorHtml(err, "Could not load organization comparisons.");
        }});
    }}
    Array.prototype.slice.call(document.querySelectorAll("[data-cmp-tab]")).forEach(function(btn) {{
      btn.addEventListener("click", function() {{
        cmpTab = btn.getAttribute("data-cmp-tab");
        Array.prototype.slice.call(document.querySelectorAll("[data-cmp-tab]")).forEach(function(b) {{ b.setAttribute("aria-pressed", b === btn ? "true" : "false"); }});
        loadCompare();
      }});
    }});
    document.getElementById("cmp-search").addEventListener("input", loadCompare);
    loadCompare();

    // Examples link to existing public pages. Never pass a reader query or local file contents.
    const examplesBySource = new Map([
      ["congress_bills_votes", ["bills/119-HR-1", "Read the bill and see the votes"]],
      ["cbo", ["bills/119-HR-1", "See cost estimates for H.R. 1"]],
      ["senate_lda", ["bills/119-HR-1", "See who reported lobbying on H.R. 1"]],
      ["fec", ["C001047", "See a senator’s campaign finances"]],
      ["census_acs", ["J000299", "See income and poverty figures for a district"]],
      ["federal_register", ["comment-periods", "Find rules open for public comment"]],
      ["usaspending", ["lobbying/20744-127116", "See a federal award record"]]
    ]);
    function accessLabel(id) {{
      if (id === "icij_offshore_leaks") return "Import disabled";
      if (id === "fda_recalls" || id === "federal_register") return "Agency refresh available";
      if (id === "epa_echo") return "Local file import";
      if (id === "cbo" || id === "congress_bills_votes") return "Saved example";
      return "Fictional example";
    }}
    let sourceRequest = 0;
    function loadSources() {{
      var token = ++sourceRequest;
      var q = document.getElementById("src-search").value || "";
      fetchJson("/api/v1/sources?query=" + encodeURIComponent(q)).then(function(data) {{
        if (token !== sourceRequest) return;
        var cards = (data.sources || []).map(function(s) {{
          return "<article class=\\"record-card\\"><div class=\\"card-meta\\"><span class=\\"pill\\">" + esc(accessLabel(s.source_id)) + "</span><span>" + esc(s.jurisdiction) + "</span><span>" + "Publisher schedule · " + esc(s.refresh_cadence) + "</span></div>" +
            "<h3 class=\\"card-title\\">" + esc(s.name) + "</h3><p class=\\"coverage-note\\"><strong>Agency:</strong> " + esc(s.agency) + "</p>" +
            "<p class=\\"coverage-note\\" style=\\"margin-top:0.35rem;\\">" + esc((s.known_limitations || [])[0] || "") + "</p></article>";
        }}).join("");
        const list = document.getElementById("src-list");
        list.innerHTML = cards || "<p>No source descriptions match.</p>";
        data.sources.forEach(function(s, i) {{
          const example = examplesBySource.get(s.source_id);
          if (!example) return;
          const link = document.createElement("a");
          link.href = "https://chatwithcongress.com/congress/" + example[0];
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.className = "public-example";
          link.textContent = example[1] + " on ChatWith Congress";
          list.children[i].appendChild(link);
        }});
      }}).catch(function(err) {{
        if (token !== sourceRequest) return;
        document.getElementById("src-list").innerHTML = renderErrorHtml(err, "Could not load source catalog.");
      }});
    }}
    document.getElementById("src-search").addEventListener("input", loadSources);
    loadSources();

    // BYOD file picker
    var fileInput = document.getElementById("byod-file-input");
    if (fileInput) {{
      fileInput.addEventListener("change", function() {{
        var file = fileInput.files && fileInput.files[0];
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function() {{
          document.getElementById("byod-filename").value = file.name;
          document.getElementById("byod-content").value = String(reader.result || "");
          document.getElementById("byod-output").textContent = "Loaded local file '" + file.name + "' into browser workbench. Click 'Save private copy & screen' to analyze.";
        }};
        reader.onerror = function() {{
          document.getElementById("byod-output").textContent = "Error: Could not read selected file in browser.";
        }};
        reader.readAsText(file);
      }});
    }}

    // BYOD 1-click real Denver open P-card sample loader
    var denverBtn = document.getElementById("byod-load-denver-btn");
    if (denverBtn) {{
      denverBtn.addEventListener("click", function() {{
        document.getElementById("byod-output").textContent = "Loading Denver open P-card sample...";
        fetchJson("/api/local/samples/denver-pcard")
          .then(function(sample) {{
            document.getElementById("byod-filename").value = sample.filename || "real_denver_pcard_sample.csv";
            document.getElementById("byod-content").value = sample.content || "";
            document.getElementById("byod-layout").value = sample.layout || "denver";
            document.getElementById("byod-approval-limit").value = sample.approval_limit_usd || "50000";
            if (sample.fiscal_end_month) {{
              document.getElementById("byod-fiscal-end-month").value = String(sample.fiscal_end_month);
            }}
            document.getElementById("byod-output").textContent = "Loaded real Denver open P-card sample (layout=denver, approval_limit=$50,000). Click 'Save private copy & screen' to run.";
          }})
          .catch(function(err) {{
            document.getElementById("byod-output").textContent = "Sample unavailable: " + (err && err.message ? err.message : "Could not load Denver P-card sample.");
          }});
      }});
    }}

    // BYOD upload
    document.getElementById("byod-upload-btn").addEventListener("click", function() {{
      var limitVal = document.getElementById("byod-approval-limit").value.trim();
      var femVal = document.getElementById("byod-fiscal-end-month").value.trim();
      var layoutVal = document.getElementById("byod-layout").value.trim();
      var outEl = document.getElementById("byod-output");
      outEl.textContent = "Screening locally (zero cloud uploads)...";
      postLocalJson("/api/local/byod/upload", {{
        filename: document.getElementById("byod-filename").value,
        content: document.getElementById("byod-content").value,
        approval_limit_usd: limitVal || null,
        fiscal_end_month: femVal ? parseInt(femVal, 10) : null,
        layout: layoutVal || "standard"
      }})
        .then(function(d) {{
          var doc = d.document || {{}};
          var scr = d.spending_screen || null;
          var hasScreen = Boolean(scr && Array.isArray(scr.findings) && scr.findings.length > 0);
          var f0 = hasScreen ? scr.findings[0] : null;
          var m = (f0 && f0.metrics) ? f0.metrics : {{}};
          var leads = Array.isArray(m.leads) ? m.leads : [];
          var scrubbed = (m.scrubbed_person_columns || []).join(", ") || "none present";
          var statusPill = !hasScreen
            ? "<span class=\\"pill\\">Saved Locally — Spending Screen Unavailable</span>"
            : (leads.length > 0
              ? "<span class=\\"pill badge-confirmed\\">Offline Spending Screen Complete — " + esc(leads.length) + " Lead" + (leads.length === 1 ? "" : "s") + " Flagged</span>"
              : "<span class=\\"pill badge-confirmed\\">Offline Spending Screen Complete — 0 Leads</span>");
          var bodyHtml = !hasScreen
            ? "<p style=\\"margin:0.5rem 0;\\">Private copy saved locally with a SHA-256 receipt (zero cloud uploads). Automated spending screening was not run because this file is not a tabular spending sheet with screenable rows (for example, plain text or an empty CSV).</p>"
            : (
                "<h3 style=\\"margin:0.5rem 0 0.35rem;\\">" + esc(f0.title) + "</h3>" +
                "<p style=\\"margin:0 0 0.5rem;\\">" + esc(f0.summary) + "</p>" +
                "<p class=\\"coverage-note\\" style=\\"margin-bottom:0.65rem;\\">" +
                "<strong>Exact total:</strong> $" + esc(m.total_screened_usd != null ? m.total_screened_usd : "—") +
                " · <strong>Eligible txns:</strong> " + esc(m.transactions_screened != null ? m.transactions_screened : "—") +
                " · <strong>Collapsed lines:</strong> " + esc(m.rows_collapsed != null ? m.rows_collapsed : 0) +
                " · <strong>Missing omitted:</strong> " + esc(m.excluded_missing_amount != null ? m.excluded_missing_amount : 0) +
                " · <strong>PII scrubbed:</strong> " + esc(scrubbed) + "</p>" +
                (leads.length
                  ? leads.map(function(ld) {{
                      return "<div class=\\"edge-list-item\\">" +
                        "<div class=\\"card-meta\\"><span class=\\"pill badge-possible\\">" + esc(ld.rule) + "</span>" +
                        "<span><strong>" + esc(ld.vendor) + "</strong></span>" +
                        "<span>$" + esc(ld.total_usd_exact || ld.total_usd) + " (" + esc(ld.count) + " charges on " + esc(ld.date) + ")</span></div>" +
                        "<p class=\\"coverage-note\\" style=\\"margin:0.35rem 0 0.25rem;\\"><strong>Benign alternative:</strong> " + esc(ld.alternative_explanation) + "</p>" +
                        "<p class=\\"coverage-note\\" style=\\"margin:0;\\"><strong>Public-records question:</strong> " + esc(ld.records_question) + "</p></div>";
                    }}).join("")
                  : "<p class=\\"coverage-note\\">Screening completed with 0 automated research leads under the selected thresholds.</p>")
              );
          var summaryHtml =
            "<div style=\\"font-family:inherit;white-space:normal;\\">" +
            "<div class=\\"card-meta\\">" +
            statusPill +
            "<span>" + esc(doc.filename || "uploaded file") + "</span>" +
            "<span>SHA-256: <code>" + esc((doc.sha256 || "").slice(0, 16)) + "...</code></span></div>" +
            bodyHtml +
            "<details style=\\"margin-top:0.75rem;\\"><summary style=\\"cursor:pointer;font-weight:600;\\">View raw JSON &amp; full SHA-256 receipt</summary>" +
            "<pre style=\\"margin-top:0.5rem;overflow:auto;max-height:360px;font-family:monospace;font-size:0.82rem;white-space:pre-wrap;\\">" + esc(JSON.stringify(d, null, 2)) + "</pre></details>" +
            "</div>";
          outEl.innerHTML = summaryHtml;
        }})
        .catch(function(err) {{
          outEl.textContent = "Error: " + (err && err.message ? err.message : "BYOD upload failed.") + (err && err.hint ? "\\nHint: " + err.hint : "");
        }});
    }});

    // Watches & PRR
    function renderWatchesAndPrr(state) {{
      var wHtml = (state.saved_watches || []).map(function(w) {{
        return "<div class=\\"edge-list-item\\"><strong>" + esc(w.investigation_id) + "</strong> (rev " + esc(w.revision) + ")<div class=\\"coverage-note\\">" + esc(w.question) + "</div></div>";
      }}).join("");
      var inbox = (state.change_inbox || []).map(function(c) {{
        return "<div class=\\"coverage-banner caution\\"><strong>Rev " + esc(c.from_revision) + " &rarr; " + esc(c.to_revision) + ":</strong> " + esc((c.notifications || []).join(" ")) + "</div>";
      }}).join("");
      document.getElementById("watch-list").innerHTML = wHtml + inbox;

      var pHtml = (state.records_requests || []).map(function(r) {{
        return "<div class=\\"edge-list-item\\"><span class=\\"pill\\">" + esc(r.status) + "</span> <strong>" + esc(r.agency_name) + "</strong><div class=\\"coverage-note\\">" + esc(r.missing_question) +
          (r.statutory_due_date ? " · Due: " + esc(r.statutory_due_date) : " · Draft only (user controls sending)") + "</div></div>";
      }}).join("");
      document.getElementById("prr-list").innerHTML = pHtml;
    }}
    renderWatchesAndPrr(snap);

    {watch_rerun_js}

    // 4-Action Commons Feedback Drawer
    var commonsAction = "add_source";
    function updateCommonsFields() {{
      document.getElementById("commons-extra-source").hidden = (commonsAction !== "add_source");
      document.getElementById("commons-extra-connection").hidden = (commonsAction !== "suggest_connection");
      document.getElementById("commons-extra-target").hidden = (commonsAction !== "correct_record" && commonsAction !== "challenge_finding");
    }}
    Array.prototype.slice.call(document.querySelectorAll("[data-commons-action]")).forEach(function(btn) {{
      btn.addEventListener("click", function() {{
        commonsAction = btn.getAttribute("data-commons-action");
        Array.prototype.slice.call(document.querySelectorAll("[data-commons-action]")).forEach(function(b) {{
          b.setAttribute("aria-pressed", b === btn ? "true" : "false");
        }});
        updateCommonsFields();
      }});
    }});
    function loadCommonsQueue() {{
      fetchJson("/api/local/commons/queue").then(function(data) {{
        var items = data.items || [];
        var html = items.map(function(it) {{
          return "<div class=\\"edge-list-item\\"><span class=\\"pill\\">" + esc(it.state) + "</span> <strong>" + esc(it.action) + "</strong> · " +
            esc((it.payload && it.payload.summary) || "") +
            "<div class=\\"coverage-note\\">ID: <code>" + esc(it.id) + "</code> · Internal review only (never auto-imported)</div></div>";
        }}).join("");
        document.getElementById("commons-queue-list").innerHTML = html || "<p class=\\"coverage-note\\">No local Commons submissions yet.</p>";
      }}).catch(function() {{}});
    }}
    updateCommonsFields();
    loadCommonsQueue();
    var commonsBtn = document.getElementById("commons-submit-btn");
    if (commonsBtn) {{
      commonsBtn.addEventListener("click", function() {{
        var payload = {{
          action: commonsAction,
          source_url: document.getElementById("commons-source-url").value.trim(),
          date_type: document.getElementById("commons-date-type").value,
          summary: document.getElementById("commons-summary").value.trim()
        }};
        if (commonsAction === "add_source") {{
          payload.source_name = document.getElementById("commons-source-name").value.trim();
          payload.agency_or_publisher = document.getElementById("commons-agency").value.trim();
        }} else if (commonsAction === "suggest_connection") {{
          payload.from_entity = document.getElementById("commons-from-entity").value.trim();
          payload.to_entity = document.getElementById("commons-to-entity").value.trim();
          payload.connection_what = document.getElementById("commons-what").value.trim();
          payload.connection_when = document.getElementById("commons-when").value.trim();
          payload.conclusion_scope = document.getElementById("commons-scope").value.trim();
        }} else {{
          payload.target_record_id = document.getElementById("commons-target-id").value.trim();
        }}
        postLocalJson("/api/local/commons/submit", payload)
          .then(function(created) {{
            document.getElementById("commons-status").textContent = "Queued (" + created.state + ") — ID " + created.id;
            document.getElementById("commons-summary").value = "";
            loadCommonsQueue();
          }})
          .catch(function(err) {{
            document.getElementById("commons-status").innerHTML = renderErrorHtml(err, "Commons submission failed.");
          }});
      }});
    }}

    document.getElementById("prr-create-btn").addEventListener("click", function() {{
      postLocalJson("/api/local/prr/create", {{
        agency_name: document.getElementById("prr-agency").value,
        missing_question: "Underlying invoices for flagged municipal purchases",
        jurisdiction_rule_key: "pa_rtkl"
      }})
        .then(function() {{ return fetchJson("/api/local/state"); }})
        .then(renderWatchesAndPrr)
        .catch(function(err) {{
          document.getElementById("prr-list").innerHTML = renderErrorHtml(err, "Could not create draft records request.");
        }});
    }});
  }})();
  </script>
</body>
</html>
"""
