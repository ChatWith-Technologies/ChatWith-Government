"use strict";
const $ = (id) => document.getElementById(id);
const kinds = {
  member: "Member",
  committee: "Congressional committee",
  recipient: "Award recipient",
  award: "Federal award",
  agency: "Agency label",
  trade: "Stock disclosure",
  travel: "House travel report",
  lei: "GLEIF entity",
  ein: "IRS nonprofit (EIN)",
  ticker: "SEC ticker",
  sam: "SAM.gov registration",
  registrant: "Lobbying self-filer",
  sec: "SEC filer",
  lobbyist: "Lobbyist",
  lobbying: "Lobbying client",
  bill: "Legislation",
  pac: "FEC committee",
  person: "Individual",
  party: "Related party",
};
const verbs = caseTools.verbs;
const icons = {
  member: "M5 21v-2a7 6 0 0 1 14 0v2 M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  lobbying: "M2 21h20 M5 21V4l10-2v19 M15 9h5v12 M9 8h2 M9 12h2 M9 16h2",
  bill: "M5 2h9l5 5v15H5z M14 2v6h5 M9 12h6 M9 16h4",
  sec: "M3 3v18h18 M7 16l4-6 4 2 6-8 M16 4h5v5",
  pac: "M2 9l10-6 10 6H2 M5 12v6 M12 12v6 M19 12v6 M3 21h18",
  lobbyist: "M4 4h16v13H9l-5 4V4 M8 9h8 M8 13h5",
};
Object.assign(icons, {
  sam: icons.lobbying,
  registrant: icons.lobbying,
  recipient: icons.lobbying,
  agency: icons.pac,
  award: icons.bill,
  committee: icons.pac,
  trade: icons.sec,
  travel: icons.bill,
  lei: icons.lobbying,
  ein: icons.lobbying,
  ticker: icons.sec,
  person: icons.member,
  party: icons.lobbying,
});
const ns = "http://www.w3.org/2000/svg";
function el(tag, text, cls) {
  const x = document.createElement(tag);
  if (text !== undefined) x.textContent = text;
  if (cls) x.className = cls;
  return x;
}
function svg(tag, attrs) {
  const x = document.createElementNS(ns, tag);
  for (const [k, v] of Object.entries(attrs)) x.setAttribute(k, v);
  return x;
}
function badge(kind) {
  const span = el("span", undefined, "badge");
  const icon = svg("svg", {
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": 1.8,
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  });
  icon.append(svg("path", { d: icons[kind] || icons.lobbying }));
  span.append(icon);
  return span;
}
const { label, identifier, idTypes, relationLabel } = caseTools;
let reviewSeq = 0;
async function showReviews(record) {
  const seq = ++reviewSeq,
    area = $("working");
  area.replaceChildren();
  area.hidden = $("companies").hidden || !(record.kind in idTypes);
  if (area.hidden) return;
  const queue = el("a", "Review possible matches");
  queue.href = caseTools.scope(
    "/companies#record=" + encodeURIComponent(record.id),
  );
  area.append(queue);
  try {
    const r = await api("related", { id: record.id }, "/api/local/companies");
    if (seq !== reviewSeq) return;
    for (const item of r.matches) {
      const b = el(
        "button",
        "Approved locally · " + item.label + " · " + item.peer,
      );
      b.onclick = () => openNode(item.peer, [...visits, record]);
      const link = el("a", "Review decision");
      link.href = caseTools.scope("/companies#item=" + item.id);
      const row = el("div");
      row.append(b, link);
      area.append(row);
    }
  } catch {
    if (seq === reviewSeq)
      area.append(el("span", "Local decisions unavailable."));
  }
}
window.addEventListener("focus", () => {
  if (current) showReviews(current.center);
});
window.addEventListener("pageshow", () => {
  if (current) showReviews(current.center);
});
function companyPanel(r) {
  const panel = $("identity");
  panel.replaceChildren();
  panel.hidden = !(r.center.kind in idTypes);
  if (panel.hidden) return;
  panel.append(el("strong", identifier(r.center)));
  if (!r.identifiers?.length) {
    panel.append(
      el(
        "span",
        liveMode
          ? "Direct identifier links appear when matched in live public filings."
          : "No verified ID match in this copy.",
      ),
    );
    return;
  }
  for (const e of r.identifiers) {
    const b = el(
      "button",
      kinds[e.peer.kind] + " \u00b7 " + identifier(e.peer) + "  \u203a",
    );
    b.title = "Check the ID match and see its source";
    b.onclick = () => inspect(null, e, r.center, b);
    panel.append(b);
  }
}
function detail(n) {
  if (["agency", "award"].includes(n.kind))
    return (kinds[n.kind] || n.kind) + " \u00b7 USAspending";
  return (kinds[n.kind] || n.kind) + " · " + n.id.split(":").slice(1).join(":");
}
const number = (n) => (typeof n === "number" ? n.toLocaleString("en-US") : "0");
let liveMode = false,
  apiTier = null,
  graphDepth = 1;
