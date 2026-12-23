"use strict";
const activityGroups = {
  ptr: "Congress trades",
  contribution: "Contributions",
  lda: "Lobbying",
  award: "Awards",
  insider: "SEC ownership",
  legislation: "Legislation",
  committees: "Assignments",
  hearings: "Hearings & meetings",
  votes: "Roll calls",
};
const allActivity = () => Object.keys(activityGroups);
const overviewActivity = () => allActivity().filter((k) => k !== "committees");
let activityBill = "",
  selectedActivity = overviewActivity(),
  activityMember = null,
  activityPage = null;
function resetActivity() {
  selectedActivity = overviewActivity();
  activityBill = "";
  $("activityCongress").hidden = true;
  for (const name of ["Measure", "Person", "Only"])
    $("activity" + name).replaceChildren();
  activityMember = null;
  activityPage = null;
  for (const name of ["Company", "Rows", "Sources", "Focus"])
    $("activity" + name).replaceChildren();
  for (const name of ["From", "To", "Query"]) $("activity" + name).value = "";
  $("activityOrder").value = "new";
  $("activityLeads").checked = true;
  $("activityApproved").checked = $("activityUndated").checked = false;
  $("activityScope").querySelector("div").replaceChildren();
  $("activityScope").open = false;
  $("activityNav").hidden = $("activityFocus").hidden = true;
  $("activityCount").textContent =
    $("activityGuide").textContent =
    $("activityHint").textContent =
      "";
}
function activityCompanies(id) {
  const picker = $("activityCompany");
  picker.replaceChildren(new Option("All saved records", ""));
  for (const entry of current.entries) {
    if (entry.kind !== "company") continue;
    const c = entry.data.center;
    picker.add(new Option(c.label + " \u00b7 " + c.id, c.id));
  }
  picker.value = id || "";
}
function openActivity(id) {
  if (busy) return;
  resetActivity();
  activityCompanies(id);
  $("caseActivity").click();
}
$("compareActivity").onclick = () => openActivity($("historyCompany").value);
$("seeActivity").onclick = () => $("caseActivity").click();
$("activityAdd").onclick = () => {
  if (busy) return;
  $("source").value = "company";
  $("addCompany").click();
};
function refreshActivity(offset = 0) {
  run(async () => {
    await loadActivity(offset);
    $("activitySources").scrollIntoView({ block: "nearest" });
  });
}
function selectActivity(key) {
  if (busy) return;
  if (!selectedActivity.includes(key)) selectedActivity.push(key);
  else if (selectedActivity.length > 1)
    selectedActivity = selectedActivity.filter((g) => g !== key);
  else selectedActivity = allActivity();
  refreshActivity();
}
function dateWindow(stamp, days) {
  const d = new Date(stamp + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}
function compareNear(stamp) {
  if (busy) return;
  selectedActivity = allActivity();
  activityMember = null;
  activityBill = "";
  $("activityFrom").value = dateWindow(stamp, -30);
  $("activityTo").value = dateWindow(stamp, 30);
  $("activityUndated").checked = false;
  $("activityQuery").value = "";
  $("activityOrder").value = "old";
  refreshActivity();
}
function filterMember(r) {
  if (busy) return;
  activityMember = r ? { id: r.member, name: r.memberName || r.member } : null;
  selectedActivity = r ? allActivity() : overviewActivity();
  $("activityQuery").value = "";
  refreshActivity();
}
function filterBill(id) {
  if (busy) return;
  activityBill = id;
  selectedActivity = activityMember ? allActivity() : overviewActivity();
  $("activityQuery").value = "";
  refreshActivity();
}
function measureName(id) {
  const [, type, n] = id.split("-");
  const labels = {
    hr: "H.R.",
    s: "S.",
    hres: "H.Res.",
    sres: "S.Res.",
    hjres: "H.J.Res.",
    sjres: "S.J.Res.",
    hconres: "H.Con.Res.",
    sconres: "S.Con.Res.",
  };
  return (labels[type] || type) + " " + n;
}
$("activityPerson").onchange = () => {
  const id = $("activityPerson").value;
  filterMember(
    id ? { member: id, memberName: activityPage.members[id] } : null,
  );
};
$("activityMeasure").onchange = () => filterBill($("activityMeasure").value);
$("activityOnly").onchange = () => {
  const key = $("activityOnly").value;
  selectedActivity = key ? [key] : allActivity();
  refreshActivity();
};
function congressControls(page) {
  const people = $("activityPerson"),
    bills = $("activityMeasure"),
    only = $("activityOnly");
  $("activityCongress").hidden = !page.congressChecked;
  if (!page.congressChecked) return;
  people.replaceChildren(new Option("All linked members", ""));
  bills.replaceChildren(new Option("All referenced bills", ""));
  only.replaceChildren(new Option("Combined sources", ""));
  for (const [id, name] of Object.entries(page.members).sort((a, b) =>
    a[1].localeCompare(b[1]),
  ))
    people.add(
      new Option(
        name +
          " / " +
          id +
          (page.tickerMembers.includes(id) ? " (ticker lead)" : ""),
        id,
      ),
    );
  for (const id of page.bills) bills.add(new Option(measureName(id), id));
  for (const [key, name] of Object.entries(activityGroups))
    only.add(
      new Option(name + " (" + page.counts[key].toLocaleString() + ")", key),
    );
  people.value = activityMember?.id || "";
  bills.value = activityBill;
  only.value = selectedActivity.length === 1 ? selectedActivity[0] : "";
  $("activityPath").textContent =
    activityMember && activityBill
      ? "Only this member's sponsorship and recorded positions on this measure appear. Clear the member to see the full bill history."
      : activityMember
        ? "119th Congress. See this member's recorded positions, sponsored measures and current committees. A committee calendar does not show attendance."
        : activityBill
          ? "119th Congress. Only filings, actions, meetings and roll calls that name this measure appear."
          : "119th Congress. Follow a bill from a lobbying filing or a member from a filing, campaign link or sponsorship. Select Assignments to include current roster checks.";
}
function activityRecord(r, filter) {
  const group =
    {
      bill: "legislation",
      step: "legislation",
      seat: "committees",
      vote: "votes",
      print: "hearings",
      meeting: "hearings",
      action: "award",
      sub: "award",
      trade: "insider",
      holding: "insider",
    }[r.kind] || r.kind;
  const card = el(
    "section",
    undefined,
    "activityItem historyItem card " + group,
  );
  const badges = el("div", undefined, "historyBadges");
  badges.append(el("span", r.source, "recordType"), el("small", r.dateLabel));
  if (r.comparison)
    badges.append(el("span", "Your approved comparison", "stage"));
  if (r.contextOnly) badges.append(el("span", "Ticker lead only", "stage"));
  if (r.amendment)
    badges.append(
      el("span", r.kind === "action" ? "Modification" : "Amendment", "stage"),
    );
  if (r.superseded) badges.append(el("span", "Superseded", "stage"));
  const title = el("div", undefined, "top");
  title.append(el("h4", r.title));
  if (r.amount) title.append(el("strong", r.amount, "amount"));
  card.append(badges, title, el("p", r.role + " \u00b7 " + r.company, "hint"));
  if (r.summary) card.append(el("p", r.summary, "activityLine"));
  if (
    r.kind === "seat" ||
    r.kind === "meeting" ||
    r.kind === "print" ||
    r.kind === "vote" ||
    r.kind === "bill" ||
    r.kind === "step"
  )
    card.append(el("small", r.limit, "caution"));
  if (r.instrument)
    card.append(
      el(
        "p",
        [r.instrument, r.action, r.ownershipType, r.position, r.underlying]
          .filter(Boolean)
          .join(" \u00b7 "),
        "activityLine",
      ),
    );
  if (r.kind === "lda") {
    const amounts = r.detail.filter(
      ([k]) => k === "Income reported" || k === "Expenses reported",
    );
    if (amounts.length)
      card.append(
        el(
          "p",
          amounts.map((pair) => pair.join(" ")).join(" \u00b7 "),
          "activityLine",
        ),
      );
  }
  if (!r.activityDate && r.date)
    badges.append(el("span", "Reported " + r.date, "stage"));
  if (r.contextOnly)
    card.append(
      el(
        "p",
        r.kind === "ptr"
          ? "Check the issuer and reported owner in the filing. A ticker can change hands."
          : "This connection starts with an unconfirmed issuer. Use it only as context.",
        "caution",
      ),
    );
  if (r.clientNames?.length)
    card.append(
      el("p", "Reviewed link to " + r.clientNames.join(" / "), "activityLine"),
    );
  if (r.kind === "contribution")
    card.append(
      el(
        "small",
        "The reported recipient is a committee. A campaign link does not establish personal income.",
      ),
    );
  const tools = el("div", undefined, "activityTools");
  const pin = button(r.pin ? "View pin" : "Pin record", () => {
    if (r.pin) return openCompanyPin(r.pin);
    run(async () => {
      const result = await request("save", {
        kind: "history",
        activity: true,
        company: filter.company,
        approved: filter.approved,
        member: filter.member,
        bill: filter.bill,
        leads: filter.leads,
        row: r.id,
        key: r.key,
      });
      r.pin = result.entries.find(
        (e) => e.kind === "history" && e.data.record.key === r.key,
      ).key;
      display(result);
      pin.textContent = "View pin";
    });
  });
  if (r.activityDate)
    tools.append(button("30 days either side", () => compareNear(r.date)));
  if (r.member && !activityMember)
    tools.append(button("Same member", () => filterMember(r)));
  if (r.bill && !activityBill)
    tools.append(
      button("Follow " + measureName(r.bill), () => filterBill(r.bill)),
    );
  if (r.measures?.length && !activityBill) {
    const select = el("select");
    select.setAttribute("aria-label", "Follow a bill from this filing");
    select.add(new Option("Bills in filing (" + r.measures.length + ")", ""));
    for (const id of r.measures) select.add(new Option(measureName(id), id));
    select.onchange = () => {
      if (select.value) filterBill(select.value);
    };
    tools.append(select);
  }
  tools.append(pin);
  const detail = el("details", undefined, "sourceDetail");
  detail.append(el("summary", "Source and details"));
  historyReceipt(detail, r);
  card.append(tools, detail);
  return card;
}
async function loadActivity(offset = 0) {
  activityCompanies($("activityCompany").value);
  const root = $("activityRows"),
    summary = $("activityCount"),
    scope = $("activityScope"),
    focus = $("activityFocus"),
    nav = $("activityNav");
  root.replaceChildren();
  focus.replaceChildren();
  $("activitySources").replaceChildren();
  $("activityHint").textContent = "";
  $("activityCongress").hidden = true;
  scope.hidden = nav.hidden = focus.hidden = true;
  scope.querySelector("div").replaceChildren();
  $("activityGuide").textContent = "";
  if ($("activityCompany").options.length < 2) {
    summary.textContent =
      "Save a company to start. Choose an SEC issuer for stock trades, a lobbying client for PAC links or a recipient for awards.";
    return;
  }
  if (activityBill) {
    focus.hidden = false;
    focus.append(
      el("strong", measureName(activityBill) + " / 119th Congress"),
      button("Clear bill", () => filterBill("")),
    );
  }
  if (activityMember) {
    focus.hidden = false;
    focus.append(
      el("strong", "Records linked to " + activityMember.name),
      button("Clear member", () => filterMember(null)),
    );
  }
  const filter = {
    activity: true,
    company: $("activityCompany").value,
    approved: $("activityApproved").checked,
    leads: $("activityLeads").checked,
    undated: $("activityUndated").checked,
    groups: selectedActivity,
    member: activityMember?.id || "",
    bill: activityBill,
    query: $("activityQuery").value,
    from: $("activityFrom").value,
    to: $("activityTo").value,
    oldest: $("activityOrder").value === "old",
    offset,
  };
  summary.textContent = "Reading local records\u2026";
  const controls = [...$("activity").querySelectorAll("input,select,button")];
  controls.forEach((c) => (c.disabled = true));
  try {
    activityPage = await request("history", filter);
  } catch (e) {
    summary.textContent =
      "Activity unavailable. Check the filters and local files.";
    throw e;
  } finally {
    controls.forEach((c) => (c.disabled = false));
  }
  const { total, pageSize, counts, records } = activityPage;
  congressControls(activityPage);
  scope.hidden = false;
  const info = scope.querySelector("div");
  info.replaceChildren(
    el(
      "p",
      "Disclosures and contributions checked " +
        activityPage.checked.slice(0, 10) +
        ". Company history checked " +
        activityPage.baseChecked.slice(0, 10) +
        ". Dates use the source event, except lobbying uses the posting date. A reporting quarter can cover earlier activity.",
    ),
    el(
      "p",
      "Congress shows readable stock lines with a reviewed filer and one proposed ticker match. Scanned pages, unmatched assets and name matches are excluded. Only direct contributions from linked committees appear. Corrections can repeat amounts.",
    ),
    el(
      "p",
      "Federal actions include recipients, listed parents and subaward parties. The November 6, 2026 archives cover fiscal 2024 through part of 2027. SEC holdings and trades cover filing quarters from 2006 Q1 through 2026 Q3. See Company history for other filing types.",
    ),
  );
  if (activityPage.congressChecked)
    info.append(
      el(
        "p",
        "Legislative sources checked " +
          activityPage.congressChecked.slice(0, 10) +
          ". Bill links require the same client, filing and content. Counts include individual action entries and separate meeting and transcript records. A roster check is not an appointment date. Committee events may predate membership. A member view can include unrelated matters.",
      ),
    );
  const ul = el("ul");
  for (const [id, name] of Object.entries(activityPage.scope))
    ul.append(
      el(
        "li",
        name +
          " \u00b7 " +
          id +
          (activityPage.approved[id]
            ? " \u00b7 Your comparison of " + activityPage.approved[id]
            : ""),
      ),
    );
  info.append(ul);
  const sourceIDs = Object.keys(activityPage.scope);
  const missing = [
    ["sec:", "an SEC issuer for stock trades"],
    ["lobbying:", "a lobbying client for filings and PAC links"],
    ["recipient:", "a recipient for awards"],
  ].filter(([prefix]) => !sourceIDs.some((v) => v.startsWith(prefix)));
  $("activityGuide").textContent = missing.length
    ? "To compare more sources, add " +
      missing.map(([, text]) => text).join(" or ") +
      "."
    : "";

  for (const [key, name] of Object.entries(activityGroups)) {
    if (!(key in counts)) continue;
    const chip = button("", () => selectActivity(key), key);
    chip.setAttribute("aria-pressed", String(selectedActivity.includes(key)));
    chip.append(el("small", name), el("strong", counts[key].toLocaleString()));
    $("activitySources").append(chip);
  }
  $("activityHint").textContent =
    "Select a source to hide or show it. Counts reflect the filters. Zero means no matching rows in this copy." +
    (activityPage.congressChecked
      ? ""
      : " The congressional index is unavailable.");
  summary.textContent = total
    ? (offset + 1).toLocaleString() +
      "\u2013" +
      (offset + records.length).toLocaleString() +
      " of " +
      total.toLocaleString() +
      " entries"
    : "No matching activity. Try other dates or compare another source ID.";
  let last = null;
  for (const r of records) {
    if (r.activityDate !== last) {
      root.append(el("h4", r.activityDate || "Date to check", "activityDay"));
      last = r.activityDate;
    }
    root.append(activityRecord(r, filter));
  }
  nav.hidden = total <= pageSize;
  nav.querySelector("span").textContent =
    "Page " + (offset / pageSize + 1) + " of " + Math.ceil(total / pageSize);
  $("activityPrev").disabled = !offset;
  $("activityNext").disabled = offset + records.length >= total;
}
$("activityPrev").onclick = () =>
  refreshActivity(activityPage.offset - activityPage.pageSize);
$("activityNext").onclick = () =>
  refreshActivity(activityPage.offset + activityPage.pageSize);
$("activityApply").onclick = () => refreshActivity();
$("activityAll").onclick = () => {
  if (!busy) {
    selectedActivity = allActivity();
    refreshActivity();
  }
};
$("activityReset").onclick = () => {
  if (!busy) {
    resetActivity();
    refreshActivity();
  }
};
for (const name of [
  "Company",
  "Order",
  "Leads",
  "Approved",
  "Undated",
  "From",
  "To",
])
  $("activity" + name).onchange = () => {
    if (
      name === "Leads" &&
      activityMember &&
      activityPage?.congressChecked &&
      !$("activityLeads").checked &&
      activityPage.tickerMembers.includes(activityMember.id)
    )
      activityMember = null;
    if (["Company", "Approved"].includes(name)) {
      activityBill = "";
      activityMember = null;
    }
    if (name === "Undated" && $("activityUndated").checked)
      $("activityFrom").value = $("activityTo").value = "";
    if (["From", "To"].includes(name)) $("activityUndated").checked = false;
    refreshActivity();
  };
$("activityQuery").onkeydown = (e) => {
  if (e.key === "Enter") refreshActivity();
};
$("activityQuery").oninput = () => {
  $("activityNav").hidden = true;
  $("activityCount").textContent = "Apply the search to update these results.";
};
