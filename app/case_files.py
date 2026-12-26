"""Local case files. Only the case ledger and per-case document stores are writable."""

import base64
import binascii
import json
import math
import re
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app import (
    case_board,
    case_brief,
    case_leads,
    case_reports,
    company_history,
    evidence_analysis,
    lead_watches,
    morning,
)
from engine.runtime.runner import sha256_file
from graph import explorer
from graph.company_reviews import KINDS, StaleDecision
from graph.company_reviews import respond as review
from graph.live_adapter import (
    LIVE_ENTITY_KINDS,
    LIVE_SNAPSHOT_ID,
    LiveApiUnavailable,
    LiveEdgeAmbiguousError,
    LiveEdgeNotConfirmedError,
)
from sources.live_api import canonicalize_entity_id
from research.byod import PrivateBYODWorkspace

MAX_FILE = 20 * 1024 * 1024
FORMATS = {
    ".pdf",
    ".txt",
    ".md",
    ".csv",
    ".tsv",
    ".json",
    ".xlsx",
    ".docx",
    ".jpg",
    ".jpeg",
    ".png",
}


def text(body, field, limit=120, required=True):
    value = body.get(field, "")
    if (
        not isinstance(value, str)
        or len(value) > limit
        or "\0" in value
        or (required and not value.strip())
    ):
        raise ValueError("Check the " + field + " field.")
    return value


def node(db, uid):
    row = db.execute("SELECT * FROM node WHERE id=?", (uid,)).fetchone()
    if row is None:
        raise ValueError("Record missing from this snapshot.")
    return dict(row)


def edge(db, uid, item):
    # The browser supplies keys only. Fetch the direction, date and evidence here.
    row = db.execute(
        """SELECT d.*, n.* FROM directions d JOIN node n ON n.id=d.other
                      WHERE d.root=? AND d.other=? AND d.rel=?""",
        (uid, text(item, "peer"), text(item, "relation")),
    ).fetchone()
    if row is None:
        raise ValueError("Connection missing from this snapshot.")
    return explorer._edge(row)


def view(db, state):
    def number(obj, k, lo, hi, kind=int):
        x = obj.get(k, 0)
        if (
            type(x) not in ((int,) if kind is int else (float, int))
            or not lo <= x <= hi
            or not math.isfinite(x)
        ):
            raise ValueError("Invalid map position.")
        return x

    def group(rows, ancestors):
        if not isinstance(rows, list) or len(ancestors) > 80:
            raise ValueError("Invalid branch selection.")
        out = []
        for row in rows:
            if not isinstance(row, dict) or row.get("peer") in ancestors:
                raise ValueError("Invalid branch.")
            e = edge(db, ancestors[-1], row)
            out.append(
                {
                    "edge": e,
                    "shown": number(row, "shown", 1, 1000000),
                    "offset": number(row, "offset", 0, e["peer"]["degree"]),
                    "children": group(
                        row.get("children", []), ancestors + [e["peer"]["id"]]
                    ),
                }
            )
        return out

    if not isinstance(state, dict) or state.get("mode") not in (
        "map",
        "branches",
        "list",
    ):
        raise ValueError("Choose a map view.")
    center = node(db, text(state, "id"))
    trail = state.get("trail", [])
    if not isinstance(trail, list) or any(not isinstance(k, str) for k in trail):
        raise ValueError("Invalid trail.")
    return {
        "center": center,
        "mode": state["mode"],
        "trail": [node(db, k) for k in trail],
        "within": text(state, "within", 100, False),
        "relation": text(state, "relation", 120, False),
        "offset": number(state, "offset", 0, 1000000),
        "branches": group(state.get("branches", []), [center["id"]]),
        **{
            k: number(state, k, -1000000, 1000000, float)
            for k in ("x", "y", "zoom", "left", "top")
        },
    }