function updateTierUi(tier) {
  apiTier = tier || apiTier;
  if (!liveMode) return;
  const keyed = apiTier?.mode === "api_key_configured";
  $("apiTierBtn").hidden = false;
  $("apiTierBtn").textContent = keyed
    ? "API key configured · server-enforced depth"
    : "Free tier · 1 hop";
  $("depthWrap").hidden = false;
  $("apiKeyStatus").textContent = keyed
    ? (apiTier.status_note ||
        "API key configured — server enforces your tier's hop depth (up to 3 hops) and rate limits.")
    : "Free tier active: instant public search and 1-hop graphs work with zero key.";
  $("clearApiKey").hidden = !keyed;
}
function showUpgradeBanner(msg) {
  if (msg) {
    const p = $("upgradeText");
    p.replaceChildren(
      document.createTextNode(
        "Need deeper 2–3 hop graphs or higher limits? Request a ChatWith Labs API key (early-access pilot) at ",
      ),
    );
    const a = el("a", "chatwithcongress.com/developers");
    a.href = "https://chatwithcongress.com/developers";
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    p.append(a, document.createTextNode("."));
  }
  $("upgradeBanner").hidden = false;
  $("upgradeBanner").scrollIntoView({ block: "nearest" });
}
async function api(action, data = {}, path = "/api/local/explore") {
  const response = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ChatWith-CSRF": document.querySelector('meta[name="cw-csrf"]').content,
    },
    body: JSON.stringify({ action, ...data }),
  });
  const r = await response.json();
  if (!response.ok) {
    const err = new Error(r.error || "The records are unavailable.");
    err.status = response.status;
    err.upgradeRequired =
      Boolean(r.upgrade_required) || [401, 402, 403, 429].includes(response.status);
    if (err.upgradeRequired && liveMode) showUpgradeBanner(r.error);
    throw err;
  }
  return r;
}
// Each visible occurrence owns its own children. Repeated records on different
// branches can expand independently, but a route cannot loop back on itself.
const branches = new Map();
let preview = true;
const edgeKey = (edge) =>
  edge.relation +
  "/" +
  edge.peer.id +
  (edge.edge_id ? "/" + (edge.outgoing ? "out" : "in") + "/" + edge.edge_id : "");

function expand(group, edge, ancestors) {
  const branch = { edge, children: new Map(), rows: [], offset: 0, shown: 3 };
  group.set(edgeKey(edge), branch);
  loadBranch(branch, ancestors);
}

async function loadBranch(branch, ancestors, restoring = false) {
  branch.loading = true;
  branch.error = false;
  try {
    const r = await api("neighbors", {
      id: branch.edge.peer.id,
      offset: branch.offset,
    });
    branch.offset += r.edges.length;
    branch.hasMore = branch.offset < r.total;
    branch.rows.push(
      ...r.edges.filter((e) => !ancestors.some((n) => n.id === e.peer.id)),
    );
    // A page may consist entirely of back links on deep routes.
    if (!r.edges.length) branch.hasMore = false;
  } catch {
    branch.error = true;
  } finally {
    branch.loading = false;
    if (mode === "branches" && !restoring) redrawTree();
  }
}

function redrawTree(focusKey) {
  const plot = $("plot"),
    left = plot.scrollLeft,
    top = plot.scrollTop;
  const key = focusKey || document.activeElement.dataset?.focus;
  const focus = document.activeElement;
  plot.replaceChildren();
  drawBranches();
  plot.scrollTo(left, top);
  if (key) {
    const target = [...plot.querySelectorAll("[data-focus]")].find(
      (b) => b.dataset.focus === key,
    );
    if (target) target.focus({ preventScroll: !focusKey });
    else if (!focus.isConnected) $("branches").focus({ preventScroll: true });
  }
}

function drawBranches() {
  const root = current.center;
  if (preview) {
    preview = false;
    for (const e of current.edges.filter((e) => e.peer.degree > 1).slice(0, 2))
      expand(branches, e, [root]);
  }
  let count = 0;
  function groupView(rows, group, ancestors, path) {
    const list = el("div", undefined, "limbs");
    const visible = new Map(rows.map((e) => [edgeKey(e), e]));
    // Root branches stay pinned even when the user changes page or filter.
    if (group === branches) {
      const pinned = [...group].map(([key, b]) => [key, b.edge]);
      rows = [...new Map([...pinned, ...visible]).values()];
    }
    for (const edge of rows) {
      const n = edge.peer,
        key = edgeKey(edge),
        branch = group.get(key);
      const token = path + "|" + key;
      const limb = el("div", undefined, "limb");
      const card = el("div", undefined, "twig");
      card.dataset.kind = n.kind;
      if (["parent", "ultimate"].includes(edge.relation))
        card.dataset.lead = "true";
      const b = el("button", undefined, "record");
      const text = el("span", undefined, "caption");
      b.setAttribute(
        "aria-label",
        relationLabel(edge) + " " + n.label + ". View evidence",
      );
      text.append(
        el(
          "small",
          relationLabel(edge) + (visible.has(key) ? "" : " \u00b7 Pinned"),
        ),
        el("strong", label(n)),
      );
      if (edge.relation === "award_parent")
        text.append(el("small", identifier(n)));
      b.append(badge(n.kind), text);
      b.title = n.label + " \u00b7 " + edge.date + " \u00b7 View evidence";
      b.dataset.focus = "record" + token;
      b.onclick = () =>
        inspect(null, edge, ancestors.at(-1), b, ancestors.slice(1));
      card.append(b);
      if (n.degree > 1) {
        const toggle = el("button", branch ? "\u2212" : "+", "split");
        toggle.dataset.focus = token;
        toggle.setAttribute("aria-expanded", String(!!branch));
        toggle.setAttribute(
          "aria-label",
          (branch ? "Collapse " : "Expand ") + label(n),
        );
        toggle.onclick = () => {
          resetView();
          if (branch) group.delete(key);
          else expand(group, edge, ancestors);
          redrawTree(token);
          const target = document.activeElement.closest(".limb");
          if (!branch && target)
            target
              .querySelector(".limbs")
              ?.scrollIntoView({ block: "nearest", inline: "nearest" });
        };
        card.append(toggle);
      }
      limb.append(card);
      if (branch) {
        count++;
        card.classList.add("opened");
        const kids = groupView(
          branch.rows.slice(0, branch.shown),
          branch.children,
          [...ancestors, n],
          token,
        );
        if (branch.loading)
          kids.append(el("span", "Loading records\u2026", "treeNote"));
        else if (
          branch.error ||
          branch.rows.length > branch.shown ||
          branch.hasMore
        ) {
          const more = el(
            "button",
            branch.error ? "Try again" : "Show more",
            "moreKids",
          );
          more.dataset.focus = "more" + token;
          more.onclick = () => {
            if (!branch.error) branch.shown += 3;
            if (
              branch.error ||
              (branch.rows.length < branch.shown && branch.hasMore)
            )
              loadBranch(branch, ancestors);
            redrawTree(more.dataset.focus);
          };
          kids.append(more);
        } else if (!branch.rows.length)
          kids.append(
            el("span", "Only links back to this branch.", "treeNote"),
          );
        limb.append(kids);
      }
      list.append(limb);
    }
    return list;
  }
  const tree = groupView(current.edges, branches, [root], "");
  const origin = el("div", label(root), "origin");
  origin.title = root.label;
  const board = el("div", undefined, "board");
  board.append(origin, tree);
  $("plot").append(board);
  if (!current.edges.length)
    $("plot").append(
      el(
        "p",
        root.degree
          ? "No connections match this filter."
          : liveMode
            ? "No supported links returned from live public records for this entity."
            : "No supported links in this copy.",
      ),
    );
  $("branchCount").textContent =
    count + " open \u00b7 Use + to expand. Select a name for evidence.";
  $("collapse").disabled = !count;
}

