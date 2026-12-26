"use strict";
const $ = (id) => document.getElementById(id);
const article = document.querySelector("article");
const types = {
  recipient: "USAspending",
  lobbying: "Lobbying client",
  sec: "SEC filer",
  lei: "GLEIF legal entity",
  ein: "IRS nonprofit (EIN)",
  sam: "SAM.gov",
  registrant: "Lobbying self-filer",
  pac: "Political committee",
  member: "Congress member",
  bill: "Legislation",
  committee: "Committee",
};
const labels = {
  recipient: "UEI",
  lobbying: "Registrant / client",
  sec: "CIK / Ticker",
  lei: "LEI",
  ein: "EIN",
  sam: "UEI",
  registrant: "Registrant",
  pac: "FEC ID",
  member: "Bioguide",
  bill: "Bill ID",
  committee: "Committee",
};
const livePickerTypes = {
  lobbying: "Lobbying client",
  sec: "SEC / Ticker / EIN / LEI",
  pac: "Political committee",
  member: "Congress member",
  bill: "Legislation",
  committee: "Committee",
};
let isLiveMode = false;
const relations = {
  award_parent: "Award parent link",
  link: "Reviewed PAC",
  mention: "Bill mention",
  lobbyist: "Lobbyist",
  sam: "SAM.gov registration",
  self_filed: "Self-filing",
  sec_lei: "Filed ID match",
  official_pair: "Reviewed IDs",
  parent: "Direct parent lead",
  ultimate: "Ultimate parent lead",
  sec3: "SEC Form 3",
  sec4: "SEC Form 4",
  sec5: "SEC Form 5",
  contract: "Contract",
  grant: "Grant",
  assistance: "Assistance",
};
function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
function identifier(n) {
  const value = n.id.slice(n.id.indexOf(":") + 1);
  const prefix = labels[n.kind] || n.kind;
  return (
    prefix + " " + (n.kind === "sec" && /^\d+$/.test(value) ? value.padStart(10, "0") : value)
  );
}
function link(text, url) {
  const a = node("a", text + " ↗");
  a.href = url.startsWith("/explore#") ? caseTools.scope(url) : url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}
const number = (n) => n.toLocaleString("en-US");
function dollars(raw) {
  const [d, c = ""] = raw.split(".");
  return "$" + number(BigInt(d)) + "." + c.padEnd(2, "0");
}
async function api(action, body = {}, path = "/api/local/companies") {
  const res = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ChatWith-CSRF": document.querySelector('meta[name="cw-csrf"]').content,
    },
    body: JSON.stringify({ action, ...body }),
  });
  const result = await res.json();
  if (!res.ok) throw new Error(result.error || "Unable to read local records.");
  return result;
}
function error(e, retryId = current?.id) {
  $("error").textContent = e.message;
  $("error").hidden = false;
  if (retryId) {
    const retry = node("button", "Reload comparison");
    retry.onclick = () => openItem(retryId);
    $("error").append(" ", retry);
  }
}
const fragment = new URLSearchParams(location.hash.slice(1));
if (location.hash) history.replaceState(null, "", location.pathname);
let state = "pending",
  offset = 0,
  scope = fragment.get("record") || "",
  current = null,
  items = [],
  serial = 0,
  busy = false;
