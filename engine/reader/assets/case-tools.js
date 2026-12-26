// Shared by the review queue, connection explorer and case desk. No browser storage.
const caseTools = (() => {
  const params = new URLSearchParams(location.hash.slice(1));
  let active = params.get("case") || "";
  const home = document.getElementById("caseHome");
  function scope(url) {
    if (!active) return url;
    const [path, hash = ""] = url.split("#");
    const query = new URLSearchParams(
      hash.includes("=") ? hash : hash ? "id=" + hash : "",
    );
    query.set("case", active);
    return path + "#" + query;
  }
  const setActive = (id) => {
    active = id;
    if (home) {
      home.href = scope("/cases");
      for (const a of document.querySelectorAll(
        'a[href^="/explore"],a[href^="/companies"]',
      )) {
        a.href = scope(a.getAttribute("href"));
      }
    }
  };
  setActive(active);
  async function request(action, data = {}) {
    const res = await fetch("/api/local/cases", {
      method: "POST",
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        "X-ChatWith-CSRF": document.querySelector('meta[name="cw-csrf"]')
          .content,
      },
      body: JSON.stringify({ case: active, ...data, action }),
    });
    const result = await res.json();
    if (!res.ok) throw Error(result.error || "Unable to save.");
    return result;
  }
  const box = document.createElement("dialog");
  box.id = "caseSave";
  box.innerHTML =
    '<h2>Save to case</h2><p class="saveWhat"></p><label>Case file<select></select></label><label>New case name<input maxlength="120" autocomplete="off"></label><label>View name<input maxlength="120" autocomplete="off"></label><p class="saveError" role="alert"></p><div><button>Cancel</button><button class="primary">Save</button></div>';
  document.body.append(box);
  const select = box.querySelector("select"),
    [name, title] = box.querySelectorAll("input"),
    [cancel, save] = box.querySelectorAll("button"),
    err = box.querySelector(".saveError");
  cancel.onclick = () => box.close();
  box.oncancel = (e) => {
    if (cancel.disabled) e.preventDefault();
  };
  select.onchange = () => {
    name.parentElement.hidden = !!select.value;
  };
  let seq = 0;
  async function offer(data, what) {
    if (box.open) return;
    const n = ++seq;
    box.querySelector(".saveWhat").textContent = what;
    title.parentElement.hidden = data.kind !== "view";
    title.value = what.slice(0, 120);
    name.value = "";
    err.textContent = "";
    select.replaceChildren();
    save.disabled = true;
    box.showModal();
    try {
      const r = await request("list");
      if (n !== seq || !box.open) return;
      for (const c of r.cases) select.add(new Option(c.name, c.id));
      select.add(new Option("+ New case", ""));
      select.value = r.cases.some((c) => c.id === active)
        ? active
        : r.cases[0]?.id || "";
      select.onchange();
      save.disabled = false;
      (select.value ? select : name).focus();
    } catch (e) {
      err.textContent = e.message;
      return;
    }
    save.onclick = async () => {
      if (!select.value && !name.value.trim()) {
        name.focus();
        return;
      }
      if (data.kind === "view" && !title.value.trim()) {
        title.focus();
        return;
      }
      save.disabled = cancel.disabled = select.disabled = true;
      try {
        if (!select.value) {
          const created = await request("create", { name: name.value });
          select.add(new Option(created.name, created.id));
          select.value = created.id;
          select.onchange();
        }
        const r = await request("save", {
          ...data,
          case: select.value,
          name: title.value,
        });
        setActive(r.id);
        box.close();
        const toast = document.createElement("a");
        toast.href = home.href;
        toast.id = "caseToast";
        toast.setAttribute("role", "status");
        toast.textContent = "Saved · Open " + r.name + " →";
        document.getElementById("caseToast")?.remove();
        document.body.append(toast);
        setTimeout(() => toast.remove(), 6500);
      } catch (e) {
        err.textContent = e.message;
      } finally {
        save.disabled = cancel.disabled = select.disabled = false;
      }
    };
  }
  const verbs = {
    self_filed: "Self-filing",
    sam: "Same UEI",
    sec_lei: "Filed ID match",
    award_parent: "Parent on award",
    official_pair: "Reviewed IDs",
    seat: "Committee seat",
    contract: "Contract",
    grant: "Grant",
    related_org: "Related org",
    officer: "Officer / trustee",
    schedule_l: "Schedule L transaction",
    assistance: "Assistance",
    agency: "Awarding agency",
    trip: "Travel report",
    disclosure: "Stock disclosure",
    parent: "Direct parent lead",
    ultimate: "Ultimate parent lead",
    mention: "Bill mention",
    link: "PAC match",
    gift: "Contribution",
    sponsor: "Sponsor",
    cosponsor: "Cosponsor",
    vote: "Recorded vote",
    lobbyist: "Lobbying report",
    sec3: "SEC Form 3",
    sec4: "SEC Form 4",
    sec5: "SEC Form 5",
  };
  function label(n) {
    const part = n.label.split(" · ");
    return n.kind === "bill" ? part[0] : n.label;
  }
  const idTypes = {
    sec: "CIK / Ticker",
    lei: "LEI",
    ein: "EIN",
    ticker: "Ticker",
    sam: "UEI",
    recipient: "UEI",
    registrant: "Registrant ID",
    lobbying: "Registrant / client",
  };
  function identifier(n) {
    const id = n.id.slice(n.id.indexOf(":") + 1);
    const prefix = idTypes[n.kind] || n.kind;
    return (
      prefix + " " + (n.kind === "sec" && /^\d+$/.test(id) ? id.padStart(10, "0") : id)
    );
  }
  function relationLabel(edge) {
    if (edge.relation === "award_parent")
      return edge.outgoing ? "Reported parent" : "Award recipient";
    if (edge.relation === "parent" || edge.relation === "ultimate")
      return (
        (edge.relation === "parent" ? "Direct " : "Ultimate ") +
        (edge.outgoing ? "parent lead" : "child lead")
      );
    return verbs[edge.relation] || edge.relation;
  }
  function describe(source, edge) {
    const peer = edge.peer;
    const [a, b] = edge.outgoing ? [source, peer] : [peer, source];
    if (edge.claim) {
      return {
        peer,
        b,
        claim: edge.claim,
        limit:
          edge.limit ||
          "Check the original primary record for scope, amendments, and limitations.",
        date: edge.hop && edge.hop > 1 ? "Hop " + edge.hop + " · Record date" : "Record date",
      };
    }
    const left = label(a),
      right = label(b);
    let date = "Filing date",
      claim,
      limit;
    switch (edge.relation) {
      case "sec_lei":
        claim =
          left +
          " reported " +
          identifier(b) +
          " with " +
          identifier(a) +
          " in Form N-CEN. GLEIF lists " +
          right +
          " under this LEI.";
        limit =
          "This match covers the filing registrant. It does not extend to advisers, funds in the same family or parent companies.";
        break;
      case "sam":
        claim =
          "USAspending lists " +
          left +
          " and SAM.gov lists " +
          right +
          " under the same " +
          identifier(a) +
          ".";
        date = "Registration observed";
        limit =
          "This confirms one registration. Other sites or affiliates can have different IDs. The current SAM.gov entry may have changed.";
        break;
      case "self_filed":
        claim =
          left +
          " filed on its own behalf as " +
          right +
          " under " +
          identifier(b) +
          ".";
        date = "Review";
        limit =
          "The review applies to this lobbying client. It does not connect an award recipient or an SEC filer by name.";
        break;
      case "award_parent":
        claim =
          "USAspending lists " +
          right +
          " (" +
          identifier(b) +
          ") as the parent of " +
          left +
          " (" +
          identifier(a) +
          ") on this award.";
        date = "Award action";
        limit =
          "These are separate registrations. The award alone does not verify current ownership or control.";
        break;
      case "official_pair":
        claim =
          "The reviewed record connects " +
          left +
          " (" +
          identifier(a) +
          ") and " +
          right +
          " (" +
          identifier(b) +
          ").";
        date = "Review";
        limit = "Only the two listed identifiers are covered.";
        break;
      case "seat":
        claim = left + " appears on the membership list for " + right + ".";
        limit =
          "The community list can change. Check committee code " +
          b.id.slice(10) +
          " and member " +
          a.id.slice(7) +
          ".";
        date = "List observed";
        break;
      case "agency":
        claim = right + " lists " + left + " as the awarding agency.";
        limit = "Records with this exact agency label are grouped together.";
        date = "Award action";
        break;
      case "contract":
      case "grant":
      case "assistance":
        claim =
          "USAspending lists " + left + " as the recipient for " + right + ".";
        limit =
          "An obligation is a commitment. Check the award for payments and later changes.";
        date = "Award action";
        break;
      case "trip":
        claim =
          "A House travel report for " +
          left +
          " lists this sponsor and start date. " +
          right;
        limit =
          "The sponsor name appears as filed. The filing alone does not show influence.";
        date = "Trip start";
        break;
      case "disclosure":
        claim = "A disclosure from " + left + " reports " + right + ".";
        limit =
          "A spouse or dependent child may have made this transaction. Check the filing for ownership and amendments. See usage restrictions in About the records.";
        date = "Transaction";
        break;
      case "parent":
      case "ultimate":
        claim =
          "Unreviewed lead. The GLEIF archive lists " +
          right +
          " as the " +
          (edge.relation === "parent" ? "direct" : "ultimate") +
          " consolidating parent of " +
          left +
          ".";
        limit =
          "Consolidation does not establish current ownership or a percentage. Excluded from paths.";
        date = "Archive edition";
        break;
      case "gift":
        claim =
          left +
          " reported a direct campaign contribution associated with " +
          right +
          ".";
        limit =
          "One example from the 2026 cycle. This does not explain a vote.";
        date = "Transaction";
        break;
      case "lobbyist":
        claim = left + " appears on a lobbying report for " + right + ".";
        limit =
          "A report can cover several issues. It does not show work on every bill.";
        date = "Reporting period";
        break;
      case "mention":
        claim = "A report for " + left + " mentions " + right + ".";
        limit = "A mention does not establish support or opposition.";
        date = "Reporting period";
        break;
      case "link":
        claim = "A reviewed match connects " + left + " and " + right + ".";
        limit =
          "Check the listed PAC in the contribution report or Form 1 in the committee filings. The review date is not the start of the relationship.";
        date = "Review";
        break;
      case "sponsor":
        claim = left + " sponsored " + right + ".";
        limit = "Sponsorship does not establish how the member voted.";
        date = "Introduced";
        break;
      default:
        claim =
          left +
          " and " +
          right +
          " appear under the same accession number on " +
          relationLabel(edge) +
          ".";
        limit =
          "The index alone does not identify the parties’ roles. Check the filing for ownership or employment details.";
    }
    return { peer, b, claim, limit, date };
  }
  return {
    label,
    identifier,
    idTypes,
    relationLabel,
    describe,
    scope,
    verbs,
    request,
    offer,
    params,
    setActive,
    get id() {
      return active;
    },
  };
})();
