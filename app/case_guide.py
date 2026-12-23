"""Structured challenges for case leads. Only source rows can supply report facts."""

from datetime import date, timedelta

from app.case_sequences import rows
from app.lead_priority import source


def recurrence(db, match, render):
    """Look before the first event, preserving the exact source key and role."""
    by_kind = {e.row[0]: e for e in match.events}
    kind = {
        "campaign": "contribution",
        "measure": "lda",
        "award": "action",
        "ownership": "ptr",
        "comparison": "action",
        "stockvote": "ptr",
    }[match.rule]
    anchor = by_kind[kind]
    uid, _, _ = source(anchor)
    r = anchor.row
    first = date.fromisoformat(match.events[0].day)
    start = (first - timedelta(days=365)).isoformat()
    end = (first - timedelta(days=1)).isoformat()
    scopes = {
        "contribution": "positive gifts from the same PAC to the same receiving committee",
        "lda": "distinct filings by this client naming the same bill",
        "ptr": "eligible disclosures by this filer for the same proposed issuer",
        "action": "positive actions for the same recipient, award key and archive family",
    }

    def same(row):
        if kind == "action":
            return (
                r[6]
                and row[6] == r[6]
                and ("_Contracts_" in row[3]) == ("_Contracts_" in r[3])
            )
        if kind == "contribution":
            return r[7] and row[7] == r[7]
        if kind == "ptr":
            return r[8] and row[8] == r[8]
        return db.execute(
            """SELECT 1 FROM law.mention WHERE uid=? AND filing=? AND digest=? AND bill=?""",
            (uid, row[4], row[11], match.route.bill),
        ).fetchone()

    result = {"scope": scopes[kind], "from": start, "to": end, "id": uid, "count": None}
    if (
        (kind == "contribution" and not r[7])
        or (kind == "action" and not r[6])
        or (kind == "ptr" and not r[8])
    ):
        return result
    seen = {source(e)[1] for e in match.events if e.row[0] == kind}
    hits = []
    for event in rows(db, uid, kind, end):
        if event.day < start or not same(event.row):
            continue
        key = source(event)[1]
        if not key or key in seen or (isinstance(key, tuple) and not all(key)):
            continue
        seen.add(key)
        hits.append(event)
    result["count"] = len(hits)
    if hits:
        result["example"] = render(hits[-1].ref)
    return result


