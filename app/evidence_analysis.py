"""Apply fact-check and competing-explanation review to local evidence."""

from app import evidence_passages

# Hypotheses to test, never statements of fact. Only text pairs reach the local reader.
QUESTIONS = {
    "documents": (
        "versions",
        "One document corrects an earlier record.",
        "The documents describe different periods or scopes.",
        "Check each document's date, subject and version before comparing the statements.",
    ),
    "award": (
        "interval",
        "The funding was a scheduled installment.",
        "The funding was an unscheduled increase.",
        "Compare the award schedule with the two obligation dates.",
    ),
    "comparison": (
        "terms",
        "The funding was already scheduled.",
        "The agency changed the original funding terms.",
        "Find the signed modification and compare it with the original award.",
    ),
    "ownership": (
        "plan",
        "This transaction was part of a trading plan.",
        "The trade was made outside a trading plan.",
        "Check the plan adoption date against the trade and read the filing footnotes.",
    ),
    "measure": (
        "position",
        "The client supported the bill.",
        "The client opposed the bill.",
        "Find a dated statement that names the client, bill and position.",
    ),
    "campaign": (
        "recipient",
        "The gift was part of routine fundraising.",
        "The gift was tied to a specific campaign event.",
        "Check the receiving committee and its fundraising calendar on the gift date.",
    ),
    "stockvote": (
        "owner",
        "The filer owned the shares.",
        "A family member owned the shares.",
        "Verify the owner on the original disclosure line and confirm the issuer on the trade date.",
    ),
}
REVISIONS = {
    "Possible related lobbying amendment",
    "Possible original lobbying report",
    "Possible SEC amendment",
    "Linked disclosure comparison",
    "Linked contribution comparison",
}


def document_packet():
    return {
        "subject": "Case documents",
        "label": "Document review",
        "rule": "documents",
        "alternative": "A correction and a change of scope can both explain different statements.",
        "why": "This review uses the files in this case. A similar phrase can describe a different event.",
        "facts": [],
        "checks": [
            {
                "id": "versions",
                "title": "Does one document correct the other?",
                "result": "File order alone cannot establish which version is authoritative.",
                "next": "Find a dated correction or a reference to the earlier record.",
                "refs": [],
            },
            {
                "id": "scope",
                "title": "Do the statements cover the same event?",
                "result": "Similar language can describe different people, periods or amounts.",
                "next": "Compare identifiers, dates and units in both originals.",
                "refs": [],
            },
        ],
        "ticker": False,
        "comparison": False,
        "origin": None,
        "coverage": {},
    }


