"""Append-only source receipts. Original packets and reviewer notes stay unchanged."""

import json
import sqlite3
import zipfile
from contextlib import ExitStack, closing

from app import case_brief, filing_archives, filing_sources

SCHEMA = """
CREATE TABLE IF NOT EXISTS report_supplement(
 report_id TEXT PRIMARY KEY REFERENCES case_report(id), checked TEXT NOT NULL,
 edition TEXT NOT NULL, content TEXT NOT NULL,pending INTEGER NOT NULL);
"""


def read(db, key):
    row = db.execute(
        "SELECT checked,edition,content,pending FROM report_supplement WHERE report_id=?",
        (key,),
    ).fetchone()
    if not row:
        return None
    return {
        **json.loads(row[2]),
        "checked": row[0],
        "edition": row[1],
        "pending": bool(row[3]),
    }


def fetch(packet, folder, cache):
    items = []
    gaps = []
    dates = {}
    facts = [f for f in packet["facts"] if f["role"] == "Sequence"]
    bill = next(
        (
            dict(f["record"]["detail"]).get("Bill", "").upper()
            for f in facts
            if f["record"]["kind"] == "vote"
        ),
        "",
    )
    loaders = {
        "ptr": filing_sources.stock,
        "lda": filing_sources.lobbying,
        "contribution": filing_sources.contributions,
    }
    with ExitStack() as stack:
        opened = {}

        def index(stem):
            if stem not in opened:
                path = folder / (stem + ".sqlite")
                db = stack.enter_context(
                    closing(
                        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                    )
                )
                db.row_factory = sqlite3.Row
                if stem == "filings":
                    dates[stem] = db.execute("SELECT checked FROM meta").fetchone()[0]
                else:
                    dates[stem] = json.loads(
                        db.execute("SELECT data FROM meta").fetchone()[0]
                    )["checked"]
                opened[stem] = db
            return opened[stem]

        for fact in facts:
            rec = fact["record"]
            ref = fact["id"]
            kind = rec["kind"]
            d = dict(rec["detail"])

            def emit(item, ref=ref, rec=rec, d=d):
                if (
                    not item["url"]
                    and not item["context"]
                    and item["title"]
                    in ("PAC contribution", "SEC Form " + str(d.get("Form")))
                ):
                    item["url"] = rec.get("url") or ""
                if item["title"] == "Congressional disclosure":
                    item["url"] = rec.get("url") or ""
                items.append(dict(item, ref=ref))

            def gap(message, ref=ref):
                gaps.append(ref + " · " + message)

            try:
                if kind in loaders:
                    loaders[kind](index("filings"), d, bill, emit, gap)
                elif kind == "trade":
                    filing_archives.sec(cache, index("history"), d, emit, gap)
                elif kind == "action":
                    filing_archives.awards(index("history"), d, emit, gap)
                elif kind == "meeting":
                    gap(
                        "The calendar cannot confirm attendance. Obtain the minutes or transcript."
                    )
                elif kind == "vote":
                    gap(
                        "Use the saved roll call to verify the motion and bill version."
                    )
            except (
                ValueError,
                TypeError,
                IndexError,
                KeyError,
                sqlite3.Error,
                OSError,
                zipfile.BadZipFile,
                StopIteration,
            ):
                gap(
                    f"Could not verify the {rec['source']} source or related records in this local edition. Check the original."
                )
    return items, list(dict.fromkeys(gaps)), dates


def collect(db, key, packet, graph, snapshot, now, *, initial=False):
    folder = case_brief.active(db, graph, snapshot)
    items, gaps, dates = fetch(packet, folder, graph.parent / "history-input")
    old = read(db, key)
    saved = (old or {}).get("sources", [])

    def identity(item):
        version = {k: v for k, v in item.items() if k not in ("id", "added", "current")}
        # A re-download alone must not invalidate a review. Keep the first locator.
        version["details"] = [
            line for line in item["details"] if not line.startswith("Source capture ")
        ]
        return case_brief.fingerprint(version)

    by_hash = {identity(s): s for s in saved}
    for s in saved:
        s["current"] = False
    for item in items:
        fingerprint = identity(item)
        if fingerprint not in by_hash:
            new = dict(item, id=f"S{len(saved) + 1:02}", added=now)
            saved.append(new)
            by_hash[fingerprint] = new
        by_hash[fingerprint]["current"] = True
    content = json.dumps(
        {"sources": saved, "gaps": gaps}, ensure_ascii=False, sort_keys=True
    )
    changed = (
        db.execute(
            """SELECT 1 FROM report_supplement WHERE report_id=? AND content=?""",
            (key, content),
        ).fetchone()
        is None
    )
    db.execute(
        """INSERT INTO report_supplement VALUES(?,?,?,?,?)
        ON CONFLICT(report_id) DO UPDATE SET checked=excluded.checked,edition=excluded.edition,content=excluded.content,pending=excluded.pending""",
        (
            key,
            now,
            " / ".join(f"{k} {v}" for k, v in dates.items()),
            content,
            int((changed and not initial) or (old or {}).get("pending", False)),
        ),
    )
    if changed and not initial:
        # This version already accounts for a new set of reading inputs.
        db.execute("DELETE FROM report_reading WHERE report_id=?", (key,))
        db.execute(
            "UPDATE case_report SET updated=?,version=version+1,reviewed=0 WHERE id=?",
            (now, key),
        )


def report_lines(supplement):
    if not supplement:
        return []
    lines = [
        "",
        "ADDITIONAL EVIDENCE FOR REVIEW",
        "Collected separately from the original sequence. Earlier copies can differ.",
        "Local check · " + supplement["checked"],
        "Source checks · " + (supplement["edition"] or "Unavailable"),
    ]
    for s in supplement["sources"]:
        lines += [
            "",
            f"[{s['id']}] {s['title']} · for {s['ref']} · {s['date']}",
            (
                "Included in last check"
                if s["current"]
                else "Older copy only. Recheck before relying on it."
            )
            + " · first collected "
            + s["added"],
            s["locator"],
            *s["details"],
            s["limit"],
        ]
        if s["url"]:
            lines.append(s["url"])
        for q in s["quotes"]:
            lines.extend(
                [
                    "",
                    f"{q['location']} · characters {q['start'] + 1} to {q['end']} of {q['length']}",
                    *("    | " + line for line in q["text"].splitlines()),
                    "Field SHA-256 " + q["field"],
                    "Excerpt SHA-256 " + q["digest"],
                ]
            )
            if q.get("context"):
                lines.append(q["context"] + " Match in " + q["match"])
    if supplement["gaps"]:
        lines += ["", "STILL TO CHECK", *supplement["gaps"]]
    return lines