const drafts = new Map();
$("note").oninput = () => {
  if (current) drafts.set(current.id, $("note").value);
};
function highlight() {
  for (const b of $("queue").children)
    b.setAttribute("aria-current", String(b.dataset.id === current?.id));
}
function queueItem(item) {
  const b = node("button", item.lhs, "line");
  b.dataset.id = item.id;
  b.title = item.lhs + " / " + item.rhs;
  b.append(
    node("span", item.firm ? "Filed by " + item.firm : item.rhs),
    node(
      "small",
      item.a.split(":").slice(1).join(":") +
        " · " +
        item.b.split(":").slice(1).join(":"),
    ),
  );
  b.onclick = () => openItem(item.id, true);
  return b;
}
async function list(auto = true) {
  const seq = ++serial;
  if (auto) {
    article.hidden = true;
    $("empty").hidden = true;
  }
  $("error").hidden = true;
  $("scope").hidden = !scope;
  for (const s of ["pending", "approved", "rejected"])
    $(s).setAttribute("aria-pressed", String(s === state));
  try {
    const r = await api("list", {
      status: state,
      offset,
      query: $("search").value,
      record: scope,
    });
    if (seq !== serial) return;
    if (r.mode === "live_public_api") {
      isLiveMode = true;
      $("liveLookup").hidden = false;
    }
    const n = r.counts[state];
    if (offset && offset >= n) {
      offset = Math.max(0, offset - 20);
      return list(auto);
    }
    items = r.items;
    for (const [s, c] of Object.entries(r.counts))
      $(s).querySelector("b").textContent = number(c);
    $("queue").replaceChildren(...items.map(queueItem));
    highlight();
    $("range").textContent = n
      ? offset + 1 + "–" + (offset + items.length) + " of " + number(n)
      : "No matches";
    $("prev").disabled = !offset;
    $("next").disabled = offset + items.length >= n;
    if (auto) {
      $("queue").scrollTop = 0;
      if (items.length) await openItem(items[0].id);
      else {
        current = null;
        article.hidden = true;
        $("empty").hidden = false;
        $("empty").textContent = isLiveMode
          ? "No " +
            state +
            " comparisons yet. Use Live Public Record Lookup above or select + Compare to review two live records."
          : "No " +
            state +
            " comparisons here. Change the filter or compare two records.";
      }
    }
  } catch (e) {
    if (seq === serial) error(e);
  }
}
async function openItem(id, focus = false) {
  if (busy) return;
  const seq = ++serial;
  $("error").hidden = true;
  article.hidden = true;
  $("empty").hidden = true;
  try {
    const r = await api("case", { id });
    if (seq === serial) {
      render(r);
      if (focus && innerWidth <= 970) $("question").focus();
    }
  } catch (e) {
    if (seq === serial) error(e, id);
  }
}
function card(record, e, left) {
  const c = record.center;
  const box = node("section", undefined, "card");
  box.append(
    node("div", types[c.kind], "badge"),
    node("h3", c.label),
    node("p", identifier(c), "key"),
  );
  if (record.graphLabel)
    box.append(
      node("p", "Map label for this ID · " + record.graphLabel, "key"),
    );
  const facts = node("dl");
  function fact(title, value) {
    const row = node("div");
    row.append(node("dt", title), node("dd", value));
    facts.append(row);
  }
  if (e && left) {
    fact("FY " + e.year, dollars(e.amount) + " obligated");
    fact("Awards", number(e.awards) + " in this record");
    fact("Example", e.award);
    fact("Agency", e.agency);
    fact("Action date", e.action);
  } else if (e) {
    fact("Filed by", e.firm);
    fact("Period", e.period);
    fact("Bill listed", e.bill.toUpperCase());
    fact("Bills in copy", record.groups.mention || 0);
    fact("PAC links", record.groups.link || 0);
  } else {
    fact("Links in copy", number(c.degree));
    fact("ID matches", number(record.identifiers.length));
    for (const edge of record.identifiers)
      fact(types[edge.peer.kind], identifier(edge.peer));
  }
  const sources = node("div", undefined, "sources");
  if (e)
    sources.append(
      link(left ? "Award record" : "Lobbying filing", left ? e.url : e.filing),
    );
  sources.append(link("Open map", "/explore#" + encodeURIComponent(c.id)));
  const saveRecord = node("button", "Save company");
  saveRecord.onclick = () =>
    caseTools.offer({ kind: "company", id: c.id }, c.label);
  sources.append(saveRecord);
  box.append(facts, sources);
  const extra = node("details");
  extra.append(node("summary", "Related records · " + number(c.degree)));
  const shown = [
    ...record.identifiers,
    ...record.edges.filter(
      (o) =>
        !record.identifiers.some(
          (i) => i.relation === o.relation && i.peer.id === o.peer.id,
        ),
    ),
  ];
  for (const edge of shown) {
    const name =
      edge.peer.kind === "bill"
        ? edge.peer.id.slice(5).toUpperCase()
        : edge.peer.label;
    const rel =
      (edge.relation === "parent" || edge.relation === "ultimate") &&
      !edge.outgoing
        ? "Child lead"
        : relations[edge.relation] || edge.relation;
    extra.append(link(rel + " · " + name + " · " + edge.date, edge.url));
  }
  if (shown.length < c.degree)
    extra.append(node("p", "Open the map for all connections."));
  if (!shown.length) extra.append(node("p", "No related records here."));
  const other = Object.values(record.other).reduce((n, x) => x + n, 0);
  if (other) {
    const compare = node(
      "a",
      "Other comparisons · " +
        number(other) +
        " (" +
        number(record.other.approved || 0) +
        " approved)",
    );
    compare.href = caseTools.scope(
      "/companies#record=" + encodeURIComponent(c.id),
    );
    compare.target = "_blank";
    compare.rel = "noopener noreferrer";
    extra.querySelector("summary").after(compare);
  }
  box.append(extra);
  if (record.committees) {
    const pac = node("details");
    pac.append(node("summary", "Political contributions"));
    pac.append(
      node(
        "p",
        "The committee reported these gifts. This does not show a payment by the company or a reason for a vote.",
      ),
    );
    for (const entry of record.committees) {
      const match = entry.link;
      pac.append(
        link(match.peer.label + " · match reviewed " + match.date, match.url),
      );
      for (const gift of entry.gifts)
        pac.append(
          link(gift.peer.label + " campaign · " + gift.date, gift.url),
        );
      if (entry.total)
        pac.append(
          link(
            "Committee map · " + number(entry.total) + " campaign links",
            "/explore#" + encodeURIComponent(match.peer.id),
          ),
        );
      else pac.append(node("p", "No direct gifts in this copy."));
    }
    box.append(pac);
  }
  return box;
}
$("savePair").onclick = () =>
  caseTools.offer(
    { kind: "review", id: current.id },
    current.left.center.label + " / " + current.right.center.label,
  );
