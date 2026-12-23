"use strict";
let historyState = null;
let holdingTrack = null;
function followHolding(record) {
  if (busy || !record.series || !historyState) return;
  holdingTrack = {
    key: record.series,
    previous: historyState.filter,
    offset: historyState.offset,
  };
  $("holdingTrack").hidden = false;
  $("holdingTrack").querySelector("h4").textContent = record.seriesName;
  $("historySource").value = "";
  $("historyMode").value = "positions";
  $("historyOrder").value = "old";
  for (const key of ["historyQuery", "historyFrom", "historyTo"])
    $(key).value = "";
  refreshHistory();
}
$("leaveTrack").onclick = () => {
  if (busy || !holdingTrack) return;
  const { previous, offset } = holdingTrack;
  holdingTrack = null;
  $("holdingTrack").hidden = true;
  $("holdingTrack").querySelector("h4").textContent = "";
  for (const key of ["company", "source", "mode", "query", "from", "to"])
    $("history" + key[0].toUpperCase() + key.slice(1)).value = previous[key];
  $("historyLinked").checked = previous.linked;
  $("historyOrder").value = previous.oldest ? "old" : "new";
  refreshHistory(offset);
};
function sourceLink(url) {
  const a = link("Original record \u2197", url);
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}
function historyName(r) {
  const ref = r.detail.find(
    ([key]) =>
      [
        "Transaction key",
        "Accession",
        "Filing",
        "Action key",
        "SAM report",
        "Archive row",
        "Row",
        "Award key",
      ].includes(key) &&
      (key !== "Filing" || r.kind === "lda"),
  );
  return [
    r.company,
    r.date || "Date unknown",
    r.title,
    r.amount,
    r.action,
    r.position,
    r.underlying,
    r.form
      ? "Form " +
        r.form +
        " / row " +
        r.detail.find(([key]) => key === "Row")?.[1]
      : "",
    ref?.join(" "),
  ]
    .filter(Boolean)
    .join(" \u00b7 ");
}
function historyReceipt(panel, r) {
  panel.append(
    el("p", r.limit),
    el("small", r.role + " \u00b7 " + r.identifiers.join(" / ")),
  );
  if (r.superseded)
    panel.append(el("strong", "Earlier report. A later record replaced it."));
  const dl = el("dl", undefined, "receiptList");
  for (const [name, value] of r.detail)
    dl.append(el("dt", name), el("dd", value));
  panel.append(dl);
  if (r.url) panel.append(sourceLink(r.url));
  else
    panel.append(
      el(
        "small",
        "Use the source identifiers above. No direct link is available.",
      ),
    );
}
function populateCompanies(selected) {
  const select = $("historyCompany");
  select.replaceChildren(new Option("All saved companies", ""));
  for (const e of current?.entries || []) {
    if (e.kind !== "company") continue;
    const c = e.data.center;
    select.add(new Option(c.label + " \u00b7 " + c.id, c.id));
  }
  select.value = selected || "";
}
function resetHistory() {
  historyState = null;
  holdingTrack = null;
  $("holdingTrack").hidden = true;
  $("holdingTrack").querySelector("h4").textContent = "";
  $("historyCompany").replaceChildren();
  for (const id of [
    "historySource",
    "historyMode",
    "historyQuery",
    "historyFrom",
    "historyTo",
  ])
    $(id).value = "";
  $("historyLinked").checked = true;
  $("historyOrder").value = "new";
  $("historyRows").replaceChildren();
  $("historyCount").textContent = "";
  $("historyCoverage").querySelector("div").replaceChildren();
  $("historyCoverage").open = false;
  $("historyNav").hidden = true;
  $("historyLimit").textContent = "";
}
function historyFilters() {
  return {
    series: holdingTrack?.key || "",
    company: $("historyCompany").value,
    linked: $("historyLinked").checked,
    source: $("historySource").value,
    mode: $("historyMode").value,
    from: $("historyFrom").value,
    to: $("historyTo").value,
    query: $("historyQuery").value,
    oldest: $("historyOrder").value === "old",
  };
}
async function loadHistory(offset = 0) {
  populateCompanies($("historyCompany").value);
  const hasCompanies = $("historyCompany").options.length > 1;
  const root = $("historyRows"),
    count = $("historyCount"),
    coverage = $("historyCoverage");
  root.replaceChildren();
  $("historyNav").hidden = true;
  coverage.hidden = true;
  $("historyLimit").textContent = "";
  if (!hasCompanies) {
    count.textContent = "Save a company to see its history.";
    root.append(button("Go to overview", () => $("caseOverview").click()));
    return;
  }
  const filter = historyFilters();
  count.textContent = "Reading local records\u2026";
  const controls = [...$("history").querySelectorAll("select,input,button")];
  controls.forEach((c) => (c.disabled = true));
  let result;
  try {
    result = await request("history", { ...filter, offset });
  } catch (e) {
    count.textContent = "History unavailable.";
    throw e;
  } finally {
    controls.forEach((c) => (c.disabled = false));
  }
  historyState = { ...result, filter };
  const { records, scope, total, pageSize } = result;
  const scopeBody = coverage.querySelector("div");
  coverage.hidden = false;
  const companies = Object.entries(scope);
  scopeBody.replaceChildren(
    el(
      "p",
      "Local database export " +
        result.checked.slice(0, 10) +
        " UTC. Only records matched to saved source IDs or the listed connections appear here. Earlier reports and amendments stay separate. No match by name.",
    ),
    el(
      "p",
      "Federal action archives by fiscal year. " +
        [
          ...new Set(
            result.archives.map(
              (f) =>
                f.slice(0, 6) + " (" + f.split("_Full_")[1].slice(0, 8) + ")",
            ),
          ),
        ].join(", ") +
        ". The archive date limits coverage for each year.",
    ),
    el(
      "p",
      (result.quarters.length
        ? "SEC Forms 3, 4 and 5 cover " +
          result.quarters[0].toUpperCase() +
          " through " +
          result.quarters.at(-1).toUpperCase() +
          " by filing quarter. Trade dates and report periods can be earlier. Joint reports appear once. "
        : "This edition has no SEC trade extracts. ") +
        "The filing index is separate. GLEIF covers accounting consolidation from the July 2026 edition. A registry update does not prove a change of ownership.",
    ),
    el(
      "p",
      "Linked PACs have separate finances. An award summary may repeat amounts from individual actions. Do not add all rows together.",
    ),
  );
  const ul = el("ul");
  for (const [id, name] of companies)
    ul.append(el("li", name + " \u00b7 " + id));
  scopeBody.append(ul);
  coverage.querySelector("summary").textContent =
    "Coverage and identifiers (" + companies.length + ")";
  count.textContent = total
    ? (offset + 1).toLocaleString() +
      "\u2013" +
      (offset + records.length).toLocaleString() +
      " of " +
      total.toLocaleString() +
      " entries"
    : "No matching entries in this local copy.";
  $("historyLimit").textContent =
    "Award actions cover " +
    [...new Set(result.archives.map((f) => f.slice(0, 6)))].join(", ") +
    ". Latest archive " +
    (result.archives.at(-1) || "_Full_unknown")
      .split("_Full_")[1]
      .slice(0, 8)
      .replace(/(\d{4})(\d{2})(\d{2})/, "$1-$2-$3") +
    ". " +
    (result.quarters.length
      ? "SEC trade extracts end in " +
        result.quarters.at(-1).toUpperCase().replace("Q", " Q") +
        ". "
      : "No SEC trade extracts. ") +
    "Check amendments before using the figures.";
  for (const r of records) {
    const item = el("section", undefined, "card historyItem");
    const header = el("div", undefined, "top");
    const badges = el("div", undefined, "historyBadges");
    badges.append(el("span", r.source, "recordType"));
    if (r.instrument) badges.append(el("span", r.instrument, "stage"));
    if (r.amendment)
      badges.append(
        el("span", r.kind === "action" ? "Modification" : "Amendment", "stage"),
      );
    if (r.superseded) badges.append(el("span", "Superseded", "stage"));
    header.append(
      badges,
      el("small", r.dateLabel + " \u00b7 " + (r.date || "Date unknown")),
    );
    const title = el("div", undefined, "top");
    title.append(el("h4", r.title));
    if (r.amount) title.append(el("strong", r.amount, "amount"));
    const bottom = el("div", undefined, "top");
    const pin = button(r.pin ? "View pin" : "Pin record", () => {
      if (r.pin) return openCompanyPin(r.pin);
      run(async () => {
        const response = await request("save", {
          kind: "history",
          company: filter.company,
          linked: filter.linked,
          row: r.id,
          key: r.key,
        });
        r.pin = response.entries.find(
          (e) => e.kind === "history" && e.data.record.key === r.key,
        ).key;
        if (response.version === current.version) display(response);
        pin.textContent = "View pin";
        pin.focus({ preventScroll: true });
      });
    });
    bottom.append(el("p", r.role + " \u00b7 " + r.company, "hint"), pin);
    const details = el("details", undefined, "sourceDetail");
    details.append(el("summary", "Source and details"));
    historyReceipt(details, r);
    item.append(header, title);
    if (r.instrument) {
      const strip = el("div", undefined, "positionStrip");
      const change = el("div"),
        balance = el("div");
      change.append(
        el(
          "small",
          "Form " + r.form + " \u00b7 Filed " + (r.filed || "date unknown"),
        ),
        el("strong", r.action),
      );
      balance.append(
        el(
          "small",
          r.ownershipType +
            (r.kind === "trade"
              ? " \u00b7 Balance after"
              : " \u00b7 Reported balance"),
        ),
        el("strong", r.position),
      );
      if (r.underlying) balance.append(el("small", r.underlying));
      strip.append(change, balance);
      item.append(strip);
      if (r.amendment)
        item.append(
          el("small", "Amended report. Check against the earlier filing."),
        );
      if (r.series && !holdingTrack)
        bottom.insertBefore(
          button("Follow holding", () => followHolding(r)),
          pin,
        );
    }
    item.append(bottom, details);
    root.append(item);
  }
  const nav = $("historyNav");
  nav.hidden = total <= pageSize;
  nav.querySelector("span").textContent =
    "Page " +
    (offset / pageSize + 1).toLocaleString() +
    " of " +
    Math.ceil(total / pageSize).toLocaleString();
  $("historyPrev").disabled = !offset;
  $("historyNext").disabled = offset + records.length >= total;
}
function refreshHistory(offset = 0) {
  run(async () => {
    await loadHistory(offset);
    $("historyCount").scrollIntoView({ block: "nearest" });
  });
}
$("historyPrev").onclick = () =>
  refreshHistory(historyState.offset - historyState.pageSize);
$("historyNext").onclick = () =>
  refreshHistory(historyState.offset + historyState.pageSize);
$("historyReset").onclick = () => {
  if (!busy) {
    resetHistory();
    refreshHistory();
  }
};
$("applyHistory").onclick = () => refreshHistory();
for (const id of [
  "historySource",
  "historyMode",
  "historyCompany",
  "historyOrder",
  "historyLinked",
  "historyFrom",
  "historyTo",
])
  $(id).onchange = () => {
    if (holdingTrack && ["historyCompany", "historyLinked"].includes(id)) {
      holdingTrack = null;
      $("holdingTrack").hidden = true;
      $("holdingTrack").querySelector("h4").textContent = "";
    }
    refreshHistory();
  };
$("historyQuery").onkeydown = (e) => {
  if (e.key === "Enter") refreshHistory();
};
$("historyQuery").oninput = () => {
  $("historyNav").hidden = true;
  $("historyCount").textContent = "Apply filters to update the results.";
};
