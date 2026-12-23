"use strict";

async function loadReports() {
  const list = $("reportList");
  list.replaceChildren();
  const { items } = await request("reports");
  if (!items.length) list.append(el("p", "No reports yet."));
  for (const item of items) {
    const b = button("", () => beginGuide({ id: item.id }), "line");
    b.append(
      el("strong", item.subject),
      el("span", item.label),
      el(
        "small",
        (item.pending
          ? "Evidence updated"
          : item.reviewed
            ? "Reviewed"
            : "Draft") +
          " · " +
          stamp(item.updated),
      ),
    );
    list.append(b);
  }
}

$("analyzeFiles").onclick = () => beginGuide({ documentsOnly: true });
function beginGuide(spec) {
  run(async () => {
    if (dirty()) await commit();
    const initial = await request(
      spec.documentsOnly
        ? "startDocumentReport"
        : spec.id
          ? "report"
          : "startReport",
      spec,
    );
    const docs = await request("documents").catch(() => null);
    showGuide(initial, docs);
  });
}

function showGuide(item, docs) {
  const dialog = $("guide"),
    steps = $("guideSteps"),
    body = $("guideBody"),
    p = item.packet;
  const alert = dialog.querySelector('[role="alert"]');
  const pages = [el("div"), el("div"), el("div")];
  const [evidence, checks, review] = pages;
  const readers = {},
    nodes = {},
    options = [];
  let changed = false;
  $("guideTitle").textContent = p.subject;
  function state(value) {
    changed = value;
    dialog.dataset.dirty = String(value);
    $("guideState").textContent =
      (changed
        ? "Unsaved changes"
        : item.reviewed
          ? "Reviewed by you"
          : "Private draft") +
      " · Evidence saved " +
      stamp(item.created);
  }
  state(false);
  function close() {
    if (
      busy ||
      (changed && !window.confirm("Discard your unsaved report edits?"))
    )
      return;
    dialog.close();
    body.replaceChildren();
    steps.replaceChildren();
    dialog.oninput = null;
    dialog.oncancel = null;
    if (!$("reports").hidden) run(loadReports);
  }
  dialog.oncancel = (e) => {
    e.preventDefault();
    close();
  };
  dialog.querySelector("[data-close]").onclick = close;
  dialog.oninput = (e) => {
    if (e.target.type !== "file") state(true);
  };
  function show(index) {
    alert.textContent = "";
    pages.forEach((page, i) => {
      page.hidden = index !== i;
      steps.children[i].setAttribute("aria-pressed", String(index === i));
    });
    dialog.scrollTop = 0;
    if (dialog.open) steps.children[index].focus();
  }
  async function persist(action) {
    const edit = action === "saveReport";
    const payload = { id: item.id, version: item.version };
    if (edit) {
      payload.memo = memo.value;
      payload.answers = Object.fromEntries(
        Object.entries(readers).map(([key, read]) => [key, read()]),
      );
    }
    alert.textContent = "";
    body.inert = true;
    steps.inert = true;
    try {
      item = await request(action, payload);
      state(false);
      renderReview();
    } finally {
      body.inert = false;
      steps.inert = false;
    }
  }
  function preview() {
    if (!changed) {
      show(2);
      return;
    }
    run(async () => {
      await persist("saveReport");
      show(2);
    });
  }
  steps.replaceChildren(
    button("1  Records", () => show(0)),
    button("2  Checks", () => show(1)),
    button("3  Report", preview),
  );
  body.replaceChildren(...pages);
  const fields = new Map();
  function go(passage) {
    const entry = fields.get(item.analysis.key);
    show(1);
    entry.group.open = true;
    if (passage) {
      const i = entry.available.findIndex(
        (x) =>
          x.kind === passage.kind &&
          x.id === passage.source &&
          (x.kind !== "document" || x.sha256 === passage.sha256),
      );
      if (i < 0) {
        error(Error("Reopen the report to check this file."));
        return;
      }
      if (
        entry.source.value !== "" &&
        (entry.source.value !== String(i) ||
          entry.locator.value !== passage.locator) &&
        !window.confirm(
          "Replace the citation for this check? Your note will stay.",
        )
      )
        return;
      entry.source.value = String(i);
      entry.source.onchange();
      if (passage.kind === "document") entry.locator.value = passage.locator;
      state(true);
      entry.note.focus();
    } else entry.group.querySelector("summary").focus();
    entry.group.scrollIntoView({ block: "start" });
  }
  function attach(files) {
    run(async () => {
      if (changed) throw Error("Save the draft before adding files.");
      body.inert = true;
      steps.inert = true;
      alert.textContent = "";
      $("guideState").textContent = "Reading files on this computer...";
      try {
        const status = await uploadCaseFiles(files, $("guideState"));
        const next = await request("report", { id: item.id });
        const documents = await request("documents");
        showGuide(next, documents);
        $("guideState").textContent += " · " + status;
      } catch (e) {
        state(false);
        throw e;
      } finally {
        body.inert = false;
        steps.inert = false;
      }
    });
  }
  evidence.append(
    analysisPanel(item.analysis, go, attach),
    el("h3", p.label),
    el("p", p.why),
  );
  if (p.origin)
    evidence.append(
      el(
        "p",
        "Briefing from " +
          p.origin.day +
          " · " +
          (p.origin.change === "missing"
            ? "This match was absent on that day. The records below come from the earlier comparison."
            : p.origin.change),
        "guideNotice",
      ),
    );
  if (p.ticker)
    evidence.append(
      el(
        "p",
        "The ticker suggests an issuer. Confirm the owner and issuer before drawing a conclusion.",
        "guideNotice",
      ),
    );
  if (p.comparison)
    evidence.append(
      el(
        "p",
        "This comparison keeps the two identities separate.",
        "guideNotice",
      ),
    );
  if (p.rule !== "documents")
    evidence.append(
      el(
        "p",
        "The original sequence stays fixed when records refresh. Timing alone cannot establish motive or influence.",
      ),
      historyCheck(p.priority),
    );
  const list = el("ol");
  const collect = () =>
    run(async () => {
      if (changed) throw Error("Save your draft before checking again.");
      body.inert = true;
      steps.inert = true;
      $("guideState").textContent =
        "Checking retained filings and comparing records...";
      try {
        const next = await request("collectReport", {
          id: item.id,
          version: item.version,
        });
        showGuide(next, docs);
        if (next.version === item.version)
          $("guideState").textContent += " · No evidence changes";
      } catch (e) {
        state(false);
        throw e;
      } finally {
        body.inert = false;
        steps.inert = false;
      }
    });
  for (const f of p.facts) {
    const node = leadEvidence(f.record);
    node.prepend(el("strong", f.id + " · " + f.role));
    node.tabIndex = -1;
    nodes[f.id] = node;
    list.append(node);
    options.push({
      kind: "fact",
      id: f.id,
      label: f.id + " · " + f.record.date + " · " + f.record.title,
    });
  }
  if (p.rule === "documents")
    evidence.append(button("Check explanations", () => show(1)));
  else
    evidence.append(
      collectedEvidence(item, collect, nodes, options),
      el("h3", "Original sequence and other saved records"),
      list,
      button("Check explanations", () => show(1), "investigate"),
    );
  for (const { kind, data, key } of current.entries) {
    if (kind === "history" || kind === "pin")
      options.push({
        kind: "pin",
        id: key,
        label:
          "Pin · " +
          (kind === "history"
            ? historyName(data.record)
            : data.center.label + " · " + data.edge.relation),
      });
  }
  for (const d of docs?.documents || [])
    options.push({
      kind: "document",
      id: d.id,
      sha256: d.sha256,
      label: "Document · " + d.name,
    });
  checks.append(
    el("h3", "What else could explain this?"),
    el("p", p.alternative, "guideNotice"),
    el(
      "p",
      "Review each check. Leave it open if evidence is missing. To record an assessment, cite a record and explain your decision.",
    ),
  );
  if (!docs)
    checks.append(
      el("p", "Case documents could not be opened. Recheck the local files."),
    );
  function field(group, name, control) {
    const label = el("label", name);
    label.append(control);
    group.append(label);
  }
  const progress = el("strong");
  progress.tabIndex = -1;
  checks.append(progress);
  const selections = [];
  function recount() {
    const n = selections.filter((s) => s.value === "open").length;
    progress.textContent = n + " of " + p.checks.length + " checks open";
  }
  for (const [i, c] of p.checks.entries()) {
    const saved = item.notes.answers[c.id],
      group = el("details", undefined, "guideCheck");
    group.open = !i;
    const links = el("div", undefined, "actions");
    const additions = (item.collection?.sources || [])
      .filter((s) => s.current && c.refs.includes(s.ref))
      .map((s) => s.id);
    for (const ref of [...c.refs, ...additions])
      links.append(
        button(ref, () => {
          show(0);
          const node = nodes[ref];
          if (node.tagName === "DETAILS") node.open = true;
          else node.querySelector("details").open = true;
          node.focus();
          node.scrollIntoView({ block: "center" });
        }),
      );
    group.append(
      el("summary", c.title),
      el("p", c.result),
      links,
      el("strong", "Evidence to find"),
      el("p", c.next),
    );
    const result = el("select"),
      source = el("select"),
      locator = el("input"),
      note = el("textarea");
    for (const [key, name] of Object.entries({
      open: "Open question",
      supports: "Supports the alternative",
      challenges: "Challenges the alternative",
      inconclusive: "Inconclusive",
    }))
      result.add(new Option(name, key));
    result.value = saved?.outcome || "open";
    selections.push(result);
    result.onchange = recount;
    source.add(new Option("Select evidence", ""));
    const available = [...options];
    const ref = saved?.source;
    if (
      ref &&
      !available.some(
        (x) =>
          x.id === ref.id && x.kind === ref.kind && x.sha256 === ref.sha256,
      ) &&
      ref.kind === "document"
    )
      available.push({ ...ref, label: "Unavailable · " + ref.label });
    available.forEach((x, j) => {
      source.add(new Option(x.label, String(j)));
      if (
        x.kind === ref?.kind &&
        x.id === ref.id &&
        (x.kind !== "document" || x.sha256 === ref.sha256)
      )
        source.value = String(j);
    });
    const selected = () =>
      source.value === "" ? null : available[Number(source.value)];
    locator.maxLength = 320;
    locator.value = ref?.locator || "";
    note.rows = 2;
    note.maxLength = 1600;
    note.value = saved?.note || "";
    field(group, "Your assessment", result);
    field(group, "Cite a record", source);
    field(group, "Page, row or passage", locator);
    field(group, "Your evidence note", note);
    function toggle() {
      locator.parentNode.hidden =
        !selected() || ["fact", "supplement"].includes(selected().kind);
    }
    source.onchange = () => {
      locator.value = "";
      toggle();
    };
    toggle();
    readers[c.id] = () => {
      const src = selected();
      if (
        (result.value !== "open" && (!src || !note.value.trim())) ||
        (src &&
          !["fact", "supplement"].includes(src.kind) &&
          !locator.value.trim())
      ) {
        show(1);
        group.open = true;
        throw Error(
          c.title +
            " Add an evidence note and citation. Give a page, row or passage for a document or pin.",
        );
      }
      return {
        outcome: result.value,
        note: note.value,
        source: src ? { ...src, locator: locator.value } : null,
      };
    };
    fields.set(c.id, { group, available, source, locator, note });
    checks.append(group);
  }
  recount();
  const memo = el("textarea");
  memo.rows = 3;
  memo.maxLength = 4000;
  memo.value = item.notes.memo;
  field(checks, "Your overall review notes", memo);
  checks.append(
    el(
      "p",
      "Opening the report saves your edits as a draft. Any edit you save clears the reviewed status.",
    ),
    button("Save draft", () =>
      run(async () => {
        if (changed) await persist("saveReport");
        show(1);
        progress.focus();
      }),
    ),
    button("Prepare report", preview, "investigate"),
  );
  function renderReview() {
    const actions = el("div", undefined, "actions");
    actions.append(
      button("Edit checks", () => show(1)),
      button("Download report", () => {
        const url = URL.createObjectURL(
          new Blob([item.text], { type: "text/plain;charset=utf-8" }),
        );
        const a = link("Download", url);
        a.download = "private-report-" + item.id.slice(0, 8) + ".txt";
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
      }),
    );
    if (!item.reviewed)
      actions.append(
        button(
          "Mark reviewed",
          () =>
            run(async () => {
              await persist("reviewReport");
              show(2);
            }),
          "investigate",
        ),
      );
    review.replaceChildren(
      el(
        "p",
        "Review marks your progress only. Open questions stay open. Nothing is published. Keep downloaded copies private.",
      ),
      actions,
      el("pre", item.text),
    );
  }
  renderReview();
  show(item.reviewed ? 2 : 0);
  if (!dialog.open) dialog.showModal();
}

