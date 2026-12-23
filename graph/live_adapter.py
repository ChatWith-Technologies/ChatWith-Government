"""Live Public API Data Source Adapter for `/explore`, `/companies`, and `/cases`.

Allows any user to run the ChatWith Government workstation immediately after
cloning with ZERO private SQLite archives by querying the public read-only API
at `https://chatwithcongress.com/api/v1/*` (free 1-hop tier by default, or
API key configured where the server enforces your tier's hop depth up to 3 hops
and rate limits).

Privacy & evidence invariants:
  - Local cases, notes, uploaded PDFs/CSVs, local company review decisions, and
    BYOD spending screens NEVER leave the user's computer.
  - Only explicit public entity search terms or canonical public entity IDs
    (e.g. `bill:119-hr-1968`, `member:P000197`, `pac:C00142711`) are sent to
    `https://chatwithcongress.com/api/v1/*`.
  - Every graph edge preserves the 4-question evidence proof (`connection_what`,
    `connection_when`, `https://` `source_url`, `conclusion_scope`) and its
    exact direct `source` and `target` endpoints.
  - Multi-hop paths (e.g. `H.R. 1968 <- Boeing Company -> Boeing Company PAC`)
    are NEVER collapsed into a false direct connection: every hop retains its
    real direct endpoints and intermediate nodes, and `verify_edge()` only
    accepts true direct 1-hop edges while `verify_path_chain()` verifies
    ordered multi-hop chains explicitly.
  - Fictional demo data is NEVER mixed into live results.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import sqlite3
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from graph.company_reviews import STATES, StaleDecision
from sources.live_api import (
    LABS_PORTAL_URL,
    SIGNUP_URL,
    UPGRADE_CALLOUT,
    LiveCongressApiClient,
)

LIVE_SNAPSHOT_ID = "live-api-v1"
LIVE_REVIEWS_DB = "live-company-reviews.sqlite"
LIVE_CACHE_DB = "live-cache.sqlite"
PAGE = 8

GRAPHABLE_KINDS = frozenset({"member", "bill", "pac", "lobbying", "committee"})
LIVE_ENTITY_KINDS = frozenset(
    {"member", "bill", "pac", "lobbying", "committee", "sec", "lei", "ein", "ticker"}
)
LIVE_COMPANY_KINDS = frozenset(
    {"lobbying", "sec", "lei", "ein", "ticker", "pac", "recipient", "sam", "registrant"}
)

_KIND_TO_API_TYPE = {
    "": "all",
    "all": "all",
    "member": "members",
    "bill": "bills",
    "pac": "pacs",
    "lobbying": "lobbying",
    "registrant": "lobbying",
    "committee": "committees",
    "sec": "sec",
    "lei": "sec",
    "ein": "sec",
    "ticker": "sec",
    "company": "all",
}

_API_KIND_TO_EXPLORER_KIND = {
    "member": "member",
    "bill": "bill",
    "pac": "pac",
    "lobbying": "lobbying",
    "committee": "committee",
    "sec_company": "sec",
    "sec": "sec",
    "ticker": "sec",
    "gleif_org": "lei",
    "lei": "lei",
    "irs_org": "ein",
    "ein": "ein",
}

_EDGE_TYPE_TO_RELATION = {
    "SPONSORED": "sponsor",
    "COSPONSORED": "cosponsor",
    "NAMED_IN_LD2": "mention",
    "LOBBIED_ON": "mention",
    "LINKED_PAC": "link",
    "GAVE_DIRECTLY_TO": "gift",
    "GAVE_TO_COMMITTEE_MEMBERS": "gift",
    "SERVES_ON": "seat",
    "VOTED_ON": "vote",
}

_CGNAT_NET = ipaddress.IPv4Network((0x64400000, 10))  # RFC 6598 shared address space


class LiveApiUpgradeRequired(ValueError):
    """Raised when a free-tier user requests depth>1 or upstream returns 401/402/403/429."""

    def __init__(
        self,
        message: str = UPGRADE_CALLOUT,
        *,
        status_code: int = 402,
        code: str = "api_key_required",
        max_default_depth: int = 1,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = code
        self.max_default_depth = int(max_default_depth)
        self.signup_url = SIGNUP_URL
        self.labs_portal_url = LABS_PORTAL_URL

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "code": self.code,
            "upgrade_required": True,
            "signup_url": self.signup_url,
            "labs_portal_url": self.labs_portal_url,
            "max_default_depth": self.max_default_depth,
        }


class LiveApiUnavailable(OSError):
    """Raised when the live public API is unreachable or offline."""

    def __init__(self, message: str = "Live public API is currently unavailable.") -> None:
        super().__init__(message)
        self.status_code = 503


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _unwrap(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    inner = payload.get("data")
    return inner if isinstance(inner, dict) else payload


def _safe_https_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw or "\\" in raw or any(ch.isspace() for ch in raw):
        return None
    parsed = urlsplit(raw)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return None
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return raw
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return None
    if not ip_obj.is_global:
        return None
    return raw


def _normalize_kind(raw_kind: Any, entity_id: str = "") -> str:
    cleaned = str(raw_kind or "").strip().lower()
    if cleaned in _API_KIND_TO_EXPLORER_KIND:
        return _API_KIND_TO_EXPLORER_KIND[cleaned]
    prefix = entity_id.split(":", 1)[0].strip().lower() if ":" in entity_id else ""
    if prefix in _API_KIND_TO_EXPLORER_KIND:
        return _API_KIND_TO_EXPLORER_KIND[prefix]
    return cleaned or prefix or "lobbying"


def _normalize_relation(raw_type: Any) -> str:
    cleaned = str(raw_type or "").strip()
    if cleaned in _EDGE_TYPE_TO_RELATION:
        return _EDGE_TYPE_TO_RELATION[cleaned]
    up = cleaned.upper()
    if up in _EDGE_TYPE_TO_RELATION:
        return _EDGE_TYPE_TO_RELATION[up]
    return cleaned.lower() or "link"


def _check_api_response(resp: dict[str, Any], *, max_default_depth: int) -> None:
    status = str(resp.get("status") or "")
    if resp.get("upgrade_required") or status in ("upgrade_required", "rate_limited", "auth_error"):
        http_status = int(resp.get("http_status") or 402)
        if http_status == 429:
            code = "api_rate_limited"
        elif http_status in (401, 403):
            code = "api_auth_error"
        else:
            code = "api_key_required"
        raise LiveApiUpgradeRequired(
            str(resp.get("error") or UPGRADE_CALLOUT),
            status_code=http_status,
            code=code,
            max_default_depth=max_default_depth,
        )
    if status == "not_found":
        raise ValueError("This public record was not found in the live ChatWithCongress API.")
    if status == "insecure_transport":
        raise LiveApiUnavailable(str(resp.get("error") or "Refusing insecure HTTP transport."))
    if status != "ok":
        err = str(resp.get("error") or "Live public API is unavailable.")
        if status == "offline":
            raise LiveApiUnavailable("Offline mode is enabled. Connect online or open a local archive folder.")
        raise LiveApiUnavailable(f"Live public API is temporarily unavailable ({err}).")


def _field(body: dict[str, Any], key: str, limit: int = 120) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError("Invalid search field.")
    return value.strip()


def _slim_node(n: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": n["id"],
        "kind": n["kind"],
        "label": n["label"],
        "degree": n.get("degree") if isinstance(n.get("degree"), int) else 1,
    }


class LiveExplorerAdapter:
    """Adapts live `https://chatwithcongress.com/api/v1/*` into `/explore` & `/cases` contracts."""

    def __init__(self, api_client: LiveCongressApiClient, data_dir: Path) -> None:
        self.api = api_client
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_path = self.data_dir / LIVE_CACHE_DB
        self._init_cache()

    def _init_cache(self) -> None:
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS live_node(
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    label TEXT NOT NULL,
                    degree INTEGER,
                    source_url TEXT,
                    metadata TEXT,
                    checked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS live_edge(
                    root TEXT NOT NULL,
                    peer TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    PRIMARY KEY(root, peer, relation)
                );
                """
            )
            db.commit()

    def _cache_nodes(self, nodes: list[dict[str, Any]], checked_at: str) -> None:
        if not nodes:
            return
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.executemany(
                """
                INSERT INTO live_node(id, kind, label, degree, source_url, metadata, checked_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    kind=excluded.kind,
                    label=excluded.label,
                    degree=COALESCE(excluded.degree, live_node.degree),
                    source_url=COALESCE(excluded.source_url, live_node.source_url),
                    metadata=COALESCE(excluded.metadata, live_node.metadata),
                    checked_at=excluded.checked_at
                """,
                [
                    (
                        n["id"],
                        n["kind"],
                        n["label"],
                        n.get("degree"),
                        n.get("source_url"),
                        json.dumps(n.get("metadata") or {}),
                        checked_at,
                    )
                    for n in nodes
                    if n.get("id") and n.get("label")
                ],
            )
            db.commit()

    def _cache_direct_edges(self, direct_rows: list[tuple[str, str, str, dict[str, Any]]], checked_at: str) -> None:
        """Cache ONLY true direct 1-hop edges under their actual (source, target, relation) endpoints."""
        if not direct_rows:
            return
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.executemany(
                """
                INSERT INTO live_edge(root, peer, relation, payload, checked_at)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(root, peer, relation) DO UPDATE SET
                    payload=excluded.payload,
                    checked_at=excluded.checked_at
                """,
                [
                    (root_id, peer_id, rel, json.dumps(payload), checked_at)
                    for root_id, peer_id, rel, payload in direct_rows
                ],
            )
            db.commit()

    def get_cached_node(self, node_id: str) -> dict[str, Any] | None:
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM live_node WHERE id=?", (node_id,)).fetchone()
            if row is None:
                return None
            return {
                "id": row["id"],
                "kind": row["kind"],
                "label": row["label"],
                "degree": row["degree"],
                "source_url": row["source_url"],
                "metadata": json.loads(row["metadata"] or "{}"),
            }

    def get_cached_direct_edge(self, root_id: str, peer_id: str, relation: str) -> dict[str, Any] | None:
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            row = db.execute(
                "SELECT payload FROM live_edge WHERE root=? AND peer=? AND relation=?",
                (root_id, peer_id, relation),
            ).fetchone()
            if not row:
                return None
            payload = json.loads(row[0])
            # Defensive: never treat a cached non-direct edge as direct.
            if payload.get("is_direct") is False or int(payload.get("hop") or 1) > 1:
                return None
            return payload

    def info(self) -> dict[str, Any]:
        return {
            "mode": "live_public_api",
            "checked": _utc_now(),
            "counts": {},
            "links": 0,
            "omitted": 0,
            "companyReviews": True,
            "base_url": self.api.base_url,
            "apiTier": self.api.tier_info(),
        }

    def search(self, query: str, kind: str = "", offset: int = 0) -> dict[str, Any]:
        q = (query or "").strip()
        if len(q) < 2 or len(q) > 120:
            raise ValueError("Enter 2 to 120 characters to search live public records.")
        if kind and kind not in _KIND_TO_API_TYPE:
            return {
                "matches": [],
                "more": False,
                "mode": "live_public_api",
                "note": f"Record type '{kind}' is available in local SQLite archives only.",
            }
        api_type = _KIND_TO_API_TYPE.get(kind, "all")
        resp = self.api.search(q, entity_type=api_type, limit=50)
        _check_api_response(resp, max_default_depth=self.api.max_default_depth)
        inner = _unwrap(resp.get("data"))
        raw_results = inner.get("results")
        if not isinstance(raw_results, list):
            raise LiveApiUnavailable("Live search response omitted results list.")

        checked_at = str(resp.get("checked_at") or _utc_now())
        matches: list[dict[str, Any]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("entity_id") or item.get("id") or "").strip()
            label = str(item.get("label") or eid).strip()
            if not eid or not label:
                continue
            ekind = _normalize_kind(item.get("kind"), eid)
            if kind == "company" and ekind not in LIVE_COMPANY_KINDS:
                continue
            if kind in ("sec", "lei", "ein", "ticker") and ekind != kind and not (kind == "sec" and ekind in ("sec", "lei", "ein", "ticker")):
                continue
            matches.append(
                {
                    "id": eid,
                    "kind": ekind,
                    "label": label,
                    "degree": None,
                    "subtitle": item.get("subtitle"),
                    "source_url": _safe_https_url(item.get("source_url")),
                    "api_url": item.get("api_url"),
                    "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
                }
            )
        self._cache_nodes(matches, checked_at)
        page = matches[offset : offset + 20]
        return {
            "matches": page,
            "more": len(matches) > offset + 20,
            "mode": "live_public_api",
            "checked_at": checked_at,
            "unavailable_sources": inner.get("unavailable_sources") or [],
        }

    def _project_neighborhood(
        self,
        node_id: str,
        resp: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        inner = _unwrap(resp.get("data"))
        center_raw = inner.get("center") if isinstance(inner.get("center"), dict) else {}
        center_id = str(center_raw.get("id") or node_id)
        center_kind = _normalize_kind(center_raw.get("kind"), center_id)
        center_label = str(center_raw.get("label") or center_id).strip()

        nodes_by_id: dict[str, dict[str, Any]] = {}
        for n in inner.get("nodes") or []:
            if not isinstance(n, dict) or not n.get("id"):
                continue
            nid = str(n["id"])
            nodes_by_id[nid] = {
                "id": nid,
                "kind": _normalize_kind(n.get("kind"), nid),
                "label": str(n.get("label") or nid).strip(),
                "degree": None,
                "source_url": _safe_https_url(n.get("source_url")),
                "metadata": n.get("metadata") if isinstance(n.get("metadata"), dict) else {},
            }

        raw_edges = inner.get("edges") if isinstance(inner.get("edges"), list) else []
        deg_count: dict[str, int] = {}
        for e in raw_edges:
            if not isinstance(e, dict):
                continue
            s = str(e.get("source") or "")
            t = str(e.get("target") or "")
            if s and t and s != t:
                deg_count[s] = deg_count.get(s, 0) + 1
                deg_count[t] = deg_count.get(t, 0) + 1

        for nid, nd in nodes_by_id.items():
            if nid in deg_count:
                nd["degree"] = deg_count[nid]
            elif nd["kind"] in GRAPHABLE_KINDS:
                nd["degree"] = 2

        center = nodes_by_id.get(center_id) or {
            "id": center_id,
            "kind": center_kind,
            "label": center_label,
            "degree": deg_count.get(center_id, 0),
            "source_url": _safe_https_url(center_raw.get("source_url")),
            "metadata": center_raw.get("metadata") if isinstance(center_raw.get("metadata"), dict) else {},
        }
        nodes_by_id[center_id] = center

        # Step 1: Parse every raw edge preserving its TRUE direct (source, target) endpoints.
        direct_records: list[dict[str, Any]] = []
        adj: dict[str, list[tuple[str, dict[str, Any], bool]]] = {}
        direct_cache_rows: list[tuple[str, str, str, dict[str, Any]]] = []
        seen_direct: set[tuple[str, str, str]] = set()

        for e in raw_edges:
            if not isinstance(e, dict):
                continue
            src = str(e.get("source") or "")
            dst = str(e.get("target") or "")
            safe_url = _safe_https_url(e.get("source_url"))
            if not src or not dst or src == dst or not safe_url:
                continue
            rel = _normalize_relation(e.get("type"))
            dkey = (src, dst, rel)
            if dkey in seen_direct:
                continue
            seen_direct.add(dkey)

            src_node = nodes_by_id.get(src) or {
                "id": src,
                "kind": _normalize_kind("", src),
                "label": src,
                "degree": deg_count.get(src, 1),
                "source_url": safe_url,
            }
            dst_node = nodes_by_id.get(dst) or {
                "id": dst,
                "kind": _normalize_kind("", dst),
                "label": dst,
                "degree": deg_count.get(dst, 1),
                "source_url": safe_url,
            }
            nodes_by_id.setdefault(src, src_node)
            nodes_by_id.setdefault(dst, dst_node)

            what = str(e.get("connection_what") or "").strip()
            when = str(e.get("connection_when") or "See source record").strip()
            scope = str(e.get("conclusion_scope") or "").strip()
            attrs = e.get("attributes") if isinstance(e.get("attributes"), dict) else {}
            proof_parts = []
            if attrs.get("review_class"):
                proof_parts.append(f"Review class: {attrs['review_class']}")
            if attrs.get("filings") is not None:
                proof_parts.append(f"Filings: {attrs['filings']}")
            if attrs.get("total_usd") is not None:
                proof_parts.append(f"Reported total: ${attrs['total_usd']}")
            if attrs.get("role"):
                proof_parts.append(f"Role: {attrs['role']}")
            base_proof = " | ".join(proof_parts) if proof_parts else None

            rec = {
                "source_node": _slim_node(src_node),
                "target_node": _slim_node(dst_node),
                "relation": rel,
                "date": when,
                "url": safe_url,
                "proof": base_proof,
                "claim": what,
                "limit": scope,
                "evidence_state": str(e.get("state") or "verified"),
            }
            direct_records.append(rec)
            adj.setdefault(src, []).append((dst, rec, True))
            adj.setdefault(dst, []).append((src, rec, False))

            # Cache strictly under TRUE direct endpoints (both traversal orientations).
            fwd_payload = {
                "peer": rec["target_node"],
                "source_node": rec["source_node"],
                "target_node": rec["target_node"],
                "relation": rel,
                "date": when,
                "url": safe_url,
                "outgoing": True,
                "is_direct": True,
                "hop": 1,
                "via": [],
                "chain": None,
                "proof": base_proof,
                "claim": what,
                "limit": scope,
                "evidence_state": rec["evidence_state"],
            }
            rev_payload = {
                **fwd_payload,
                "peer": rec["source_node"],
                "outgoing": False,
            }
            direct_cache_rows.append((src, dst, rel, fwd_payload))
            direct_cache_rows.append((dst, src, rel, rev_payload))

        # Step 2: BFS from center_id across TRUE direct edges to build exact hop chains.
        shortest_chain_to: dict[str, list[dict[str, Any]]] = {center_id: []}
        q: deque[str] = deque([center_id])
        while q:
            u = q.popleft()
            u_chain = shortest_chain_to[u]
            if len(u_chain) >= 3:
                continue
            for v, rec, outgoing in adj.get(u, []):
                if v in shortest_chain_to:
                    continue
                hop_obj = {
                    "from": _slim_node(nodes_by_id[u]),
                    "to": _slim_node(nodes_by_id[v]),
                    "source_node": rec["source_node"],
                    "target_node": rec["target_node"],
                    "relation": rec["relation"],
                    "outgoing": outgoing,
                    "date": rec["date"],
                    "url": rec["url"],
                    "claim": rec["claim"],
                    "limit": rec["limit"],
                    "evidence_state": rec["evidence_state"],
                }
                shortest_chain_to[v] = [*u_chain, hop_obj]
                q.append(v)

        # Step 3: Build projected edges for /explore, NEVER collapsing hop>=2 into is_direct=True!
        projected_edges: list[dict[str, Any]] = []
        seen_proj: set[tuple[str, str, int, str]] = set()

        for rec in direct_records:
            src_id = rec["source_node"]["id"]
            dst_id = rec["target_node"]["id"]
            rel = rec["relation"]
            if src_id == center_id or dst_id == center_id:
                outgoing = src_id == center_id
                peer = rec["target_node"] if outgoing else rec["source_node"]
                pkey = (peer["id"], rel, 1, "")
                if pkey in seen_proj:
                    continue
                seen_proj.add(pkey)
                projected_edges.append(
                    {
                        "peer": peer,
                        "source_node": rec["source_node"],
                        "target_node": rec["target_node"],
                        "relation": rel,
                        "date": rec["date"],
                        "url": rec["url"],
                        "outgoing": outgoing,
                        "is_direct": True,
                        "hop": 1,
                        "via": [],
                        "chain": None,
                        "proof": rec["proof"],
                        "claim": rec["claim"],
                        "limit": rec["limit"],
                        "evidence_state": rec["evidence_state"],
                    }
                )
            else:
                # Multi-hop edge: attach ONLY via its verified direct chain from center_id!
                chain_src = shortest_chain_to.get(src_id)
                chain_dst = shortest_chain_to.get(dst_id)
                if chain_src is not None and (chain_dst is None or len(chain_src) <= len(chain_dst)):
                    prefix_chain = chain_src
                    from_node = rec["source_node"]
                    to_node = rec["target_node"]
                    outgoing = True
                elif chain_dst is not None:
                    prefix_chain = chain_dst
                    from_node = rec["target_node"]
                    to_node = rec["source_node"]
                    outgoing = False
                else:
                    # Unconnected edge in neighborhood payload: never invent a link to center.
                    continue

                if any(step["from"]["id"] == to_node["id"] or step["to"]["id"] == to_node["id"] for step in prefix_chain):
                    # Avoid cyclical shortcuts back onto already-visited prefix nodes.
                    continue

                final_hop = {
                    "from": from_node,
                    "to": to_node,
                    "source_node": rec["source_node"],
                    "target_node": rec["target_node"],
                    "relation": rel,
                    "outgoing": outgoing,
                    "date": rec["date"],
                    "url": rec["url"],
                    "claim": rec["claim"],
                    "limit": rec["limit"],
                    "evidence_state": rec["evidence_state"],
                }
                full_chain = [*prefix_chain, final_hop]
                hop_num = len(full_chain)
                via_nodes = [step["to"] for step in prefix_chain]
                via_ids = ",".join(n["id"] for n in via_nodes)
                pkey = (to_node["id"], rel, hop_num, via_ids)
                if pkey in seen_proj:
                    continue
                seen_proj.add(pkey)

                via_names = " -> ".join(n["label"] for n in via_nodes)
                hop_note = f"Hop {hop_num} via {via_names} (not a direct link from {center['label']})"
                proof_text = f"{hop_note} | {rec['proof']}" if rec["proof"] else hop_note
                projected_edges.append(
                    {
                        "peer": to_node,
                        "source_node": rec["source_node"],
                        "target_node": rec["target_node"],
                        "relation": rel,
                        "date": rec["date"],
                        "url": rec["url"],
                        "outgoing": outgoing,
                        "is_direct": False,
                        "hop": hop_num,
                        "via": via_nodes,
                        "chain": full_chain,
                        "proof": proof_text,
                        "claim": rec["claim"],
                        "limit": rec["limit"],
                        "evidence_state": rec["evidence_state"],
                    }
                )

        center["degree"] = sum(1 for e in projected_edges if e["is_direct"])
        checked_at = str(resp.get("checked_at") or _utc_now())
        self._cache_nodes(list(nodes_by_id.values()), checked_at)
        self._cache_direct_edges(direct_cache_rows, checked_at)

        stats = inner.get("stats") if isinstance(inner.get("stats"), dict) else {}
        meta = {
            "checked_at": checked_at,
            "truncated": bool(stats.get("truncated")),
            "limitations": inner.get("limitations") or [],
            "released_panels": inner.get("released_panels") or [],
            "held_panels": inner.get("held_panels") or [],
            "depth_requested": int(resp.get("depth_requested") or 1),
            "depth_completed": int(resp.get("depth_completed") or 1),
        }
        return center, projected_edges, meta

    def neighbors(
        self,
        node_id: str,
        relation: str = "",
        offset: int = 0,
        contains: str = "",
        depth: int = 1,
    ) -> dict[str, Any]:
        nid = (node_id or "").strip()
        if not nid:
            raise ValueError("Select a record first.")
        clamped_depth = max(1, min(int(depth), 3))
        if clamped_depth > 1 and not self.api.has_api_key:
            raise LiveApiUpgradeRequired(
                UPGRADE_CALLOUT,
                status_code=402,
                code="api_key_required",
                max_default_depth=1,
            )

        prefix = nid.split(":", 1)[0].strip().lower() if ":" in nid else ""
        if prefix in GRAPHABLE_KINDS:
            resp = self.api.get_graph_multi_hop(nid, depth=clamped_depth, limit=150)
            _check_api_response(resp, max_default_depth=self.api.max_default_depth)
            center, all_edges, meta = self._project_neighborhood(nid, resp)
            dossier = None
            citations: list[dict[str, Any]] = []
            outer = resp.get("data")
            if isinstance(outer, dict) and isinstance(outer.get("citations"), list):
                citations = outer["citations"]
        else:
            ent = self.get_dossier(nid)
            center = ent["center"]
            all_edges = []
            dossier = ent.get("record")
            citations = ent.get("citations") or []
            meta = {
                "checked_at": ent["checked_at"],
                "truncated": False,
                "limitations": [
                    "Direct entity dossier from chatwithcongress.com/api/v1. Multi-hop graph neighborhoods are available for members, bills, PACs, lobbying clients, and committees."
                ],
                "released_panels": ent.get("released_panels") or [],
                "held_panels": ent.get("held_panels") or [],
                "depth_requested": clamped_depth,
                "depth_completed": 1,
            }

        needle = (contains or "").strip().lower()
        filtered = [
            e
            for e in all_edges
            if not needle
            or needle in (
                e["peer"]["label"]
                + " "
                + e["peer"]["id"]
                + " "
                + " ".join(v["label"] for v in (e.get("via") or []))
                + " "
                + (e.get("claim") or "")
            ).lower()
        ]
        groups: dict[str, int] = {}
        for e in filtered:
            groups[e["relation"]] = groups.get(e["relation"], 0) + 1
        visible = [e for e in filtered if not relation or e["relation"] == relation]
        page = visible[offset : offset + PAGE]
        return {
            "identifiers": [],
            "center": {
                "id": center["id"],
                "kind": center["kind"],
                "label": center["label"],
                "degree": len(all_edges),
                "source_url": center.get("source_url"),
            },
            "groups": groups,
            "edges": page,
            "total": len(visible),
            "offset": offset,
            "depth": meta["depth_completed"],
            "depth_requested": meta["depth_requested"],
            "max_default_depth": self.api.max_default_depth,
            "mode": "live_public_api",
            "truncated": meta["truncated"],
            "limitations": meta["limitations"],
            "citations": citations,
            "dossier": dossier,
            "apiTier": self.api.tier_info(),
        }

    def get_dossier(self, node_id: str) -> dict[str, Any]:
        nid = (node_id or "").strip()
        if not nid:
            raise ValueError("Entity ID is required.")
        resp = self.api.get_entity(nid)
        _check_api_response(resp, max_default_depth=self.api.max_default_depth)
        outer = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        inner = _unwrap(outer)
        eid = str(inner.get("entity_id") or nid)
        kind = _normalize_kind(inner.get("kind"), eid)
        label = str(inner.get("label") or eid).strip()
        citations = outer.get("citations") if isinstance(outer.get("citations"), list) else []
        primary_url = None
        for cite in citations:
            if isinstance(cite, dict):
                primary_url = _safe_https_url(cite.get("url"))
                if primary_url:
                    break
        node = {
            "id": eid,
            "kind": kind,
            "label": label,
            "degree": 0,
            "source_url": primary_url,
            "metadata": inner.get("record") if isinstance(inner.get("record"), dict) else {},
        }
        checked_at = str(resp.get("checked_at") or _utc_now())
        self._cache_nodes([node], checked_at)
        return {
            "center": node,
            "record": inner.get("record"),
            "released_panels": inner.get("released_panels") or [],
            "held_panels": inner.get("held_panels") or [],
            "citations": citations,
            "checked_at": checked_at,
            "mode": "live_public_api",
        }

    def get_node(self, node_id: str) -> dict[str, Any]:
        """Resolve and verify a canonical node ID against live API (falling back to session cache)."""
        nid = (node_id or "").strip()
        if not nid:
            raise ValueError("Select a valid public record.")
        try:
            dossier = self.get_dossier(nid)
            c = dossier["center"]
            return {
                "id": c["id"],
                "kind": c["kind"],
                "label": c["label"],
                "degree": c.get("degree") or 0,
                "source_url": c.get("source_url"),
            }
        except (LiveApiUnavailable, ValueError):
            cached = self.get_cached_node(nid)
            if cached is not None:
                return {
                    "id": cached["id"],
                    "kind": cached["kind"],
                    "label": cached["label"],
                    "degree": cached.get("degree") or 0,
                    "source_url": cached.get("source_url"),
                }
            raise

    def verify_edge(self, root_id: str, peer_id: str, relation: str) -> dict[str, Any]:
        """Verify a STRICTLY DIRECT 1-hop edge between exact endpoints (never collapses multi-hop paths)."""
        if not root_id or not peer_id or root_id == peer_id:
            raise ValueError("Choose two distinct records for a direct connection.")
        cached = self.get_cached_direct_edge(root_id, peer_id, relation)
        if cached is not None and _safe_https_url(cached.get("url")):
            src_id = (cached.get("source_node") or {}).get("id")
            dst_id = (cached.get("target_node") or {}).get("id")
            if {src_id, dst_id} == {root_id, peer_id}:
                return cached

        for seed_id in (root_id, peer_id):
            prefix = seed_id.split(":", 1)[0].strip().lower() if ":" in seed_id else ""
            if prefix not in GRAPHABLE_KINDS:
                continue
            resp = self.api.get_graph_neighborhood(seed_id, depth=1, limit=150)
            _check_api_response(resp, max_default_depth=self.api.max_default_depth)
            self._project_neighborhood(seed_id, resp)
            verified = self.get_cached_direct_edge(root_id, peer_id, relation)
            if verified is not None and _safe_https_url(verified.get("url")):
                src_id = (verified.get("source_node") or {}).get("id")
                dst_id = (verified.get("target_node") or {}).get("id")
                if {src_id, dst_id} == {root_id, peer_id}:
                    return verified

        raise ValueError(
            "No direct connection exists between these two records. "
            "Pin each direct hop separately or save the multi-hop path instead."
        )

    def verify_path_chain(self, raw_steps: Any) -> dict[str, Any]:
        """Verify an ordered multi-hop chain of 2..3 contiguous direct edges, preserving all intermediates."""
        if not isinstance(raw_steps, list) or not (2 <= len(raw_steps) <= 3):
            raise ValueError("A saved multi-hop path must contain 2 or 3 direct hops.")
        verified_steps: list[dict[str, Any]] = []
        visited_nodes: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for idx, step in enumerate(raw_steps):
            if not isinstance(step, dict):
                raise ValueError("Invalid path step.")
            from_id = _field(step, "from")
            to_id = _field(step, "to")
            rel = _field(step, "relation")
            if not from_id or not to_id or not rel or from_id == to_id:
                raise ValueError("Each path step must specify distinct from/to records and a relation.")
            if idx == 0:
                from_node = self.get_node(from_id)
                visited_nodes.append(from_node)
                seen_ids.add(from_id)
            else:
                if from_id != visited_nodes[-1]["id"]:
                    raise ValueError("Path hops must connect contiguously through each intermediate record.")
                from_node = visited_nodes[-1]
            if to_id in seen_ids:
                raise ValueError("Path hops must not loop back to an earlier record.")

            direct = self.verify_edge(from_id, to_id, rel)
            to_node = dict(direct["peer"])
            visited_nodes.append(to_node)
            seen_ids.add(to_id)
            verified_steps.append(
                {
                    "from": _slim_node(from_node),
                    "to": _slim_node(to_node),
                    "source_node": direct["source_node"],
                    "target_node": direct["target_node"],
                    "relation": direct["relation"],
                    "outgoing": bool(direct["outgoing"]),
                    "date": direct["date"],
                    "url": direct["url"],
                    "claim": direct.get("claim") or "",
                    "limit": direct.get("limit") or "",
                    "evidence_state": direct.get("evidence_state") or "verified",
                }
            )

        return {
            "start": _slim_node(visited_nodes[0]),
            "end": _slim_node(visited_nodes[-1]),
            "intermediates": [_slim_node(n) for n in visited_nodes[1:-1]],
            "steps": verified_steps,
        }

    def path(self, start: str, target: str) -> dict[str, Any]:
        if start == target:
            raise ValueError("Choose two different records.")
        left_resp = self.api.get_graph_neighborhood(start, depth=1, limit=150)
        _check_api_response(left_resp, max_default_depth=self.api.max_default_depth)
        start_node, left_edges, _ = self._project_neighborhood(start, left_resp)

        right_resp = self.api.get_graph_neighborhood(target, depth=1, limit=150)
        _check_api_response(right_resp, max_default_depth=self.api.max_default_depth)
        end_node, right_edges, _ = self._project_neighborhood(target, right_resp)

        left_by_peer = {e["peer"]["id"]: e for e in left_edges if e.get("is_direct")}
        right_by_peer = {e["peer"]["id"]: e for e in right_edges if e.get("is_direct")}

        steps: list[dict[str, Any]] = []
        if target in left_by_peer:
            steps = [left_by_peer[target]]
        else:
            overlap = sorted(set(left_by_peer) & set(right_by_peer))
            if overlap:
                mid = overlap[0]
                step1 = left_by_peer[mid]
                rev = right_by_peer[mid]
                step2 = {
                    **rev,
                    "peer": _slim_node(end_node),
                    "outgoing": not rev["outgoing"],
                }
                steps = [step1, step2]
            elif self.api.has_api_key:
                # 3-hop bounded expansion when an API key is configured
                candidates = [
                    mid_id
                    for mid_id, e in left_by_peer.items()
                    if e["peer"]["kind"] in GRAPHABLE_KINDS
                ][:6]
                for mid_id in candidates:
                    sub_resp = self.api.get_graph_neighborhood(mid_id, depth=1, limit=60)
                    if sub_resp["status"] != "ok":
                        continue
                    _, sub_edges, _ = self._project_neighborhood(mid_id, sub_resp)
                    sub_by_peer = {e["peer"]["id"]: e for e in sub_edges if e.get("is_direct")}
                    bridge = sorted(set(sub_by_peer) & set(right_by_peer))
                    if bridge:
                        hop2_id = bridge[0]
                        rev = right_by_peer[hop2_id]
                        step3 = {
                            **rev,
                            "peer": _slim_node(end_node),
                            "outgoing": not rev["outgoing"],
                        }
                        steps = [left_by_peer[mid_id], sub_by_peer[hop2_id], step3]
                        break

        return {
            "start": start_node,
            "end": end_node,
            "steps": steps,
            "mode": "live_public_api",
            "max_hops_checked": 3 if self.api.has_api_key else 2,
            "upgrade_hint": None if (steps or self.api.has_api_key) else UPGRADE_CALLOUT,
        }

    def respond(self, body: dict[str, Any]) -> dict[str, Any]:
        offset = body.get("offset", 0)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Invalid page.")
        action = _field(body, "action")
        if action == "info":
            return self.info()
        if action == "search":
            return self.search(_field(body, "query"), _field(body, "kind"), offset)
        if action == "neighbors":
            raw_depth = body.get("depth", 1)
            if type(raw_depth) is not int or not 1 <= raw_depth <= 3:
                raise ValueError("Graph depth must be an integer between 1 and 3.")
            return self.neighbors(
                _field(body, "id"),
                _field(body, "relation"),
                offset,
                _field(body, "contains"),
                depth=raw_depth,
            )
        if action == "path":
            return self.path(_field(body, "id"), _field(body, "target"))
        if action == "dossier":
            return self.get_dossier(_field(body, "id"))
        raise ValueError("Select a record or search by name.")


def _pair_key(a: str, b: str) -> str:
    return hashlib.sha256(json.dumps(sorted([a, b])).encode("utf-8")).hexdigest()


class LiveCompanyReviews:
    """Local reversible comparison ledger backed by live public API records (zero SQLite dump required)."""

    def __init__(self, folder: Path, explorer_adapter: LiveExplorerAdapter) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db_path = self.folder / LIVE_REVIEWS_DB
        self.explorer = explorer_adapter

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS item(
                id TEXT PRIMARY KEY,
                a TEXT NOT NULL,
                b TEXT NOT NULL,
                lhs TEXT NOT NULL,
                rhs TEXT NOT NULL,
                evidence TEXT,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected')),
                version INTEGER NOT NULL DEFAULT 0,
                CHECK(a <> b)
            );
            CREATE INDEX IF NOT EXISTS live_left_record ON item(a);
            CREATE INDEX IF NOT EXISTS live_right_record ON item(b);
            CREATE TABLE IF NOT EXISTS event(
                item TEXT NOT NULL,
                version INTEGER NOT NULL,
                status TEXT NOT NULL,
                note TEXT NOT NULL,
                stamp TEXT NOT NULL,
                PRIMARY KEY(item, version)
            );
            """
        )
        return db

    def _side(self, db: sqlite3.Connection, key: str, record_id: str, printed: str) -> dict[str, Any]:
        try:
            side = self.explorer.neighbors(record_id, depth=1)
        except (LiveApiUnavailable, ValueError):
            cached = self.explorer.get_cached_node(record_id) or {
                "id": record_id,
                "kind": _normalize_kind("", record_id),
                "label": printed,
                "degree": 0,
            }
            side = {
                "identifiers": [],
                "center": cached,
                "groups": {},
                "edges": [],
                "total": 0,
                "offset": 0,
                "mode": "live_public_api",
            }
        side["other"] = dict(
            db.execute(
                """
                SELECT status, count(*) FROM item
                WHERE (a=? OR b=?) AND id<>? GROUP BY status
                """,
                (record_id, record_id, key),
            )
        )
        return side

    def _case(self, db: sqlite3.Connection, key: str) -> dict[str, Any]:
        row = db.execute("SELECT * FROM item WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("This comparison is unavailable.")
        history = db.execute(
            "SELECT version, status, note, stamp FROM event WHERE item=? ORDER BY version DESC",
            (key,),
        )
        return {
            "id": key,
            "status": row["status"],
            "version": row["version"],
            "left": self._side(db, key, row["a"], row["lhs"]),
            "right": self._side(db, key, row["b"], row["rhs"]),
            "evidence": json.loads(row["evidence"]) if row["evidence"] else None,
            "history": [dict(r) for r in history],
            "snapshot": LIVE_SNAPSHOT_ID,
            "checked": _utc_now(),
            "mode": "live_public_api",
        }

    def respond(self, body: dict[str, Any]) -> dict[str, Any]:
        action = _field(body, "action")
        key = _field(body, "id")
        if action == "lookup":
            query = _field(body, "query")
            kind = _field(body, "kind")
            offset = body.get("offset", 0)
            if type(offset) is not int or not 0 <= offset <= 1_000_000:
                raise ValueError("Invalid page.")
            return self.explorer.search(query, kind, offset)
        if action == "dossier":
            return self.explorer.get_dossier(key)

        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE" if action in ("add", "decide") else "BEGIN")
            if action == "list":
                status = _field(body, "status") or "pending"
                offset = body.get("offset", 0)
                if status not in STATES or type(offset) is not int or not 0 <= offset <= 1_000_000:
                    raise ValueError("Invalid queue selection")
                record = _field(body, "record")
                q = _field(body, "query").lower()
                where = """ FROM item WHERE (?='' OR a=? OR b=?)
                    AND instr(lower(lhs||' '||rhs||' '||a||' '||b||' '||coalesce(json_extract(evidence,'$.firm'),'')),?)>0"""
                args = (record, record, record, q)
                counts = dict(db.execute("SELECT status,count(*)" + where + " GROUP BY status", args))
                items = db.execute(
                    """SELECT id,a,b,lhs,rhs,status,version,json_extract(evidence,'$.firm') firm"""
                    + where
                    + " AND status=? ORDER BY lhs COLLATE NOCASE,rhs,firm,a,b LIMIT 20 OFFSET ?",
                    (*args, status, offset),
                )
                return {
                    "mode": "live_public_api",
                    "apiTier": self.explorer.api.tier_info(),
                    "counts": {s: counts.get(s, 0) for s in STATES},
                    "items": [dict(i) for i in items],
                }
            if action == "related":
                rows = db.execute(
                    """SELECT id, CASE WHEN a=? THEN rhs ELSE lhs END AS label,
                    CASE WHEN a=? THEN b ELSE a END AS peer FROM item
                    WHERE (a=? OR b=?) AND status='approved' ORDER BY label, id""",
                    (key,) * 4,
                )
                return {"matches": [dict(r) for r in rows], "mode": "live_public_api"}
            if action in ("case", "add", "decide"):
                if action == "add":
                    a, b = _field(body, "a"), _field(body, "b")
                    if not a or not b or a == b:
                        raise ValueError("Select two different public records to compare.")
                    left_node = self.explorer.get_node(a)
                    right_node = self.explorer.get_node(b)
                    key = _pair_key(a, b)
                    db.execute(
                        """INSERT INTO item(id, a, b, lhs, rhs) VALUES(?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO NOTHING""",
                        (key, a, b, left_node["label"], right_node["label"]),
                    )
                elif action == "decide":
                    if _field(body, "snapshot") not in ("", LIVE_SNAPSHOT_ID):
                        raise StaleDecision("The evidence changed. Reload before deciding.")
                    status = _field(body, "status")
                    note = _field(body, "note", 1500)
                    version = body.get("version")
                    if status not in STATES or type(version) is not int or not 0 <= version < 1_000_000:
                        raise ValueError("Invalid decision.")
                    change = db.execute(
                        """UPDATE item SET status=?, version=version+1 WHERE id=? AND version=?
                           AND ((status='pending' AND ?<>'pending') OR (status<>'pending' AND ?='pending'))""",
                        (status, key, version, status, status),
                    )
                    if change.rowcount != 1:
                        raise StaleDecision("This match changed. Reload it to see the latest decision.")
                    db.execute(
                        "INSERT INTO event VALUES(?, ?, ?, ?, ?)",
                        (key, version + 1, status, note, _utc_now()),
                    )
                result = self._case(db, key)
                db.commit()
                return result
        raise ValueError("Unknown review action.")
