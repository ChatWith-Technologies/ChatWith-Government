"use strict";
// Uses the case desk's single writer, local API, document controls and dialogs.
const resetBoard = (() => {
  const tabs = {
    overview: "caseOverview",
    briefing: "caseBriefing",
    history: "caseHistory",
    activity: "caseActivity",
    leads: "caseLeads",
    timeline: "caseTimeline",
    board: "caseBoard",
    reports: "caseReports",
  };
  const stages = {
    question: "Open question",
    draft: "Draft",
    checked: "Checked by me",
  };
  const roles = {
    supports: "Supports",
    challenges: "Challenges",
    context: "Context",
  };
  const sourceName = {
    gift: "FEC",
    mention: "Lobbying",
    lobbyist: "Lobbying",
    link: "PAC review",
    self_filed: "Lobbying",
    parent: "GLEIF",
    ultimate: "GLEIF",
    sam: "SAM.gov",
    official_pair: "ID review",
    sponsor: "Congress",
    trip: "House travel",
    seat: "Committee",
    disclosure: "Stock disclosure",
    sec_lei: "SEC and GLEIF",
    sec3: "SEC",
    sec4: "SEC",
    sec5: "SEC",
    contract: "USAspending",
    grant: "USAspending",
    assistance: "USAspending",
    award_parent: "USAspending",
    agency: "USAspending",
  };
  let events = [],
    findings = [],
    sources = new Map(),
    pageSize = 30,
    selection = "",
    editing = null;
  const keyOf = (r) => r.kind + "/" + r.id;
  function show(tab) {
    for (const [panel, id] of Object.entries(tabs)) {
      $(panel).hidden = tab !== panel;
      $(id).setAttribute("aria-pressed", String(panel === tab));
    }
  }
  function clearFindings() {
    selection = "";
    $("statusFilter").value = "";
    $("findText").value = "";
  }
  function clearTimeline() {
    for (const id of ["fromDay", "toDay", "eventSearch", "eventType"])
      $(id).value = "";
    $("order").value = "old";
    pageSize = 30;
  }
  function reset() {
    show("overview");
    resetHistory();
    resetActivity();
    resetLeads();
    $("reportList").replaceChildren();
    $("briefBody").replaceChildren();
    $("morningBack").hidden = true;
    clearTimeline();
    clearFindings();
    sources.clear();
    $("preview").querySelector("pre").textContent = "";
    $("preview").querySelector("h3").textContent = "";
    for (const id of [
      "findingTitle",
      "findingNotes",
      "findingDate",
      "sourceSearch",
    ])
      $(id).value = "";
    events = [];
    findings = [];
    editing = null;
    for (const id of ["events", "findings", "citations"])
      $(id).replaceChildren();
  }
  function empty(parent, title, text, action, fn) {
    const card = el("div", undefined, "emptyBoard");
    card.append(el("h4", title), el("p", text), button(action, fn));
    parent.append(card);
  }
  const nodeLabel = (n) =>
    n && typeof n.label === "string" && n.label
      ? caseTools.label(n)
      : n?.id || "";
  const pathChain = (p) => {
    const steps = p.steps || [];
    const nodes = steps.length
      ? steps.map((s) => nodeLabel(s.from)).concat([nodeLabel(steps.at(-1).to)])
      : [nodeLabel(p.start), nodeLabel(p.end)];
    return nodes.filter(Boolean).join(" \u2192 ");
  };
  const pinName = (e) =>
    e.record
      ? historyName(e.record)
      : e.path
        ? (e.path.hopCount || (e.path.steps || []).length || 2) +
          "-hop path (context only) \u00b7 " +
          pathChain(e.path)
        : caseTools.relationLabel(e.edge) +
          " \u00b7 " +
          e.info.date +
          " " +
          e.edge.date +
          " \u00b7 " +
          e.info.claim;
  async function refresh() {
    const data = await request("board");
    const docs = await request("documents").catch(() => {
      $("error").hidden = false;
      $("error").textContent =
        "Could not open case documents. Check the local copies before relying on their citations.";
      return { documents: [] };
    });
    sources.clear();
    events = data.events;
    findings = data.findings;
    for (const e of events) {
      if (e.record) {
        e.info = { claim: e.record.title, date: e.record.dateLabel };
        e.category = e.record.source;
      } else if (e.path) {
        const via = (e.path.intermediates || [])
          .map(nodeLabel)
          .filter(Boolean)
          .join(" \u2192 ");
        e.info = {
          claim: pathChain(e.path),
          date:
            (e.path.hopCount || (e.path.steps || []).length || 2) + "-hop path",
          limit:
            "Not a direct link" +
            (via ? " (via " + via + ")" : "") +
            ". Multi-hop paths provide context only; pin and cite each direct hop separately to support a finding.",
        };
        e.category = "Multi-hop path";
      } else {
        e.info = caseTools.describe(e.center, e.edge);
        e.category = sourceName[e.edge.relation] || "Other";
      }
      if (e.pin)
        sources.set("pin/" + e.pin, {
          kind: "pin",
          id: e.pin,
          event: e,
          title: pinName(e),
        });
    }
    for (const d of docs.documents)
      sources.set("document/" + d.id, {
        kind: "document",
        id: d.id,
        sha256: d.sha256,
        title: d.name,
        doc: d,
      });
    const select = $("eventType"),
      previous = select.value;
    while (select.length > 3) select.remove(3);
    for (const category of [...new Set(events.map((e) => e.category))].sort())
      select.add(new Option(category, category));
    select.value = previous;
  }
  for (const [panel, id] of Object.entries(tabs)) {
    $(id).onclick = () =>
      run(async () => {
        if (dirty()) await commit();
        if (panel === "reports") {
          show(panel);
          await loadReports();
          return;
        }
        if (panel === "briefing") {
          show(panel);
          await loadBrief();
          return;
        }
        if (panel === "leads") {
          show(panel);
          await loadLeads();
          return;
        }
        if (panel === "activity") {
          show(panel);
          await loadActivity();
          return;
        }
        if (panel === "history") {
          show(panel);
          await loadHistory();
          return;
        }
        if (panel === "overview") {
          await enter(await request("open"));
          return;
        }
        await refresh();
        clearFindings();
        if (panel === "timeline") renderTimeline();
        else renderBoard();
        show(panel);
      });
  }
  function citationDetail(panel, source, ref) {
    if (!source || (ref?.kind === "document" && source.sha256 !== ref.sha256)) {
      panel.append(el("p", "Original unavailable. Recheck this citation."));
      return;
    }
    if (source.doc) {
      const d = source.doc;
      const { original, preview, download } = documentActions(d);
      const controls = el("div", undefined, "actions");
      if (!original) controls.append(preview);
      controls.append(download);
      panel.append(
        el(
          "small",
          "Added " +
            stamp(d.date) +
            " \u00b7 " +
            d.size.toLocaleString() +
            " bytes",
        ),
        el("small", "SHA-256 " + d.sha256),
        controls,
      );
      return;
    }
    if (source.event.record) {
      historyReceipt(panel, source.event.record);
      return;
    }
    if (source.event.path) {
      const p = source.event.path;
      const pathState = String(
        source.event.evidence_state || p.evidence_state || "",
      ).toLowerCase();
      if (["excluded", "rejected", "disproved"].includes(pathState)) {
        panel.append(
          el(
            "p",
            "Excluded path step: " +
              (source.event.review_reason ||
                p.review_reason ||
                "One or more hops in this saved path have been excluded by upstream records; context only."),
            "reviewNotice",
          ),
        );
      } else if (source.event.needs_review || p.needs_review || pathState === "unconfirmed") {
        panel.append(
          el(
            "p",
            "Review required: " +
              (source.event.review_reason ||
                p.review_reason ||
                "One or more hops in this saved path are unconfirmed or disputed; context only."),
            "reviewNotice",
          ),
        );
      }
      panel.append(el("p", source.event.info.limit));
      (p.steps || []).forEach((step, idx) => {
        const stepState = String(step.evidence_state || "").toLowerCase();
        const stepTag = ["excluded", "rejected", "disproved"].includes(stepState)
          ? " \u00b7 EXCLUDED"
          : step.needs_review || stepState === "unconfirmed"
            ? " \u00b7 Needs review"
            : stepState && stepState !== "verified"
              ? " \u00b7 Unverified"
              : "";
        const hopLabel =
          "Hop " +
          (idx + 1) +
          ": " +
          nodeLabel(step.from) +
          " \u2192 " +
          nodeLabel(step.to) +
          " (" +
          (caseTools.verbs[step.relation] || step.relation) +
          (step.date ? " \u00b7 " + step.date : "") +
          stepTag +
          ")";
        panel.append(el("small", hopLabel));
        if (step.review_reason) {
          panel.append(el("p", "Hop " + (idx + 1) + " review notice: " + step.review_reason, "reviewNotice"));
        }
        if (step.url) {
          const hopUrl = link(
            "Hop " + (idx + 1) + " original record \u2197",
            step.url,
          );
          hopUrl.title = "Opens the original site in a new tab";
          hopUrl.target = "_blank";
          hopUrl.rel = "noopener noreferrer";
          panel.append(hopUrl);
        }
      });
      if (p.start?.id)
        panel.append(
          link(
            "Explore path start",
            "/explore#case=" +
              current.id +
              "&id=" +
              encodeURIComponent(p.start.id),
          ),
        );
      return;
    }
    const { center, edge, pin, info } = source.event;
    const evState = String(edge.evidence_state || "").toLowerCase();
    if (source.event.needs_review || evState === "unconfirmed") {
      panel.append(
        el(
          "p",
          "Review required: " +
            (source.event.review_reason ||
              "Upstream public records no longer confirm this connection; historical receipt preserved for human review and cannot support checked findings."),
          "reviewNotice",
        ),
      );
    } else if (["excluded", "rejected", "disproved"].includes(evState)) {
      panel.append(
        el(
          "p",
          "Excluded connection — cannot support checked findings.",
          "reviewNotice",
        ),
      );
    } else if (evState && evState !== "verified") {
      panel.append(
        el(
          "p",
          "Unverified / possible connection — cite only as context until verified.",
          "reviewNotice",
        ),
      );
    }
    panel.append(
      el("p", info.limit),
      el("small", center.id + " / " + edge.peer.id),
    );
    if (edge.proof) panel.append(el("small", edge.proof));
    const url = link("Original record \u2197", edge.url);
    url.title = "Opens the original site in a new tab";
    url.target = "_blank";
    url.rel = "noopener noreferrer";
    panel.append(url);
    if (pin)
      panel.append(
        link("Map evidence", "/explore#case=" + current.id + "&entry=" + pin),
      );
  }
  function related(pin) {
    return findings.filter((f) =>
      f.sources.some((s) => s.kind === "pin" && s.id === pin),
    );
  }
  function viewFinding(id) {
    clearFindings();
    selection = id;
    renderBoard();
    show("board");
    $("caseBoard").focus();
  }
  function drawEvent(e) {
    const mine = !!e.status;
    const row = el("div", undefined, "event" + (mine ? " mine" : ""));
    const date = el(
      "div",
      (mine ? e.date : (e.record || e.path || e.edge).date) || "Date unknown",
      "eventTime",
    );
    date.append(el("small", mine ? "Your entry" : e.info.date));
    const card = el("section", undefined, "card"),
      actions = el("div", undefined, "actions");
    if (mine) {
      card.append(
        el("span", stages[e.status], "recordType"),
        el("h4", e.title),
      );
      actions.append(
        button(
          "View finding (" +
            e.sources.length +
            (e.sources.length === 1 ? " citation)" : " citations)"),
          () => viewFinding(e.id),
        ),
      );
    } else {
      const header = el("div", undefined, "top");
      header.append(
        el(
          "span",
          e.record
            ? e.category + " \u00b7 " + e.record.role
            : e.path
              ? e.category + " \u00b7 Context only"
              : e.category + " \u00b7 " + caseTools.relationLabel(e.edge),
          "recordType",
        ),
      );
      if (e.pin) {
        const pinState = String(
          e.path
            ? e.evidence_state || e.path.evidence_state || ""
            : (e.edge && e.edge.evidence_state) || "",
        ).toLowerCase();
        const pinBadge = ["excluded", "rejected", "disproved"].includes(pinState)
          ? "Pinned · Excluded"
          : e.needs_review || (e.path && e.path.needs_review) || pinState === "unconfirmed"
            ? "Pinned · Needs review (unconfirmed)"
            : pinState && pinState !== "verified"
              ? "Pinned · Unverified"
              : "Pinned";
        header.append(el("small", pinBadge));
      }
      const details = el("details", undefined, "sourceDetail");
      details.append(el("summary", "Source and limits"));
      citationDetail(details, { event: e });
      card.append(
        header,
        el("h4", e.record ? historyName(e.record) : e.info.claim),
        details,
      );
      if (e.pin) {
        actions.append(
          button("New finding", () => compose(null, "pin/" + e.pin)),
        );
        for (const f of related(e.pin))
          actions.append(button(f.title, () => viewFinding(f.id)));
      } else {
        actions.append(
          button("Pin record", () =>
            run(async () => {
              const c = await request("save", {
                kind: "pin",
                id: e.center.id,
                peer: e.edge.peer.id,
                relation: e.edge.relation,
              });
              // Preserve an older note version if another tab edited it.
              if (c.version === current.version) display(c);
              await refresh();
              renderTimeline();
              $("eventCount").textContent =
                "Record pinned. " + $("eventCount").textContent;
            }),
          ),
        );
      }
    }
    card.append(actions);
    row.append(date, card);
    return row;
  }
  function renderTimeline() {
    const from = $("fromDay").value,
      to = $("toDay").value,
      type = $("eventType").value,
      query = $("eventSearch").value.toLowerCase().trim();
    const root = $("events");
    root.replaceChildren();
    $("loadMore").hidden = true;
    if (from && to && from > to) {
      $("eventCount").textContent =
        "Choose a start date on or before the end date.";
      return;
    }
    const rows = [...events, ...findings].filter((e) => {
      if (
        type === "pinned"
          ? !e.pin
          : type === "mine"
            ? !e.status
            : type && type !== e.category
      )
        return false;
      if (
        (from || to) &&
        (!e.period.start ||
          (from && e.period.end < from) ||
          (to && e.period.start > to))
      )
        return false;
      return (
        !query ||
        (e.status
          ? [e.title, e.notes, e.date]
          : e.record
            ? [historyName(e.record), e.record.source, ...e.record.identifiers]
            : e.path
              ? [
                  e.info.claim,
                  e.info.limit,
                  e.category,
                  ...(e.path.steps || []).flatMap((s) => [
                    s.from?.label,
                    s.from?.id,
                    s.to?.label,
                    s.to?.id,
                    s.relation,
                    s.claim,
                    s.date,
                  ]),
                ]
              : [
                e.info.claim,
                e.edge.date,
                e.center.label,
                e.edge.peer.label,
                e.category,
                e.center.id,
                e.edge.peer.id,
                e.edge.proof,
                caseTools.relationLabel(e.edge),
              ]
        )
          .join(" ")
          .toLowerCase()
          .includes(query)
      );
    });
    const reverse = $("order").value === "new";
    rows.sort((a, b) => {
      if (!a.period.start || !b.period.start)
        return Number(!a.period.start) - Number(!b.period.start);
      return reverse
        ? b.period.end.localeCompare(a.period.end)
        : a.period.start.localeCompare(b.period.start);
    });
    const total = events.length + findings.length;
    const n = Math.min(rows.length, pageSize);
    $("eventCount").textContent =
      "Showing " +
      n +
      " of " +
      rows.length +
      " matching entries" +
      (from || to
        ? " \u00b7 Includes overlapping periods. Unknown dates excluded."
        : "");
    if (!total)
      empty(
        root,
        "No timeline entries yet",
        "Save a company, pin a connection or add a finding from a document.",
        "Case overview",
        () => $("caseOverview").click(),
      );
    else if (!rows.length)
      empty(
        root,
        "No matches",
        "Try a different date range or source.",
        "Clear filters",
        () => $("resetEvents").click(),
      );
    for (const row of rows.slice(0, n)) root.append(drawEvent(row));
    $("loadMore").hidden = n === rows.length;
  }
  for (const id of ["fromDay", "toDay", "eventSearch", "eventType", "order"])
    $(id).oninput = () => {
      pageSize = 30;
      renderTimeline();
    };
  $("resetEvents").onclick = () => {
    clearTimeline();
    renderTimeline();
  };
  $("loadMore").onclick = () => {
    pageSize += 30;
    renderTimeline();
  };
  function findingCard(f) {
    const card = el("section", undefined, "card finding");
    card.dataset.status = f.status;
    const header = el("div", undefined, "top"),
      stage = el("span", stages[f.status], "stage");
    stage.dataset.status = f.status;
    header.append(stage, el("small", f.date || "Date unknown"));
    card.append(header, el("h4", f.title));
    if (f.notes) card.append(el("p", f.notes));
    card.append(
      el(
        "small",
        f.sources.length
          ? f.sources.length +
              (f.sources.length === 1 ? " citation" : " citations")
          : "No citations yet",
      ),
    );
    for (const ref of f.sources) {
      const source = sources.get(keyOf(ref));
      const details = el("details", undefined, "sourceDetail"),
        summary = el("summary");
      const role = el("span", roles[ref.role], "role");
      role.dataset.role = ref.role;
      summary.append(role, source?.title || "Unavailable record");
      details.append(summary);
      if (ref.locator) details.append(el("p", ref.locator, "locator"));
      citationDetail(details, source, ref);
      card.append(details);
    }
    const actions = el("div", undefined, "actions");
    actions.append(
      button("Edit finding", () => compose(f)),
      button("Remove", () =>
        removal(
          f.title,
          "Remove this finding only. Its records stay in the case.",
          async () => {
            await request("removeFinding", { id: f.id, version: f.version });
            await refresh();
            selection = "";
            renderBoard();
          },
        ),
      ),
    );
    card.append(actions);
    return card;
  }
  function renderBoard() {
    const q = $("findText").value.trim().toLowerCase(),
      status = $("statusFilter").value;
    const filtered = findings.filter(
      (f) =>
        (!selection || f.id === selection) &&
        (!status || f.status === status) &&
        (!q ||
          [
            f.title,
            f.notes,
            f.date,
            ...f.sources.flatMap((r) => [
              sources.get(keyOf(r))?.title,
              r.locator,
            ]),
          ]
            .join(" ")
            .toLowerCase()
            .includes(q)),
    );
    $("boardCount").textContent =
      filtered.length +
      " of " +
      findings.length +
      (findings.length === 1 ? " finding \u00b7 " : " findings \u00b7 ") +
      sources.size +
      (sources.size === 1 ? " source available" : " sources available");
    const root = $("findings");
    root.replaceChildren(...filtered.map(findingCard));
    if (!findings.length)
      empty(
        root,
        "What do you want to check?",
        "Start with a question or connect a finding to the records that support or challenge it.",
        "New finding",
        () => compose(),
      );
    else if (!filtered.length)
      empty(
        root,
        "No matching findings",
        "Clear your filters to see the whole board.",
        "Show all",
        () => $("showAll").click(),
      );
  }
  $("showAll").onclick = () => {
    clearFindings();
    renderBoard();
  };
  $("statusFilter").onchange = $("findText").oninput = () => {
    selection = "";
    renderBoard();
  };

  function compose(f = null, initial = "") {
    if (busy) return;
    editing = f;
    $("composeTitle").textContent = f ? "Edit finding" : "New finding";
    $("findingTitle").value = f?.title || "";
    $("findingNotes").value = f?.notes || "";
    $("findingDate").value = f?.date || "";
    $("findingStatus").value =
      f?.status || (sources.size ? "draft" : "question");
    $("sourceSearch").value = "";
    const list = $("citations");
    list.replaceChildren();
    const selected = new Map((f?.sources || []).map((r) => [keyOf(r), r]));
    const ordered = new Set([
      ...selected.keys(),
      ...(initial ? [initial] : []),
      ...sources.keys(),
    ]);
    for (const key of ordered) {
      const ref = selected.get(key),
        source = sources.get(key);
      const item = el("section"),
        label = el("label", undefined, "pick"),
        pick = el("input");
      item.dataset.key = key;
      pick.type = "checkbox";
      pick.checked = !!ref || key === initial;
      label.append(pick, source?.title || "Missing record. Uncheck to detach.");
      const fields = el("div", undefined, "fields"),
        role = el("select"),
        locator = el("input");
      const held =
        !!source?.event?.contextOnly ||
        !!source?.event?.path ||
        source?.event?.kind === "path" ||
        source?.event?.record?.contextOnly ||
        source?.event?.record?.kind === "gleif" ||
        ["parent", "ultimate"].includes(source?.event?.edge?.relation);
      for (const [value, name] of Object.entries(roles)) {
        if (!held || value === "context") role.add(new Option(name, value));
      }
      role.value = held ? "context" : ref?.role || "supports";
      locator.maxLength = 320;
      locator.placeholder = "Page, line or passage";
      locator.value = ref?.locator || "";
      const roleLabel = el("label", "Role"),
        locLabel = el("label", "Where to look");
      roleLabel.append(role);
      locLabel.append(locator);
      fields.append(roleLabel, locLabel);
      item.append(label, fields);
      list.append(item);
      fields.hidden = !pick.checked;
      pick.onchange = () => {
        fields.hidden = !pick.checked;
        countSelected();
      };
    }
    if (!ordered.size)
      list.append(
        el(
          "p",
          "Pin a record on the timeline or add a document in Overview to cite it here.",
          "hint",
        ),
      );
    countSelected();
    $("compose").showModal();
    $("compose").scrollTop = 0;
    $("findingTitle").focus();
  }
  function countSelected() {
    $("selectedCount").textContent =
      $("citations").querySelectorAll("input:checked").length + " selected";
  }
  $("sourceSearch").oninput = () => {
    const q = $("sourceSearch").value.trim().toLowerCase();
    for (const item of $("citations").querySelectorAll("section"))
      item.hidden = !item
        .querySelector(".pick")
        .textContent.toLowerCase()
        .includes(q);
  };
  $("logFinding").onclick = $("newFinding").onclick = () => compose();
  $("saveFinding").onclick = () =>
    run(async () => {
      const refs = [];
      for (const input of $("citations").querySelectorAll("input:checked")) {
        const item = input.closest("section"),
          source = sources.get(item.dataset.key);
        if (!source) throw Error("Remove the missing record before saving.");
        refs.push({
          kind: source.kind,
          id: source.id,
          sha256: source.sha256,
          role: item.querySelector("select").value,
          locator: item.querySelector("input:not([type=checkbox])").value,
        });
      }
      const body = {
        id: editing?.id,
        version: editing?.version,
        title: $("findingTitle").value,
        date: $("findingDate").value,
        notes: $("findingNotes").value,
        status: $("findingStatus").value,
        sources: refs,
      };
      if (!body.title.trim()) throw Error("Enter a finding or question.");
      const dialog = $("compose");
      const controls = dialog.querySelectorAll("input,button,textarea,select");
      controls.forEach((e) => (e.disabled = true));
      try {
        await request("saveFinding", body);
      } finally {
        controls.forEach((e) => (e.disabled = false));
      }
      dialog.close();
      await refresh();
      clearFindings();
      renderBoard();
      show("board");
      $("caseBoard").focus();
    });
  window.openLeadQuestion = (key) =>
    run(async () => {
      await refresh();
      clearFindings();
      selection = key;
      renderBoard();
      show("board");
      $("caseBoard").focus();
    });
  window.openCompanyHistory = (id) => {
    if (busy) return;
    resetHistory();
    populateCompanies(id);
    $("caseHistory").click();
  };
  window.openCompanyPin = (key) =>
    run(async () => {
      if (dirty()) await commit();
      await refresh();
      clearTimeline();
      show("timeline");
      const e = events.find((e) => e.pin === key);
      if (!e) {
        renderTimeline();
        return;
      }
      $("events").replaceChildren(drawEvent(e));
      $("eventCount").textContent =
        "One pinned record. Clear filters to see all entries.";
      $("loadMore").hidden = true;
      $("events").querySelector("details").open = true;
    });
  reset.showReports = () => show("reports");
  reset.showBrief = () => show("briefing");
  return reset;
})();
