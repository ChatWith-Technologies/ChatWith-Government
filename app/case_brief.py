"""Daily local comparisons. A detection date is not a source event date."""

import hashlib
import json
import re
import zlib
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import sqlite3

from app import lead_watches

SCHEMA = """
CREATE TABLE IF NOT EXISTS refresh_state(
 snapshot TEXT PRIMARY KEY, edition TEXT NOT NULL DEFAULT '', attempted TEXT,
 successful TEXT, status TEXT, coverage TEXT);
CREATE TABLE IF NOT EXISTS brief_day(
 case_id TEXT NOT NULL REFERENCES cases(id),day TEXT NOT NULL, compared TEXT NOT NULL,
 checked TEXT NOT NULL, original BLOB NOT NULL, latest BLOB NOT NULL,
 coverage TEXT NOT NULL, PRIMARY KEY(case_id, day));
"""
PAGE = 8


def active(ledger, graph, snapshot):
    state = ledger.execute(
        "SELECT edition FROM refresh_state WHERE snapshot=?", (snapshot,)
    ).fetchone()
    if not state or not state[0]:
        return graph.parent
    if not re.fullmatch("[0-9a-f]{32}", state[0]):
        raise ValueError("Invalid local edition.")
    return graph.parent / "editions" / state[0]


def status(db, snapshot):
    row = db.execute(
        "SELECT * FROM refresh_state WHERE snapshot=?", (snapshot,)
    ).fetchone()
    return (
        {}
        if not row
        else {**dict(row), "coverage": json.loads(row["coverage"] or "{}")}
    )


