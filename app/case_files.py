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
from graph.live_adapter import LIVE_ENTITY_KINDS, LIVE_SNAPSHOT_ID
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
                ancestors[-1], text(row, "peer"), text(row, "relation")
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

            if action == "reports":
                return case_reports.index(db, cid)
            if action in ("report", "saveReport", "reviewReport", "collectReport"):
                result = case_reports.open_report(
                    db, case, body, now, document_store, self.graph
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
                return case_board.board(db, cid, self.graph)
            if action in ("saveFinding", "removeFinding"):
                result = case_board.change(db, cid, body, now, document_store)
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
                kind = text(body, "kind")
                if live_mode:
                    if kind in ("company", "entity"):
                        item = self.live_explorer.get_node(text(body, "id"))
                        if item["kind"] not in (KINDS | LIVE_ENTITY_KINDS):
                            raise ValueError("Choose a supported public record.")
                        token, details = item["id"], {"center": item}
                        kind = "company"
                    elif kind == "pin":
                        item = self.live_explorer.get_node(text(body, "id"))
                        e = self.live_explorer.verify_edge(
                            item["id"], text(body, "peer"), text(body, "relation")
                        )
                        token = case_board.pin_token(
                            item["id"], e["peer"]["id"], e["relation"]
                        )
                        details = {
                            "center": item,
                            "edge": e,
                            "source_node": e["source_node"],
                            "target_node": e["target_node"],
                        }
                    elif kind == "path":
                        verified_chain = self.live_explorer.verify_path_chain(
                            body.get("steps")
                        )
                        token = json.dumps(
                            [
                                [s["from"]["id"], s["to"]["id"], s["relation"]]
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
                db.execute(
                    """INSERT INTO entry VALUES(?,?,?,?,?,?)
                              ON CONFLICT(case_id,kind,token) DO UPDATE SET added=excluded.added""",
                    (uuid.uuid4().hex, cid, kind, token, json.dumps(details), now),
                )
            elif action not in ("open", "create"):
                raise ValueError("Unknown case action.")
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
