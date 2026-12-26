"""Immutable evidence packet with a separate, versioned private review."""

import json
import uuid

from app import case_board, case_brief, case_guide, evidence_analysis, report_collection
from graph.company_reviews import StaleDecision

SCHEMA = (
    report_collection.SCHEMA
    + """
CREATE TABLE IF NOT EXISTS case_report(
 id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
 capture_key TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
 version INTEGER NOT NULL, reviewed INTEGER NOT NULL, evidence TEXT NOT NULL,
 notes TEXT NOT NULL, UNIQUE(case_id,capture_key));
CREATE TABLE IF NOT EXISTS report_reading(
 report_id TEXT PRIMARY KEY REFERENCES case_report(id), fingerprint TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS reports_by_case ON case_report(case_id,updated);
"""
)
OUTCOMES = {
    "open": "Open question",
    "supports": "Supports the alternative",
    "challenges": "Challenges the alternative",
    "inconclusive": "Inconclusive",
}


def from_brief(db, cid, snapshot, body):
    token = case_board.field(body, "token", 64, True)
    page = case_brief.read(
        db,
        cid,
        snapshot,
        {
            "day": case_board.field(body, "day", 10, True),
            "focus": token,
            "checked": case_board.field(body, "checked", 64, True),
        },
    )
    item = next(i for i in page["items"] if i["lead"]["token"] == token)
    origin = {
        "day": page["day"],
        "checked": page["checked"],
        "compared": page["compared"],
        "change": item["change"],
    }
    # Previous records can predate today's source coverage.
    return case_guide.prepare(
        item["lead"], page["coverage"], origin=origin, previous=item["before"]
    )


def start(db, cid, packet, now, graph, snapshot):
    capture = case_brief.fingerprint(packet)
    inserted = db.execute(
        """INSERT INTO case_report VALUES(?,?,?,?,?,1,0,?,?)
        ON CONFLICT(case_id,capture_key) DO NOTHING""",
        (
            uuid.uuid4().hex,
            cid,
            capture,
            now,
            now,
            json.dumps(packet),
            json.dumps({"memo": "", "answers": {}}),
        ),
    )
    key = db.execute(
        "SELECT id FROM case_report WHERE case_id=? AND capture_key=?", (cid, capture)
    ).fetchone()[0]
    if inserted.rowcount:
        report_collection.collect(db, key, packet, graph, snapshot, now, initial=True)
    return key


def index(db, cid):
    return {
        "items": [
            dict(r)
            for r in db.execute(
                """SELECT id,updated,reviewed,version,coalesce((SELECT pending FROM report_supplement WHERE report_id=id),0) AS pending,
        json_extract(evidence,'$.subject') AS subject,json_extract(evidence,'$.label') AS label
        FROM case_report WHERE case_id=? ORDER BY pending DESC,updated DESC,id""",
                (cid,),
            )
        ]
    }


def check_removal(db, cid, kind, key):
    for (notes,) in db.execute("SELECT notes FROM case_report WHERE case_id=?", (cid,)):
        for answer in json.loads(notes)["answers"].values():
            src = answer.get("source")
            if src and src["kind"] == kind and src["id"] == key:
                raise ValueError(
                    "A private report cites this record. Remove that citation first."
                )