$("collapse").onclick = () => {
  branches.clear();
  resetView();
  draw();
  $("branches").focus({ preventScroll: true });
};
$("extend").onclick = () => {
  const e = inspected.edge;
  preview = false;
  if (!branches.has(edgeKey(e))) expand(branches, e, [current.center]);
  $("branches").click();
  $("plot").scrollTo(0, 0);
  redrawTree("|" + edgeKey(e));
};

let current,
  selected,
  visits = [],
  relation = "",
  offset = 0,
  mode = "map",
  zoom = 1,
  x = 0,
  y = 0,
  graphSeq = 0,
  searchSeq = 0;
let searchOffset = 0,
  typing,
  withinTimer;
const examples = [
  "Boeing Company",
  "Robinhood Ventures Fund I",
  "NVIDIA",
  "Nancy Pelosi",
  "Elon Musk",
  "119-hr-1",
];
function item(n, sub, qty) {
  const b = el("button", undefined, "item");
  b.dataset.kind = n.kind;
  const text = el("span", n.label);
  text.append(el("small", sub));
  b.append(badge(n.kind), text);
  if (qty !== undefined && qty !== null) b.append(el("span", number(qty), "qty"));
  return b;
}
function match(n) {
  const b = item(n, detail(n), n.degree);
  b.dataset.id = n.id;
  b.title =
    n.degree == null
      ? "Live public record"
      : n.degree + " connections in this copy";
  b.setAttribute("aria-current", String(n.id === current?.center.id));
  b.onclick = () => openNode(n.id, []);
  return b;
}
const startRecord =
  caseTools.params.get("id") ||
  (caseTools.id
    ? ""
    : new URLSearchParams("id=" + location.hash.slice(1)).get("id"));