def prepare(lead, coverage, prior=None, origin=None, previous=None):
    """Assign numbered local evidence IDs to the existing private receipts."""
    facts = []

    def add(record, role):
        code = f"E{len(facts) + 1:02}"
        facts.append({"id": code, "record": record, "role": role})
        return code

    refs = [add(record, "Sequence") for record in lead["records"]]
    kinds = {
        r["kind"]: (ref, r, dict(r["detail"]))
        for ref, r in zip(refs, lead["records"], strict=True)
    }
    checks = []

    def check(code, title, result, gap, sources):
        checks.append(
            {"id": code, "title": title, "result": result, "next": gap, "refs": sources}
        )

    why = lead["why"]
    if lead["rule"] == "stockvote":
        why = why.replace(
            "A member reported a stock transaction before voting",
            "The reported transaction date precedes the member's vote",
        )
    if previous:
        old = [add(r, "Earlier version") for r in previous["records"]]
        check(
            "revision",
            "Could a correction explain the change?",
            "The saved comparisons contain different versions of the same sequence.",
            "Compare the earlier and later source fields. Check the correction notice before using the newer value.",
            old + refs,
        )
    if "ptr" in kinds:
        ref, ptr, d = kinds["ptr"]
        owner = d.get("Owner") or "Unspecified"
        filed = d.get("Filed") or "unknown"
        end = lead["records"][-1]["date"]
        timing = "The filing date cannot be compared."
        try:
            filed_day = date.fromisoformat(filed[:10]).isoformat()
            if filed_day < ptr["date"]:
                timing = "The filing date appears to precede the transaction. Resolve this discrepancy first."
            elif filed_day == end:
                timing = "The filing and the last event share a date. Their order within that day is unknown."
            elif filed_day > end:
                timing = "The filing came after the last event. The transaction date alone cannot show prior public disclosure."
            else:
                timing = "The filing date precedes the last event. This does not show when anyone read it."
        except ValueError:
            pass
        check(
            "timing",
            "Was the trade disclosed before the later event?",
            f"The trade is dated {ptr['date']}. The filing date is {filed}. " + timing,
            "Compare the original filing timestamp with the time of the later event.",
            [ref, refs[-1]],
        )
        check(
            "owner",
            "Was the filer also the owner?",
            f"The reported owner is {owner}. "
            + (
                "The record identifies a spouse as owner."
                if owner.lower() == "spouse"
                else "The filer and owner can differ."
            ),
            "Check the owner field and the original line for joint, family or managed holdings.",
            [ref],
        )
        check(
            "issuer",
            "Could the ticker identify a different issuer?",
            f"Ticker {d.get('Ticker') or 'unknown'} is a proposal. The SEC list observation is dated {d.get('SEC list observed') or 'unknown'}.",
            "Find an issuer identifier valid on the trade date. Check ticker changes and the reported asset description.",
            [ref],
        )
    if "trade" in kinds:
        ref, _, d = kinds["trade"]
        check(
            "plan",
            "Could the insider trade have been scheduled?",
            f"The SEC row reports transaction code {d.get('Transaction code') or 'unknown'} and form {d.get('Form') or 'unknown'}. The row alone cannot settle this question.",
            "Read the filing footnotes, trading plan disclosure and any amendments. Compare transaction dates separately from filing dates.",
            [ref],
        )
    if "action" in kinds:
        ref, _, d = kinds["action"]
        number = d.get("Modification number")
        actions = [
            f
            for f in facts
            if f["role"] == "Sequence" and f["record"]["kind"] == "action"
        ]
        if len(actions) == 2:
            left, right = (f["record"] for f in actions)
            amounts = "The two amounts are unavailable for comparison."
            if left.get("amount") and right.get("amount"):
                amounts = "The two reported obligations are " + (
                    "equal." if left["amount"] == right["amount"] else "different."
                )
            days = (
                date.fromisoformat(right["date"]) - date.fromisoformat(left["date"])
            ).days
            check(
                "interval",
                "Could this be a scheduled installment?",
                f"The actions are {days} days apart. "
                + amounts
                + " A single interval cannot establish a schedule.",
                "Compare the dates and amounts with the award schedule and preceding actions.",
                refs,
            )
        check(
            "terms",
            "Could this be routine contract or grant funding?",
            f"The action lists modification {number or 'unknown'}. The obligation describes committed funds. It cannot establish the payment date or the reason for funding.",
            "Find the original award terms, option dates, payment schedule and modification text. Compare them with the action date.",
            [
                fact["id"]
                for fact in facts
                if fact["role"] == "Sequence" and fact["record"]["kind"] == "action"
            ],
        )
    if "contribution" in kinds:
        ref, record, d = kinds["contribution"]
        link = dict(kinds["vote"][1]["detail"]).get("Association date")
        timing = "The association date is unavailable."
        if link:
            timing = f"The association is dated {link}."
            if str(link)[:10] > record["date"]:
                timing += (
                    " It postdates the gift. Check the relationship on the gift date."
                )
        check(
            "recipient",
            "Was this ordinary committee fundraising?",
            f"The receiving committee is {d.get('Recipient committee') or 'unknown'}. The gift went to a committee. {timing}",
            "Check the original FEC image, amendments and contemporaneous committee affiliation. Compare the fundraising calendar.",
            [ref, kinds["vote"][0]],
        )
    if "lda" in kinds:
        ref, record, _ = kinds["lda"]
        check(
            "position",
            "Could the filing date reflect routine reporting?",
            f"The report was posted on {record['date']}. A bill reference gives neither the date of a contact nor the client's position.",
            "Read the issue text and reporting period. Seek a dated statement or contact record before attributing a position.",
            [ref],
        )
    if "meeting" in kinds:
        ref, _, d = kinds["meeting"]
        check(
            "attendance",
            "Did the scheduled meeting take place?",
            f"The calendar status is {d.get('Status') or 'unknown'}. The calendar cannot confirm attendance.",
            "Locate minutes, a transcript or a witness list for the same committee and event.",
            [ref],
        )
    if "vote" in kinds:
        ref, record, _ = kinds["vote"]
        check(
            "motion",
            "What was actually decided?",
            "The roll call lists "
            + record["title"]
            + ". "
            + (record.get("summary") or ""),
            "Check the exact roll call and bill version. Distinguish an amendment or procedural vote from final passage.",
            [ref],
        )
    if lead["comparison"]:
        check(
            "identity",
            "Are the records for the same legal entity?",
            "This path includes an approved local comparison. The source identities remain separate.",
            "Check a common verified identifier and the dates it applied to both entities.",
            refs,
        )
    if prior is not None:
        prior = dict(prior)
        example = prior.pop("example", None)
        same = [*refs]
        if example:
            same.append(add(example, "Earlier example"))
        n = prior["count"]
        result = (
            "The comparison lacks a required identifier."
            if n is None
            else f"Found {n} earlier matches for {prior['scope']} from {prior['from']} through {prior['to']}. "
            + (
                "The latest example is included. A repeat can be routine."
                if n
                else "No match in the available records does not establish a first occurrence."
            )
        )
        check(
            "repeat",
            "Has this activity happened before?",
            result,
            "Check periods with missing coverage and compare the purpose of earlier events. The count covers eligible local records only.",
            same,
        )
    else:
        check(
            "repeat",
            "Could this be recurring activity?",
            "This saved briefing preserves its history comparison. A separate search for earlier examples was not run against this historical edition.",
            "Open the current lead to search the prior year. Compare the scope and dates before combining editions.",
            refs,
        )
    if not lead["priority"]["enough"]:
        check(
            "history",
            "Is the historical comparison complete?",
            "Fewer than two previous quarters have eligible records.",
            "Obtain earlier records for this identifier. Missing periods cannot be treated as zero activity.",
            refs,
        )
    unlinked = [f["id"] for f in facts if not f["record"].get("url")]
    if unlinked:
        check(
            "original",
            "Which originals still need a source lookup?",
            "These receipts have no direct source link.",
            "Use the source IDs, archive member or filing numbers in the evidence list to obtain the originals.",
            unlinked,
        )
    return {
        "subject": lead["subject"],
        "label": lead["label"],
        "rule": lead["rule"],
        "why": why,
        "alternative": lead["alternative"],
        "priority": lead["priority"],
        "facts": facts,
        "checks": checks,
        "ticker": lead["ticker"],
        "comparison": lead["comparison"],
        "coverage": coverage,
        "origin": origin,
        "prior": prior,
        "token": lead["token"],
    }