function render(r) {
  current = r;
  highlight();
  article.hidden = false;
  $("empty").hidden = true;
  $("status").textContent = $("status").dataset.status = r.status;
  $("basis").textContent = r.evidence ? "Name comparison" : "Manual comparison";
  $("why").textContent = r.evidence
    ? "The names match after formatting changes. No shared ID confirms this pair. Check subsidiaries and separate registrations."
    : "You selected these records. Check their source IDs and dates before linking them.";
  $("compare").replaceChildren(
    card(r.left, r.evidence, true),
    card(r.right, r.evidence, false),
  );
  const pending = r.status === "pending";
  for (const id of ["note", "noteLabel", "yes", "no"]) $(id).hidden = !pending;
  $("reopen").hidden = pending;
  $("note").value = pending ? drafts.get(r.id) || "" : "";
  $("reviewTitle").textContent = pending
    ? "Your decision"
    : r.status === "approved"
      ? "Approved for your workspace"
      : "Rejected for your workspace";
  $("saved").textContent = r.history.length
    ? "Saved locally · " + new Date(r.history[0].stamp).toLocaleString()
    : "";
  $("log").hidden = !r.history.length;
  $("log").open = false;
  $("log")
    .querySelector("ol")
    .replaceChildren(
      ...r.history.map((d) => {
        const li = node(
          "li",
          (d.status === "pending" ? "Reopened" : d.status) +
            " · " +
            new Date(d.stamp).toLocaleString(),
        );
        if (d.note) li.append(node("p", d.note));
        return li;
      }),
    );
  $("date").textContent =
    "Queue checked " +
    r.checked.slice(0, 10) +
    " UTC." +
    (r.evidence
      ? " USAspending archive dated " + r.evidence.fileDate + "."
      : "");
}
function lock(value) {
  busy = value;
  for (const id of [
    "yes",
    "no",
    "reopen",
    "advance",
    "new",
    "pending",
    "approved",
    "rejected",
    "search",
    "scope",
    "note",
  ])
    $(id).disabled = value;
}
async function decide(status) {
  if (!current || busy) return;
  const { id, snapshot, version } = current;
  ++serial;
  lock(true);
  try {
    const result = await api("decide", {
      id,
      snapshot,
      version,
      note: $("note").value,
      status,
    });
    drafts.delete(id);
    render(result);
    await list(false);
  } catch (e) {
    error(e);
    $("error").scrollIntoView({ block: "nearest" });
  } finally {
    lock(false);
  }
}
$("yes").onclick = () => decide("approved");
$("no").onclick = () => decide("rejected");
$("reopen").onclick = () => decide("pending");
$("back").onclick = () => $("search").focus();
$("advance").onclick = () => {
  const i = items.findIndex((x) => x.id === current.id);
  if (state === "pending" && items[i + 1]) openItem(items[i + 1].id, true);
  else {
    offset = state === "pending" && !$("next").disabled ? offset + 20 : 0;
    state = "pending";
    list();
  }
};
for (const s of ["pending", "approved", "rejected"])
  $(s).onclick = () => {
    state = s;
    offset = 0;
    list();
  };