def fingerprint(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def sequence(match):
    """Compare like records only. Ambiguous pairs remain separate changes."""
    keys = []
    for event in match.events:
        r = event.row
        kind = r[0]
        fields = {
            "action": (1, 5, 6),
            "trade": (1, 2, 9, 10),
            "vote": (3, 4, 5, 6),
            "meeting": (1,),
            "lda": (1, 4),
            "ptr": (4, 5, 8),
            "contribution": (1, 5),
        }
        values = [r[i] for i in fields[kind]]
        if any(v is None or v == "" for v in values):
            return None
        if kind == "action":
            values.append("_Contracts_" in r[3])
        keys.append([kind, *values])
    return fingerprint([match.rule, keys, match.route.bio if match.route else ""])


def collect(db, cid, scan, now):
    profiles = defaultdict(list)
    default = (30, 1, 0)
    profiles[default] = []
    for w in db.execute(
        "SELECT * FROM lead_watch WHERE case_id=? ORDER BY started,id", (cid,)
    ):
        profiles[(w["window"], w["ticker"], w["approved"])].append(w)
    current = {}
    unavailable = []
    coverage = {}
    for profile, watches in profiles.items():
        window, ticker, approved = profile
        result = scan(
            {
                "action": "dailySnapshot",
                "window": window,
                "leads": bool(ticker),
                "approved": bool(approved),
            }
        )
        if not result["congress"]:
            raise ValueError("Restore the congressional index before comparing leads.")
        coverage = result["coverage"]
        tokens = defaultdict(set)
        for item in result["items"]:
            names = []
            for watch in watches:
                if (
                    watch["target"] in item["targets"]
                    and watch["target"] in result["targets"]
                ):
                    tokens[watch["id"]].add(item["token"])
                    names.append(watch["label"])
            if profile != default and not names:
                continue
            item.pop("review", None)
            lead = current.setdefault(item["token"], dict(item, watches=[]))
            lead["watches"] = list(dict.fromkeys(lead["watches"] + names))
        for watch in watches:
            if watch["target"] not in result["targets"]:
                unavailable.append(watch["label"])
            else:
                lead_watches.update(db, watch, tokens[watch["id"]], now)
    coverage["unavailable"] = unavailable
    return current, coverage


def save(db, cid, scan, now):
    day = datetime.fromisoformat(now).astimezone().date().isoformat()
    latest, coverage = collect(db, cid, scan, now)
    packed = zlib.compress(json.dumps(latest, separators=(",", ":")).encode(), 3)
    before = db.execute(
        "SELECT checked,latest FROM brief_day WHERE case_id=? ORDER BY day DESC LIMIT 1",
        (cid,),
    ).fetchone()
    compared, original = before if before else (now, packed)
    # Preserve the start of today's comparison across retries and local checks.
    db.execute(
        """INSERT INTO brief_day VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(case_id,day) DO UPDATE SET checked=excluded.checked,
        latest=excluded.latest,coverage=excluded.coverage""",
        (cid, day, compared, now, original, packed, json.dumps(coverage)),
    )
    db.execute(
        """DELETE FROM brief_day WHERE case_id=? AND day NOT IN
        (SELECT day FROM brief_day WHERE case_id=? ORDER BY day DESC LIMIT 31)""",
        (cid, cid),
    )


def compare(old, new):
    removed = old.keys() - new.keys()
    added = new.keys() - old.keys()
    counts = Counter(new[k]["sequence"] for k in added)
    prior = defaultdict(list)
    for k in removed:
        prior[old[k]["sequence"]].append(k)
    known = {key for lead in old.values() for key in lead["versions"]}
    for k in added:
        lead = new[k]
        key = lead["sequence"]
        if key and counts[key] == 1 and len(prior[key]) == 1:
            previous = prior[key][0]
            removed.remove(previous)
            yield "changed", lead, old[previous]
        else:
            lead["fresh"] = [v not in known for v in lead["versions"]]
            yield "new", lead, None
    for k in removed:
        yield "missing", old[k], None


def read(db, cid, snapshot, body):
    offset = body.get("offset", 0)
    day = body.get("day", "")
    if type(offset) is not int or offset < 0 or not isinstance(day, str):
        raise ValueError("Check the briefing date or page.")
    days = [
        r[0]
        for r in db.execute(
            "SELECT day FROM brief_day WHERE case_id=? ORDER BY day DESC", (cid,)
        )
    ]
    out = {"refresh": status(db, snapshot), "days": days}
    if not days:
        if body.get("focus"):
            raise ValueError("This briefing changed. Reopen the morning briefing.")
        return out
    day = day or days[0]
    row = db.execute(
        "SELECT * FROM brief_day WHERE case_id=? AND day=?", (cid, day)
    ).fetchone()
    if not row:
        raise ValueError("Select a saved briefing for this case.")
    total, changes = changes_for(row)
    focus = body.get("focus")
    if focus is not None:
        if body.get("checked") != row["checked"]:
            raise ValueError(
                "This briefing changed. Reopen the morning briefing for the latest comparison."
            )
        pos = next(
            (i for i, (_, lead, _) in enumerate(changes) if lead["token"] == focus),
            None,
        )
        if pos is None:
            raise ValueError("This lead is unavailable in that briefing.")
        offset = pos // PAGE * PAGE
    return {
        **out,
        "day": day,
        "checked": row["checked"],
        "compared": row["compared"],
        "coverage": json.loads(row["coverage"]),
        "total": total,
        "offset": offset,
        "pageSize": PAGE,
        "counts": Counter(kind for kind, _, _ in changes),
        "items": [
            {"change": kind, "lead": lead, "before": before}
            for kind, lead, before in changes[offset : offset + PAGE]
        ],
    }


def changes_for(row):
    old, new = [json.loads(zlib.decompress(row[k])) for k in ("original", "latest")]
    return len(new), sorted(
        compare(old, new),
        key=lambda x: (
            x[0] != "missing",
            x[1]["priority"]["signals"],
            x[1]["records"][-1]["date"],
            x[1]["token"],
        ),
        reverse=True,
    )


def compare_cases(api, initial=False):
    """Recheck saved reports and daily briefings across local cases."""
    failed = 0
    for row in api.respond({"action": "list"})["cases"]:
        cid = row["id"]
        if not initial:
            try:
                reports = api.respond({"action": "reports", "case": cid})["items"]
            except (ValueError, OSError, sqlite3.Error):
                failed += 1
                reports = []
            for item in reports:
                try:
                    api.respond(
                        {
                            "action": "collectReport",
                            "case": cid,
                            "id": item["id"],
                            "version": item["version"],
                        }
                    )
                except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
                    failed += 1
        try:
            with closing(
                sqlite3.connect(api.folder / "case-files.sqlite", timeout=20)
            ) as db:
                if not db.execute(
                    "SELECT 1 FROM entry WHERE case_id=? AND kind='company'", (cid,)
                ).fetchone():
                    continue
                if (
                    initial
                    and db.execute(
                        "SELECT 1 FROM brief_day WHERE case_id=?", (cid,)
                    ).fetchone()
                ):
                    continue
            api.respond({"action": "prepareBriefing", "case": cid})
        except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
            failed += 1
    return failed
