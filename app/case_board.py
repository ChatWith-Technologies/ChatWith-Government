"""Private case chronology and user findings. All calls use the case writer transaction."""

import json
import uuid

from app.case_dates import period
from engine.runtime.runner import sha256_file
from graph import explorer
from graph.company_reviews import StaleDecision

SCHEMA = """
CREATE TABLE IF NOT EXISTS finding(
 id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
 version INTEGER NOT NULL, updated TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS findings_by_case ON finding(case_id,updated);
"""


def field(obj, key, limit, required=False):
    value = obj.get(key, "")
    if (
        not isinstance(value, str)
        or len(value) > limit
        or "\0" in value
        or (required and not value.strip())
    ):
        raise ValueError("Check the " + key + " field.")
    return value.strip()


def findings(db, cid):
    for row in db.execute(
        "SELECT * FROM finding WHERE case_id=? ORDER BY updated DESC", (cid,)
    ):
        item = json.loads(row["content"])
        yield dict(
            item,
            id=row["id"],
            updated=row["updated"],
            version=row["version"],
            period=period(item["date"]),
        )


def check_removal(db, cid, kind, key):
    for f in findings(db, cid):
        if any(r["kind"] == kind and r["id"] == key for r in f["sources"]):
            raise ValueError(
                "This record is cited. Edit the finding first to remove its citation. Finding title is "
                + f["title"]
            )


def pin_token(a, b, relation):
    return json.dumps([sorted((a, b)), relation])


def board(db, cid, graph):
    """Use the existing graph directions and pinned receipts, once per connection."""
    events = {}
    companies = []
    for row in db.execute(
        "SELECT * FROM entry WHERE case_id=? AND kind IN ('pin','company','history','path') ORDER BY added DESC",
        (cid,),
    ):
        item = json.loads(row["content"])
        if row["kind"] == "company":
            companies.append(item["center"])
        elif row["kind"] == "path":
            # Keep every saved multi-hop path as its own independent context-only
            # citation entry on the board so pinning either or both direct hops
            # separately never drops or shadows the saved path citation.
            steps = item.get("steps") or []
            step_dates = [
                str(s.get("date") or "").strip()
                for s in steps
                if isinstance(s, dict) and str(s.get("date") or "").strip()
            ]
            path_key = json.dumps(["path", row["id"]])
            events[path_key] = {
                "kind": "path",
                "pin": row["id"],
                "contextOnly": True,
                "path": {
                    "start": item.get("start") or (steps[0]["from"] if steps else {}),
                    "end": item.get("end") or (steps[-1]["to"] if steps else {}),
                    "intermediates": item.get("intermediates") or [],
                    "steps": steps,
                    "hopCount": len(steps),
                    "date": step_dates[0] if step_dates else "",
                },
            }
        else:
            events[row["token"]] = dict(item, pin=row["id"])
    if graph is not None and graph.is_file():
        with explorer._open(graph) as src:
            for center in companies:
                for row in src.execute(
                    """SELECT d.*,n.* FROM directions d JOIN node n ON n.id=d.other
                        WHERE d.root=? ORDER BY d.stamp,d.other,d.rel""",
                    (center["id"],),
                ):
                    token = pin_token(center["id"], row["other"], row["rel"])
                    if token not in events:
                        events[token] = {
                            "center": center,
                            "edge": explorer._edge(row),
                            "pin": "",
                        }
    for item in events.values():
        dated = item.get("record") or item.get("path") or item["edge"]
        item["period"] = period(dated["date"])
    # Keep ties stable when a record from the middle of a reporting period is pinned.
    return {
        "events": [events[k] for k in sorted(events)],
        "findings": list(findings(db, cid)),
    }


def citations(db, cid, body, get_store):
    refs = body.get("sources", [])
    if not isinstance(refs, list) or len(refs) > 100:
        raise ValueError("Choose up to 100 records.")
    used = set()
    for ref in refs:
        if not isinstance(ref, dict) or not ref:
            raise ValueError("Select a record in this case.")
        kind = field(ref, "kind", 16, True)
        key = field(ref, "id", 120, True)
        role = field(ref, "role", 20, True)
        if role not in ("supports", "challenges", "context") or (kind, key) in used:
            raise ValueError("Choose one role per record.")
        used.add((kind, key))
        result = {
            "id": key,
            "kind": kind,
            "role": role,
            "locator": field(ref, "locator", 320),
        }
        if kind == "pin":
            row = db.execute(
                "SELECT kind, content FROM entry WHERE case_id=? AND kind IN ('pin','history','path') AND id=?",
                (cid, key),
            ).fetchone()
            if not row:
                raise ValueError("Choose a pinned connection in this case.")
            entry_kind, raw_content = row[0], row[1]
            item = json.loads(raw_content)
            if entry_kind == "path" and role != "context":
                raise ValueError(
                    "A multi-hop path can only provide context. Pin and cite each direct hop to support a finding."
                )
            lead = (
                item.get("edge", {}).get("relation") in ("parent", "ultimate")
                or item.get("record", {}).get("kind") == "gleif"
            )
            if (
                item.get("record", {}).get("kind") == "ptr"
                or item.get("record", {}).get("contextOnly")
            ) and role != "context":
                raise ValueError("A ticker match can only give context.")
            if lead and role != "context":
                raise ValueError(
                    "An unreviewed consolidation lead can only give context."
                )
        elif kind == "document":
            store = get_store()
            doc = next((d for d in store._docs if d.doc_id == key), None)
            if (
                not doc
                or doc.sha256 != ref.get("sha256")
                or sha256_file(store._stored_path(key, doc.filename))
                != (doc.sha256, doc.byte_length)
            ):
                raise ValueError("Check the original document in this case.")
            result["sha256"] = doc.sha256
        else:
            raise ValueError("Use a pinned record or a case document.")
        yield result


def change(db, cid, body, now, get_store):
    remove = body["action"] == "removeFinding"
    key = field(body, "id", 64, remove)
    version = body.get("version", 0)
    if type(version) != int:
        raise ValueError("Invalid finding version.")
    if key:
        row = db.execute(
            "SELECT version FROM finding WHERE case_id=? AND id=?", (cid, key)
        ).fetchone()
        if row is None or row[0] != version:
            raise StaleDecision(
                "Finding changed or no longer available. Copy your edits and reload the case."
            )
    elif version:
        raise StaleDecision("Reload the case before saving.")
    if remove:
        db.execute("DELETE FROM finding WHERE case_id=? AND id=?", (cid, key))
        return {"removed": True}
    title = field(body, "title", 180, True)
    status = field(body, "status", 24, True)
    date = field(body, "date", 28)
    if date and not period(date)["start"]:
        raise ValueError("Choose a valid date or leave the date unknown.")
    if status not in ("question", "draft", "checked"):
        raise ValueError("Choose a finding status.")
    refs = list(citations(db, cid, body, get_store))
    if status != "question" and not refs:
        raise ValueError("Cite a record or save this as an open question.")
    if status == "checked" and not any(ref["role"] == "supports" for ref in refs):
        raise ValueError("Add a supporting record before marking this checked.")
    content = json.dumps(
        {
            "title": title,
            "date": date,
            "status": status,
            "notes": field(body, "notes", 12000),
            "sources": refs,
        }
    )
    if key:
        db.execute(
            "UPDATE finding SET version=version+1,updated=?,content=? WHERE case_id=? AND id=?",
            (now, content, cid, key),
        )
    else:
        key = uuid.uuid4().hex
        db.execute("INSERT INTO finding VALUES(?,?,1,?,?)", (key, cid, now, content))
    return {"id": key, "version": version + 1}
