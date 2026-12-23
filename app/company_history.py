"""Read only the local history edition. No remote lookups or name-based joins."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import quote

from app import company_activity
from app.case_dates import period
from app.history_amount import dollars
from app.insider_receipt import receipt
from graph import company_reviews, explorer
from investigations.bill_graph import _form

TYPES = {
    "sec": "SEC filings",
    "trade": "SEC transactions",
    "holding": "SEC holdings",
    "lda": "Lobbying",
    "action": "Federal actions",
    "summary": "Award summaries",
    "sub": "Subawards",
    "gleif": "Consolidation leads",
    "fec": "PAC transactions",
    "expense": "PAC expenses",
}
PAGE = 40


def scope(db, cid, graph, company, linked, approved=None):
    saved = [
        json.loads(row[0])["center"]
        for row in db.execute(
            "SELECT content FROM entry WHERE case_id=? AND kind='company' ORDER BY added DESC",
            (cid,),
        )
    ]
    ids = {c["id"]: c["label"] for c in saved if not company or company == c["id"]}
    if not ids:
        raise ValueError("Save a company in this case first.")
    if approved is not None:
        for uid in list(ids):
            for link in company_reviews.respond(
                graph.parent, {"action": "related", "id": uid}
            )["matches"]:
                if link["peer"] not in ids:
                    approved[link["peer"]] = uid + " and " + link["peer"]
                    ids[link["peer"]] = link["label"]

    def inherit(parent, child):
        if approved is not None and parent in approved:
            approved.setdefault(child, approved[parent])

    with explorer._open(graph) as src:
        if linked:
            todo = list(ids)
            while todo:
                uid = todo.pop()
                for row in src.execute(
                    "SELECT other,rel,label FROM directions JOIN node ON other=node.id WHERE root=?",
                    (uid,),
                ):
                    if row["rel"] in explorer.COMPANY_LINKS and row["other"] not in ids:
                        ids[row["other"]] = row["label"]
                        inherit(uid, row["other"])
                        todo.append(row["other"])
            # The PAC association is a reporting link, never a shared company identity.
            for uid in list(ids):
                if uid.startswith("lobbying:"):
                    for peer, label in src.execute(
                        "SELECT other,label FROM directions JOIN node ON other=node.id WHERE root=? AND rel='link'",
                        (uid,),
                    ):
                        ids[peer] = label
                        inherit(uid, peer)
    for uid in list(ids):
        if uid.startswith("sam:"):
            ids.setdefault("recipient:" + uid[4:], ids[uid])
            inherit(uid, "recipient:" + uid[4:])
    if approved:
        for key in scope(db, cid, graph, company, linked):
            approved.pop(key, None)
    return ids


def source_url(value):
    try:
        return explorer._source(value) if value else ""
    except ValueError:
        return ""


def describe(row, ids, meta):
    r = json.loads(row["raw"])
    kind = row["kind"]
    direct = row["a"] in ids
    matches = [i for i in (row["a"], row["b"]) if i in ids]
    label = ids[matches[0]]
    url = amount = ""
    data = []

    def add(*pairs):
        data.extend([[name, str(v)] for name, v in pairs if v is not None and v != ""])

    extra = {}
    if kind in ("trade", "holding"):
        role = "Issuer"
        title, when, limit, url, extra = receipt(r, meta, add)
        extra["series"] = row["label"]
        if not row["stamp"]:
            title = "Check date \u00b7 " + title
            limit = (
                "The date is missing, before 1900 or later than the filing. Check the original. "
                + limit
            )
    elif kind == "sec":
        _, cik, _date, form, accession, indexed, locator, digest, listings = r
        title = "Form " + form + " filed"
        when = "Filed"
        role = "Listed filer"
        limit = "The filing index lists this identifier. Read the filing for the party's role, holdings and transaction dates."
        if re.fullmatch(r"\d{10}-\d\d-\d{6}", accession) and str(cik).isdigit():
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}.txt"
        add(
            ("Accession", accession),
            ("Listed", indexed),
            ("Listings", listings),
            ("Index entry", locator),
            ("Index SHA-256", digest),
        )
    elif kind == "lda":
        (
            _,
            client,
            registrant,
            posted,
            uid,
            code,
            name,
            year,
            quarter,
            income,
            expenses,
            digest,
            capture,
            page,
            ordinal,
        ) = r
        title = (
            (name or code or "Lobbying filing")
            + " · "
            + str(year)
            + " "
            + str(quarter or "").replace("_", " ")
        )
        when = "Posted"
        role = "Client" if direct else "Registrant"
        limit = "Reported figures can be revised. A filing by a hired firm is separate from its client's own transactions."
        url = _form(uid, "filing")
        add(
            ("Filing", uid),
            ("Client ID", client),
            ("Registrant", registrant),
            ("Type", code),
            ("Posted", posted),
            ("Income reported", dollars(income)),
            ("Expenses reported", dollars(expenses)),
            ("Capture", capture),
            ("Page and record", f"{page} / {ordinal}"),
            ("Record SHA-256", digest),
        )
    elif kind == "gleif":
        (
            _,
            child,
            parent,
            rel,
            status,
            registration,
            updated,
            _periods,
            edition,
            line,
            url,
            digest,
        ) = r
        when = row["label"]
        level = "Direct" if rel == "IS_DIRECTLY_CONSOLIDATED_BY" else "Ultimate"
        title = (
            level
            + " consolidation · "
            + ("parent " + parent if direct else "child " + child)
        )
        role = "Child" if direct else "Consolidating parent"
        limit = "Unreviewed lead. Accounting consolidation does not establish beneficial ownership, a percentage or a sale. A registration update need not change the relationship."
        add(
            ("Child LEI", child),
            ("Parent LEI", parent),
            ("Relationship status", status),
            ("Registration status", registration),
            ("Registration updated", updated),
            ("Archive row", line),
            ("Edition", edition),
            ("Record SHA-256", digest),
        )
    elif kind == "action":
        (
            _,
            uei,
            parent,
            member,
            line,
            transaction,
            award,
            _stamp,
            obligation,
            mod,
            agency,
            url,
            modified,
            initial,
            number,
            action,
        ) = r
        file = member.rsplit("_", 1)[0] + ".zip"
        title = (
            (
                action
                or (
                    "Contract action"
                    if "_Contracts_" in member
                    else "Assistance action"
                )
            )
            + " · "
            + (number or award)
        )
        when = "Award action"
        role = "Recipient" if direct else "Parent listed on award"
        limit = "An obligation is a commitment. A negative amount reduces it. A listed parent is separate from the recipient."
        amount = dollars(obligation)
        add(
            ("Agency", agency),
            ("Modification number", mod),
            ("Recipient UEI", uei),
            ("Reported parent UEI", parent),
            ("Action key", transaction),
            ("Award key", award),
            ("Initial report", initial),
            ("Last modified", modified),
            ("Archive member", member),
            ("CSV line", line),
            ("Archive SHA-256", meta["archives"][file]),
        )
    elif kind == "summary":
        (
            _,
            uei,
            parent,
            _stamp,
            obligation,
            award,
            number,
            category,
            agency,
            year,
            transactions,
            url,
            digest,
        ) = r
        title = f"FY{year} {category} summary · {number or award}"
        amount = dollars(obligation)
        role = "Recipient" if direct else "Parent listed on award"
        when = "Award record date"
        limit = "Award-level record. The fiscal-year amount can cover several actions. Do not add it to transaction amounts."
        add(
            ("Transactions reported", transactions),
            ("Agency", agency),
            ("Award key", award),
            ("Recipient UEI", uei),
            ("Reported parent UEI", parent),
            ("Archive SHA-256", digest),
        )
    elif kind == "sub":
        (
            _,
            prime,
            sub,
            _stamp,
            value,
            report,
            number,
            award,
            aid,
            subtype,
            changed,
            _fy,
            category,
            locator,
            digest,
            agency,
        ) = r
        role = "Prime recipient" if direct else "Subrecipient"
        title = (subtype or "Subaward") + " · " + (number or report)
        amount = dollars(value)
        when = "Subaward action"
        limit = "Prime-reported amount. Missing and repeated reports are possible. The link opens the prime award."
        if award:
            url = "https://www.usaspending.gov/award/" + quote(award, safe="")
        add(
            ("SAM report", report),
            ("Prime award", aid),
            ("Agency", agency),
            ("Prime UEI", prime),
            ("Subrecipient UEI", sub),
            ("Updated", changed),
            ("Source row", locator),
            ("File SHA-256", digest),
        )
    else:
        (
            _,
            pac,
            _stamp,
            category,
            value,
            cycle,
            subid,
            transaction,
            amend,
            report,
            image,
            other,
            file,
            *tail,
        ) = r
        when = "Transaction"
        title = (
            ("Reported expense" if kind == "expense" else "Committee transaction")
            + " · "
            + (category or report or "Unclassified").replace("_", " ")
        )
        role = "Linked PAC"
        amount = dollars(value)
        limit = "This is a committee record. An accepted PAC association does not make it a company payment. Amendments and memos may repeat amounts."
        if image and str(image).isdigit():
            url = f"https://docquery.fec.gov/cgi-bin/fecimg/?{image}"
        add(
            ("FEC committee", pac),
            ("Cycle", cycle),
            ("Filing", file),
            ("Report type", report),
            ("Row", subid),
            ("Transaction ID", transaction),
            ("Amendment indicator", amend),
            ("Image", image),
        )
        if kind == "expense":
            add(
                ("Back reference", other),
                ("Memo code", tail[0]),
                ("Locator", tail[1]),
                ("SHA-256", tail[2]),
            )
        else:
            add(
                ("Recipient committee", other),
                ("Superseded by", tail[1]),
                ("Memo", tail[2]),
            )
    if row["stamp"] > meta["checked"][:10]:
        title = "Dated after export · " + title
        limit = (
            "This date falls after the local export. Check the original before treating this as a completed event. "
            + limit
        )
    digest = hashlib.sha256(
        json.dumps(
            [r, row["label"], row["stamp"], row["superseded"], data], ensure_ascii=True
        ).encode()
    ).hexdigest()
    return {
        **extra,
        "id": row["rowid"],
        "key": digest,
        "kind": kind,
        "source": TYPES[kind],
        "date": row["stamp"],
        "dateLabel": when,
        "title": title,
        "role": role,
        "company": label,
        "identifiers": matches,
        "amount": amount,
        "detail": data,
        "limit": limit,
        "url": source_url(url),
        "amendment": bool(row["amend"]),
        "ownership": bool(row["ownership"]),
        "superseded": bool(row["superseded"] or (kind == "fec" and r[13])),
    }


def query(ledger, cid, graph, snapshot, body, pin=False, screening=None):
    from app.case_brief import active as edition_folder

    path = edition_folder(ledger, graph, snapshot) / "history.sqlite"
    if not path.is_file():
        raise ValueError(
            "Company history is unavailable in this workspace. The case timeline still works."
        )
    active = body.get("activity") is True
    approved = {} if active and body.get("approved") is True else None
    ids = scope(
        ledger,
        cid,
        graph,
        body.get("company", ""),
        body.get("linked", True) is True,
        approved,
    )
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        meta = json.loads(db.execute("SELECT data FROM meta").fetchone()[0])
        if meta["snapshot"] != snapshot:
            raise ValueError(
                "History belongs to another graph. Open the original workspace."
            )
        if active:
            return company_activity.query(
                db,
                ledger,
                cid,
                graph,
                ids,
                body,
                pin,
                describe,
                meta,
                approved or {},
                screening,
                index_dir=path.parent,
            )
        if pin:
            if type(body.get("row")) != int or not 0 < body["row"] < 2**63:
                raise ValueError("Select a history record.")
            record = db.execute(
                "SELECT rowid,* FROM event WHERE rowid=?", (body["row"],)
            ).fetchone()
            if not record or not ({record["a"], record["b"]} & ids.keys()):
                raise ValueError("Record outside this case.")
            item = describe(record, ids, meta)
            if item["key"] != body.get("key"):
                raise ValueError("History changed. Refresh before pinning.")
            return item
        marks = ",".join("?" for _ in ids)
        clauses = [f"(a IN ({marks}) OR (b<>'' AND b IN ({marks})))"]
        args = list(ids) * 2
        offset = body.get("offset", 0)
        if type(offset) != int or offset < 0 or offset > 2**31:
            raise ValueError("Invalid page.")
        kind = body.get("source", "")
        if not isinstance(kind, str) or kind not in (*TYPES, ""):
            raise ValueError("Invalid source.")
        if kind in TYPES:
            clauses.append("kind=?")
            args.append(kind)
        elif kind:
            raise ValueError("Unknown source.")
        track = body.get("series", "")
        if track:
            if not isinstance(track, str) or not re.fullmatch("[a-f0-9]{64}", track):
                raise ValueError("Invalid holding.")
            clauses.append("kind IN ('trade','holding') AND label=?")
            args.append(track)
        mode = body.get("mode", "")
        if mode == "amended":
            clauses.append("amend=1")
        elif mode in ("buys", "sales"):
            clauses.append("kind='trade' AND json_extract(raw,'$[17]')=?")
            args.append("P" if mode == "buys" else "S")
        elif mode in ("ordinary", "derivatives"):
            clauses.append(
                "kind IN ('trade','holding') AND json_extract(raw,'$[9]') IN (?,?)"
            )
            prefix = "NONDERIV" if mode == "ordinary" else "DERIV"
            args.extend((prefix + "_TRANS", prefix + "_HOLDING"))
        elif mode == "positions":
            clauses.append("kind IN ('trade','holding')")
        elif mode == "ownership":
            clauses.append("ownership=1")
        elif mode == "actions":
            clauses.append("kind IN ('action','sub','expense','fec','trade')")
        elif mode:
            raise ValueError("Unknown filter.")
        if body.get("from") and body.get("to") and str(body["from"]) > str(body["to"]):
            raise ValueError("Check the date range.")
        for key, op in [("from", ">="), ("to", "<=")]:
            if stamp := body.get(key):
                if period(stamp)["precision"] != "day":
                    raise ValueError("Invalid date.")
                clauses.append("stamp<>'' AND stamp" + op + "?")
                args.append(stamp)
        q = body.get("query", "")
        if not isinstance(q, str) or len(q) > 120:
            raise ValueError("Invalid search.")
        if q.strip():
            clauses.append("instr(lower(raw),lower(?))>0")
            args.append(q.strip())
        where = " WHERE " + " AND ".join(clauses)
        total = db.execute("SELECT count(*) FROM event" + where, args).fetchone()[0]
        order = "ASC" if body.get("oldest") is True else "DESC"
        rows = db.execute(
            "SELECT rowid,* FROM event"
            + where
            + f" ORDER BY stamp='',stamp {order},rowid LIMIT ? OFFSET ?",
            [*args, PAGE, offset],
        )
        pins = dict(
            ledger.execute(
                "SELECT token,id FROM entry WHERE case_id=? AND kind='history'", (cid,)
            )
        )
        records = [describe(row, ids, meta) for row in rows]
        for r in records:
            r["pin"] = pins.get(r["key"])
        return {
            "records": records,
            "offset": offset,
            "total": total,
            "pageSize": PAGE,
            "scope": ids,
            "checked": meta["checked"],
            "archives": sorted(meta["archives"]),
            "quarters": sorted(meta.get("insiders", {})),
        }
