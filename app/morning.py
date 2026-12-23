"""Read saved case comparisons together. Never start a source or case refresh."""

import json
import sqlite3
import zlib
from collections import Counter
from contextlib import closing
from datetime import datetime

from app import case_brief


def pending_year(graph, archives):
    try:
        path = (
            graph.parent / "history-input" / "publisher" / "selected-year.json"
        )
        date = json.loads(path.read_text(encoding="ascii"))["date"]
        if (
            isinstance(date, str)
            and len(date) == 8
            and date.isdigit()
            and not any(k.startswith("FY2026_") and date <= k[-12:-4] for k in archives)
        ):
            return datetime.strptime(date, "%Y%m%d").date().isoformat()
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return None


def archive_coverage(db, graph, snapshot):
    path = case_brief.active(db, graph, snapshot) / "history.sqlite"
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as source:
            meta = json.loads(source.execute("SELECT data FROM meta").fetchone()[0])
        if meta["snapshot"] != snapshot:
            raise ValueError("Different graph")
        return {
            "archives": sorted(meta.get("archives", {})),
            "pending": pending_year(graph, meta.get("archives", {})),
            "quarter": max(meta.get("insiders", {}), default=""),
        }
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return None


def overview(db, graph, snapshot, body):
    today = datetime.now().astimezone().date().isoformat()
    day = body.get("day", "") or today
    offset = body.get("offset", 0)
    mode = body.get("filter", "")
    days = {
        r[0]
        for r in db.execute(
            """SELECT DISTINCT b.day FROM brief_day b
        JOIN cases c ON b.case_id=c.id WHERE c.snapshot=?""",
            (snapshot,),
        )
    }
    days.add(today)
    if (
        not isinstance(day, str)
        or day not in days
        or type(offset) is not int
        or offset < 0
        or mode not in ("", "new", "changed", "missing", "flagged")
    ):
        raise ValueError("Choose a briefing date, filter and page.")
    refresh = case_brief.status(db, snapshot)
    changes = []
    counts = Counter()
    cases = []
    rows = db.execute(
        """SELECT c.name,c.id,b.checked,b.compared,b.coverage,b.original,b.latest,
        EXISTS(SELECT 1 FROM entry e WHERE e.case_id=c.id AND e.kind='company') AS company,
        (SELECT max(day) FROM brief_day WHERE case_id=c.id) AS last_day,
        (SELECT count(*) FROM case_report r JOIN report_supplement s ON s.report_id=r.id
          WHERE r.case_id=c.id AND s.pending=1) AS pending_reports
        FROM cases c LEFT JOIN brief_day b ON b.case_id=c.id AND b.day=?
        WHERE c.snapshot=? ORDER BY c.name COLLATE NOCASE,c.id""",
        (day, snapshot),
    )
    for row in rows:
        info = {
            "id": row["id"],
            "name": row["name"],
            "checked": row["checked"],
            "last": row["last_day"],
            "company": bool(row["company"]),
            "pendingReports": row["pending_reports"],
            "status": "not_checked",
            "unavailable": [],
        }
        cases.append(info)
        if not row["checked"]:
            continue
        if (
            day == today
            and refresh.get("successful")
            and row["checked"] < refresh["successful"]
        ):
            info["status"] = "older"
            continue
        try:
            _, entries = case_brief.changes_for(row)
            info["unavailable"] = json.loads(row["coverage"]).get("unavailable", [])
            batch = []
            for kind, lead, _ in entries:
                priority = lead["priority"]
                signals = priority["signals"]
                batch.append(
                    {
                        "case": row["id"],
                        "name": row["name"],
                        "checked": row["checked"],
                        "token": lead["token"],
                        "change": kind,
                        "label": lead["label"],
                        "subject": lead["subject"],
                        "surge": priority["surge"],
                        "larger": priority["larger"],
                        "signals": signals,
                        "through": priority["through"],
                        "basis": priority["basis"],
                        "ticker": lead["ticker"],
                        "comparison": lead["comparison"],
                        "watches": lead["watches"],
                        "date": lead["records"][-1]["date"],
                        "count": len(lead["records"]),
                    }
                )
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            zlib.error,
            AttributeError,
        ):
            info["status"] = "unavailable"
            continue
        info["status"] = "baseline" if row["checked"] == row["compared"] else "compared"
        info["count"] = len(batch)
        for item in batch:
            counts[item["change"]] += 1
            flagged = item["change"] != "missing" and item["signals"] > 0
            counts["flagged"] += int(flagged)
            if not mode or item["change"] == mode or (mode == "flagged" and flagged):
                changes.append(item)
    changes.sort(
        key=lambda x: (
            x["change"] != "missing",
            x["signals"],
            x["date"],
            x["case"],
            x["token"],
        ),
        reverse=True,
    )
    if offset >= len(changes):
        offset = 0
    return {
        "day": day,
        "today": today,
        "days": sorted(days, reverse=True),
        "cases": cases,
        "counts": counts,
        "refresh": refresh,
        "coverage": archive_coverage(db, graph, snapshot),
        "total": len(changes),
        "offset": offset,
        "pageSize": case_brief.PAGE,
        "items": changes[offset : offset + case_brief.PAGE],
    }