def citation(db, cid, source, outcome, packet, store, live_explorer=None):
    if not isinstance(source, dict) or not source:
        raise ValueError("Select evidence for this check.")
    role = outcome if outcome in ("supports", "challenges") else "context"
    if source.get("kind") == "supplement":
        s = next(
            (
                item
                for item in packet.get("collected", [])
                if item["id"] == source.get("id")
            ),
            None,
        )
        if not s:
            raise ValueError("Use evidence from this report.")
        if role != "context" and (s["context"] or not s["current"]):
            raise ValueError(
                "Older copies and tentative comparisons can only give context. Choose inconclusive or cite current evidence."
            )
        return {
            "kind": "supplement",
            "id": s["id"],
            "label": s["title"] + " · " + s["locator"],
        }
    if source.get("kind") == "fact":
        fact = next((f for f in packet["facts"] if f["id"] == source.get("id")), None)
        if not fact:
            raise ValueError("Choose a source from this report.")
        record = fact["record"]
        if role != "context" and (record["kind"] == "ptr" or record.get("contextOnly")):
            raise ValueError(
                "Use a ticker lead only as context for an inconclusive check."
            )
        return {
            "kind": "fact",
            "id": fact["id"],
            "label": fact["id"] + " · " + record["title"],
        }
    (ref,) = case_board.citations(
        db, cid, {"sources": [{**source, "role": role}]}, store, live_explorer=live_explorer
    )
    if not ref["locator"]:
        raise ValueError("Specify a page, row or passage for the additional source.")
    if ref["kind"] == "document":
        doc = next(d for d in store()._docs if d.doc_id == ref["id"])
        ref["label"] = doc.filename
    else:
        entry = json.loads(
            db.execute(
                "SELECT content FROM entry WHERE case_id=? AND id=?", (cid, ref["id"])
            ).fetchone()[0]
        )
        if "record" in entry:
            record = entry["record"]
            ref["label"] = " · ".join(
                str(v) for v in (record["source"], record["date"], record["title"]) if v
            )
            ref["recordKey"] = record["key"]
        else:
            ref["label"] = entry["center"]["label"] + " · " + entry["edge"]["relation"]
        ref["sha256"] = case_brief.fingerprint(entry)
    return ref


def validate_notes(db, cid, body, packet, store, live_explorer=None):
    answers = body.get("answers")
    valid = {c["id"] for c in packet["checks"]}
    if not isinstance(answers, dict) or not answers.keys() <= valid:
        raise ValueError("Use the checks in this report.")
    saved = {}
    for key, item in answers.items():
        if not isinstance(item, dict) or not item:
            raise ValueError("Review your answer.")
        outcome = case_board.field(item, "outcome", 20, True)
        if outcome not in OUTCOMES:
            raise ValueError("Choose a check result.")
        note = case_board.field(item, "note", 1600, outcome != "open")
        ref = None
        if item.get("source") or outcome != "open":
            ref = citation(
                db,
                cid,
                item.get("source"),
                outcome,
                packet,
                store,
                live_explorer=live_explorer,
            )
        if note or ref:
            saved[key] = {"outcome": outcome, "note": note, "source": ref}
    return {"memo": case_board.field(body, "memo", 4000), "answers": saved}


def quoted(value):
    return "\n".join("    | " + line for line in value.splitlines())


def sequence_lines(packet):
    lines = []
    origin = packet["origin"]
    if origin:
        lines.append(
            f"Briefing {origin['day']} · {origin['change']} · compared with {origin['compared']}"
        )
        if origin["change"] == "missing":
            lines.append(
                "Earlier match only. This sequence no longer matched at the time of the briefing."
            )
    facts = packet["facts"]
    seq = [f["id"] for f in facts if f["role"] == "Sequence"]
    lines.extend(
        [
            "",
            "WHAT THE RECORDS SHOW",
            packet["why"] + " [" + ", ".join(seq) + "]",
            "Timing alone cannot establish motive, influence or wrongdoing.",
        ]
    )
    if packet["ticker"]:
        lines.append("Ticker comparison only. The proposed issuer is unconfirmed.")
    if packet["comparison"]:
        lines.append("Local comparison only. The records retain separate identities.")
    for f in facts:
        if f["role"] == "Sequence":
            r = f["record"]
            lines.append(
                f"[{f['id']}] "
                + " · ".join(
                    str(x)
                    for x in (
                        r["date"],
                        r["dateLabel"],
                        r["title"],
                        r.get("amount"),
                        r.get("summary"),
                    )
                    if x
                )
            )
    p = packet["priority"]
    lines += [
        "",
        "HISTORY AND ALTERNATIVES",
        packet["alternative"],
        f"{p['id']} · {p['count']} {p['basis']} in {p['quarter']} through {p['through']}.",
        "Earlier quarters with records · "
        + (
            ", ".join(f"{q} = {v}" for q, v in p["periods"].items()) or "None available"
        ),
        "Missing quarters are unknown. The current quarter may be partial.",
    ]
    if p["larger"]:
        a = p["amount"]
        lines.append(
            f"{a['value']} exceeded {a['lower']} of {a['samples']} earlier amounts. Twice the median was {a['threshold']}."
        )
    return lines


