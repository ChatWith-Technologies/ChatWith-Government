"""On-demand case screening, local review decisions and atomic evidence capture."""

import hashlib
import json
import uuid
from collections import Counter
from itertools import chain

from app import case_board, case_brief, case_guide, lead_watches
from app.activity_labels import source_identity
from app.case_sequences import RULES, bill_matches, company_matches, issuer_pairs
from app.lead_priority import History
from app.sequence_days import elapsed
from graph.company_reviews import StaleDecision

PAGE = 10
STATES = ("new", "kept", "dismissed")
SCHEMA = """
CREATE TABLE IF NOT EXISTS lead_review(
 case_id TEXT NOT NULL REFERENCES cases(id), token TEXT NOT NULL,
 state TEXT NOT NULL, note TEXT NOT NULL, version INTEGER NOT NULL, updated TEXT NOT NULL,
 finding TEXT, PRIMARY KEY(case_id,token));
"""


def state(db, cid):
    return {
        r["token"]: dict(r)
        for r in db.execute(
            """SELECT r.token,r.state,r.note,r.version,r.updated,f.id AS finding
        FROM lead_review r LEFT JOIN finding f ON f.id=r.finding AND f.case_id=r.case_id
        WHERE r.case_id=?""",
            (cid,),
        )
    }


def lead_token(cid, match, *, legacy=False):
    identity = [
        cid,
        match.rule,
        match.comparison,
        vars(match.route) if match.route else None,
        [(e.day, source_identity(e.row, legacy=legacy)) for e in match.events],
    ]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def screen(
    db,
    ledger,
    cid,
    graph,
    ids,
    congress,
    links,
    render,
    history,
    activity,
    body,
    approved,
):
    window = body.get("window", 30)
    rule = body.get("rule", "")
    status = body.get("state", "")
    offset = body.get("offset", 0)
    if (
        type(window) is not int
        or window not in (7, 30, 90)
        or rule not in ("", *RULES)
        or status not in ("", *STATES)
    ):
        raise ValueError("Check the lead filters.")
    if type(offset) is not int or not 0 <= offset <= 2**31:
        raise ValueError("Invalid lead page.")
    target = (
        case_board.field(body, "token", 64, True)
        if body["action"] in ("reviewLead", "startReport")
        else None
    )
    checked = min(history["checked"], activity["checked"])[:10]
    priority = body.get("priority", "")
    order = body.get("order", "priority")
    if priority not in ("", "unusual", "limited") or order not in (
        "priority",
        "latest",
        "length",
    ):
        raise ValueError("Check the priority filters.")
    daily = body["action"] == "dailySnapshot"
    snapshot = body["action"] == "watchSnapshot"
    watch = lead_watches.find(ledger, cid, body) if body.get("watch") else None
    watched = lead_watches.receipts(ledger, watch["id"]) if watch else {}
    baseline = History(db, checked)
    reviews = {} if snapshot else state(ledger, cid)
    leads = body.get("leads", True) is True
    pairs = issuer_pairs(graph, ids, body.get("approved") is True) if leads else {}
    campaigns = (
        bill_matches(
            db, ids, congress, links, min(checked, congress.checked[:10]), window, pairs
        )
        if rule in ("", "campaign", "measure", "stockvote")
        else ()
    )
    companies = (
        company_matches(db, ids, checked, window, leads, pairs)
        if rule in ("", "ownership", "award", "comparison")
        else ()
    )
    counts = Counter()
    watch_matches = {}
    unusual = 0
    rows = []
    seen = set()
    for match in chain(campaigns, companies):
        if rule and match.rule != rule:
            continue
        first, last = match.events[0].day, match.events[-1].day
        days = elapsed(first, last, window)
        if not days:
            continue
        # Bind a review to the exact source versions and join. Local row
        # numbers, result order, page and selected window are not identities.
        token = lead_token(cid, match)
        if token in seen or (target and token != target):
            continue
        seen.add(token)
        if snapshot:
            for uid in lead_watches.subjects(match):
                watch_matches.setdefault(uid, set()).add(token)
            continue
        if watch and (
            watch["target"] not in lead_watches.subjects(match)
            or token not in watched
            or (body.get("unread") is True and not watched[token])
        ):
            continue
        # Carry forward a pre-watch decision only on an exact original match.
        if (
            reviews
            and token not in reviews
            and any(e.row[0] in ("lda", "meeting", "action") for e in match.events)
        ):
            old = lead_token(cid, match, legacy=True)
            if old in reviews:
                ledger.execute(
                    "UPDATE lead_review SET token=? WHERE case_id=? AND token=?",
                    (token, cid, old),
                )
                reviews[token] = {**reviews.pop(old), "token": token}
        decision = reviews.get(
            token, {"state": "new", "note": "", "version": 0, "finding": None}
        )
        context = baseline.assess(match)
        if (priority == "unusual" and not context["signals"]) or (
            priority == "limited" and context["enough"]
        ):
            continue
        counts[decision["state"]] += 1
        if not target and status and decision["state"] != status:
            continue
        unusual += int(bool(context["signals"]))
        rows.append((match, token, decision, days, context))
        if target:
            break
    if snapshot:
        return (
            lead_watches.targets(db, ids, leads),
            watch_matches,
            bool(congress.checked),
        )
    if target and not rows:
        raise StaleDecision(
            "The lead has changed or is outside this case. Refresh the list."
        )

    def ranking(row):
        match, token, _, days, context = row
        recent = match.events[-1].day
        tie = (len(match.events), recent, -days, token)
        if order == "latest":
            return recent, tie
        if order == "length":
            return tie
        return context["signals"], tie

    rows.sort(key=ranking, reverse=True)
    items = []
    for match, token, decision, days, context in (
        rows if target or daily else rows[offset : offset + PAGE]
    ):
        records = [render(e.ref, match.route) for e in match.events]
        label, why, alternative = RULES[match.rule]
        if match.rule == "measure" and len(records) > 2:
            why += " A committee calendar lists this bill between the two dates. Check whether the meeting took place."
        if match.comparison:
            why += " " + match.comparison
        if match.rule == "campaign":
            why += " Check the contributing PAC and the recorded vote separately."
        items.append(
            {
                "token": token,
                "rule": match.rule,
                "label": label,
                "subject": match.subject,
                "why": why,
                "alternative": alternative,
                "days": days,
                "priority": context,
                "targets": sorted(lead_watches.subjects(match)),
                "unread": bool(watched.get(token)),
                "records": records,
                "review": decision,
                "ticker": any(r.get("contextOnly") for r in records),
                "comparison": bool(
                    match.comparison.startswith("Local comparison")
                    or any(r.get("comparison") for r in records)
                ),
            }
        )
        if daily:
            items[-1]["sequence"] = case_brief.sequence(match)
            items[-1]["versions"] = [
                case_brief.fingerprint(source_identity(e.row)) for e in match.events
            ]
    coverage = {
        "history": history["checked"],
        "activity": activity["checked"],
        "congress": congress.checked,
        "archives": sorted(history.get("archives", {})),
        "quarters": sorted(history.get("insiders", {})),
    }
    if body["action"] == "startReport":
        prior = case_guide.recurrence(db, rows[0][0], render)
        return case_guide.prepare(items[0], coverage, prior=prior)
    if target:
        return items[0]
    return {
        "items": items,
        "total": len(rows),
        "unusual": unusual,
        "targets": lead_watches.targets(db, ids, leads),
        "counts": counts,
        "offset": offset,
        "pageSize": PAGE,
        "checked": checked,
        "congress": congress.checked,
        "coverage": coverage,
        "scope": ids,
        "approved": approved,
    }


