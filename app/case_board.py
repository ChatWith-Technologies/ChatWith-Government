"""Private case chronology and user findings. All calls use the case writer transaction."""

import json
import uuid

from app import case_brief
from app.case_dates import period
from engine.runtime.runner import sha256_file
from graph import explorer
from sources.live_api import canonicalize_entity_id, has_complete_four_part_evidence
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


def aggregate_path_state(steps):
    """Single source of truth for combined path evidence_state across refreshes, partial failures, and reads."""
    valid_steps = [s for s in (steps or []) if isinstance(s, dict)]
    if not valid_steps:
        return "unconfirmed"
    states = [str(s.get("evidence_state") or "possible").strip().lower() for s in valid_steps]
    if any(st in ("excluded", "rejected", "disproved") for st in states):
        return "excluded"
    if any(
        st == "unconfirmed" or s.get("needs_review") or s.get("disputed")
        for st, s in zip(states, valid_steps)
    ):
        return "unconfirmed"
    if all(st == "verified" for st in states):
        return "verified"
    return "possible"


def board(db, cid, graph, live_explorer=None):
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
            raw_steps = item.get("steps") or []
            steps = []
            for stp in raw_steps:
                if not isinstance(stp, dict):
                    continue
                ns = dict(stp)
                if live_explorer is not None:
                    ss = canonicalize_entity_id((ns.get("source_node") or {}).get("id") or (ns.get("from") or {}).get("id") or "")
                    sd = canonicalize_entity_id((ns.get("target_node") or {}).get("id") or (ns.get("to") or {}).get("id") or "")
                    sr = str(ns.get("relation") or "").strip()
                    se = str(ns.get("edge_id") or "").strip()
                    if ss and sd and sr:
                        cinfo = live_explorer.assess_saved_pin_integrity(ss, sd, sr, se, ns)
                        if cinfo is not None:
                            cur_s = str(ns.get("evidence_state") or "").strip().lower()
                            if cur_s != "excluded" or cinfo[0] == "excluded":
                                ns["evidence_state"] = cinfo[0]
                                ns["review_reason"] = cinfo[1]
                            ns["needs_review"] = True
                steps.append(ns)
            step_dates = [
                str(s.get("date") or "").strip()
                for s in steps
                if isinstance(s, dict) and str(s.get("date") or "").strip()
            ]
            raw_path_state = aggregate_path_state(steps) if steps else str(item.get("evidence_state") or "possible").strip().lower()
            item_state = str(item.get("evidence_state") or "").strip().lower()
            if item_state in ("excluded", "rejected", "disproved"):
                raw_path_state = "excluded"
            elif item_state == "unconfirmed" and raw_path_state != "excluded":
                raw_path_state = "unconfirmed"
            path_needs_review = bool(
                item.get("needs_review")
                or raw_path_state in ("excluded", "rejected", "disproved", "unconfirmed")
                or any(s.get("needs_review") or s.get("disputed") for s in steps)
            )
            path_review_reason = str(item.get("review_reason") or "").strip() or next(
                (str(s.get("review_reason") or "").strip() for s in steps if str(s.get("review_reason") or "").strip()),
                "",
            )
            path_key = json.dumps(["path", row["id"]])
            events[path_key] = {
                "kind": "path",
                "pin": row["id"],
                "contextOnly": True,
                "evidence_state": raw_path_state or "possible",
                "needs_review": path_needs_review,
                **({"review_reason": path_review_reason} if path_review_reason else {}),
                **({"evidence_changed": True} if item.get("evidence_changed") else {}),
                "path": {
                    "start": item.get("start") or (steps[0]["from"] if steps else {}),
                    "end": item.get("end") or (steps[-1]["to"] if steps else {}),
                    "intermediates": item.get("intermediates") or [],
                    "steps": steps,
                    "hopCount": len(steps),
                    "date": step_dates[0] if step_dates else "",
                    "evidence_state": raw_path_state or "possible",
                    "needs_review": path_needs_review,
                    **({"review_reason": path_review_reason} if path_review_reason else {}),
                },
            }
        else:
            ev_item = dict(item, pin=row["id"])
            if live_explorer is not None and row["kind"] == "pin":
                edge_o = ev_item.get("edge") if isinstance(ev_item.get("edge"), dict) else {}
                sn = ev_item.get("source_node") or edge_o.get("source_node")
                tn = ev_item.get("target_node") or edge_o.get("target_node")
                p_src = canonicalize_entity_id(sn.get("id")) if isinstance(sn, dict) else ""
                p_dst = canonicalize_entity_id(tn.get("id")) if isinstance(tn, dict) else ""
                if not (p_src and p_dst):
                    cn = ev_item.get("center")
                    pn = edge_o.get("peer")
                    c_id = canonicalize_entity_id(cn.get("id")) if isinstance(cn, dict) else ""
                    p_id = canonicalize_entity_id(pn.get("id")) if isinstance(pn, dict) else ""
                    if c_id and p_id:
                        p_src, p_dst = (c_id, p_id) if edge_o.get("outgoing", True) else (p_id, c_id)
                p_rel = str(edge_o.get("relation") or "").strip()
                p_eid = str(edge_o.get("edge_id") or "").strip()
                if p_src and p_dst and p_rel:
                    cinfo = live_explorer.assess_saved_pin_integrity(p_src, p_dst, p_rel, p_eid, edge_o)
                    if cinfo is not None:
                        updated_e = dict(edge_o)
                        cur_s = str(updated_e.get("evidence_state") or "").strip().lower()
                        if cur_s != "excluded" or cinfo[0] == "excluded":
                            updated_e["evidence_state"] = cinfo[0]
                            ev_item["review_reason"] = cinfo[1]
                        ev_item["edge"] = updated_e
                        ev_item["needs_review"] = True
            events[row["token"]] = ev_item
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