if (location.hash) history.replaceState(null, "", location.pathname);
async function starting(initial = false) {
  const seq = ++searchSeq;
  $("query").value = "";
  $("kind").value = "";
  $("matches").replaceChildren();
  $("found").textContent = "Starting points";
  $("reset").hidden = $("searchPages").hidden = true;
  try {
    const hits = [];
    const seenIds = new Set();
    let lastRejected = null;
    if (liveMode) {
      const sp = await api("starting_points");
      if (seq !== searchSeq) return;
      for (const m of sp.matches || []) {
        if (m?.id && !seenIds.has(m.id)) {
          seenIds.add(m.id);
          hits.push(m);
        }
      }
    } else {
      const settled = await Promise.allSettled(
        examples.map((query) => api("search", { query })),
      );
      if (seq !== searchSeq) return;
      for (const itemRes of settled) {
        if (itemRes.status !== "fulfilled") {
          lastRejected = itemRes;
          continue;
        }
        const first = itemRes.value.matches?.[0];
        if (first && !seenIds.has(first.id)) {
          seenIds.add(first.id);
          hits.push(first);
        }
      }
    }
    $("matches").replaceChildren(...hits.map(match));
    if (!hits.length && liveMode) {
      $("matches").textContent = lastRejected
        ? lastRejected.reason?.message || "Live public API is currently unavailable."
        : "Enter a name, bill ID, or committee to search live public records.";
    }
    if (initial && (startRecord || hits.length) && !current && graphSeq === 0)
      await openNode(startRecord || hits[0].id, [], false);
  } catch (e) {
    $("matches").textContent = e.message;
  }
}
async function lookup(start = 0) {
  clearTimeout(typing);
  const query = $("query").value.trim(),
    kind = $("kind").value;
  if (!query && !kind) return starting();
  const seq = ++searchSeq;
  $("matches").replaceChildren();
  $("searchPages").hidden = true;
  $("reset").hidden = false;
  $("found").textContent = "Results";
  if (!query) {
    $("matches").textContent = "Enter a name to search this category.";
    return;
  }
  try {
    const r = await api("search", { query, kind, offset: start });
    if (seq !== searchSeq) return;
    searchOffset = start;
    $("matches").replaceChildren(...r.matches.map(match));
    $("matches").scrollTop = 0;
    if (!r.matches.length)
      $("matches").append(
        el(
          "p",
          liveMode
            ? "No match in live public records. Try a shorter name, bill ID (e.g. 119-hr-1968), EIN, or another record type."
            : "No match in this local copy. Try a surname, a shorter name or another record type.",
        ),
      );
    $("searchPages").hidden = !(start || r.more);
    $("older").disabled = !start;
    $("more").disabled = !r.more;
    $("found").textContent = r.matches.length
      ? "Results " + (start + 1) + "–" + (start + r.matches.length)
      : "Results";
  } catch (e) {
    if (seq === searchSeq) $("matches").textContent = e.message;
  }
}
$("lookup").onsubmit = (e) => {
  e.preventDefault();
  lookup();
};
$("query").oninput = () => {
  clearTimeout(typing);
  ++searchSeq;
  typing = setTimeout(() => lookup(), 170);
};
$("kind").onchange = () => lookup();
$("older").onclick = () => lookup(Math.max(0, searchOffset - 20));
$("more").onclick = () => lookup(searchOffset + 20);
$("reset").onclick = () => {
  clearTimeout(typing);
  starting();
  $("query").focus();
};
function openNode(id, trail, focus = true) {
  clearTimeout(withinTimer);
  $("within").value = "";
  return load(id, trail, "", 0, focus);
}
async function load(id, trail, rel, page, focus = false) {
  const seq = ++graphSeq;
  $("notice").hidden = true;
  try {
    const payload = {
      id,
      relation: rel,
      offset: page,
      contains: $("within").value,
    };
    if (liveMode) payload.depth = graphDepth;
    const r = await api("neighbors", payload);
    if (seq !== graphSeq) return;
    if (r.apiTier) updateTierUi(r.apiTier);
    if (current?.center.id !== r.center.id) {
      branches.clear();
      preview = true;
    }
    current = r;
    $("saveCompany").hidden = !(liveMode || r.center.kind in idTypes);
    $("saveCompany").textContent =
      r.center.kind in idTypes ? "Save company" : "Save record";
    companyPanel(r);
    showReviews(r.center);
    $("held").hidden = !r.groups.parent && !r.groups.ultimate;
    visits = trail;
    relation = rel;
    offset = page;
    $("workspace").hidden = false;
    $("empty").hidden = true;
    $("name").textContent = label(r.center);
    $("type").textContent = idTypes[r.center.kind]
      ? kinds[r.center.kind]
      : detail(r.center);
    $("trail").replaceChildren(el("span", "Explore"));
    visits.forEach((n, i) => {
      const b = el("button", label(n));
      b.title = n.label;
      b.onclick = () => openNode(n.id, visits.slice(0, i));
      $("trail").append(el("span", "›"), b);
    });
    $("trail").scrollLeft = $("trail").scrollWidth;
    if (r.center.kind === "bill") $("type").textContent = r.center.label;
    for (const b of $("matches").children)
      b.setAttribute("aria-current", String(b.dataset.id === id));
    const all = Object.values(r.groups).reduce((a, b) => a + b, 0);
    $("filters").replaceChildren();
    const groups = Object.entries(r.groups);
    if (rel && !r.groups[rel]) groups.push([rel, 0]);
    for (const [key, count] of [["", all], ...groups]) {
      const b = el("button", key ? (verbs[key] || key.replace(/_/g, " ")) : "All connections");
      b.append(el("small", number(count)));
      b.setAttribute("aria-pressed", String(rel === key));
      b.onclick = () => load(id, trail, key, 0);
      $("filters").append(b);
    }
    $("count").textContent = r.total
      ? offset +
        1 +
        "–" +
        (offset + r.edges.length) +
        " of " +
        number(r.total) +
        (r.truncated
          ? "+ returned connections (upstream truncated — additional records may exist)"
          : " connections")
      : r.truncated
        ? "No connections shown (upstream results truncated)"
        : "No connections shown";
    $("prev").disabled = !offset;
    $("next").disabled = offset + r.edges.length >= r.total;
    resetView();
    draw();
    if (focus) {
      $("name").focus({ preventScroll: true });
      $("workspace").scrollIntoView({ block: "nearest" });
      if (innerWidth <= 920) $("workspace").scrollIntoView({ block: "start" });
    }
  } catch (e) {
    if (seq !== graphSeq) return;
    if (e.upgradeRequired && liveMode) {
      graphDepth = 1;
      $("depth").value = "1";
      showUpgradeBanner(e.message);
      return;
    }
    $("notice").textContent = e.message;
    $("notice").hidden = false;
    $("workspace").hidden = true;
  }
}
$("prev").onclick = () => load(current.center.id, visits, relation, offset - 8);
$("next").onclick = () => load(current.center.id, visits, relation, offset + 8);
$("within").oninput = () => {
  clearTimeout(withinTimer);
  ++graphSeq;
  withinTimer = setTimeout(
    () => load(current.center.id, visits, relation, 0),
    170,
  );
};
function resetView() {
  selected = null;
  $("evidence").hidden = true;
  zoom = 1;
  x = 0;
  y = 0;
  transform();
}
function transform() {
  const world = $("plot").querySelector(".world");
  if (world)
    world.style.transform =
      "translate(" + x + "px," + y + "px) scale(" + zoom + ")";
}
function highlight() {
  for (const b of $("plot").querySelectorAll("[data-i]")) {
    const active = +b.dataset.i === selected;
    if (b.tagName === "BUTTON") b.setAttribute("aria-pressed", String(active));
    else b.classList.toggle("active", active);
  }
}
let inspected;
function inspect(
  i,
  edge = current.edges[i],
  source = current.center,
  button = null,
  route = [],
) {
  inspected = { edge, button, route, source };
  $("extend").hidden = !!button || edge.peer.degree < 2;
  $("original").textContent = ["parent", "ultimate"].includes(edge.relation)
    ? "Open GLEIF archive (ZIP)"
    : edge.relation === "sam"
      ? "Open SAM.gov registration"
      : edge.relation === "seat"
        ? "Open current committee list"
        : "Open original record \u2197";
  selected = i;
  highlight();
  const { peer, b, claim, limit, date } = caseTools.describe(source, edge);
  $("follow").textContent = button
    ? "Start a new map here"
    : "Explore this record \u2192";
  const hasChain = Array.isArray(edge.chain) && edge.chain.length > 1;
  const isIndirect = edge.is_direct === false || hasChain;
  $("pin").textContent = hasChain ? "Pin path" : "Pin connection";
  $("pin").hidden = isIndirect && !hasChain;
  const stepStates = (edge.chain || []).map((s) =>
    String(s.evidence_state || "possible").toLowerCase(),
  );
  const directState = String(edge.evidence_state || "").toLowerCase();
  const hasExcluded =
    ["excluded", "rejected", "disproved"].includes(directState) ||
    stepStates.some((st) => ["excluded", "rejected", "disproved"].includes(st));
  const needsReview =
    !hasExcluded &&
    (Boolean(edge.needs_review) || directState === "unconfirmed");
  const hasUnverified =
    !hasExcluded &&
    !needsReview &&
    ((directState && directState !== "verified") ||
      stepStates.some((st) => st !== "verified"));
  const stateTag = hasExcluded
    ? "Excluded · "
    : needsReview
      ? "Unconfirmed / needs review · "
      : hasUnverified
        ? "Possible / unverified · "
        : "";
  const hopCountLabel = hasChain
    ? edge.chain.length + "-hop path · "
    : isIndirect
      ? "Indirect (hop " + (edge.hop || 2) + ") · "
      : "";
  $("eKind").textContent = stateTag + hopCountLabel + detail(peer);
  $("eName").textContent = peer.label;
  $("claim").textContent = hasChain
    ? "Multi-hop path (" +
      edge.chain.map((s) => label(s.from)).concat([label(edge.chain.at(-1).to)]).join(" → ") +
      "). Final direct hop: " +
      claim
    : claim;
  const stateWarning = hasExcluded
    ? "Includes an excluded connection — cannot support checked findings. "
    : needsReview
      ? (edge.review_reason
          ? "Review required: " + edge.review_reason + " "
          : "Unconfirmed connection — historical receipt preserved for human review; cannot support checked findings. ")
      : hasUnverified
        ? "Includes an unverified / possible connection — cite only as context until verified. "
        : "";
  $("limit").textContent =
    stateWarning +
    (hasChain
      ? "Not a direct link from " +
        label(source) +
        ". Connected through " +
        (edge.via || []).map(label).join(" → ") +
        ". " +
        limit
      : isIndirect
        ? "Indirect connection (not a direct 1-hop link from " + label(source) + "). " + limit
        : limit);
  $("stamp").textContent = date + " · " + edge.date;
  $("original").href = edge.url;
  $("proof").hidden = !edge.proof;
  $("proof").open = false;
  $("proof").querySelector("p").textContent = edge.proof || "";
  if (edge.relation === "sec_lei") {
    const link = el("a", "Check the current GLEIF record");
    link.href =
      "https://search.gleif.org/#/record/" + encodeURIComponent(b.id.slice(4));
    link.target = "_blank";
    link.rel = "noreferrer noopener";
    $("proof").querySelector("p").prepend(link, el("br"));
  }
  $("sourceId").replaceChildren(copyId(edge));
  $("evidence").hidden = false;
  $("evidence").scrollIntoView({ block: "nearest" });
  $("follow").focus({ preventScroll: true });
}
$("follow").onclick = () => {
  const peer = inspected.edge.peer;
  if (inspected.button) $("map").click();
  const i = visits.findIndex((n) => n.id === peer.id);
  openNode(
    peer.id,
    i >= 0
      ? visits.slice(0, i)
      : [...visits, current.center, ...inspected.route],
  );
};
function closeDetail() {
  const i = selected;
  if (inspected?.button) {
    const key = inspected.button.dataset.focus;
    if (!key) inspected.button.focus();
    const origin = [...$("plot").querySelectorAll(".record")].find(
      (b) => b.dataset.focus === key,
    );
    if (key) (origin || $("branches")).focus();
  }
  selected = null;
  $("evidence").hidden = true;
  highlight();
  $("plot")
    .querySelector('button[data-i="' + i + '"]')
    ?.focus();
}
$("close").onclick = closeDetail;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("about").open && !$("evidence").hidden)
    closeDetail();
});
function draw() {
  if (!current) return;
  const plot = $("plot"),
    rows = current.edges;
  plot.replaceChildren();
  plot.classList.toggle("network", mode === "map");
  $("zoom").hidden = mode !== "map";
  plot.classList.toggle("tree", mode === "branches");
  $("branchTools").hidden = mode !== "branches";
  if (mode === "branches") plot.scrollTo(0, 0);
  if (mode === "branches") return drawBranches();
  if (!rows.length) {
    plot.append(
      el(
        "p",
        current.center.degree
          ? "No connections match these filters."
          : liveMode
            ? "No supported links returned from live public records. Other records may exist."
            : "No supported links in this copy. Other records may exist.",
      ),
    );
    return;
  }
  if (mode === "list") {
    rows.forEach((edge, i) => {
      const hopTag =
        edge.is_direct === false && edge.via?.length
          ? " · via " + edge.via.map(label).join(" → ")
          : "";
      const b = item(
        edge.peer,
        relationLabel(edge) + hopTag + " · " + edge.date + " · " + detail(edge.peer),
      );
      b.classList.add("listrow");
      b.dataset.i = i;
      b.onclick = () => inspect(i);
      plot.append(b);
    });
    highlight();
    return;
  }
  const world = el("div", undefined, "world"),
    lines = svg("svg", { class: "wires", "aria-hidden": "true" });
  world.append(lines);
  plot.append(world);
  const w = plot.clientWidth,
    h = plot.clientHeight,
    mid = w / 2,
    half = h / 2;
  const narrow = w < 510;
  function place(n, i, cx, cy) {
    const node = el(
      i < 0 ? "div" : "button",
      undefined,
      i < 0 ? "node center" : "node",
    );
    node.dataset.kind = n.kind;
    node.title = n.label;
    node.style.left = cx + "px";
    node.style.top = cy + "px";
    node.style.width =
      Math.min(i < 0 ? 190 : 178, w * (narrow ? 0.44 : 0.292)) + "px";
    node.append(badge(n.kind), el("span", label(n), "name"));
    if (i >= 0) {
      const e = rows[i];
      const relText =
        e.is_direct === false && e.via?.length
          ? relationLabel(e) + " · via " + label(e.via[0])
          : relationLabel(e);
      node.append(el("small", relText));
      node.setAttribute(
        "aria-label",
        n.label + " · " + relText + ". View evidence",
      );
      node.dataset.i = i;
      node.onclick = () => inspect(i);
    }
    world.append(node);
    return node;
  }
  const root = place(current.center, -1, mid, half);
  function anchor(b) {
    const badge = b.firstChild;
    return [
      b.offsetLeft,
      b.offsetTop -
        b.offsetHeight / 2 +
        badge.offsetTop +
        badge.offsetHeight / 2,
    ];
  }
  const [ox, oy] = anchor(root);
  rows.forEach((edge, i) => {
    let px, py;
    if (narrow) {
      px = w * (i % 2 ? 0.76 : 0.24);
      py = h * [0.105, 0.305, 0.695, 0.895][Math.floor(i / 2)];
      if (rows.length <= 4) py = h * (i < 2 ? 0.16 : 0.84);
    } else {
      const angle =
        (i / rows.length) * Math.PI * 2 +
        (rows.length % 2 ? -0.5 * Math.PI : 0);
      px = mid + Math.cos(angle) * (mid - Math.min(108, w * 0.16));
      py = half + Math.sin(angle) * (half - 62);
    }
    const node = place(edge.peer, i, px, py);
    const [nx, ny] = anchor(node);
    const path = svg("path", {
      d:
        "M" +
        ox +
        " " +
        oy +
        " Q" +
        (ox + (nx - ox) * 0.64) +
        " " +
        (oy + (ny - oy) * 0.37) +
        " " +
        nx +
        " " +
        ny,
      stroke: getComputedStyle(node).getPropertyValue("--tone"),
      "data-i": i,
    });
    lines.append(path);
  });
  transform();
  highlight();
}
for (const key of ["map", "branches", "list"])
  $(key).onclick = () => {
    mode = key;
    for (const k of ["map", "branches", "list"])
      $(k).setAttribute("aria-pressed", String(k === key));
    resetView();
    draw();
  };
