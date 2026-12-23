"""Merge source rows in the case at read time. Never infer a shared company from a name."""

import hashlib
import json
import re
from datetime import date

from app import case_leads
from app import congress_activity as law
from app.activity_labels import disclosure_labels, source_identity
from app.history_amount import dollars
from graph import explorer

GROUPS = {
    "ptr": ("ptr",),
    "contribution": ("contribution",),
    "lda": ("lda",),
    "award": ("action", "sub"),
    "insider": ("trade", "holding"),
}
PAGE = 40


def receipt(row, ids, links):
    r = json.loads(row["raw"])
    kind = row["kind"]
    uid = row["a"]
    details = []

    def add(*items):
        details.extend(
            [
                [key, str(value)]
                for key, value in items
                if value is not None and value != ""
            ]
        )

    if kind == "ptr":
        (
            _,
            cik,
            day,
            filed,
            trade,
            filing,
            line,
            chamber,
            bio,
            person,
            owner,
            action,
            amount,
            ticker,
            asset,
            url,
            digest,
            amendment,
            seen,
            ticker_hash,
            locator,
            proposal,
            printed,
            wording,
            doc,
            retrieved,
            _old,
            _corrected,
        ) = r
        holder, verb = disclosure_labels(owner, action)
        title = f"{person} \u00b7 {holder} \u00b7 {verb} \u00b7 {ticker}"
        source = "Congressional disclosure"
        role = "Ticker lead"
        limit = "The member filed this report. The owner is shown as reported. A matching ticker in the SEC list does not confirm the issuer on the trade date. Use only as context."
        add(
            ("Chamber", chamber),
            ("Filer", person),
            ("Bioguide ID", bio),
            ("Owner", holder),
            ("Reported asset", asset),
            ("Transaction", wording),
            ("Amount range", amount),
            ("Trade date", printed or day),
            ("Filed", filed),
            ("Report type", amendment),
            ("Document", doc),
            ("Line", line),
            ("Filing", filing),
            ("Transaction key", trade),
            ("Report retrieved", retrieved),
            ("Document SHA-256", digest),
            ("Ticker", ticker),
            ("Proposed issuer CIK", cik),
            ("Issuer proposal", proposal),
            ("SEC list observed", seen),
            ("Ticker entry", locator),
            ("Ticker list SHA-256", ticker_hash),
        )
        label = "Trade"
    else:
        (
            _,
            pac,
            day,
            value,
            cycle,
            subid,
            name,
            receiver,
            committee,
            candidate,
            bio,
            person,
            basis,
            image,
            tx,
            file,
            amend,
            report,
            checked,
            _category,
        ) = r
        title = (
            (name or pac) + " to " + (committee or receiver or "Committee unspecified")
        )
        if person:
            title += " \u00b7 " + person
        source = "Political contribution"
        role = "Linked PAC"
        limit = "The committee reported this contribution. It is separate from company spending and personal income. A member match identifies a campaign connection."
        amount = dollars(value)
        url = (
            f"https://docquery.fec.gov/cgi-bin/fecimg/?{image}"
            if image and str(image).isdigit()
            else ""
        )
        add(
            ("Giving committee", pac),
            ("Recipient committee", receiver),
            ("Candidate ID", candidate),
            ("Member match", person),
            ("Bioguide ID", bio),
            ("Match basis", basis),
            ("Contribution date", day),
            ("Cycle", cycle),
            ("Filing", file),
            ("Report type", report),
            ("Amendment", amend),
            ("Transaction ID", tx),
            ("Row", subid),
            ("Image", image),
            ("FEC build", checked),
        )
        for client, stamp, evidence in links.get(uid, []):
            add(
                ("Reviewed lobbying client", client),
                ("Link date", stamp),
                ("Association evidence", evidence),
            )
        label = "Contribution"
    if not row["stamp"]:
        limit = "Check the date against the original before using it. " + limit
    try:
        url = explorer._source(url) if url else ""
    except ValueError:
        url = ""
    # Changing which client IDs are displayed must not duplicate a PAC row.
    # Retrieval and build clocks are evidence, not new transactions.
    identity = source_identity(r)
    digest = hashlib.sha256(
        json.dumps([kind, identity, row["stamp"]]).encode()
    ).hexdigest()
    return {
        "id": row["rowid"],
        "key": digest,
        "kind": kind,
        "source": source,
        "date": row["stamp"],
        "dateLabel": label,
        "title": title,
        "role": role,
        "company": ids[uid],
        "identifiers": [uid],
        "amount": amount or "",
        "detail": details,
        "limit": limit,
        "url": url,
        "amendment": bool(row["amend"]),
        "superseded": bool(row["superseded"]),
        "member": bio or "",
        "memberName": person or "",
        "contextOnly": kind == "ptr",
    }


