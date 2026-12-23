"""Local case watch baselines. Only store scoped identifiers and receipt tokens."""

import uuid
from collections import defaultdict
from datetime import UTC, datetime

from app import case_board
from graph.company_reviews import StaleDecision
from research.persistent import added_receipts

SCHEMA = """
CREATE TABLE IF NOT EXISTS lead_watch(
 id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES cases(id),target TEXT NOT NULL,
 label TEXT NOT NULL,window INTEGER NOT NULL,ticker INTEGER NOT NULL,approved INTEGER NOT NULL,
 started TEXT NOT NULL,checked TEXT NOT NULL,
 UNIQUE(case_id,target,window,ticker,approved));
CREATE TABLE IF NOT EXISTS watch_receipt(
 watch_id TEXT NOT NULL REFERENCES lead_watch(id),token TEXT NOT NULL,
 first_seen TEXT NOT NULL,unread INTEGER NOT NULL,PRIMARY KEY(watch_id,token));
"""


def targets(db, ids, leads):
    # A person must be a filer or campaign match from this case. A bill
    # sponsor, committee seat or shared surname alone cannot trigger a watch.
    options = {
        uid: label
        for uid, label in ids.items()
        if uid.startswith(("recipient:", "lobbying:", "sec:"))
    }
    for uid in sorted(ids):
        if not (uid.startswith("pac:") or (leads and uid.startswith("sec:"))):
            continue
        for bio, name in db.execute(
            """SELECT DISTINCT
            CASE kind WHEN 'ptr' THEN json_extract(raw,'$[8]') ELSE json_extract(raw,'$[10]') END,
            CASE kind WHEN 'ptr' THEN json_extract(raw,'$[9]') ELSE json_extract(raw,'$[11]') END
            FROM activity.event WHERE a=? AND superseded=0 ORDER BY 1,2""",
            (uid,),
        ):
            if bio:
                options["member:" + bio] = name or bio
    return options


def subjects(match):
    identities = set()
    for event in match.events:
        r = event.row
        if r[0] == "ptr":
            identities.update(("sec:" + str(r[1]), "member:" + r[8]))
        elif r[0] == "contribution" and r[10]:
            identities.add("member:" + r[10])
        elif r[0] == "action":
            identities.add("recipient:" + r[1])
        elif r[0] == "lda":
            identities.add("lobbying:" + r[1])
    return identities


def find(db, cid, body):
    key = case_board.field(body, "watch", 32, True)
    row = db.execute(
        "SELECT * FROM lead_watch WHERE case_id=? AND id=?", (cid, key)
    ).fetchone()
    if not row:
        raise StaleDecision("This watch is no longer available in this case.")
    return row


def settings(row):
    return {
        "company": "",
        "window": row["window"],
        "leads": bool(row["ticker"]),
        "approved": bool(row["approved"]),
    }


def receipts(db, key):
    return dict(
        db.execute("SELECT token,unread FROM watch_receipt WHERE watch_id=?", (key,))
    )


def update(db, watch, tokens, now, initial=False):
    known = receipts(db, watch["id"])
    new = added_receipts(known, tokens)
    db.executemany(
        "INSERT INTO watch_receipt VALUES(?,?,?,?)",
        ((watch["id"], t, now, int(not initial)) for t in new),
    )
    db.execute("UPDATE lead_watch SET checked=? WHERE id=?", (now, watch["id"]))
    return sum(known.get(t, not initial) for t in tokens)


def manage(db, cid, body, scan):
    now = datetime.now(UTC).isoformat()
    action = body["action"]
    if action == "addWatch":
        target = case_board.field(body, "target", 120, True)
        window = body.get("window", 30)
        ticker = body.get("leads", True) is True
        approved = body.get("approved") is True
        options, matches, complete = scan(
            {"window": window, "leads": ticker, "approved": approved}
        )
        if not complete:
            raise ValueError(
                "Restore the congressional index before setting a watch baseline."
            )
        if target not in options:
            raise ValueError("Choose a company or linked member in this case.")
        key = uuid.uuid4().hex
        inserted = db.execute(
            """INSERT INTO lead_watch VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(case_id,target,window,ticker,approved) DO NOTHING""",
            (
                key,
                cid,
                target,
                options[target],
                window,
                int(ticker),
                int(approved),
                now,
                now,
            ),
        )
        if not inserted.rowcount:
            raise ValueError("Already watching this record with these settings.")
        update(db, {"id": key}, matches.get(target, set()), now, initial=True)
        return {"id": key}
    if action in ("stopWatch", "readWatch"):
        key = find(db, cid, body)["id"]
        if action == "stopWatch":
            db.execute("DELETE FROM watch_receipt WHERE watch_id=?", (key,))
            db.execute("DELETE FROM lead_watch WHERE id=?", (key,))
        else:
            token = case_board.field(body, "token", 64, True)
            if not db.execute(
                "UPDATE watch_receipt SET unread=0 WHERE watch_id=? AND token=?",
                (key, token),
            ).rowcount:
                raise StaleDecision(
                    "Check this watch again before marking a lead as seen."
                )
        return {"id": key}
    items = []
    profiles = defaultdict(list)
    for row in db.execute(
        "SELECT * FROM lead_watch WHERE case_id=? ORDER BY started DESC", (cid,)
    ):
        profiles[(row["window"], row["ticker"], row["approved"])].append(row)
    for group in profiles.values():
        try:
            options, matches, complete = scan(settings(group[0]))
        except (ValueError, FileNotFoundError):
            options, matches, complete = {}, {}, False
        for watch in group:
            target = watch["target"]
            tokens = matches.get(target, set())
            active = complete and target in options
            unread = update(db, watch, tokens, now) if active else None
            items.append(
                {
                    **settings(watch),
                    "id": watch["id"],
                    "target": target,
                    "label": watch["label"],
                    "started": watch["started"],
                    "checked": now if active else watch["checked"],
                    "active": active,
                    "unread": unread,
                    "total": len(tokens) if active else None,
                }
            )
    return {"items": items}
