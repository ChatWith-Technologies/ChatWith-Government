"""Private screening rules over case-scoped public-record projections.

Preserve reported dates and roles. Never infer a policy position or a shared
company from a name. Each result carries the original timeline references.
"""

import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from operator import attrgetter

from app.bill_label import bill_label
from app.congress_activity import BASE, Route
from app.sequence_amount import positive_amount
from app.sequence_days import elapsed
from graph import company_reviews, explorer
from investigations.bill_graph import _form

RULES = {
    "stockvote": (
        "Stock disclosure and vote",
        "A member reported a stock transaction before voting on a bill named in a linked lobbying filing.",
        "The filer may not own the stock. Check the owner, issuer and exact question. The vote may concern procedure.",
    ),
    "campaign": (
        "Campaign contribution and vote",
        "A linked PAC reported a contribution to a campaign committee. The member has a recorded position on a bill in the client's filing.",
        "Routine campaign fundraising and a scheduled roll call can overlap. Check the motion, the campaign match and the PAC link.",
    ),
    "measure": (
        "Lobbying report before a vote",
        "The client's filing and roll call name the same bill. The filing date is the posting date.",
        "Reporting deadlines can coincide with the legislative calendar. A mention does not show support or opposition.",
    ),
    "ownership": (
        "Two stock reports",
        "A congressional stock transaction precedes an insider purchase or sale for a proposed issuer.",
        "A ticker can change. The filer may be reporting a family member. Check both assets and any scheduled trading plan.",
    ),
    "award": (
        "Additional award funding",
        "A positive award action is followed by another positive modification for the same direct recipient and award.",
        "Routine installments or option renewals can explain the dates. Obligations are commitments, not payments.",
    ),
    "comparison": (
        "Stock report before award action",
        "A congressional stock transaction precedes a positive federal award action for a linked recipient.",
        "Check the issuer, recipient and owner. A comparison is not proof of identity. An existing contract can receive routine funding.",
    ),
}


@dataclass(frozen=True)
class Event:
    day: str
    ref: int
    row: list


@dataclass(frozen=True)
class Match:
    rule: str
    subject: str
    events: tuple
    route: Route | None = None
    comparison: str = ""


def rows(db, uid, kind, cutoff):
    table = "activity" if kind in ("contribution", "ptr") else "main"
    sql = f"""SELECT stamp,rowid,raw,amend FROM {table}.event
        WHERE a=? AND kind=? AND stamp<>'' AND stamp<=? AND superseded=0
        ORDER BY stamp,rowid"""
    for day, num, raw, amend in db.execute(sql, (uid, kind, cutoff)):
        if amend and kind in ("trade", "ptr"):
            continue
        row = json.loads(raw)
        if kind == "ptr" and row[11] not in ("purchase", "sale_full", "sale_partial"):
            continue
        if kind == "trade" and (
            row[9] != "NONDERIV_TRANS" or row[17] not in ("P", "S")
        ):
            continue
        if kind in ("action", "contribution") and not positive_amount(
            row[8 if kind == "action" else 3]
        ):
            continue
        yield Event(day, -num if table == "activity" else num, row)


def first_after(events, day, window):
    i = bisect_right(events, day, key=attrgetter("day"))
    if i < len(events) and elapsed(day, events[i].day, window):
        return events[i]
    return None


def issuer_pairs(graph, ids, approved):
    """Only direct, documented pairs. Do not bridge through names or transitive reviews."""
    pairs = defaultdict(dict)
    with explorer._open(graph) as src:
        for uid in sorted(ids):
            if not uid.startswith("sec:"):
                continue
            for peer, proof, url in src.execute(
                "SELECT other,proof,url FROM directions WHERE root=? AND rel='official_pair'",
                (uid,),
            ):
                if peer in ids:
                    pairs[uid][peer] = f"Reviewed link {uid} / {peer} / {proof} / {url}"
            if approved:
                for pair in company_reviews.respond(
                    graph.parent, {"action": "related", "id": uid}
                )["matches"]:
                    peer = pair["peer"]
                    if peer in ids:
                        pairs[uid].setdefault(
                            peer,
                            f"Local comparison {uid} / {peer} / review {pair['id']}",
                        )
    return pairs


def company_matches(db, ids, checked, window, leads, pairs):
    # Keep the closest earlier positive action per award. A parent is a
    # different party. Deduplicate repeated deliveries of a transaction.
    comparisons = defaultdict(list)
    for uid in sorted(ids):
        if not leads or not uid.startswith("sec:"):
            continue
        trades = list(rows(db, uid, "ptr", checked))
        if not trades:
            continue
        insiders = list(rows(db, uid, "trade", checked))
        for trade in trades:
            later = first_after(insiders, trade.day, window)
            if later:
                yield Match("ownership", ids[uid], (trade, later))
        for peer, proof in pairs.get(uid, {}).items():
            if peer.startswith("recipient:"):
                comparisons[peer].append((uid, trades, proof))
    for uid in sorted(ids):
        if not uid.startswith("recipient:"):
            continue
        prior = {}
        seen = set()
        compare = comparisons.get(uid, [])
        progress = [0] * len(compare)
        for event in rows(db, uid, "action", checked):
            r = event.row
            if not (r[5] and r[6]):
                continue
            award = (r[6], "_Contracts_" in r[3])
            key = (award, r[5])
            if key in seen:
                continue
            seen.add(key)
            for n, (issuer, trades, pair) in enumerate(compare):
                while progress[n] < len(trades) and trades[progress[n]].day < event.day:
                    earlier = trades[progress[n]]
                    progress[n] += 1
                    if elapsed(earlier.day, event.day, window):
                        yield Match(
                            "comparison",
                            ids[issuer] + " / " + ids[uid],
                            (earlier, event),
                            comparison=pair,
                        )
            before = prior.get(award)
            if (
                before
                and r[9] not in (None, "", "0", "0000", before.row[9])
                and elapsed(before.day, event.day, window)
            ):
                yield Match(
                    "award", ids[uid] + " / " + str(r[14] or r[6]), (before, event)
                )
            prior[award] = event