def citations(db, cid, body, get_store, live_explorer=None):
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
            edge_obj = item.get("edge") if isinstance(item.get("edge"), dict) else {}
            is_live_pin = (
                "evidence_state" in edge_obj
                or "source_node" in item
                or "is_direct" in edge_obj
                or "hop" in edge_obj
            )
            if (item.get("needs_review") or item.get("disputed") or edge_obj.get("disputed") or edge_obj.get("needs_review")) and role == "supports":
                raise ValueError(
                    "This pinned connection requires human review or is disputed before it can support a finding. Resolve the pin or cite it as context."
                )
            ev_state = str(edge_obj.get("evidence_state") or "").strip().lower()
            if ev_state in ("excluded", "rejected", "disproved") and role == "supports":
                raise ValueError(
                    "An excluded connection cannot support a finding. Cite it only as context or a challenge."
                )
            if is_live_pin and ev_state != "verified" and role == "supports":
                raise ValueError(
                    "Only explicitly verified live connections can support a finding. Cite unverified or pending records as context."
                )
            if is_live_pin and role == "supports":
                has_bad_hop = "hop" in edge_obj and (
                    type(edge_obj.get("hop")) is not int or edge_obj.get("hop") != 1
                )
                has_bad_direct = "is_direct" in edge_obj and edge_obj.get("is_direct") is not True
                if (
                    has_bad_direct
                    or edge_obj.get("chain")
                    or item.get("path")
                    or has_bad_hop
                ):
                    raise ValueError(
                        "An indirect or multi-hop connection cannot directly support a finding. Cite each direct hop separately or cite the path as context."
                    )
                if not has_complete_four_part_evidence(
                    edge_obj.get("claim"),
                    edge_obj.get("date"),
                    edge_obj.get("url"),
                    edge_obj.get("limit"),
                ):
                    raise ValueError(
                        "A live connection must include a claim, a valid date or reporting period, a complete HTTPS primary source URL, and conclusion limits before supporting a finding."
                    )
                if live_explorer is not None:
                    sn = item.get("source_node") or edge_obj.get("source_node")
                    tn = item.get("target_node") or edge_obj.get("target_node")
                    p_src = canonicalize_entity_id(sn.get("id")) if isinstance(sn, dict) else ""
                    p_dst = canonicalize_entity_id(tn.get("id")) if isinstance(tn, dict) else ""
                    if not (p_src and p_dst):
                        cn = item.get("center")
                        pn = edge_obj.get("peer")
                        c_id = canonicalize_entity_id(cn.get("id")) if isinstance(cn, dict) else ""
                        p_id = canonicalize_entity_id(pn.get("id")) if isinstance(pn, dict) else ""
                        if c_id and p_id:
                            p_src, p_dst = (c_id, p_id) if edge_obj.get("outgoing", True) else (p_id, c_id)
                    p_rel = str(edge_obj.get("relation") or "").strip()
                    p_eid = str(edge_obj.get("edge_id") or "").strip()
                    if p_src and p_dst and p_rel:
                        cinfo = live_explorer.assess_saved_pin_integrity(p_src, p_dst, p_rel, p_eid, edge_obj)
                        if cinfo is not None:
                            raise ValueError(
                                f"This pinned connection has an active upstream conflict, exclusion, or receipt drift ({cinfo[0]}) "
                                "and cannot support a finding. Refresh the pin or cite it as context."
                            )
            result["sha256"] = case_brief.fingerprint(item)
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


def change(db, cid, body, now, get_store, live_explorer=None):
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
    refs = list(citations(db, cid, body, get_store, live_explorer=live_explorer))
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
