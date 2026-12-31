#!/usr/bin/env python3
"""Zero-dependency Local MCP Stdio Tool Server (JSON-RPC 2.0, MCP 2024-11-05) for AI Assistants.

Exposes read-only civic investigation tools over stdin/stdout without cloud accounts,
telemetry, or shell execution:
  - list_methods
  - search_sources
  - query_graph
  - resolve_entities
  - run_flagship_investigation
  - get_api_tier
  - screen_spending
  - verify_replay_bundle

By default (no `--demo` flag), `query_graph`, `search_sources`, `resolve_entities`,
and `run_flagship_investigation` query live public records from
`https://chatwithcongress.com/api/v1/*` (passing `CHATWITH_API_KEY` automatically when
set; `depth=1` on free tier, `depth=2..3` when keyed) and any local loaded workspace
files — NEVER returning fictional demonstration data. Pass `--demo` explicitly to
enable the isolated fictional demonstration dataset for offline demos/tests.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evidence.entity_resolution import EntityRecord, EntityResolver
from evidence.replay import verify_replay_bundle
from graph import explorer as local_explorer
from graph.analytics import query_graph_natural_language
from investigations.real_workflows import (
    NON_CAUSALITY_NOTICE,
    load_fixture_json,
    run_bill_to_lobbying_investigation,
)
from investigations.runner import InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE
from sources.library import SourceLibrary
from sources.live_api import (
    LABS_PORTAL_URL,
    SIGNUP_URL,
    UPGRADE_CALLOUT,
    LiveCongressApiClient,
)

SERVER_VERSION = "0.4.0"
PROTOCOL_VERSION = "2024-11-05"
FICTIONAL_DATA_ORIGIN = "fictional_example"
FICTIONAL_WARNING = "Demonstration — fictional records. Do not report as an actual government investigation."
REAL_BILL_SNAPSHOT = REPO_ROOT / "investigations" / "samples" / "real_bill_119_hr_1968_snapshot.json"

_CANONICAL_ID_RE = re.compile(
    r"\b((?:bill|member|pac|lobbying|committee|ein|lei|ticker):[A-Za-z0-9_.:-]+)\b",
    re.IGNORECASE,
)
_BARE_BILL_RE = re.compile(r"\b([1-9]\d{1,2})-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-([1-9]\d{0,5})\b", re.IGNORECASE)
_HR_TEXT_RE = re.compile(r"\bh\.?\s*r\.?\s*([1-9]\d{0,5})\b", re.IGNORECASE)
_S_TEXT_RE = re.compile(r"\bs\.?\s*([1-9]\d{0,5})\b", re.IGNORECASE)
_FEC_ID_RE = re.compile(r"\b(C\d{8})\b")
_BIOGUIDE_RE = re.compile(r"\b([A-Z]\d{6})\b")
_GRAPHABLE_KINDS = frozenset({"member", "bill", "pac", "lobbying", "committee"})

TOOLS = [
    {
        "name": "list_methods",
        "description": "List all 14 reusable civic investigation methods.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "search_sources",
        "description": "Search the 25-source Government Data Library and live https://chatwithcongress.com/api/v1/search public records (plus any loaded local workspace).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "include_live_entities": {"type": "boolean"},
                "entity_type": {
                    "type": "string",
                    "enum": ["all", "members", "bills", "pacs", "lobbying", "committees", "sec"],
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
        },
    },
    {
        "name": "run_flagship_investigation",
        "description": "Trace Bill -> Lobbying -> Reviewed PAC -> Contributions -> Votes against live https://chatwithcongress.com/api/v1/* public records (or isolated fictional demo only when started with --demo).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bill_id": {"type": "string", "description": "Bill ID (default 119-hr-1968)."},
                "use_verified_snapshot": {
                    "type": "boolean",
                    "description": "Use the bundled real public-records 119-hr-1968 snapshot offline.",
                },
            },
        },
    },
    {
        "name": "query_graph",
        "description": "Query the live public civic knowledge graph at https://chatwithcongress.com/api/v1/* (depth=1 free tier; depth=2..3 with CHATWITH_API_KEY) and loaded local workspace records. Never returns fictional demo data unless started with --demo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Entity name, natural-language query, or canonical ID (e.g. 'bill:119-hr-1968', 'Boeing', 'member:P000197')."},
                "entity_id": {"type": "string", "description": "Optional explicit canonical entity ID."},
                "depth": {"type": "integer", "minimum": 1, "maximum": 3, "description": "Graph hop depth (1 on free tier; 2-3 when CHATWITH_API_KEY is configured)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 150, "description": "Maximum edges to return (default 50)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "resolve_entities",
        "description": "Fail-closed comparison of two legal entity records, enriched with live public registry candidates from https://chatwithcongress.com/api/v1/search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name_a": {"type": "string"},
                "name_b": {"type": "string"},
                "lookup_live": {"type": "boolean"},
            },
            "required": ["name_a", "name_b"],
        },
    },
    {
        "name": "get_api_tier",
        "description": "Check live ChatWith Public API tier (free 1-hop vs API key configured 2-3 hop) and developer signup URLs without ever exposing secret keys.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "screen_spending",
        "description": "Run deterministic purchasing-card / municipal spending screen (pcard-usd/2) with SHA-256 receipts, scrubbed cardholder names, and missing!=0 enforcement.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "purchases": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "vendor": {"type": "string"},
                            "date": {"type": "string"},
                            "amount_usd": {"type": ["string", "number", "null"]},
                            "card_id": {"type": ["string", "null"]},
                            "transaction_ref": {"type": ["string", "null"]},
                            "reference_number": {"type": ["string", "null"]},
                            "txn_number": {"type": ["string", "null"]},
                        },
                        "required": ["vendor", "date"],
                    },
                },
                "blob_sha256": {"type": ["string", "null"]},
                "layout": {"type": "string", "enum": ["standard", "austin", "denver"]},
                "accounting_mode": {"type": "string", "enum": ["none", "repeated_amount", "sum_lines"]},
                "approval_limit_usd": {"type": ["number", "string", "null"]},
                "fiscal_end_month": {"type": ["integer", "null"]},
                "source_url": {"type": "string"},
                "snapshot_date": {"type": "string"},
            },
            "required": ["purchases"],
        },
    },
    {
        "name": "verify_replay_bundle",
        "description": "Verify SHA-256 integrity of a replay bundle JSON object.",
        "inputSchema": {
            "type": "object",
            "properties": {"bundle": {"type": "object"}},
            "required": ["bundle"],
        },
    },
]


def _cap_fictional_finding(finding_dict: dict[str, Any]) -> dict[str, Any]:
    """Ensure fictional demonstration findings never claim supported_finding or published_finding."""
    capped = dict(finding_dict)
    capped["data_origin"] = FICTIONAL_DATA_ORIGIN
    capped["fictional_warning"] = FICTIONAL_WARNING
    if capped.get("level") in ("supported_finding", "published_finding"):
        capped["level"] = "demonstration_only"
        capped["audience"] = "demonstration_only"
    if capped.get("tier") in (None, "supported_finding", "published_finding"):
        capped["tier"] = "demonstration_only"
    return capped


def _unwrap_api(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    inner = payload.get("data")
    return inner if isinstance(inner, dict) else payload


def _extract_entity_id_from_query(query: str) -> str | None:
    q = (query or "").strip()
    if not q:
        return None
    m = _CANONICAL_ID_RE.search(q)
    if m:
        raw = m.group(1)
        prefix, _, rest = raw.partition(":")
        prefix_l = prefix.lower()
        if prefix_l in ("member", "pac", "committee", "lei", "ticker"):
            return f"{prefix_l}:{rest.upper()}"
        if prefix_l == "bill":
            return f"bill:{rest.lower()}"
        return f"{prefix_l}:{rest}"
    m_bill = _BARE_BILL_RE.search(q)
    if m_bill:
        return f"bill:{m_bill.group(1)}-{m_bill.group(2).lower()}-{m_bill.group(3)}"
    m_hr = _HR_TEXT_RE.search(q)
    if m_hr:
        return f"bill:119-hr-{m_hr.group(1)}"
    m_fec = _FEC_ID_RE.search(q)
    if m_fec:
        return f"pac:{m_fec.group(1).upper()}"
    m_bio = _BIOGUIDE_RE.search(q)
    if m_bio:
        return f"member:{m_bio.group(1).upper()}"
    return None


def _local_workspace_graph_path(data_dir: Path | None) -> Path | None:
    if data_dir is None:
        return None
    candidate = Path(data_dir) / "connections.sqlite"
    return candidate if candidate.is_file() else None


def _query_graph_live(
    args: dict[str, Any],
    client: LiveCongressApiClient,
    data_dir: Path | None,
) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    explicit_id = str(args.get("entity_id") or "").strip()
    raw_depth = args.get("depth", 1)
    try:
        depth = max(1, min(int(raw_depth), 3))
    except (TypeError, ValueError):
        depth = 1
    try:
        limit = max(1, min(int(args.get("limit", 50)), 150))
    except (TypeError, ValueError):
        limit = 50

    # Check free-tier depth limit before issuing remote calls.
    if depth > 1 and not client.has_api_key:
        return {
            "status": "upgrade_required",
            "data_origin": "real_public_records",
            "upgrade_required": True,
            "requested_depth": depth,
            "max_default_depth": 1,
            "message": UPGRADE_CALLOUT,
            "signup_url": SIGNUP_URL,
            "labs_portal_url": LABS_PORTAL_URL,
            "api_tier": client.tier_info(),
            "nodes": [],
            "edges": [],
        }

    # Check optional local workspace index first if explicitly supplied via --data-dir.
    local_db = _local_workspace_graph_path(data_dir)
    if local_db is not None:
        target_local = explicit_id or _extract_entity_id_from_query(query)
        try:
            if target_local:
                local_nbr = local_explorer.neighbors(local_db, target_local)
                return {
                    "status": "ok",
                    "data_origin": "local_archive",
                    "query": query,
                    "entity_id": local_nbr["center"]["id"],
                    "center": local_nbr["center"],
                    "edges": local_nbr["edges"],
                    "groups": local_nbr["groups"],
                    "total": local_nbr["total"],
                    "non_causality_notice": NON_CAUSALITY_NOTICE,
                }
            if query:
                local_hits = local_explorer.search(local_db, query)
                if local_hits:
                    top = local_hits[0]
                    local_nbr = local_explorer.neighbors(local_db, top["id"])
                    return {
                        "status": "ok",
                        "data_origin": "local_archive",
                        "query": query,
                        "entity_id": top["id"],
                        "center": local_nbr["center"],
                        "edges": local_nbr["edges"],
                        "groups": local_nbr["groups"],
                        "total": local_nbr["total"],
                        "search_candidates": local_hits[:5],
                        "non_causality_notice": NON_CAUSALITY_NOTICE,
                    }
        except ValueError:
            pass

    target_id = explicit_id or _extract_entity_id_from_query(query)
    search_candidates: list[dict[str, Any]] = []

    if not target_id:
        if len(query) < 2:
            return {
                "status": "invalid_query",
                "data_origin": "real_public_records",
                "query": query,
                "error": "Provide a canonical entity ID (e.g. bill:119-hr-1968, member:P000197) or a search phrase of at least 2 characters.",
                "api_tier": client.tier_info(),
                "nodes": None,
                "edges": None,
            }
        search_resp = client.search(query, limit=10)
        if search_resp.get("upgrade_required"):
            return {
                "status": search_resp["status"],
                "http_status": search_resp.get("http_status"),
                "data_origin": "real_public_records",
                "upgrade_required": True,
                "message": UPGRADE_CALLOUT,
                "signup_url": SIGNUP_URL,
                "labs_portal_url": LABS_PORTAL_URL,
                "api_tier": client.tier_info(),
                "nodes": None,
                "edges": None,
            }
        if search_resp["status"] != "ok":
            return {
                "status": search_resp["status"],
                "data_origin": "real_public_records",
                "checked_at": search_resp["checked_at"],
                "query": query,
                "error": search_resp.get("error"),
                "api_tier": client.tier_info(),
                "nodes": None,
                "edges": None,
            }
        raw_results = _unwrap_api(search_resp.get("data")).get("results") or []
        search_candidates = [r for r in raw_results if isinstance(r, dict)][:10]
        for cand in search_candidates:
            raw_cid = cand.get("entity_id") if isinstance(cand.get("entity_id"), str) else cand.get("id")
            cid = raw_cid.strip() if isinstance(raw_cid, str) else ""
            ckind = str(cand.get("kind") or "").lower() if isinstance(cand.get("kind"), str) else ""
            if cid and (ckind in _GRAPHABLE_KINDS or cid.split(":", 1)[0].lower() in _GRAPHABLE_KINDS):
                target_id = cid
                break
        if not target_id and search_candidates:
            first_raw = (
                search_candidates[0].get("entity_id")
                if isinstance(search_candidates[0].get("entity_id"), str)
                else search_candidates[0].get("id")
            )
            target_id = first_raw.strip() if isinstance(first_raw, str) else ""
        if not target_id:
            return {
                "status": "no_match",
                "data_origin": "real_public_records",
                "checked_at": search_resp["checked_at"],
                "query": query,
                "api_tier": client.tier_info(),
                "nodes": [],
                "edges": [],
                "search_candidates": [],
                "non_causality_notice": NON_CAUSALITY_NOTICE,
            }

    prefix = target_id.split(":", 1)[0].lower() if ":" in target_id else ""
    if prefix in _GRAPHABLE_KINDS:
        nbr = client.get_graph_multi_hop(target_id, depth=depth, limit=limit)
        if nbr.get("upgrade_required"):
            return {
                "status": nbr["status"],
                "http_status": nbr.get("http_status"),
                "data_origin": "real_public_records",
                "upgrade_required": True,
                "requested_depth": depth,
                "message": UPGRADE_CALLOUT,
                "signup_url": SIGNUP_URL,
                "labs_portal_url": LABS_PORTAL_URL,
                "api_tier": client.tier_info(),
                "nodes": None,
                "edges": None,
            }
        if nbr["status"] != "ok":
            return {
                "status": nbr["status"],
                "http_status": nbr.get("http_status"),
                "data_origin": "real_public_records",
                "checked_at": nbr["checked_at"],
                "query": query,
                "entity_id": target_id,
                "error": nbr.get("error"),
                "api_tier": client.tier_info(),
                "nodes": None,
                "edges": None,
            }
        inner = _unwrap_api(nbr.get("data"))
        edges = inner.get("edges") if isinstance(inner.get("edges"), list) else []
        nodes = inner.get("nodes") if isinstance(inner.get("nodes"), list) else []
        q_low = query.lower()
        if "excluded" in q_low:
            edges = [e for e in edges if isinstance(e, dict) and str(e.get("state") or "").lower() == "excluded"]
        elif "possible" in q_low or "uncertain" in q_low:
            edges = [e for e in edges if isinstance(e, dict) and str(e.get("state") or "").lower() in ("possible", "candidate")]
        return {
            "status": "ok",
            "data_origin": "real_public_records",
            "source": client.base_url + "/api/v1",
            "checked_at": nbr["checked_at"],
            "query": query,
            "entity_id": target_id,
            "depth_requested": nbr.get("depth_requested", depth),
            "depth_completed": nbr.get("depth_completed", 1),
            "api_tier": client.tier_info(),
            "center": inner.get("center"),
            "nodes": nodes,
            "edges": edges,
            "stats": inner.get("stats"),
            "search_candidates": search_candidates,
            "limitations": inner.get("limitations") or [],
            "non_causality_notice": NON_CAUSALITY_NOTICE,
        }

    # Non-graphable entity (ticker / ein / lei): return live entity dossier cleanly.
    ent = client.get_entity(target_id)
    if ent.get("upgrade_required"):
        return {
            "status": ent["status"],
            "http_status": ent.get("http_status"),
            "data_origin": "real_public_records",
            "upgrade_required": True,
            "message": UPGRADE_CALLOUT,
            "signup_url": SIGNUP_URL,
            "labs_portal_url": LABS_PORTAL_URL,
            "api_tier": client.tier_info(),
            "nodes": None,
            "edges": None,
        }
    if ent["status"] != "ok":
        return {
            "status": ent["status"],
            "data_origin": "real_public_records",
            "checked_at": ent["checked_at"],
            "query": query,
            "entity_id": target_id,
            "error": ent.get("error"),
            "api_tier": client.tier_info(),
            "nodes": None,
            "edges": None,
        }
    inner = _unwrap_api(ent.get("data"))
    return {
        "status": "ok",
        "data_origin": "real_public_records",
        "source": client.base_url + "/api/v1",
        "checked_at": ent["checked_at"],
        "query": query,
        "entity_id": target_id,
        "depth_requested": depth,
        "depth_completed": 1,
        "api_tier": client.tier_info(),
        "center": {"id": inner.get("entity_id") or target_id, "kind": inner.get("kind"), "label": inner.get("label")},
        "record": inner.get("record"),
        "nodes": [],
        "edges": [],
        "search_candidates": search_candidates,
        "non_causality_notice": NON_CAUSALITY_NOTICE,
    }


def handle_rpc(
    request: Any,
    *,
    allow_demo: bool = False,
    api_client: LiveCongressApiClient | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Handle one parsed JSON-RPC 2.0 request or notification.

    Returns `None` for JSON-RPC notifications (messages without an `"id"` key) so the
    stdio loop emits ZERO bytes per JSON-RPC 2.0 and MCP `2024-11-05`.
    """
    if not isinstance(request, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected a JSON object"},
        }

    # JSON-RPC 2.0 notifications omit "id" (e.g. notifications/initialized, notifications/cancelled)
    if "id" not in request:
        return None

    req_id = request.get("id")
    method = str(request.get("method") or "")
    raw_params = request.get("params")
    params = dict(raw_params) if isinstance(raw_params, dict) else {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": {"name": "chatwith-government-mcp", "version": SERVER_VERSION},
                "capabilities": {"tools": {}},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        raw_args = params.get("arguments")
        args = dict(raw_args) if isinstance(raw_args, dict) else {}
        client = api_client or LiveCongressApiClient(data_dir=data_dir)
        try:
            runner = InvestigationRunner()
            if name == "list_methods":
                out: Any = runner.list_methods()
            elif name == "get_api_tier":
                out = {
                    **client.tier_info(),
                    "demo_enabled": bool(allow_demo),
                }
            elif name == "search_sources":
                query = str(args.get("query") or "").strip()
                lib = SourceLibrary.load_default()
                catalog_matches = [s.to_dict() for s in lib.search(query)]
                include_live = args.get("include_live_entities", True) is not False
                entity_type = str(args.get("entity_type") or "all").strip().lower()
                try:
                    limit = max(1, min(int(args.get("limit", 10)), 50))
                except (TypeError, ValueError):
                    limit = 10

                live_status = "skipped"
                live_entities: list[dict[str, Any]] | None = None
                live_error: str | None = None
                upgrade_required = False
                if include_live and not allow_demo and len(query) >= 2:
                    resp = client.search(query, entity_type=entity_type, limit=limit)
                    live_status = str(resp.get("status") or "unavailable")
                    upgrade_required = bool(resp.get("upgrade_required"))
                    live_error = resp.get("error")
                    if live_status == "ok":
                        raw_items = _unwrap_api(resp.get("data")).get("results")
                        live_entities = raw_items if isinstance(raw_items, list) else []

                local_matches: list[dict[str, Any]] = []
                local_db = _local_workspace_graph_path(data_dir)
                if local_db is not None and query:
                    try:
                        local_matches = local_explorer.search(local_db, query)[:limit]
                    except ValueError:
                        local_matches = []

                out = {
                    "query": query,
                    "data_origin": FICTIONAL_DATA_ORIGIN if allow_demo else "real_public_records",
                    "sources": catalog_matches,
                    "live_entities_status": live_status,
                    "live_entities": live_entities,
                    "live_error": live_error,
                    "upgrade_required": upgrade_required,
                    "local_workspace_matches": local_matches,
                    "api_tier": client.tier_info(),
                }
            elif name == "run_flagship_investigation":
                if allow_demo:
                    inp = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
                    res = runner.run("bill_lobbying_pac", inp, investigation_id="mcp-flagship")
                    out = {
                        "data_origin": FICTIONAL_DATA_ORIGIN,
                        "fictional_warning": FICTIONAL_WARNING,
                        "findings": [_cap_fictional_finding(f.to_dict()) for f in res.findings],
                        "replay_sha256": res.replay_bundle["bundle_sha256"],
                    }
                else:
                    bill_id = str(args.get("bill_id") or "119-hr-1968").strip()
                    use_snap = bool(args.get("use_verified_snapshot", False))
                    fixture = load_fixture_json(REAL_BILL_SNAPSHOT) if use_snap and REAL_BILL_SNAPSHOT.is_file() else None
                    allow_live_call = (not use_snap) and (not client.offline)
                    out = run_bill_to_lobbying_investigation(
                        bill_id,
                        allow_live=allow_live_call,
                        allow_demo=False,
                        api_client=client if allow_live_call else None,
                        fixture_bundle=fixture,
                    )
                    out["api_tier"] = client.tier_info()
            elif name == "query_graph":
                if allow_demo:
                    inp = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
                    res = runner.run("bill_lobbying_pac", inp, investigation_id="mcp-graph")
                    graph_out = query_graph_natural_language(res.graph, str(args.get("query") or ""))
                    out = {
                        **graph_out,
                        "data_origin": FICTIONAL_DATA_ORIGIN,
                        "fictional_warning": FICTIONAL_WARNING,
                    }
                else:
                    out = _query_graph_live(args, client, data_dir)
            elif name == "resolve_entities":
                name_a = str(args.get("name_a") or "")
                name_b = str(args.get("name_b") or "")
                resolver = EntityResolver()
                m = resolver.compare(
                    EntityRecord("a", name_a),
                    EntityRecord("b", name_b),
                )
                out = m.to_dict()
                lookup_live = args.get("lookup_live", True) is not False
                if lookup_live and not allow_demo and not client.offline:
                    live_cands: dict[str, Any] = {
                        "note": "Shared names never auto-merge distinct public identifiers.",
                        "a": None,
                        "b": None,
                        "status": "skipped",
                    }
                    statuses: list[str] = []
                    for slot, raw_name in (("a", name_a.strip()), ("b", name_b.strip())):
                        if len(raw_name) < 2:
                            continue
                        resp = client.search(raw_name, limit=5)
                        statuses.append(str(resp.get("status") or "unavailable"))
                        if resp["status"] == "ok":
                            raw_items = _unwrap_api(resp.get("data")).get("results") or []
                            live_cands[slot] = [
                                {
                                    "entity_id": it.get("entity_id"),
                                    "kind": it.get("kind"),
                                    "label": it.get("label"),
                                    "source_url": it.get("source_url"),
                                }
                                for it in raw_items
                                if isinstance(it, dict)
                            ]
                    if statuses:
                        live_cands["status"] = "ok" if all(s == "ok" for s in statuses) else statuses[0]
                    out["live_public_candidates"] = live_cands
            elif name == "screen_spending":
                screen_args = dict(args)
                if str(screen_args.get("layout") or "").strip().lower() == "standard":
                    screen_args.pop("layout", None)
                res = runner.run("repeat_purchases", screen_args, investigation_id="mcp-spending-screen")
                out = {
                    "findings": [f.to_dict() for f in res.findings],
                    "replay_sha256": res.replay_bundle["bundle_sha256"],
                }
            elif name == "verify_replay_bundle":
                ok, errs = verify_replay_bundle(args.get("bundle") or {})
                out = {"valid": ok, "errors": errs}
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": f"Internal error executing tool `{name}`: {exc}"},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]},
        }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ChatWith Government Read-Only MCP Stdio Server")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Opt in to isolated fictional demonstration data for offline demos/tests (disabled by default)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Optional local workspace directory for local archives and local API key session config",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Disable outbound live public API requests",
    )
    parser.add_argument(
        "--api-base-url",
        default=None,
        help="Override ChatWith Public API base URL (default https://chatwithcongress.com)",
    )
    args = parser.parse_args([] if argv is None else argv)
    client = LiveCongressApiClient(
        base_url=args.api_base_url,
        data_dir=args.data_dir,
        offline=True if args.offline else None,
    )

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
            continue

        try:
            resp = handle_rpc(
                req,
                allow_demo=args.demo,
                api_client=client,
                data_dir=args.data_dir,
            )
        except Exception as exc:
            req_id = req.get("id") if isinstance(req, dict) and "id" in req else None
            if isinstance(req, dict) and "id" not in req:
                continue
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": f"Internal error: {exc}"},
            }

        if resp is None:
            continue
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    return 0


def cli_main() -> int:
    """Console-script entrypoint (`chatwith-mcp`) forwarding sys.argv[1:] to main()."""
    return main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(cli_main())