def bill_matches(db, ids, congress, links, checked, window, pairs):
    if not congress.checked or not congress.filings:
        return
    gifts = defaultdict(lambda: defaultdict(list))
    for issuer, company_links in pairs.items():
        for client, proof in company_links.items():
            if client.startswith("lobbying:"):
                for trade in rows(db, issuer, "ptr", checked):
                    gifts[client][("stockvote", trade.row[8])].append(
                        (trade, issuer, None, proof)
                    )
    for pac, clients in links.items():
        for gift in rows(db, pac, "contribution", checked):
            bio = gift.row[10]
            if bio:
                for client, stamp, url in clients:
                    gifts[client][("campaign", bio)].append((gift, pac, stamp, url))
    # Unlike a general member timeline this path must use the particular
    # filing and contribution that triggered the lead, even for a shared PAC.
    for by_member in gifts.values():
        for group in by_member.values():
            group.sort(key=lambda v: (v[0].day, v[0].ref))
    for num, bills in congress.filings.items():
        found = db.execute(
            """SELECT stamp,a,raw FROM main.event WHERE rowid=? AND stamp<>'' AND stamp<=? AND superseded=0""",
            (num, checked),
        ).fetchone()
        if not found:
            continue
        day, client, raw = found
        filing = Event(day, num, json.loads(raw))
        proof = (
            ("Filing", filing.row[4]),
            ("Client ID", client),
            ("Filing SHA-256", filing.row[11]),
            ("Filing link", _form(filing.row[4], "filing")),
        )
        for bill in bills:
            route = Route(client, "Filing mentions " + bill_label(bill), proof, bill)
            calendar = None
            chambers = set()
            paired = set()
            for n, stamp, payload in db.execute(
                """SELECT id,stamp,raw FROM law.measure JOIN law.event USING(id)
                WHERE bill=? AND kind IN ('vote','meeting') AND stamp>? AND stamp<=? ORDER BY stamp,id""",
                (bill, day, checked),
            ):
                if not elapsed(day, stamp, window):
                    continue
                event = Event(stamp, -BASE - n, json.loads(payload))
                if event.row[0] == "meeting":
                    if event.row[6] == "Scheduled" and not calendar:
                        calendar = event
                    continue
                if event.row[4] not in chambers:
                    chambers.add(event.row[4])
                    middle = (calendar,) if calendar and calendar.day < stamp else ()
                    yield Match(
                        "measure",
                        bill_label(bill) + " / " + ids[client],
                        (filing, *middle, event),
                        route,
                    )
                for (rule, bio), group in gifts.get(client, {}).items():
                    if (rule, bio) in paired:
                        continue
                    i = bisect_left(group, stamp, key=lambda v: v[0].day) - 1
                    while i >= 0 and group[i][0].day == day:
                        i -= 1
                    if i < 0:
                        continue
                    gift, pac, link_day, url = group[i]
                    if not elapsed(min(gift.day, day), stamp, window):
                        continue
                    pos = db.execute(
                        "SELECT position,native FROM law.person WHERE bio=? AND id=?",
                        (bio, n),
                    ).fetchone()
                    if not pos or pos[0] not in ("Aye", "Yea", "Nay", "No"):
                        continue
                    paired.add((rule, bio))
                    stock = rule == "stockvote"
                    if stock:
                        name = gift.row[9] or bio
                        reason = "Stock disclosure and "
                        extra = (
                            ("Issuer comparison", url),
                            ("Trade key", gift.row[4]),
                            ("Ticker", gift.row[13]),
                        )
                    else:
                        name = gift.row[11] or bio
                        reason = "Campaign link and "
                        extra = (
                            ("Giving PAC", pac),
                            ("Association date", link_day),
                            ("Association evidence", url),
                            ("Contribution row", gift.row[5]),
                            ("Receiving committee", gift.row[7]),
                        )
                    member = Route(
                        client,
                        reason + bill_label(bill),
                        proof + extra,
                        bill,
                        bio,
                        name,
                        lead=stock,
                        position=pos[0],
                        native=pos[1],
                    )
                    pair = (gift, filing) if gift.day < day else (filing, gift)
                    yield Match(
                        rule,
                        name + " / " + bill_label(bill) + " / " + ids[client],
                        (*pair, event),
                        member,
                        url if stock else "",
                    )
