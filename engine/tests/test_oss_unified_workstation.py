"""Unified Open-Source Workstation & Live Public API Tests.

Verifies:
  1. Zero-SQLite workstation (`/explore`, `/companies`, `/cases`) wired to live `/api/v1/*`.
  2. Tiered Free (1-hop) vs. API Key (`CHATWITH_API_KEY`, 2–3 hop) onboarding,
     Authorization header forwarding, 401/402/403/429 calm upgrade responses,
     SSRF/redirect protections, and zero raw-key leakage.
  3. MCP stdio server (`scripts/mcp_stdio_server.py`) defaults to live public API
     with zero fictional Cascade Aerospace leakage unless `--demo` is passed.
  4. Pre-release `--demo` isolation across UI (`app/ui_template.py`), `workspace_state`,
     `scripts/investigate.py`, and `scripts/local_setup.py`.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlparse

from app.server import CSRF_HEADER, create_server, get_csrf_token
from app.ui_template import render_app_html
from app.workspace_state import LocalAppState
from scripts.mcp_stdio_server import handle_rpc
from sources.live_api import (
    LABS_PORTAL_URL,
    SIGNUP_URL,
    LiveCongressApiClient,
    save_local_api_key,
    validate_api_base_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _make_mock_live_api() -> tuple[HTTPServer, threading.Thread, str, dict[str, Any]]:
    """Spin up a loopback mock of https://chatwithcongress.com/api/v1/*."""
    state: dict[str, Any] = {
        "requests": [],
        "force_status": None,
        "force_neighborhood_status": None,
        "confirm_multihop": False,
        "confirm_multihop_unauth": False,
        "extra_headers": {},
        "extra_body": {},
        "redirect_to": None,
    }

    entities: dict[str, dict[str, Any]] = {
        "bill:119-hr-1968": {
            "entity_id": "bill:119-hr-1968",
            "kind": "bill",
            "label": "Full-Year Continuing Appropriations Act, 2025",
            "record": {"bill_id": "119-hr-1968", "congress": 119},
            "released_panels": ["facts", "sponsors", "lobbying", "lobby_pacs"],
            "held_panels": [],
            "citations": [
                {
                    "publisher": "Congress.gov",
                    "label": "119-hr-1968",
                    "url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                }
            ],
        },
        "lobbying:6597:108802": {
            "entity_id": "lobbying:6597:108802",
            "kind": "lobbying",
            "label": "BOEING COMPANY",
            "record": {"id": "6597:108802", "filings": 4},
            "released_panels": ["client", "bills"],
            "held_panels": [],
            "citations": [
                {
                    "publisher": "Senate LDA",
                    "label": "LDA 6597:108802",
                    "url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
                }
            ],
        },
        "pac:C00142711": {
            "entity_id": "pac:C00142711",
            "kind": "pac",
            "label": "THE BOEING COMPANY PAC",
            "record": {"committee_id": "C00142711"},
            "released_panels": ["pac", "recipients"],
            "held_panels": [],
            "citations": [
                {
                    "publisher": "FEC",
                    "label": "PAC C00142711",
                    "url": "https://www.fec.gov/data/committee/C00142711/",
                }
            ],
        },
        "member:C001053": {
            "entity_id": "member:C001053",
            "kind": "member",
            "label": "Rep. Cole, Tom [R-OK-4]",
            "record": {"bioguide_id": "C001053"},
            "released_panels": ["profile", "bills_sponsored"],
            "held_panels": [],
            "citations": [
                {
                    "publisher": "Congress.gov",
                    "label": "Member C001053",
                    "url": "https://www.congress.gov/member/C001053",
                }
            ],
        },
        "ticker:BA": {
            "entity_id": "ticker:BA",
            "kind": "ticker",
            "label": "BOEING CO",
            "record": {"ticker": "BA", "rows": [{"cik": "12927", "title": "BOEING CO"}]},
            "released_panels": ["sec_edgar"],
            "held_panels": [],
            "citations": [
                {
                    "publisher": "SEC EDGAR",
                    "label": "CIK 0000012927",
                    "url": "https://www.sec.gov/edgar/browse/?CIK=0000012927",
                }
            ],
        },
    }

    neighborhoods: dict[str, dict[str, Any]] = {
        "bill:119-hr-1968": {
            "center": {
                "id": "bill:119-hr-1968",
                "kind": "bill",
                "label": "119-HR-1968: Full-Year Continuing Appropriations Act, 2025",
                "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
            },
            "nodes": [
                {
                    "id": "bill:119-hr-1968",
                    "kind": "bill",
                    "label": "119-HR-1968: Full-Year Continuing Appropriations Act, 2025",
                    "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                },
                {
                    "id": "lobbying:6597:108802",
                    "kind": "lobbying",
                    "label": "BOEING COMPANY",
                    "source_url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
                },
                {
                    "id": "member:C001053",
                    "kind": "member",
                    "label": "Rep. Cole, Tom [R-OK-4]",
                    "source_url": "https://www.congress.gov/member/C001053",
                },
            ],
            "edges": [
                {
                    "edge_id": "lda-bill:6597:108802->119-hr-1968",
                    "source": "lobbying:6597:108802",
                    "target": "bill:119-hr-1968",
                    "type": "NAMED_IN_LD2",
                    "state": "verified",
                    "connection_what": "BOEING COMPANY named 119-HR-1968 in 4 LDA filings.",
                    "connection_when": "2025-Q1",
                    "source_url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
                    "conclusion_scope": "Documents LDA bill mention only; does not establish influence.",
                    "attributes": {"filings": 4},
                },
                {
                    "edge_id": "sponsored:C001053->119-hr-1968",
                    "source": "member:C001053",
                    "target": "bill:119-hr-1968",
                    "type": "SPONSORED",
                    "state": "verified",
                    "connection_what": "Rep. Cole, Tom sponsored 119-HR-1968.",
                    "connection_when": "2025-03-10",
                    "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                    "conclusion_scope": "Documents primary sponsorship in GPO BILLSTATUS.",
                    "attributes": {"role": "sponsor"},
                },
            ],
            "stats": {"node_count": 3, "edge_count": 2, "truncated": False, "limit": 50},
            "released_panels": ["sponsors", "lobbying"],
            "held_panels": [],
            "limitations": ["Public filing references do not establish causation."],
        },
        "lobbying:6597:108802": {
            "center": {
                "id": "lobbying:6597:108802",
                "kind": "lobbying",
                "label": "BOEING COMPANY",
                "source_url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
            },
            "nodes": [
                {
                    "id": "lobbying:6597:108802",
                    "kind": "lobbying",
                    "label": "BOEING COMPANY",
                    "source_url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
                },
                {
                    "id": "bill:119-hr-1968",
                    "kind": "bill",
                    "label": "119-HR-1968: Full-Year Continuing Appropriations Act, 2025",
                    "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                },
                {
                    "id": "pac:C00142711",
                    "kind": "pac",
                    "label": "THE BOEING COMPANY PAC",
                    "source_url": "https://www.fec.gov/data/committee/C00142711/",
                },
            ],
            "edges": [
                {
                    "edge_id": "lda-bill:6597:108802->119-hr-1968",
                    "source": "lobbying:6597:108802",
                    "target": "bill:119-hr-1968",
                    "type": "NAMED_IN_LD2",
                    "state": "verified",
                    "connection_what": "BOEING COMPANY named 119-HR-1968 in 4 LDA filings.",
                    "connection_when": "2025-Q1",
                    "source_url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
                    "conclusion_scope": "Documents LDA bill mention only; does not establish influence.",
                    "attributes": {"filings": 4},
                },
                {
                    "edge_id": "lda-pac:6597:108802->C00142711",
                    "source": "lobbying:6597:108802",
                    "target": "pac:C00142711",
                    "type": "LINKED_PAC",
                    "state": "verified",
                    "connection_what": "Reviewed crosswalk links BOEING COMPANY to THE BOEING COMPANY PAC.",
                    "connection_when": "2025 LD-203",
                    "source_url": "https://www.fec.gov/data/committee/C00142711/",
                    "conclusion_scope": "Reviewed organization-to-PAC link only.",
                    "attributes": {"review_class": "A_LD203_PACNAME"},
                },
            ],
            "stats": {"node_count": 3, "edge_count": 2, "truncated": False, "limit": 50},
            "released_panels": ["client", "bills"],
            "held_panels": [],
            "limitations": [],
        },
        "pac:C00142711": {
            "center": {
                "id": "pac:C00142711",
                "kind": "pac",
                "label": "THE BOEING COMPANY PAC",
                "source_url": "https://www.fec.gov/data/committee/C00142711/",
            },
            "nodes": [
                {
                    "id": "pac:C00142711",
                    "kind": "pac",
                    "label": "THE BOEING COMPANY PAC",
                    "source_url": "https://www.fec.gov/data/committee/C00142711/",
                },
                {
                    "id": "member:C001053",
                    "kind": "member",
                    "label": "Rep. Cole, Tom [R-OK-4]",
                    "source_url": "https://www.congress.gov/member/C001053",
                },
            ],
            "edges": [
                {
                    "edge_id": "pac-gift:C00142711->C001053",
                    "source": "pac:C00142711",
                    "target": "member:C001053",
                    "type": "GAVE_DIRECTLY_TO",
                    "state": "verified",
                    "connection_what": "THE BOEING COMPANY PAC reported $5,000 in direct PAC gifts to Rep. Cole.",
                    "connection_when": "2025-02-15",
                    "source_url": "https://www.fec.gov/data/committee/C00142711/",
                    "conclusion_scope": "FEC direct committee transfer only; does not establish vote causation.",
                    "attributes": {"total_usd": "5000"},
                }
            ],
            "stats": {"node_count": 2, "edge_count": 1, "truncated": False, "limit": 50},
            "released_panels": ["pac", "recipients"],
            "held_panels": [],
            "limitations": [],
        },
        "member:C001053": {
            "center": {
                "id": "member:C001053",
                "kind": "member",
                "label": "Rep. Cole, Tom [R-OK-4]",
                "source_url": "https://www.congress.gov/member/C001053",
            },
            "nodes": [
                {
                    "id": "member:C001053",
                    "kind": "member",
                    "label": "Rep. Cole, Tom [R-OK-4]",
                    "source_url": "https://www.congress.gov/member/C001053",
                },
                {
                    "id": "bill:119-hr-1968",
                    "kind": "bill",
                    "label": "119-HR-1968: Full-Year Continuing Appropriations Act, 2025",
                    "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                },
            ],
            "edges": [
                {
                    "edge_id": "sponsored:C001053->119-hr-1968",
                    "source": "member:C001053",
                    "target": "bill:119-hr-1968",
                    "type": "SPONSORED",
                    "state": "verified",
                    "connection_what": "Rep. Cole, Tom sponsored 119-HR-1968.",
                    "connection_when": "2025-03-10",
                    "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                    "conclusion_scope": "Documents primary sponsorship in GPO BILLSTATUS.",
                    "attributes": {"role": "sponsor"},
                }
            ],
            "stats": {"node_count": 2, "edge_count": 1, "truncated": False, "limit": 50},
            "released_panels": ["profile", "bills_sponsored"],
            "held_panels": [],
            "limitations": [],
        },
    }

    search_catalog = [
        {
            "entity_id": "lobbying:6597:108802",
            "kind": "lobbying",
            "label": "BOEING COMPANY",
            "subtitle": "LDA Lobbying Client",
            "api_url": "/api/v1/entities/lobbying%3A6597%3A108802",
            "graph_url": "/api/v1/graph/neighborhood?id=lobbying%3A6597%3A108802",
            "source_url": "https://lda.gov/filings/public/filing/c3db01f8-831f-4ed4-b55e-5667fe3c3d42/print/",
            "metadata": {"client_id": "6597:108802"},
        },
        {
            "entity_id": "pac:C00142711",
            "kind": "pac",
            "label": "THE BOEING COMPANY PAC",
            "subtitle": "FEC Committee C00142711",
            "api_url": "/api/v1/entities/pac%3AC00142711",
            "graph_url": "/api/v1/graph/neighborhood?id=pac%3AC00142711",
            "source_url": "https://www.fec.gov/data/committee/C00142711/",
            "metadata": {"committee_id": "C00142711"},
        },
        {
            "entity_id": "bill:119-hr-1968",
            "kind": "bill",
            "label": "119-HR-1968: Full-Year Continuing Appropriations Act, 2025",
            "subtitle": "119th Congress Bill",
            "api_url": "/api/v1/entities/bill%3A119-hr-1968",
            "graph_url": "/api/v1/graph/neighborhood?id=bill%3A119-hr-1968",
            "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
            "metadata": {"bill_id": "119-hr-1968"},
        },
        {
            "entity_id": "member:C001053",
            "kind": "member",
            "label": "Rep. Cole, Tom [R-OK-4]",
            "subtitle": "House Member",
            "api_url": "/api/v1/entities/member%3AC001053",
            "graph_url": "/api/v1/graph/neighborhood?id=member%3AC001053",
            "source_url": "https://www.congress.gov/member/C001053",
            "metadata": {"bioguide_id": "C001053"},
        },
        {
            "entity_id": "ticker:BA",
            "kind": "sec_company",
            "label": "BOEING CO",
            "subtitle": "SEC Ticker BA",
            "api_url": "/api/v1/entities/ticker%3ABA",
            "graph_url": None,
            "source_url": "https://www.sec.gov/edgar/browse/?CIK=0000012927",
            "metadata": {"ticker": "BA"},
        },
    ]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def _reply(self, payload: Any, code: int = 200, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for hk, hv in (state.get("extra_headers") or {}).items():
                self.send_header(hk, hv)
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            state["requests"].append(
                {
                    "path": parsed.path,
                    "qs": qs,
                    "auth": self.headers.get("Authorization"),
                }
            )
            if state["force_status"] is not None:
                self._reply({"error": "forced"}, int(state["force_status"]))
                return

            if state.get("redirect_to") and not qs.get("redirected"):
                target = str(state["redirect_to"])
                sep = "&" if "?" in target else "?"
                self.send_response(302)
                self.send_header("Location", f"{target}{sep}redirected=1")
                self.end_headers()
                return

            if parsed.path == "/api/v1/redirect-404":
                self._reply({"error": "missing"}, 404)
                return

            if parsed.path == "/api/v1/redirect-500":
                self._reply({"error": "upstream boom"}, 500)
                return

            if parsed.path == "/api/v1/redirect-204":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                for hk, hv in (state.get("extra_headers") or {}).items():
                    self.send_header(hk, hv)
                self.end_headers()
                return

            if parsed.path == "/api/v1/redirect-bad-json":
                raw = b"not valid {json"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for hk, hv in (state.get("extra_headers") or {}).items():
                    self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/v1/search":
                q = (qs.get("q") or [""])[0].strip().lower()
                t = (qs.get("type") or ["all"])[0].strip().lower()
                hits = [
                    it
                    for it in search_catalog
                    if (q in it["label"].lower() or q in it["entity_id"].lower())
                    and (
                        t == "all"
                        or (t == "lobbying" and it["kind"] == "lobbying")
                        or (t == "pacs" and it["kind"] == "pac")
                        or (t == "bills" and it["kind"] == "bill")
                        or (t == "members" and it["kind"] == "member")
                        or (t == "sec" and it["kind"] in ("sec_company", "gleif_org", "irs_org"))
                    )
                ]
                data_obj = {"query": q, "type": t, "results": hits, "unavailable_sources": []}
                extra = dict(state.get("extra_body") or {})
                extra_data = extra.pop("data", None)
                if isinstance(extra_data, dict):
                    data_obj.update(extra_data)
                body = {"data": data_obj, "citations": [], **extra}
                self._reply(body)
                return

            if parsed.path.startswith("/api/v1/entities/"):
                eid = unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                ent = entities.get(eid)
                if not ent:
                    self._reply({"error": "not found"}, 404)
                    return
                self._reply({"data": ent, "citations": ent.get("citations") or []})
                return

            if parsed.path == "/api/v1/graph/neighborhood":
                if state["force_neighborhood_status"] is not None:
                    self._reply({"error": "forced neighborhood status"}, int(state["force_neighborhood_status"]))
                    return
                eid = (qs.get("id") or [""])[0]
                req_depth = int((qs.get("depth") or ["1"])[0])
                nbr = neighborhoods.get(eid)
                if not nbr:
                    self._reply({"error": "not found"}, 404)
                    return
                if (
                    (state.get("confirm_multihop") and self.headers.get("Authorization"))
                    or state.get("confirm_multihop_unauth")
                ) and req_depth >= 2:
                    payload_nbr = {
                        **nbr,
                        "stats": {
                            **(nbr.get("stats") or {}),
                            "depth_requested": req_depth,
                            "depth_completed": req_depth,
                        },
                    }
                    self._reply({"data": payload_nbr, "citations": []})
                    return
                self._reply({"data": nbr, "citations": []})
                return

            self._reply({"error": "unknown"}, 404)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, f"http://127.0.0.1:{port}", state


class UnifiedZeroSqliteWorkstationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_srv, self.mock_thread, self.mock_base, self.mock_state = _make_mock_live_api()
        self.addCleanup(self._stop_mock)
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        # Empty data_dir: ZERO connections.sqlite, ZERO company-reviews.sqlite!
        self.server, self.app_state = create_server(
            host="127.0.0.1",
            port=0,
            data_dir=Path(self._td.name) / "fresh_clone_state",
            allow_demo=False,
            api_base_url=self.mock_base,
            api_key="",  # force free tier regardless of host env
            _allow_loopback_for_tests=True,
            _allow_insecure_http_auth_for_tests=True,
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.token = get_csrf_token(self.server)
        self.srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.srv_thread.start()
        self.addCleanup(self._stop_app)

    def _stop_mock(self) -> None:
        self.mock_srv.shutdown()
        self.mock_srv.server_close()
        self.mock_thread.join(timeout=3)

    def _stop_app(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.srv_thread.join(timeout=3)

    def _get(self, path: str, headers: dict[str, str] | None = None) -> tuple[int, Any]:
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read().decode("utf-8")
                try:
                    return r.status, json.loads(raw)
                except ValueError:
                    return r.status, raw
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8")
            finally:
                exc.close()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw

    def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": self.base,
                CSRF_HEADER: self.token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8")
            finally:
                exc.close()
            return exc.code, json.loads(raw)

    def test_zero_sqlite_explore_companies_and_cases_end_to_end(self) -> None:
        # 1. /explore info reports live_public_api mode & free tier
        st, info = self._post("/api/local/explore", {"action": "info"})
        self.assertEqual(st, 200)
        self.assertEqual(info["mode"], "live_public_api")
        self.assertEqual(info["apiTier"]["mode"], "free")
        self.assertEqual(info["apiTier"]["max_default_depth"], 1)

        # 2. /explore live search & 1-hop neighborhood + 2-hop path
        st, found = self._post("/api/local/explore", {"action": "search", "query": "Boeing"})
        self.assertEqual(st, 200)
        ids = {m["id"] for m in found["matches"]}
        self.assertIn("lobbying:6597:108802", ids)
        self.assertIn("pac:C00142711", ids)
        self.assertNotIn("Cascade Aerospace", json.dumps(found))

        st, nbr = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 1})
        self.assertEqual(st, 200)
        self.assertEqual(nbr["center"]["id"], "bill:119-hr-1968")
        self.assertEqual(nbr["total"], 2)
        self.assertTrue(all(e["url"].startswith("https://") for e in nbr["edges"]))

        st, route = self._post("/api/local/explore", {"action": "path", "id": "lobbying:6597:108802", "target": "member:C001053"})
        self.assertEqual(st, 200)
        self.assertEqual(len(route["steps"]), 2)

        # Non-graphable SEC ticker dossier works gracefully without crashing
        st, sec_nbr = self._post("/api/local/explore", {"action": "neighbors", "id": "ticker:BA"})
        self.assertEqual(st, 200)
        self.assertEqual(sec_nbr["center"]["id"], "ticker:BA")
        self.assertEqual(sec_nbr["edges"], [])

        # 3. /companies lookup, compare, approve, reopen with ZERO pre-existing company-reviews.sqlite!
        st, qlist = self._post("/api/local/companies", {"action": "list"})
        self.assertEqual(st, 200)
        self.assertEqual(qlist["mode"], "live_public_api")
        self.assertEqual(qlist["counts"]["pending"], 0)

        st, lookup = self._post("/api/local/companies", {"action": "lookup", "query": "Boeing"})
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(lookup["matches"]), 2)

        st, pair = self._post(
            "/api/local/companies",
            {"action": "add", "a": "lobbying:6597:108802", "b": "ticker:BA"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(pair["status"], "pending")

        st, approved = self._post(
            "/api/local/companies",
            {
                "action": "decide",
                "id": pair["id"],
                "status": "approved",
                "version": 0,
                "snapshot": pair["snapshot"],
                "note": "Checked SEC CIK and LDA filings",
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(approved["status"], "approved")

        # 4. /cases local vault works with ZERO connections.sqlite & verifies pinned live citations!
        st, clist = self._post("/api/local/cases", {"action": "list"})
        self.assertEqual(st, 200)
        self.assertEqual(clist["mode"], "live_public_api")

        st, created = self._post("/api/local/cases", {"action": "create", "name": "Live Appropriations Review"})
        self.assertEqual(st, 200)
        cid = created["id"]

        # Save live company & server-verified live pin (forged client URL is ignored!)
        st, saved_co = self._post("/api/local/cases", {"action": "save", "case": cid, "kind": "company", "id": "lobbying:6597:108802"})
        self.assertEqual(st, 200)
        self.assertEqual(saved_co["entries"][0]["data"]["center"]["id"], "lobbying:6597:108802")

        st, saved_pin = self._post(
            "/api/local/cases",
            {
                "action": "save",
                "case": cid,
                "kind": "pin",
                "id": "bill:119-hr-1968",
                "peer": "lobbying:6597:108802",
                "relation": "mention",
                "url": "https://forged.evil.example/nope",
            },
        )
        self.assertEqual(st, 200)
        pin_entry = next(e for e in saved_pin["entries"] if e["kind"] == "pin")
        self.assertTrue(pin_entry["data"]["edge"]["url"].startswith("https://lda.gov/"))

        # Upload a local document (stays strictly local — never sent to mock API!)
        req_count_before = len(self.mock_state["requests"])
        doc_bytes = b"Local private memo: BOEING COMPANY lobbying review notes."
        st, up = self._post(
            "/api/local/cases",
            {
                "action": "upload",
                "case": cid,
                "name": "private_memo.txt",
                "content": base64.b64encode(doc_bytes).decode("ascii"),
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(up["document"]["sha256"]), 64)
        self.assertEqual(len(self.mock_state["requests"]), req_count_before)

        # Evidence Board finding citing both the live pinned citation and local document
        st, board = self._post(
            "/api/local/cases",
            {
                "action": "saveFinding",
                "case": cid,
                "title": "LD-2 filing cites 119-HR-1968",
                "date": "2025-03-15",
                "status": "checked",
                "notes": "Verified against LDA primary URL and local memo.",
                "sources": [
                    {"kind": "pin", "id": pin_entry["key"], "role": "supports", "locator": "LD-2 2025 Q1"},
                    {
                        "kind": "document",
                        "id": up["document"]["id"],
                        "sha256": up["document"]["sha256"],
                        "role": "context",
                        "locator": "Line 1",
                    },
                ],
            },
        )
        self.assertEqual(st, 200)
        self.assertIn("id", board)
        st_b, full_board = self._post("/api/local/cases", {"action": "board", "case": cid})
        self.assertEqual(st_b, 200)
        self.assertEqual(len(full_board["findings"]), 1)

        # On-device document report works offline with zero connections.sqlite!
        st, doc_rep = self._post("/api/local/cases", {"action": "startDocumentReport", "case": cid})
        self.assertEqual(st, 200)
        self.assertIn("Document review", doc_rep["text"])
        self.assertIn("Read text from 1 of 1 files", doc_rep["text"])

    def test_tiered_api_key_onboarding_multihop_upgrade_and_zero_leak(self) -> None:
        # 1. Free tier status check
        st, tier = self._get("/api/local/api-tier")
        self.assertEqual(st, 200)
        self.assertEqual(tier["mode"], "free")
        self.assertEqual(tier["max_default_depth"], 1)
        self.assertEqual(tier["signup_url"], SIGNUP_URL)
        self.assertEqual(tier["labs_portal_url"], LABS_PORTAL_URL)

        st, status_payload = self._get("/api/local/status")
        self.assertEqual(st, 200)
        self.assertEqual(status_payload["api_tier"]["mode"], "free")
        self.assertEqual(status_payload["workstation_mode"], "live_public_api")

        # 2. Free tier trying depth=2 gets calm 402 upgrade callout
        st, upg = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 402)
        self.assertTrue(upg["upgrade_required"])
        self.assertIn("chatwithcongress.com/developers", upg["error"])
        self.assertEqual(upg["signup_url"], SIGNUP_URL)

        # 3. Upstream HTTP 429 / 401 / 403 surfaces calm upgrade banner
        for forced in (401, 402, 403, 429):
            self.mock_state["force_status"] = forced
            st, err = self._post("/api/local/explore", {"action": "search", "query": "Boeing"})
            self.assertEqual(st, forced)
            self.assertTrue(err["upgrade_required"])
            self.assertIn("chatwithcongress.com/developers", err["error"])
        self.mock_state["force_status"] = None

        # 4. Configure API key locally (constructed dynamically so static secret scanners stay clean)
        synthetic_key = "cwb_" + "live_" + "unitTest998877"
        st, updated = self._post("/api/local/api-tier", {"api_key": synthetic_key, "persist": True})
        self.assertEqual(st, 200)
        self.assertEqual(updated["mode"], "api_key_configured")
        self.assertEqual(updated["max_default_depth"], 3)
        self.assertFalse(updated["entitlement_verified"])
        self.assertIn("server enforces your tier", updated["status_note"])
        self.assertNotIn(synthetic_key, json.dumps(updated))

        # Verify GET /api/local/api-tier, /api/local/status, /, /explore NEVER leak raw key!
        for route in ("/api/local/api-tier", "/api/local/status", "/", "/explore"):
            st_r, body_r = self._get(route)
            self.assertEqual(st_r, 200)
            self.assertNotIn(synthetic_key, json.dumps(body_r) if not isinstance(body_r, str) else body_r)
        self.assertNotIn(synthetic_key, repr(self.app_state.live_api))

        # 5. Depth=2 traversal now succeeds and forwards Authorization: Bearer <key>!
        self.mock_state["requests"].clear()
        st, deep = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 200)
        self.assertEqual(deep["depth"], 2)
        peer_ids = {e["peer"]["id"] for e in deep["edges"]}
        # Hop 2 discovered pac:C00142711 via lobbying:6597:108802!
        self.assertIn("pac:C00142711", peer_ids)
        self.assertTrue(
            any(r["auth"] == f"Bearer {synthetic_key}" for r in self.mock_state["requests"]),
            self.mock_state["requests"],
        )

        # 6. Disconnect key returns to Free tier
        st, cleared = self._post("/api/local/api-tier", {"api_key": "", "persist": True})
        self.assertEqual(st, 200)
        self.assertEqual(cleared["mode"], "free")
        self.assertEqual(cleared["max_default_depth"], 1)

    def test_multihop_path_never_collapses_into_direct_bill_to_pac_pin(self) -> None:
        # Configure key so depth=2 returns H.R. 1968 <- BOEING COMPANY -> THE BOEING COMPANY PAC
        synthetic_key = "cwb_" + "live_" + "multiHop9988"
        st, _ = self._post("/api/local/api-tier", {"api_key": synthetic_key, "persist": False})
        self.assertEqual(st, 200)

        st, deep = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 200)
        pac_edge = next(e for e in deep["edges"] if e["peer"]["id"] == "pac:C00142711")
        self.assertFalse(pac_edge["is_direct"])
        self.assertEqual(pac_edge["hop"], 2)
        # Exact direct endpoints of hop 2 preserved (BOEING COMPANY -> THE BOEING COMPANY PAC)
        self.assertEqual(pac_edge["source_node"]["id"], "lobbying:6597:108802")
        self.assertEqual(pac_edge["target_node"]["id"], "pac:C00142711")
        self.assertEqual([n["id"] for n in pac_edge["via"]], ["lobbying:6597:108802"])
        self.assertEqual(len(pac_edge["chain"]), 2)
        self.assertEqual(pac_edge["chain"][0]["from"]["id"], "bill:119-hr-1968")
        self.assertEqual(pac_edge["chain"][0]["to"]["id"], "lobbying:6597:108802")
        self.assertEqual(pac_edge["chain"][1]["from"]["id"], "lobbying:6597:108802")
        self.assertEqual(pac_edge["chain"][1]["to"]["id"], "pac:C00142711")

        # Create case and attempt to save a collapsed direct bill -> PAC pin: MUST BE REJECTED!
        st, created = self._post("/api/local/cases", {"action": "create", "name": "Multi-Hop Fidelity"})
        self.assertEqual(st, 200)
        cid = created["id"]

        st_bad, err_bad = self._post(
            "/api/local/cases",
            {
                "action": "save",
                "case": cid,
                "kind": "pin",
                "id": "bill:119-hr-1968",
                "peer": "pac:C00142711",
                "relation": "link",
            },
        )
        self.assertEqual(st_bad, 400)
        self.assertIn("No direct connection", err_bad["error"])

        # Saving the real direct hop (BOEING COMPANY -> THE BOEING COMPANY PAC) SUCCEEDS!
        st_direct, saved_direct = self._post(
            "/api/local/cases",
            {
                "action": "save",
                "case": cid,
                "kind": "pin",
                "id": "lobbying:6597:108802",
                "peer": "pac:C00142711",
                "relation": "link",
            },
        )
        self.assertEqual(st_direct, 200)
        pin = next(e for e in saved_direct["entries"] if e["kind"] == "pin")
        self.assertEqual(pin["data"]["source_node"]["id"], "lobbying:6597:108802")
        self.assertEqual(pin["data"]["target_node"]["id"], "pac:C00142711")

        # Saving the explicit 2-hop path preserves BOTH real direct hops and intermediate BOEING COMPANY!
        st_path, saved_path = self._post(
            "/api/local/cases",
            {
                "action": "save",
                "case": cid,
                "kind": "path",
                "steps": [
                    {"from": "bill:119-hr-1968", "to": "lobbying:6597:108802", "relation": "mention"},
                    {"from": "lobbying:6597:108802", "to": "pac:C00142711", "relation": "link"},
                ],
            },
        )
        self.assertEqual(st_path, 200)
        path_entry = next(e for e in saved_path["entries"] if e["kind"] == "path")
        self.assertEqual(path_entry["data"]["start"]["id"], "bill:119-hr-1968")
        self.assertEqual(path_entry["data"]["end"]["id"], "pac:C00142711")
        self.assertEqual([n["id"] for n in path_entry["data"]["intermediates"]], ["lobbying:6597:108802"])
        self.assertEqual(len(path_entry["data"]["steps"]), 2)

        # Evidence board refuses citing a multi-hop path as "supports" (context only)
        st_sup, _ = self._post(
            "/api/local/cases",
            {
                "action": "saveFinding",
                "case": cid,
                "title": "Should not support directly",
                "date": "2025-03-15",
                "status": "draft",
                "notes": "Test",
                "sources": [{"kind": "pin", "id": path_entry["key"], "role": "supports", "locator": "2-hop"}],
            },
        )
        self.assertEqual(st_sup, 400)

        # Citing the 2-hop path as "context" succeeds, and pinning BOTH direct hops separately
        # MUST keep the saved path citation independently visible on the board!
        st_ctx, saved_finding = self._post(
            "/api/local/cases",
            {
                "action": "saveFinding",
                "case": cid,
                "title": "Context path finding",
                "date": "2025-03-15",
                "status": "draft",
                "notes": "Context only multi-hop trail.",
                "sources": [{"kind": "pin", "id": path_entry["key"], "role": "context", "locator": "2-hop"}],
            },
        )
        self.assertEqual(st_ctx, 200)
        self.assertTrue(saved_finding["id"])

        # Now pin the other direct hop (bill -> Boeing) so BOTH constituent direct hops are pinned!
        st_hop1, saved_hop1 = self._post(
            "/api/local/cases",
            {
                "action": "save",
                "case": cid,
                "kind": "pin",
                "id": "bill:119-hr-1968",
                "peer": "lobbying:6597:108802",
                "relation": "mention",
            },
        )
        self.assertEqual(st_hop1, 200)
        direct_pins = [e for e in saved_hop1["entries"] if e["kind"] == "pin"]
        self.assertEqual(len(direct_pins), 2)

        st_board, board_data = self._post("/api/local/cases", {"action": "board", "case": cid})
        self.assertEqual(st_board, 200)
        event_pins = {e["pin"]: e for e in board_data["events"] if e.get("pin")}
        # Saved path event MUST still be present alongside BOTH direct pinned edges!
        self.assertIn(path_entry["key"], event_pins)
        path_event = event_pins[path_entry["key"]]
        self.assertEqual(path_event["kind"], "path")
        self.assertTrue(path_event["contextOnly"])
        self.assertEqual(len(path_event["path"]["steps"]), 2)
        self.assertEqual([n["id"] for n in path_event["path"]["intermediates"]], ["lobbying:6597:108802"])
        for dp in direct_pins:
            self.assertIn(dp["key"], event_pins)

        # Verify board.js locks path citations strictly to context-only role
        board_js = (REPO_ROOT / "engine" / "reader" / "assets" / "board.js").read_text(encoding="utf-8")
        self.assertIn("source?.event?.contextOnly", board_js)
        self.assertIn('source?.event?.kind === "path"', board_js)
        self.assertIn('held ? "context" : ref?.role || "supports"', board_js)

    def test_entitlement_verified_only_on_confirmed_multihop_and_resets_on_402(self) -> None:
        """Exact sequence: configure key (False) -> search 200 (False) -> depth=2 402 (False) -> depth=2 200 (True) -> depth=2 402 (False)."""
        synthetic_key = "cwb_" + "live_" + "entitlementSeq01"

        # 1. Configure key -> starts unverified (False)
        st, tier = self._post("/api/local/api-tier", {"api_key": synthetic_key, "persist": False})
        self.assertEqual(st, 200)
        self.assertEqual(tier["mode"], "api_key_configured")
        self.assertFalse(tier["entitlement_verified"])

        # 2. Public /api/v1/search HTTP 200 MUST NOT flip entitlement_verified to True!
        st, search_res = self._post("/api/local/explore", {"action": "search", "query": "Boeing"})
        self.assertEqual(st, 200)
        self.assertTrue(search_res["matches"])
        _, tier = self._get("/api/local/api-tier")
        self.assertFalse(tier["entitlement_verified"])

        # 3. Authenticated depth=2 returning 200 WITHOUT multi-hop confirmation also keeps False
        self.mock_state["confirm_multihop"] = False
        st, _ = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 200)
        _, tier = self._get("/api/local/api-tier")
        self.assertFalse(tier["entitlement_verified"])

        # 4. depth=2 returning HTTP 402 stays False
        self.mock_state["force_neighborhood_status"] = 402
        st, upg = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 402)
        self.assertTrue(upg["upgrade_required"])
        _, tier = self._get("/api/local/api-tier")
        self.assertFalse(tier["entitlement_verified"])

        # 5. Authenticated depth=2 returning HTTP 200 with server-confirmed multi-hop sets True!
        self.mock_state["force_neighborhood_status"] = None
        self.mock_state["confirm_multihop"] = True
        st, _ = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 200)
        _, tier = self._get("/api/local/api-tier")
        self.assertTrue(tier["entitlement_verified"])

        # 6. Subsequent depth=2 returning HTTP 402 MUST reset entitlement_verified back to False!
        self.mock_state["force_neighborhood_status"] = 402
        st, _ = self._post("/api/local/explore", {"action": "neighbors", "id": "bill:119-hr-1968", "depth": 2})
        self.assertEqual(st, 402)
        _, tier = self._get("/api/local/api-tier")
        self.assertFalse(tier["entitlement_verified"])

        # 7. Explicit paid entitlement header confirms True, and subsequent 401/403 resets False
        self.mock_state["force_neighborhood_status"] = None
        self.mock_state["confirm_multihop"] = False
        self.mock_state["extra_headers"] = {"X-ChatWith-Tier": "pro"}
        st, _ = self._post("/api/local/explore", {"action": "search", "query": "Boeing"})
        self.assertEqual(st, 200)
        _, tier = self._get("/api/local/api-tier")
        self.assertTrue(tier["entitlement_verified"])

        self.mock_state["extra_headers"] = {}
        for status_code in (401, 403):
            self.mock_state["extra_headers"] = {"X-ChatWith-Tier": "pro"}
            self._post("/api/local/explore", {"action": "search", "query": "Boeing"})
            self.mock_state["extra_headers"] = {}
            self.mock_state["force_status"] = status_code
            st_err, _ = self._post("/api/local/explore", {"action": "search", "query": "Boeing"})
            self.assertEqual(st_err, status_code)
            _, tier = self._get("/api/local/api-tier")
            self.assertFalse(tier["entitlement_verified"])
        self.mock_state["force_status"] = None

    def test_entitlement_edge_cases_nokey_redirect_strip_and_explicit_false(self) -> None:
        """Edge cases: no-key is strictly False, auth-stripped redirects reset on all outcomes, explicit false resets True."""
        # 1. Client WITHOUT an API key MUST strictly report entitlement_verified == False
        #    even when upstream responds with X-ChatWith-Tier: pro or depth_completed: 2!
        free_client = LiveCongressApiClient(base_url=self.mock_base, api_key="", allow_loopback=True)
        self.assertFalse(free_client.tier_info()["entitlement_verified"])
        self.mock_state["extra_headers"] = {"X-ChatWith-Tier": "pro", "X-ChatWith-Max-Depth": "3"}
        self.mock_state["confirm_multihop"] = True
        self.mock_state["confirm_multihop_unauth"] = True
        try:
            res = free_client.search("Boeing")
            self.assertEqual(res["status"], "ok")
            self.assertFalse(free_client.tier_info()["entitlement_verified"])
            # Direct unkeyed get_graph_neighborhood(depth=2) is locally blocked as 402 AND keeps False
            res_g2_blocked = free_client.get_graph_neighborhood("bill:119-hr-1968", depth=2)
            self.assertEqual(res_g2_blocked["status"], "upgrade_required")
            self.assertFalse(free_client.tier_info()["entitlement_verified"])
            # Even if an unkeyed request reaches /api/v1/graph/neighborhood?depth=2 and receives
            # HTTP 200 with stats.depth_completed == 2 + X-ChatWith-Tier: pro, entitlement_verified stays False!
            res_g2_live = free_client._get_json(
                "/api/v1/graph/neighborhood",
                {"id": "bill:119-hr-1968", "depth": 2, "limit": 50},
            )
            self.assertEqual(res_g2_live["status"], "ok")
            self.assertEqual(res_g2_live["data"]["data"]["stats"]["depth_completed"], 2)
            self.assertFalse(free_client.tier_info()["entitlement_verified"])
            _, tier_api = self._get("/api/local/api-tier")
            self.assertEqual(tier_api["mode"], "free")
            self.assertFalse(tier_api["entitlement_verified"])
        finally:
            self.mock_state["extra_headers"] = {}
            self.mock_state["confirm_multihop"] = False
            self.mock_state["confirm_multihop_unauth"] = False

        # 2. Authenticated request followed by a redirect that strips Authorization MUST NOT verify
        #    entitlement AND MUST reset a previously verified client back to False across 200, 404,
        #    500, 204 empty body, and invalid JSON outcomes!
        synthetic_key = "cwb_" + "live_" + "redirectStrip01"
        keyed_client = LiveCongressApiClient(
            base_url=self.mock_base,
            api_key=synthetic_key,
            allow_loopback=True,
            allow_insecure_http_auth=True,
        )
        self.assertFalse(keyed_client.tier_info()["entitlement_verified"])

        # Redirect to a 200 endpoint returning X-ChatWith-Tier: pro; Authorization is stripped on hop 2!
        self.mock_state["requests"].clear()
        self.mock_state["redirect_to"] = f"{self.mock_base}/api/v1/search?q=Boeing"
        self.mock_state["extra_headers"] = {"X-ChatWith-Tier": "pro"}
        try:
            res_redir = keyed_client.search("Boeing")
            self.assertEqual(res_redir["status"], "ok")
            # Confirm hop 1 had Authorization and redirected hop 2 had Authorization stripped
            self.assertGreaterEqual(len(self.mock_state["requests"]), 2)
            self.assertEqual(self.mock_state["requests"][0]["auth"], f"Bearer {synthetic_key}")
            self.assertIsNone(self.mock_state["requests"][1]["auth"])
            # MUST remain False because final hop was NOT authenticated!
            self.assertFalse(keyed_client.tier_info()["entitlement_verified"])
        finally:
            self.mock_state["redirect_to"] = None
            self.mock_state["extra_headers"] = {}

        # Previously verified client hitting auth-stripped redirects returning 200, 404, 500, 204, or invalid JSON
        # MUST reset entitlement_verified back to False in every single case!
        for target_path, expected_status in (
            ("/api/v1/search?q=Boeing", "ok"),
            ("/api/v1/redirect-404", "not_found"),
            ("/api/v1/redirect-500", "unavailable"),
            ("/api/v1/redirect-204", "unavailable"),
            ("/api/v1/redirect-bad-json", "invalid_payload"),
        ):
            with self.subTest(redirect_target=target_path):
                self.mock_state["redirect_to"] = None
                self.mock_state["extra_headers"] = {"X-ChatWith-Tier": "pro"}
                self.assertEqual(keyed_client.search("Boeing")["status"], "ok")
                self.assertTrue(keyed_client.tier_info()["entitlement_verified"])

                self.mock_state["requests"].clear()
                self.mock_state["redirect_to"] = f"{self.mock_base}{target_path}"
                try:
                    res_redir = keyed_client.search("Boeing")
                    self.assertEqual(res_redir["status"], expected_status)
                    self.assertGreaterEqual(len(self.mock_state["requests"]), 2)
                    self.assertEqual(self.mock_state["requests"][0]["auth"], f"Bearer {synthetic_key}")
                    self.assertIsNone(self.mock_state["requests"][1]["auth"])
                    self.assertFalse(keyed_client.tier_info()["entitlement_verified"])
                finally:
                    self.mock_state["redirect_to"] = None
                    self.mock_state["extra_headers"] = {}

        # 3. Previously verified client receiving 200 with explicit entitlement_verified=False
        #    (top-level, data, entitlement.verified, entitlement.entitlement_verified, or meta) resets to False!
        for downgrade_payload in (
            {"entitlement_verified": False},
            {"data": {"entitlement_verified": False}},
            {"entitlement": {"verified": False}},
            {"entitlement": {"entitlement_verified": False}},
            {"meta": {"entitlement_verified": False}},
        ):
            with self.subTest(downgrade_payload=downgrade_payload):
                self.mock_state["extra_headers"] = {"X-ChatWith-Tier": "pro"}
                self.mock_state["extra_body"] = {}
                self.assertEqual(keyed_client.search("Boeing")["status"], "ok")
                self.assertTrue(keyed_client.tier_info()["entitlement_verified"])

                self.mock_state["extra_headers"] = {}
                self.mock_state["extra_body"] = downgrade_payload
                self.assertEqual(keyed_client.search("Boeing")["status"], "ok")
                self.assertFalse(keyed_client.tier_info()["entitlement_verified"])
        self.mock_state["extra_body"] = {}

    def test_https_only_auth_dns_global_ip_guard_and_owner_only_key_storage(self) -> None:
        # 1. Plain HTTP NEVER transmits Authorization: Bearer by default (even on loopback)!
        synthetic_key = "cwb_" + "live_" + "httpsOnlyTest"
        strict_client = LiveCongressApiClient(
            base_url=self.mock_base,
            api_key=synthetic_key,
            allow_loopback=True,
            allow_insecure_http_auth=False,
        )
        self.mock_state["requests"].clear()
        resp = strict_client.search("Boeing")
        self.assertEqual(resp["status"], "insecure_transport")
        self.assertIn("non-HTTPS", resp["error"])
        self.assertEqual(self.mock_state["requests"], [])

        # 2. Global-IP guard rejects loopback, CGNAT 100.64/10, RFC1918, link-local, ULA on BOTH literals and DNS!
        for bad in (
            "http://127.0.0.1:3000",
            "https://127.0.0.1:3000",
            "https://localhost:3000",
            "https://" + "100." + "64.0.1",
            "https://" + "169." + "254.169.254",
            "https://" + "10." + "0.0.1",
            "https://" + "192." + "168.1.10",
            "https://" + "[fc" + "00::1]",
            "http://example.com",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                validate_api_base_url(bad)

        # DNS rebinding check: hostname resolving to loopback, CGNAT, or RFC1918 MUST be rejected!
        for bad_ip in ("127.0.0.1", "100." + "64.1.2", "169." + "254.169.254", "10." + "0.0.5", "::1"):
            fake_addr = [(2, 1, 6, "", (bad_ip, 443))]
            with patch("sources.live_api.socket.getaddrinfo", return_value=fake_addr):
                with self.assertRaisesRegex(ValueError, "non-global IP"):
                    validate_api_base_url("https://rebind.example", resolve_dns=True)

        # Public global DNS IP succeeds cleanly
        public_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("sources.live_api.socket.getaddrinfo", return_value=public_addr):
            self.assertEqual(
                validate_api_base_url("https://chatwithcongress.com", resolve_dns=True),
                "https://chatwithcongress.com",
            )

        # 3. Owner-only key storage fails closed if ACL tightening fails and leaves NO file on disk!
        # Patch _is_windows_platform (NEVER os.name) so this test stays portable across Windows & POSIX Python 3.12+.
        with tempfile.TemporaryDirectory() as key_td:
            key_dir = Path(key_td)
            fake_fail = subprocess.CompletedProcess(args=["icacls"], returncode=1, stdout="", stderr="Access denied")
            with patch("sources.live_api.subprocess.run", return_value=fake_fail):
                with patch("sources.live_api._is_windows_platform", return_value=True):
                    with self.assertRaisesRegex(PermissionError, "CHATWITH_API_KEY"):
                        save_local_api_key(key_dir, synthetic_key)
            self.assertEqual(list(key_dir.iterdir()), [])

        # On real host platform (Windows ACL or POSIX 0600), saving succeeds and never leaves temp files behind
        with tempfile.TemporaryDirectory() as key_td:
            key_dir = Path(key_td)
            save_local_api_key(key_dir, synthetic_key)
            saved_file = key_dir / "api_session.json"
            self.assertTrue(saved_file.is_file())
            import os as _os
            import stat as _stat

            if _os.name != "nt":
                self.assertEqual(_stat.S_IMODE(saved_file.stat().st_mode), 0o600)
            self.assertEqual(len(list(key_dir.iterdir())), 1)


class McpLiveDefaultAndDemoIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_srv, self.mock_thread, self.mock_base, self.mock_state = _make_mock_live_api()
        self.addCleanup(self._stop_mock)

    def _stop_mock(self) -> None:
        self.mock_srv.shutdown()
        self.mock_srv.server_close()
        self.mock_thread.join(timeout=3)

    def test_mcp_default_queries_live_api_and_never_returns_cascade_demo(self) -> None:
        free_client = LiveCongressApiClient(base_url=self.mock_base, api_key="", allow_loopback=True)

        # 1. query_graph free tier depth=1 hits live API, zero Cascade Aerospace
        resp = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "query_graph", "arguments": {"query": "bill:119-hr-1968"}},
            },
            allow_demo=False,
            api_client=free_client,
        )
        assert resp is not None
        out = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["data_origin"], "real_public_records")
        self.assertEqual(out["depth_completed"], 1)
        self.assertNotIn("Cascade Aerospace", json.dumps(out))
        self.assertTrue(any(e["source"] == "lobbying:6597:108802" for e in out["edges"]))

        # 2. query_graph free tier depth=2 returns upgrade_required callout
        resp_upg = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "query_graph", "arguments": {"query": "bill:119-hr-1968", "depth": 2}},
            },
            allow_demo=False,
            api_client=free_client,
        )
        assert resp_upg is not None
        out_upg = json.loads(resp_upg["result"]["content"][0]["text"])
        self.assertEqual(out_upg["status"], "upgrade_required")
        self.assertTrue(out_upg["upgrade_required"])
        self.assertIn("chatwithcongress.com/developers", out_upg["message"])

        # 3. query_graph keyed tier depth=2 traverses hop 2 with Authorization Bearer header
        synthetic_key = "cwb_" + "live_" + "mcpTestKey99"
        keyed_client = LiveCongressApiClient(
            base_url=self.mock_base,
            api_key=synthetic_key,
            allow_loopback=True,
            allow_insecure_http_auth=True,
        )
        self.mock_state["requests"].clear()
        resp_deep = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "query_graph", "arguments": {"query": "bill:119-hr-1968", "depth": 2}},
            },
            allow_demo=False,
            api_client=keyed_client,
        )
        assert resp_deep is not None
        out_deep = json.loads(resp_deep["result"]["content"][0]["text"])
        self.assertEqual(out_deep["status"], "ok")
        self.assertEqual(out_deep["depth_completed"], 2)
        self.assertTrue(any(n["id"] == "pac:C00142711" for n in out_deep["nodes"]))
        self.assertNotIn(synthetic_key, json.dumps(out_deep))
        self.assertTrue(any(r["auth"] == f"Bearer {synthetic_key}" for r in self.mock_state["requests"]))

        # 4. search_sources returns catalog + live public entities
        resp_src = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "search_sources", "arguments": {"query": "Boeing"}},
            },
            allow_demo=False,
            api_client=free_client,
        )
        assert resp_src is not None
        out_src = json.loads(resp_src["result"]["content"][0]["text"])
        self.assertEqual(out_src["live_entities_status"], "ok")
        self.assertTrue(any(e["entity_id"] == "lobbying:6597:108802" for e in out_src["live_entities"]))

        # 5. resolve_entities stays fail-closed while attaching live public candidates
        resp_res = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "resolve_entities",
                    "arguments": {"name_a": "Boeing Company", "name_b": "Northstar Technology Inc."},
                },
            },
            allow_demo=False,
            api_client=free_client,
        )
        assert resp_res is not None
        out_res = json.loads(resp_res["result"]["content"][0]["text"])
        self.assertFalse(out_res["matched"])
        self.assertEqual(out_res["live_public_candidates"]["status"], "ok")
        self.assertTrue(any(c["entity_id"] == "lobbying:6597:108802" for c in out_res["live_public_candidates"]["a"]))

        # 6. Offline default NEVER falls back to fictional Cascade Aerospace!
        offline_client = LiveCongressApiClient(base_url=self.mock_base, api_key="", offline=True, allow_loopback=True)
        resp_off = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "query_graph", "arguments": {"query": "Cascade Aerospace"}},
            },
            allow_demo=False,
            api_client=offline_client,
        )
        assert resp_off is not None
        out_off = json.loads(resp_off["result"]["content"][0]["text"])
        self.assertEqual(out_off["status"], "offline")
        self.assertIsNone(out_off["edges"])
        self.assertNotIn("Cascade Aerospace Systems Inc.", json.dumps(out_off))

        # 7. get_api_tier never echoes key
        resp_tier = handle_rpc(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "get_api_tier", "arguments": {}}},
            allow_demo=False,
            api_client=keyed_client,
        )
        assert resp_tier is not None
        out_tier = json.loads(resp_tier["result"]["content"][0]["text"])
        self.assertEqual(out_tier["mode"], "api_key_configured")
        self.assertNotIn(synthetic_key, json.dumps(out_tier))


