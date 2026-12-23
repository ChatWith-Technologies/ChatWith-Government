"use strict";

const briefSources = {
  sec: "SEC filing records",
  lda: "lobbying filings",
  gleif: "ownership records",
  sub: "subawards",
  fec: "committee contributions",
  expense: "committee expenses",
  summary: "award summaries",
  action: "award actions",
  trade: "SEC transactions",
  holding: "SEC holdings",
  ptr: "congressional trade records",
  contribution: "PAC gifts",
  reference: "bill references",
  bill: "bills",
  step: "bill actions",
  seat: "committee seats",
  meeting: "meetings",
  print: "printed hearings",
  vote: "votes",
  positions: "vote positions",
};
function refreshSummary(state) {
  const box = el("div", undefined, "refreshSummary");
  if (!state?.status) {
    box.append(
      el(
        "p",
        "No automatic refresh recorded. You can compare the files on this computer.",
        "hint",
      ),
    );
    return box;
  }
  const message = {
    failed:
      "Refresh failed. The previous files are still in use. New activity may be missing.",
    running:
      "A refresh started. Showing the last complete files until it finishes.",
    comparing: "Records updated. Case checks are in progress.",
    partial:
      "Records updated. At least one case check failed. Check the comparison time below.",
  }[state.status];
  if (message) box.append(el("strong", message));
  if (state.successful) {
    const detail = el("details");
    detail.append(el("summary", "Records updated " + stamp(state.successful)));
    const list = el("ul");
    for (const [key, n] of Object.entries(state.coverage.changes || {}))
      list.append(
        el(
          "li",
          (n > 0 ? "+" : "") +
            n.toLocaleString() +
            " " +
            (briefSources[key] || key),
        ),
      );
    detail.append(
      el(
        "p",
        list.childElementCount
          ? "Net change across the local files since the previous update. Counts can include older records and corrections."
          : "Record counts stayed the same. Individual records may have changed.",
      ),
      list,
    );
    detail.append(
      el(
        "p",
        "The graph, federal award actions and quarterly SEC transactions use retained editions. Their dates do not advance with this check.",
      ),
    );
    box.append(detail);
    if (Date.now() - Date.parse(state.successful) > 36 * 3600000)
      box.append(
        el("strong", "The last completed refresh was over 36 hours ago."),
      );
  }
  return box;
}
function briefEvidence(lead, title) {
  const proof = el("details", undefined, "leadProof");
  proof.append(
    el("summary", title + " · " + lead.records.length + " records"),
    el("p", lead.why),
  );
  const list = el("ol");
  for (const record of lead.records) list.append(leadEvidence(record));
  proof.append(
    list,
    el("strong", "What else could explain it?"),
    el("p", lead.alternative),
  );
  return proof;
}
function briefCard({ lead, change, before }, brief) {
  const box = el("section", undefined, "card leadCard");
  const tags = el("div", undefined, "historyBadges");
  tags.append(
    el(
      "span",
      {
        new: "New to this case",
        changed: "Record changed",
        missing: "No longer matched",
      }[change],
      "stage",
    ),
    el("strong", lead.label),
  );
  if (lead.ticker) tags.append(el("span", "Ticker lead only", "stage"));
  if (lead.comparison) tags.append(el("span", "Approved comparison", "stage"));
  box.append(tags, el("h4", lead.subject));
  if (lead.watches.length)
    box.append(el("p", "Watched · " + lead.watches.join(" · "), "hint"));
  if (change === "missing")
    box.append(
      el(
        "p",
        "The earlier sequence no longer matches. A different first event, coverage or scope can change a match. Check the prior evidence before drawing a conclusion.",
      ),
    );
  if (change === "new" && !lead.fresh.some(Boolean))
    box.append(
      el(
        "p",
        "The records were already in other leads. The connection is new to this comparison.",
      ),
    );
  const list = el("ol", undefined, "briefEvents");
  const describe = (r) =>
    [r.date, r.title, r.amount, r.summary].filter(Boolean).join(" · ");
  lead.records.forEach((r, i) => {
    const line = el("li");
    const prev = before?.records[i];
    if (prev && before.versions[i] !== lead.versions[i]) {
      line.append(el("strong", "Changed · " + r.source));
      if (describe(prev) !== describe(r))
        line.append(el("div", "Before · " + describe(prev), "hint"));
      else
        line.append(el("div", "Check the two source versions below.", "hint"));
    } else if (lead.fresh?.[i])
      line.append(el("strong", "New to the comparison · " + r.source));
    line.append(el("div", describe(r)));
    list.append(line);
  });
  box.append(list);
  if (before && lead.versions.every((v, i) => before.versions[i] === v))
    box.append(
      el(
        "p",
        "The link or recorded position changed. Compare the two sets of source details.",
      ),
    );
  box.append(
    historyCheck(lead.priority),
    briefEvidence(
      lead,
      change === "missing" ? "Previous evidence" : "Review evidence",
    ),
  );
  if (before) box.append(briefEvidence(before, "Previous evidence"));
  box.append(
    button(
      "Investigate",
      () =>
        beginGuide({
          day: brief.day,
          checked: brief.checked,
          token: lead.token,
        }),
      "investigate",
    ),
  );
  return box;
}
async function loadBrief(day = "", offset = 0, prepare = false, origin = null) {
  if (origin) $("morningBack").hidden = false;
  const box = $("briefBody");
  box.replaceChildren(el("p", "Checking the case files…"));
  const hasCompany = current.entries.some((e) => e.kind === "company");
  $("briefCheck").disabled = !hasCompany;
  let data;
  try {
    data = await request(prepare ? "prepareBriefing" : "briefing", {
      day,
      offset,
      ...origin,
    });
    if (!data.days.length && !prepare && hasCompany && !origin?.focus)
      return loadBrief("", 0, true, origin);
  } catch (e) {
    box.replaceChildren(
      el(
        "p",
        "Could not compare records. The last saved briefing is unchanged.",
      ),
    );
    throw e;
  }
  $("recordStatus").replaceChildren(refreshSummary(data.refresh));
  box.replaceChildren();
  if (!hasCompany)
    box.append(el("p", "Save a company to start daily comparisons."));
  if (!data.day) return;
  const nav = el("div", undefined, "top");
  const when = el("select");
  when.setAttribute("aria-label", "Briefing date");
  for (const date of data.days) when.add(new Option(date, date));
  when.value = data.day;
  when.onchange = () => run(() => loadBrief(when.value));
  nav.append(el("strong", "Compared " + stamp(data.checked)), when);
  const { new: found = 0, changed = 0, missing = 0 } = data.counts;
  const stats = el("div", undefined, "briefStats");
  for (const [value, label] of [
    [found, "New leads"],
    [changed, "Changed"],
    [missing, "No longer matched"],
  ]) {
    const metric = el("div");
    metric.append(el("strong", String(value)), el("span", label));
    stats.append(metric);
  }
  box.append(nav, stats);
  const first = data.compared === data.checked;
  box.append(
    el(
      "p",
      first
        ? "Starting point saved. Future checks will show changes here."
        : "Net changes since " +
            stamp(data.compared) +
            ". Older events can appear when records are added later.",
    ),
  );
  const coverage = data.coverage;
  if (coverage.unavailable.length)
    box.append(
      el("p", "Watch unavailable · " + coverage.unavailable.join(", ")),
    );
  const scope = el("details", undefined, "refreshSummary");
  scope.append(
    el("summary", data.total + " matching sequences · Coverage and limits"),
  );
  scope.append(
    el(
      "p",
      "All saved companies, 30 days between events, including possible ticker links. Watches also use their own settings. Each sequence appears once. Changing the case or watches can change the results. Timing cannot establish motive.",
    ),
  );
  scope.append(
    el(
      "p",
      "History checked " +
        stamp(coverage.history) +
        " · Activity checked " +
        stamp(coverage.activity) +
        " · Congress checked " +
        stamp(coverage.congress),
    ),
  );
  if (coverage.archives.length)
    scope.append(el("p", "Award archives · " + coverage.archives.join(", ")));
  if (coverage.quarters.length)
    scope.append(
      el(
        "p",
        "SEC owner extracts · " +
          coverage.quarters[0] +
          " to " +
          coverage.quarters.at(-1),
      ),
    );
  box.append(scope);
  for (const item of data.items) {
    const card = briefCard(item, data);
    box.append(card);
    if (item.lead.token === origin?.focus) {
      card.tabIndex = -1;
      card.querySelector(".leadProof").open = true;
      card.focus({ preventScroll: true });
      card.scrollIntoView({ block: "start" });
    }
  }
  const count = found + changed + missing;
  if (count > data.pageSize) {
    const pager = el("div", undefined, "top");
    const go = (next) =>
      run(async () => {
        await loadBrief(data.day, next);
        box.scrollIntoView();
      });
    const prev = button("Previous", () => go(offset - data.pageSize)),
      next = button("Next", () => go(offset + data.pageSize));
    prev.disabled = offset === 0;
    next.disabled = offset + data.pageSize >= count;
    pager.append(
      prev,
      el(
        "span",
        offset + 1 + "–" + (offset + data.items.length) + " of " + count,
      ),
      next,
    );
    box.append(pager);
  }
}
$("briefCheck").onclick = () => run(() => loadBrief("", 0, true));
