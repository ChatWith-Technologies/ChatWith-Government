/* ChatWith Government — Unified 2D / 3D / Mobile Path / Accessible Table Explorer
 * Zero external dependencies; works 100% offline.
 * Every relationship is keyed and selected strictly by stable `edge_id`.
 * Supports Demo Mode name masking, timeline animation, challenging a disputed edge, and keyboard Escape.
 */
(function () {
  "use strict";

  var dataEl = document.getElementById("graph-data");
  var svgEl = document.getElementById("graph-svg");
  var canvas3d = document.getElementById("graph-3d-canvas");
  var pathsWrap = document.getElementById("graph-paths-wrap");
  var tableWrap = document.getElementById("graph-table-wrap");
  var inspectorEl = document.getElementById("graph-inspector");
  var edgeListEl = document.getElementById("graph-edge-list");
  var statsEl = document.getElementById("graph-stats");
  var yearSlider = document.getElementById("timeline-slider");
  var yearLabel = document.getElementById("timeline-label");
  var playBtn = document.getElementById("timeline-play");
  var demoBtn = document.getElementById("demo-mode-toggle");
  var searchBox = document.getElementById("graph-search");
  var pathFromSel = document.getElementById("path-from");
  var pathToSel = document.getElementById("path-to");
  var pathRunBtn = document.getElementById("path-run");
  var pathOutEl = document.getElementById("path-results");

  if (!dataEl || !svgEl) return;

  var rawGraph = JSON.parse(dataEl.textContent || "{}");
  var allNodes = rawGraph.nodes || [];
  var allEdges = rawGraph.edges || [];
  var years = rawGraph.timeline_years || [];

  var currentView = allNodes.some(function (n) { return n.view === "record"; }) ? "record" : (allNodes[0] ? allNodes[0].view : "record");
  var currentMode = "2d"; // 2d | 3d | paths | table
  var selectedYearIndex = 0;
  var activeStates = { confirmed: true, possible: true, disputed: true, excluded: true };
  var demoMode = false;
  var hiddenNodes = {};
  var searchQuery = "";
  var selectedEdgeId = null;
  var selectedNodeId = null;
  var lastTriggerEl = null;
  var playTimer = null;

  // 3D orbit camera angles
  var rotY = 0.55;
  var rotX = 0.32;
  var dragging3d = false;
  var dragLast = { x: 0, y: 0 };

  var NODE_COLORS = {
    bill: "#007968",
    organization: "#1d4ed8",
    pac: "#9333ea",
    member: "#0f766e",
    contract: "#b45309",
    source: "#0369a1",
    finding: "#007968",
    evidence_record: "#2563eb",
    contradiction: "#b91c1c",
    question: "#b45309",
    epa_echo: "#15803d",
    osha_inspections: "#c2410c",
    irs_990: "#4338ca",
    lobbyist: "#be185d",
    bank: "#0e7490"
  };

  function esc(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Deterministic Demo Mode masking
  var demoMap = {};
  var demoCounts = {};
  function displayLabel(node) {
    if (!demoMode) return node.label;
    var redactTypes = { organization: "Organization", member: "Lawmaker", pac: "Committee", lobbyist: "Lobbyist", bank: "Bank", irs_990: "Nonprofit" };
    var pref = redactTypes[node.node_type];
    if (!pref) return node.label;
    if (!demoMap[node.node_id]) {
      demoCounts[pref] = (demoCounts[pref] || 0) + 1;
      demoMap[node.node_id] = pref + " " + demoCounts[pref] + " [Demo]";
    }
    return demoMap[node.node_id];
  }

  function displayText(str) {
    var out = String(str || "");
    if (!demoMode) return out;
    allNodes.forEach(function (n) {
      var masked = displayLabel(n);
      if (masked !== n.label && n.label && out.indexOf(n.label) !== -1) {
        out = out.split(n.label).join(masked);
      }
    });
    return out;
  }

  function edgeStateKey(edge) {
    return edge.disputed ? "disputed" : edge.state;
  }

  function edgePublicLabel(edge) {
    if (edge.disputed) return "Disputed";
    if (edge.state === "confirmed") return "Verified";
    if (edge.state === "possible") return "Possible";
    return "Set aside";
  }

  function edgeActiveForYear(edge, yearStr) {
    if (!yearStr) return true;
    if (!edge.valid_from && !edge.valid_to) return true;
    var yStart = yearStr + "-01-01";
    var yEnd = yearStr + "-12-31";
    if (edge.valid_from && edge.valid_from > yEnd) return false;
    if (edge.valid_to && edge.valid_to < yStart) return false;
    return true;
  }

  function filteredData() {
    var yearStr = selectedYearIndex > 0 ? String(years[selectedYearIndex - 1]) : null;
    var q = searchQuery.trim().toLowerCase();
    var viewNodes = allNodes.filter(function (n) {
      if (n.view !== currentView || hiddenNodes[n.node_id]) return false;
      if (!q) return true;
      return displayLabel(n).toLowerCase().indexOf(q) !== -1 || n.node_type.toLowerCase().indexOf(q) !== -1;
    });
    var nodeMap = {};
    viewNodes.forEach(function (n) { nodeMap[n.node_id] = n; });
    var viewEdges = allEdges.filter(function (e) {
      var stKey = edgeStateKey(e);
      return e.view === currentView &&
        activeStates[stKey] &&
        edgeActiveForYear(e, yearStr) &&
        nodeMap[e.source_id] &&
        nodeMap[e.target_id];
    });
    return { yearStr: yearStr, nodes: viewNodes, edges: viewEdges, nodeMap: nodeMap };
  }

  function renderInspectorEdge(edge, nodeMap) {
    var src = nodeMap[edge.source_id];
    var tgt = nodeMap[edge.target_id];
    var stKey = edgeStateKey(edge);
    inspectorEl.innerHTML =
      "<h2>Source &amp; Relationship Drawer</h2>" +
      "<p><span class=\"pill badge-" + esc(stKey) + "\">" + esc(edgePublicLabel(edge)) + "</span> " +
      "<strong>" + esc(src ? displayLabel(src) : edge.source_id) + "</strong> &rarr; " +
      "<strong>" + esc(tgt ? displayLabel(tgt) : edge.target_id) + "</strong></p>" +
      "<p class=\"card-desc\"><strong>Plain answer:</strong> " + esc(displayText(edge.connection_what)) + "</p>" +
      "<p class=\"coverage-note\"><strong>Important limit:</strong> " + esc(displayText(edge.conclusion_scope)) + "</p>" +
      "<div class=\"card-actions\" style=\"margin-top:0.65rem;\">" +
      "<a class=\"primary-btn\" href=\"" + esc(edge.source_record_url) + "\" target=\"_blank\" rel=\"noopener noreferrer\">Open original record</a>" +
      "<button id=\"challenge-edge-btn\" class=\"action-btn\" type=\"button\">" + (edge.disputed ? "Clear local challenge" : "Challenge match") + "</button>" +
      "</div>" +
      "<details class=\"evidence-box\" open><summary>Four mandatory answers &amp; provenance details</summary>" +
      "<dl class=\"qa-block\">" +
      "<dt>1. What connects these two things?</dt><dd>" + esc(displayText(edge.connection_what)) + "</dd>" +
      "<dt>2. When did the connection exist?</dt><dd>" + esc(edge.connection_when) + "</dd>" +
      "<dt>3. Original record, ID &amp; fingerprint</dt><dd>Edge ID: <code>" + esc(edge.edge_id) + "</code>" +
      (edge.passage_id ? "<br>Passage ID: <code>" + esc(edge.passage_id) + "</code>" : "") +
      (edge.receipt_sha256 ? "<br>SHA-256: <code>" + esc(edge.receipt_sha256.slice(0, 16)) + "...</code>" : "") + "</dd>" +
      "<dt>4. What can we conclude from it?</dt><dd>" + esc(displayText(edge.conclusion_scope)) + "</dd>" +
      "<dt>Relationship kind</dt><dd>" + esc(edge.edge_kind || "documented_relationship") + "</dd>" +
      (edge.dispute_note ? "<dt>Challenge note</dt><dd>" + esc(edge.dispute_note) + "</dd>" : "") +
      "</dl></details>";

    var chBtn = document.getElementById("challenge-edge-btn");
    if (chBtn) {
      chBtn.addEventListener("click", function () {
        edge.disputed = !edge.disputed;
        edge.dispute_note = edge.disputed ? "Challenged locally by investigator for independent verification." : null;
        renderInspectorEdge(edge, nodeMap);
        render();
      });
    }
  }

  function renderInspectorNode(node, connectedEdges) {
    inspectorEl.innerHTML =
      "<h2>Entity / Record Drawer</h2>" +
      "<p><span class=\"pill\">" + esc(node.node_type) + "</span> <strong>" + esc(displayLabel(node)) + "</strong></p>" +
      "<p class=\"coverage-note\">Visible connected relationships: " + connectedEdges.length + "</p>" +
      "<div class=\"card-actions\" style=\"margin-top:0.5rem;\">" +
      (node.source_url ? "<a class=\"primary-btn\" href=\"" + esc(node.source_url) + "\" target=\"_blank\" rel=\"noopener noreferrer\">Open primary source</a>" : "") +
      "<button id=\"hide-node-btn\" class=\"action-btn\" type=\"button\">Hide node</button>" +
      "</div>" +
      "<dl class=\"qa-block\"><dt>Node ID</dt><dd><code>" + esc(node.node_id) + "</code></dd></dl>";
    var hideBtn = document.getElementById("hide-node-btn");
    if (hideBtn) {
      hideBtn.addEventListener("click", function () {
        hiddenNodes[node.node_id] = true;
        selectedNodeId = null;
        render();
      });
    }
  }

  function render2D(data) {
    var W = 760, H = 460, cx = W / 2, cy = H / 2, rx = 270, ry = 175;
    var pos = {};
    data.nodes.forEach(function (n, idx) {
      if (data.nodes.length === 1) {
        pos[n.node_id] = { x: cx, y: cy };
      } else {
        var angle = (2 * Math.PI * idx) / data.nodes.length - Math.PI / 2;
        pos[n.node_id] = { x: Math.round(cx + rx * Math.cos(angle)), y: Math.round(cy + ry * Math.sin(angle)) };
      }
    });

    while (svgEl.firstChild) svgEl.removeChild(svgEl.firstChild);
    var NS = "http://www.w3.org/2000/svg";

    // Group parallel edges between same node pair so each stable edge_id curves distinctly!
    var pairCounts = {};
    data.edges.forEach(function (e) {
      var key = [e.source_id, e.target_id].sort().join("||");
      pairCounts[key] = (pairCounts[key] || 0) + 1;
    });
    var pairSeen = {};

    data.edges.forEach(function (edge) {
      var p1 = pos[edge.source_id];
      var p2 = pos[edge.target_id];
      var key = [edge.source_id, edge.target_id].sort().join("||");
      var idx = pairSeen[key] || 0;
      pairSeen[key] = idx + 1;
      var total = pairCounts[key];
      var offset = (idx - (total - 1) / 2) * 28;
      var mx = (p1.x + p2.x) / 2 - ((p2.y - p1.y) * offset) / 240;
      var my = (p1.y + p2.y) / 2 + ((p2.x - p1.x) * offset) / 240;

      var path = document.createElementNS(NS, "path");
      path.setAttribute("d", "M " + p1.x + " " + p1.y + " Q " + Math.round(mx) + " " + Math.round(my) + " " + p2.x + " " + p2.y);
      path.setAttribute("data-edge-id", edge.edge_id);
      path.setAttribute("class", "graph-edge state-" + edgeStateKey(edge) + (selectedEdgeId === edge.edge_id ? " selected" : ""));
      path.setAttribute("tabindex", "0");
      path.setAttribute("aria-label", edge.edge_id + ": " + displayText(edge.connection_what));
      var onSelect = function () {
        lastTriggerEl = path;
        selectedEdgeId = edge.edge_id;
        selectedNodeId = null;
        renderInspectorEdge(edge, data.nodeMap);
        render();
      };
      path.addEventListener("click", onSelect);
      path.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect(); } });
      svgEl.appendChild(path);
    });

    data.nodes.forEach(function (node) {
      var p = pos[node.node_id];
      var g = document.createElementNS(NS, "g");
      g.setAttribute("class", "graph-node" + (selectedNodeId === node.node_id ? " selected" : ""));
      g.setAttribute("transform", "translate(" + p.x + "," + p.y + ")");
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", displayLabel(node));

      var circle = document.createElementNS(NS, "circle");
      circle.setAttribute("r", "15");
      circle.setAttribute("fill", NODE_COLORS[node.node_type] || "#007968");
      circle.setAttribute("stroke", "#ffffff");
      g.appendChild(circle);

      var label = document.createElementNS(NS, "text");
      label.setAttribute("x", "0");
      label.setAttribute("y", "28");
      label.setAttribute("text-anchor", "middle");
      var lbl = displayLabel(node);
      label.textContent = lbl.length > 26 ? lbl.slice(0, 24) + "..." : lbl;
      g.appendChild(label);

      var onNode = function () {
        lastTriggerEl = g;
        selectedNodeId = node.node_id;
        selectedEdgeId = null;
        var conn = data.edges.filter(function (e) { return e.source_id === node.node_id || e.target_id === node.node_id; });
        renderInspectorNode(node, conn);
        render();
      };
      g.addEventListener("click", onNode);
      g.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onNode(); } });
      svgEl.appendChild(g);
    });
  }

  function render3D(data) {
    if (!canvas3d) return;
    var ctx = canvas3d.getContext("2d");
    var W = canvas3d.width = canvas3d.clientWidth || 760;
    var H = canvas3d.height = 460;
    ctx.clearRect(0, 0, W, H);

    // Fibonacci sphere 3D layout projected with rotX/rotY
    var pts = {};
    var n = Math.max(1, data.nodes.length);
    var R = 170;
    var golden = Math.PI * (3 - Math.sqrt(5));
    data.nodes.forEach(function (node, i) {
      var y = 1 - (i / Math.max(1, n - 1)) * 2;
      var rad = Math.sqrt(Math.max(0, 1 - y * y));
      var theta = golden * i;
      var x3 = Math.cos(theta) * rad * R;
      var y3 = y * R;
      var z3 = Math.sin(theta) * rad * R;
      // Rotate Y then X
      var xr = x3 * Math.cos(rotY) - z3 * Math.sin(rotY);
      var zr = x3 * Math.sin(rotY) + z3 * Math.cos(rotY);
      var yr = y3 * Math.cos(rotX) - zr * Math.sin(rotX);
      var zf = y3 * Math.sin(rotX) + zr * Math.cos(rotX);
      var scale = 420 / (420 + zf + 220);
      pts[node.node_id] = { x: W / 2 + xr * scale, y: H / 2 + yr * scale, z: zf, scale: scale, node: node };
    });

    // Draw edges
    data.edges.forEach(function (e) {
      var a = pts[e.source_id], b = pts[e.target_id];
      if (!a || !b) return;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.strokeStyle = e.disputed ? "#d97706" : (e.state === "confirmed" ? "#007968" : (e.state === "excluded" ? "#b91c1c" : "#865600"));
      ctx.lineWidth = selectedEdgeId === e.edge_id ? 3.5 : 1.75;
      ctx.setLineDash(e.state === "confirmed" && !e.disputed ? [] : [5, 4]);
      ctx.stroke();
    });
    ctx.setLineDash([]);

    // Draw nodes back-to-front
    var sorted = Object.keys(pts).map(function (k) { return pts[k]; }).sort(function (a, b) { return b.z - a.z; });
    sorted.forEach(function (p) {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 12 * p.scale + 4, 0, Math.PI * 2);
      ctx.fillStyle = NODE_COLORS[p.node.node_type] || "#007968";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--ink") || "#132d42";
      ctx.font = "600 " + Math.round(10 + 3 * p.scale) + "px sans-serif";
      ctx.textAlign = "center";
      var lbl = displayLabel(p.node);
      ctx.fillText(lbl.length > 22 ? lbl.slice(0, 20) + "..." : lbl, p.x, p.y + 22 * p.scale + 8);
    });
  }

  function renderPaths(data) {
    if (!pathFromSel || !pathToSel || !pathOutEl) return;
    var prevFrom = pathFromSel.value;
    var prevTo = pathToSel.value;
    pathFromSel.innerHTML = "";
    pathToSel.innerHTML = "";
    data.nodes.forEach(function (n) {
      var o1 = document.createElement("option"); o1.value = n.node_id; o1.textContent = displayLabel(n);
      var o2 = document.createElement("option"); o2.value = n.node_id; o2.textContent = displayLabel(n);
      pathFromSel.appendChild(o1); pathToSel.appendChild(o2);
    });
    if (prevFrom && data.nodeMap[prevFrom]) pathFromSel.value = prevFrom;
    if (prevTo && data.nodeMap[prevTo]) pathToSel.value = prevTo;
    else if (data.nodes.length > 1) pathToSel.value = data.nodes[data.nodes.length - 1].node_id;

    // BFS shortest positive path (never traverses Set aside / excluded edges!)
    var start = pathFromSel.value, end = pathToSel.value;
    var adj = {};
    data.edges.forEach(function (e) {
      if (e.state === "excluded") return;
      (adj[e.source_id] = adj[e.source_id] || []).push({ to: e.target_id, dir: "forward", edge: e });
      (adj[e.target_id] = adj[e.target_id] || []).push({ to: e.source_id, dir: "reverse", edge: e });
    });
    var queue = [[{ id: start, step: null }]];
    var seen = {}; seen[start] = true;
    var found = null;
    while (queue.length && !found) {
      var cur = queue.shift();
      var last = cur[cur.length - 1].id;
      if (last === end && cur.length > 1) { found = cur; break; }
      if (cur.length >= 6) continue;
      (adj[last] || []).forEach(function (nb) {
        if (!seen[nb.to]) {
          seen[nb.to] = true;
          queue.push(cur.concat([{ id: nb.to, step: nb }]));
        }
      });
    }
    if (!found) {
      pathOutEl.innerHTML = "<div class=\"empty-state\">No verified or possible path connects these two items under current filters (excluded links are never traversed).</div>";
    } else {
      var weakest = "Verified";
      var html = "<ol class=\"edge-list\">";
      for (var i = 1; i < found.length; i++) {
        var st = found[i].step;
        var lbl = edgePublicLabel(st.edge);
        if (lbl === "Disputed" || (lbl === "Possible" && weakest === "Verified")) weakest = lbl;
        html += "<li class=\"edge-list-item\" data-path-edge=\"" + esc(st.edge.edge_id) + "\">" +
          "<span class=\"pill badge-" + esc(edgeStateKey(st.edge)) + "\">" + esc(lbl) + "</span> " +
          "<strong>" + esc(displayLabel(data.nodeMap[found[i - 1].id])) + "</strong> " + (st.dir === "forward" ? "&rarr;" : "&larr;") + " " +
          "<strong>" + esc(displayLabel(data.nodeMap[found[i].id])) + "</strong>" +
          "<div class=\"coverage-note\">" + esc(displayText(st.edge.connection_what)) + " (" + esc(st.edge.connection_when) + ")</div></li>";
      }
      html += "</ol>";
      pathOutEl.innerHTML = "<p><strong>Path length:</strong> " + (found.length - 1) + " step(s) · <strong>Weakest link:</strong> <span class=\"pill\">" + esc(weakest) + "</span></p>" + html;
      Array.prototype.slice.call(pathOutEl.querySelectorAll("[data-path-edge]")).forEach(function (el) {
        el.addEventListener("click", function () {
          var eid = el.getAttribute("data-path-edge");
          var edge = data.edges.find(function (x) { return x.edge_id === eid; });
          if (edge) { selectedEdgeId = eid; renderInspectorEdge(edge, data.nodeMap); }
        });
      });
    }
  }

  function renderTable(data) {
    if (!tableWrap) return;
    var rowsHtml = data.edges.map(function (e) {
      var src = data.nodeMap[e.source_id], tgt = data.nodeMap[e.target_id];
      return "<tr data-table-edge=\"" + esc(e.edge_id) + "\">" +
        "<td><span class=\"pill badge-" + esc(edgeStateKey(e)) + "\">" + esc(edgePublicLabel(e)) + "</span></td>" +
        "<td>" + esc(src ? displayLabel(src) : e.source_id) + "</td>" +
        "<td>" + esc(tgt ? displayLabel(tgt) : e.target_id) + "</td>" +
        "<td>" + esc(displayText(e.connection_what)) + "</td>" +
        "<td>" + esc(e.connection_when) + "</td>" +
        "<td><a href=\"" + esc(e.source_record_url) + "\" target=\"_blank\" rel=\"noopener noreferrer\">Source</a></td>" +
        "</tr>";
    }).join("");
    tableWrap.innerHTML = "<table class=\"data-table\"><thead><tr><th>Status</th><th>From</th><th>To</th><th>Connection</th><th>When</th><th>Record</th></tr></thead><tbody>" +
      (rowsHtml || "<tr><td colspan=\"6\">No relationships match current filters.</td></tr>") + "</tbody></table>";
    Array.prototype.slice.call(tableWrap.querySelectorAll("[data-table-edge]")).forEach(function (tr) {
      tr.addEventListener("click", function () {
        var eid = tr.getAttribute("data-table-edge");
        var edge = data.edges.find(function (x) { return x.edge_id === eid; });
        if (edge) { selectedEdgeId = eid; renderInspectorEdge(edge, data.nodeMap); }
      });
    });
  }

  function render() {
    var data = filteredData();
    if (yearLabel) yearLabel.textContent = data.yearStr ? "Active in " + data.yearStr : "All recorded dates";
    if (statsEl) {
      statsEl.textContent = "View: " + currentView + " | Mode: " + currentMode.toUpperCase() + " | " +
        data.nodes.length + " nodes | " + data.edges.length + " relationships" + (demoMode ? " | DEMO MASKED" : "");
    }

    svgEl.hidden = currentMode !== "2d";
    if (canvas3d) canvas3d.hidden = currentMode !== "3d";
    if (pathsWrap) pathsWrap.hidden = currentMode !== "paths";
    if (tableWrap) tableWrap.hidden = currentMode !== "table";

    if (currentMode === "2d") render2D(data);
    else if (currentMode === "3d") render3D(data);
    else if (currentMode === "paths") renderPaths(data);
    else if (currentMode === "table") renderTable(data);

    if (edgeListEl) {
      edgeListEl.innerHTML = "";
      data.edges.slice(0, 12).forEach(function (edge) {
        var li = document.createElement("li");
        li.className = "edge-list-item" + (selectedEdgeId === edge.edge_id ? " selected" : "");
        var src = data.nodeMap[edge.source_id], tgt = data.nodeMap[edge.target_id];
        li.innerHTML = "<div><span class=\"pill badge-" + esc(edgeStateKey(edge)) + "\">" + esc(edgePublicLabel(edge)) + "</span> " +
          "<strong>" + esc(src ? displayLabel(src) : edge.source_id) + "</strong> &rarr; <strong>" + esc(tgt ? displayLabel(tgt) : edge.target_id) + "</strong></div>" +
          "<div class=\"coverage-note\">" + esc(displayText(edge.connection_what)) + " (" + esc(edge.connection_when) + ")</div>";
        li.addEventListener("click", function () {
          selectedEdgeId = edge.edge_id;
          renderInspectorEdge(edge, data.nodeMap);
          render();
        });
        edgeListEl.appendChild(li);
      });
    }

    if (!selectedEdgeId && !selectedNodeId && data.edges.length) {
      renderInspectorEdge(data.edges[0], data.nodeMap);
    }
  }

  // Bindings
  Array.prototype.slice.call(document.querySelectorAll("[data-graph-view]")).forEach(function (btn) {
    btn.addEventListener("click", function () {
      currentView = btn.getAttribute("data-graph-view");
      selectedEdgeId = null; selectedNodeId = null;
      Array.prototype.slice.call(document.querySelectorAll("[data-graph-view]")).forEach(function (b) {
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      });
      render();
    });
  });

  Array.prototype.slice.call(document.querySelectorAll("[data-graph-mode]")).forEach(function (btn) {
    btn.addEventListener("click", function () {
      currentMode = btn.getAttribute("data-graph-mode");
      Array.prototype.slice.call(document.querySelectorAll("[data-graph-mode]")).forEach(function (b) {
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      });
      render();
    });
  });

  ["confirmed", "possible", "disputed", "excluded"].forEach(function (st) {
    var cb = document.getElementById("filter-" + st);
    if (cb) cb.addEventListener("change", function () { activeStates[st] = !!cb.checked; render(); });
  });

  if (yearSlider) {
    yearSlider.max = String(years.length);
    yearSlider.value = "0";
    yearSlider.addEventListener("input", function () {
      selectedYearIndex = parseInt(yearSlider.value, 10) || 0;
      render();
    });
  }

  if (playBtn) {
    playBtn.addEventListener("click", function () {
      if (playTimer) {
        clearInterval(playTimer); playTimer = null;
        playBtn.textContent = "Replay timeline";
        return;
      }
      if (!years.length) return;
      playBtn.textContent = "Stop replay";
      playTimer = setInterval(function () {
        selectedYearIndex = (selectedYearIndex + 1) % (years.length + 1);
        if (yearSlider) yearSlider.value = String(selectedYearIndex);
        render();
      }, 1100);
    });
  }

  if (demoBtn) {
    demoBtn.addEventListener("click", function () {
      demoMode = !demoMode;
      demoBtn.setAttribute("aria-pressed", demoMode ? "true" : "false");
      demoBtn.textContent = demoMode ? "Demo mask: ON" : "Mask names (Demo)";
      render();
    });
  }

  if (searchBox) {
    searchBox.addEventListener("input", function () { searchQuery = searchBox.value; render(); });
  }
  if (pathRunBtn) pathRunBtn.addEventListener("click", render);

  // 3D drag-to-orbit
  if (canvas3d) {
    canvas3d.addEventListener("pointerdown", function (ev) { dragging3d = true; dragLast = { x: ev.clientX, y: ev.clientY }; });
    window.addEventListener("pointerup", function () { dragging3d = false; });
    window.addEventListener("pointermove", function (ev) {
      if (!dragging3d || currentMode !== "3d") return;
      rotY += (ev.clientX - dragLast.x) * 0.01;
      rotX += (ev.clientY - dragLast.y) * 0.01;
      dragLast = { x: ev.clientX, y: ev.clientY };
      render();
    });
  }

  // Keyboard Escape returns focus cleanly to trigger
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && lastTriggerEl && typeof lastTriggerEl.focus === "function") {
      lastTriggerEl.focus();
    }
  });

  render();
})();
