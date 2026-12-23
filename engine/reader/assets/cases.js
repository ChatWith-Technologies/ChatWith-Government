"use strict";
const $ = (id) => document.getElementById(id);
const article = document.querySelector("article");
const { request } = caseTools;
const types = {
  recipient: "Award recipient",
  lobbying: "Lobbying client",
  sec: "SEC filer",
  lei: "GLEIF entity",
  ein: "IRS nonprofit (EIN)",
  ticker: "SEC ticker",
  sam: "SAM.gov registration",
  registrant: "Lobbying self-filer",
  pac: "Political committee",
  member: "Congress member",
  bill: "Legislation",
  committee: "Committee",
};
const localTypes = {
  recipient: "Award recipient",
  lobbying: "Lobbying client",
  sec: "SEC filer",
  lei: "GLEIF entity",
  sam: "SAM.gov registration",
  registrant: "Lobbying self-filer",
};
const liveTypes = {
  lobbying: "Lobbying client",
  sec: "SEC / Ticker / EIN / LEI",
  pac: "Political committee",
  member: "Congress member",
  bill: "Legislation",
  committee: "Committee",
};
let current,
  cases = [],
  busy = false;
const startMorning = location.hash === "#morning";
window.addEventListener("hashchange", () => {
  if (location.hash === "#morning") {
    run(() => morning());
  }
});
if (location.hash && !startMorning)
  history.replaceState(null, "", location.pathname);
function el(tag, value, cls) {
  const e = document.createElement(tag);
  if (value !== undefined) e.textContent = value;
  if (cls) e.className = cls;
  return e;
}
function button(label, fn, cls) {
  const b = el("button", label, cls);
  b.onclick = fn;
  return b;
}
function link(label, url) {
  const a = el("a", label);
  a.href = url;
  return a;
}
function stamp(iso) {
  return new Date(iso).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}