def analyze(packet, collection, store, folder):
    key, first, second, next_step = QUESTIONS[packet["rule"]]
    parts, coverage = evidence_passages.passages(packet, collection, store)
    if packet["rule"] == "measure":
        records = {
            f["record"]["kind"]: f["record"]
            for f in packet["facts"]
            if f["role"] == "Sequence"
        }
        client = records["lda"]["company"]
        bill = records["vote"]["title"].split(" / ")[0]
        first = f"{client} supported {bill}."
        second = f"{client} opposed {bill}."
        for part in parts:
            words = evidence_passages.words
            # A verified filing is already bound to this client and bill.
            # Private attachments need both identifiers in the selected text.
            part["eligible"] = part["kind"] == "supplement" or all(
                " " + " ".join(words(value)) + " "
                in (" " + " ".join(words(part["text"])) + " ")
                for value in (client, bill)
            )
    hypotheses = [first, second]
    conflicts, sides = evidence_passages.compare(folder, parts, coverage, hypotheses)
    checks = {c["id"]: c for c in packet["checks"]}
    comparison = [
        s
        for s in (collection or {}).get("sources", [])
        if s["current"] and s["title"] in REVISIONS
    ]
    # Keep the underlying events and later copies separate, including in exports.
    title = "Check the explanation"
    focus = checks.get(key, packet["checks"][0])
    reason = focus["result"]
    refs = focus["refs"]
    priority = "question"
    if packet["rule"] == "award":
        title = "Was the funding already scheduled?"
    if packet["rule"] == "measure":
        title = "A bill mention leaves the position open"
    if packet["rule"] == "campaign":
        title = "Check who received the contribution"
    if packet["ticker"]:
        focus = checks.get("issuer", focus)
        title = "Confirm the stock issuer first"
        reason = focus["result"]
        refs = focus["refs"]
        next_step = focus["next"]
    if packet["comparison"]:
        focus = checks.get("identity", focus)
        title = "Verify the company match"
        reason = "The case compares two separate source identities."
        refs = focus["refs"]
        next_step = "Find an identifier shared by both records on the event date."
    if comparison or "revision" in checks:
        priority = "revision"
        title = "Compare the filing versions"
        reason = "A revision could explain the difference. The records alone cannot establish which values to use."
        next_step = "Check the original filing, the correction date and the fields that changed."
        if comparison:
            refs = [comparison[0]["ref"], comparison[0]["id"]]
        else:
            focus = checks["revision"]
            refs = focus["refs"]
    if (
        any(sides)
        and priority == "question"
        and not packet["ticker"]
        and not packet["comparison"]
    ):
        title = "Verify what the passage refers to"

    if conflicts:
        title = "Two passages may disagree"
        reason = "The wording differs. A later correction, another time period or a different scope could explain it."
        next_step = "Compare the two passages. Check the names, dates and scope before relying on either."
        priority = "conflict"
    if (packet.get("origin") or {}).get("change") == "missing":
        title = "This match disappeared"
        reason = "These events come from a previous briefing. The current coverage or case settings may have changed."
        next_step = "Check the saved source dates against the current case before using the earlier match."
        priority = "missing"
    if (
        any(sides)
        and priority == "question"
        and not packet["ticker"]
        and not packet["comparison"]
    ):
        reason = (
            "Different passages may support competing explanations. Read both in context."
            if all(sides)
            else "A passage may fit one explanation. Check its subject, dates and scope."
        )
    if packet["rule"] == "documents" and not conflicts:
        if coverage["reader"] == "unavailable":
            title = "Text comparison unavailable"
            reason = "The local reader could not compare these files."
            next_step = "Review the original documents manually."
        elif not coverage["pairs"]:
            title = "No comparable passages yet"
            reason = "This check needs two readable documents that describe the same subject."
            next_step = "Add another source or check the extracted text in Documents."
        else:
            title = "Check the document versions"
            reason = "No strong disagreement surfaced in the pairs checked. The documents may still differ."
    used = sorted({i for group in [*conflicts, *sides] for i in group})

    def name(i):
        return "P" + str(i + 1).zfill(2)

    def ids(group):
        return [name(i) for i in group]

    choices = [
        {"claim": claim, "matches": ids(sides[i]) if sides else []}
        for i, claim in enumerate(hypotheses)
    ]
    return {
        "title": title,
        "next": next_step,
        "reason": reason,
        "priority": priority,
        "key": focus["id"],
        "refs": refs,
        "comparisons": [ids(pair) for pair in conflicts],
        "explanations": choices,
        "passages": {name(i): parts[i] for i in used},
        "coverage": coverage,
        "scope": scope(coverage),
        "test": next_step if priority == "question" else QUESTIONS[packet["rule"]][-1],
    }


def scope(c):
    if c.get("unavailable"):
        files = "Case documents unavailable."
    elif not c["files"]:
        files = "No attached files."
    else:
        files = f"Read text from {c['read']} of {c['files']} files."
        if not c["documentsOnly"]:
            files += f" Matched {c['matched']} to this lead."
    if c["partial"]:
        files += f" Partial text in {c['partial']}."
    if c["skipped"]:
        files += f" Skipped or unreadable files · {c['skipped']}."
    if c["reader"] == "unavailable":
        files += ' Local text reader unavailable. Only record checks are shown. (Optional on-device reader: pip install -e ".[onnx]" && python scripts/install_evidence_reader.py)'
    elif c["reader"] == "no comparable text":
        files += " No comparable text for the language check."
    else:
        files += f" Passage pairs checked · {c['pairs']}. Passages tested against both explanations · {c['hypothesisPassages']}."
    if c["omitted"] or c["limitedPairs"] or c.get("skippedPassage"):
        files += " Some passages or pairs were outside this check."
    return files


def report_lines(a):
    sources = a["comparisons"][0] if a["priority"] == "conflict" else a["refs"]
    lines = [
        "",
        "WHAT TO CHECK FIRST",
        a["title"],
        a["reason"] + (" [" + ", ".join(sources) + "]" if sources else ""),
        a["next"],
        "",
        "COMPETING EXPLANATIONS FOR REVIEW",
        "Text matches are unverified. A missing match cannot rule out an explanation.",
    ]
    for h in a["explanations"]:
        lines.append(
            "Test · "
            + h["claim"]
            + " · "
            + (", ".join(h["matches"]) or "No clear text match")
        )
    for pair in a["comparisons"]:
        lines.append("Possible disagreement · " + " and ".join(pair))
    lines.extend([a["scope"], "Reader · " + a["coverage"]["reader"]])
    for key, p in a["passages"].items():
        lines.extend(
            [
                "",
                f"[{key}] {p['name']} · {p['locator']}",
                "    | " + p["text"],
                ("Field SHA-256 " if p["kind"] == "supplement" else "Source SHA-256 ")
                + p["sha256"],
                "Original excerpt SHA-256 " + p["original"],
            ]
        )
        if p["redacted"]:
            lines.append("Sensitive text masked in the excerpt.")
    return lines
