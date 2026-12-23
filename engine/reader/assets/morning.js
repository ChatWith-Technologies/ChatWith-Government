"use strict";

let morningPage = { day: "", offset: 0, filter: "" };
const morningLabels = {
  new: "New",
  changed: "Changed",
  missing: "No longer matched",
  flagged: "Unusual activity",
};

async function morningCase(id, focus) {
  if (dirty()) await commit();
  await enter(await request("open", { case: id }));
  if (focus) {
    resetBoard.showBrief();
    await loadBrief(focus.focus ? morningPage.day : "", 0, !focus.focus, focus);
  }
}
function morningRow(item) {
  const box = el("section", undefined, "card morningItem");
  const heading = el("div", undefined, "historyBadges");
  heading.append(
    el("span", morningLabels[item.change], "stage"),
    el("strong", item.name),
  );
  if (item.ticker) heading.append(el("span", "Ticker lead only", "stage"));
  if (item.comparison)
    heading.append(el("span", "Approved comparison", "stage"));
  const details = el("div");
  details.append(
    heading,
    el("h4", item.subject),
    el("div", item.label + " · " + item.date),
  );
  if (item.signals) {
    const flags = [
      item.surge ? "More activity" : "",
      item.larger ? "Larger amount" : "",
    ]
      .filter(Boolean)
      .join(" and ");
    details.append(
      el(
        "p",
        flags + " · " + item.basis + " through " + item.through,
        "morningFlag",
      ),
    );
  }
  if (item.watches.length)
    details.append(el("small", "Watched · " + item.watches.join(" · ")));
  const go = button("Review " + item.count + " records", () =>
    run(() =>
      morningCase(item.case, { focus: item.token, checked: item.checked }),
    ),
  );
  go.setAttribute(
    "aria-label",
    "Review " +
      item.count +
      " records in " +
      item.name +
      " for " +
      item.subject,
  );
  box.append(details, go);
  return box;
}