function error(e) {
  const box = document.querySelector("dialog[open]");
  const target = box?.querySelector('[role="alert"]') || $("error");
  target.hidden = false;
  target.textContent = e.message;
  target.scrollIntoView({ block: "nearest" });
}
for (const d of document.querySelectorAll("dialog:not(#caseSave)")) {
  const alert = el("p", undefined, "saveError");
  alert.setAttribute("role", "alert");
  d.append(alert);
  d.onclose = () => (alert.textContent = "");
  d.oncancel = (e) => {
    if (busy) e.preventDefault();
  };
  d.querySelector("[data-close]").onclick = () => {
    if (!busy) d.close();
  };
}
async function run(task) {
  if (busy) return;
  busy = true;
  $("newCase").disabled = $("begin").disabled = true;
  $("notes").readOnly = true;
  $("error").hidden = true;
  try {
    await task();
  } catch (e) {
    error(e);
  } finally {
    $("notes").readOnly = false;
    $("newCase").disabled = $("begin").disabled = false;
    busy = false;
  }
}
function showList() {
  const q = $("find").value.trim().toLowerCase();
  $("list").replaceChildren();
  for (const c of cases.filter((c) => c.name.toLowerCase().includes(q))) {
    const b = button("", () => openCase(c.id), "line");
    b.append(el("strong", c.name), el("small", stamp(c.updated)));
    b.setAttribute("aria-current", String(c.id === current?.id));
    $("list").append(b);
  }
  if (q && !$("list").children.length)
    $("list").append(el("p", "No matching cases.", "hint"));
}
$("find").oninput = showList;
function dirty() {
  return current && current.notes !== $("notes").value;
}
window.onbeforeunload = (e) => {
  if (
    dirty() ||
    busy ||
    $("compose").open ||
    ($("guide").open && $("guide").dataset.dirty === "true")
  ) {
    e.preventDefault();
    e.returnValue = true;
  }
};
$("notes").oninput = () => {
  $("saveNotes").disabled = !dirty();
  $("noteState").textContent = dirty() ? "Unsaved changes" : "";
};
async function commit(name = current.name) {
  const updated = await request("edit", {
    name,
    notes: $("notes").value,
    version: current.version,
  });
  display(updated);
  $("noteState").textContent = "Saved on this computer";
}
$("saveNotes").onclick = () => run(() => commit());
// Save pending notes before navigating from a case into its graph or review.
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[href]");
  if (
    !a ||
    a.target === "_blank" ||
    a.download ||
    e.ctrlKey ||
    e.metaKey ||
    e.shiftKey
  )
    return;
  if (busy) {
    e.preventDefault();
    return;
  }
  if (!dirty()) return;
  e.preventDefault();
  const url = a.href;
  run(async () => {
    await commit();
    busy = false;
    location.assign(url);
  });
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted && current && !dirty()) openCase(current.id);
});
function display(c) {
  if (location.hash === "#morning")
    history.replaceState(null, "", location.pathname);
  current = c;
  caseTools.setActive(c.id);
  $("morning").hidden = true;
  $("morningOpen").removeAttribute("aria-current");
  $("welcome").hidden = true;
  article.hidden = false;
  $("title").textContent = c.name;
  $("updated").textContent = "Last used " + stamp(c.updated);
  $("notes").value = c.notes;
  $("notes").oninput();
  cases = [c, ...cases.filter((x) => x.id !== c.id)];
  showList();
  const suffix = "#case=" + encodeURIComponent(c.id);
  $("reviewLink").href = "/companies" + suffix;
  $("mapLink").href = $("openMap").href = "/explore" + suffix;
  $("company").replaceChildren();
  $("connections").replaceChildren();
  $("resume").hidden = true;
  for (const entry of c.entries) renderEntry(entry, suffix);
  $("companyTotal").textContent = $("company").children.length;
  if (!$("company").children.length)
    $("company").append(
      el("p", "Find a company by name or record ID.", "hint"),
    );
  if (!$("connections").children.length)
    $("connections").append(
      el(
        "p",
        "Pin a connection from its evidence panel or save a view from the map.",
        "hint",
      ),
    );
}
async function enter(c) {
  resetBoard();
  $("find").value = $("filterDocs").value = $("docStatus").textContent = "";
  $("docs").replaceChildren();
  $("analyzeFiles").hidden = true;
  $("docTotal").textContent = "";
  const tabs = document.querySelectorAll(".caseTabs button");
  tabs.forEach((tab) => (tab.disabled = true));
  try {
    display(c);
    if (document.activeElement !== document.body) $("title").focus();
    await documents();
    if (c.hasWatches) checkCaseBadge(c.id);
  } finally {
    tabs.forEach((tab) => (tab.disabled = false));
  }
}
function openCase(id) {
  return run(async () => {
    if (dirty()) await commit();
    await enter(await request("open", { case: id }));
  });
}
function edit(rename = false) {
  if (busy) return;
  const d = $("edit");
  d.querySelector("h2").textContent = rename ? "Rename case" : "New case";
  $("caseName").value = rename ? current.name : "";
  $("confirmName").onclick = () =>
    run(async () => {
      const name = $("caseName").value.trim();
      if (!name) throw Error("Enter a case name.");
      if (rename) await commit(name);
      else {
        if (dirty()) await commit();
        const c = await request("create", { name });
        d.close();
        await enter(c);
      }
      d.close();
    });
  d.showModal();
  $("caseName").select();
}
$("caseName").onkeydown = (e) => {
  if (e.key === "Enter") $("confirmName").click();
};
$("begin").onclick = $("newCase").onclick = () => edit();
$("rename").onclick = () => edit(true);
function removal(title, description, task) {
  const d = $("confirm");
  d.querySelector("h3").textContent = "Remove " + title + "?";
  d.querySelector("p").textContent = description;
  $("remove").onclick = () =>
    run(async () => {
      await task();
      d.close();
    });
  d.showModal();
}
function row(parent, title, detail, actions, remove) {
  const r = el("div", undefined, "fileRow"),
    body = el("div"),
    buttons = el("div", undefined, "actions");
  body.append(el("strong", title), el("small", detail));
  const drop = button("\u00d7", remove, "remove");
  drop.title = "Remove " + title;
  drop.setAttribute("aria-label", drop.title);
  buttons.append(...actions, drop);
  r.append(body, buttons);
  parent.append(r);
  return body;
}
function renderEntry({ kind, data: d, key, added }, suffix) {
  const company = kind === "company";
  let title,
    detail,
    url = "/explore" + suffix + "&entry=" + key,
    action = "Open",
    actions = [];
  if (company) {
    title = d.center.label;
    detail = (types[d.center.kind] || d.center.kind) + " \u00b7 " + d.center.id;
    url = "/explore" + suffix + "&id=" + encodeURIComponent(d.center.id);
    action = "Explore";
    actions.push(button("History", () => openCompanyHistory(d.center.id)));
    actions.push(button("Activity", () => openActivity(d.center.id)));
  } else if (kind === "history") {
    title = d.record.title;
    detail =
      d.record.company +
      " \u00b7 " +
      d.record.source +
      " \u00b7 " +
      (d.record.date || "Date unknown");
    if (d.record.url) actions.push(sourceLink(d.record.url));
    actions.push(button("View pin", () => openCompanyPin(key)));
    url = "";
  } else if (kind === "review") {
    title = d.left.label + " / " + d.right.label;
    detail = "Company comparison \u00b7 Open to check the current decision";
    url = "/companies" + suffix + "&item=" + encodeURIComponent(d.id);
    action = "Review";
  } else if (kind === "view") {
    title = d.name;
    detail = "Saved " + stamp(added) + " \u00b7 " + d.center.label;
    if ($("resume").hidden) {
      $("resume").hidden = false;
      $("resume").querySelector("h3").textContent = title;
      $("resume").querySelector("a").href = url;
    }
  } else if (kind === "path") {
    const steps = d.steps || [];
    const chainLabels = steps.length
      ? steps.map((s) => caseTools.label(s.from)).concat([caseTools.label(steps.at(-1).to)])
      : [d.start?.label || "", d.end?.label || ""];
    const viaLabels = (d.intermediates || []).map((n) => caseTools.label(n));
    const relLabels = steps.map((s) => caseTools.verbs[s.relation] || s.relation);
    title = chainLabels.join(" \u2192 ");
    detail =
      steps.length +
      "-hop path" +
      (viaLabels.length ? " via " + viaLabels.join(" \u2192 ") : "") +
      " \u00b7 " +
      relLabels.join(" \u2192 ") +
      " \u00b7 Not a direct link";
    url = d.start?.id
      ? "/explore" + suffix + "&id=" + encodeURIComponent(d.start.id)
      : "";
    action = "Explore";
    steps.forEach((s, idx) => {
      if (/^https:\/\//i.test(s.url || "")) {
        const srcLink = link("Hop " + (idx + 1) + " source", s.url);
        srcLink.target = "_blank";
        srcLink.rel = "noopener noreferrer";
        actions.push(srcLink);
      }
    });
  } else {
    const e = d.edge;
    const viaNames = (e.via || []).map((n) => caseTools.label(n));
    title = viaNames.length
      ? [d.center.label, ...viaNames, e.peer.label].join(" \u2192 ")
      : d.center.label + " \u00b7 " + e.peer.label;
    detail =
      (viaNames.length ? "Multi-hop via " + viaNames.join(" \u2192 ") : "Pinned") +
      " \u00b7 " +
      (caseTools.verbs[e.relation] || e.relation) +
      " \u00b7 " +
      (e.date || "Date unavailable");
    action = "Evidence";
    if (/^https:\/\//i.test(e.url)) {
      const source = link("Source", e.url);
      source.target = "_blank";
      source.rel = "noopener noreferrer";
      actions.push(source);
    }
  }
  if (url) actions.push(link(action, url));
  row($(company ? "company" : "connections"), title, detail, actions, () =>
    removal(
      title,
      "This removes only the saved item from this case.",
      async () => {
        if (dirty()) await commit();
        const updated = await request("remove", { entry: key });
        // Keep any changes made by another tab visible.
        display(updated);
      },
    ),
  );
}
function populateSourceOptions(isLive) {
  $("source").replaceChildren();
  if (isLive) {
    $("source").add(new Option("All live public records", ""));
    for (const [key, name] of Object.entries(liveTypes))
      $("source").add(new Option(name, key));
  } else {
    $("source").add(new Option("All company records", "company"));
    for (const [key, name] of Object.entries(localTypes))
      $("source").add(new Option(name, key));
  }
}
populateSourceOptions(false);
let searchSeq = 0;
async function search(offset = 0) {
  const seq = ++searchSeq,
    query = $("term").value.trim(),
    hits = $("hits");
  hits.replaceChildren();
  if (!query) return;
  try {
    const res = await fetch("/api/local/explore", {
      method: "POST",
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        "X-ChatWith-CSRF": document.querySelector('meta[name="cw-csrf"]')
          .content,
      },
      body: JSON.stringify({
        action: "search",
        query,
        kind: $("source").value,
        offset,
      }),
    });
    const data = await res.json();
    if (seq !== searchSeq) return;
    if (!res.ok) throw Error(data.error);
    for (const n of data.matches) {
      const b = button(
        "",
        () =>
          run(async () => {
            if (dirty()) await commit();
            display(await request("save", { kind: "company", id: n.id }));
            $("searchDialog").close();
            if (!$("activity").hidden) {
              resetActivity();
              await loadActivity();
            }
          }),
        "line",
      );
      b.append(
        el("strong", n.label),
        el(
          "small",
          (types[n.kind] || n.kind) + " \u00b7 " + n.id + " \u00b7 Save to this case",
        ),
      );
      hits.append(b);
    }
    if (!data.matches.length)
      hits.textContent =
        "No matches in this record type. Try a different name or type.";
    if (offset)
      hits.append(button("Previous", () => search(Math.max(0, offset - 20))));
    if (data.more) hits.append(button("Next", () => search(offset + 20)));
    hits.scrollTop = 0;
  } catch (e) {
    if (seq === searchSeq) hits.textContent = e.message;
  }
}
$("source").onchange = $("term").oninput = () => search();
$("addCompany").onclick = () => {
  if (busy) return;
  $("term").value = "";
  search();
  $("searchDialog").showModal();
  $("term").focus();
};