def report_text(case, item):
    packet = item["packet"]
    review = item["notes"]
    scope = packet["coverage"]
    lines = [
        "PRIVATE INVESTIGATION REPORT",
        case,
        "Reviewed by you" if item["reviewed"] else "Draft for review",
        f"Saved evidence · {item['created']}",
        "Case files are checked again when this report opens."
        if packet["rule"] == "documents"
        else "The original sequence stays fixed. Later checks can add evidence and flag older copies.",
        "Report " + item["id"] + " · version " + str(item["version"]),
        "",
        packet["label"],
        packet["subject"],
    ]
    lines += evidence_analysis.report_lines(item["analysis"])
    if packet["rule"] != "documents":
        lines += sequence_lines(packet)
    lines += ["", "CHECKS AND EVIDENCE STILL NEEDED"]
    for n, c in enumerate(packet["checks"], 1):
        a = review["answers"].get(c["id"], {})
        lines.extend(
            [
                "",
                f"{n}. {c['title']}",
                c["result"] + (" [" + ", ".join(c["refs"]) + "]" if c["refs"] else ""),
                "Next check · " + c["next"],
                "Your assessment · " + OUTCOMES[a.get("outcome", "open")],
            ]
        )
        if a.get("note"):
            lines.append("Your note\n" + quoted(a["note"]))
        if ref := a.get("source"):
            if ref["kind"] == "supplement" and not any(
                s["id"] == ref["id"] and s["current"]
                for s in (item["collection"] or {}).get("sources", [])
            ):
                lines.append(
                    "Earlier citation only. Recheck this assessment against the latest source."
                )
            lines.append(
                "Your citation · "
                + " · ".join(
                    v
                    for v in (
                        ref["label"],
                        ref.get("recordKey"),
                        ref.get("id"),
                        ref.get("locator"),
                        ref.get("sha256"),
                    )
                    if v
                )
            )
    if packet["rule"] != "documents":
        lines += report_collection.report_lines(item["collection"])
    if review["memo"]:
        lines += ["", "YOUR REVIEW NOTES", quoted(review["memo"])]
    if packet["rule"] == "documents":
        return "\n".join(lines) + "\n"
    origin = packet["origin"]
    facts = packet["facts"]
    lines += [
        "",
        "SOURCE CHECKS FOR THIS EDITION",
        "History · " + scope["history"],
        "Activity · " + scope["activity"],
        "Congress · " + (scope["congress"] or "Unavailable"),
    ]
    if origin and origin["change"] in ("missing", "changed"):
        lines.append(
            "These dates cover the later check only. Use the receipts for earlier records."
        )
    if scope.get("quarters"):
        lines.append(
            "SEC owner extracts · "
            + scope["quarters"][0]
            + " to "
            + scope["quarters"][-1]
        )
    lines.extend(scope.get("archives", []))
    lines += ["", "SOURCE RECORDS"]
    for f in facts:
        r = f["record"]
        lines += [
            "",
            f"[{f['id']}] {f['role']} · {r['source']} · {r['dateLabel']} {r['date']}",
            r["title"],
            r.get("summary") or "",
            r.get("amount") or "",
            r["limit"],
        ]
        if r.get("url"):
            lines.append(r["url"])
        lines.extend(f"{k} · {v}" for k, v in r["detail"])
    return "\n".join(lines) + "\n"


def _cited_pin_fingerprints(db, cid, notes):
    """Map answer_id -> current content fingerprint (or None if missing) for every pin cited in report notes."""
    fps = {}
    for aid, ans in sorted((notes.get("answers") or {}).items()):
        if not isinstance(ans, dict):
            continue
        src = ans.get("source")
        if not isinstance(src, dict) or src.get("kind") != "pin":
            continue
        erow = db.execute(
            "SELECT content FROM entry WHERE case_id=? AND id=?", (cid, src.get("id"))
        ).fetchone()
        fps[str(aid)] = case_brief.fingerprint(json.loads(erow[0])) if erow is not None else None
    return fps


def _report_stamp(db, cid, analysis, notes):
    cited = _cited_pin_fingerprints(db, cid, notes)
    if not cited:
        return case_brief.fingerprint(analysis)
    return case_brief.fingerprint({"analysis": analysis, "cited_pins": cited})