function collectedEvidence(item, checkAgain, nodes, options) {
  const box = el("section", undefined, "collected"),
    data = item.collection;
  const sources = data?.sources || [],
    active = sources.filter((s) => s.current);
  const n = active.reduce((sum, s) => sum + s.quotes.length, 0);
  const row = el("div", undefined, "collectionHead");
  row.append(el("h3", "Collected evidence"), button("Check again", checkAgain));
  box.append(row);
  if (!data) {
    box.append(
      el(
        "p",
        "This report predates automatic collection. Check again to look for related filings.",
      ),
    );
    return box;
  }
  box.append(
    el(
      "strong",
      active.length +
        (active.length === 1 ? " record" : " records") +
        " · " +
        n +
        (n === 1 ? " passage" : " passages"),
    ),
    el(
      "p",
      "Checked " +
        stamp(data.checked) +
        " against local sources. These additions are separate from the saved sequence.",
    ),
  );
  if (data.pending)
    box.append(
      el(
        "p",
        "Evidence changed since the previous check. Review the additions and any older copies.",
        "guideNotice",
      ),
    );
  for (const s of [...active, ...sources.filter((s) => !s.current)]) {
    const card = el("details", undefined, "sourceCard");
    card.tabIndex = -1;
    nodes[s.id] = card;
    const title = s.id + " · " + s.title;
    options.push({
      kind: "supplement",
      id: s.id,
      label: title + (s.current ? "" : " · older copy"),
    });
    card.append(
      el("summary", title + (s.current ? "" : " · older copy")),
      el("strong", s.date + " · for " + s.ref),
    );
    if (!s.current)
      card.append(
        el(
          "p",
          "Unavailable or changed at the last check. Verify before relying on this copy.",
          "guideNotice",
        ),
      );
    const location = el("details");
    location.append(
      el("summary", "Source identifiers and checks"),
      el("p", s.locator),
    );
    for (const detail of s.details) {
      if (detail.includes("SHA-256") || detail.startsWith("Source capture"))
        location.append(el("p", detail));
      else card.append(el("p", detail));
    }
    if (s.context || !s.current)
      card.append(el("p", "Use this record as context only."));
    for (const quote of s.quotes) {
      card.append(
        el("blockquote", quote.text),
        el(
          "small",
          quote.location +
            " · characters " +
            (quote.start + 1) +
            "–" +
            quote.end +
            " of " +
            quote.length,
        ),
      );
      const proof = el("details");
      proof.append(
        el("summary", "Verify passage"),
        el("p", "Field SHA-256 · " + quote.field),
        el("p", "Excerpt SHA-256 · " + quote.digest),
      );
      if (quote.context)
        proof.append(el("p", quote.context + " Match in " + quote.match));
      card.append(proof);
    }
    card.append(
      location,
      el("p", s.limit),
      el("p", "Collected " + stamp(s.added)),
    );
    if (s.url) card.append(sourceLink(s.url));
    box.append(card);
  }
  const gaps = el("details", undefined, "sourceCard");
  gaps.append(el("summary", "Still to check (" + data.gaps.length + ")"));
  for (const gap of data.gaps) gaps.append(el("p", gap));
  if (!active.length) gaps.open = true;
  if (data.gaps.length) box.append(gaps);
  return box;
}

