"use strict";

let watchGeneration = 0;
function updateCaseBadge(rows) {
  const count = rows.reduce((n, w) => n + (w.unread || 0), 0);
  const inactive = rows.some((w) => !w.active);
  $("caseAlerts").textContent =
    (count ? " \u00b7 " + count + (count === 1 ? " alert" : " alerts") : "") +
    (inactive ? " \u00b7 check unavailable" : "");
}
async function checkCaseBadge(id) {
  const generation = ++watchGeneration;
  try {
    const out = await request("checkWatches", { case: id });
    if (generation === watchGeneration && current?.id === id)
      updateCaseBadge(out.items);
  } catch {
    if (generation === watchGeneration && current?.id === id)
      $("caseAlerts").textContent = " \u00b7 check unavailable";
  }
}
let watchRows = [],
  beforeWatch = null,
  activeWatch = "",
  unreadOnly = false;
const leadDrafts = new Map();
const leadStates = {
  new: "New",
  kept: "Kept",
  dismissed: "Dismissed",
  all: "All",
};
let leadState = "new",
  leadOffset = 0,
  leadPage = null;
function resetLeads() {
  leadDrafts.clear();
  watchGeneration++;
  updateCaseBadge([]);
  watchRows = [];
  beforeWatch = null;
  activeWatch = "";
  for (const id of ["leadCompany", "leadWindow", "leadApproved", "leadTicker"])
    $(id).disabled = false;
  unreadOnly = false;
  $("leadWatches").open = false;
  $("watchFocus").hidden = true;
  for (const name of [
    "watchFocus",
    "watchRows",
    "watchBadge",
    "watchTarget",
    "watchSettings",
  ])
    $(name).replaceChildren();
  $("leadSort").value = "priority";
  $("leadPriority").value = "";
  leadState = "new";
  leadOffset = 0;
  leadPage = null;
  for (const id of [
    "leadCompany",
    "leadStates",
    "leadList",
    "leadStatus",
    "leadDates",
  ])
    $(id).replaceChildren();
  $("leadPages").hidden = true;
  $("leadRule").value = "";
  $("leadWindow").value = "30";
  $("leadApproved").checked = false;
  $("leadTicker").checked = true;
  $("leadScope").open = false;
}

function leadEvidence(record) {
  const node = el("li", undefined, "leadEvent");
  const meta = el("div", undefined, "leadMeta");
  meta.append(
    el("time", record.date),
    el("span", record.source),
    el("small", record.dateLabel),
  );
  if (record.amount) meta.append(el("strong", record.amount));
  node.append(meta, el("h5", record.title));
  if (record.summary) node.append(el("p", record.summary));
  node.append(el("p", record.role + " \u00b7 " + record.company, "hint"));
  const receipt = el("details", undefined, "sourceDetail");
  receipt.append(el("summary", "Source and details"));
  historyReceipt(receipt, record);
  node.append(receipt);
  return node;
}