function documentActions(d) {
  const args = { document: d.id };
  const download = button("Download", () =>
    run(async () => {
      const r = await request("download", args);
      const blob = new Blob(
        [Uint8Array.from(atob(r.content), (c) => c.charCodeAt(0))],
        { type: "application/octet-stream" },
      );
      const url = URL.createObjectURL(blob);
      const a = link("", url);
      a.download = r.name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    }),
  );
  const preview = button("Read text", () =>
    run(async () => {
      const r = await request("preview", args);
      const box = $("preview");
      box.querySelector("h3").textContent = d.name;
      box.querySelector("pre").textContent =
        (r.text || "No text available. Download to check the original.") +
        (r.truncated
          ? "\nPreview ends here. Download for the full document."
          : "");
      box.showModal();
    }),
  );
  const original = /\.(docx|png|jpe?g)$/i.test(d.name);
  return { args, download, preview, original };
}
let docSeq = 0;
async function documents() {
  const seq = ++docSeq,
    query = $("filterDocs").value.trim();
  const { documents: items } = await request("documents", { query });
  if (seq !== docSeq) return;
  $("analyzeFiles").hidden = !items.length && !query;
  $("filterDocs").hidden = !query && !items.length;
  $("docTotal").textContent = query ? items.length + " matching" : items.length;
  $("docs").replaceChildren();
  if (!items.length && query)
    $("docs").textContent = "No matching names or extracted text.";
  for (const d of items) {
    const { args, download, preview, original } = documentActions(d);
    const detail =
      stamp(d.date) +
      " \u00b7 " +
      d.size.toLocaleString() +
      " bytes" +
      (original
        ? " \u00b7 Original only"
        : d.partial
          ? " \u00b7 Text incomplete"
          : "");
    const body = row(
      $("docs"),
      d.name,
      detail,
      original ? [download] : [preview, download],
      () =>
        removal(
          d.name,
          "Delete the copy and its text from this case. Your original file stays in place.",
          async () => {
            await request("removeDocument", { ...args, sha256: d.sha256 });
            $("docStatus").textContent = "Copy removed.";
            await documents();
          },
        ),
    );
    const proof = el("details");
    proof.append(
      el("summary", "File receipt"),
      el("small", "SHA-256 " + d.sha256),
    );
    body.append(proof);
  }
}
$("filterDocs").oninput = () => documents().catch(error);
$("attach").onclick = () => {
  if (!busy) $("files").click();
};
function read(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(Error("Could not read file."));
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.readAsDataURL(file);
  });
}
$("files").onchange = () =>
  run(async () => {
    const files = Array.from($("files").files);
    $("files").value = "";
    $("docStatus").textContent = await uploadCaseFiles(files, $("docStatus"));
  });