// Keep the suggested action visible. Originals and tentative text matches stay distinct.
function analysisPanel(analysis, go, attach) {
  const a = analysis,
    box = el("section", undefined, "analysis");
  const heading = el("h3", a.title);
  box.setAttribute("aria-label", "Evidence analysis");
  const focus = el("div", undefined, "firstCheck");
  focus.append(
    el("small", "CHECK FIRST"),
    heading,
    el("p", a.reason),
    el("strong", a.next),
  );
  const comparisons = el("div", undefined, "pairs");
  const buttonTitle =
    a.priority === "conflict" ? "Compare passages" : "Review this check";
  const action = button(
    buttonTitle,
    () => {
      if (a.priority !== "conflict") {
        go();
        return;
      }
      comparisons.hidden = !comparisons.hidden;
      action.setAttribute("aria-expanded", String(!comparisons.hidden));
      action.textContent = comparisons.hidden ? buttonTitle : "Hide comparison";
      if (!comparisons.hidden) comparisons.scrollIntoView({ block: "nearest" });
    },
    "investigate",
  );
  const input = el("input");
  input.type = "file";
  input.multiple = true;
  input.accept = $("files").accept;
  input.hidden = true;
  input.onchange = () => {
    const files = Array.from(input.files);
    input.value = "";
    if (files.length) attach(files);
  };
  const actions = el("div", undefined, "analysisActions");
  actions.append(
    action,
    button("Add files", () => input.click()),
    input,
  );
  focus.append(actions);
  box.append(focus);
  function passage(id) {
    const p = a.passages[id],
      card = el("div", undefined, "passage");
    card.append(
      el("strong", id + " · " + p.name),
      el("blockquote", p.text),
      el("small", p.locator),
    );
    if (p.redacted) card.append(el("small", "Sensitive text masked."));
    if (p.context) card.append(el("small", "Context only."));
    card.append(button("Cite in my review", () => go(p)));
    return card;
  }
  if (a.comparisons.length) {
    if (a.priority === "conflict") {
      comparisons.hidden = true;
      action.setAttribute("aria-expanded", "false");
    }
    comparisons.append(
      el(
        "p",
        "Possible disagreements · Check the originals before drawing a conclusion.",
      ),
    );
    for (const pair of a.comparisons) {
      const row = el("div", undefined, "comparePassages");
      row.append(...pair.map(passage));
      comparisons.append(row);
    }
    box.append(comparisons);
  }
  const tests = el("details", undefined, "explanationTests");
  tests.append(
    el("summary", "What else could explain it?"),
    el(
      "p",
      "These are possibilities. A text match needs your review. A missing match cannot rule an explanation out.",
    ),
  );
  for (const option of a.explanations) {
    const card = el("div", undefined, "testClaim");
    card.append(el("strong", option.claim));
    if (option.matches.length) {
      card.append(
        el("p", "Possible support in the selected text"),
        ...option.matches.map(passage),
      );
    } else card.append(el("p", "No clear match in the text checked."));
    tests.append(card);
  }
  tests.append(el("p", a.test));
  const scope = el("details", undefined, "analysisScope");
  scope.append(
    el("summary", "What was checked"),
    el("p", a.scope),
    el(
      "p",
      "The reader checks selected passages from current filings and the 12 most recent case files. It uses up to 100,000 characters per file, 16 passages and 10 pairs. Short excerpts can omit context.",
    ),
    el("small", "Local text reader · " + a.coverage.reader),
  );
  if (
    a.coverage.reader === "unavailable" ||
    a.coverage.skipped ||
    a.coverage.partial ||
    a.coverage.unavailable
  )
    scope.open = true;
  box.append(tests, scope);
  return box;
}