function caseCoverage(data) {
  const detail = el("details", undefined, "morningScope");
  const pending = data.cases.filter(
    (c) => !["baseline", "compared"].includes(c.status) || c.unavailable.length,
  );
  detail.append(
    el(
      "summary",
      pending.length
        ? pending.length +
            " of " +
            data.cases.length +
            " cases need a coverage check"
        : "All " + data.cases.length + " cases checked",
    ),
  );
  detail.open = !!pending.length;
  for (const c of data.cases) {
    const line = el("div", undefined, "morningLine");
    const labels = {
      baseline: "Starting point",
      compared: c.count + " changes",
      older: "Checked before the latest refresh",
      unavailable: "Saved comparison unavailable",
      not_checked: c.company
        ? "No comparison on this date"
        : "No saved company",
    };
    const last = c.checked
      ? " · " + stamp(c.checked)
      : c.last
        ? " · Last comparison " + c.last
        : "";
    line.append(
      button(c.name, () => run(() => morningCase(c.id))),
      el(
        "span",
        labels[c.status] +
          last +
          (c.unavailable.length
            ? " · Watch unavailable for " + c.unavailable.join(", ")
            : ""),
      ),
    );
    if (c.company && c.status === "not_checked" && data.day === data.today)
      line.append(
        button("Start comparison", () => run(() => morningCase(c.id, {}))),
      );
    detail.append(line);
  }
  return detail;
}
function archiveScope(data) {
  const details = el("details", undefined, "morningScope");
  details.append(el("summary", "Source dates and limits"));
  if (data.coverage) {
    const dates = Array.from(
      new Set(
        data.coverage.archives.map((name) =>
          name.replace(
            /_All_.*_Full_(\d{4})(\d{2})(\d{2})\.zip/,
            " · $1-$2-$3",
          ),
        ),
      ),
    );
    details.append(
      el("p", "Current award files · " + (dates.join(" / ") || "Unavailable")),
      el(
        "p",
        "SEC owner reports through " +
          (data.coverage.quarter?.toUpperCase() || "an unknown quarter"),
      ),
    );
  } else details.append(el("p", "Current archive dates unavailable."));
  details.append(
    el(
      "p",
      "These dates apply to the current files. Open a case briefing for its saved source dates. The date on each lead is its last event. Older records can enter a later comparison. A change in coverage or case settings can also change a match.",
    ),
  );
  details.append(
    el(
      "p",
      "Each case counts its own changes. The same sequence can appear in more than one case. Historical activity helps set review order. Timing alone cannot establish intent.",
    ),
  );
  return details;
}
async function morning(day = "", offset = 0, filter = "") {
  if (dirty()) await commit();
  const data = await request("morning", { day, offset, filter });
  morningPage = { day: data.day, offset: data.offset, filter };
  const box = $("morning");
  article.hidden = true;
  $("welcome").hidden = true;
  box.hidden = false;
  history.replaceState(null, "", location.pathname + "#morning");
  $("morningOpen").setAttribute("aria-current", "page");
  for (const line of $("list").children) line.removeAttribute("aria-current");
  $("recordStatus").replaceChildren(refreshSummary(data.refresh));
  box.replaceChildren();
  const header = el("div", undefined, "top");
  const title = el("h2", "Morning briefing");
  title.tabIndex = -1;
  const when = el("select");
  when.setAttribute("aria-label", "Morning briefing date");
  for (const date of data.days)
    when.add(new Option((date === data.today ? "Today · " : "") + date, date));
  when.value = data.day;
  when.onchange = () => run(() => morning(when.value));
  header.append(title, when);
  box.append(el("div", "PRIVATE · ALL CASES", "morningCaption"), header);
  if (
    data.day === data.today &&
    (data.refresh.status !== "ready" ||
      !data.refresh.successful ||
      new Date(data.refresh.successful).toDateString() !==
        new Date().toDateString())
  )
    box.append(
      el(
        "p",
        "Today’s refresh is incomplete. Check the source dates before you use these results.",
        "morningWarning",
      ),
    );
  if (data.coverage?.pending)
    box.append(
      el(
        "p",
        "The FY2026 award edition dated " +
          data.coverage.pending +
          " is not in these results yet. The previous verified pair remains in use.",
        "morningWarning",
      ),
    );
  const updates = data.cases.filter((c) => c.pendingReports);
  if (data.day === data.today && updates.length) {
    const panel = el("section", undefined, "card reportUpdates");
    panel.append(el("h3", "Reports with new evidence or gaps"));
    for (const c of updates) {
      panel.append(
        button(c.name + " (" + c.pendingReports + ")", () =>
          run(async () => {
            await morningCase(c.id);
            resetBoard.showReports();
            await loadReports();
            $("reportList").querySelector("button")?.focus();
          }),
        ),
      );
    }
    box.append(panel);
  }
  if (!data.cases.length) {
    const empty = el("div", undefined, "card");
    empty.append(
      el("h3", "Start your first comparison"),
      el(
        "p",
        "Save a company in a case. The first check sets a starting point. Future morning briefings will show changes across your cases.",
      ),
      button("Create a case", () => edit(false), "primary"),
    );
    box.append(empty, refreshSummary(data.refresh), archiveScope(data));
  } else {
    const filters = el("div", undefined, "morningCounts");
    for (const [key, label] of Object.entries({
      "": "All changes",
      ...morningLabels,
    })) {
      const n = key
        ? data.counts[key] || 0
        : ["new", "changed", "missing"].reduce(
            (n, k) => n + (data.counts[k] || 0),
            0,
          );
      const choose = button("", () => run(() => morning(data.day, 0, key)));
      choose.append(el("strong", n), el("span", label));
      choose.setAttribute("aria-pressed", String(key === filter));
      filters.append(choose);
    }
    box.append(filters, caseCoverage(data), archiveScope(data));
    if (!data.total) {
      const compared = data.cases.some((c) => c.status === "compared");
      box.append(
        el(
          "p",
          filter
            ? "No matching changes for this filter."
            : compared
              ? "No changes in the cases compared on this date."
              : "No completed comparisons with an earlier check for this date.",
          "card",
        ),
      );
    } else {
      box.append(
        el(
          "p",
          "New and changed leads come first. More history flags rank higher, then the latest event. Earlier matches that dropped out come last.",
          "hint",
        ),
      );
      for (const item of data.items) box.append(morningRow(item));
    }
    if (data.total > data.pageSize) {
      const nav = el("div", undefined, "top");
      const move = (n) =>
        run(() => morning(data.day, data.offset + n * data.pageSize, filter));
      const prev = button("Previous", () => move(-1)),
        next = button("Next", () => move(1));
      prev.disabled = !data.offset;
      next.disabled = data.offset + data.pageSize >= data.total;
      nav.append(
        prev,
        el(
          "span",
          data.offset +
            1 +
            "–" +
            (data.offset + data.items.length) +
            " of " +
            data.total,
        ),
        next,
      );
      box.append(nav);
    }
  }
  title.focus({ preventScroll: true });
  if (box.getBoundingClientRect().top < 0 || innerWidth <= 970)
    box.scrollIntoView();
}
$("morningOpen").onclick = () => run(() => morning());
$("morningBack").onclick = () =>
  run(() => morning(morningPage.day, morningPage.offset, morningPage.filter));