async function uploadCaseFiles(files, status) {
  const failures = [];
  let added = 0,
    duplicates = 0;
  for (const file of files) {
    status.textContent = "Adding " + file.name;
    try {
      if (!file.size || file.size > 20 * 1024 * 1024)
        throw Error("Choose a nonempty file up to 20 MB.");
      const { duplicate } = await request("upload", {
        name: file.name,
        content: await read(file),
      });
      if (duplicate) duplicates++;
      else added++;
    } catch (e) {
      failures.push(file.name + " \u2014 " + e.message);
    }
  }
  const message = [
    added + " added.",
    duplicates ? duplicates + " already saved." : "",
    ...failures,
  ].join(" ");
  $("filterDocs").value = "";
  await documents();
  return message;
}
window.addEventListener("DOMContentLoaded", () =>
  run(async () => {
    const saved = await request("list");
    cases = saved.cases;
    if (saved.mode === "live_public_api") {
      populateSourceOptions(true);
      const tierLabel =
        saved.apiTier?.mode === "api_key_configured"
          ? "Live public API (API key configured — server-enforced depth)"
          : "Live public API (Free tier)";
      $("recordStatus").replaceChildren(
        el("p", tierLabel + " · Local case files & documents stay on this computer.", "hint"),
      );
    } else {
      $("recordStatus").replaceChildren(refreshSummary(saved.refresh));
    }
    showList();
    const id = caseTools.id || cases[0]?.id;
    if (startMorning) await morning();
    else if (id) await enter(await request("open", { case: id }));
    else $("welcome").hidden = false;
  }),
);