def _cited_pins_changed(db, cid, notes):
    """Return True if any pin cited in report notes has changed receipt fingerprint or was removed."""
    for ans in (notes.get("answers") or {}).values():
        if not isinstance(ans, dict):
            continue
        src = ans.get("source")
        if not isinstance(src, dict) or src.get("kind") != "pin":
            continue
        saved_fp = src.get("sha256")
        if not saved_fp:
            continue
        erow = db.execute(
            "SELECT content FROM entry WHERE case_id=? AND id=?", (cid, src.get("id"))
        ).fetchone()
        if erow is None:
            return True
        if case_brief.fingerprint(json.loads(erow[0])) != saved_fp:
            return True
    return False


def open_report(db, case, body, now, store, graph, live_explorer=None):
    cid = case["id"]
    key = case_board.field(body, "id", 64, True)
    row = db.execute(
        "SELECT * FROM case_report WHERE case_id=? AND id=?", (cid, key)
    ).fetchone()
    if not row:
        raise ValueError("Report unavailable in this case.")
    packet = json.loads(row["evidence"])
    notes = json.loads(row["notes"])
    reviewed = bool(row["reviewed"])
    version = row["version"]
    updated = row["updated"]
    if body["action"] == "collectReport":
        if type(body.get("version")) is not int or version != body["version"]:
            raise StaleDecision("Report changed. Reopen it before checking again.")
        report_collection.collect(db, key, packet, graph, case["snapshot"], now)
        return open_report(
            db,
            case,
            {"action": "report", "id": key},
            now,
            store,
            graph,
            live_explorer=live_explorer,
        )
    collection = report_collection.read(db, key)
    analysis = evidence_analysis.analyze(
        packet, collection, store, graph.parent / "evidence-reader"
    )
    # Persist only a fingerprint. Removed documents must leave no analysis text behind.
    stamp = _report_stamp(db, cid, analysis, notes)
    last = db.execute(
        "SELECT fingerprint FROM report_reading WHERE report_id=?", (key,)
    ).fetchone()
    pins_changed = _cited_pins_changed(db, cid, notes)
    changed = bool((last and last[0] != stamp) or (reviewed and pins_changed))
    if changed and body["action"] in ("saveReport", "reviewReport"):
        raise StaleDecision(
            "Evidence changed. Copy your edits, then reopen the report and review the new comparison."
        )
    if not last or changed:
        db.execute("INSERT OR REPLACE INTO report_reading VALUES(?,?)", (key, stamp))
        if reviewed or (changed and body["action"] == "report"):
            reviewed = False
            updated = now
            version += 1
            db.execute(
                "UPDATE case_report SET reviewed=0, version=?,updated=? WHERE id=?",
                (version, now, key),
            )
            db.execute(
                "UPDATE report_supplement SET pending=1 WHERE report_id=?", (key,)
            )
            if collection:
                collection["pending"] = True
    if body["action"] in ("saveReport", "reviewReport"):
        if type(body.get("version")) is not int or version != body["version"]:
            raise StaleDecision("Report changed. Copy your edits and reopen it.")
        reviewed = body["action"] == "reviewReport"
        notes = validate_notes(
            db,
            cid,
            notes if reviewed else body,
            dict(packet, collected=(collection or {}).get("sources", [])),
            store,
            live_explorer=live_explorer,
        )
        if reviewed and collection:
            db.execute(
                "UPDATE report_supplement SET pending=0 WHERE report_id=?", (key,)
            )
            collection["pending"] = False
        version += 1
        updated = now
        db.execute(
            """UPDATE case_report SET notes=?,updated=?,version=?,reviewed=?
            WHERE case_id=? AND id=?""",
            (json.dumps(notes), now, version, int(reviewed), cid, key),
        )
        db.execute(
            "INSERT OR REPLACE INTO report_reading VALUES(?,?)",
            (key, _report_stamp(db, cid, analysis, notes)),
        )
    item = {
        "id": key,
        "created": row["created"],
        "updated": updated,
        "version": version,
        "reviewed": reviewed,
        "packet": packet,
        "collection": collection,
        "analysis": analysis,
        "notes": notes,
    }
    item["text"] = report_text(case["name"], item)
    return item