def _documents(store, action, body):
    def info(d):
        return {
            "id": d.doc_id,
            "name": d.filename,
            "size": d.byte_length,
            "sha256": d.sha256,
            "date": d.ingested_at,
            "partial": bool(d.extraction_failures),
        }

    if action == "documents":
        q = text(body, "query", 200, False).strip()
        found = {r["doc_id"] for r in store.search_private_documents(q)} if q else set()
        return {
            "documents": [
                info(d)
                for d in reversed(store._docs)
                if not q or d.doc_id in found or q.casefold() in d.filename.casefold()
            ]
        }
    if action == "upload":
        name = text(body, "name", 140)
        if (
            re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or name != name.strip(" .")
            or Path(name).suffix.lower() not in FORMATS
            or re.match(r"^(CON|PRN|AUX|NUL|COM\d|LPT\d)\.", name, re.IGNORECASE)
        ):
            raise ValueError("Choose a supported file with a plain filename.")
        try:
            content = base64.b64decode(
                text(body, "content", 4 * ((MAX_FILE + 2) // 3)), validate=True
            )
        except binascii.Error:
            raise ValueError("The selected file could not be read.") from None
        if len(content) > MAX_FILE:
            raise ValueError("Choose a file of 20 MB or less.")
        before = len(store._docs)
        with tempfile.TemporaryDirectory(dir=store.root) as tmp:
            path = Path(tmp) / name
            path.write_bytes(content)
            if path.suffix.lower() == ".xlsx":
                with zipfile.ZipFile(path) as z:
                    if sum(i.file_size for i in z.infolist()) > 64 * 1024 * 1024:
                        raise ValueError(
                            "This spreadsheet is too large to extract locally."
                        )
            doc = store.ingest_file(path)
        return {"document": info(doc), "duplicate": before == len(store._docs)}
    did = text(body, "document")
    doc = next((d for d in store._docs if d.doc_id == did), None)
    if not doc:
        raise ValueError("Document missing from this case.")
    if action == "removeDocument":
        if text(body, "sha256") != doc.sha256:
            raise StaleDecision("Document changed. Refresh the case.")
        store.delete_document(did)
        return {"removed": True}
    path = store._stored_path(did, doc.filename)
    if sha256_file(path) != (doc.sha256, doc.byte_length):
        raise ValueError("Stored file failed the original receipt check.")
    if action == "preview":
        content = store._text_by_doc[did]
        return {"text": content[:80000], "truncated": len(content) > 80000}
    return {
        "name": doc.filename,
        "content": base64.b64encode(path.read_bytes()).decode("ascii"),
    }


def _live_view(live_explorer, state):
    def number(obj, k, lo, hi, kind=int):
        x = obj.get(k, 0)
        if (
            type(x) not in ((int,) if kind is int else (float, int))
            or not lo <= x <= hi
            or not math.isfinite(x)
        ):
            raise ValueError("Invalid map position.")
        return x

    def group(rows, ancestors):
        if not isinstance(rows, list) or len(ancestors) > 80:
            raise ValueError("Invalid branch selection.")
        out = []
        for row in rows:
            if not isinstance(row, dict) or row.get("peer") in ancestors:
                raise ValueError("Invalid branch.")
            e = live_explorer.verify_edge(
                ancestors[-1],
                text(row, "peer"),
                text(row, "relation"),
                outgoing=row.get("outgoing") if isinstance(row.get("outgoing"), bool) else None,
                edge_id=str(row.get("edge_id") or "").strip() or None,
            )
            peer_deg = e["peer"].get("degree")
            max_off = peer_deg if isinstance(peer_deg, int) and peer_deg >= 0 else 1000000
            out.append(
                {
                    "edge": e,
                    "shown": number(row, "shown", 1, 1000000),
                    "offset": number(row, "offset", 0, max_off),
                    "children": group(
                        row.get("children", []), ancestors + [e["peer"]["id"]]
                    ),
                }
            )
        return out

    if not isinstance(state, dict) or state.get("mode") not in (
        "map",
        "branches",
        "list",
    ):
        raise ValueError("Choose a map view.")
    center = live_explorer.get_node(text(state, "id"))
    trail = state.get("trail", [])
    if not isinstance(trail, list) or any(not isinstance(k, str) for k in trail):
        raise ValueError("Invalid trail.")
    return {
        "center": center,
        "mode": state["mode"],
        "trail": [live_explorer.get_node(k) for k in trail],
        "within": text(state, "within", 100, False),
        "relation": text(state, "relation", 120, False),
        "offset": number(state, "offset", 0, 1000000),
        "branches": group(state.get("branches", []), [center["id"]]),
        **{
            k: number(state, k, -1000000, 1000000, float)
            for k in ("x", "y", "zoom", "left", "top")
        },
    }


class CaseFiles:
    def __init__(self, folder, *, live_explorer=None, live_reviews=None):
        self.folder = Path(folder)
        self.graph = self.folder / "connections.sqlite"
        self.live_explorer = live_explorer
        self.live_reviews = live_reviews
        self.last_store = None

    def respond(self, body):
        action = text(body, "action")
        live_mode = (not self.graph.is_file()) and (self.live_explorer is not None)
        if not self.graph.is_file() and not live_mode:
            raise ValueError(
                "Open Case files in a workspace with a local connection index."
            )
        snapshot = LIVE_SNAPSHOT_ID if live_mode else explorer.metadata(self.graph)["sha256"]
        with closing(
            sqlite3.connect(self.folder / "case-files.sqlite", timeout=20)
        ) as db:
            db.row_factory = sqlite3.Row
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS cases(
                  id TEXT PRIMARY KEY, name TEXT NOT NULL, notes TEXT DEFAULT '', version INTEGER DEFAULT 0,
                  updated TEXT NOT NULL, snapshot TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS entry(
                  id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), kind TEXT NOT NULL,
                  token TEXT NOT NULL, content TEXT NOT NULL, added TEXT NOT NULL,
                  UNIQUE(case_id,kind,token));
            """
                + case_board.SCHEMA
                + case_leads.SCHEMA
                + lead_watches.SCHEMA
                + case_brief.SCHEMA
                + case_reports.SCHEMA
            )
            # One local writer also serializes BYOD manifest changes across app instances.
            if action == "morning":
                db.execute("BEGIN")
                return morning.overview(db, self.graph, snapshot, body)
            db.execute("BEGIN IMMEDIATE")
            if action == "list":
                rows = db.execute(
                    "SELECT id,name,updated FROM cases WHERE snapshot=? ORDER BY updated DESC",
                    (snapshot,),
                )
                out = {
                    "cases": [dict(r) for r in rows],
                    "refresh": case_brief.status(db, snapshot),
                }
                if live_mode:
                    out["mode"] = "live_public_api"
                    out["apiTier"] = self.live_explorer.api.tier_info()
                return out
            now = datetime.now(UTC).isoformat()
            if action == "create":
                cid = uuid.uuid4().hex
                db.execute(
                    "INSERT INTO cases(id,name,snapshot,updated) VALUES(?,?,?,?)",
                    (cid, text(body, "name").strip(), snapshot, now),
                )
            else:
                cid = text(body, "case")
            case = db.execute(
                "SELECT * FROM cases WHERE id=? AND snapshot=?", (cid, snapshot)
            ).fetchone()
            if not case:
                raise ValueError("Case unavailable for this data snapshot.")

            def document_store():
                store = self.last_store
                if (
                    not store
                    or store.workspace_id != cid
                    or store._revision() != store._manifest_revision
                ):
                    store = PrivateBYODWorkspace(
                        self.folder / "case-documents", workspace_id=cid
                    )
                    self.last_store = store
                return store

            def _sync_live_case_integrity() -> None:
                """Sync ALL saved live pins, citing findings, and citing reviewed reports against current live_conflict/cache."""
                if self.live_explorer is None:
                    return
                changed_any = False
                for prow in db.execute(
                    "SELECT id, content, added FROM entry WHERE case_id=? AND kind='pin'",
                    (cid,),
                ).fetchall():
                    pc = json.loads(prow["content"])
                    pe = pc.get("edge") if isinstance(pc.get("edge"), dict) else {}
                    sn = pc.get("source_node") or pe.get("source_node")
                    tn = pc.get("target_node") or pe.get("target_node")
                    p_src = canonicalize_entity_id(sn.get("id")) if isinstance(sn, dict) else ""
                    p_dst = canonicalize_entity_id(tn.get("id")) if isinstance(tn, dict) else ""
                    if not (p_src and p_dst):
                        cn = pc.get("center")
                        pn = pe.get("peer")
                        c_id = canonicalize_entity_id(cn.get("id")) if isinstance(cn, dict) else ""
                        p_id = canonicalize_entity_id(pn.get("id")) if isinstance(pn, dict) else ""
                        if c_id and p_id and isinstance(pe.get("outgoing"), bool):
                            p_src, p_dst = (c_id, p_id) if pe["outgoing"] else (p_id, c_id)
                    p_rel = str(pe.get("relation") or "").strip()
                    p_eid = str(pe.get("edge_id") or "").strip()
                    if not (p_src and p_dst and p_rel):
                        continue
                    issue = self.live_explorer.assess_saved_pin_integrity(p_src, p_dst, p_rel, p_eid, pe)
                    if issue is None:
                        continue
                    target_st, reason = issue
                    cur_st = str(pe.get("evidence_state") or "").strip().lower()
                    eff_st = "excluded" if (cur_st == "excluded" or target_st == "excluded") else target_st
                    if not pc.get("needs_review") or cur_st != eff_st:
                        prior_r = list(pc.get("previous_receipts") or [])
                        prior_r.append(
                            {
                                "recorded_at": prow["added"],
                                "evidence_state": pe.get("evidence_state"),
                                "edge_id": pe.get("edge_id"),
                                "date": pe.get("date"),
                                "claim": pe.get("claim"),
                                "url": pe.get("url"),
                                "limit": pe.get("limit"),
                                "proof": pe.get("proof"),
                                "attributes": pe.get("attributes"),
                            }
                        )
                        pc["previous_receipts"] = prior_r
                        pc["needs_review"] = True
                        pc["evidence_changed"] = True
                        pc["review_reason"] = reason
                        pe["evidence_state"] = eff_st
                        pc["edge"] = pe
                        db.execute(
                            "UPDATE entry SET content=?, added=? WHERE id=?",
                            (json.dumps(pc), now, prow["id"]),
                        )
                        changed_any = True
                    # Always downgrade any checked finding citing this pin as `supports`, OR as `challenges`/`context`
                    # whose cited receipt fingerprint changed (while letting a freshly checked `challenges`/`context`
                    # finding whose stored sha256 already matches the current receipt stay checked!).
                    cur_pin_fp = case_brief.fingerprint(pc)
                    for frow in db.execute(
                        "SELECT id, version, content FROM finding WHERE case_id=?",
                        (cid,),
                    ).fetchall():
                        fdata = json.loads(frow["content"])
                        must_downgrade_f = False
                        for s in (fdata.get("sources") or []):
                            if not isinstance(s, dict) or s.get("kind") != "pin" or s.get("id") != prow["id"]:
                                continue
                            s_role = str(s.get("role") or "")
                            if s_role == "supports":
                                must_downgrade_f = True
                                break
                            if s_role in ("challenges", "context"):
                                s_fp = s.get("sha256")
                                if not s_fp or s_fp != cur_pin_fp:
                                    must_downgrade_f = True
                                    break
                        if must_downgrade_f and (fdata.get("status") == "checked" or not fdata.get("needs_review")):
                            fdata["needs_review"] = True
                            fdata["review_reason"] = reason
                            if fdata.get("status") == "checked":
                                fdata["status"] = "draft"
                            db.execute(
                                "UPDATE finding SET version=version+1, updated=?, content=? WHERE case_id=? AND id=?",
                                (now, json.dumps(fdata), cid, frow["id"]),
                            )
                            changed_any = True
                    # Un-review any case_report whose cited pin receipt fingerprint changed OR whose
                    # supporting citation is now blocked — while allowing a freshly reviewed `challenges`
                    # assessment whose stored sha256 already matches the current excluded receipt!
                    for rrow in db.execute(
                        "SELECT id, notes FROM case_report WHERE case_id=? AND reviewed=1",
                        (cid,),
                    ).fetchall():
                        rnotes = json.loads(rrow["notes"] or "{}")
                        must_unreview = False
                        for ans in (rnotes.get("answers") or {}).values():
                            if not isinstance(ans, dict):
                                continue
                            rsrc = ans.get("source")
                            if not isinstance(rsrc, dict) or rsrc.get("kind") != "pin" or rsrc.get("id") != prow["id"]:
                                continue
                            outcome = str(ans.get("outcome") or "")
                            saved_fp = rsrc.get("sha256")
                            if outcome == "supports" or (not saved_fp or saved_fp != cur_pin_fp):
                                must_unreview = True
                                break
                        if must_unreview:
                            db.execute(
                                "UPDATE case_report SET reviewed=0, version=version+1, updated=? WHERE case_id=? AND id=?",
                                (now, cid, rrow["id"]),
                            )
                            changed_any = True

                # Also sync ALL saved `kind='path'` entries against current live_conflict / receipt drift
                # so open, entry, and board always return identical evidence states with preserved history!
                for path_row in db.execute(
                    "SELECT id, content, added FROM entry WHERE case_id=? AND kind='path'",
                    (cid,),
                ).fetchall():
                    pobj = json.loads(path_row["content"])
                    prev_steps = pobj.get("steps") or []
                    if not prev_steps:
                        continue
                    synced_steps = []
                    step_changed = False
                    first_reason = str(pobj.get("review_reason") or "").strip()
                    for stp in prev_steps:
                        if not isinstance(stp, dict):
                            continue
                        ns = dict(stp)
                        ss = canonicalize_entity_id((ns.get("source_node") or {}).get("id") or (ns.get("from") or {}).get("id") or "")
                        sd = canonicalize_entity_id((ns.get("target_node") or {}).get("id") or (ns.get("to") or {}).get("id") or "")
                        sr = str(ns.get("relation") or "").strip()
                        se = str(ns.get("edge_id") or "").strip()
                        if ss and sd and sr:
                            issue = self.live_explorer.assess_saved_pin_integrity(ss, sd, sr, se, ns)
                            if issue is not None:
                                cur_s = str(ns.get("evidence_state") or "").strip().lower()
                                eff_s = "excluded" if (cur_s == "excluded" or issue[0] == "excluded") else issue[0]
                                if cur_s != eff_s or not ns.get("needs_review"):
                                    ns["evidence_state"] = eff_s
                                    ns["needs_review"] = True
                                    ns["review_reason"] = issue[1]
                                    step_changed = True
                                if not first_reason:
                                    first_reason = issue[1]
                        synced_steps.append(ns)
                    new_agg = case_board.aggregate_path_state(synced_steps)
                    cur_agg = str(pobj.get("evidence_state") or "").strip().lower()
                    if step_changed or new_agg != cur_agg:
                        prior_hist = list(pobj.get("previous_steps") or [])
                        prior_hist.append(
                            {
                                "recorded_at": path_row["added"],
                                "evidence_state": pobj.get("evidence_state"),
                                "steps": prev_steps,
                            }
                        )
                        pobj["previous_steps"] = prior_hist
                        pobj["steps"] = synced_steps
                        pobj["evidence_state"] = new_agg
                        if new_agg in ("excluded", "unconfirmed"):
                            pobj["needs_review"] = True
                        pobj["evidence_changed"] = True
                        if first_reason:
                            pobj["review_reason"] = first_reason
                        db.execute(
                            "UPDATE entry SET content=?, added=? WHERE id=?",
                            (json.dumps(pobj), now, path_row["id"]),
                        )
                        changed_any = True

                # Finally, downgrade any checked finding whose cited pin/path receipt fingerprint changed
                # (including saved `kind='path'` context citations updated above or refreshed in place)
                # and un-review any reviewed case_report whose cited pin/path receipt fingerprint changed!
                for frow in db.execute(
                    "SELECT id, version, content FROM finding WHERE case_id=?",
                    (cid,),
                ).fetchall():
                    fdata = json.loads(frow["content"])
                    stale_f = False
                    for s in (fdata.get("sources") or []):
                        if not isinstance(s, dict) or s.get("kind") != "pin":
                            continue
                        s_fp = s.get("sha256")
                        if not s_fp:
                            continue
                        erow = db.execute(
                            "SELECT content FROM entry WHERE case_id=? AND id=?",
                            (cid, s.get("id")),
                        ).fetchone()
                        if erow is None or case_brief.fingerprint(json.loads(erow[0])) != s_fp:
                            stale_f = True
                            break
                    if stale_f and (fdata.get("status") == "checked" or not fdata.get("needs_review")):
                        fdata["needs_review"] = True
                        fdata["review_reason"] = (
                            fdata.get("review_reason")
                            or "Cited connection or path receipt changed in the latest public records; review before keeping checked."
                        )
                        if fdata.get("status") == "checked":
                            fdata["status"] = "draft"
                        db.execute(
                            "UPDATE finding SET version=version+1, updated=?, content=? WHERE case_id=? AND id=?",
                            (now, json.dumps(fdata), cid, frow["id"]),
                        )
                        changed_any = True
                for rrow in db.execute(
                    "SELECT id, notes FROM case_report WHERE case_id=? AND reviewed=1",
                    (cid,),
                ).fetchall():
                    rnotes = json.loads(rrow["notes"] or "{}")
                    if case_reports._cited_pins_changed(db, cid, rnotes):
                        db.execute(
                            "UPDATE case_report SET reviewed=0, version=version+1, updated=? WHERE case_id=? AND id=?",
                            (now, cid, rrow["id"]),
                        )
                        changed_any = True

                if changed_any:
                    db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                    db.commit()

            if live_mode and action in (
                "open",
                "entry",
                "board",
                "saveFinding",
                "reports",
                "report",
                "saveReport",
                "reviewReport",
                "collectReport",
                "startDocumentReport",
            ):
                _sync_live_case_integrity()

            if action == "reports":
                return case_reports.index(db, cid)
            if action in ("report", "saveReport", "reviewReport", "collectReport"):
                result = case_reports.open_report(
                    db,
                    case,
                    body,
                    now,
                    document_store,
                    self.graph,
                    live_explorer=self.live_explorer,
                )
                db.commit()
                return result
            if action == "startDocumentReport":
                if not document_store()._docs:
                    raise ValueError("Add a document to this case first.")
                key = case_reports.start(
                    db,
                    cid,
                    evidence_analysis.document_packet(),
                    now,
                    self.graph,
                    snapshot,
                )
                result = case_reports.open_report(
                    db,
                    case,
                    {"action": "report", "id": key},
                    now,
                    document_store,
                    self.graph,
                    live_explorer=self.live_explorer,
                )
                db.commit()
                return result
            if live_mode and action in (
                "history",
                "leads",
                "reviewLead",
                "startReport",
                "briefing",
                "prepareBriefing",
                "addWatch",
                "stopWatch",
                "checkWatches",
                "readWatch",
            ):
                raise ValueError(
                    "This timeline uses optional local archive indexes (history.sqlite / congress.sqlite). "
                    "Overview, Live Connections, Documents, Evidence Board, and Document Reports work with zero local archives."
                )
            if action == "startReport" and body.get("day"):
                packet = case_reports.from_brief(db, cid, snapshot, body)
                key = case_reports.start(db, cid, packet, now, self.graph, snapshot)
                result = case_reports.open_report(
                    db,
                    case,
                    {"action": "report", "id": key},
                    now,
                    document_store,
                    self.graph,
                )
                db.commit()
                return result
            if action in ("briefing", "prepareBriefing"):
                if action == "prepareBriefing":

                    def screen(profile):
                        return company_history.query(
                            db,
                            cid,
                            self.graph,
                            snapshot,
                            {"activity": True, "approved": profile["approved"]},
                            screening=profile,
                        )

                    case_brief.save(db, cid, screen, now)
                    db.commit()
                return case_brief.read(db, cid, snapshot, body)

            if action in ("addWatch", "stopWatch", "checkWatches", "readWatch"):

                def scan(settings):
                    return company_history.query(
                        db,
                        cid,
                        self.graph,
                        snapshot,
                        {"activity": True, "approved": settings["approved"]},
                        screening={**settings, "action": "watchSnapshot"},
                    )

                result = lead_watches.manage(db, cid, body, scan)
                db.commit()
                return result
            if action in ("leads", "reviewLead", "startReport"):
                if body.get("watch"):
                    body = {
                        **body,
                        **lead_watches.settings(lead_watches.find(db, cid, body)),
                    }
                filters = {
                    "activity": True,
                    "company": text(body, "company", 120, False),
                    "approved": body.get("approved") is True,
                }
                result = company_history.query(
                    db, cid, self.graph, snapshot, filters, screening=body
                )
                if action == "startReport":
                    key = case_reports.start(db, cid, result, now, self.graph, snapshot)
                    result = case_reports.open_report(
                        db,
                        case,
                        {"action": "report", "id": key},
                        now,
                        document_store,
                        self.graph,
                    )
                if action == "reviewLead":
                    result = case_leads.review(
                        db, cid, body, result, now, document_store
                    )
                    db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                db.commit()  # Screening can migrate pre-watch review keys.
                return result
            if action == "history":
                return company_history.query(db, cid, self.graph, snapshot, body)
            if action == "board":
                return case_board.board(db, cid, self.graph, live_explorer=self.live_explorer)
            if action in ("saveFinding", "removeFinding"):
                result = case_board.change(
                    db,
                    cid,
                    body,
                    now,
                    document_store,
                    live_explorer=self.live_explorer,
                )
                db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                db.commit()
                return result
            if action == "removeDocument":
                case_reports.check_removal(db, cid, "document", text(body, "document"))
                case_board.check_removal(db, cid, "document", text(body, "document"))
            if action in (
                "documents",
                "upload",
                "download",
                "preview",
                "removeDocument",
            ):
                store = document_store()
                try:
                    # A failed mutation can leave an incomplete in-memory copy.
                    # Force disk recovery on the next request in that case.
                    self.last_store = None
                    result = _documents(store, action, body)
                    self.last_store = store
                except OSError as exc:
                    if getattr(exc, "winerror", None) == 206:
                        raise ValueError(
                            "File path too long. Try a shorter filename."
                        ) from exc
                    raise
                except (
                    UnicodeError,
                    zipfile.BadZipFile,
                    RuntimeError,
                    IndexError,
                    KeyError,
                    TypeError,
                ) as exc:
                    raise ValueError(
                        "Document unreadable. Check the file format."
                    ) from exc
                if action in ("upload", "removeDocument"):
                    if not result.get("duplicate"):
                        # A signed-off reading cannot cover a changed document set.
                        db.execute(
                            "DELETE FROM report_reading WHERE report_id IN (SELECT id FROM case_report WHERE case_id=? AND reviewed=1)",
                            (cid,),
                        )
                        db.execute(
                            """UPDATE report_supplement SET pending=1 WHERE report_id IN
                                    (SELECT id FROM case_report WHERE case_id=? AND reviewed=1)""",
                            (cid,),
                        )
                        db.execute(
                            "UPDATE case_report SET reviewed=0,version=version+1,updated=? WHERE case_id=? AND reviewed=1",
                            (now, cid),
                        )
                    db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                db.commit()
                return result
            if action == "edit":
                if (
                    type(body.get("version")) != int
                    or body["version"] != case["version"]
                ):
                    raise StaleDecision(
                        "Another tab saved changes. Copy your edits and reload this case."
                    )
                db.execute(
                    "UPDATE cases SET name=?,notes=?,version=version+1 WHERE id=?",
                    (
                        text(body, "name").strip(),
                        text(body, "notes", 50000, False),
                        cid,
                    ),
                )
            elif action == "remove":
                case_reports.check_removal(db, cid, "pin", text(body, "entry"))
                case_board.check_removal(db, cid, "pin", text(body, "entry"))
                db.execute(
                    "DELETE FROM entry WHERE id=? AND case_id=?",
                    (text(body, "entry"), cid),
                )
            elif action == "entry":
                row = db.execute(
                    "SELECT content FROM entry WHERE case_id=? AND id=?",
                    (cid, text(body, "entry")),
                ).fetchone()
                if not row:
                    raise ValueError("Saved item unavailable.")
                return json.loads(row[0])
            elif action == "save":
                def _flag_findings_for_pin(pin_entry_id: str, reason: str) -> None:
                    for frow in db.execute(
                        "SELECT id, version, content FROM finding WHERE case_id=?",
                        (cid,),
                    ).fetchall():
                        fdata = json.loads(frow["content"])
                        cites_pin = any(
                            isinstance(s, dict)
                            and s.get("kind") == "pin"
                            and s.get("id") == pin_entry_id
                            and s.get("role") in ("supports", "challenges", "context")
                            for s in (fdata.get("sources") or [])
                        )
                        if cites_pin:
                            fdata["needs_review"] = True
                            fdata["review_reason"] = reason
                            if fdata.get("status") == "checked":
                                fdata["status"] = "draft"
                            db.execute(
                                "UPDATE finding SET version=version+1, updated=?, content=? WHERE case_id=? AND id=?",
                                (now, json.dumps(fdata), cid, frow["id"]),
                            )

                def _pin_endpoints(content_obj: dict) -> tuple[str | None, str | None]:
                    edge_o = content_obj.get("edge") if isinstance(content_obj.get("edge"), dict) else {}
                    sn = content_obj.get("source_node") or edge_o.get("source_node")
                    tn = content_obj.get("target_node") or edge_o.get("target_node")
                    s_id = canonicalize_entity_id(sn.get("id")) if isinstance(sn, dict) else ""
                    t_id = canonicalize_entity_id(tn.get("id")) if isinstance(tn, dict) else ""
                    if s_id and t_id:
                        return s_id, t_id
                    c_node = content_obj.get("center")
                    p_node = edge_o.get("peer")
                    c_id = canonicalize_entity_id(c_node.get("id")) if isinstance(c_node, dict) else ""
                    p_id = canonicalize_entity_id(p_node.get("id")) if isinstance(p_node, dict) else ""
                    out_flag = edge_o.get("outgoing")
                    if c_id and p_id and isinstance(out_flag, bool):
                        return (c_id, p_id) if out_flag else (p_id, c_id)
                    return None, None

                def _is_generated_edge_id(edge_o: dict) -> bool:
                    if "edge_id_generated" in edge_o:
                        return edge_o.get("edge_id_generated") is True
                    return str(edge_o.get("edge_id") or "").startswith("edge:")

                def _receipt_snapshot(recorded_at: str, edge_o: dict) -> dict:
                    return {
                        "recorded_at": recorded_at,
                        "evidence_state": edge_o.get("evidence_state"),
                        "edge_id": edge_o.get("edge_id"),
                        "date": edge_o.get("date"),
                        "claim": edge_o.get("claim"),
                        "url": edge_o.get("url"),
                        "limit": edge_o.get("limit"),
                        "proof": edge_o.get("proof"),
                        "attributes": edge_o.get("attributes"),
                    }

                def _mark_pin_unconfirmed(
                    entry_row: sqlite3.Row,
                    reason: str,
                    *,
                    target_state: str = "unconfirmed",
                ) -> None:
                    prev_c = json.loads(entry_row["content"])
                    prev_e = prev_c.get("edge") if isinstance(prev_c.get("edge"), dict) else {}
                    cur_st = str(prev_e.get("evidence_state") or "").strip().lower()
                    eff_target = "excluded" if (cur_st == "excluded" or target_state == "excluded") else target_state
                    # Idempotent guard: if this pin is already marked with the same terminal/unconfirmed state
                    # and pending review, do NOT duplicate receipt history or churn citation fingerprints!
                    if cur_st == eff_target and bool(prev_c.get("needs_review")):
                        if self.live_explorer is not None:
                            ep_s, ep_t = _pin_endpoints(prev_c)
                            rel_u = str(prev_e.get("relation") or "")
                            eid_u = str(prev_e.get("edge_id") or "") or None
                            if ep_s and ep_t and rel_u:
                                self.live_explorer.evict_cached_edge(ep_s, ep_t, rel_u, edge_id=eid_u)
                        return
                    prior_r = list(prev_c.get("previous_receipts") or [])
                    prior_r.append(_receipt_snapshot(entry_row["added"], prev_e))
                    prev_c["previous_receipts"] = prior_r
                    prev_c["needs_review"] = True
                    prev_c["evidence_changed"] = True
                    prev_c["review_reason"] = reason
                    if isinstance(prev_e, dict):
                        prev_e["evidence_state"] = eff_target
                        prev_c["edge"] = prev_e
                    db.execute(
                        "UPDATE entry SET content=?, added=? WHERE id=?",
                        (json.dumps(prev_c), now, entry_row["id"]),
                    )
                    if self.live_explorer is not None:
                        ep_s, ep_t = _pin_endpoints(prev_c)
                        rel_u = str(prev_e.get("relation") or "")
                        eid_u = str(prev_e.get("edge_id") or "") or None
                        if ep_s and ep_t and rel_u:
                            self.live_explorer.evict_cached_edge(ep_s, ep_t, rel_u, edge_id=eid_u)
                    _flag_findings_for_pin(entry_row["id"], reason)

                def _find_explicit_contradiction(
                    ep_s: str,
                    ep_t: str,
                    rel_c: str,
                    eid_c: str,
                    explicit_contradictions: list[dict] | None,
                ) -> tuple[str, str] | None:
                    pair_c = {ep_s, ep_t}
                    best: tuple[str, str] | None = None
                    for item_c in explicit_contradictions or ():
                        if str(item_c.get("relation") or "") != rel_c:
                            continue
                        if {str(item_c.get("source") or ""), str(item_c.get("target") or "")} != pair_c:
                            continue
                        ceid = str(item_c.get("edge_id") or "").strip()
                        if not ceid or not eid_c or ceid == eid_c:
                            cand_st = str(item_c.get("resolved_state") or "unconfirmed").strip().lower()
                            cand_r = str(
                                item_c.get("reason")
                                or "Pinned transaction was contradicted by upstream records; human review required."
                            )
                            if best is None or (best[0] != "excluded" and cand_st == "excluded"):
                                best = (cand_st, cand_r)
                    if self.live_explorer is not None:
                        cinfo = self.live_explorer._get_conflict_info(ep_s, ep_t, rel_c, eid_c)
                        if cinfo is not None:
                            cst = str(cinfo[0] or "unconfirmed").strip().lower()
                            if best is None or (best[0] != "excluded" and cst == "excluded"):
                                best = (cst, cinfo[1])
                    return best

                def _has_raw_direction_reversal(ep_s: str, ep_t: str, rel_c: str, eid_c: str) -> tuple[bool, str]:
                    if not eid_c or self.live_explorer is None:
                        return False, "unconfirmed"
                    raw_obs = getattr(self.live_explorer, "last_refresh_raw_edges", ()) or ()
                    for ro in raw_obs:
                        if (
                            str(ro.get("edge_id") or "") == eid_c
                            and str(ro.get("relation") or "") == rel_c
                            and ro.get("source") == ep_t
                            and ro.get("target") == ep_s
                        ):
                            rst = str(ro.get("state") or "").strip().lower()
                            return True, ("excluded" if rst in ("excluded", "rejected", "disproved") else "unconfirmed")
                    return False, "unconfirmed"

                def _reconcile_other_pair_pins(
                    pair_a: str,
                    pair_b: str,
                    rel_p: str,
                    fresh_list: list[dict] | None,
                    truncated: bool,
                    *,
                    skip_ids: set[str],
                    explicit_contradictions: list[dict] | None = None,
                ) -> None:
                    if fresh_list is None or not pair_a or not pair_b or not rel_p:
                        return
                    pair_set = {pair_a, pair_b}
                    for other_row in db.execute(
                        "SELECT id, token, content, added FROM entry WHERE case_id=? AND kind='pin'",
                        (cid,),
                    ).fetchall():
                        if other_row["id"] in skip_ids:
                            continue
                        oc = json.loads(other_row["content"])
                        oe = oc.get("edge") if isinstance(oc.get("edge"), dict) else {}
                        if str(oe.get("relation") or "") != rel_p:
                            continue
                        o_src, o_dst = _pin_endpoints(oc)
                        if not o_src or not o_dst or {o_src, o_dst} != pair_set:
                            continue
                        o_eid = str(oe.get("edge_id") or "").strip()
                        o_dir_fresh = [
                            fe
                            for fe in fresh_list
                            if (fe.get("source_node") or {}).get("id") == o_src
                            and (fe.get("target_node") or {}).get("id") == o_dst
                        ]
                        contradiction = _find_explicit_contradiction(
                            o_src, o_dst, rel_p, o_eid, explicit_contradictions
                        )
                        if not o_eid:
                            if contradiction is not None:
                                c_st, c_reason = contradiction
                                cur_ost_l = str(oe.get("evidence_state") or "").strip().lower()
                                if not oc.get("needs_review") or cur_ost_l != c_st:
                                    _mark_pin_unconfirmed(other_row, c_reason, target_state=c_st)
                            elif not truncated and not o_dir_fresh and not oc.get("needs_review"):
                                _mark_pin_unconfirmed(
                                    other_row,
                                    "Previously pinned legacy transaction is no longer confirmed in the latest live public-record response; human review required.",
                                )
                            continue

                        matched_o = [fe for fe in o_dir_fresh if str(fe.get("edge_id") or "") == o_eid]
                        if not matched_o:
                            reversed_o = [
                                fe
                                for fe in fresh_list
                                if str(fe.get("edge_id") or "") == o_eid
                                and (fe.get("source_node") or {}).get("id") == o_dst
                                and (fe.get("target_node") or {}).get("id") == o_src
                            ]
                            raw_rev_found, raw_rev_st = _has_raw_direction_reversal(o_src, o_dst, rel_p, o_eid)
                            if contradiction is not None:
                                c_st, c_reason = contradiction
                                prev_ost_m = str(oe.get("evidence_state") or "").strip().lower()
                                if not oc.get("needs_review") or prev_ost_m != c_st:
                                    _mark_pin_unconfirmed(other_row, c_reason, target_state=c_st)
                            elif reversed_o or raw_rev_found:
                                rev_st_raw = (
                                    str(reversed_o[0].get("evidence_state") or "").strip().lower()
                                    if reversed_o
                                    else raw_rev_st
                                )
                                rev_target_st = "excluded" if rev_st_raw in ("excluded", "rejected", "disproved") else "unconfirmed"
                                prev_ost_r = str(oe.get("evidence_state") or "").strip().lower()
                                if not oc.get("needs_review") or prev_ost_r != rev_target_st:
                                    _mark_pin_unconfirmed(
                                        other_row,
                                        "Transaction direction reversed (source and target swapped) for this transaction ID in the latest live public-record response; human review required.",
                                        target_state=rev_target_st,
                                    )
                            elif not truncated and not oc.get("needs_review"):
                                _mark_pin_unconfirmed(
                                    other_row,
                                    "Previously pinned transaction is no longer confirmed in the latest live public-record response; human review required.",
                                )
                        else:
                            cur_o = matched_o[0]
                            prev_ost = str(oe.get("evidence_state") or "").strip().lower()
                            cur_ost = str(cur_o.get("evidence_state") or "").strip().lower()
                            eff_cur_ost = (
                                contradiction[0]
                                if (contradiction is not None and cur_ost == "verified")
                                else cur_ost
                            )
                            eff_needs_review = bool(
                                cur_o.get("needs_review")
                                or cur_o.get("disputed")
                                or contradiction is not None
                                or eff_cur_ost in ("excluded", "rejected", "disproved", "unconfirmed")
                            )
                            eff_disputed = bool(cur_o.get("disputed"))
                            receipt_changed = (
                                prev_ost != eff_cur_ost
                                or oe.get("claim") != cur_o.get("claim")
                                or oe.get("url") != cur_o.get("url")
                                or oe.get("date") != cur_o.get("date")
                                or oe.get("limit") != cur_o.get("limit")
                                or oe.get("proof") != cur_o.get("proof")
                                or (oe.get("attributes") or {}) != (cur_o.get("attributes") or {})
                            )
                            # Preserve existing pending human review without duplicating history or churning
                            # fingerprints when the sibling receipt and upstream adverse status are unchanged!
                            o_changed = (
                                receipt_changed
                                or (eff_needs_review and not bool(oc.get("needs_review")))
                                or (eff_disputed and not bool(oc.get("disputed")))
                            )
                            if o_changed:
                                orig_cid = canonicalize_entity_id((oc.get("center") or {}).get("id"))
                                c_src_id = (cur_o.get("source_node") or {}).get("id")
                                c_dst_id = (cur_o.get("target_node") or {}).get("id")
                                if orig_cid and orig_cid == c_src_id:
                                    oriented_o = {**cur_o, "peer": cur_o["target_node"], "outgoing": True}
                                elif orig_cid and orig_cid == c_dst_id:
                                    oriented_o = {**cur_o, "peer": cur_o["source_node"], "outgoing": False}
                                else:
                                    oriented_o = {**oe, **cur_o, "peer": oe.get("peer"), "outgoing": oe.get("outgoing")}
                                if contradiction is not None and str(oriented_o.get("evidence_state") or "").lower() == "verified":
                                    oriented_o["evidence_state"] = contradiction[0]
                                    oriented_o["needs_review"] = True
                                prior_or = list(oc.get("previous_receipts") or [])
                                prior_or.append(_receipt_snapshot(other_row["added"], oe))
                                oc["previous_receipts"] = prior_or
                                oc["edge"] = oriented_o
                                oc["evidence_changed"] = True
                                oc["needs_review"] = True
                                if eff_disputed:
                                    oc["disputed"] = True
                                else:
                                    oc.pop("disputed", None)
                                o_reason = str(
                                    cur_o.get("review_reason")
                                    or (contradiction[1] if contradiction is not None else "")
                                    or f"Pinned transaction evidence changed or is disputed (state: {eff_cur_ost or 'unknown'}); human review required."
                                )
                                oc["review_reason"] = o_reason
                                db.execute(
                                    "UPDATE entry SET content=?, added=? WHERE id=?",
                                    (json.dumps(oc), now, other_row["id"]),
                                )
                                _flag_findings_for_pin(other_row["id"], o_reason)

                kind = text(body, "kind")
                pin_already_handled = False
                fresh_pair_edges: list[dict] | None = None
                fresh_truncated = False
                forced_existing_entry = None
                if live_mode:
                    if kind in ("company", "entity"):
                        item = self.live_explorer.get_node(text(body, "id"))
                        if item["kind"] not in (KINDS | LIVE_ENTITY_KINDS):
                            raise ValueError("Choose a supported public record.")
                        token, details = item["id"], {"center": item}
                        kind = "company"
                    elif kind == "pin":
                        item = self.live_explorer.get_node(text(body, "id"))
                        peer_req = canonicalize_entity_id(text(body, "peer"))
                        rel_req = text(body, "relation")
                        raw_outgoing = body.get("outgoing") if isinstance(body.get("outgoing"), bool) else None
                        raw_edge_id = str(body.get("edge_id") or "").strip() or None
                        try:
                            e, fresh_pair_edges, fresh_truncated = self.live_explorer.verify_edge_with_context(
                                item["id"],
                                peer_req,
                                rel_req,
                                outgoing=raw_outgoing,
                                edge_id=raw_edge_id,
                                force_refresh=True,
                            )
                        except LiveEdgeAmbiguousError as exc:
                            # Reconcile and commit updates to existing pins/findings even when the
                            # requested save fails due to ambiguous multi-edge selection!
                            _reconcile_other_pair_pins(
                                item["id"],
                                peer_req,
                                rel_req,
                                exc.fresh_candidates,
                                bool(exc.truncated),
                                skip_ids=set(),
                                explicit_contradictions=exc.explicit_contradictions,
                            )
                            db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                            db.commit()
                            raise
                        except LiveEdgeNotConfirmedError as exc:
                            fresh_truncated = bool(exc.truncated)
                            # Upstream returned live data without confirming this edge.
                            # If an existing pin in this case matches it, reconcile a complete 1-to-1 generated-ID
                            # mutation OR preserve its historical receipt and require human review.
                            all_case_pins = db.execute(
                                "SELECT id, token, content, added FROM entry WHERE case_id=? AND kind='pin'",
                                (cid,),
                            ).fetchall()
                            matched_existing: list[sqlite3.Row] = []
                            for prow in all_case_pins:
                                pcontent = json.loads(prow["content"])
                                pedge = pcontent.get("edge") if isinstance(pcontent.get("edge"), dict) else {}
                                if str(pedge.get("relation") or "") != rel_req:
                                    continue
                                ep_s, ep_t = _pin_endpoints(pcontent)
                                same_pair = (
                                    (ep_s is not None and ep_t is not None and {ep_s, ep_t} == {item["id"], peer_req})
                                    or prow["token"] == case_board.pin_token(item["id"], peer_req, rel_req)
                                )
                                if not same_pair:
                                    continue
                                if raw_edge_id:
                                    peid = str(pedge.get("edge_id") or "")
                                    if peid and peid != raw_edge_id:
                                        continue
                                if raw_outgoing is True and ep_s is not None and (ep_s, ep_t) != (item["id"], peer_req):
                                    continue
                                if raw_outgoing is False and ep_s is not None and (ep_s, ep_t) != (peer_req, item["id"]):
                                    continue
                                matched_existing.append(prow)
                            if not matched_existing:
                                # Even when the requested new pin cannot be saved, persist any evidence
                                # changes/exclusions discovered for OTHER existing pins in this case!
                                _reconcile_other_pair_pins(
                                    item["id"],
                                    peer_req,
                                    rel_req,
                                    exc.fresh_candidates,
                                    fresh_truncated,
                                    skip_ids=set(),
                                    explicit_contradictions=exc.explicit_contradictions,
                                )
                                db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                                db.commit()
                                raise
                            # Check for a clean, complete (non-truncated) 1-to-1 generated-ID update in the exact same direction.
                            reconciled_edge = None
                            if len(matched_existing) == 1 and not fresh_truncated:
                                mrow = matched_existing[0]
                                mcontent = json.loads(mrow["content"])
                                medge = mcontent.get("edge") if isinstance(mcontent.get("edge"), dict) else {}
                                m_src, m_dst = _pin_endpoints(mcontent)
                                if (
                                    m_src
                                    and m_dst
                                    and not mcontent.get("needs_review")
                                    and str(medge.get("evidence_state") or "").lower() != "unconfirmed"
                                    and _is_generated_edge_id(medge)
                                ):
                                    same_dir_fresh = [
                                        fe
                                        for fe in exc.fresh_candidates
                                        if (fe.get("source_node") or {}).get("id") == m_src
                                        and (fe.get("target_node") or {}).get("id") == m_dst
                                    ]
                                    live_eids = {str(fe.get("edge_id") or "") for fe in same_dir_fresh}
                                    same_dir_gen_pins = []
                                    all_same_dir_pinned_eids: set[str] = set()
                                    for prow in all_case_pins:
                                        pc = json.loads(prow["content"])
                                        pe = pc.get("edge") if isinstance(pc.get("edge"), dict) else {}
                                        if str(pe.get("relation") or "") != rel_req:
                                            continue
                                        if _pin_endpoints(pc) != (m_src, m_dst):
                                            continue
                                        peid = str(pe.get("edge_id") or "")
                                        if peid:
                                            all_same_dir_pinned_eids.add(peid)
                                        if (
                                            not pc.get("needs_review")
                                            and str(pe.get("evidence_state") or "").lower() != "unconfirmed"
                                            and _is_generated_edge_id(pe)
                                            and peid not in live_eids
                                        ):
                                            same_dir_gen_pins.append(prow)
                                    unmatched_fresh_gen = [
                                        fe
                                        for fe in same_dir_fresh
                                        if _is_generated_edge_id(fe)
                                        and str(fe.get("edge_id") or "") not in all_same_dir_pinned_eids
                                    ]
                                    if len(same_dir_gen_pins) == 1 and len(unmatched_fresh_gen) == 1:
                                        reconciled_edge = unmatched_fresh_gen[0]
                                        forced_existing_entry = mrow
                                        fresh_pair_edges = exc.fresh_candidates
                            if reconciled_edge is not None:
                                e = reconciled_edge
                            else:
                                for mrow in matched_existing:
                                    mc = json.loads(mrow["content"])
                                    me = mc.get("edge") if isinstance(mc.get("edge"), dict) else {}
                                    m_s, m_t = _pin_endpoints(mc)
                                    m_eid = str(me.get("edge_id") or "").strip()
                                    m_contra = (
                                        _find_explicit_contradiction(
                                            m_s, m_t, rel_req, m_eid, exc.explicit_contradictions
                                        )
                                        if m_s and m_t
                                        else None
                                    )
                                    if m_contra is not None:
                                        _mark_pin_unconfirmed(mrow, m_contra[1], target_state=m_contra[0])
                                    else:
                                        _mark_pin_unconfirmed(
                                            mrow,
                                            "Upstream public-record response no longer confirms this connection; historical receipt preserved for human review.",
                                        )
                                _reconcile_other_pair_pins(
                                    item["id"],
                                    peer_req,
                                    rel_req,
                                    exc.fresh_candidates,
                                    fresh_truncated,
                                    skip_ids={r["id"] for r in matched_existing},
                                    explicit_contradictions=exc.explicit_contradictions,
                                )
                                pin_already_handled = True
                        if not pin_already_handled:
                            src_id = (e.get("source_node") or {}).get("id") or item["id"]
                            dst_id = (e.get("target_node") or {}).get("id") or e["peer"]["id"]
                            if e.get("edge_id"):
                                token = f"{src_id}->{dst_id}|{e['relation']}|{e['edge_id']}"
                            else:
                                token = f"{src_id}->{dst_id}|{e['relation']}"
                            details = {
                                "center": item,
                                "edge": e,
                                "source_node": e["source_node"],
                                "target_node": e["target_node"],
                            }
                            if e.get("disputed"):
                                details["disputed"] = True
                            if e.get("needs_review") or e.get("disputed"):
                                details["needs_review"] = True
                                details["review_reason"] = e.get("review_reason") or (
                                    "Conflicting or disputed evidence returned across endpoint records; human review required."
                                )
                    elif kind == "path":
                        raw_steps_in = body.get("steps")
                        try:
                            verified_chain = self.live_explorer.verify_path_chain(raw_steps_in)
                        except (LiveEdgeNotConfirmedError, LiveEdgeAmbiguousError, LiveApiUnavailable) as exc:
                            # If this exact path was previously saved in this case, preserve its historical
                            # steps, save any earlier refreshed steps AND confirmed conflicts/downgrades,
                            # and commit before re-raising!
                            if isinstance(raw_steps_in, list) and 2 <= len(raw_steps_in) <= 3:
                                cand_tok = json.dumps(
                                    [
                                        [
                                            canonicalize_entity_id(s.get("from")),
                                            canonicalize_entity_id(s.get("to")),
                                            str(s.get("relation") or "").strip(),
                                            bool(s.get("outgoing")),
                                            str(s.get("edge_id") or "").strip(),
                                        ]
                                        for s in raw_steps_in
                                        if isinstance(s, dict)
                                    ]
                                )
                                existing_path_row = db.execute(
                                    "SELECT id, content, added FROM entry WHERE case_id=? AND kind='path' AND token=?",
                                    (cid, cand_tok),
                                ).fetchone()
                                if existing_path_row is None:
                                    req_sig = [
                                        (
                                            canonicalize_entity_id(s.get("from")),
                                            canonicalize_entity_id(s.get("to")),
                                            str(s.get("relation") or "").strip(),
                                            s.get("outgoing") if isinstance(s.get("outgoing"), bool) else None,
                                            str(s.get("edge_id") or "").strip(),
                                        )
                                        for s in raw_steps_in
                                        if isinstance(s, dict)
                                    ]
                                    matched_paths: list[sqlite3.Row] = []
                                    for prow in db.execute(
                                        "SELECT id, content, added FROM entry WHERE case_id=? AND kind='path'",
                                        (cid,),
                                    ).fetchall():
                                        pobj = json.loads(prow["content"])
                                        psteps = pobj.get("steps") or []
                                        if len(psteps) != len(req_sig):
                                            continue
                                        if all(
                                            (
                                                canonicalize_entity_id((ps.get("from") or {}).get("id")),
                                                canonicalize_entity_id((ps.get("to") or {}).get("id")),
                                                str(ps.get("relation") or "").strip(),
                                            )
                                            == (rs[0], rs[1], rs[2])
                                            and (rs[3] is None or bool(ps.get("outgoing")) == rs[3])
                                            and (not rs[4] or str(ps.get("edge_id") or "").strip() == rs[4])
                                            for ps, rs in zip(psteps, req_sig)
                                        ):
                                            matched_paths.append(prow)
                                    # ONLY update a UNIQUELY identified saved path (never mutate ambiguous matches!)
                                    if len(matched_paths) == 1:
                                        existing_path_row = matched_paths[0]
                                if existing_path_row is not None:
                                    prev_p = json.loads(existing_path_row["content"])
                                    prev_steps = prev_p.get("steps") or []
                                    failed_idx = getattr(exc, "failed_step_index", None)
                                    refreshed_so_far = getattr(exc, "verified_steps_so_far", None) or []
                                    mark_failed_unconfirmed = isinstance(exc, LiveEdgeNotConfirmedError)
                                    updated_steps = []
                                    any_excl = False
                                    any_unconf = False
                                    for s_idx, stp in enumerate(prev_steps):
                                        if not isinstance(stp, dict):
                                            continue
                                        ns = (
                                            dict(refreshed_so_far[s_idx])
                                            if s_idx < len(refreshed_so_far) and isinstance(refreshed_so_far[s_idx], dict)
                                            else dict(stp)
                                        )
                                        ss = (ns.get("source_node") or {}).get("id") or (ns.get("from") or {}).get("id") or ""
                                        sd = (ns.get("target_node") or {}).get("id") or (ns.get("to") or {}).get("id") or ""
                                        sr = str(ns.get("relation") or "")
                                        se = str(ns.get("edge_id") or "")
                                        cinfo = self.live_explorer.assess_saved_pin_integrity(ss, sd, sr, se, ns)
                                        if cinfo is not None:
                                            ns["evidence_state"] = cinfo[0]
                                            ns["needs_review"] = True
                                            ns["review_reason"] = cinfo[1]
                                            if cinfo[0] == "excluded":
                                                any_excl = True
                                            else:
                                                any_unconf = True
                                        elif failed_idx == s_idx and mark_failed_unconfirmed:
                                            ns["evidence_state"] = "unconfirmed"
                                            ns["needs_review"] = True
                                            ns["review_reason"] = str(exc)
                                            any_unconf = True
                                        updated_steps.append(ns)
                                    # Recompute aggregate path state and review flags from steps so partial downgrades
                                    # never leave the path `verified`, clean recoveries clear stale warnings, AND
                                    # repeated identical failures do not append duplicate history or churn fingerprints!
                                    new_path_state = case_board.aggregate_path_state(updated_steps)
                                    old_path_state = str(prev_p.get("evidence_state") or "").strip().lower()
                                    new_needs_review = new_path_state in ("excluded", "unconfirmed") or any(
                                        bool(s.get("needs_review") or s.get("disputed")) for s in updated_steps
                                    )
                                    old_needs_review = bool(prev_p.get("needs_review"))
                                    path_changed = (
                                        updated_steps != prev_steps
                                        or new_path_state != old_path_state
                                        or old_needs_review != new_needs_review
                                    )
                                    if path_changed:
                                        prior_hist = list(prev_p.get("previous_steps") or [])
                                        prior_hist.append(
                                            {
                                                "recorded_at": existing_path_row["added"],
                                                "evidence_state": prev_p.get("evidence_state"),
                                                "steps": prev_steps,
                                                **(
                                                    {"review_reason": prev_p["review_reason"]}
                                                    if prev_p.get("review_reason")
                                                    else {}
                                                ),
                                            }
                                        )
                                        prev_p["previous_steps"] = prior_hist
                                        prev_p["steps"] = updated_steps
                                        prev_p["evidence_state"] = new_path_state
                                        if new_needs_review:
                                            prev_p["needs_review"] = True
                                            step_reason = next(
                                                (str(s.get("review_reason") or "").strip() for s in updated_steps if str(s.get("review_reason") or "").strip()),
                                                "",
                                            )
                                            prev_p["review_reason"] = step_reason or str(exc)
                                        else:
                                            prev_p.pop("needs_review", None)
                                            prev_p.pop("review_reason", None)
                                        prev_p["evidence_changed"] = True
                                        db.execute(
                                            "UPDATE entry SET content=?, added=? WHERE id=?",
                                            (json.dumps(prev_p), now, existing_path_row["id"]),
                                        )
                                        db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
                                        db.commit()
                            raise
                        token = json.dumps(
                            [
                                [
                                    s["from"]["id"],
                                    s["to"]["id"],
                                    s["relation"],
                                    bool(s.get("outgoing")),
                                    s.get("edge_id") or "",
                                ]
                                for s in verified_chain["steps"]
                            ]
                        )
                        details = verified_chain
                    elif kind == "view":
                        details = _live_view(self.live_explorer, body.get("view"))
                        details["name"] = text(body, "name").strip()
                        token = uuid.uuid4().hex
                    elif kind == "review":
                        if self.live_reviews is None:
                            raise ValueError("Company comparisons unavailable.")
                        token = text(body, "id")
                        r = self.live_reviews.respond({"action": "case", "id": token})
                        details = {
                            "id": token,
                            "left": r["left"]["center"],
                            "right": r["right"]["center"],
                        }
                    else:
                        raise ValueError("Unknown case item.")
                else:
                    with explorer._open(self.graph) as src:
                        if kind == "company":
                            item = node(src, text(body, "id"))
                            if item["kind"] not in KINDS:
                                raise ValueError("Choose a company record.")
                            token, details = item["id"], {"center": item}
                        elif kind == "history":
                            record = company_history.query(
                                db, cid, self.graph, snapshot, body, pin=True
                            )
                            token, details = record["key"], {"record": record}
                        elif kind == "pin":
                            item = node(src, text(body, "id"))
                            e = edge(src, item["id"], body)
                            token = case_board.pin_token(
                                item["id"], e["peer"]["id"], e["relation"]
                            )
                            details = {"center": item, "edge": e}
                        elif kind == "view":
                            details = view(src, body.get("view"))
                            details["name"] = text(body, "name").strip()
                            token = uuid.uuid4().hex
                        elif kind == "review":
                            token = text(body, "id")
                            r = review(self.folder, {"action": "case", "id": token})
                            details = {
                                "id": token,
                                "left": r["left"]["center"],
                                "right": r["right"]["center"],
                            }
                        else:
                            raise ValueError("Unknown case item.")
                if not pin_already_handled:
                    existing_entry = forced_existing_entry or db.execute(
                        "SELECT id, token, content, added FROM entry WHERE case_id=? AND kind=? AND token=?",
                        (cid, kind, token),
                    ).fetchone()
                    legacy_entry = None
                    if live_mode and kind == "pin":
                        new_edge_obj = details.get("edge") if isinstance(details.get("edge"), dict) else {}
                        src_id_l = (details.get("source_node") or {}).get("id") or ""
                        dst_id_l = (details.get("target_node") or {}).get("id") or ""
                        rel_l = str(new_edge_obj.get("relation") or "")
                        if src_id_l and dst_id_l and rel_l:
                            legacy_tok = case_board.pin_token(src_id_l, dst_id_l, rel_l)
                            if legacy_tok != token:
                                cand_legacy = db.execute(
                                    "SELECT id, token, content, added FROM entry WHERE case_id=? AND kind='pin' AND token=?",
                                    (cid, legacy_tok),
                                ).fetchone()
                                if cand_legacy is not None and (
                                    existing_entry is None or cand_legacy["id"] != existing_entry["id"]
                                ):
                                    legacy_entry = cand_legacy

                    if legacy_entry is not None and live_mode and kind == "pin":
                        leg_content = json.loads(legacy_entry["content"])
                        leg_edge = leg_content.get("edge") if isinstance(leg_content.get("edge"), dict) else {}
                        new_edge_obj = details.get("edge") if isinstance(details.get("edge"), dict) else {}
                        src_id_l = (details.get("source_node") or {}).get("id") or ""
                        dst_id_l = (details.get("target_node") or {}).get("id") or ""
                        rel_l = str(new_edge_obj.get("relation") or "")
                        leg_src, leg_dst = _pin_endpoints(leg_content)
                        same_dir_fresh = [
                            fe
                            for fe in (fresh_pair_edges or [])
                            if (fe.get("source_node") or {}).get("id") == src_id_l
                            and (fe.get("target_node") or {}).get("id") == dst_id_l
                        ]
                        if (leg_src, leg_dst) != (src_id_l, dst_id_l) and leg_src is not None and leg_dst is not None:
                            # Opposite/different direction: ALWAYS verify the original legacy transaction on every
                            # fresh reciprocal save (even when `existing_entry` already exists!).
                            leg_dir_fresh = [
                                fe
                                for fe in (fresh_pair_edges or [])
                                if (fe.get("source_node") or {}).get("id") == leg_src
                                and (fe.get("target_node") or {}).get("id") == leg_dst
                            ]
                            leg_eid = str(leg_edge.get("edge_id") or "").strip()
                            if fresh_pair_edges is not None:
                                leg_contradiction = _find_explicit_contradiction(
                                    leg_src,
                                    leg_dst,
                                    rel_l,
                                    leg_eid,
                                    getattr(self.live_explorer, "last_refresh_contradictions", []),
                                )
                                if not leg_dir_fresh:
                                    if leg_contradiction is not None:
                                        _mark_pin_unconfirmed(
                                            legacy_entry,
                                            leg_contradiction[1],
                                            target_state=leg_contradiction[0],
                                        )
                                    elif not fresh_truncated:
                                        _mark_pin_unconfirmed(
                                            legacy_entry,
                                            "Transaction direction changed (source and target reversed) since this legacy pin was saved; human review required.",
                                        )
                                    elif not leg_eid:
                                        leg_content["needs_review"] = True
                                        leg_content["review_reason"] = (
                                            "Upstream refresh was incomplete; cannot verify legacy pin direction — original receipt preserved for human review."
                                        )
                                        db.execute(
                                            "UPDATE entry SET content=? WHERE id=?",
                                            (json.dumps(leg_content), legacy_entry["id"]),
                                        )
                                        _flag_findings_for_pin(legacy_entry["id"], leg_content["review_reason"])
                                elif not leg_eid and fresh_truncated:
                                    # Never match or overwrite a missing-ID legacy pin during a truncated/incomplete refresh!
                                    if leg_contradiction is not None:
                                        _mark_pin_unconfirmed(
                                            legacy_entry,
                                            leg_contradiction[1],
                                            target_state=leg_contradiction[0],
                                        )
                                    else:
                                        leg_content["needs_review"] = True
                                        leg_content["review_reason"] = (
                                            "Upstream refresh was incomplete (truncated or partial endpoint response); "
                                            "cannot confirm legacy pin identity — original receipt preserved for human review."
                                        )
                                        db.execute(
                                            "UPDATE entry SET content=? WHERE id=?",
                                            (json.dumps(leg_content), legacy_entry["id"]),
                                        )
                                        _flag_findings_for_pin(legacy_entry["id"], leg_content["review_reason"])
                                else:
                                    matched_leg_fresh = (
                                        [fe for fe in leg_dir_fresh if str(fe.get("edge_id") or "") == leg_eid]
                                        if leg_eid
                                        else (leg_dir_fresh if len(leg_dir_fresh) == 1 else [])
                                    )
                                    if leg_eid and not matched_leg_fresh:
                                        rev_leg = [
                                            fe
                                            for fe in fresh_pair_edges
                                            if str(fe.get("edge_id") or "") == leg_eid
                                            and (fe.get("source_node") or {}).get("id") == leg_dst
                                            and (fe.get("target_node") or {}).get("id") == leg_src
                                        ]
                                        if leg_contradiction is not None:
                                            _mark_pin_unconfirmed(
                                                legacy_entry,
                                                leg_contradiction[1],
                                                target_state=leg_contradiction[0],
                                            )
                                        elif rev_leg:
                                            rev_lst = str(rev_leg[0].get("evidence_state") or "").strip().lower()
                                            _mark_pin_unconfirmed(
                                                legacy_entry,
                                                "Transaction direction reversed (source and target swapped) for this legacy transaction ID in the latest live public-record response; human review required.",
                                                target_state="excluded" if rev_lst in ("excluded", "rejected", "disproved") else "unconfirmed",
                                            )
                                        elif not fresh_truncated:
                                            _mark_pin_unconfirmed(
                                                legacy_entry,
                                                "Original legacy transaction ID is no longer confirmed in the latest live public-record response; human review required.",
                                            )
                                    elif not leg_eid and len(leg_dir_fresh) > 1:
                                        leg_content["needs_review"] = True
                                        leg_content["review_reason"] = (
                                            "Multiple transactions exist in this legacy pin's direction; human review required."
                                        )
                                        db.execute(
                                            "UPDATE entry SET content=? WHERE id=?",
                                            (json.dumps(leg_content), legacy_entry["id"]),
                                        )
                                        _flag_findings_for_pin(
                                            legacy_entry["id"],
                                            "Legacy pinned connection matches multiple transactions; human review required.",
                                        )
                                    elif len(matched_leg_fresh) == 1:
                                        cur_leg = matched_leg_fresh[0]
                                        prev_lstate = str(leg_edge.get("evidence_state") or "").strip().lower()
                                        cur_lstate = str(cur_leg.get("evidence_state") or "").strip().lower()
                                        leg_disputed = (
                                            bool(cur_leg.get("needs_review"))
                                            or bool(cur_leg.get("disputed"))
                                            or leg_contradiction is not None
                                            or prev_lstate != cur_lstate
                                            or leg_edge.get("claim") != cur_leg.get("claim")
                                            or leg_edge.get("url") != cur_leg.get("url")
                                            or leg_edge.get("date") != cur_leg.get("date")
                                            or leg_edge.get("limit") != cur_leg.get("limit")
                                            or leg_edge.get("proof") != cur_leg.get("proof")
                                            or (leg_edge.get("attributes") or {}) != (cur_leg.get("attributes") or {})
                                        )
                                        if leg_disputed:
                                            orig_lcid = canonicalize_entity_id((leg_content.get("center") or {}).get("id"))
                                            cl_src = (cur_leg.get("source_node") or {}).get("id")
                                            cl_dst = (cur_leg.get("target_node") or {}).get("id")
                                            if orig_lcid and orig_lcid == cl_src:
                                                oriented_leg = {**cur_leg, "peer": cur_leg["target_node"], "outgoing": True}
                                            elif orig_lcid and orig_lcid == cl_dst:
                                                oriented_leg = {**cur_leg, "peer": cur_leg["source_node"], "outgoing": False}
                                            else:
                                                oriented_leg = {**leg_edge, **cur_leg, "peer": leg_edge.get("peer"), "outgoing": leg_edge.get("outgoing")}
                                            prior_r = list(leg_content.get("previous_receipts") or [])
                                            prior_r.append(_receipt_snapshot(legacy_entry["added"], leg_edge))
                                            leg_content["previous_receipts"] = prior_r
                                            leg_content["edge"] = oriented_leg
                                            leg_content["evidence_changed"] = True
                                            leg_content["needs_review"] = True
                                            if cur_leg.get("disputed"):
                                                leg_content["disputed"] = True
                                            dispute_reason = str(
                                                cur_leg.get("review_reason")
                                                or (leg_contradiction[1] if leg_contradiction is not None else "")
                                                or f"Original legacy transaction evidence changed or is disputed (state: {cur_lstate or 'unknown'}); human review required."
                                            )
                                            leg_content["review_reason"] = dispute_reason
                                            db.execute(
                                                "UPDATE entry SET content=?, added=? WHERE id=?",
                                                (json.dumps(leg_content), now, legacy_entry["id"]),
                                            )
                                            _flag_findings_for_pin(legacy_entry["id"], dispute_reason)
                        elif existing_entry is None:
                            if leg_src is None or leg_dst is None:
                                # Unknown original direction: never guess; flag legacy pin and citing findings for review.
                                leg_content["needs_review"] = True
                                leg_content["review_reason"] = (
                                    "Legacy pin lacks recorded transaction direction; human review required before upgrading."
                                )
                                db.execute(
                                    "UPDATE entry SET content=? WHERE id=?",
                                    (json.dumps(leg_content), legacy_entry["id"]),
                                )
                                _flag_findings_for_pin(
                                    legacy_entry["id"],
                                    "Legacy pinned connection lacks recorded direction; human review required.",
                                )
                            else:
                                # Same exact direction (leg_src -> leg_dst == src_id_l -> dst_id_l).
                                unambiguous = bool(
                                    leg_edge.get("edge_id")
                                    and leg_edge.get("edge_id") == new_edge_obj.get("edge_id")
                                )
                                if not unambiguous and not leg_edge.get("edge_id"):
                                    # Require a COMPLETE, FRESH online response before auto-upgrading a missing-ID legacy pin.
                                    # Never auto-upgrade from offline cache (completeness cannot be verified offline).
                                    if fresh_pair_edges is not None:
                                        unambiguous = (
                                            not fresh_truncated
                                            and len(same_dir_fresh) == 1
                                            and same_dir_fresh[0].get("edge_id") == new_edge_obj.get("edge_id")
                                        )
                                    else:
                                        unambiguous = False
                                if unambiguous:
                                    existing_entry = legacy_entry
                                else:
                                    leg_content["needs_review"] = True
                                    leg_content["review_reason"] = (
                                        "Offline mode cannot verify whether this legacy pin uniquely matches a single upstream transaction; human review required."
                                        if fresh_pair_edges is None
                                        else (
                                            "Upstream neighborhood was truncated; cannot automatically confirm legacy pin identity — human review required."
                                            if fresh_truncated
                                            else "Multiple transactions match this legacy pin after upgrade; human review required."
                                        )
                                    )
                                    db.execute(
                                        "UPDATE entry SET content=? WHERE id=?",
                                        (json.dumps(leg_content), legacy_entry["id"]),
                                    )
                                    _flag_findings_for_pin(
                                        legacy_entry["id"],
                                        leg_content["review_reason"],
                                    )

                    # Reconcile generated edge IDs (when upstream omits edge_id and claim/date/url changed)
                    if existing_entry is None and live_mode and kind == "pin" and fresh_pair_edges is not None and not fresh_truncated:
                        new_edge_obj = details.get("edge") if isinstance(details.get("edge"), dict) else {}
                        if _is_generated_edge_id(new_edge_obj):
                            src_id_g = (details.get("source_node") or {}).get("id") or ""
                            dst_id_g = (details.get("target_node") or {}).get("id") or ""
                            rel_g = str(new_edge_obj.get("relation") or "")
                            same_dir_fresh = [
                                fe
                                for fe in fresh_pair_edges
                                if (fe.get("source_node") or {}).get("id") == src_id_g
                                and (fe.get("target_node") or {}).get("id") == dst_id_g
                            ]
                            live_eids = {str(fe.get("edge_id") or "") for fe in same_dir_fresh}
                            all_case_pins = db.execute(
                                "SELECT id, token, content, added FROM entry WHERE case_id=? AND kind='pin'",
                                (cid,),
                            ).fetchall()
                            vanished_gen_pins: list[sqlite3.Row] = []
                            all_same_dir_pinned_eids: set[str] = set()
                            for prow in all_case_pins:
                                pc = json.loads(prow["content"])
                                pe = pc.get("edge") if isinstance(pc.get("edge"), dict) else {}
                                if str(pe.get("relation") or "") != rel_g:
                                    continue
                                if _pin_endpoints(pc) != (src_id_g, dst_id_g):
                                    continue
                                peid = str(pe.get("edge_id") or "")
                                if peid:
                                    all_same_dir_pinned_eids.add(peid)
                                # Never auto-overwrite a pin already flagged for human review or marked unconfirmed.
                                if pc.get("needs_review") or str(pe.get("evidence_state") or "").lower() == "unconfirmed":
                                    continue
                                if _is_generated_edge_id(pe) and peid not in live_eids:
                                    vanished_gen_pins.append(prow)
                            unmatched_fresh_gen = [
                                fe
                                for fe in same_dir_fresh
                                if _is_generated_edge_id(fe)
                                and str(fe.get("edge_id") or "") not in all_same_dir_pinned_eids
                            ]
                            if (
                                len(vanished_gen_pins) == 1
                                and len(unmatched_fresh_gen) == 1
                                and unmatched_fresh_gen[0].get("edge_id") == new_edge_obj.get("edge_id")
                            ):
                                existing_entry = vanished_gen_pins[0]
                            elif len(vanished_gen_pins) >= 1:
                                for vrow in vanished_gen_pins:
                                    _mark_pin_unconfirmed(
                                        vrow,
                                        "Connection without an upstream edge ID changed with multiple possible matches; human review required.",
                                    )

                    # Reconcile ALL OTHER existing pins (both modern AND legacy) between this pair & relation
                    # against the fresh response, preserving each pin's original center/peer/direction perspective!
                    if live_mode and kind == "pin" and fresh_pair_edges is not None:
                        new_edge_obj_p = details.get("edge") if isinstance(details.get("edge"), dict) else {}
                        src_id_p = (details.get("source_node") or {}).get("id") or ""
                        dst_id_p = (details.get("target_node") or {}).get("id") or ""
                        rel_p = str(new_edge_obj_p.get("relation") or "")
                        skip_pin_ids = {
                            row_x["id"]
                            for row_x in (existing_entry, legacy_entry)
                            if row_x is not None
                        }
                        _reconcile_other_pair_pins(
                            src_id_p,
                            dst_id_p,
                            rel_p,
                            fresh_pair_edges,
                            fresh_truncated,
                            skip_ids=skip_pin_ids,
                            explicit_contradictions=getattr(self.live_explorer, "last_refresh_contradictions", []),
                        )

                    if existing_entry is not None and live_mode and kind == "pin":
                        prev_content = json.loads(existing_entry["content"])
                        prev_edge = prev_content.get("edge") if isinstance(prev_content.get("edge"), dict) else {}
                        new_edge = details.get("edge") if isinstance(details.get("edge"), dict) else {}
                        prev_state = str(prev_edge.get("evidence_state") or "").strip().lower()
                        new_state = str(new_edge.get("evidence_state") or "").strip().lower()
                        # Never let an offline cache snapshot clear a review flag or restore an unconfirmed pin!
                        if new_edge.get("from_cache_snapshot") and (
                            prev_content.get("needs_review") or prev_state == "unconfirmed"
                        ):
                            raise ValueError(
                                "This pinned connection requires live online re-verification before its review status can be cleared."
                            )
                        prev_ep = _pin_endpoints(prev_content)
                        new_ep = _pin_endpoints(details)
                        direction_changed = (
                            prev_ep[0] is not None
                            and new_ep[0] is not None
                            and prev_ep != new_ep
                        )
                        material_changed = (
                            prev_state != new_state
                            or prev_edge.get("claim") != new_edge.get("claim")
                            or prev_edge.get("url") != new_edge.get("url")
                            or prev_edge.get("date") != new_edge.get("date")
                            or prev_edge.get("limit") != new_edge.get("limit")
                            or prev_edge.get("proof") != new_edge.get("proof")
                            or (prev_edge.get("attributes") or {}) != (new_edge.get("attributes") or {})
                            or direction_changed
                        )
                        token_upgraded = existing_entry["token"] != token
                        review_cleared = (
                            bool(prev_content.get("needs_review") or prev_content.get("disputed") or prev_content.get("review_reason"))
                            and not bool(details.get("needs_review") or details.get("disputed"))
                        )
                        if material_changed or token_upgraded or review_cleared:
                            prior_receipts = list(prev_content.get("previous_receipts") or [])
                            snap = _receipt_snapshot(existing_entry["added"], prev_edge)
                            if prev_content.get("review_reason"):
                                snap["review_reason"] = prev_content["review_reason"]
                            prior_receipts.append(snap)
                            details["previous_receipts"] = prior_receipts
                            if material_changed:
                                details["evidence_changed"] = True
                            db.execute(
                                "UPDATE entry SET token=?, content=?, added=? WHERE id=?",
                                (token, json.dumps(details), now, existing_entry["id"]),
                            )
                            if material_changed:
                                change_parts: list[str] = []
                                if prev_state != new_state:
                                    change_parts.append(f"evidence state changed from '{prev_state or 'unknown'}' to '{new_state or 'unknown'}'")
                                if prev_edge.get("claim") != new_edge.get("claim"):
                                    change_parts.append("supporting claim text changed")
                                if prev_edge.get("url") != new_edge.get("url"):
                                    change_parts.append("primary source URL changed")
                                if prev_edge.get("date") != new_edge.get("date"):
                                    change_parts.append("record date changed")
                                if prev_edge.get("limit") != new_edge.get("limit"):
                                    change_parts.append("conclusion limits changed")
                                if (
                                    prev_edge.get("proof") != new_edge.get("proof")
                                    or (prev_edge.get("attributes") or {}) != (new_edge.get("attributes") or {})
                                ):
                                    change_parts.append("supporting proof or financial details changed")
                                if direction_changed:
                                    change_parts.append("transaction direction changed")
                                _flag_findings_for_pin(
                                    existing_entry["id"],
                                    "Cited connection updated: " + "; ".join(change_parts) + ".",
                                )
                                for rrow in db.execute(
                                    "SELECT id, notes FROM case_report WHERE case_id=? AND reviewed=1",
                                    (cid,),
                                ).fetchall():
                                    if case_reports._cited_pins_changed(db, cid, json.loads(rrow["notes"] or "{}")):
                                        db.execute(
                                            "UPDATE case_report SET reviewed=0, version=version+1, updated=? WHERE case_id=? AND id=?",
                                            (now, cid, rrow["id"]),
                                        )
                        else:
                            db.execute(
                                "UPDATE entry SET added=? WHERE id=?",
                                (now, existing_entry["id"]),
                            )
                    elif existing_entry is not None and live_mode and kind == "path":
                        prev_content = json.loads(existing_entry["content"])
                        path_review_cleared = (
                            bool(prev_content.get("needs_review") or prev_content.get("review_reason"))
                            and not bool(details.get("needs_review") or details.get("review_reason"))
                        )
                        path_material_changed = (
                            prev_content.get("steps") != details.get("steps")
                            or prev_content.get("evidence_state") != details.get("evidence_state")
                        )
                        if path_material_changed or path_review_cleared:
                            prior_hist = list(prev_content.get("previous_steps") or [])
                            prior_hist.append(
                                {
                                    "recorded_at": existing_entry["added"],
                                    "evidence_state": prev_content.get("evidence_state"),
                                    "steps": prev_content.get("steps") or [],
                                    **(
                                        {"review_reason": prev_content["review_reason"]}
                                        if prev_content.get("review_reason")
                                        else {}
                                    ),
                                }
                            )
                            details["previous_steps"] = prior_hist
                            if path_material_changed:
                                details["evidence_changed"] = True
                            db.execute(
                                "UPDATE entry SET content=?, added=? WHERE id=?",
                                (json.dumps(details), now, existing_entry["id"]),
                            )
                            if path_material_changed:
                                _flag_findings_for_pin(
                                    existing_entry["id"],
                                    "Cited path updated in the latest public records; review before keeping checked.",
                                )
                        else:
                            db.execute(
                                "UPDATE entry SET added=? WHERE id=?",
                                (now, existing_entry["id"]),
                            )
                    else:
                        db.execute(
                            """INSERT INTO entry VALUES(?,?,?,?,?,?)
                                      ON CONFLICT(case_id,kind,token) DO UPDATE SET content=excluded.content, added=excluded.added""",
                            (uuid.uuid4().hex, cid, kind, token, json.dumps(details), now),
                        )
            elif action not in ("open", "create"):
                raise ValueError("Unknown case action.")
            if live_mode:
                _sync_live_case_integrity()
            db.execute("UPDATE cases SET updated=? WHERE id=?", (now, cid))
            result = dict(
                db.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
            )
            result["hasWatches"] = bool(
                db.execute(
                    "SELECT 1 FROM lead_watch WHERE case_id=? LIMIT 1", (cid,)
                ).fetchone()
            )
            result["entries"] = []
            for row in db.execute(
                "SELECT * FROM entry WHERE case_id=? ORDER BY added DESC,rowid DESC",
                (cid,),
            ):
                content = json.loads(row["content"])
                if row["kind"] == "view":
                    content = {k: content[k] for k in ("name", "center", "mode")}
                result["entries"].append(
                    {
                        "key": row["id"],
                        "kind": row["kind"],
                        "added": row["added"],
                        "data": content,
                    }
                )
            db.commit()
            return result