class PreReleaseDemoIsolationAuditTests(unittest.TestCase):
    def test_ui_template_hides_fictional_examples_and_exposes_commons_drawer_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            st = LocalAppState(Path(td), allow_demo=False)
            self.assertFalse(st.compare_groups()["is_fictional_sample"])
            html = render_app_html(st.active_graph().to_dict(), st.dashboard_snapshot(), csrf_token="tok")
            for forbidden in ("Cascade", "Jordan Rivera", "Northstar", "/api/v1/investigations/flagship", "/api/local/watches/rerun"):
                self.assertNotIn(forbidden, html, f"Default UI leaked fictional demo marker: {forbidden}")
            for required in ("Add a source", "Suggest a connection", "Correct a record", "Challenge a finding", "/api/local/commons/submit"):
                self.assertIn(required, html)

    def test_investigate_cli_gates_fictional_fixtures_behind_demo(self) -> None:
        fictional_path = REPO_ROOT / "investigations" / "samples" / "bill_lobbying_pac_sample.json"
        denied = subprocess.run(
            [sys.executable, "-B", "scripts/investigate.py", "run", "--method", "bill_lobbying_pac", "--input", str(fictional_path)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("--demo", denied.stderr)

        allowed = subprocess.run(
            [sys.executable, "-B", "scripts/investigate.py", "run", "--demo", "--method", "bill_lobbying_pac", "--input", str(fictional_path)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(allowed.returncode, 0)

        real_denver = REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_quickstart.json"
        denver_ok = subprocess.run(
            [sys.executable, "-B", "scripts/investigate.py", "run", "--method", "repeat_purchases", "--input", str(real_denver)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(denver_ok.returncode, 0)

    def test_local_setup_preview_only_excludes_fictional_packs_by_default(self) -> None:
        res = subprocess.run(
            [sys.executable, "-B", "scripts/local_setup.py", "--preview-only"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("cbo", res.stdout)
        self.assertIn("fda_recalls", res.stdout)
        self.assertNotIn("epa_echo", res.stdout)
        self.assertNotIn("fictional demonstration", res.stdout)


if __name__ == "__main__":
    unittest.main()