$("plus").onclick = () => {
  zoom = Math.min(2.8, zoom + 0.2);
  transform();
};
$("minus").onclick = () => {
  zoom = Math.max(0.6, zoom - 0.2);
  transform();
};
$("fit").onclick = () => {
  zoom = 1;
  x = y = 0;
  transform();
};
let drag;
$("plot").onpointerdown = (e) => {
  if (mode !== "map" || e.target.closest("button") || e.button !== 0) return;
  drag = [e.clientX - x, e.clientY - y];
  $("plot").setPointerCapture(e.pointerId);
};
$("plot").onpointermove = (e) => {
  if (!drag) return;
  x = e.clientX - drag[0];
  y = e.clientY - drag[1];
  transform();
};
$("plot").onlostpointercapture = () => (drag = null);
let size;
new ResizeObserver(([e]) => {
  const next = e.contentRect.width + ":" + e.contentRect.height;
  if (next !== size && mode === "map" && current) {
    size = next;
    draw();
  }
}).observe($("plot"));
$("coverage").onclick = () => $("about").showModal();
$("dismiss").onclick = () => $("about").close();
$("pin").onclick = () => {
  const { edge, source } = inspected;
  if (edge.is_direct === false && edge.chain?.length > 1) {
    const steps = edge.chain.map((s) => ({
      from: s.from.id,
      to: s.to.id,
      relation: s.relation,
      outgoing: Boolean(s.outgoing),
      edge_id: s.edge_id || "",
    }));
    const chainTitle = edge.chain
      .map((s) => label(s.from))
      .concat([label(edge.chain.at(-1).to)])
      .join(" → ");
    caseTools.offer({ kind: "path", steps }, edge.chain.length + "-hop path · " + chainTitle);
    return;
  }
  caseTools.offer(
    {
      kind: "pin",
      id: source.id,
      peer: edge.peer.id,
      relation: edge.relation,
      outgoing: Boolean(edge.outgoing),
      edge_id: edge.edge_id || "",
    },
    label(source) + " · " + relationLabel(edge) + " · " + label(edge.peer),
  );
};
$("saveCompany").onclick = () =>
  caseTools.offer(
    { kind: "company", id: current.center.id },
    current.center.label,
  );
