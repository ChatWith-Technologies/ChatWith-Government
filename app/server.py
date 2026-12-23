"""Zero-dependency Local Interactive Web Server & Read-Only Public REST API.

Binds strictly to 127.0.0.1 by default (zero telemetry, zero cloud account required).
Serves:
  - Interactive 6-tab civic investigation workspace (`/`)
  - Shared calm reader & 2D/3D/Paths/Table graph assets (`/assets/*`)
  - Public Read-Only REST API (`/api/v1/*`)
  - Loopback-only interactive local workspace endpoints (`/api/local/*`) protected by
    loopback Host checks (DNS-rebinding defense), same-origin checks, JSON Content-Type
    enforcement, and per-process cryptographic CSRF tokens (`X-ChatWith-CSRF`).
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import select
import sqlite3
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.ui_template import render_app_html
from app.workspace_state import LocalAppState
from app.case_files import CaseFiles
from commons.queue import PLAIN_ENGLISH_ACTIONS, REVIEW_STATES
from engine.reader.html_shell import ASSETS_DIR
from evidence.models import RelationshipState
from graph.analytics import compute_centrality_and_communities, mask_graph_for_demo, query_graph_natural_language
from graph.models import GraphView
from graph.explorer import respond as explore
from graph.company_reviews import respond as review_company, StaleDecision
from graph.live_adapter import (
    LiveApiUnavailable,
    LiveApiUpgradeRequired,
    LiveCompanyReviews,
    LiveExplorerAdapter,
)
from investigations.real_workflows import run_bill_to_lobbying_investigation
from research.llm import LLMUnavailableError, PrivateBYODRemoteBlockedError

APP_VERSION = "0.4.0"
CSRF_HEADER = "X-ChatWith-CSRF"
REPO_ROOT = Path(__file__).resolve().parent.parent
DENVER_PCARD_SAMPLE_PATH = REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_sample.csv"

_LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$", re.IGNORECASE)
_ALLOWED_LAYOUTS = frozenset({"standard", "denver", "austin"})
_ALLOWED_ACCOUNTING_MODES = frozenset({"none", "repeated_amount", "sum_lines"})

CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}


def is_loopback_host(host_header: str | None) -> bool:
    """Strictly validate that an HTTP Host header names loopback only (blocks DNS rebinding)."""
    if not host_header:
        return False
    m = _LOOPBACK_HOST_RE.fullmatch(host_header.strip())
    if not m:
        return False
    port_s = m.group(1)
    if port_s is not None:
        port = int(port_s)
        if not (1 <= port <= 65535):
            return False
    return True


def is_same_origin_loopback(
    origin_header: str | None,
    server_port: int,
    host_header: str | None = None,
) -> bool:
    """Require an explicit same-origin loopback Origin matching the request Host (scheme+host+port)."""
    if origin_header is None:
        return False
    raw = origin_header.strip()
    if not raw or raw.lower() == "null":
        return False
    parsed = urlparse(raw)
    if parsed.scheme != "http":
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if not is_loopback_host(parsed.netloc):
        return False
    origin_port = parsed.port or 80
    if server_port > 0 and origin_port != server_port:
        return False
    if host_header is not None:
        if not is_loopback_host(host_header):
            return False
        host_parsed = urlparse(f"http://{host_header.strip()}")
        if (parsed.hostname or "").lower() != (host_parsed.hostname or "").lower():
            return False
        host_port = host_parsed.port or 80
        if origin_port != host_port:
            return False
    return True


def is_json_content_type(content_type: str | None) -> bool:
    """Require application/json Content-Type to block no-cors text/plain form CSRF."""
    ct = (content_type or "").strip().lower()
    return ct == "application/json" or ct.startswith("application/json;")


def get_csrf_token(server: ThreadingHTTPServer) -> str:
    """Return the per-process/server cryptographic CSRF token attached to a server instance."""
    return str(getattr(server, "csrf_token", ""))


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    data_dir: Path | None = None,
    allow_demo: bool = False,
    api_base_url: str | None = None,
    api_key: str | None = None,
    offline: bool | None = None,
    _allow_loopback_for_tests: bool = False,
    _allow_insecure_http_auth_for_tests: bool = False,
) -> tuple[ThreadingHTTPServer, LocalAppState]:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"Refusing to bind local private workbench to non-loopback host {host!r}")
    root_dir = data_dir or (Path.home() / ".chatwith-government")
    state = LocalAppState(
        root_dir,
        allow_demo=allow_demo,
        api_base_url=api_base_url,
        api_key=api_key,
        offline=offline,
        _allow_loopback_for_tests=_allow_loopback_for_tests,
        _allow_insecure_http_auth_for_tests=_allow_insecure_http_auth_for_tests,
    )
    local_archive_pinned = (root_dir / "connections.sqlite").is_file()
    live_explorer = LiveExplorerAdapter(state.live_api, root_dir)
    live_reviews = LiveCompanyReviews(root_dir, live_explorer)
    cases = CaseFiles(
        root_dir,
        live_explorer=None if local_archive_pinned else live_explorer,
        live_reviews=None if local_archive_pinned else live_reviews,
    )
    csrf_token = secrets.token_hex(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _discard_already_buffered_bytes(self) -> None:
            """Non-blocking discard of already-arrived bytes on rejected POSTs so Windows does not send TCP RST on close."""
            try:
                sock = getattr(self, "connection", None)
                if sock is None:
                    return
                for _ in range(4):
                    if not select.select([sock], [], [], 0.0)[0]:
                        break
                    chunk = sock.recv(65_536)
                    if not chunk:
                        break
            except OSError:
                pass

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = (json.dumps(payload, indent=2, ensure_ascii=True) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            if int(status) >= 400 and getattr(self, "command", "") == "POST":
                self._discard_already_buffered_bytes()

        def _send_bytes(self, raw: bytes, content_type: str, status: int = 200, *, no_store: bool = False) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            if no_store:
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _check_host_loopback(self) -> bool:
            if not is_loopback_host(self.headers.get("Host")):
                self._send_json(
                    {
                        "error": "Forbidden: Host header must be loopback (127.0.0.1, localhost, or [::1]).",
                        "code": "invalid_host",
                    },
                    HTTPStatus.FORBIDDEN,
                )
                return False
            return True

        def _check_local_post_security(self) -> bool:
            if not self._check_host_loopback():
                return False
            bound_port = int(self.server.server_address[1]) if hasattr(self.server, "server_address") else 0
            if not is_same_origin_loopback(
                self.headers.get("Origin"),
                bound_port,
                host_header=self.headers.get("Host"),
            ):
                self._send_json(
                    {
                        "error": "Forbidden: Origin header must be same-origin loopback.",
                        "code": "invalid_origin",
                    },
                    HTTPStatus.FORBIDDEN,
                )
                return False
            if not is_json_content_type(self.headers.get("Content-Type")):
                self._send_json(
                    {
                        "error": "Unsupported Media Type: Content-Type must start with application/json.",
                        "code": "unsupported_media_type",
                    },
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                )
                return False
            provided_csrf = self.headers.get(CSRF_HEADER) or ""
            if not provided_csrf or not secrets.compare_digest(provided_csrf, csrf_token):
                self._send_json(
                    {
                        "error": f"Forbidden: missing or invalid {CSRF_HEADER} token.",
                        "code": "invalid_csrf",
                    },
                    HTTPStatus.FORBIDDEN,
                )
                return False
            return True

        def _read_json_body(self, limit=5_000_000) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            if length>limit:
                raise ValueError("Request too large")
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object")
            return parsed

        def do_GET(self) -> None:
            if not self._check_host_loopback():
                return

            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/explore", "/explore.js", "/explore.css", "/companies", "/companies.js", "/companies.css",
                         "/cases", "/cases.js", "/cases.css", "/board.js", "/board.css", "/history.js", "/history.css", "/activity.js", "/activity.css", "/leads.js", "/briefing.js", "/morning.js", "/reports.js", "/reports.css", "/leads.css", "/case-tools.js", "/case-tools.css"):
                name = path[1:] + (".html" if "." not in path else "")
                asset = ASSETS_DIR / name
                raw = asset.read_bytes()
                if path in ("/explore","/companies","/cases"):
                    raw = raw.replace(b"__CSRF__", csrf_token.encode("ascii"))
                self.send_response(200)
                self.send_header("Content-Type", CONTENT_TYPES[asset.suffix])
                self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                                 "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
                                 "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/" or path == "/index.html":
                html = render_app_html(
                    state.active_graph().to_dict(),
                    state.dashboard_snapshot(),
                    csrf_token=csrf_token,
                )
                self._send_bytes(html.encode("utf-8"), "text/html; charset=utf-8", no_store=True)
                return

            if path.startswith("/assets/"):
                fname = Path(path).name
                if fname in ("reader.css", "reader.js", "graph.css", "graph.js", "library.js"):
                    fpath = ASSETS_DIR / fname
                    self._send_bytes(fpath.read_bytes(), CONTENT_TYPES.get(fpath.suffix, "application/octet-stream"))
                    return
                self._send_json({"error": "Asset not found"}, HTTPStatus.NOT_FOUND)
                return

            if path == "/llms.txt":
                llms = (
                    "# ChatWith Government\n\n"
                    "> Open-source, verifiable civic-investigation engine with primary-source SHA-256 receipts.\n\n"
                    "## Read-Only API Endpoints\n"
                    "- GET /api/v1/health — service health, version, method count, and source catalog count\n"
                    "- GET /api/v1/status — active LLM provider mode, model, and whether data leaves this machine\n"
                    "- GET /api/v1/openapi.json — OpenAPI 3.1.0 machine-readable specification\n"
                    "- GET /api/v1/sources — search 25 government data sources (query, status, jurisdiction)\n"
                    "- GET /api/v1/methods — list all 14 deterministic civic investigation methods\n"
                    "- GET /api/v1/compare-groups — inspect Possible/Verified/Set aside PAC-LDA entity links\n"
                    "- GET /api/v1/investigations/flagship — download verifiable SHA-256 flagship replay bundle\n"
                    "- GET /api/v1/graph — query 3-view temporal graph (view, as_of_date, state, demo_mode)\n\n"
                    "## Local MCP Server\n"
                    "- Run `python scripts/mcp_stdio_server.py` (JSON-RPC 2.0 over stdio; zero telemetry; read-only)\n"
                    "- Tools: list_methods, search_sources, run_flagship_investigation, query_graph, "
                    "resolve_entities, screen_spending, verify_replay_bundle\n\n"
                    "## Evidence & Privacy Rules\n"
                    "- Missing values are reported as unknown/not reported, never zero.\n"
                    "- Cardholder and staff names are scrubbed at ingest.\n"
                    "- Patterns are research leads worth asking about, never accusations.\n"
                )
                self._send_bytes(llms.encode("utf-8"), "text/plain; charset=utf-8")
                return

            # --- Public Read-Only REST API (/api/v1/*) ---
            if path == "/api/v1/health":
                self._send_json(
                    {
                        "status": "ok",
                        "version": APP_VERSION,
                        "read_only_api": "v1",
                        "methods": len(state.runner.list_methods()),
                        "sources": len(state.library.all()),
                    }
                )
                return

            if path in ("/api/v1/status", "/api/local/status"):
                self._send_json(
                    {
                        "status": "ok",
                        "version": APP_VERSION,
                        **state.llm_status(),
                        "api_tier": state.api_tier_status(),
                        "workstation_mode": "local_archive" if local_archive_pinned else "live_public_api",
                    }
                )
                return

            if path == "/api/local/api-tier":
                self._send_json(state.api_tier_status())
                return

            if path == "/api/v1/openapi.json":
                self._send_json(
                    {
                        "openapi": "3.1.0",
                        "info": {
                            "title": "ChatWith Government Read-Only API",
                            "version": APP_VERSION,
                            "license": {"name": "Apache-2.0"},
                        },
                        "paths": {
                            "/llms.txt": {"get": {"summary": "Plain-text AI agent discovery guide"}},
                            "/api/v1/health": {"get": {"summary": "Health check"}},
                            "/api/v1/status": {"get": {"summary": "Active LLM provider & data-locality status"}},
                            "/api/v1/openapi.json": {"get": {"summary": "OpenAPI 3.1.0 specification"}},
                            "/api/v1/sources": {"get": {"summary": "Search 25 government data sources"}},
                            "/api/v1/methods": {"get": {"summary": "List 14 reusable investigation methods"}},
                            "/api/v1/graph": {"get": {"summary": "Query 3-view temporal graph, analytics, or demo-masked slice"}},
                            "/api/v1/compare-groups": {"get": {"summary": "Inspect Possible/Verified/Set aside/All PAC-LDA pairs"}},
                            "/api/v1/investigations/flagship": {"get": {"summary": "Inspect verified flagship replay bundle"}},
                        },
                    }
                )
                return

            if path == "/api/v1/sources":
                q = (qs.get("query") or [""])[0]
                st = (qs.get("status") or [None])[0]
                jur = (qs.get("jurisdiction") or [None])[0]
                matches = state.library.search(q, status=st, jurisdiction=jur)
                self._send_json({"summary": state.library.coverage_summary(), "sources": [s.to_dict() for s in matches]})
                return

            if path == "/api/v1/methods":
                self._send_json({"methods": state.runner.list_methods()})
                return

            if path == "/api/v1/compare-groups":
                tab = (qs.get("tab") or ["possible"])[0]
                q = (qs.get("query") or [""])[0]
                self._send_json(state.compare_groups(tab=tab, query=q))
                return

            if path == "/api/v1/investigations/flagship":
                if state.active_result is None:
                    self._send_json(
                        {
                            "error": "Fictional demonstration flagship is disabled unless started with --demo.",
                            "demo_disabled": True,
                        },
                        HTTPStatus.NOT_FOUND,
                    )
                    return
                self._send_json(state.active_result.replay_bundle)
                return

            if path == "/api/v1/graph":
                view_raw = (qs.get("view") or [None])[0]
                view = GraphView(view_raw) if view_raw in ("source", "record", "investigation") else None
                as_of = (qs.get("as_of_date") or [None])[0]
                demo = (qs.get("demo_mode") or ["false"])[0].lower() == "true"
                state_raw = (qs.get("state") or [None])[0]
                states = {RelationshipState(state_raw)} if state_raw in ("confirmed", "possible", "excluded") else None
                graph = state.active_graph()
                g_dict = graph.to_dict(view=view, states=states, as_of_date=as_of)
                g_dict["is_fictional_sample"] = bool(state.allow_demo and state.active_result is not None)
                g_dict["demo_disabled"] = not state.allow_demo
                g_dict["analytics"] = compute_centrality_and_communities(graph)
                if demo:
                    g_dict = mask_graph_for_demo(g_dict)
                self._send_json(g_dict)
                return

            if path == "/api/local/records":
                query = (qs.get("q") or [""])[0][:200]
                self._send_json(state.search_records(query, examples=qs.get("examples") == ["1"]))
                return

            if path == "/api/local/commons/actions":
                self._send_json(
                    {
                        "actions": PLAIN_ENGLISH_ACTIONS,
                        "review_states": list(REVIEW_STATES),
                        "production_auto_import_forbidden": True,
                    }
                )
                return

            if path == "/api/local/commons/queue":
                st = (qs.get("state") or [None])[0]
                act = (qs.get("action") or [None])[0]
                items = state.commons.list_items(state=st, action=act)
                self._send_json({"count": len(items), "items": items})
                return

            if path == "/api/v1/live/search":
                if self.headers.get("X-Local-Action") != "live-lookup":
                    self._send_json({"error": "Explicit X-Local-Action: live-lookup header required for outbound API calls.", "code": "missing_local_action"}, HTTPStatus.FORBIDDEN)
                    return
                q = (qs.get("q") or [""])[0].strip()
                if not q:
                    self._send_json({"error": "Missing required query parameter `q`.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return
                etype = (qs.get("type") or [None])[0]
                resp = state.live_api.search(q, entity_type=etype, limit=15)
                code = int(resp.get("http_status") or 200) if resp.get("upgrade_required") else 200
                self._send_json(resp, code)
                return

            if path == "/api/v1/live/graph":
                if self.headers.get("X-Local-Action") != "live-lookup":
                    self._send_json({"error": "Explicit X-Local-Action: live-lookup header required for outbound API calls.", "code": "missing_local_action"}, HTTPStatus.FORBIDDEN)
                    return
                eid = (qs.get("id") or [""])[0].strip()
                if not eid:
                    self._send_json({"error": "Missing required query parameter `id`.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    depth = int((qs.get("depth") or ["1"])[0])
                    limit = int((qs.get("limit") or ["50"])[0])
                except ValueError:
                    self._send_json({"error": "depth and limit must be integers.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return
                resp = state.live_api.get_graph_multi_hop(eid, depth=depth, limit=limit)
                code = int(resp.get("http_status") or 402) if resp.get("upgrade_required") else 200
                self._send_json(resp, code)
                return

            if path == "/api/v1/live/bill-investigation":
                if self.headers.get("X-Local-Action") != "live-lookup":
                    self._send_json({"error": "Explicit X-Local-Action: live-lookup header required for outbound API calls.", "code": "missing_local_action"}, HTTPStatus.FORBIDDEN)
                    return
                bid = (qs.get("bill_id") or [""])[0].strip()
                if not bid:
                    self._send_json({"error": "Missing required query parameter `bill_id`.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(run_bill_to_lobbying_investigation(bid, allow_live=True, api_client=state.live_api))
                return

            if path == "/api/local/state":
                self._send_json(state.dashboard_snapshot())
                return

            if path == "/api/local/samples/denver-pcard":
                if not DENVER_PCARD_SAMPLE_PATH.is_file():
                    self._send_json(
                        {
                            "available": False,
                            "code": "sample_not_found",
                            "error": "Real Denver open P-card sample file (investigations/samples/real_denver_pcard_sample.csv) is not available in this checkout yet.",
                        },
                        HTTPStatus.NOT_FOUND,
                    )
                    return
                sample_text = DENVER_PCARD_SAMPLE_PATH.read_text(encoding="utf-8-sig")
                self._send_json(
                    {
                        "available": True,
                        "filename": DENVER_PCARD_SAMPLE_PATH.name,
                        "layout": "denver",
                        "approval_limit_usd": "50000",
                        "fiscal_end_month": 12,
                        "content": sample_text,
                    }
                )
                return

            self._send_json({"error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not self._check_local_post_security():
                return

            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body(29_000_000 if path=="/api/local/cases" else 5_000_000)
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON body: {exc}", "code": "invalid_json"}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/local/api-tier":
                raw_key = body.get("api_key")
                if raw_key is not None and not isinstance(raw_key, str):
                    self._send_json({"error": "api_key must be a string.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return
                persist = bool(body.get("persist", False))
                try:
                    updated_tier = state.live_api.configure_api_key(raw_key or "", persist=persist)
                except ValueError as exc:
                    self._send_json({"error": str(exc), "code": "invalid_api_key"}, HTTPStatus.BAD_REQUEST)
                    return
                except (PermissionError, OSError) as exc:
                    self._send_json(
                        {
                            "error": str(exc),
                            "code": "key_storage_permission_error",
                            "hint": "Set the CHATWITH_API_KEY environment variable instead.",
                        },
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                    return
                self._send_json(updated_tier)
                return

            if path == "/api/local/cases":
                try:
                    self._send_json(cases.respond(body))
                except LiveApiUpgradeRequired as exc:
                    self._send_json(exc.to_payload(), exc.status_code)
                except LiveApiUnavailable as exc:
                    self._send_json({"error": str(exc), "code": "live_api_unavailable"}, HTTPStatus.SERVICE_UNAVAILABLE)
                except StaleDecision as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                except Exception:
                    self._send_json({"error":"Could not read or save this case. Check the local files and retry."},
                                    HTTPStatus.SERVICE_UNAVAILABLE)
                return

            if path in ("/api/local/explore","/api/local/companies"):
                try:
                    if local_archive_pinned:
                        if path == "/api/local/companies":
                            result = review_company(state.data_dir, body)
                        else:
                            result = explore(state.data_dir / "connections.sqlite", body)
                            if body.get("action") == "info":
                                result["companyReviews"] = (state.data_dir / "company-reviews.sqlite").is_file()
                                result["mode"] = "local_archive"
                    else:
                        if path == "/api/local/companies":
                            result = live_reviews.respond(body)
                        else:
                            result = live_explorer.respond(body)
                except LiveApiUpgradeRequired as exc:
                    self._send_json(exc.to_payload(), exc.status_code)
                except LiveApiUnavailable as exc:
                    self._send_json({"error": str(exc), "code": "live_api_unavailable"}, HTTPStatus.SERVICE_UNAVAILABLE)
                except StaleDecision as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                except (sqlite3.Error, OSError):
                    self._send_json({"error": "Local records are unavailable. Open the private explorer with its data folder."},
                                    HTTPStatus.SERVICE_UNAVAILABLE)
                else:
                    self._send_json(result)
                return

            if path == "/api/local/ask":
                default_q = (
                    state.flagship_inputs["question"]
                    if state.flagship_inputs is not None
                    else "Which public records document this request?"
                )
                question = str(body.get("question") or "").strip() or default_q
                inc_poss = bool(body.get("include_possible_paths", True))
                # Never attach the fictional demonstration unless started with --demo.
                sample = bool(state.allow_demo and state.flagship_inputs is not None and re.search(r"\bh\.?\s*r\.?\s*1968\b", question, re.I))
                sample = sample and state.engine.select_method(question) == "bill_lobbying_pac"
                # A second bill, another year or another Congress needs its own records.
                sample = sample and not re.search(r"\b(?!1968\b|119(?:th)?\b)\d+", question)
                inputs = copy.deepcopy(state.flagship_inputs) if sample and state.flagship_inputs is not None else None
                if inputs is not None:
                    inputs["include_possible_paths"] = inc_poss
                try:
                    report = state.engine.investigate(
                        question,
                        inputs=inputs,
                        contains_private_byod=bool(body.get("contains_private_byod", False)),
                    )
                except LLMUnavailableError as exc:
                    self._send_json(
                        {
                            "error": str(exc),
                            "code": "llm_unavailable",
                            "hint": (
                                "Verify your configured LLM server is reachable, or set "
                                "CHATWITH_LLM_PROVIDER=offline (and unset CHATWITH_LLM_BASE_URL) to run offline."
                            ),
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
                    return
                except PrivateBYODRemoteBlockedError as exc:
                    self._send_json(
                        {
                            "error": str(exc),
                            "code": "remote_byod_blocked",
                            "hint": "Private BYOD excerpts require offline/local mode or explicit CHATWITH_ALLOW_REMOTE_BYOD=1.",
                        },
                        HTTPStatus.FORBIDDEN,
                    )
                    return
                if report.session_status == "llm_unavailable":
                    self._send_json(
                        {
                            "error": report.llm_error or "Configured LLM backend unavailable",
                            "code": "llm_unavailable",
                            "hint": (
                                "Verify your configured LLM server is reachable, or set "
                                "CHATWITH_LLM_PROVIDER=offline (and unset CHATWITH_LLM_BASE_URL) to run offline."
                            ),
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
                    return
                if report.method_result:
                    state.active_result = report.method_result
                    state.recent_runs.insert(
                        0,
                        {
                            "investigation_id": report.investigation_id,
                            "method_id": report.selected_method_id,
                            "question": question,
                            "replay_sha256": report.method_result.replay_bundle["bundle_sha256"],
                        },
                    )
                self._send_json({**report.to_dict(), "is_fictional_sample": sample})
                return

            if path == "/api/local/graph/nl":
                q = str(body.get("query") or "")
                self._send_json(query_graph_natural_language(state.active_graph(), q))
                return

            if path == "/api/local/graph/challenge":
                eid = str(body.get("edge_id") or "")
                reason = str(body.get("reason") or "Challenged for review")
                try:
                    edge = state.active_graph().challenge_edge(eid, reason=reason)
                except KeyError:
                    self._send_json({"error": f"Unknown edge_id: {eid}", "code": "edge_not_found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"challenged": True, "edge": edge.to_dict()})
                return

            if path == "/api/local/sources/refresh":
                # Explicit same-origin user action only (defense in depth on top of CSRF token).
                if self.headers.get("X-Local-Action") != "refresh":
                    self._send_json({"error": "Use the local library to refresh.", "code": "missing_local_action"}, HTTPStatus.FORBIDDEN)
                    return
                self._send_json(state.refresh_official_records())
                return

            if path == "/api/local/sources/index":
                self._send_json(state.index_all_offline_sources())
                return

            if path == "/api/local/byod/upload":
                fname = Path(str(body.get("filename") or "upload.csv")).name
                content = str(body.get("content") or "")

                raw_limit = body.get("approval_limit_usd")
                approval_limit_usd: str | None = None
                if raw_limit is not None and str(raw_limit).strip() != "":
                    approval_limit_usd = str(raw_limit).strip()

                raw_fem = body.get("fiscal_end_month")
                fiscal_end_month: int | None = None
                if raw_fem is not None and str(raw_fem).strip() != "":
                    try:
                        fem_int = int(str(raw_fem).strip())
                    except ValueError:
                        self._send_json({"error": "fiscal_end_month must be an integer between 1 and 12.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                        return
                    if not (1 <= fem_int <= 12):
                        self._send_json({"error": "fiscal_end_month must be between 1 and 12.", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                        return
                    fiscal_end_month = fem_int

                layout_raw = str(body.get("layout") or "").strip().lower() or None
                if layout_raw is not None and layout_raw not in _ALLOWED_LAYOUTS:
                    self._send_json({"error": f"Invalid layout: {layout_raw!r}", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return
                effective_layout = None if layout_raw == "standard" else layout_raw

                acc_raw = str(body.get("accounting_mode") or "").strip().lower() or None
                if acc_raw is not None and acc_raw not in _ALLOWED_ACCOUNTING_MODES:
                    self._send_json({"error": f"Invalid accounting_mode: {acc_raw!r}", "code": "invalid_param"}, HTTPStatus.BAD_REQUEST)
                    return

                with tempfile.TemporaryDirectory() as td:
                    tmp_file = Path(td) / fname
                    tmp_file.write_text(content, encoding="utf-8")
                    doc = state.byod.ingest_file(tmp_file)
                out: dict[str, Any] = {"document": doc.to_dict(), "isolated_private_workspace": True}
                if doc.format in ("csv", "tsv", "json", "xlsx") and doc.row_count > 0:
                    out["spending_screen"] = state.byod.screen_spending_rows(
                        doc.doc_id,
                        approval_limit_usd=approval_limit_usd,
                        fiscal_end_month=fiscal_end_month,
                        layout=effective_layout,
                        accounting_mode=acc_raw,
                    )
                self._send_json(out)
                return

            if path == "/api/local/byod/delete":
                did = str(body.get("doc_id") or "")
                deleted = state.byod.delete_document(did)
                self._send_json({"deleted": deleted, "doc_id": did})
                return

            if path == "/api/local/watches/rerun":
                if not state.allow_demo or state.flagship_inputs is None:
                    self._send_json(
                        {
                            "error": "Demo watch rerun requires starting the local app with --demo.",
                            "demo_disabled": True,
                        },
                        HTTPStatus.NOT_FOUND,
                    )
                    return
                updated = copy.deepcopy(state.flagship_inputs)
                updated["lobbying_filings"][0]["blob_sha256"] = "f" * 64
                updated["contributions"][2] = {
                    "transaction_id": "FEC-AGG-2025-Q1",
                    "pac_id": "C00900002",
                    "member_id": "M000103",
                    "amount_usd": "3000.00",
                    "date_granularity": "itemized",
                    "transaction_date": "2025-03-20",
                    "source_url": "https://www.fec.gov/data/committee/C00900002/",
                    "blob_sha256": "c" * 64,
                }
                res = state.runner.run("bill_lobbying_pac", updated, investigation_id="flagship-119-hr-1968", question=updated["question"])
                saved = state.save_watch(res)
                self._send_json(saved)
                return

            if path == "/api/local/commons/submit":
                actor = str(body.get("actor") or "citizen").strip() or "citizen"
                try:
                    item = state.commons.submit(body, actor=actor)
                except ValueError as exc:
                    self._send_json({"error": str(exc), "code": "invalid_commons_submission"}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(item, HTTPStatus.CREATED)
                return

            if path == "/api/local/commons/transition":
                item_id = str(body.get("id") or "").strip()
                to_state = str(body.get("to_state") or "").strip()
                actor = str(body.get("actor") or "").strip()
                reason = str(body.get("reason") or "").strip()
                try:
                    item = state.commons.transition(item_id, to_state, actor=actor, reason=reason)
                except KeyError as exc:
                    self._send_json({"error": str(exc), "code": "commons_item_not_found"}, HTTPStatus.NOT_FOUND)
                    return
                except ValueError as exc:
                    self._send_json({"error": str(exc), "code": "invalid_commons_transition"}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(item)
                return

            if path == "/api/local/prr/create":
                rid = f"prr-{len(state.prr.list_all()) + 1:03d}"
                inv_id = (
                    state.active_result.investigation_id
                    if state.active_result is not None
                    else str(body.get("investigation_id") or "local-investigation")
                )
                rec = state.prr.create_draft(
                    request_id=rid,
                    investigation_id=inv_id,
                    missing_question=str(body.get("missing_question") or "Underlying records"),
                    agency_name=str(body.get("agency_name") or "Government Agency"),
                    requested_records=list(body.get("requested_records") or ["Itemized invoices and approvals"]),
                    jurisdiction_rule_key=body.get("jurisdiction_rule_key"),
                )
                self._send_json(rec.to_dict())
                return

            self._send_json({"error": f"Unknown POST endpoint: {path}"}, HTTPStatus.NOT_FOUND)

    server = ThreadingHTTPServer((host, port), Handler)
    server.csrf_token = csrf_token  # type: ignore[attr-defined]
    return server, state