function historyCheck(p) {
  const box = el("details", undefined, "leadHistory");
  const flags = [
    p.surge ? "More activity" : "",
    p.larger ? "Larger amount" : "",
  ].filter(Boolean);
  const heading = flags.length
    ? flags.join(" and ").toLowerCase()
    : p.enough
      ? "Compare past activity"
      : "Limited history";
  box.append(
    el(
      "summary",
      flags.length ? "Unusual activity \u00b7 " + heading : heading,
    ),
  );
  if (flags.length) box.classList.add("flagged");
  const count = Object.keys(p.periods).length;
  box.append(
    el("p", p.id + " \u00b7 " + p.basis + " through " + p.through + "."),
  );
  box.append(
    el(
      "p",
      p.count +
        " in " +
        p.quarter +
        ". " +
        (p.enough
          ? "Earlier average " +
            p.average +
            " per quarter across " +
            count +
            " quarters."
          : "Fewer than two earlier quarters have records. No priority assigned."),
    ),
  );
  if (p.amount) {
    const a = p.amount;
    box.append(
      el(
        "p",
        a.value +
          " exceeded " +
          a.lower +
          " of " +
          a.samples +
          " earlier amounts. Twice the median was " +
          a.threshold +
          ".",
      ),
    );
  } else if (
    p.enough &&
    (p.id.startsWith("pac:") || p.id.startsWith("recipient:"))
  ) {
    box.append(
      el("p", "Fewer than ten earlier amounts. Only volume was compared."),
    );
  }
  const chart = el("div", undefined, "priorChart");
  const max = Math.max(1, p.count, ...Object.values(p.periods));
  for (const [key, value] of Object.entries({
    ...p.periods,
    [p.quarter]: p.count,
  })) {
    const meter = el("meter");
    meter.max = max;
    meter.value = value;
    meter.setAttribute("aria-label", key);
    chart.append(el("span", key), meter, el("strong", value));
  }
  box.append(
    chart,
    el(
      "small",
      "The last quarter stops on the event date. Missing quarters are excluded. Source coverage may be partial.",
    ),
  );
  return box;
}
function watchSettings(profile) {
  return [
    profile.window + " days",
    profile.leads ? "ticker leads included" : "no ticker leads",
    profile.approved ? "approved comparisons included" : "no local comparisons",
  ].join(" \u00b7 ");
}
function currentSettings() {
  return {
    window: Number($("leadWindow").value),
    leads: $("leadTicker").checked,
    approved: $("leadApproved").checked,
  };
}
function leaveWatch() {
  activeWatch = "";
  unreadOnly = false;
  if (!beforeWatch) return;
  const saved = beforeWatch;
  beforeWatch = null;
  leadState = saved.state;
  $("leadWindow").value = saved.window;
  $("leadTicker").checked = saved.leads;
  $("leadApproved").checked = saved.approved;
  for (const [id, value] of Object.entries(saved.filters)) {
    const input = $(id);
    input.value = value;
    if (input.selectedIndex === -1) input.selectedIndex = 0;
  }
}
function viewWatch(id, unread = false) {
  if (busy) return;
  if (!id) leaveWatch();
  else {
    beforeWatch ??= {
      ...currentSettings(),
      state: leadState,
      filters: Object.fromEntries(
        ["leadPriority", "leadRule", "leadCompany", "leadSort"].map((key) => [
          key,
          $(key).value,
        ]),
      ),
    };
    activeWatch = id;
    unreadOnly = unread;
    leadState = "all";
    $("leadPriority").value = $("leadRule").value = $("leadCompany").value = "";
  }
  $("leadWatches").open = false;
  refreshLeads();
}
function startWatch(target) {
  run(async () => {
    await request("addWatch", { ...currentSettings(), target });
    $("leadWatches").open = true;
    await loadLeads(
      leadOffset,
      "Watch started. Existing leads are marked as seen.",
      true,
    );
    $("watchRows").scrollIntoView({ block: "nearest" });
  });
}
$("watchAdd").onclick = () => startWatch($("watchTarget").value);
function watchList(options) {
  const rows = $("watchRows"),
    badge = $("watchBadge"),
    picker = $("watchTarget");
  const total = watchRows.reduce((n, w) => n + (w.unread || 0), 0);
  badge.textContent = watchRows.length
    ? watchRows.length +
      (watchRows.length === 1 ? " watch" : " watches") +
      " \u00b7 " +
      total +
      " unseen"
    : "Start a watch";
  if (watchRows.some((w) => !w.active))
    badge.textContent += " \u00b7 check unavailable";
  picker.replaceChildren(new Option("Choose a record", ""));
  const groups = [
    document.createElement("optgroup"),
    document.createElement("optgroup"),
  ];
  groups[0].label = "Companies";
  groups[1].label = "Members";
  for (const [uid, name] of Object.entries(options).sort((a, b) =>
    a[1].localeCompare(b[1]),
  )) {
    groups[Number(uid.startsWith("member:"))].append(
      new Option(name + " / " + uid, uid),
    );
  }
  picker.append(...groups);
  $("watchAdd").disabled = !picker.value;
  picker.onchange = () => {
    $("watchAdd").disabled = !picker.value;
  };
  $("watchForm").hidden = Boolean(activeWatch) || !Object.keys(options).length;
  $("watchSettings").textContent = activeWatch
    ? "Leave this watch to add another."
    : "New watches check all sequences in the case. " +
      watchSettings(currentSettings()) +
      ".";
  rows.replaceChildren();
  for (const w of watchRows) {
    const row = el("div", undefined, "watchRow"),
      buttons = el("div", undefined, "watchButtons");
    row.append(
      el("strong", w.label),
      el("small", w.target + " \u00b7 " + watchSettings(w)),
    );
    if (w.active) {
      row.append(el("small", "Last checked " + stamp(w.checked)));
      if (w.unread)
        buttons.append(
          button(w.unread + " unseen", () => viewWatch(w.id, true), "primary"),
        );
      buttons.append(
        button("All " + w.total + " matches", () => viewWatch(w.id)),
      );
    } else
      row.append(
        el(
          "p",
          "Check unavailable. Check the saved company and local data files. Your previous alerts are preserved.",
        ),
      );
    const stop = button("Stop watching", () => {
      const confirm = button("Confirm stop", () =>
        run(async () => {
          await request("stopWatch", { watch: w.id });
          if (activeWatch === w.id) leaveWatch();
          await loadLeads(
            0,
            "Watch stopped. Reviews and board questions are unchanged.",
            true,
          );
        }),
      );
      buttons.replaceChildren(
        confirm,
        button("Cancel", () => watchList(options)),
      );
      confirm.focus();
    });
    buttons.append(stop);
    row.append(buttons);
    rows.append(row);
  }
}
function watchFocus() {
  const w = watchRows.find((row) => row.id === activeWatch && row.active);
  const focus = $("watchFocus");
  focus.replaceChildren();
  focus.hidden = !w;
  for (const id of ["leadCompany", "leadWindow", "leadApproved", "leadTicker"])
    $(id).disabled = Boolean(w);
  if (!w) return leaveWatch();
  $("leadCompany").value = "";
  $("leadWindow").value = w.window;
  $("leadApproved").checked = w.approved;
  $("leadTicker").checked = w.leads;
  focus.append(
    el("strong", (unreadOnly ? "Unseen for " : "Watching ") + w.label),
    button("Leave watch", () => viewWatch("")),
  );
}
function leadCard(item, filter) {
  const card = el("section", undefined, "card leadCard"),
    header = el("div", undefined, "top");
  const review = item.review;
  const badges = el("div", undefined, "historyBadges");
  badges.append(
    el("span", leadStates[review.state], "stage"),
    el("strong", item.label),
  );
  if (item.ticker) badges.append(el("span", "Ticker lead only", "stage"));
  if (item.comparison)
    badges.append(el("span", "Approved comparison", "stage"));
  if (item.unread) badges.append(el("span", "Unseen on watch", "stage"));
  header.append(
    badges,
    el("small", item.days + (item.days === 1 ? " day" : " days")),
  );
  const proof = el("details", undefined, "leadProof");
  const summary = el("summary", "Review " + item.records.length + " records");
  const journey = el("div", undefined, "leadJourney");
  for (const r of item.records) {
    const point = el("div");
    point.append(
      el("time", r.date),
      el(
        "strong",
        r.kind === "meeting" ? "Scheduled " + r.source.toLowerCase() : r.source,
      ),
    );
    if (r.amount) point.append(el("span", r.amount));
    journey.append(point);
  }
  card.append(header, el("h4", item.subject), journey);
  card.append(historyCheck(item.priority));
  if (item.unread)
    card.append(
      button("Mark seen", () =>
        run(async () => {
          await request("readWatch", { watch: activeWatch, token: item.token });
          await loadLeads(leadOffset, "Marked as seen on this watch.", true);
        }),
      ),
    );
  if (item.ticker)
    card.append(
      el(
        "p",
        "The stock issuer is unconfirmed. Check the ticker and the reported owner.",
        "hint",
      ),
    );
  if (review.note)
    card.append(el("p", "Your note \u00b7 " + review.note, "leadNote"));
  const list = el("ol");
  for (const r of item.records) list.append(leadEvidence(r));
  const alternative = el("div", undefined, "leadCheck");
  alternative.append(
    el("strong", "What else could explain it?"),
    el("p", item.alternative),
  );
  proof.append(summary, el("p", item.why), list, alternative);
  const label = el("label", "Private review note"),
    note = el("textarea");
  note.maxLength = 2000;
  note.rows = 2;
  note.value = leadDrafts.get(item.token) ?? review.note;
  note.oninput = () => leadDrafts.set(item.token, note.value);
  label.append(note);
  const actions = el("div", undefined, "actions");
  const save = (decision, board = false) =>
    run(async () => {
      const controls = [
        ...$("leads").querySelectorAll(
          "button:not(#leadPrevious):not(#leadNext),select,input,textarea",
        ),
      ].filter((e) => !e.disabled);
      controls.forEach((e) => (e.disabled = true));
      try {
        const out = await request("reviewLead", {
          ...filter,
          token: item.token,
          version: review.version,
          decision,
          note: note.value,
          board,
        });
        leadDrafts.delete(item.token);
        if (board) display(await request("open"));
        const message = board
          ? "Open question saved with all records as context."
          : leadStates[out.state] + " \u00b7 Review saved on this computer.";
        await loadLeads(leadOffset, message);
        if (board) {
          const view = button("View question", () =>
            openLeadQuestion(out.finding),
          );
          $("leadStatus").append(" ", view);
          view.focus();
        } else $("leadStatus").focus();
      } finally {
        controls.forEach((e) => {
          if (e.isConnected) e.disabled = false;
        });
      }
    });
  if (!review.finding)
    actions.append(
      button("Save as board question", () => save("kept", true), "primary"),
    );
  else
    actions.append(
      button(
        "View question",
        () => openLeadQuestion(review.finding),
        "primary",
      ),
    );
  if (review.state !== "kept")
    actions.append(button("Keep", () => save("kept")));
  if (review.state !== "dismissed")
    actions.append(button("Dismiss", () => save("dismissed")));
  if (review.state !== "new")
    actions.append(button("Reopen", () => save("new")));
  actions.append(button("Save note", () => save(review.state)));
  proof.append(
    label,
    actions,
    el(
      "small",
      review.finding
        ? "Board questions and pinned records stay separate from review decisions."
        : "Saving a question pins these records as context. It does not mark a finding as checked.",
    ),
  );
  if (!activeWatch) {
    const quick = el("div", undefined, "watchButtons");
    for (const uid of item.targets) {
      if (!leadPage.targets[uid]) continue;
      const existing = watchRows.find(
        (w) =>
          w.target === uid &&
          w.window === filter.window &&
          w.leads === filter.leads &&
          w.approved === filter.approved,
      );
      const name = leadPage.targets[uid];
      if (existing?.active)
        quick.append(
          button("View watch for " + name, () => viewWatch(existing.id)),
        );
      else if (!existing)
        quick.append(button("Watch " + name, () => startWatch(uid)));
    }
    proof.append(quick);
  }
  card.append(
    button(
      "Investigate",
      () => beginGuide({ ...filter, token: item.token }),
      "investigate",
    ),
    proof,
  );
  return card;
}