$("prev").onclick = () => {
  if (!busy) {
    offset = Math.max(0, offset - 20);
    list();
  }
};
$("next").onclick = () => {
  if (!busy) {
    offset += 20;
    list();
  }
};
$("search").oninput = () => {
  offset = 0;
  list();
};
$("scope").onclick = () => {
  scope = "";
  offset = 0;
  list();
};
let picks = [];
function picker(index, initial) {
  const box = node("section"),
    label = node("label", "Record " + (index + 1)),
    select = node("select"),
    input = node("input"),
    hits = node("div", undefined, "hits"),
    chosen = node("div", undefined, "chosen");
  label.htmlFor = select.id = "kind" + index;
  const activeTypes = isLiveMode ? livePickerTypes : types;
  for (const [k, v] of Object.entries(activeTypes)) select.add(new Option(v, k));
  select.value = initial in activeTypes ? initial : Object.keys(activeTypes)[0];
  input.type = "search";
  input.placeholder = "Name or ID";
  input.setAttribute("aria-label", "Search record " + (index + 1));
  input.maxLength = 120;
  input.autocomplete = "off";
  let serial = 0;
  async function lookup() {
    const seq = ++serial;
    picks[index] = null;
    chosen.textContent = "";
    $("add").disabled = true;
    hits.replaceChildren();
    if (!input.value.trim()) return;
    try {
      const r = await api(
        "search",
        { query: input.value, kind: select.value },
        "/api/local/explore",
      );
      if (seq !== serial) return;
      for (const n of r.matches) {
        const b = node("button", n.label, "line");
        b.append(node("small", identifier(n)));
        b.onclick = () => {
          picks[index] = n.id;
          chosen.textContent = n.label + " · " + identifier(n);
          hits.replaceChildren();
          $("add").disabled = !(picks[0] && picks[1]);
        };
        hits.append(b);
      }
      if (!r.matches.length) hits.textContent = "No local match.";
      if (r.more)
        hits.append(node("p", "More results exist. Narrow the search."));
    } catch (e) {
      if (seq === serial) hits.textContent = e.message;
    }
  }
  input.oninput = select.onchange = lookup;
  box.append(label, select, input, chosen, hits);
  return box;
}
$("new").onclick = () => {
  picks = [];
  $("add").disabled = true;
  $("pickError").textContent = "";
  $("pickers").replaceChildren(
    picker(0, isLiveMode ? "lobbying" : "recipient"),
    picker(1, isLiveMode ? "pac" : "lobbying"),
  );
  $("picker").showModal();
};
let liveCompareAnchor = null;
async function runLiveLookup() {
  const q = $("liveQuery").value.trim();
  const out = $("liveResults");
  out.replaceChildren();
  if (q.length < 2) {
    out.textContent = "Enter at least 2 characters to search live public records.";
    return;
  }
  out.textContent = "Searching live public records…";
  try {
    const r = await api("lookup", { query: q, kind: $("liveKind").value });
    out.replaceChildren();
    if (!r.matches.length) {
      out.textContent = "No matching public records found.";
      return;
    }
    for (const n of r.matches) {
      const row = node("div", undefined, "line");
      row.style.display = "flex";
      row.style.justifyContent = "space-between";
      row.style.alignItems = "center";
      row.style.gap = "8px";
      row.style.padding = "8px 10px";
      const info = node("div");
      info.append(
        node("strong", n.label),
        node("div", (types[n.kind] || n.kind) + " · " + identifier(n), "key"),
      );
      const btns = node("div", undefined, "sources");
      btns.append(link("Explore", "/explore#" + encodeURIComponent(n.id)));
      if (n.source_url) btns.append(link("Source", n.source_url));
      const cmpBtn = node(
        "button",
        liveCompareAnchor && liveCompareAnchor.id !== n.id
          ? "Compare with " + liveCompareAnchor.label.slice(0, 18)
          : liveCompareAnchor?.id === n.id
            ? "Selected for compare"
            : "Compare",
      );
      cmpBtn.onclick = async () => {
        if (!liveCompareAnchor || liveCompareAnchor.id === n.id) {
          liveCompareAnchor = liveCompareAnchor?.id === n.id ? null : n;
          await runLiveLookup();
          return;
        }
        const first = liveCompareAnchor;
        liveCompareAnchor = null;
        try {
          const added = await api("add", { a: first.id, b: n.id });
          state = added.status;
          scope = "";
          offset = 0;
          $("search").value = "";
          render(added);
          await list(false);
          $("question").focus();
        } catch (err) {
          error(err);
        }
      };
      btns.append(cmpBtn);
      const saveBtn = node("button", "Save to case");
      saveBtn.onclick = () => caseTools.offer({ kind: "company", id: n.id }, n.label);
      btns.append(saveBtn);
      row.append(info, btns);
      out.append(row);
    }
  } catch (e) {
    out.textContent = e.message;
  }
}
$("liveSearchBtn").onclick = runLiveLookup;
$("liveQuery").onkeydown = (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    runLiveLookup();
  }
};
$("picker").oncancel = (e) => {
  if ($("cancel").disabled) e.preventDefault();
};
$("cancel").onclick = () => $("picker").close();
$("add").onclick = async () => {
  $("add").disabled = true;
  $("cancel").disabled = true;
  try {
    const r = await api("add", { a: picks[0], b: picks[1] });
    $("picker").close();
    state = r.status;
    scope = "";
    offset = 0;
    $("search").value = "";
    render(r);
    await list(false);
    $("question").focus();
  } catch (e) {
    $("pickError").textContent = e.message;
  } finally {
    $("add").disabled = false;
    $("cancel").disabled = false;
  }
};
async function start() {
  const id = fragment.get("item");
  if (id) {
    await openItem(id);
    if (current) {
      state = current.status;
      await list(false);
    }
    return;
  }
  await list();
}
start();