def query(
    db,
    ledger,
    cid,
    graph,
    ids,
    body,
    pin,
    describe,
    history,
    approved,
    screening=None,
    *,
    index_dir=None,
):
    index_dir = index_dir or graph.parent
    path = index_dir / "activity.sqlite"
    if not path.is_file():
        raise ValueError(
            "Combined timeline unavailable. Use Company history for the original records."
        )
    db.execute("ATTACH DATABASE ? AS activity", (path.resolve().as_uri() + "?mode=ro",))
    activity = db.execute("SELECT data FROM activity.meta").fetchone()[0]
    meta = json.loads(activity)
    saved = db.execute("SELECT data FROM main.meta").fetchone()[0]
    if (
        meta["snapshot"] != history["snapshot"]
        or meta["history"] != hashlib.sha256(saved.encode()).hexdigest()
    ):
        raise ValueError("Open the activity index for this company history.")
    member = body.get("member", "")
    if not isinstance(member, str) or (
        member and not re.fullmatch("[A-Za-z][0-9]{6}", member)
    ):
        raise ValueError("Invalid member.")
    congress = law.Congress(db, index_dir / "congress.sqlite", activity, ids, body)
    groups = GROUPS | law.GROUPS if congress.checked else GROUPS
    links = {}
    with explorer._open(graph) as src:
        for uid in ids:
            if uid.startswith("pac:"):
                links[uid] = [
                    tuple(r)
                    for r in src.execute(
                        "SELECT a,stamp,url FROM edge WHERE b=? AND rel='link' ORDER BY a",
                        (uid,),
                    )
                    if r[0] in ids
                ]

    def render(ref, route=None):
        if ref < -law.BASE:
            return annotate(congress.receipt(ref, ids, route))
        sql = (
            "SELECT -rowid AS rowid,* FROM activity.event"
            if ref < 0
            else "SELECT rowid,* FROM main.event"
        )
        row = db.execute(sql + " WHERE rowid=?", (abs(ref),)).fetchone()
        if (
            not row
            or not ({row["a"], row["b"]} & ids.keys())
            or not any(row["kind"] in kinds for kinds in GROUPS.values())
        ):
            raise ValueError("Record outside this case.")
        item = (
            receipt(row, ids, links)
            if row["rowid"] < 0
            else describe(row, ids, history)
        )
        if row["kind"] == "contribution" and links.get(row["a"]):
            item["clientNames"] = [ids[uid] for uid, _, _ in links[row["a"]]]
        return annotate(item)

    def annotate(item):
        comparison = " / ".join(
            dict.fromkeys(
                approved[uid] for uid in item["identifiers"] if uid in approved
            )
        )
        if comparison:
            item["comparison"] = comparison
            item["detail"].append(["Your approved comparison", comparison])
            item["limit"] += (
                " Included through your local comparison. It does not establish shared identity."
            )
        return item

    if screening is not None:
        return case_leads.screen(
            db,
            ledger,
            cid,
            graph,
            ids,
            congress,
            links,
            render,
            history,
            meta,
            screening,
            approved,
        )

    if pin:
        key = body.get("row")
        if type(key) != int or not 0 < abs(key) < 2**63:
            raise ValueError("Choose a timeline record.")
        result = render(key)
        if result["key"] != body.get("key"):
            raise ValueError("Record changed. Reload before pinning.")
        return result

    selected = body.get("groups", list(groups))
    if (
        not isinstance(selected, list)
        or not selected
        or not all(isinstance(g, str) and g in (GROUPS | law.GROUPS) for g in selected)
    ):
        raise ValueError("Select a source.")
    offset = body.get("offset", 0)
    if type(offset) != int or not 0 <= offset <= 2**31:
        raise ValueError("Invalid page.")
    marks = ",".join("?" for _ in ids)
    params = [history["checked"][:10], *list(ids) * 3]
    union = f"""SELECT rowid AS ref,kind,CASE WHEN stamp>? THEN '' ELSE stamp END AS stamp,raw FROM main.event
         WHERE (a IN ({marks}) OR (b<>'' AND b IN ({marks}))) AND kind IN ('trade','holding','lda','action','sub')
         UNION ALL SELECT -rowid AS ref,kind,stamp,raw FROM activity.event WHERE a IN ({marks})"""
    if congress.checked:
        union += f""" UNION ALL SELECT -{law.BASE}-e.id AS ref,kind,stamp,raw FROM scoped
            CROSS JOIN law.event e ON e.id=scoped.id"""
    clauses = ["1=1"]
    if congress.focus:
        clauses.append(f"(ref < -{law.BASE} OR ref IN (SELECT id FROM reports))")
    for field, op in [("from", ">="), ("to", "<=")]:
        if value := body.get(field):
            if (
                not isinstance(value, str)
                or date.fromisoformat(value).isoformat() != value
            ):
                raise ValueError("Invalid date.")
            clauses.append("stamp<>'' AND stamp" + op + "?")
            params.append(value)
    if body.get("from") and body.get("to") and body["from"] > body["to"]:
        raise ValueError("Check the date range.")
    if body.get("leads", True) is not True:
        clauses.append("kind<>'ptr'")
    if body.get("undated") is True:
        clauses.append("stamp=''")
    if member:
        clauses.append(
            f"(ref < -{law.BASE} OR CASE kind WHEN 'ptr' THEN json_extract(raw,'$[8]') WHEN 'contribution' THEN json_extract(raw,'$[10]') END=?)"
        )
        params.append(member)
    term = body.get("query", "")
    if not isinstance(term, str) or len(term) > 120:
        raise ValueError("Invalid search.")
    if term.strip():
        clauses.append("instr(lower(raw),lower(?))>0")
        params.append(term.strip())
    source = f" FROM ({union}) WHERE " + " AND ".join(clauses)
    by_kind = dict(
        db.execute("SELECT kind,count(*)" + source + " GROUP BY kind", params)
    )
    counts = {g: sum(by_kind.get(k, 0) for k in kinds) for g, kinds in groups.items()}
    kinds = [k for g in groups if g in selected for k in groups[g]]
    total = sum(by_kind.get(k, 0) for k in kinds)
    source += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
    order = "ASC" if body.get("oldest") is True else "DESC"
    refs = db.execute(
        "SELECT ref,stamp"
        + source
        + f" ORDER BY stamp='',stamp {order},ref LIMIT ? OFFSET ?",
        [*params, *kinds, PAGE, offset],
    )
    pins = dict(
        ledger.execute(
            "SELECT token,id FROM entry WHERE case_id=? AND kind='history'", (cid,)
        )
    )
    records = []
    for ref, stamp in refs:
        item = render(ref)
        if ref in congress.filings:
            item["measures"] = congress.filings[ref]
        item["activityDate"] = stamp
        item["pin"] = pins.get(item["key"])
        records.append(item)
    return {
        "records": records,
        "congressChecked": congress.checked,
        "bills": sorted(congress.bills),
        "tickerMembers": [bio for bio, path in congress.people.items() if path.lead],
        "members": {bio: path.name for bio, path in congress.people.items()},
        "counts": counts,
        "offset": offset,
        "pageSize": PAGE,
        "total": total,
        "scope": ids,
        "approved": approved,
        "checked": meta["checked"],
        "baseChecked": history["checked"],
        "archives": sorted(history["archives"]),
        "quarters": sorted(history.get("insiders", {})),
    }
