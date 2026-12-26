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
    canonical_edge_id,
    canonicalize_entity_id as _canonicalize_entity_id,
    has_complete_four_part_evidence,
    is_valid_evidence_url,
    reconcile_raw_edges,
)

LIVE_SNAPSHOT_ID = "live-api-v1"
LIVE_REVIEWS_DB = "live-company-reviews.sqlite"
LIVE_CACHE_DB = "live-cache.sqlite"
PAGE = 8

GRAPHABLE_KINDS = frozenset({"member", "bill", "pac", "lobbying", "committee", "ein"})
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
    "lei": "all",
    "ein": "all",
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
    "irs990_ein": "ein",
    "irs990_person_mention": "person",
    "irs990_party_mention": "party",
    "party": "party",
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
    "GRANTED_TO": "grant",
    "RELATED_ORG": "related_org",
    "OFFICER_OF": "officer",
    "SCHEDULE_L_TXN": "schedule_l",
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


class LiveApiInvalidPayload(LiveApiUnavailable):
    """Raised when the live public API returns a missing or mismatched entity/graph identity."""


class LiveEdgeNotConfirmedError(ValueError):
    """Raised when a fresh online neighborhood response does not confirm the requested direct edge."""

    def __init__(
        self,
        message: str,
        *,
        fresh_candidates: list[dict[str, Any]] | None = None,
        truncated: bool = False,
        explicit_contradictions: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.fresh_candidates = list(fresh_candidates or [])
        self.truncated = bool(truncated)
        self.explicit_contradictions = list(explicit_contradictions or [])


class LiveEdgeAmbiguousError(ValueError):
    """Raised when multiple fresh direct edges match a pin request, while still carrying fresh refresh context."""

    def __init__(
        self,
        message: str,
        *,
        fresh_candidates: list[dict[str, Any]] | None = None,
        truncated: bool = False,
        explicit_contradictions: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.fresh_candidates = list(fresh_candidates or [])
        self.truncated = bool(truncated)
        self.explicit_contradictions = list(explicit_contradictions or [])


def _has_complete_four_part_evidence(claim: Any, date_val: Any, url: Any, limit_val: Any) -> bool:
    """Enforce the shared 4-part minimum evidence standard across Ask, Explore, and CaseFiles."""
    return has_complete_four_part_evidence(claim, date_val, url, limit_val)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _unwrap(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    inner = payload.get("data")
    return inner if isinstance(inner, dict) else payload


def _safe_https_url(url: Any) -> str | None:
    if not is_valid_evidence_url(url):
        return None
    return str(url).strip()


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
    if status == "invalid_payload":
        raise LiveApiInvalidPayload(
            str(resp.get("error") or "Upstream live public API returned a malformed or null payload.")
        )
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


def _build_canonical_edge_receipt(e: dict[str, Any]) -> dict[str, Any] | None:
    """Single source of truth for canonical edge_id, proof string, and evidence_state across Explore, Ask, and overflow."""
    src = _canonicalize_entity_id(e.get("source"))
    dst = _canonicalize_entity_id(e.get("target"))
    if not src or not dst or src == dst:
        return None
    rel = _normalize_relation(e.get("type"))
    safe_url = _safe_https_url(e.get("source_url"))
    if not safe_url:
        return None
    raw_eid_val = e.get("edge_id") if isinstance(e.get("edge_id"), str) else e.get("id")
    raw_eid = raw_eid_val.strip() if isinstance(raw_eid_val, str) else ""
    what = str(e.get("connection_what") or "").strip() if isinstance(e.get("connection_what"), str) else ""
    when = str(e.get("connection_when") or "").strip() if isinstance(e.get("connection_when"), str) else ""
    scope = str(e.get("conclusion_scope") or "").strip() if isinstance(e.get("conclusion_scope"), str) else ""
    attrs = e.get("attributes") if isinstance(e.get("attributes"), dict) else {}
    edge_id, edge_id_generated = canonical_edge_id(
        {
            **e,
            "source": src,
            "target": dst,
            "type": e.get("type") or rel,
            "connection_what": what,
            "connection_when": when,
            "source_url": safe_url,
            "conclusion_scope": scope,
            "attributes": attrs,
        }
    )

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

    raw_state = str(e.get("state") or "").strip().lower()
    is_disputed = bool(e.get("disputed"))
    upstream_conflict = bool(e.get("conflict") or e.get("needs_review") or is_disputed)
    if raw_state in ("excluded", "rejected", "disproved"):
        ev_state = "excluded"
    elif raw_state == "unconfirmed" or upstream_conflict:
        ev_state = "unconfirmed"
    elif raw_state == "verified":
        if _has_complete_four_part_evidence(what, when, safe_url, scope):
            ev_state = "verified"
        else:
            ev_state = "possible"
    else:
        ev_state = "possible"

    return {
        "source": src,
        "target": dst,
        "relation": rel,
        "raw_eid": raw_eid,
        "edge_id": edge_id,
        "edge_id_generated": edge_id_generated,
        "url": safe_url,
        "claim": what,
        "date": when,
        "limit": scope,
        "attributes": attrs,
        "proof": base_proof,
        "evidence_state": ev_state,
        "is_disputed": is_disputed,
        "upstream_conflict": upstream_conflict,
    }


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
        if getattr(self, "api", None) is not None:
            self.api._conflict_lookup = self._get_conflict_info  # type: ignore[attr-defined]
            self.api._conflict_recorder = self._record_conflict  # type: ignore[attr-defined]
            self.api._sync_observed_edges = self._sync_observed_raw_edges  # type: ignore[attr-defined]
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
                CREATE TABLE IF NOT EXISTS live_edge_v2(
                    root TEXT NOT NULL,
                    peer TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    outgoing INTEGER NOT NULL,
                    edge_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    PRIMARY KEY(root, peer, relation, outgoing, edge_id)
                );
                CREATE TABLE IF NOT EXISTS live_edge_origin(
                    root TEXT NOT NULL,
                    peer TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    outgoing INTEGER NOT NULL,
                    edge_id TEXT NOT NULL,
                    PRIMARY KEY(root, peer, relation, outgoing, edge_id)
                );
                CREATE TABLE IF NOT EXISTS live_conflict(
                    conflict_key TEXT PRIMARY KEY,
                    edge_id TEXT,
                    root TEXT NOT NULL,
                    peer TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    resolved_state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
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
                        _canonicalize_entity_id(n["id"]),
                        _normalize_kind(n.get("kind"), _canonicalize_entity_id(n["id"])),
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

    def _conflict_keys(self, root_id: str, peer_id: str, relation: str, edge_id: str = "") -> tuple[str, str]:
        a, b = sorted((_canonicalize_entity_id(root_id), _canonicalize_entity_id(peer_id)))
        eid = (edge_id or "").strip()
        return (f"eid:{eid}" if eid else "", f"pair:{a}|{b}|{relation}")

    def _record_conflict(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        edge_id: str,
        resolved_state: str,
        reason: str,
    ) -> None:
        c_root = _canonicalize_entity_id(root_id)
        c_peer = _canonicalize_entity_id(peer_id)
        if not c_root or not c_peer or not relation:
            return
        eid = (edge_id or "").strip()
        eid_key, pair_key = self._conflict_keys(c_root, c_peer, relation, eid)
        ckey = eid_key or pair_key
        now_ts = _utc_now()
        upsert_sql = """
            INSERT INTO live_conflict(conflict_key, edge_id, root, peer, relation, resolved_state, reason, recorded_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(conflict_key) DO UPDATE SET
                resolved_state=CASE
                    WHEN live_conflict.resolved_state='excluded' OR excluded.resolved_state='excluded' THEN 'excluded'
                    ELSE excluded.resolved_state
                END,
                reason=CASE
                    WHEN live_conflict.resolved_state='excluded' AND excluded.resolved_state<>'excluded' THEN live_conflict.reason
                    ELSE excluded.reason
                END,
                recorded_at=excluded.recorded_at
        """
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.execute(upsert_sql, (ckey, eid, c_root, c_peer, relation, resolved_state, reason, now_ts))
            # When recording a pair-level conflict/exclusion (no explicit edge_id), preserve per-transaction
            # locks for EVERY affected edge_id currently recorded in live_edge_v2 or live_edge_origin so a
            # later replacement transaction clearing the pair lock can NEVER restore an obsolete pin!
            if not eid:
                affected_rows = db.execute(
                    """
                    SELECT DISTINCT root, peer, outgoing, edge_id FROM live_edge_v2
                    WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?
                    UNION
                    SELECT DISTINCT root, peer, outgoing, edge_id FROM live_edge_origin
                    WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?
                    """,
                    (c_root, c_peer, c_peer, c_root, relation, c_root, c_peer, c_peer, c_root, relation),
                ).fetchall()
                for af_r, af_p, af_out, af_eid in affected_rows:
                    if not af_eid:
                        continue
                    af_src, af_dst = (af_r, af_p) if af_out else (af_p, af_r)
                    af_eid_key, _ = self._conflict_keys(af_src, af_dst, relation, af_eid)
                    if af_eid_key:
                        db.execute(
                            upsert_sql,
                            (af_eid_key, af_eid, af_src, af_dst, relation, resolved_state, reason, now_ts),
                        )
            db.commit()
        self.evict_cached_edge(c_root, c_peer, relation, edge_id=eid or None)

    def _clear_conflict(self, root_id: str, peer_id: str, relation: str, edge_id: str) -> None:
        """Clear an edge-specific conflict lock ONLY (never blindly clear a shared pair-level lock)."""
        eid_key, _ = self._conflict_keys(root_id, peer_id, relation, edge_id)
        if not eid_key:
            return
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.execute("DELETE FROM live_conflict WHERE conflict_key=?", (eid_key,))
            db.commit()

    def _clear_pair_conflict(self, root_id: str, peer_id: str, relation: str) -> None:
        """Clear a shared pair+relation conflict lock ONLY after every transaction between the pair is agreed."""
        _, pair_key = self._conflict_keys(root_id, peer_id, relation, "")
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.execute("DELETE FROM live_conflict WHERE conflict_key=?", (pair_key,))
            db.commit()

    def _get_conflict_info(self, root_id: str, peer_id: str, relation: str, edge_id: str = "") -> tuple[str, str] | None:
        eid_key, pair_key = self._conflict_keys(root_id, peer_id, relation, edge_id)
        keys = [k for k in (eid_key, pair_key) if k]
        if not keys:
            return None
        placeholders = ",".join("?" for _ in keys)
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            row = db.execute(
                f"""
                SELECT resolved_state, reason FROM live_conflict
                WHERE conflict_key IN ({placeholders})
                ORDER BY CASE WHEN resolved_state='excluded' THEN 0 ELSE 1 END,
                         CASE WHEN conflict_key=? THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (*keys, eid_key),
            ).fetchone()
            return (row[0], row[1]) if row is not None else None

    def _detect_and_lock_direction_reversals(self, raw_edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Detect explicit-ID direction reversals against cached directions BEFORE URL filtering.

        If a raw upstream edge carries an explicit `edge_id` whose `(source, target)` reversed or
        changed relative to a cached direct row in `live_edge_v2`/`live_edge`, immediately evict
        the stale cache row and lock `live_conflict` even when `source_url` is missing or empty!
        """
        reversals: list[dict[str, Any]] = []
        if not raw_edges:
            return reversals
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            for e in raw_edges:
                if not isinstance(e, dict):
                    continue
                raw_eid = e.get("edge_id") if isinstance(e.get("edge_id"), str) else e.get("id")
                eid = raw_eid.strip() if isinstance(raw_eid, str) else ""
                if not eid:
                    continue
                src = _canonicalize_entity_id(e.get("source"))
                dst = _canonicalize_entity_id(e.get("target"))
                rel = _normalize_relation(e.get("type"))
                if not src or not dst or src == dst or not rel:
                    continue
                rows = db.execute(
                    """
                    SELECT root, peer, relation, outgoing FROM live_edge_v2 WHERE edge_id=?
                    UNION
                    SELECT root, peer, relation, outgoing FROM live_edge_origin WHERE edge_id=?
                    """,
                    (eid, eid),
                ).fetchall()
                direction_mismatch = False
                for c_root, c_peer, c_rel, c_out in rows:
                    c_src, c_dst = (c_root, c_peer) if c_out else (c_peer, c_root)
                    if (c_src, c_dst, c_rel) != (src, dst, rel):
                        direction_mismatch = True
                        break
                if direction_mismatch:
                    st = str(e.get("state") or "").strip().lower()
                    res_st = "excluded" if st in ("excluded", "rejected", "disproved") else "unconfirmed"
                    reason = (
                        "Transaction direction reversed (source and target swapped) for this transaction ID "
                        "in the latest live public-record response; human review required."
                    )
                    reversals.append(
                        {
                            "source": src,
                            "target": dst,
                            "relation": rel,
                            "edge_id": eid,
                            "resolved_state": res_st,
                            "reason": reason,
                            "reversed": True,
                        }
                    )
        for rev in reversals:
            self._record_conflict(
                rev["source"],
                rev["target"],
                rev["relation"],
                rev["edge_id"],
                rev["resolved_state"],
                rev["reason"],
            )
        return reversals

    def assess_saved_pin_integrity(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        edge_id: str,
        saved_edge: dict[str, Any] | None = None,
    ) -> tuple[str, str] | None:
        """Single source of truth for whether a saved live pin is conflicted, excluded, or obsolete vs latest verified cache."""
        c_root = _canonicalize_entity_id(root_id)
        c_peer = _canonicalize_entity_id(peer_id)
        rel = str(relation or "").strip()
        eid = str(edge_id or "").strip()
        if not c_root or not c_peer or not rel:
            return None
        # 1. Active conflict/exclusion lock ALWAYS takes precedence (strongest state).
        cinfo = self._get_conflict_info(c_root, c_peer, rel, eid)
        if cinfo is not None:
            return cinfo
        # 2. Compare against the latest cached row in live_edge_v2 (using `edge_id_generated`
        #    authoritatively when present so upstream IDs starting with 'edge:' are NEVER skipped!).
        is_generated = (
            saved_edge.get("edge_id_generated") is True
            if isinstance(saved_edge, dict) and "edge_id_generated" in saved_edge
            else eid.startswith("edge:")
        )
        if eid and isinstance(saved_edge, dict):
            with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
                row = db.execute(
                    "SELECT root, peer, relation, outgoing, payload FROM live_edge_v2 WHERE edge_id=? ORDER BY outgoing DESC LIMIT 1",
                    (eid,),
                ).fetchone()
            if row is not None:
                c_r, c_p, c_rel, c_out, raw_pl = row
                cached_src, cached_dst = (c_r, c_p) if c_out else (c_p, c_r)
                try:
                    cobj = json.loads(raw_pl)
                except Exception:
                    cobj = {}
                saved_st = str(saved_edge.get("evidence_state") or "").strip().lower()
                cached_st = str(cobj.get("evidence_state") or "").strip().lower()
                if saved_st == "verified" and cached_st != "verified":
                    return (
                        "excluded" if cached_st in ("excluded", "rejected", "disproved") else "unconfirmed",
                        f"Saved verified connection was downgraded to '{cached_st or 'possible'}' in the latest public record; refresh before citing as support.",
                    )
                if not is_generated:
                    if (cached_src, cached_dst, c_rel) != (c_root, c_peer, rel):
                        return (
                            "unconfirmed",
                            "Saved pin direction or relation no longer matches the latest verified public record for this transaction ID; refresh before citing as support.",
                        )
                    if (
                        saved_edge.get("claim") != cobj.get("claim")
                        or saved_edge.get("date") != cobj.get("date")
                        or saved_edge.get("url") != cobj.get("url")
                        or saved_edge.get("limit") != cobj.get("limit")
                        or (saved_edge.get("proof") or None) != (cobj.get("proof") or None)
                        or (saved_edge.get("attributes") or {}) != (cobj.get("attributes") or {})
                    ):
                        return (
                            "unconfirmed",
                            "Saved pin receipt differs from the latest verified public record for this transaction ID (amount, date, source, claim, or limits changed); refresh before citing as support.",
                        )
        return None

    def _validate_response_center(self, expected_id: str, resp: dict[str, Any]) -> None:
        """Validate upstream neighborhood center identity BEFORE persisting any conflicts or cache updates."""
        expected = _canonicalize_entity_id(expected_id)
        inner = _unwrap(resp.get("data"))
        center_raw = inner.get("center") if isinstance(inner, dict) and isinstance(inner.get("center"), dict) else None
        raw_center_id = _canonicalize_entity_id(center_raw.get("id")) if isinstance(center_raw, dict) else ""
        if not raw_center_id or (expected and raw_center_id != expected):
            raise LiveApiInvalidPayload(
                f"Upstream graph neighborhood center {center_raw!r} was missing or did not match requested {expected!r}."
            )

    def _sync_observed_raw_edges(
        self,
        raw_edges: list[dict[str, Any]],
        *,
        queried_root: str | None = None,
        is_truncated: bool = True,
    ) -> None:
        """Unified integrity sync for raw upstream edges observed across Explore expansions, Ask, per-endpoint refreshes, and overflow.

        Uses `_build_canonical_edge_receipt` (identical proof/edge_id/state rules as direct projection) so:
        - Direction reversals, exclusions, conflicts, upstream indirectness, and missing URLs lock `live_conflict`.
        - Verified -> possible/candidate downgrades (for BOTH explicit-ID and ID-less generated-ID records)
          and receipt updates ($100 -> $200) update `live_edge_v2` in place so stale saved pins are caught immediately.
        - Unchanged verified evidence has byte-identical `proof` and produces zero false drift.
        - Complete non-truncated responses with `queried_root` prune confirmed removals (protecting passive mirror rows)
          and lock removed IDs in `live_conflict`, even when `raw_edges` is empty.
        """
        valid_raw = [e for e in (raw_edges or []) if isinstance(e, dict)]
        canon_root = _canonicalize_entity_id(queried_root) if queried_root else ""
        if not valid_raw and not (canon_root and not is_truncated):
            return
        if valid_raw:
            self._detect_and_lock_direction_reversals(valid_raw)
        reconciled = reconcile_raw_edges(valid_raw) if valid_raw else []
        excl_set = frozenset({"excluded", "rejected", "disproved"})
        fresh_root_keys: set[tuple[str, str, int, str]] = set()

        for rec in reconciled:
            src = _canonicalize_entity_id(rec.get("source"))
            dst = _canonicalize_entity_id(rec.get("target"))
            if not src or not dst or src == dst:
                continue
            rel = _normalize_relation(rec.get("type"))
            raw_eid = rec.get("edge_id") if isinstance(rec.get("edge_id"), str) else rec.get("id")
            eid = raw_eid.strip() if isinstance(raw_eid, str) else ""
            st = str(rec.get("state") or "").strip().lower()
            is_excl = st in excl_set
            rec_uhop = rec.get("_upstream_hop") if "_upstream_hop" in rec else rec.get("hop")
            is_ind = (
                rec.get("is_direct") is False
                or bool(rec.get("directness_contradicted"))
                or (type(rec_uhop) is int and rec_uhop >= 2 and not rec.get("_client_expansion_hop"))
            )
            if is_excl:
                self._record_conflict(
                    src,
                    dst,
                    rel,
                    eid,
                    "excluded",
                    str(rec.get("review_reason") or "Transaction marked excluded/rejected/disproved by upstream record."),
                )
                continue
            if st == "unconfirmed" or rec.get("conflict") or rec.get("needs_review") or rec.get("disputed") or is_ind:
                self._record_conflict(
                    src,
                    dst,
                    rel,
                    eid,
                    "unconfirmed",
                    str(
                        rec.get("review_reason")
                        or "Conflicting, indirect, or unconfirmed evidence returned by upstream record; human review required."
                    ),
                )
                continue
            receipt = _build_canonical_edge_receipt(rec)
            if receipt is None:
                if eid:
                    self._record_conflict(
                        src,
                        dst,
                        rel,
                        eid,
                        "unconfirmed",
                        "Transaction is missing a valid HTTPS primary source URL; cannot remain verified.",
                    )
                continue
            eff_eid = receipt["edge_id"]
            new_st = receipt["evidence_state"]
            if canon_root and new_st not in ("excluded", "unconfirmed"):
                origin_tuple: tuple[str, str, str, int, str] | None = None
                if src == canon_root:
                    fresh_root_keys.add((dst, rel, 1, eff_eid))
                    origin_tuple = (canon_root, dst, rel, 1, eff_eid)
                elif dst == canon_root:
                    fresh_root_keys.add((src, rel, 0, eff_eid))
                    origin_tuple = (canon_root, src, rel, 0, eff_eid)
                if origin_tuple is not None and not rec.get("_client_expansion_hop"):
                    with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
                        db.execute(
                            "INSERT OR IGNORE INTO live_edge_origin(root, peer, relation, outgoing, edge_id) VALUES(?, ?, ?, ?, ?)",
                            origin_tuple,
                        )
                        db.commit()

            with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
                row = db.execute(
                    "SELECT root, peer, relation, outgoing, payload FROM live_edge_v2 WHERE edge_id=? ORDER BY outgoing DESC LIMIT 1",
                    (eff_eid,),
                ).fetchone()
            if row is None:
                continue
            c_r, c_p, c_rel, c_out, raw_pl = row
            c_src, c_dst = (c_r, c_p) if c_out else (c_p, c_r)
            try:
                cobj = json.loads(raw_pl)
            except Exception:
                cobj = {}
            cached_st = str(cobj.get("evidence_state") or "").strip().lower()
            if (c_src, c_dst, c_rel) != (src, dst, rel):
                self._record_conflict(
                    src,
                    dst,
                    rel,
                    eff_eid,
                    "unconfirmed",
                    "Transaction direction or relation changed for this transaction ID; human review required.",
                )
                continue
            # Update the COMPLETE canonical receipt AND evidence_state in live_edge_v2 whenever
            # either the evidence state (verified <-> possible) OR any receipt field changed!
            # Never silently upgrade to verified if an active live_conflict lock exists.
            if new_st in ("verified", "possible"):
                receipt_differs = (
                    cached_st != new_st
                    or cobj.get("claim") != receipt["claim"]
                    or cobj.get("date") != receipt["date"]
                    or cobj.get("url") != receipt["url"]
                    or cobj.get("limit") != receipt["limit"]
                    or (cobj.get("proof") or None) != (receipt["proof"] or None)
                    or (cobj.get("attributes") or {}) != receipt["attributes"]
                )
                if receipt_differs:
                    now_ts = _utc_now()
                    with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
                        if new_st == "verified" and self._is_conflicted_in_db(db, c_src, c_dst, c_rel, eff_eid):
                            continue
                        for ur, up, uout, upl in db.execute(
                            "SELECT root, peer, outgoing, payload FROM live_edge_v2 WHERE edge_id=?",
                            (eff_eid,),
                        ).fetchall():
                            try:
                                uobj = json.loads(upl)
                            except Exception:
                                uobj = {}
                            uobj["claim"] = receipt["claim"]
                            uobj["date"] = receipt["date"]
                            uobj["url"] = receipt["url"]
                            uobj["limit"] = receipt["limit"]
                            uobj["proof"] = receipt["proof"]
                            uobj["attributes"] = receipt["attributes"]
                            uobj["evidence_state"] = new_st
                            db.execute(
                                "UPDATE live_edge_v2 SET payload=?, checked_at=? WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                                (json.dumps(uobj), now_ts, ur, up, c_rel, uout, eff_eid),
                            )
                        db.commit()

        # Confirmed removal check for complete non-truncated responses (Ask, per-endpoint refresh, expansion):
        # Check BOTH live_edge_v2 AND live_edge_origin so Ask-only observed transactions are also invalidated
        # when omitted from a subsequent complete response!
        if canon_root and not is_truncated:
            now_ts = _utc_now()
            with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
                existing_rows = db.execute(
                    """
                    SELECT peer, relation, outgoing, edge_id FROM live_edge_v2 WHERE root=?
                    UNION
                    SELECT peer, relation, outgoing, edge_id FROM live_edge_origin WHERE root=?
                    """,
                    (canon_root, canon_root),
                ).fetchall()
                for ex_peer, ex_rel, ex_out, ex_eid in existing_rows:
                    if (ex_peer, ex_rel, ex_out, ex_eid) in fresh_root_keys:
                        continue
                    seen_here = db.execute(
                        "SELECT 1 FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=? LIMIT 1",
                        (canon_root, ex_peer, ex_rel, ex_out, ex_eid),
                    ).fetchone()
                    seen_other = db.execute(
                        "SELECT 1 FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=? LIMIT 1",
                        (ex_peer, canon_root, ex_rel, 0 if ex_out else 1, ex_eid),
                    ).fetchone()
                    if not seen_here and seen_other:
                        continue
                    db.execute(
                        "DELETE FROM live_edge_v2 WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                        (canon_root, ex_peer, ex_rel, ex_out, ex_eid),
                    )
                    db.execute(
                        "DELETE FROM live_edge_v2 WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                        (ex_peer, canon_root, ex_rel, 0 if ex_out else 1, ex_eid),
                    )
                    db.execute(
                        "DELETE FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                        (canon_root, ex_peer, ex_rel, ex_out, ex_eid),
                    )
                    db.execute(
                        "DELETE FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                        (ex_peer, canon_root, ex_rel, 0 if ex_out else 1, ex_eid),
                    )
                    if ex_eid:
                        rem_src, rem_dst = (canon_root, ex_peer) if ex_out else (ex_peer, canon_root)
                        rem_eid_key, _ = self._conflict_keys(rem_src, rem_dst, ex_rel, ex_eid)
                        if rem_eid_key:
                            db.execute(
                                """
                                INSERT INTO live_conflict(conflict_key, edge_id, root, peer, relation, resolved_state, reason, recorded_at)
                                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(conflict_key) DO UPDATE SET
                                    resolved_state=CASE
                                        WHEN live_conflict.resolved_state='excluded' OR excluded.resolved_state='excluded' THEN 'excluded'
                                        ELSE excluded.resolved_state
                                    END,
                                    reason=CASE
                                        WHEN live_conflict.resolved_state='excluded' AND excluded.resolved_state<>'excluded' THEN live_conflict.reason
                                        ELSE excluded.reason
                                    END,
                                    recorded_at=excluded.recorded_at
                                """,
                                (
                                    rem_eid_key,
                                    ex_eid,
                                    rem_src,
                                    rem_dst,
                                    ex_rel,
                                    "unconfirmed",
                                    "Previously cached transaction is no longer present or lost valid evidence in a complete upstream refresh; human review required.",
                                    now_ts,
                                ),
                            )
                db.commit()

    def _reconcile_and_lock_conflicts(self, responses: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Reconcile raw edges across one or more responses BEFORE URL/direction/relation filtering and persist conflicts."""
        combined_raw: list[dict[str, Any]] = []
        observed_overflow: list[dict[str, Any]] = []
        for resp in responses:
            inner = _unwrap(resp.get("data"))
            if isinstance(inner, dict) and isinstance(inner.get("edges"), list):
                for e in inner["edges"]:
                    if isinstance(e, dict):
                        combined_raw.append(e)
            for ov in resp.get("overflow_adverse_edges") or []:
                if isinstance(ov, dict):
                    combined_raw.append(ov)
            for obs in resp.get("overflow_observed_edges") or []:
                if isinstance(obs, dict):
                    observed_overflow.append(obs)
        if observed_overflow:
            self._sync_observed_raw_edges(observed_overflow)
        self._detect_and_lock_direction_reversals(combined_raw)
        reconciled = reconcile_raw_edges(combined_raw)
        for rec in reconciled:
            st = str(rec.get("state") or "").strip().lower()
            is_excl = st in ("excluded", "rejected", "disproved")
            is_unconf = st == "unconfirmed"
            rec_hop = rec.get("hop")
            is_ind = (
                rec.get("is_direct") is False
                or bool(rec.get("directness_contradicted"))
                or (type(rec_hop) is int and rec_hop >= 2 and not rec.get("_client_expansion_hop"))
            )
            if rec.get("conflict") or rec.get("needs_review") or rec.get("disputed") or is_ind or is_excl or is_unconf:
                src = _canonicalize_entity_id(rec.get("source"))
                dst = _canonicalize_entity_id(rec.get("target"))
                rel = _normalize_relation(rec.get("type"))
                raw_eid = rec.get("edge_id") if isinstance(rec.get("edge_id"), str) else rec.get("id")
                eid = raw_eid.strip() if isinstance(raw_eid, str) else ""
                res_st = "excluded" if is_excl else "unconfirmed"
                default_reason = (
                    "Transaction marked excluded/rejected/disproved by upstream record."
                    if is_excl and not (rec.get("conflict") or rec.get("needs_review") or rec.get("disputed"))
                    else (
                        "Transaction explicitly marked unconfirmed by upstream record; human review required."
                        if is_unconf and not (rec.get("conflict") or rec.get("needs_review") or rec.get("disputed"))
                        else "Conflicting, indirect, or disputed evidence returned across records for the same transaction; human review required."
                    )
                )
                reason = str(rec.get("review_reason") or default_reason)
                if src and dst and rel:
                    self._record_conflict(src, dst, rel, eid, res_st, reason)
        return reconciled

    def _is_conflicted_in_db(self, db: sqlite3.Connection, root_id: str, peer_id: str, relation: str, edge_id: str = "") -> bool:
        eid_key, pair_key = self._conflict_keys(root_id, peer_id, relation, edge_id)
        keys = [k for k in (eid_key, pair_key) if k]
        if not keys:
            return False
        placeholders = ",".join("?" for _ in keys)
        row = db.execute(
            f"SELECT 1 FROM live_conflict WHERE conflict_key IN ({placeholders}) LIMIT 1",
            tuple(keys),
        ).fetchone()
        return row is not None

    def _cache_direct_edges(
        self,
        direct_rows: list[tuple[str, str, str, bool, str, dict[str, Any]]],
        checked_at: str,
        *,
        prune_roots: set[str] | None = None,
        contradicted_direct: list[tuple[str, str, str, str]] | None = None,
        observed_roots: set[str] | None = None,
    ) -> None:
        """Cache ONLY true direct 1-hop edges preserving unique edge_id and transaction direction.

        When `prune_roots` is provided (from a non-truncated fresh response), removes stale rows
        from BOTH `live_edge_v2` and legacy `live_edge` (comparing edge_id as well as peer/relation).
        When `contradicted_direct` is provided (edges explicitly marked indirect/hop>=2 or conflicted),
        evicts those entries immediately even when the response was truncated.
        Never caches disputed/needs_review edges or edges currently recorded in `live_conflict`.
        """
        if not direct_rows and not prune_roots and not contradicted_direct:
            return
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            if contradicted_direct:
                for c_src, c_dst, c_rel, c_eid in contradicted_direct:
                    cs = _canonicalize_entity_id(c_src)
                    cd = _canonicalize_entity_id(c_dst)
                    if not cs or not cd or not c_rel:
                        continue
                    if c_eid:
                        db.execute(
                            "DELETE FROM live_edge_v2 WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=? AND edge_id=?",
                            (cs, cd, cd, cs, c_rel, c_eid),
                        )
                        db.execute(
                            "DELETE FROM live_edge_origin WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=? AND edge_id=?",
                            (cs, cd, cd, cs, c_rel, c_eid),
                        )
                    else:
                        db.execute(
                            "DELETE FROM live_edge_v2 WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?",
                            (cs, cd, cd, cs, c_rel),
                        )
                        db.execute(
                            "DELETE FROM live_edge_origin WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?",
                            (cs, cd, cd, cs, c_rel),
                        )
                    for lr_root, lr_peer, lr_payload in db.execute(
                        "SELECT root, peer, payload FROM live_edge WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?",
                        (cs, cd, cd, cs, c_rel),
                    ).fetchall():
                        try:
                            lobj = json.loads(lr_payload)
                        except Exception:
                            lobj = {}
                        leid = str(lobj.get("edge_id") or "")
                        if not c_eid or not leid or leid == c_eid:
                            db.execute(
                                "DELETE FROM live_edge WHERE root=? AND peer=? AND relation=?",
                                (lr_root, lr_peer, c_rel),
                            )
            if prune_roots:
                for proot in prune_roots:
                    canon_root = _canonicalize_entity_id(proot)
                    if not canon_root:
                        continue
                    fresh_keys = {
                        (_canonicalize_entity_id(peer_id), rel, 1 if outgoing else 0, edge_id)
                        for root_id, peer_id, rel, outgoing, edge_id, payload in direct_rows
                        if _canonicalize_entity_id(root_id) == canon_root
                        and not payload.get("needs_review")
                        and not payload.get("disputed")
                        and str(payload.get("evidence_state") or "").lower() not in ("unconfirmed", "excluded", "rejected", "disproved")
                    }
                    existing_rows = db.execute(
                        "SELECT peer, relation, outgoing, edge_id FROM live_edge_v2 WHERE root=?",
                        (canon_root,),
                    ).fetchall()
                    for ex_peer, ex_rel, ex_out, ex_eid in existing_rows:
                        if (ex_peer, ex_rel, ex_out, ex_eid) not in fresh_keys:
                            seen_here = db.execute(
                                "SELECT 1 FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=? LIMIT 1",
                                (canon_root, ex_peer, ex_rel, ex_out, ex_eid),
                            ).fetchone()
                            seen_other = db.execute(
                                "SELECT 1 FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=? LIMIT 1",
                                (ex_peer, canon_root, ex_rel, 0 if ex_out else 1, ex_eid),
                            ).fetchone()
                            if not seen_here and seen_other:
                                # Passive mirror row created when the OTHER endpoint was queried;
                                # canon_root never returned this edge, so its absence here is not a removal.
                                continue
                            db.execute(
                                "DELETE FROM live_edge_v2 WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                                (canon_root, ex_peer, ex_rel, ex_out, ex_eid),
                            )
                            db.execute(
                                "DELETE FROM live_edge_v2 WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                                (ex_peer, canon_root, ex_rel, 0 if ex_out else 1, ex_eid),
                            )
                            db.execute(
                                "DELETE FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                                (canon_root, ex_peer, ex_rel, ex_out, ex_eid),
                            )
                            db.execute(
                                "DELETE FROM live_edge_origin WHERE root=? AND peer=? AND relation=? AND outgoing=? AND edge_id=?",
                                (ex_peer, canon_root, ex_rel, 0 if ex_out else 1, ex_eid),
                            )
                            # Confirmed removal in a complete (non-truncated) refresh: lock that exact
                            # removed edge_id as unconfirmed so stale saved pins cannot regain trust
                            # simply because the cache entry was pruned!
                            if ex_eid:
                                rem_src, rem_dst = (canon_root, ex_peer) if ex_out else (ex_peer, canon_root)
                                rem_eid_key, _ = self._conflict_keys(rem_src, rem_dst, ex_rel, ex_eid)
                                if rem_eid_key:
                                    db.execute(
                                        """
                                        INSERT INTO live_conflict(conflict_key, edge_id, root, peer, relation, resolved_state, reason, recorded_at)
                                        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                                        ON CONFLICT(conflict_key) DO UPDATE SET
                                            resolved_state=CASE
                                                WHEN live_conflict.resolved_state='excluded' OR excluded.resolved_state='excluded' THEN 'excluded'
                                                ELSE excluded.resolved_state
                                            END,
                                            reason=CASE
                                                WHEN live_conflict.resolved_state='excluded' AND excluded.resolved_state<>'excluded' THEN live_conflict.reason
                                                ELSE excluded.reason
                                            END,
                                            recorded_at=excluded.recorded_at
                                        """,
                                        (
                                            rem_eid_key,
                                            ex_eid,
                                            rem_src,
                                            rem_dst,
                                            ex_rel,
                                            "unconfirmed",
                                            "Previously cached transaction is no longer present or lost valid evidence in a complete upstream refresh; human review required.",
                                            _utc_now(),
                                        ),
                                    )
                    # Also retire obsolete legacy `live_edge` cache rows in BOTH directions,
                    # checking exact edge_id so a replacement transaction evicts the old receipt.
                    fresh_legacy_eids = {
                        (_canonicalize_entity_id(peer_id), rel, edge_id)
                        for root_id, peer_id, rel, _, edge_id, payload in direct_rows
                        if _canonicalize_entity_id(root_id) == canon_root
                        and not payload.get("needs_review")
                        and not payload.get("disputed")
                        and str(payload.get("evidence_state") or "").lower() not in ("unconfirmed", "excluded", "rejected", "disproved")
                    }
                    fresh_legacy_pairs = {
                        (_canonicalize_entity_id(peer_id), rel)
                        for root_id, peer_id, rel, _, _, payload in direct_rows
                        if _canonicalize_entity_id(root_id) == canon_root
                        and not payload.get("needs_review")
                        and not payload.get("disputed")
                        and str(payload.get("evidence_state") or "").lower() not in ("unconfirmed", "excluded", "rejected", "disproved")
                    }
                    legacy_rows = db.execute(
                        "SELECT root, peer, relation, payload FROM live_edge WHERE root=? OR peer=?",
                        (canon_root, canon_root),
                    ).fetchall()
                    for lg_root, lg_peer, lg_rel, lg_payload in legacy_rows:
                        other = lg_peer if lg_root == canon_root else lg_root
                        try:
                            lobj = json.loads(lg_payload)
                        except Exception:
                            lobj = {}
                        lg_eid = str(lobj.get("edge_id") or "")
                        still_valid = (
                            ((other, lg_rel, lg_eid) in fresh_legacy_eids)
                            if lg_eid
                            else ((other, lg_rel) in fresh_legacy_pairs)
                        )
                        if not still_valid:
                            db.execute(
                                "DELETE FROM live_edge WHERE root=? AND peer=? AND relation=?",
                                (lg_root, lg_peer, lg_rel),
                            )
                            db.execute(
                                "DELETE FROM live_edge WHERE root=? AND peer=? AND relation=?",
                                (lg_peer, lg_root, lg_rel),
                            )
            canon_observed = {_canonicalize_entity_id(r) for r in observed_roots} if observed_roots is not None else None
            safe_insert_rows = []
            origin_rows = []
            for root_id, peer_id, rel, outgoing, edge_id, payload in direct_rows:
                cr = _canonicalize_entity_id(root_id)
                cp = _canonicalize_entity_id(peer_id)
                if (
                    payload.get("needs_review")
                    or payload.get("disputed")
                    or str(payload.get("evidence_state") or "").lower() in ("unconfirmed", "excluded", "rejected", "disproved")
                    or self._is_conflicted_in_db(db, cr, cp, rel, edge_id)
                ):
                    continue
                if edge_id and not payload.get("edge_id_generated"):
                    # Evict any stale opposite-direction or different-endpoint row for the same explicit edge_id
                    # immediately, even during a truncated refresh!
                    out_i = 1 if outgoing else 0
                    rev_i = 0 if outgoing else 1
                    db.execute(
                        """
                        DELETE FROM live_edge_v2
                        WHERE edge_id=?
                          AND NOT (
                              (root=? AND peer=? AND relation=? AND outgoing=?)
                              OR (root=? AND peer=? AND relation=? AND outgoing=?)
                          )
                        """,
                        (edge_id, cr, cp, rel, out_i, cp, cr, rel, rev_i),
                    )
                    db.execute(
                        """
                        DELETE FROM live_edge_origin
                        WHERE edge_id=?
                          AND NOT (
                              (root=? AND peer=? AND relation=? AND outgoing=?)
                              OR (root=? AND peer=? AND relation=? AND outgoing=?)
                          )
                        """,
                        (edge_id, cr, cp, rel, out_i, cp, cr, rel, rev_i),
                    )
                    for lr_root, lr_peer, lr_rel, lr_payload in db.execute(
                        "SELECT root, peer, relation, payload FROM live_edge WHERE (root=? AND peer=?) OR (root=? AND peer=?)",
                        (cr, cp, cp, cr),
                    ).fetchall():
                        try:
                            lobj = json.loads(lr_payload)
                        except Exception:
                            lobj = {}
                        if str(lobj.get("edge_id") or "") == edge_id:
                            l_src = (lobj.get("source_node") or {}).get("id")
                            l_dst = (lobj.get("target_node") or {}).get("id")
                            p_src = (payload.get("source_node") or {}).get("id")
                            p_dst = (payload.get("target_node") or {}).get("id")
                            if (l_src, l_dst, lr_rel) != (p_src, p_dst, rel):
                                db.execute(
                                    "DELETE FROM live_edge WHERE root=? AND peer=? AND relation=?",
                                    (lr_root, lr_peer, lr_rel),
                                )
                out_i = 1 if outgoing else 0
                safe_insert_rows.append(
                    (
                        cr,
                        cp,
                        rel,
                        out_i,
                        edge_id,
                        json.dumps(payload),
                        checked_at,
                    )
                )
                if canon_observed is None or cr in canon_observed:
                    origin_rows.append((cr, cp, rel, out_i, edge_id))
            if safe_insert_rows:
                db.executemany(
                    """
                    INSERT INTO live_edge_v2(root, peer, relation, outgoing, edge_id, payload, checked_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(root, peer, relation, outgoing, edge_id) DO UPDATE SET
                        payload=excluded.payload,
                        checked_at=excluded.checked_at
                    """,
                    safe_insert_rows,
                )
            if origin_rows:
                db.executemany(
                    """
                    INSERT OR IGNORE INTO live_edge_origin(root, peer, relation, outgoing, edge_id)
                    VALUES(?, ?, ?, ?, ?)
                    """,
                    origin_rows,
                )
            db.commit()

    def evict_cached_edge(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        *,
        edge_id: str | None = None,
    ) -> None:
        """Remove a specific unconfirmed/removed edge from BOTH live_edge_v2 and legacy live_edge caches."""
        c_root = _canonicalize_entity_id(root_id)
        c_peer = _canonicalize_entity_id(peer_id)
        if not c_root or not c_peer or not relation:
            return
        eid = (edge_id or "").strip() or None
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            if eid:
                db.execute(
                    "DELETE FROM live_edge_v2 WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=? AND edge_id=?",
                    (c_root, c_peer, c_peer, c_root, relation, eid),
                )
                db.execute(
                    "DELETE FROM live_edge_origin WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=? AND edge_id=?",
                    (c_root, c_peer, c_peer, c_root, relation, eid),
                )
            else:
                db.execute(
                    "DELETE FROM live_edge_v2 WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?",
                    (c_root, c_peer, c_peer, c_root, relation),
                )
                db.execute(
                    "DELETE FROM live_edge_origin WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?",
                    (c_root, c_peer, c_peer, c_root, relation),
                )
            db.execute(
                "DELETE FROM live_edge WHERE ((root=? AND peer=?) OR (root=? AND peer=?)) AND relation=?",
                (c_root, c_peer, c_peer, c_root, relation),
            )
            db.commit()

    def get_cached_node(self, node_id: str) -> dict[str, Any] | None:
        canon = _canonicalize_entity_id(node_id)
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM live_node WHERE id=?", (canon,)).fetchone()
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

    def get_cached_direct_edge(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        *,
        outgoing: bool | None = None,
        edge_id: str | None = None,
    ) -> dict[str, Any] | None:
        c_root = _canonicalize_entity_id(root_id)
        c_peer = _canonicalize_entity_id(peer_id)
        eid = (edge_id or "").strip() or None
        with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
            clauses = ["root=?", "peer=?", "relation=?"]
            params: list[Any] = [c_root, c_peer, relation]
            if outgoing is not None:
                clauses.append("outgoing=?")
                params.append(1 if outgoing else 0)
            if eid is not None:
                clauses.append("edge_id=?")
                params.append(eid)
            rows = db.execute(
                f"SELECT payload FROM live_edge_v2 WHERE {' AND '.join(clauses)} ORDER BY checked_at DESC LIMIT 2",
                tuple(params),
            ).fetchall()
            if len(rows) > 1:
                raise ValueError(
                    "Multiple direct connections match these two records and relation; "
                    "specify edge_id and transaction direction to select the exact record."
                )
            row = rows[0] if rows else None
            if not row and outgoing is None and eid is None:
                row = db.execute(
                    "SELECT payload FROM live_edge WHERE root=? AND peer=? AND relation=?",
                    (c_root, c_peer, relation),
                ).fetchone()
            if not row:
                return None
            payload = json.loads(row[0])
            # Never return a cached edge that has an unresolved conflict recorded in live_conflict.
            if self._is_conflicted_in_db(db, c_root, c_peer, relation, str(payload.get("edge_id") or "")):
                return None
            # Defensive: never treat a cached non-direct or explicitly null-directness edge as direct.
            if "is_direct" in payload and payload.get("is_direct") is not True:
                return None
            if "hop" in payload:
                cached_hop = payload.get("hop")
                if type(cached_hop) is not int or cached_hop != 1:
                    return None
            # Revalidate cached evidence_state strictly (disputed/needs_review, legacy entries & incomplete 4-part proof).
            raw_st = str(payload.get("evidence_state") or "").strip().lower()
            if payload.get("disputed") or payload.get("needs_review"):
                payload["needs_review"] = True
                payload["evidence_state"] = "excluded" if raw_st in ("excluded", "rejected", "disproved") else "unconfirmed"
            elif raw_st == "verified":
                if _has_complete_four_part_evidence(
                    payload.get("claim"),
                    payload.get("date"),
                    payload.get("url"),
                    payload.get("limit"),
                ):
                    payload["evidence_state"] = "verified"
                else:
                    payload["evidence_state"] = "possible"
            elif raw_st in ("excluded", "rejected", "disproved"):
                payload["evidence_state"] = "excluded"
            elif raw_st == "unconfirmed":
                payload["evidence_state"] = "unconfirmed"
            else:
                payload["evidence_state"] = "possible"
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

    def starting_points(self) -> dict[str, Any]:
        """Return curated high-value live starting records without emitting browser 400s on partial misses."""
        canonical_seeds = (
            "bill:119-hr-1968",
            "member:C001053",
            "lobbying:401109419:65325",
            "ein:741159753",
            "committee:HSAS",
        )
        matches: list[dict[str, Any]] = []
        seen: set[str] = set()
        for sid in canonical_seeds:
            try:
                ent = self.get_dossier(sid)
                center = ent.get("center")
                if isinstance(center, dict) and center.get("id") and center["id"] not in seen:
                    seen.add(center["id"])
                    matches.append(
                        {
                            "id": center["id"],
                            "kind": center["kind"],
                            "label": center["label"],
                            "degree": None,
                            "source_url": center.get("source_url"),
                        }
                    )
            except (LiveApiUnavailable, LiveApiUpgradeRequired, ValueError):
                continue
        if not matches:
            for query in ("119-hr-1968", "Boeing", "Tom Cole", "NVIDIA", "HSAS"):
                try:
                    sr = self.search(query)
                    for m in sr.get("matches") or []:
                        if m.get("id") and m["id"] not in seen:
                            seen.add(m["id"])
                            matches.append(m)
                            break
                except (LiveApiUnavailable, LiveApiUpgradeRequired, ValueError):
                    continue
        return {
            "matches": matches,
            "more": False,
            "mode": "live_public_api",
            "checked_at": _utc_now(),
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
            eid = _canonicalize_entity_id(item.get("entity_id") or item.get("id") or "")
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
        center, projected_edges, meta, _, _ = self._project_neighborhood_detail(node_id, resp)
        return center, projected_edges, meta

    @staticmethod
    def _edges_materially_conflict(a: dict[str, Any], b: dict[str, Any]) -> bool:
        a_src = (a.get("source_node") or {}).get("id")
        a_dst = (a.get("target_node") or {}).get("id")
        b_src = (b.get("source_node") or {}).get("id")
        b_dst = (b.get("target_node") or {}).get("id")
        return (
            a_src != b_src
            or a_dst != b_dst
            or a.get("relation") != b.get("relation")
            or a.get("evidence_state") != b.get("evidence_state")
            or a.get("claim") != b.get("claim")
            or a.get("date") != b.get("date")
            or a.get("url") != b.get("url")
            or a.get("limit") != b.get("limit")
            or a.get("proof") != b.get("proof")
            or (a.get("attributes") or {}) != (b.get("attributes") or {})
            or (a.get("is_direct") is False) != (b.get("is_direct") is False)
        )

    def _project_neighborhood_detail(
        self,
        node_id: str,
        resp: dict[str, Any],
        *,
        honor_conflict_lock: bool = True,
    ) -> tuple[
        dict[str, Any],
        list[dict[str, Any]],
        dict[str, Any],
        list[tuple[str, str, str, bool, str, dict[str, Any]]],
        list[tuple[str, str, str, str]],
    ]:
        inner = _unwrap(resp.get("data"))
        expected_center = _canonicalize_entity_id(node_id)
        center_raw = inner.get("center") if isinstance(inner.get("center"), dict) else None
        raw_center_id = _canonicalize_entity_id(center_raw.get("id")) if isinstance(center_raw, dict) else ""
        if not raw_center_id or (expected_center and raw_center_id != expected_center):
            raise LiveApiInvalidPayload(
                f"Upstream graph neighborhood center {center_raw!r} was missing or did not match requested {expected_center!r}."
            )
        center_id = raw_center_id
        center_kind = _normalize_kind(center_raw.get("kind"), center_id)
        center_label = str(center_raw.get("label") or center_id).strip()

        nodes_by_id: dict[str, dict[str, Any]] = {}
        for n in inner.get("nodes") or []:
            if not isinstance(n, dict) or not n.get("id"):
                continue
            nid = _canonicalize_entity_id(n["id"])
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
            s = _canonicalize_entity_id(e.get("source"))
            t = _canonicalize_entity_id(e.get("target"))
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

        # Step 1: Reconcile duplicate & conflicting raw edges BEFORE URL/direction/relation filtering,
        # preserving TRUE direct (source, target) endpoints, unique edge_id, direction, and directness.
        # Also persist any overflow adverse records & check overflow explicit-ID reversals beyond multi-hop display limits!
        overflow_raw = [ov for ov in (resp.get("overflow_adverse_edges") or []) if isinstance(ov, dict)]
        overflow_obs = [obs for obs in (resp.get("overflow_observed_edges") or []) if isinstance(obs, dict)]
        if overflow_raw or overflow_obs:
            self._reconcile_and_lock_conflicts(
                [{"data": {"edges": overflow_raw}, "overflow_observed_edges": overflow_obs}]
            )
        self._detect_and_lock_direction_reversals([e for e in raw_edges if isinstance(e, dict)])
        reconciled_raw_edges = reconcile_raw_edges(raw_edges)
        # Synchronize visible client-expanded peer-to-peer hops (e.g. B->C inside depth-2 explore of A)
        # against existing cached direct records so $100->$200 updates and candidate downgrades propagate
        # immediately without marking client-expanded hops as upstream indirect!
        client_expanded_raw = [
            e for e in reconciled_raw_edges if isinstance(e, dict) and e.get("_client_expansion_hop")
        ]
        if client_expanded_raw:
            self._sync_observed_raw_edges(client_expanded_raw, queried_root=None, is_truncated=True)
        direct_records: list[dict[str, Any]] = []
        indirect_raw_records: list[dict[str, Any]] = []
        adj: dict[str, list[tuple[str, dict[str, Any], bool]]] = {}
        direct_cache_rows: list[tuple[str, str, str, bool, str, dict[str, Any]]] = []
        contradicted_direct_keys: list[tuple[str, str, str, str]] = []
        conflicts_to_persist: list[tuple[str, str, str, str, str, str]] = []
        direct_by_key: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        direct_key_by_explicit_eid: dict[str, tuple[str, str, str, str]] = {}
        seen_indirect_raw: set[tuple[str, str, str, str, int]] = set()

        for e in reconciled_raw_edges:
            if not isinstance(e, dict):
                continue
            src = _canonicalize_entity_id(e.get("source"))
            dst = _canonicalize_entity_id(e.get("target"))
            if not src or not dst or src == dst:
                continue
            if "hop" in e:
                raw_hop = e.get("hop")
                if type(raw_hop) is not int or raw_hop < 1:
                    continue
                hop_val = raw_hop
            else:
                hop_val = 1
            if "is_direct" in e and type(e.get("is_direct")) is not bool:
                continue
            rel = _normalize_relation(e.get("type"))
            raw_eid_val = e.get("edge_id") if isinstance(e.get("edge_id"), str) else e.get("id")
            raw_eid = raw_eid_val.strip() if isinstance(raw_eid_val, str) else ""
            is_client_expansion = bool(e.get("_client_expansion_hop"))
            explicitly_indirect = e.get("is_direct") is False or bool(e.get("directness_contradicted"))
            upstream_marked_indirect = explicitly_indirect or (hop_val >= 2 and not is_client_expansion)
            upstream_indirect = hop_val >= 2 or explicitly_indirect

            # Collect AND persist explicit upstream indirectness contradictions BEFORE URL filtering
            # (for BOTH center-touching edges AND expanded peer-to-peer edges like B->C when upstream
            # explicitly returned hop>=2 or is_direct=False, while NOT flagging client-expanded hops!).
            if upstream_marked_indirect:
                contradicted_direct_keys.append((src, dst, rel, raw_eid))
                conflicts_to_persist.append(
                    (
                        src,
                        dst,
                        rel,
                        raw_eid,
                        "unconfirmed",
                        "Explicitly marked indirect by upstream record; cannot be cached as verified direct evidence.",
                    )
                )

            # Also persist upstream conflicts, disputed flags, standalone exclusions, and explicit unconfirmed states
            # BEFORE URL filtering so they immediately evict and lock any stale cached verified entry.
            raw_st_early = str(e.get("state") or "").strip().lower()
            if raw_st_early in ("excluded", "rejected", "disproved"):
                conflicts_to_persist.append(
                    (
                        src,
                        dst,
                        rel,
                        raw_eid,
                        "excluded",
                        str(
                            e.get("review_reason")
                            or "Transaction marked excluded/rejected/disproved by upstream record."
                        ),
                    )
                )
            elif raw_st_early == "unconfirmed" or e.get("conflict") or e.get("needs_review") or e.get("disputed"):
                conflicts_to_persist.append(
                    (
                        src,
                        dst,
                        rel,
                        raw_eid,
                        "unconfirmed",
                        str(
                            e.get("review_reason")
                            or (
                                "Transaction explicitly marked unconfirmed by upstream record; human review required."
                                if raw_st_early == "unconfirmed" and not (e.get("conflict") or e.get("needs_review") or e.get("disputed"))
                                else "Conflicting or disputed evidence returned for the same transaction; human review required."
                            )
                        ),
                    )
                )

            receipt = _build_canonical_edge_receipt(e)
            if receipt is None:
                if raw_eid:
                    conflicts_to_persist.append(
                        (
                            src,
                            dst,
                            rel,
                            raw_eid,
                            "unconfirmed",
                            "Transaction is missing a valid HTTPS primary source URL; cannot remain verified.",
                        )
                    )
                continue

            safe_url = receipt["url"]
            what = receipt["claim"]
            when = receipt["date"]
            scope = receipt["limit"]
            attrs = receipt["attributes"]
            edge_id = receipt["edge_id"]
            edge_id_generated = receipt["edge_id_generated"]
            base_proof = receipt["proof"]
            ev_state = receipt["evidence_state"]
            is_disputed = receipt["is_disputed"]
            upstream_conflict = receipt["upstream_conflict"]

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

            rec: dict[str, Any] = {
                "edge_id": edge_id,
                "edge_id_generated": edge_id_generated,
                "source_node": _slim_node(src_node),
                "target_node": _slim_node(dst_node),
                "relation": rel,
                "date": when,
                "url": safe_url,
                "proof": base_proof,
                "attributes": attrs,
                "claim": what,
                "limit": scope,
                "evidence_state": ev_state,
                "hop": hop_val,
                "is_direct": not upstream_indirect,
            }
            if is_disputed:
                rec["disputed"] = True
            if upstream_conflict:
                rec["needs_review"] = True
                rec["review_reason"] = str(
                    e.get("review_reason")
                    or (
                        "Connection is marked disputed in upstream records; human review required."
                        if is_disputed
                        else "Conflicting evidence returned across records for the same transaction; human review required."
                    )
                )
                conflicts_to_persist.append((src, dst, rel, edge_id, ev_state, rec["review_reason"]))

            if upstream_indirect:
                ikey = (src, dst, rel, edge_id, hop_val)
                if ikey in seen_indirect_raw:
                    continue
                seen_indirect_raw.add(ikey)
                indirect_raw_records.append(rec)
                # Multi-hop expansion stamps intermediate peer-to-peer hops (neither endpoint is center)
                # with hop=2/3; include them in path-construction `adj` (NEVER in direct_cache_rows!)
                # so depth=3 BFS builds full A -> B -> C -> D chains without dropping hop-3 edges.
                if not explicitly_indirect and src != center_id and dst != center_id:
                    adj.setdefault(src, []).append((dst, rec, True))
                    adj.setdefault(dst, []).append((src, rec, False))
                continue

            dkey = (src, dst, rel, edge_id)
            existing_key = (
                dkey
                if dkey in direct_by_key
                else (direct_key_by_explicit_eid.get(raw_eid) if raw_eid else None)
            )
            if existing_key is not None:
                prev_rec = direct_by_key[existing_key]
                if self._edges_materially_conflict(prev_rec, rec):
                    states = {
                        str(prev_rec.get("evidence_state") or "").lower(),
                        str(rec.get("evidence_state") or "").lower(),
                    }
                    res_st = "excluded" if "excluded" in states else "unconfirmed"
                    creason = (
                        "Conflicting duplicate records returned for the same transaction within upstream response; "
                        "human review required."
                    )
                    prev_rec["evidence_state"] = res_st
                    prev_rec["needs_review"] = True
                    prev_rec["review_reason"] = creason
                    conflicts_to_persist.append((prev_rec["source_node"]["id"], prev_rec["target_node"]["id"], prev_rec["relation"], prev_rec["edge_id"], res_st, creason))
                continue

            direct_by_key[dkey] = rec
            if raw_eid:
                direct_key_by_explicit_eid[raw_eid] = dkey
            direct_records.append(rec)

        # Apply any indirect contradictions discovered later in the same response to direct_records too.
        if contradicted_direct_keys:
            for rec in direct_records:
                rsrc = rec["source_node"]["id"]
                rdst = rec["target_node"]["id"]
                rrel = rec["relation"]
                reid = rec["edge_id"]
                for cs, cd, cr, ce in contradicted_direct_keys:
                    if cr == rrel and {cs, cd} == {rsrc, rdst} and (not ce or ce == reid):
                        if not rec.get("needs_review"):
                            rec["evidence_state"] = "excluded" if rec["evidence_state"] == "excluded" else "unconfirmed"
                            rec["needs_review"] = True
                            rec["review_reason"] = (
                                "Conflicting directness or evidence returned for this transaction; human review required."
                            )
                            conflicts_to_persist.append((rsrc, rdst, rrel, reid, rec["evidence_state"], rec["review_reason"]))
                        break

        # Persist all newly detected conflicts BEFORE reading live_conflict locks so lookup #1
        # and lookup #2 produce identical deterministic results (including ID-less intra-response conflicts)!
        for c_src, c_dst, c_rel, c_eid, c_st, c_reason in conflicts_to_persist:
            self._record_conflict(c_src, c_dst, c_rel, c_eid, c_st, c_reason)

        if honor_conflict_lock and (direct_records or indirect_raw_records):
            with closing(sqlite3.connect(self.cache_path, timeout=15)) as db:
                for rec in (*direct_records, *indirect_raw_records):
                    rsrc = rec["source_node"]["id"]
                    rdst = rec["target_node"]["id"]
                    rrel = rec["relation"]
                    reid = rec["edge_id"]
                    eid_key, pair_key = self._conflict_keys(rsrc, rdst, rrel, reid)
                    keys = [k for k in (eid_key, pair_key) if k]
                    if not keys:
                        continue
                    ph = ",".join("?" for _ in keys)
                    crow = db.execute(
                        f"""
                        SELECT resolved_state, reason FROM live_conflict
                        WHERE conflict_key IN ({ph})
                        ORDER BY CASE WHEN resolved_state='excluded' THEN 0 ELSE 1 END,
                                 CASE WHEN conflict_key=? THEN 0 ELSE 1 END
                        LIMIT 1
                        """,
                        (*keys, eid_key),
                    ).fetchone()
                    if crow is not None:
                        cur_st = str(rec.get("evidence_state") or "").strip().lower()
                        lock_st = str(crow[0] or "unconfirmed").strip().lower()
                        # Monotonic lattice: never downgrade an existing 'excluded' to 'unconfirmed'
                        if cur_st != "excluded" or lock_st == "excluded":
                            rec["evidence_state"] = lock_st
                            rec["review_reason"] = crow[1]
                        rec["needs_review"] = True

        for rec in direct_records:
            src = rec["source_node"]["id"]
            dst = rec["target_node"]["id"]
            rel = rec["relation"]
            edge_id = rec["edge_id"]
            adj.setdefault(src, []).append((dst, rec, True))
            adj.setdefault(dst, []).append((src, rec, False))

            # Cache strictly under TRUE direct endpoints + direction + unique edge_id.
            fwd_payload: dict[str, Any] = {
                "edge_id": edge_id,
                "edge_id_generated": rec["edge_id_generated"],
                "peer": rec["target_node"],
                "source_node": rec["source_node"],
                "target_node": rec["target_node"],
                "relation": rel,
                "date": rec["date"],
                "url": rec["url"],
                "outgoing": True,
                "is_direct": True,
                "hop": 1,
                "via": [],
                "chain": None,
                "proof": rec["proof"],
                "attributes": rec["attributes"],
                "claim": rec["claim"],
                "limit": rec["limit"],
                "evidence_state": rec["evidence_state"],
            }
            if rec.get("disputed"):
                fwd_payload["disputed"] = True
            if rec.get("needs_review"):
                fwd_payload["needs_review"] = True
                fwd_payload["review_reason"] = rec.get("review_reason") or ""
            rev_payload = {
                **fwd_payload,
                "peer": rec["source_node"],
                "outgoing": False,
            }
            direct_cache_rows.append((src, dst, rel, True, edge_id, fwd_payload))
            direct_cache_rows.append((dst, src, rel, False, edge_id, rev_payload))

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
                    "edge_id": rec["edge_id"],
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
                if rec.get("disputed"):
                    hop_obj["disputed"] = True
                if rec.get("needs_review"):
                    hop_obj["needs_review"] = True
                shortest_chain_to[v] = [*u_chain, hop_obj]
                q.append(v)

        # Step 3: Build projected edges for /explore, NEVER collapsing hop>=2 into is_direct=True!
        projected_edges: list[dict[str, Any]] = []
        seen_proj: set[tuple[str, str, bool, str, int, str]] = set()

        for rec in direct_records:
            src_id = rec["source_node"]["id"]
            dst_id = rec["target_node"]["id"]
            rel = rec["relation"]
            eid = rec["edge_id"]
            if src_id == center_id or dst_id == center_id:
                outgoing = src_id == center_id
                peer = rec["target_node"] if outgoing else rec["source_node"]
                pkey = (peer["id"], rel, outgoing, eid, 1, "")
                if pkey in seen_proj:
                    continue
                seen_proj.add(pkey)
                proj_direct: dict[str, Any] = {
                    "edge_id": eid,
                    "edge_id_generated": bool(rec.get("edge_id_generated")),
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
                    "attributes": rec.get("attributes") or {},
                    "claim": rec["claim"],
                    "limit": rec["limit"],
                    "evidence_state": rec["evidence_state"],
                }
                if rec.get("disputed"):
                    proj_direct["disputed"] = True
                if rec.get("needs_review"):
                    proj_direct["needs_review"] = True
                    proj_direct["review_reason"] = rec.get("review_reason") or ""
                projected_edges.append(proj_direct)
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
                    "edge_id": eid,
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
                if rec.get("disputed"):
                    final_hop["disputed"] = True
                if rec.get("needs_review"):
                    final_hop["needs_review"] = True
                full_chain = [*prefix_chain, final_hop]
                hop_num = len(full_chain)
                via_nodes = [step["to"] for step in prefix_chain]
                via_ids = ",".join(n["id"] for n in via_nodes)
                pkey = (to_node["id"], rel, outgoing, eid, hop_num, via_ids)
                if pkey in seen_proj:
                    continue
                seen_proj.add(pkey)

                step_states = [str(s.get("evidence_state") or "possible").strip().lower() for s in full_chain]
                chain_disputed = any(s.get("disputed") for s in full_chain)
                chain_needs_review = any(s.get("needs_review") or s.get("disputed") for s in full_chain)
                if any(st in ("excluded", "rejected", "disproved") for st in step_states):
                    path_state = "excluded"
                elif any(st == "unconfirmed" for st in step_states) or chain_needs_review:
                    path_state = "unconfirmed"
                elif all(st == "verified" for st in step_states):
                    path_state = "verified"
                else:
                    path_state = "possible"

                via_names = " -> ".join(n["label"] for n in via_nodes)
                hop_note = f"Hop {hop_num} via {via_names} (not a direct link from {center['label']})"
                proof_text = f"{hop_note} | {rec['proof']}" if rec["proof"] else hop_note
                proj_mh: dict[str, Any] = {
                    "edge_id": eid,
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
                    "attributes": rec.get("attributes") or {},
                    "claim": rec["claim"],
                    "limit": rec["limit"],
                    "evidence_state": path_state,
                }
                if chain_disputed:
                    proj_mh["disputed"] = True
                if chain_needs_review:
                    proj_mh["needs_review"] = True
                projected_edges.append(proj_mh)

        # Preserve upstream-marked indirect records (hop >= 2 or is_direct=False) strictly as indirect (never direct).
        for rec in indirect_raw_records:
            src_id = rec["source_node"]["id"]
            dst_id = rec["target_node"]["id"]
            rel = rec["relation"]
            eid = rec["edge_id"]
            hop_num = max(2, int(rec.get("hop") or 2))
            if src_id == center_id or dst_id == center_id:
                outgoing = src_id == center_id
                peer = rec["target_node"] if outgoing else rec["source_node"]
                pkey = (peer["id"], rel, outgoing, eid, hop_num, "indirect")
                if pkey in seen_proj:
                    continue
                seen_proj.add(pkey)
                ind_note = f"Indirect (hop {hop_num}; not a direct link from {center['label']})"
                proof_text = f"{ind_note} | {rec['proof']}" if rec["proof"] else ind_note
                proj_ind: dict[str, Any] = {
                    "edge_id": eid,
                    "edge_id_generated": bool(rec.get("edge_id_generated")),
                    "peer": peer,
                    "source_node": rec["source_node"],
                    "target_node": rec["target_node"],
                    "relation": rel,
                    "date": rec["date"],
                    "url": rec["url"],
                    "outgoing": outgoing,
                    "is_direct": False,
                    "hop": hop_num,
                    "via": [],
                    "chain": None,
                    "proof": proof_text,
                    "attributes": rec.get("attributes") or {},
                    "claim": rec["claim"],
                    "limit": rec["limit"],
                    "evidence_state": rec["evidence_state"],
                }
                if rec.get("disputed"):
                    proj_ind["disputed"] = True
                if rec.get("needs_review"):
                    proj_ind["needs_review"] = True
                    proj_ind["review_reason"] = rec.get("review_reason") or ""
                projected_edges.append(proj_ind)
            else:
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
                    continue
                if any(step["from"]["id"] == to_node["id"] or step["to"]["id"] == to_node["id"] for step in prefix_chain):
                    continue
                final_hop = {
                    "edge_id": eid,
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
                if rec.get("disputed"):
                    final_hop["disputed"] = True
                if rec.get("needs_review"):
                    final_hop["needs_review"] = True
                full_chain = [*prefix_chain, final_hop]
                eff_hop = max(hop_num, len(full_chain))
                via_nodes = [step["to"] for step in prefix_chain]
                via_ids = ",".join(n["id"] for n in via_nodes)
                pkey = (to_node["id"], rel, outgoing, eid, eff_hop, via_ids)
                if pkey in seen_proj:
                    continue
                seen_proj.add(pkey)
                step_states = [str(s.get("evidence_state") or "possible").strip().lower() for s in full_chain]
                chain_disputed = any(s.get("disputed") for s in full_chain)
                chain_needs_review = any(s.get("needs_review") or s.get("disputed") for s in full_chain)
                if any(st in ("excluded", "rejected", "disproved") for st in step_states):
                    path_state = "excluded"
                elif any(st == "unconfirmed" for st in step_states) or chain_needs_review:
                    path_state = "unconfirmed"
                elif all(st == "verified" for st in step_states):
                    path_state = "verified"
                else:
                    path_state = "possible"
                via_names = " -> ".join(n["label"] for n in via_nodes)
                hop_note = f"Hop {eff_hop} via {via_names} (not a direct link from {center['label']})"
                proof_text = f"{hop_note} | {rec['proof']}" if rec["proof"] else hop_note
                proj_ind_mh: dict[str, Any] = {
                    "edge_id": eid,
                    "edge_id_generated": bool(rec.get("edge_id_generated")),
                    "peer": to_node,
                    "source_node": rec["source_node"],
                    "target_node": rec["target_node"],
                    "relation": rel,
                    "date": rec["date"],
                    "url": rec["url"],
                    "outgoing": outgoing,
                    "is_direct": False,
                    "hop": eff_hop,
                    "via": via_nodes,
                    "chain": full_chain,
                    "proof": proof_text,
                    "attributes": rec.get("attributes") or {},
                    "claim": rec["claim"],
                    "limit": rec["limit"],
                    "evidence_state": path_state,
                }
                if chain_disputed:
                    proj_ind_mh["disputed"] = True
                if chain_needs_review:
                    proj_ind_mh["needs_review"] = True
                projected_edges.append(proj_ind_mh)

        center["degree"] = sum(1 for e in projected_edges if e["is_direct"])
        checked_at = str(resp.get("checked_at") or _utc_now())
        raw_stats = inner.get("stats")
        if "stats" in inner and not isinstance(raw_stats, dict):
            is_truncated = True
        elif isinstance(raw_stats, dict) and "truncated" in raw_stats and type(raw_stats.get("truncated")) is not bool:
            is_truncated = True
        elif isinstance(raw_stats, dict) and isinstance(raw_stats.get("truncated"), bool):
            is_truncated = raw_stats["truncated"]
        elif isinstance(resp.get("response_truncated"), bool):
            is_truncated = resp["response_truncated"]
        else:
            req_lim = int(resp.get("request_limit") or 150)
            is_truncated = len(raw_edges) >= req_lim
        self._cache_nodes(list(nodes_by_id.values()), checked_at)
        self._cache_direct_edges(
            direct_cache_rows,
            checked_at,
            prune_roots={center_id} if not is_truncated else None,
            contradicted_direct=contradicted_direct_keys,
            observed_roots={center_id},
        )

        meta = {
            "checked_at": checked_at,
            "truncated": is_truncated,
            "limitations": inner.get("limitations") or [],
            "released_panels": inner.get("released_panels") or [],
            "held_panels": inner.get("held_panels") or [],
            "depth_requested": int(resp.get("depth_requested") or 1),
            "depth_completed": int(resp.get("depth_completed") or 1),
        }
        return center, projected_edges, meta, direct_cache_rows, contradicted_direct_keys

    def neighbors(
        self,
        node_id: str,
        relation: str = "",
        offset: int = 0,
        contains: str = "",
        depth: int = 1,
    ) -> dict[str, Any]:
        nid = _canonicalize_entity_id(node_id)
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
                    "Direct entity dossier from chatwithcongress.com/api/v1. Multi-hop graph neighborhoods are available for members, bills, PACs, lobbying clients, committees, and IRS nonprofits (EIN)."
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
        nid = _canonicalize_entity_id(node_id)
        if not nid:
            raise ValueError("Entity ID is required.")
        resp = self.api.get_entity(nid)
        _check_api_response(resp, max_default_depth=self.api.max_default_depth)
        outer = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        inner = _unwrap(outer)
        if not isinstance(inner, dict):
            raise LiveApiInvalidPayload("Upstream entity response was missing an object payload.")
        raw_eid = inner.get("entity_id") if isinstance(inner.get("entity_id"), str) else inner.get("id")
        eid = _canonicalize_entity_id(raw_eid)
        if not eid or eid != nid:
            raise LiveApiInvalidPayload(
                f"Upstream entity identity {raw_eid!r} was missing or did not match requested {nid!r}."
            )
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
        nid = _canonicalize_entity_id(node_id)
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
        except LiveApiInvalidPayload:
            raise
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

    def fetch_fresh_direct_edges(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        *,
        outgoing: bool | None = None,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        """Fetch current 1-hop neighborhood(s) live and return (fresh_edges, fetched_ok, incomplete_refresh).

        Reconciles ALL raw edges across fetched endpoints BEFORE URL/direction/relation filtering,
        preserves existing `live_conflict` locks until every graphable endpoint provides complete
        matching evidence, and immediately re-caches newly agreed verified transactions after clearance.
        """
        c_root = _canonicalize_entity_id(root_id)
        c_peer = _canonicalize_entity_id(peer_id)
        if not c_root or not c_peer or c_root == c_peer or not relation:
            return [], False, False
        if self.api.offline:
            return [], False, False
        fresh_by_key: dict[tuple[str, str, str, bool, str], dict[str, Any]] = {}
        seeds_confirming_key: dict[tuple[str, str, str, bool, str], set[str]] = {}
        fresh_order: list[tuple[str, str, str, bool, str]] = []
        all_contradicted: list[tuple[str, str, str, str]] = []
        fetched_resps: list[tuple[str, dict[str, Any]]] = []
        any_truncated = False
        last_not_found: ValueError | None = None
        graphable_seeds = [
            seed_id
            for seed_id in (c_root, c_peer)
            if (seed_id.split(":", 1)[0].strip().lower() if ":" in seed_id else "") in GRAPHABLE_KINDS
        ]
        for seed_id in graphable_seeds:
            resp = self.api.get_graph_neighborhood(seed_id, depth=1, limit=150)
            if resp.get("status") == "not_found":
                last_not_found = ValueError("This public record was not found in the live ChatWithCongress API.")
                continue
            _check_api_response(resp, max_default_depth=self.api.max_default_depth)
            # Validate response center identity BEFORE making ANY persistent conflict or cache mutation!
            self._validate_response_center(seed_id, resp)
            # Persist ALL adverse evidence, candidate downgrades, missing URLs, receipt changes,
            # and confirmed removals from EACH validated endpoint BEFORE requesting the next endpoint,
            # so a later HTTP 503 on the second endpoint can NEVER suppress earlier evidence changes!
            self._reconcile_and_lock_conflicts([resp])
            seed_inner = _unwrap(resp.get("data"))
            seed_edges = seed_inner.get("edges") if isinstance(seed_inner, dict) and isinstance(seed_inner.get("edges"), list) else []
            seed_stats = seed_inner.get("stats") if isinstance(seed_inner, dict) and isinstance(seed_inner.get("stats"), dict) else {}
            if isinstance(seed_stats.get("truncated"), bool):
                seed_trunc = seed_stats["truncated"]
            elif isinstance(resp.get("response_truncated"), bool):
                seed_trunc = resp["response_truncated"]
            else:
                seed_trunc = len(seed_edges) >= int(resp.get("request_limit") or 150)
            self._sync_observed_raw_edges(seed_edges, queried_root=seed_id, is_truncated=seed_trunc)
            fetched_resps.append((seed_id, resp))

        fetched_ok = bool(fetched_resps)
        if not fetched_ok and last_not_found is not None:
            raise last_not_found

        # Reconcile raw edges across ALL fetched endpoints BEFORE URL/direction/relation filtering!
        combined_reconciled = self._reconcile_and_lock_conflicts([r for _, r in fetched_resps])
        reconciled_conflict_eids: dict[str, tuple[str, str, bool]] = {}
        explicit_contradictions: list[dict[str, Any]] = []
        pair_has_any_conflict = False
        for cre in combined_reconciled:
            cre_src = _canonicalize_entity_id(cre.get("source"))
            cre_dst = _canonicalize_entity_id(cre.get("target"))
            cre_rel = _normalize_relation(cre.get("type"))
            raw_ceid = cre.get("edge_id") if isinstance(cre.get("edge_id"), str) else cre.get("id")
            ceid = raw_ceid.strip() if isinstance(raw_ceid, str) else ""
            st_c = str(cre.get("state") or "").strip().lower()
            is_excl_c = st_c in ("excluded", "rejected", "disproved")
            is_unconf_c = st_c == "unconfirmed"
            is_ind_c = bool(cre.get("directness_contradicted") or cre.get("is_direct") is False)
            is_flagged_c = bool(
                cre.get("conflict")
                or cre.get("needs_review")
                or cre.get("disputed")
                or is_ind_c
                or is_excl_c
                or is_unconf_c
            )
            if is_flagged_c:
                res_st_c = "excluded" if is_excl_c else "unconfirmed"
                reason_c = str(
                    cre.get("review_reason")
                    or (
                        "Transaction marked excluded/rejected/disproved by upstream record."
                        if is_excl_c and not (cre.get("conflict") or cre.get("needs_review") or cre.get("disputed"))
                        else (
                            "Transaction explicitly marked unconfirmed by upstream record; human review required."
                            if is_unconf_c and not (cre.get("conflict") or cre.get("needs_review") or cre.get("disputed"))
                            else "Conflicting or disputed evidence across endpoints; human review required."
                        )
                    )
                )
                if ceid:
                    reconciled_conflict_eids[ceid] = (res_st_c, reason_c, is_ind_c)
                if cre_rel == relation and {cre_src, cre_dst} == {c_root, c_peer}:
                    pair_has_any_conflict = True
                    explicit_contradictions.append(
                        {
                            "source": cre_src,
                            "target": cre_dst,
                            "relation": cre_rel,
                            "edge_id": ceid,
                            "resolved_state": res_st_c,
                            "reason": reason_c,
                            "indirect": is_ind_c,
                        }
                    )

        for seed_id, resp in fetched_resps:
            _, _, meta, direct_rows, seed_contradicted = self._project_neighborhood_detail(
                seed_id, resp, honor_conflict_lock=False
            )
            all_contradicted.extend(seed_contradicted)
            if meta.get("truncated"):
                any_truncated = True
            for r_root, r_peer, r_rel, r_out, r_eid, payload in direct_rows:
                if _canonicalize_entity_id(r_root) != c_root or _canonicalize_entity_id(r_peer) != c_peer or r_rel != relation:
                    continue
                if outgoing is not None and bool(r_out) != bool(outgoing):
                    continue
                if not _safe_https_url(payload.get("url")):
                    continue
                src_id = (payload.get("source_node") or {}).get("id") or ""
                dst_id = (payload.get("target_node") or {}).get("id") or ""
                if {src_id, dst_id} != {c_root, c_peer}:
                    continue
                if outgoing is True and not (src_id == c_root and dst_id == c_peer and payload.get("outgoing") is True):
                    continue
                if outgoing is False and not (src_id == c_peer and dst_id == c_root and payload.get("outgoing") is False):
                    continue
                dkey = (src_id, dst_id, r_rel, bool(r_out), str(r_eid or ""))
                if dkey not in fresh_by_key:
                    fresh_by_key[dkey] = dict(payload)
                    seeds_confirming_key[dkey] = {seed_id}
                    fresh_order.append(dkey)
                else:
                    prev = fresh_by_key[dkey]
                    if self._edges_materially_conflict(prev, payload):
                        states = {
                            str(prev.get("evidence_state") or "").strip().lower(),
                            str(payload.get("evidence_state") or "").strip().lower(),
                        }
                        resolved_state = "excluded" if "excluded" in states else "unconfirmed"
                        conflict_reason = (
                            "Conflicting evidence returned across endpoint neighborhoods for the same transaction; "
                            "human review required."
                        )
                        merged = {
                            **prev,
                            "evidence_state": resolved_state,
                            "needs_review": True,
                            "review_reason": conflict_reason,
                            "conflicting_endpoints": True,
                        }
                        fresh_by_key[dkey] = merged
                        pair_has_any_conflict = True
                        explicit_contradictions.append(
                            {
                                "source": src_id,
                                "target": dst_id,
                                "relation": r_rel,
                                "edge_id": str(r_eid or ""),
                                "resolved_state": resolved_state,
                                "reason": conflict_reason,
                                "indirect": False,
                            }
                        )
                        self._record_conflict(src_id, dst_id, r_rel, str(r_eid or ""), resolved_state, conflict_reason)
                    else:
                        seeds_confirming_key[dkey].add(seed_id)

        for cs, cd, cr, ce in all_contradicted:
            if cr == relation and {cs, cd} == {c_root, c_peer}:
                pair_has_any_conflict = True
                explicit_contradictions.append(
                    {
                        "source": cs,
                        "target": cd,
                        "relation": cr,
                        "edge_id": ce,
                        "resolved_state": "unconfirmed",
                        "reason": "Conflicting directness reported across endpoint neighborhoods (marked indirect on one endpoint); human review required.",
                        "indirect": True,
                    }
                )

        # Compare the COMPLETE raw direct edge set per seed for (c_root, c_peer, relation) BEFORE URL filtering,
        # requiring complete 4-part verified evidence on EVERY raw transaction before clearing a shared lock,
        # and capturing raw directions so URL-less explicit-ID reversals are ALWAYS visible to CaseFiles!
        raw_pair_sigs_by_seed: list[set[tuple[str, str, str, str]]] = []
        raw_observed_pair_edges: list[dict[str, Any]] = []
        invalid_raw_eids: set[str] = set()
        for _, raw_resp in fetched_resps:
            s_inner = _unwrap(raw_resp.get("data"))
            s_edges = (
                s_inner.get("edges")
                if isinstance(s_inner, dict) and isinstance(s_inner.get("edges"), list)
                else []
            )
            seed_sigs: set[tuple[str, str, str, str]] = set()
            for re_raw in s_edges:
                if not isinstance(re_raw, dict):
                    continue
                rsrc = _canonicalize_entity_id(re_raw.get("source"))
                rdst = _canonicalize_entity_id(re_raw.get("target"))
                rrel = _normalize_relation(re_raw.get("type"))
                if rrel != relation or {rsrc, rdst} != {c_root, c_peer}:
                    continue
                raw_eid_s = re_raw.get("edge_id") if isinstance(re_raw.get("edge_id"), str) else re_raw.get("id")
                reid_clean = raw_eid_s.strip() if isinstance(raw_eid_s, str) else ""
                r_st = str(re_raw.get("state") or "").strip().lower()
                raw_observed_pair_edges.append(
                    {
                        "source": rsrc,
                        "target": rdst,
                        "relation": rrel,
                        "edge_id": reid_clean,
                        "state": r_st,
                    }
                )
                if not _has_complete_four_part_evidence(
                    re_raw.get("connection_what"),
                    re_raw.get("connection_when"),
                    re_raw.get("source_url"),
                    re_raw.get("conclusion_scope"),
                ):
                    pair_has_any_conflict = True
                    if reid_clean:
                        invalid_raw_eids.add(reid_clean)
                    continue
                if "hop" in re_raw and (type(re_raw.get("hop")) is not int or re_raw["hop"] != 1):
                    pair_has_any_conflict = True
                    if reid_clean:
                        invalid_raw_eids.add(reid_clean)
                    continue
                if "is_direct" in re_raw and re_raw.get("is_direct") is not True:
                    pair_has_any_conflict = True
                    if reid_clean:
                        invalid_raw_eids.add(reid_clean)
                    continue
                if (
                    r_st != "verified"
                    or re_raw.get("disputed")
                    or re_raw.get("needs_review")
                    or re_raw.get("conflict")
                ):
                    pair_has_any_conflict = True
                    if reid_clean:
                        invalid_raw_eids.add(reid_clean)
                    continue
                if not reid_clean:
                    attrs_s = json.dumps(
                        re_raw.get("attributes") if isinstance(re_raw.get("attributes"), dict) else {},
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    reid_clean = hashlib.sha256(
                        f"{rsrc}|{rdst}|{rrel}|{str(re_raw.get('connection_when') or '').strip()}|{str(re_raw.get('connection_what') or '').strip()}|{str(re_raw.get('source_url') or '').strip()}|{str(re_raw.get('conclusion_scope') or '').strip()}|{attrs_s}".encode(
                            "utf-8"
                        )
                    ).hexdigest()[:20]
                seed_sigs.add((rsrc, rdst, rrel, reid_clean))
            raw_pair_sigs_by_seed.append(seed_sigs)
        if raw_pair_sigs_by_seed and any(
            sig_set != raw_pair_sigs_by_seed[0] for sig_set in raw_pair_sigs_by_seed[1:]
        ):
            pair_has_any_conflict = True

        incomplete_refresh = any_truncated or (len(fetched_resps) < len(graphable_seeds))

        # A shared pair-level conflict (originating from an ID-less contradiction) can ONLY clear when
        # EVERY graphable endpoint returned a complete non-truncated response, outgoing was unfiltered,
        # zero conflicts/contradictions/exclusions/incomplete-evidence occurred for this pair+relation,
        # and EVERY direct transaction between the pair was confirmed identically with complete verified
        # 4-part evidence by ALL graphable endpoints!
        pair_can_clear = (
            outgoing is None
            and not incomplete_refresh
            and len(graphable_seeds) > 0
            and not pair_has_any_conflict
            and len(fresh_order) > 0
            and all(
                len(seeds_confirming_key.get(dk) or set()) == len(graphable_seeds)
                and not fresh_by_key[dk].get("needs_review")
                and not fresh_by_key[dk].get("disputed")
                and str(fresh_by_key[dk].get("evidence_state") or "").lower() == "verified"
                and _has_complete_four_part_evidence(
                    fresh_by_key[dk].get("claim"),
                    fresh_by_key[dk].get("date"),
                    fresh_by_key[dk].get("url"),
                    fresh_by_key[dk].get("limit"),
                )
                for dk in fresh_order
            )
        )
        if pair_can_clear:
            self._clear_pair_conflict(c_root, c_peer, relation)

        final_fresh: list[dict[str, Any]] = []
        recache_after_clear: list[tuple[str, str, str, bool, str, dict[str, Any]]] = []

        for dkey in fresh_order:
            item = fresh_by_key[dkey]
            src_id, dst_id, r_rel, _, r_eid = dkey

            # 1. Check cross-endpoint explicit ID conflicts (reversed direction, missing URL, different relation, indirectness)
            if r_eid and r_eid in reconciled_conflict_eids:
                res_st_c, reason_c, is_ind_c = reconciled_conflict_eids[r_eid]
                self._record_conflict(src_id, dst_id, r_rel, r_eid, res_st_c, reason_c)
                if is_ind_c:
                    continue
                strongest_c = self._get_conflict_info(src_id, dst_id, r_rel, r_eid)
                if strongest_c is not None and strongest_c[0] == "excluded" and res_st_c != "excluded":
                    res_st_c, reason_c = strongest_c
                item = {
                    **item,
                    "evidence_state": res_st_c,
                    "needs_review": True,
                    "review_reason": reason_c,
                    "conflicting_endpoints": True,
                }
                final_fresh.append(item)
                continue

            # 2. Check explicit directness contradictions from EITHER endpoint
            contradicted_by_other = any(
                cr == r_rel and {cs, cd} == {src_id, dst_id} and (not ce or ce == r_eid)
                for cs, cd, cr, ce in all_contradicted
            )
            if contradicted_by_other:
                conflict_reason = (
                    "Conflicting directness reported across endpoint neighborhoods (marked indirect on one endpoint); "
                    "human review required."
                )
                self._record_conflict(src_id, dst_id, r_rel, r_eid, "unconfirmed", conflict_reason)
                continue

            # 3. Check item-level conflicts, exclusions, disputed flags, or existing persistent conflict locks
            item_st = str(item.get("evidence_state") or "").strip().lower()
            if (
                item.get("needs_review")
                or item.get("disputed")
                or item_st in ("unconfirmed", "excluded", "rejected", "disproved")
            ):
                lock_st = "excluded" if item_st in ("excluded", "rejected", "disproved") else "unconfirmed"
                lock_reason = str(
                    item.get("review_reason")
                    or "Conflicting, excluded, or disputed evidence returned; human review required."
                )
                self._record_conflict(src_id, dst_id, r_rel, r_eid, lock_st, lock_reason)
                # Monotonic strongest-state check: never weaken a pre-existing 'excluded' lock to 'unconfirmed'!
                strongest_i = self._get_conflict_info(src_id, dst_id, r_rel, r_eid)
                if strongest_i is not None and strongest_i[0] == "excluded" and item_st != "excluded":
                    item = {
                        **item,
                        "evidence_state": "excluded",
                        "needs_review": True,
                        "review_reason": strongest_i[1],
                    }
                final_fresh.append(item)
                continue

            existing_lock = self._get_conflict_info(src_id, dst_id, r_rel, r_eid)
            if existing_lock is not None:
                # Only clear an edge-specific conflict lock when EVERY graphable endpoint returned a complete
                # non-truncated response AND EVERY graphable endpoint confirmed this exact transaction with
                # complete, verified 4-part evidence!
                # Shared pair-level locks stay locked unless `pair_can_clear` already cleared them above.
                all_seeds_confirmed = (
                    not incomplete_refresh
                    and len(graphable_seeds) > 0
                    and len(seeds_confirming_key.get(dkey) or set()) == len(graphable_seeds)
                    and r_eid not in invalid_raw_eids
                    and item_st == "verified"
                    and _has_complete_four_part_evidence(
                        item.get("claim"),
                        item.get("date"),
                        item.get("url"),
                        item.get("limit"),
                    )
                )
                if all_seeds_confirmed and r_eid:
                    self._clear_conflict(src_id, dst_id, r_rel, r_eid)
                remaining_lock = self._get_conflict_info(src_id, dst_id, r_rel, r_eid)
                if remaining_lock is None:
                    fwd_cache = {**item, "peer": item["target_node"], "outgoing": True}
                    rev_cache = {**item, "peer": item["source_node"], "outgoing": False}
                    recache_after_clear.append((src_id, dst_id, r_rel, True, r_eid, fwd_cache))
                    recache_after_clear.append((dst_id, src_id, r_rel, False, r_eid, rev_cache))
                else:
                    lock_state, lock_reason = remaining_lock
                    item = {
                        **item,
                        "evidence_state": lock_state,
                        "needs_review": True,
                        "review_reason": lock_reason,
                    }
            elif pair_can_clear:
                fwd_cache = {**item, "peer": item["target_node"], "outgoing": True}
                rev_cache = {**item, "peer": item["source_node"], "outgoing": False}
                recache_after_clear.append((src_id, dst_id, r_rel, True, r_eid, fwd_cache))
                recache_after_clear.append((dst_id, src_id, r_rel, False, r_eid, rev_cache))
            final_fresh.append(item)

        if recache_after_clear:
            self._cache_direct_edges(recache_after_clear, _utc_now(), observed_roots=set(graphable_seeds))

        self.last_refresh_contradictions = explicit_contradictions
        self.last_refresh_raw_edges = raw_observed_pair_edges
        return final_fresh, fetched_ok, incomplete_refresh

    def verify_edge_with_context(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        *,
        outgoing: bool | None = None,
        edge_id: str | None = None,
        force_refresh: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]] | None, bool]:
        """Verify a STRICTLY DIRECT 1-hop edge and return (matched_edge, all_fresh_edges_or_None, truncated).

        When `force_refresh=True` and online, checks strictly against the fresh upstream response(s)
        rather than trusting potentially obsolete cache rows.
        """
        root_id = _canonicalize_entity_id(root_id)
        peer_id = _canonicalize_entity_id(peer_id)
        eid = (edge_id or "").strip() or None
        if not root_id or not peer_id or root_id == peer_id:
            raise ValueError("Choose two distinct records for a direct connection.")

        def _matches(cand: dict[str, Any] | None) -> bool:
            if cand is None or not _safe_https_url(cand.get("url")):
                return False
            if "is_direct" in cand and cand.get("is_direct") is not True:
                return False
            if "hop" in cand:
                cand_hop = cand.get("hop")
                if type(cand_hop) is not int or cand_hop != 1:
                    return False
            src_id = (cand.get("source_node") or {}).get("id")
            dst_id = (cand.get("target_node") or {}).get("id")
            if {src_id, dst_id} != {root_id, peer_id}:
                return False
            if outgoing is True and not (src_id == root_id and dst_id == peer_id and cand.get("outgoing") is True):
                return False
            if outgoing is False and not (src_id == peer_id and dst_id == root_id and cand.get("outgoing") is False):
                return False
            if eid is not None and str(cand.get("edge_id") or "") != eid:
                return False
            return True

        if not force_refresh:
            cached = self.get_cached_direct_edge(root_id, peer_id, relation, outgoing=outgoing, edge_id=eid)
            if _matches(cached):
                return cached, None, False  # type: ignore[return-value]

        if self.api.offline:
            if force_refresh:
                cached = self.get_cached_direct_edge(root_id, peer_id, relation, outgoing=outgoing, edge_id=eid)
                if _matches(cached):
                    return {**cached, "from_cache_snapshot": True}, None, False  # type: ignore[misc]
            raise ValueError(
                "No direct connection exists between these two records. "
                "Pin each direct hop separately or save the multi-hop path instead."
            )

        # Fetch all fresh direct edges between (root_id, peer_id) for `relation` in BOTH directions once.
        all_fresh_pair, fetched_ok, any_truncated = self.fetch_fresh_direct_edges(
            root_id, peer_id, relation, outgoing=None
        )
        matched = [c for c in all_fresh_pair if _matches(c)]
        if len(matched) == 1:
            return matched[0], all_fresh_pair, any_truncated
        if len(matched) > 1:
            raise LiveEdgeAmbiguousError(
                "Multiple direct connections match these two records and relation; "
                "specify edge_id and transaction direction to select the exact record.",
                fresh_candidates=all_fresh_pair,
                truncated=any_truncated,
                explicit_contradictions=getattr(self, "last_refresh_contradictions", []),
            )
        if fetched_ok:
            raise LiveEdgeNotConfirmedError(
                "No direct connection exists between these two records in the latest public-record response. "
                "Pin each direct hop separately or save the multi-hop path instead.",
                fresh_candidates=all_fresh_pair,
                truncated=any_truncated,
                explicit_contradictions=getattr(self, "last_refresh_contradictions", []),
            )
        raise ValueError(
            "No direct connection exists between these two records. "
            "Pin each direct hop separately or save the multi-hop path instead."
        )

    def verify_edge(
        self,
        root_id: str,
        peer_id: str,
        relation: str,
        *,
        outgoing: bool | None = None,
        edge_id: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Verify a STRICTLY DIRECT 1-hop edge matching exact endpoints, direction, and edge_id."""
        matched, _, _ = self.verify_edge_with_context(
            root_id,
            peer_id,
            relation,
            outgoing=outgoing,
            edge_id=edge_id,
            force_refresh=force_refresh,
        )
        return matched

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
            from_id = _canonicalize_entity_id(_field(step, "from"))
            to_id = _canonicalize_entity_id(_field(step, "to"))
            rel = _field(step, "relation")
            step_eid = _field(step, "edge_id") or None
            step_outgoing = step.get("outgoing") if isinstance(step.get("outgoing"), bool) else None
            if not from_id or not to_id or not rel or from_id == to_id:
                raise ValueError("Each path step must specify distinct from/to records and a relation.")
            if idx == 0:
                from_node = self.get_node(from_id)
                visited_nodes.append(from_node)
                seen_ids.add(from_node["id"])
            else:
                if from_id != visited_nodes[-1]["id"]:
                    raise ValueError("Path hops must connect contiguously through each intermediate record.")
                from_node = visited_nodes[-1]
            if to_id in seen_ids:
                raise ValueError("Path hops must not loop back to an earlier record.")

            try:
                direct = self.verify_edge(
                    from_id,
                    to_id,
                    rel,
                    outgoing=step_outgoing,
                    edge_id=step_eid,
                    force_refresh=not self.api.offline,
                )
            except (LiveEdgeNotConfirmedError, LiveEdgeAmbiguousError, LiveApiUnavailable) as exc:
                exc.failed_step_index = idx  # type: ignore[attr-defined]
                exc.verified_steps_so_far = list(verified_steps)  # type: ignore[attr-defined]
                raise
            to_node = dict(direct["peer"])
            visited_nodes.append(to_node)
            seen_ids.add(to_node["id"])
            verified_steps.append(
                {
                    "edge_id": direct.get("edge_id"),
                    "edge_id_generated": bool(direct.get("edge_id_generated")),
                    "from": _slim_node(from_node),
                    "to": _slim_node(to_node),
                    "source_node": direct["source_node"],
                    "target_node": direct["target_node"],
                    "relation": direct["relation"],
                    "outgoing": bool(direct["outgoing"]),
                    "date": direct["date"],
                    "url": direct["url"],
                    "proof": direct.get("proof"),
                    "attributes": direct.get("attributes") or {},
                    "claim": direct.get("claim") or "",
                    "limit": direct.get("limit") or "",
                    "evidence_state": direct.get("evidence_state") or "verified",
                    **(
                        {"needs_review": True, "review_reason": direct.get("review_reason") or ""}
                        if direct.get("needs_review")
                        else {}
                    ),
                    **({"disputed": True} if direct.get("disputed") else {}),
                }
            )

        # Recheck EVERY step against live_conflict AFTER all steps have been verified so a conflict
        # discovered while verifying a later hop updates any earlier cached hop immediately!
        for stp in verified_steps:
            s_src = (stp.get("source_node") or {}).get("id") or ""
            s_dst = (stp.get("target_node") or {}).get("id") or ""
            s_rel = str(stp.get("relation") or "")
            s_eid = str(stp.get("edge_id") or "")
            cinfo = self._get_conflict_info(s_src, s_dst, s_rel, s_eid)
            if cinfo is not None:
                cur_stp_st = str(stp.get("evidence_state") or "").strip().lower()
                lock_st, lock_reason = cinfo
                if cur_stp_st != "excluded" or lock_st == "excluded":
                    stp["evidence_state"] = lock_st
                    stp["review_reason"] = lock_reason
                stp["needs_review"] = True

        chain_states = [str(s.get("evidence_state") or "possible").strip().lower() for s in verified_steps]
        if any(st in ("excluded", "rejected", "disproved") for st in chain_states):
            chain_ev_state = "excluded"
        elif any(st == "unconfirmed" or s.get("needs_review") or s.get("disputed") for st, s in zip(chain_states, verified_steps)):
            chain_ev_state = "unconfirmed"
        elif all(st == "verified" for st in chain_states):
            chain_ev_state = "verified"
        else:
            chain_ev_state = "possible"

        return {
            "start": _slim_node(visited_nodes[0]),
            "end": _slim_node(visited_nodes[-1]),
            "intermediates": [_slim_node(n) for n in visited_nodes[1:-1]],
            "steps": verified_steps,
            "evidence_state": chain_ev_state,
            **(
                {"needs_review": True}
                if any(s.get("needs_review") or s.get("disputed") for s in verified_steps)
                or chain_ev_state in ("excluded", "unconfirmed")
                else {}
            ),
        }

    def path(self, start: str, target: str) -> dict[str, Any]:
        start = _canonicalize_entity_id(start)
        target = _canonicalize_entity_id(target)
        if not start or not target or start == target:
            raise ValueError("Choose two different records.")
        left_resp = self.api.get_graph_neighborhood(start, depth=1, limit=150)
        _check_api_response(left_resp, max_default_depth=self.api.max_default_depth)
        # Validate response center identity BEFORE persisting ANY conflicts or cache evictions!
        self._validate_response_center(start, left_resp)
        # Persist adverse evidence from the first endpoint immediately before fetching the second!
        self._reconcile_and_lock_conflicts([left_resp])

        right_resp = self.api.get_graph_neighborhood(target, depth=1, limit=150)
        _check_api_response(right_resp, max_default_depth=self.api.max_default_depth)
        self._validate_response_center(target, right_resp)

        # Reconcile cross-endpoint conflicts BEFORE projecting or caching either neighborhood!
        self._reconcile_and_lock_conflicts([left_resp, right_resp])
        start_node, left_edges, left_meta = self._project_neighborhood(start, left_resp)
        end_node, right_edges, right_meta = self._project_neighborhood(target, right_resp)
        path_truncated = bool(left_meta.get("truncated")) or bool(right_meta.get("truncated"))

        def _sync_step_conflict(step: dict[str, Any]) -> dict[str, Any]:
            s_src = (step.get("source_node") or {}).get("id") or ""
            s_dst = (step.get("target_node") or {}).get("id") or ""
            s_rel = str(step.get("relation") or "")
            s_eid = str(step.get("edge_id") or "")
            cinfo = self._get_conflict_info(s_src, s_dst, s_rel, s_eid)
            if cinfo is None:
                return step
            cst, creason = cinfo
            cur_st = str(step.get("evidence_state") or "").strip().lower()
            eff_st = "excluded" if (cur_st == "excluded" or cst == "excluded") else cst
            eff_reason = step.get("review_reason") if (cur_st == "excluded" and cst != "excluded" and step.get("review_reason")) else creason
            return {
                **step,
                "evidence_state": eff_st,
                "needs_review": True,
                "review_reason": eff_reason,
            }

        def _edge_rank(e: dict[str, Any]) -> int:
            st = str(e.get("evidence_state") or "possible").strip().lower()
            if st in ("excluded", "rejected", "disproved"):
                return 0
            if st == "unconfirmed" or e.get("needs_review") or e.get("disputed"):
                return 1
            if st == "verified":
                return 3
            return 2

        def _best_by_peer(edges_list: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
            out: dict[str, dict[str, Any]] = {}
            for raw_e in edges_list:
                if not raw_e.get("is_direct"):
                    continue
                e = _sync_step_conflict(raw_e)
                pid = e["peer"]["id"]
                if pid not in out or _edge_rank(e) > _edge_rank(out[pid]):
                    out[pid] = e
            return out

        left_by_peer = _best_by_peer(left_edges)
        right_by_peer = _best_by_peer(right_edges)

        def _path_rank(step_list: list[dict[str, Any]]) -> int:
            if not step_list:
                return 0
            synced = [_sync_step_conflict(s) for s in step_list]
            states = [str(s.get("evidence_state") or "possible").strip().lower() for s in synced]
            if any(st in ("excluded", "rejected", "disproved") for st in states):
                return 0
            if any(st == "unconfirmed" or s.get("needs_review") or s.get("disputed") for st, s in zip(states, synced)):
                return 1
            if all(st == "verified" for st in states):
                return 3
            return 2

        steps: list[dict[str, Any]] = []
        hops_checked = 2
        direct_candidates: list[list[dict[str, Any]]] = []
        if target in left_by_peer:
            direct_candidates.append([left_by_peer[target]])
        if start in right_by_peer:
            rev_direct = right_by_peer[start]
            direct_candidates.append(
                [
                    {
                        **rev_direct,
                        "peer": _slim_node(end_node),
                        "outgoing": not rev_direct["outgoing"],
                    }
                ]
            )
        if direct_candidates:
            steps = max(direct_candidates, key=_path_rank)
        else:
            overlap = sorted(set(left_by_peer) & set(right_by_peer))
            if overlap:
                best_2hop: tuple[int, str, list[dict[str, Any]]] | None = None
                for mid in overlap:
                    step1 = left_by_peer[mid]
                    rev = right_by_peer[mid]
                    step2 = {
                        **rev,
                        "peer": _slim_node(end_node),
                        "outgoing": not rev["outgoing"],
                    }
                    cand_steps = [step1, step2]
                    rk = _path_rank(cand_steps)
                    if best_2hop is None or rk > best_2hop[0]:
                        best_2hop = (rk, mid, cand_steps)
                if best_2hop is not None:
                    steps = best_2hop[2]
            elif self.api.has_api_key:
                # 3-hop bounded expansion when an API key is configured, preferring verified hops
                all_candidates = sorted(
                    (
                        mid_id
                        for mid_id, e in left_by_peer.items()
                        if e["peer"]["kind"] in GRAPHABLE_KINDS
                    ),
                    key=lambda mid_id: (
                        -_edge_rank(left_by_peer[mid_id]),
                        mid_id,
                    ),
                )
                if len(all_candidates) > 6:
                    path_truncated = True
                candidates = all_candidates[:6]
                # Explore all <=6 candidate intermediate neighborhoods FIRST so every parallel transaction
                # alternative is preserved until ALL cross-neighborhood conflicts have been locked!
                sub_edges_by_mid: dict[str, list[dict[str, Any]]] = {}
                explored_bridges: list[tuple[str, str]] = []
                collected_sub_resps: list[dict[str, Any]] = []
                for mid_id in candidates:
                    sub_resp = self.api.get_graph_neighborhood(mid_id, depth=1, limit=60)
                    if sub_resp.get("status") == "invalid_payload":
                        raise LiveApiInvalidPayload(
                            str(sub_resp.get("error") or "Upstream intermediate graph neighborhood returned an invalid payload.")
                        )
                    if sub_resp["status"] != "ok":
                        path_truncated = True
                        continue
                    # Validate intermediate center identity BEFORE recording ANY conflicts or evictions!
                    self._validate_response_center(mid_id, sub_resp)
                    hops_checked = 3
                    collected_sub_resps.append(sub_resp)
                    # Reconcile ALL collected intermediate responses against each other AND left/right immediately!
                    self._reconcile_and_lock_conflicts([left_resp, right_resp, *collected_sub_resps])
                    _, sub_edges, sub_meta = self._project_neighborhood(mid_id, sub_resp)
                    if sub_meta.get("truncated"):
                        path_truncated = True
                    sub_edges_by_mid[mid_id] = sub_edges
                    sub_peers = {e["peer"]["id"] for e in sub_edges if e.get("is_direct")}
                    right_peers = {e["peer"]["id"] for e in right_edges if e.get("is_direct")}
                    for hop2_id in sorted(sub_peers & right_peers):
                        explored_bridges.append((mid_id, hop2_id))
                if explored_bridges:
                    # Recompute best surviving parallel edge per peer AFTER ALL conflicts are locked!
                    final_left_by_peer = _best_by_peer(left_edges)
                    final_right_by_peer = _best_by_peer(right_edges)
                    final_3hop_candidates: list[list[dict[str, Any]]] = []
                    for mid_id, hop2_id in explored_bridges:
                        final_sub_by_peer = _best_by_peer(sub_edges_by_mid[mid_id])
                        if mid_id not in final_left_by_peer or hop2_id not in final_sub_by_peer or hop2_id not in final_right_by_peer:
                            continue
                        rev = final_right_by_peer[hop2_id]
                        step3 = {
                            **rev,
                            "peer": _slim_node(end_node),
                            "outgoing": not rev["outgoing"],
                        }
                        final_3hop_candidates.append(
                            [
                                _sync_step_conflict(final_left_by_peer[mid_id]),
                                _sync_step_conflict(final_sub_by_peer[hop2_id]),
                                _sync_step_conflict(step3),
                            ]
                        )
                    if final_3hop_candidates:
                        steps = max(final_3hop_candidates, key=_path_rank)

        # Re-verify every returned step against current live_conflict locks BEFORE computing aggregate path_state!
        steps = [_sync_step_conflict(s) for s in steps]
        step_states = [str(s.get("evidence_state") or "possible").strip().lower() for s in steps]
        if not steps:
            path_state = None
        elif any(st in ("excluded", "rejected", "disproved") for st in step_states):
            path_state = "excluded"
        elif any(st == "unconfirmed" or s.get("needs_review") or s.get("disputed") for st, s in zip(step_states, steps)):
            path_state = "unconfirmed"
        elif all(st == "verified" for st in step_states):
            path_state = "verified"
        else:
            path_state = "possible"

        return {
            "start": start_node,
            "end": end_node,
            "steps": steps,
            "evidence_state": path_state,
            "mode": "live_public_api",
            "max_hops_checked": hops_checked,
            "max_hops_configured": 3 if self.api.has_api_key else 2,
            "truncated": path_truncated,
            "upgrade_hint": None if (steps or self.api.has_api_key) else UPGRADE_CALLOUT,
        }

    def respond(self, body: dict[str, Any]) -> dict[str, Any]:
        offset = body.get("offset", 0)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Invalid page.")
        action = _field(body, "action")
        if action == "info":
            return self.info()
        if action == "starting_points":
            return self.starting_points()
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