def review(db, cid, body, item, now, store):
    current = item["review"]
    version = body.get("version")
    if type(version) is not int or version != current["version"]:
        raise StaleDecision("Review changed. Copy your note and refresh the list.")
    status = case_board.field(body, "decision", 16, True)
    if status not in STATES:
        raise ValueError("Choose a review decision.")
    note = case_board.field(body, "note", 2000)
    finding = current["finding"]
    if body.get("board") is True:
        if status != "kept" or finding:
            raise ValueError("Keep the lead and check the existing board question.")
        refs = []
        for record in item["records"]:
            key = record["key"]
            db.execute(
                """INSERT INTO entry VALUES(?,?,?,?,?,?)
                ON CONFLICT(case_id,kind,token) DO NOTHING""",
                (
                    uuid.uuid4().hex,
                    cid,
                    "history",
                    key,
                    json.dumps({"record": record}),
                    now,
                ),
            )
            pin = db.execute(
                "SELECT id FROM entry WHERE case_id=? AND kind='history' AND token=?",
                (cid, key),
            ).fetchone()[0]
            refs.append({"kind": "pin", "id": pin, "role": "context"})
        lines = [
            item["why"],
            item["alternative"],
            "Timing alone cannot establish influence or intent.",
        ]
        p = item["priority"]
        if p["signals"]:
            comparison = f"Historical check for {p['id']} through {p['through']}. "
            if p["surge"]:
                comparison += f"{p['count']} {p['basis']} this quarter. Prior average {p['average']} across {len(p['periods'])} observed quarters. "
            if p["larger"]:
                a = p["amount"]
                comparison += f"{a['value']} exceeded {a['lower']} of {a['samples']} earlier amounts. Twice the median was {a['threshold']}. "
            lines.append(
                comparison
                + "Missing quarters are excluded and coverage may be partial."
            )
        if item["ticker"]:
            lines.append(
                "The proposed issuer is unconfirmed. Check the original stock disclosure."
            )
        if item["comparison"]:
            lines.append(
                "Includes a locally approved comparison. The identities remain separate."
            )
        if note:
            lines.append(note)
        finding = case_board.change(
            db,
            cid,
            {
                "action": "saveFinding",
                "status": "question",
                "title": (
                    "What explains this sequence? "
                    + item["label"]
                    + " / "
                    + item["subject"]
                )[:180],
                "sources": refs,
                "notes": "\n\n".join(lines),
            },
            now,
            store,
        )["id"]
    db.execute(
        """INSERT INTO lead_review VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(case_id,token) DO UPDATE SET state=excluded.state,note=excluded.note,
        version=excluded.version,updated=excluded.updated,finding=excluded.finding""",
        (cid, item["token"], status, note, version + 1, now, finding),
    )
    return {
        "state": status,
        "version": version + 1,
        "finding": finding,
        "note": note,
        "updated": now,
    }