function packBranches(group) {
  return Array.from(group.values(), (b) => ({
    peer: b.edge.peer.id,
    relation: b.edge.relation,
    outgoing: Boolean(b.edge.outgoing),
    edge_id: b.edge.edge_id || "",
    shown: b.shown,
    offset: b.offset,
    children: packBranches(b.children),
  }));
}
$("saveView").onclick = () => {
  const view = {
    id: current.center.id,
    mode,
    offset,
    relation,
    within: $("within").value,
    x,
    y,
    zoom,
    left: $("plot").scrollLeft,
    top: $("plot").scrollTop,
    trail: visits.map((n) => n.id),
    branches: packBranches(branches),
  };
  caseTools.offer({ kind: "view", view }, label(current.center) + " · " + mode);
};
async function unpackBranches(saved, group, ancestors, seq) {
  for (const b of saved) {
    if (seq !== graphSeq) return;
    const entry = {
      edge: b.edge,
      children: new Map(),
      rows: [],
      offset: 0,
      shown: b.shown,
    };
    group.set(edgeKey(b.edge), entry);
    do {
      await loadBranch(entry, ancestors, true);
      if (entry.error)
        throw Error("Could not restore a branch. Please reopen this view.");
    } while (entry.hasMore && entry.offset < b.offset && graphSeq === seq);
    await unpackBranches(
      b.children,
      entry.children,
      [...ancestors, b.edge.peer],
      seq,
    );
  }
}
async function resumeCase() {
  const s = await caseTools.request("entry", {
    entry: caseTools.params.get("entry"),
  });
  const seq = graphSeq + 1;
  $("within").value = s.within || "";
  await load(s.center.id, s.trail || [], s.relation || "", s.offset || 0);
  if (seq !== graphSeq || current?.center.id !== s.center.id) return;
  if (s.edge) {
    const pinnedEdge = Object.assign({}, s.edge, {
      needs_review: Boolean(s.needs_review || s.edge.needs_review),
      review_reason: s.review_reason || s.edge.review_reason || "",
    });
    inspect(null, pinnedEdge, current.center, $("name"));
    return;
  }
  if (!s.mode) return;
  const restored = new Map();
  await unpackBranches(s.branches, restored, [s.center], seq);
  if (seq !== graphSeq) return;
  preview = false;
  branches.clear();
  for (const [k, b] of restored) branches.set(k, b);
  $(s.mode).click();
  x = s.x;
  y = s.y;
  zoom = s.zoom || 1;
  transform();
  $("plot").scrollTo(s.left, s.top);
}
async function init() {
  try {
    const meta = await api("info");
    liveMode = meta.mode === "live_public_api";
    $("companies").hidden = !meta.companyReviews;
    if (liveMode) {
      updateTierUi(meta.apiTier);
      const keyed = meta.apiTier?.mode === "api_key_configured";
      $("workspaceBadge").textContent = "Live API + Local Vault";
      $("size").textContent = keyed
        ? "Live public API · API key configured (server-enforced depth)"
        : "Live public API · Free tier (1-hop)";
      $("checked").textContent =
        "chatwithcongress.com/api/v1 · " + meta.checked.slice(0, 10) + " UTC";
      $("localityNote").textContent =
        "Queries public records via chatwithcongress.com/api/v1. Case files, notes, and uploaded documents stay on this computer.";
      $("summary").textContent =
        "Connected to live public records at " +
        (meta.base_url || "https://chatwithcongress.com") +
        "/api/v1 (" +
        (keyed
          ? "API key configured — server enforces your tier's hop depth (up to 3 hops) and rate limits"
          : "Free tier, 1-hop graphs") +
        "). Your local case files, notes, and uploads never leave this computer.";
    } else {
      const total = Object.values(meta.counts).reduce((a, b) => a + b, 0);
      $("size").textContent =
        number(total) + " records · " + number(meta.links) + " links";
      $("checked").textContent =
        "Local copy · " + meta.checked.slice(0, 10) + " UTC";
      $("summary").textContent =
        $("checked").textContent +
        ". These counts describe this copy only. " +
        number(meta.omitted) +
        " source rows without a supported link were omitted.";
      for (const [kind, n] of Object.entries(meta.counts))
        $("scope").append(el("li", (kinds[kind] || kind) + " records · " + number(n)));
    }
    if (caseTools.params.has("entry")) {
      await starting(false);
      await resumeCase();
    } else if (!$("query").value) await starting(true);
  } catch (e) {
    $("empty").textContent = e.message;
    $("size").textContent = "No records available";
  }
}
$("depth").onchange = () => {
  const next = parseInt($("depth").value, 10) || 1;
  if (next > 1 && apiTier?.mode !== "api_key_configured") {
    graphDepth = 1;
    $("depth").value = "1";
    showUpgradeBanner();
    return;
  }
  graphDepth = next;
  if (current) load(current.center.id, visits, relation, 0);
};
$("dismissUpgrade").onclick = () => ($("upgradeBanner").hidden = true);
const openKeyDialog = () => {
  $("apiKeyError").textContent = "";
  $("apiKeyInput").value = "";
  $("apiKeyDialog").showModal();
  $("apiKeyInput").focus();
};
$("apiTierBtn").onclick = openKeyDialog;
$("openApiKey").onclick = openKeyDialog;
$("closeApiKey").onclick = () => $("apiKeyDialog").close();
async function saveApiKey(rawKey, persist) {
  $("apiKeyError").textContent = "";
  const response = await fetch("/api/local/api-tier", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ChatWith-CSRF": document.querySelector('meta[name="cw-csrf"]').content,
    },
    body: JSON.stringify({ api_key: rawKey, persist }),
  });
  const r = await response.json();
  if (!response.ok) {
    $("apiKeyError").textContent = r.error || "Could not update API key.";
    return;
  }
  updateTierUi(r);
  $("upgradeBanner").hidden = true;
  $("apiKeyDialog").close();
  if (liveMode) {
    $("size").textContent =
      r.mode === "api_key_configured"
        ? "Live public API · API key configured (server-enforced depth)"
        : "Live public API · Free tier (1-hop)";
  }
}
$("apiKeyForm").onsubmit = async (e) => {
  e.preventDefault();
  const val = $("apiKeyInput").value.trim();
  if (!val) {
    $("apiKeyError").textContent = "Paste a ChatWith API key or choose Disconnect.";
    return;
  }
  await saveApiKey(val, $("apiKeyPersist").checked);
};
$("clearApiKey").onclick = () => saveApiKey("", true);
init();