async function loadLeads(offset = 0, message = "", check = true) {
  const picker = $("leadCompany"),
    old = picker.value;
  picker.replaceChildren(new Option("All saved records", ""));
  for (const entry of current.entries) {
    if (entry.kind !== "company") continue;
    const company = entry.data.center;
    picker.add(new Option(company.label + " \u00b7 " + company.id, company.id));
  }
  if ([...picker.options].some((o) => o.value === old)) picker.value = old;
  const status = $("leadStatus");
  status.tabIndex = -1;
  $("leadStates").replaceChildren();
  $("leadList").replaceChildren();
  $("leadDates").replaceChildren();
  $("leadPages").hidden = true;
  status.textContent = "Checking local watches...";
  if (check) {
    watchGeneration++;
    try {
      watchRows = (await request("checkWatches")).items;
      updateCaseBadge(watchRows);
    } catch (error) {
      $("caseAlerts").textContent = " / check unavailable";
      status.textContent =
        "Could not check watches. Your last review decisions are still saved.";
      throw error;
    }
  }
  watchFocus();
  watchList({});
  if (picker.options.length < 2) {
    status.textContent = "Save a company to check its records for leads.";
    return;
  }
  const filter = {
    company: picker.value,
    leads: $("leadTicker").checked,
    approved: $("leadApproved").checked,
    window: Number($("leadWindow").value),
    state: leadState === "all" ? "" : leadState,
    rule: $("leadRule").value,
    order: $("leadSort").value,
    priority: $("leadPriority").value,
    watch: activeWatch,
    unread: unreadOnly,
  };
  status.textContent = "Checking the local records\u2026";
  const controls = [
    ...$("leads").querySelectorAll("input,button,select"),
  ].filter((e) => !e.disabled);
  controls.forEach((e) => (e.disabled = true));
  try {
    leadPage = await request("leads", { ...filter, offset });
  } catch (error) {
    status.textContent =
      "Lead check unavailable. Check the local files and try again.";
    throw error;
  } finally {
    controls.forEach((e) => (e.disabled = false));
  }
  if (offset && offset >= leadPage.total)
    return loadLeads(Math.max(0, offset - leadPage.pageSize), message);
  leadOffset = offset;
  watchList(leadPage.targets);
  const { counts, total, items, pageSize, checked, congress } = leadPage;
  for (const [key, title] of Object.entries(leadStates)) {
    const count =
      key === "all"
        ? Object.values(counts).reduce((a, b) => a + b, 0)
        : counts[key] || 0;
    const tab = button(title + " " + count.toLocaleString(), () => {
      if (!busy) {
        leadState = key;
        refreshLeads();
      }
    });
    tab.setAttribute("aria-pressed", String(key === leadState));
    $("leadStates").append(tab);
  }
  $("leadDates").textContent =
    "Company and disclosure cutoff " +
    checked +
    ". " +
    (congress
      ? "119th Congress checked " + congress.slice(0, 10) + ". "
      : "Congressional index unavailable. ") +
    Object.keys(leadPage.scope).join(" / ");
  const empty = ["comparison", "stockvote"].includes(filter.rule)
    ? "These checks need ticker leads and a direct verified ID link or an enabled company comparison."
    : "No matching leads in this view. Try all reviews or a wider date window.";
  status.textContent = [
    message,
    total
      ? offset +
        1 +
        "\u2013" +
        (offset + items.length) +
        " of " +
        total.toLocaleString() +
        " leads. " +
        leadPage.unusual +
        " flagged by history."
      : unreadOnly
        ? "No unseen leads match these filters."
        : empty,
    !congress
      ? "Congressional index unavailable. Bill and vote checks were skipped."
      : "",
  ]
    .filter(Boolean)
    .join(" ");
  for (const item of items) $("leadList").append(leadCard(item, filter));
  $("leadPages").hidden = total <= pageSize;
  $("leadPages").querySelector("span").textContent =
    "Page " + (offset / pageSize + 1) + " of " + Math.ceil(total / pageSize);
  $("leadPrevious").disabled = !offset;
  $("leadNext").disabled = offset + pageSize >= total;
}
function refreshLeads(offset = 0, check = false) {
  run(async () => {
    await loadLeads(offset, "", check);
    $("leadStates").scrollIntoView({ block: "nearest" });
  });
}
for (const name of [
  "Company",
  "Rule",
  "Window",
  "Ticker",
  "Approved",
  "Sort",
  "Priority",
])
  $("lead" + name).onchange = () => refreshLeads();
$("leadRefresh").onclick = () => refreshLeads(0, true);
$("leadPrevious").onclick = () => refreshLeads(leadOffset - leadPage.pageSize);
$("leadNext").onclick = () => refreshLeads(leadOffset + leadPage.pageSize);
