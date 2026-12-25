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


_FAVICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">'
    b'<rect width="36" height="36" rx="8" fill="#11293b"/>'
    b'<path d="M8 11H28M8 11L18 27 28 11" fill="none" stroke="#97e9d5" stroke-width="2.2"/>'
    b'<g fill="#97e9d5"><circle cx="8" cy="11" r="3.5"/><circle cx="28" cy="11" r="3.5"/><circle cx="18" cy="27" r="3.5"/></g>'
    b'</svg>'
)

_ASK_BILL_CANONICAL_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.\-])(?<![A-Za-z]['\u2018\u2019])(\d+)-(hconres|sconres|hjres|sjres|hres|sres|hr|s)-([^\s;:?!)\"\u201c\u201d]*)",
    re.IGNORECASE,
)
_ASK_BILL_SHORT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.\-])(?<![A-Za-z]['\u2018\u2019])(h\.?\s*con\.?\s*res\.?|s\.?\s*con\.?\s*res\.?|h\.?\s*j\.?\s*res\.?|s\.?\s*j\.?\s*res\.?|h\.?\s*res\.?|s\.?\s*res\.?|h\.?\s*r\.?|s\.?)\s+([^\s;:?!)\"\u201c\u201d]*)",
    re.IGNORECASE,
)
_ASK_BILL_SHORT_COMPACT_RE = re.compile(
    r"(?<![A-Za-z0-9.\-])(?<![A-Za-z]['\u2018\u2019])(h\.?\s*con\.?\s*res\.?|s\.?\s*con\.?\s*res\.?|h\.?\s*j\.?\s*res\.?|s\.?\s*j\.?\s*res\.?|h\.?\s*res\.?|s\.?\s*res\.?|h\.?\s*r\.?|s\.?)(-?\d[^\s;:?!)\"\u201c\u201d]*)",
    re.IGNORECASE,
)
_ASK_CONGRESS_EXPLICIT_RE = re.compile(
    r"\b(\d+)(?:st|nd|rd|th)\s+congress\b|\bcongress\s*(?:#|no\.?\s*)?(\d+)\b|\((\d+)(?:st|nd|rd|th)\)",
    re.IGNORECASE,
)
_ASK_STOP_WORDS = frozenset(
    {
        "which", "what", "who", "where", "when", "why", "how", "does", "did", "do", "are", "is",
        "the", "a", "an", "on", "in", "of", "to", "for", "with", "from", "about", "show", "me",
        "find", "check", "lobbying", "filings", "filing", "cite", "cites", "cited", "mention",
        "mentions", "reported", "activity", "records", "public", "document", "this", "request",
        "money", "contributions", "donors", "pacs", "pac", "votes", "bill", "bills",
    }
)


def _clean_bill_number_tail(raw_tail: str) -> str:
    """Strip outer sentence punctuation/quotes and valid English possessive ('s / ’s) without masking invalid identifiers."""
    cleaned = raw_tail.rstrip(".,;:?!)]\"'\u2018\u2019\u201c\u201d")
    if re.search(r"['\u2019][sS]$", cleaned):
        cleaned = re.sub(r"['\u2019][sS]$", "", cleaned)
        cleaned = cleaned.rstrip("\"' \u2018\u2019\u201c\u201d")
    return cleaned


def _parse_ask_bill_reference(question: str) -> tuple[str | None, dict[str, Any] | None]:
    """Return (exact_bill_id, issue_info) validating ALL bill tokens in a question without guessing or dropping extra bills."""
    found_bills: list[str] = []
    canonical_spans: list[tuple[int, int]] = []
    for m in _ASK_BILL_CANONICAL_TOKEN_RE.finditer(question):
        canonical_spans.append((m.start(), m.end()))
        cong = int(m.group(1))
        btype = m.group(2).lower()
        tail = _clean_bill_number_tail(m.group(3))
        raw_tok = f"{m.group(1)}-{m.group(2)}-{tail}"
        if re.fullmatch(r"\d+", tail):
            bnum = int(tail)
            if 93 <= cong <= 130 and 1 <= bnum <= 99999:
                bid = f"{cong}-{btype}-{bnum}"
                if bid not in found_bills:
                    found_bills.append(bid)
                continue
        return None, {
            "mode": "bill_invalid",
            "bill_citation": raw_tok,
            "message": (
                f"'{raw_tok}' is not a valid Congressional bill identifier "
                "(supported Congresses are 93–130 with a whole bill number from 1 to 99999, e.g. '119-hr-1968')."
            ),
            "suggested_ids": ["119-hr-1968"],
        }

    def _overlaps_canonical(start: int, end: int) -> bool:
        return any(not (end <= cs or start >= ce) for cs, ce in canonical_spans)

    short_candidates = sorted(
        list(_ASK_BILL_SHORT_TOKEN_RE.finditer(question))
        + list(_ASK_BILL_SHORT_COMPACT_RE.finditer(question)),
        key=lambda mo: mo.start(),
    )
    seen_short_spans: list[tuple[int, int]] = []
    ambiguous_issues: list[dict[str, Any]] = []
    for m2 in short_candidates:
        if _overlaps_canonical(m2.start(), m2.end()) or any(
            not (m2.end() <= ss or m2.start() >= se) for ss, se in seen_short_spans
        ):
            continue
        raw_prefix = m2.group(1)
        btype = re.sub(r"[\s.]+", "", raw_prefix).lower()
        tail = _clean_bill_number_tail(m2.group(2))
        # Skip non-numeric ordinary prose matches (e.g. "S corporation" or "is the") and KEEP scanning!
        if not re.match(r"^-?\d", tail):
            continue
        seen_short_spans.append((m2.start(), m2.end()))
        cit_str = f"{raw_prefix.strip()} {tail}".strip()
        if not re.fullmatch(r"\d+", tail):
            return None, {
                "mode": "bill_invalid",
                "bill_citation": cit_str,
                "message": (
                    f"'{cit_str}' is not a valid bill number "
                    "(bill numbers must be positive whole integers up to 99999, e.g. '119-hr-1968')."
                ),
                "suggested_ids": ["119-hr-1968"],
            }
        bnum = int(tail)
        if not (1 <= bnum <= 99999):
            return None, {
                "mode": "bill_invalid",
                "bill_citation": cit_str,
                "message": (
                    f"'{cit_str}' is not a valid bill number "
                    "(bill numbers must be positive integers up to 99999, e.g. '119-hr-1968')."
                ),
                "suggested_ids": ["119-hr-1968"],
            }
        explicit_congresses: set[int] = set()
        invalid_congresses: set[int] = set()
        for cm in _ASK_CONGRESS_EXPLICIT_RE.finditer(question):
            raw_c = cm.group(1) or cm.group(2) or cm.group(3)
            if raw_c:
                c_val = int(raw_c)
                if 93 <= c_val <= 130:
                    explicit_congresses.add(c_val)
                else:
                    invalid_congresses.add(c_val)
        if invalid_congresses:
            bad_c = sorted(invalid_congresses)[0]
            return None, {
                "mode": "bill_invalid",
                "bill_citation": f"{cit_str} (Congress {bad_c})",
                "message": (
                    f"Congress {bad_c} is outside the supported range (93rd–130th Congress). "
                    "Specify a valid Congress number, e.g. '119-hr-1968'."
                ),
                "suggested_ids": [f"119-{btype}-{bnum}", f"118-{btype}-{bnum}"],
            }
        if len(explicit_congresses) == 1:
            cong = next(iter(explicit_congresses))
            bid = f"{cong}-{btype}-{bnum}"
            if bid not in found_bills:
                found_bills.append(bid)
        else:
            ambiguous_issues.append(
                {
                    "mode": "bill_ambiguous",
                    "bill_citation": cit_str,
                    "bill_type": btype,
                    "bill_number": bnum,
                    "suggested_ids": [f"119-{btype}-{bnum}", f"118-{btype}-{bnum}"],
                }
            )

    if len(found_bills) > 1:
        listed = ", ".join(b.upper() for b in found_bills)
        return None, {
            "mode": "bill_ambiguous",
            "bill_citation": " / ".join(b.upper() for b in found_bills),
            "suggested_ids": found_bills,
            "message": (
                f"Your question names multiple distinct bills ({listed}). "
                "Ask about one bill at a time so filings and records stay strictly separated, "
                "or open each bill individually in the Connection Map below."
            ),
        }
    if len(found_bills) == 1 and ambiguous_issues:
        amb_cits = [found_bills[0].upper()] + [a["bill_citation"] for a in ambiguous_issues]
        sugg = list(found_bills)
        for a in ambiguous_issues:
            for sid in a.get("suggested_ids") or []:
                if sid not in sugg:
                    sugg.append(sid)
        return None, {
            "mode": "bill_ambiguous",
            "bill_citation": " / ".join(amb_cits),
            "suggested_ids": sugg[:6],
            "message": (
                f"Your question references multiple bills ({', '.join(amb_cits)}). "
                "Ask about one bill at a time with an explicit Congress number so filings are not conflated."
            ),
        }
    if len(found_bills) == 1:
        return found_bills[0], None
    if ambiguous_issues:
        return None, ambiguous_issues[0]
    return None, None


def _extract_ask_bill_id(question: str) -> str | None:
    exact_id, _ = _parse_ask_bill_reference(question)
    return exact_id


def _build_live_ask_evidence(
    question: str,
    live_api: Any,
    *,
    include_possible_paths: bool = True,
) -> dict[str, Any] | None:
    """Query live read-only public records for Tab 1 Ask when running online (fail-safe)."""
    if live_api is None or getattr(live_api, "offline", False):
        return None
    bill_id, issue_info = _parse_ask_bill_reference(question)
    if issue_info is not None:
        issue_mode = issue_info.get("mode") or "bill_ambiguous"
        cit = issue_info["bill_citation"]
        sugg = issue_info.get("suggested_ids") or []
        if issue_mode == "bill_invalid":
            return {
                "mode": "bill_invalid",
                "bill_citation": cit,
                "suggested_ids": sugg,
                "message": issue_info["message"],
                "non_causality_notice": "Bill references must specify a valid Congress (93–130) and positive bill number before querying public records.",
            }
        return {
            "mode": "bill_ambiguous",
            "bill_citation": cit,
            "suggested_ids": sugg,
            "message": issue_info.get("message") or (
                f"'{cit}' can refer to different bills across sessions of Congress. "
                f"Specify the Congress number (for example, '{sugg[0]}' or '{cit} in the 118th Congress') "
                "so we inspect the exact legislation you mean."
            ),
            "non_causality_notice": "Confirming a single bill and Congress number prevents attributing filings to the wrong bill.",
        }
    if bill_id:
        try:
            trace = run_bill_to_lobbying_investigation(
                bill_id,
                allow_live=True,
                allow_demo=False,
                api_client=live_api,
            )
            if trace.get("status") == "ok" and (trace.get("edges") or trace.get("bill")):
                bill_obj = trace.get("bill") or {}
                canonical_id = str(trace.get("bill_id") or f"bill:{bill_id}")
                target_lower = canonical_id.lower()

                def _is_direct_to_bill(edge: dict[str, Any]) -> bool:
                    if edge.get("is_direct") is False:
                        return False
                    raw_hop = edge.get("hop")
                    if raw_hop is not None and (isinstance(raw_hop, bool) or not isinstance(raw_hop, int) or raw_hop != 1):
                        return False
                    s = str(edge.get("source") or "").strip().lower()
                    t = str(edge.get("target") or "").strip().lower()
                    return bool(s and t and s != t and target_lower in (s, t))

                def _is_clean_verified_edge(edge: dict[str, Any]) -> bool:
                    return (
                        _is_direct_to_bill(edge)
                        and not edge.get("disputed")
                        and not edge.get("needs_review")
                        and not edge.get("conflict")
                    )

                all_verified = [e for e in (trace.get("verified_edges") or []) if _is_clean_verified_edge(e)]
                all_uncertain = (
                    [e for e in (trace.get("uncertain_edges") or []) if _is_direct_to_bill(e)]
                    if include_possible_paths
                    else []
                )
                verified_edges = all_verified[:12]
                uncertain_edges = all_uncertain[:12]
                excluded_omitted = len(trace.get("excluded_edges") or [])
                trace_counts = trace.get("counts") or {}
                return {
                    "mode": "bill_trace",
                    "entity_id": canonical_id,
                    "label": str(bill_obj.get("label") or canonical_id),
                    "counts": trace_counts,
                    "bill_counts": ((bill_obj.get("record") or {}).get("counts") or {}),
                    "edges": verified_edges,
                    "verified_edges": verified_edges,
                    "verified_total": len(all_verified),
                    "verified_shown": len(verified_edges),
                    "uncertain_edges": uncertain_edges,
                    "uncertain_total": len(all_uncertain),
                    "uncertain_shown": len(uncertain_edges),
                    "truncated": bool(trace_counts.get("truncated")),
                    "excluded_edges_omitted": excluded_omitted,
                    "include_possible_paths": bool(include_possible_paths),
                    "non_causality_notice": trace.get("non_causality_notice") or "",
                    "explore_url": f"/explore#{canonical_id}",
                    "checked_at": trace.get("checked_at"),
                }
            return None
        except Exception:
            return None
    tokens = [
        tok for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]{1,30}", question)
        if tok.lower() not in _ASK_STOP_WORDS
    ]
    query = " ".join(tokens[:4]).strip()
    if len(query) < 2:
        return None
    try:
        resp = live_api.search(query, limit=8)
        if resp.get("status") != "ok":
            return None
        raw_data = resp.get("data")
        inner = raw_data.get("data") if isinstance(raw_data, dict) and isinstance(raw_data.get("data"), dict) else raw_data
        if not isinstance(inner, dict) or not isinstance(inner.get("results"), list):
            return None
        raw_items = inner["results"]
        parsed_results: list[dict[str, Any]] = []
        for it in raw_items[:8]:
            if not isinstance(it, dict):
                return None
            if "entity_id" in it and it.get("entity_id") is not None:
                if not isinstance(it.get("entity_id"), str) or not it["entity_id"].strip():
                    return None
                eid = it["entity_id"].strip()
            elif "id" in it and it.get("id") is not None:
                if not isinstance(it.get("id"), str) or not it["id"].strip():
                    return None
                eid = it["id"].strip()
            else:
                return None
            parsed_results.append(
                {
                    "entity_id": eid,
                    "kind": str(it.get("kind") or ""),
                    "label": str(it.get("label") or it.get("name") or eid),
                    "subtitle": it.get("subtitle"),
                    "source_url": it.get("source_url"),
                    "explore_url": f"/explore#{eid}",
                }
            )
        return {
            "mode": "entity_search",
            "query": query,
            "searched": True,
            "results": parsed_results,
            "non_causality_notice": "Public filings document names, amounts, and dates only; records alone do not establish motive or causation.",
            "checked_at": resp.get("checked_at"),
        }
    except Exception:
        return None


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
    local_archive_pinned = state.local_archive_pinned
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

            if path == "/favicon.ico":
                self._send_bytes(_FAVICON_SVG, "image/svg+xml")
                return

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
                if state.is_local_archive_pinned or getattr(state.live_api, "offline", False):
                    self._send_json(
                        {
                            "status": "offline",
                            "offline": True,
                            "local_archive_pinned": state.is_local_archive_pinned,
                            "error": "Offline or pinned local-archive mode is active; outbound live public API lookups are disabled.",
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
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
                if state.is_local_archive_pinned or getattr(state.live_api, "offline", False):
                    self._send_json(
                        {
                            "status": "offline",
                            "offline": True,
                            "local_archive_pinned": state.is_local_archive_pinned,
                            "error": "Offline or pinned local-archive mode is active; outbound live public API lookups are disabled.",
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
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
                if state.is_local_archive_pinned or getattr(state.live_api, "offline", False):
                    self._send_json(
                        {
                            "status": "offline",
                            "offline": True,
                            "local_archive_pinned": state.is_local_archive_pinned,
                            "error": "Offline or pinned local-archive mode is active; outbound live public API lookups are disabled.",
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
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
                    if state.is_local_archive_pinned:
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
                contains_private_byod = bool(body.get("contains_private_byod", False))
                strict_local_only = bool(
                    body.get("local_only", False)
                    or contains_private_byod
                    or getattr(state.live_api, "offline", False)
                    or state.is_local_archive_pinned
                )
                try:
                    report = state.engine.investigate(
                        question,
                        inputs=inputs,
                        contains_private_byod=contains_private_byod,
                        local_only=strict_local_only,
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
                live_evidence = None
                if (
                    report.method_result is None
                    and not strict_local_only
                    and not state.allow_demo
                ):
                    live_evidence = _build_live_ask_evidence(
                        question,
                        state.live_api,
                        include_possible_paths=inc_poss,
                    )
                report_dict = report.to_dict()
                if isinstance(live_evidence, dict) and live_evidence.get("mode") in ("bill_trace", "entity_search"):
                    bm = str(report_dict.get("backend_mode") or "offline_deterministic")
                    planner_label = (
                        "Offline catalog planner"
                        if bm == "offline_deterministic"
                        else ("Local AI research planner" if bm == "local_openai_compatible" else f"Remote AI research planner ({bm})")
                    )
                    report_dict["planner_note"] = (
                        f"Live public records were queried above via chatwithcongress.com/api/v1. "
                        f"The {planner_label.lower()} below reviews source catalog coverage separately."
                    )
                    if str(report_dict.get("editorial_brief") or "").startswith("No source records were searched."):
                        report_dict["editorial_brief"] = (
                            f"{planner_label} summary (separate from the live public-record lookup shown above). "
                            + str(report_dict["editorial_brief"]).removeprefix("No source records were searched.").strip()
                        )
                self._send_json(
                    {
                        **report_dict,
                        "is_fictional_sample": sample,
                        "live_evidence": live_evidence,
                    }
                )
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