function reference(edge) {
  const url = new URL(edge.url);
  const parts = url.pathname.split("/").filter(Boolean);
  if (url.hostname === "goldencopy.gleif.org")
    return parts.at(-1) + " " + url.hash.slice(1);
  if (url.hostname === "sam.gov") return parts[1];
  if (edge.relation === "sec_lei")
    return parts.at(-1).replace("-index.html", "");
  if (url.hostname === "lda.gov") return parts.at(-2);
  if (edge.relation === "gift") return url.search.slice(1);
  if (edge.relation === "sponsor") return parts.slice(-3).join("/");
  return parts.at(-1);
}
let pathSeq = 0;
$("trace").onclick = () => {
  ++pathSeq;
  $("target").value = "";
  $("route").replaceChildren();
  $("start").textContent = current.center.label;
  $("paths").showModal();
  $("target").focus();
};
$("exitPath").onclick = () => $("paths").close();
$("target").oninput = () => {
  ++pathSeq;
  $("route").replaceChildren();
};
$("targetForm").onsubmit = async (e) => {
  e.preventDefault();
  const seq = ++pathSeq;
  const area = $("route");
  area.textContent = "Searching local records…";
  try {
    const r = await api("search", { query: $("target").value });
    if (seq !== pathSeq) return;
    const options = r.matches.filter((n) => n.id !== current.center.id);
    area.replaceChildren();
    if (!options.length)
      area.textContent = liveMode
        ? "No other match in live public records. Try another name."
        : "No other match in this copy. Try another name.";
    if (r.more)
      area.append(
        el(
          "p",
          "Showing the first matches. Add more of the name to narrow the list.",
        ),
      );
    for (const n of options) {
      const b = item(n, detail(n), n.degree);
      b.onclick = () => findPath(n);
      area.append(b);
    }
  } catch (err) {
    if (seq === pathSeq) area.textContent = err.message;
  }
};
async function findPath(n) {
  const seq = ++pathSeq,
    area = $("route");
  area.textContent = "Checking connections…";
  try {
    const result = await api("path", { id: current.center.id, target: n.id });
    if (seq !== pathSeq) return;
    area.replaceChildren();
    const bothCompanies =
      idTypes[result.start.kind] && idTypes[result.end.kind];
    if (bothCompanies) {
      const same = current.identifiers?.some(
        (e) => e.peer.id === result.end.id,
      );
      area.append(
        el(
          "p",
          same
            ? "These records have a direct ID match."
            : "No verified ID match between these records. An indirect path does not establish identity.",
          "identityNote",
        ),
      );
    }
    const hopLimit = Number(result.max_hops_checked) || 3;
    const hopWord =
      hopLimit === 1
        ? "one link"
        : hopLimit === 2
          ? "two links"
          : hopLimit === 3
            ? "three links"
            : hopLimit + " links";
    if (!result.steps.length) {
      const truncSuffix = result.truncated
        ? " Upstream search results were truncated, so additional connections may exist outside the returned sample."
        : " Other connections may exist.";
      area.append(
        el(
          "p",
          "No path of up to " +
            hopWord +
            " to " +
            n.label +
            (liveMode ? " in the returned live records." : " in this copy.") +
            truncSuffix,
        ),
      );
      return;
    }
    const pathStepStates = result.steps.map((s) =>
      String(s.evidence_state || "possible").toLowerCase(),
    );
    const pathHasExcluded =
      String(result.evidence_state || "").toLowerCase() === "excluded" ||
      pathStepStates.some((st) => ["excluded", "rejected", "disproved"].includes(st));
    const pathHasUnverified =
      !pathHasExcluded &&
      (String(result.evidence_state || "").toLowerCase() === "possible" ||
        pathStepStates.some((st) => st !== "verified"));
    const truncNote = result.truncated
      ? " Upstream results were truncated (searched up to " + hopWord + "); additional paths may exist."
      : "";
    area.append(
      el(
        "p",
        (pathHasExcluded
          ? "Warning: This path includes an excluded connection and cannot support checked findings."
          : pathHasUnverified
            ? "Note: This path includes an unverified or possible connection — verify independently before citing."
            : "One shortest path in these records. Select a record to open its map.") + truncNote,
      ),
    );
    function stop(node) {
      const b = el("button", node.label, "stop");
      b.append(el("small", detail(node)));
      b.onclick = () => {
        $("paths").close();
        if (node.id !== current.center.id) openNode(node.id, []);
      };
      area.append(b);
    }
    stop(result.start);
    for (const edge of result.steps) {
      const direction = edge.relation.startsWith("sec")
        ? "↕"
        : edge.outgoing
          ? "↓"
          : "↑";
      const kind = {
        mention: "Client report lists bill",
        self_filed: "Client filed on its own behalf",
        sam: "Same federal registration ID",
        sec_lei: "CIK and LEI on Form N-CEN",
        official_pair: "Reviewed identifiers",
        award_parent: "Parent reported on award",
        seat: "Member listed on committee",
        agency: "Agency label on award",
        grant: "Recipient of grant",
        contract: "Recipient of contract",
        assistance: "Recipient of assistance",
        trip: "Member named in travel report",
        disclosure: "Filer reported transaction, possibly for family",
        gift: "Committee to member campaign",
        link: "Client matched to PAC",
        lobbyist: "Lobbyist listed for client",
        sponsor: "Member sponsored bill",
      };
      const stepSt = String(edge.evidence_state || "possible").toLowerCase();
      const stepPrefix = ["excluded", "rejected", "disproved"].includes(stepSt)
        ? "[Excluded] "
        : stepSt !== "verified"
          ? "[Possible / unverified] "
          : "";
      const step = el(
        "div",
        stepPrefix +
          direction +
          " " +
          (kind[edge.relation] || "Shared " + relationLabel(edge)),
        "step",
      );
      const a = el(
        "a",
        (edge.relation === "link" && stepSt === "verified" ? "Reviewed " : "") +
          edge.date +
          " · Source ↗",
      );
      a.href = edge.url;
      a.target = "_blank";
      a.rel = "noreferrer noopener";
      a.title = reference(edge);
      step.append(a, copyId(edge));
      area.append(step);
      stop(edge.peer);
    }
  } catch (err) {
    if (seq === pathSeq) area.textContent = err.message;
  }
}

function copyId(edge) {
  const id = reference(edge);
  const row = el("span", undefined, "ref");
  const code = el("code", id);
  const copy = el("button", "Copy source ID");
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(id);
      copy.textContent = "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      copy.textContent = "ID selected";
    }
  };
  row.append(code, copy);
  return row;
}
