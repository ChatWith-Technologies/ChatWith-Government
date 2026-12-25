"""Two End-to-End Real Civic Investigation Workflows (Zero AI Subscription Required).

Workflow A — Bill -> Lobbying -> Verified PAC -> Contributions -> Votes:
  Reads live `https://chatwithcongress.com/api/v1/*` (handling the live `{data: {...}}`
  envelope), OR a verified offline fixture bundle (supporting BOTH the live API envelope
  shape and the shipped `bill_lobbying_pac` InvestigationRunner fixture shape).
  Enforces the 4-question edge proof (`connection_what`, `connection_when`, `https://`
  `source_url`, `conclusion_scope`), keeps `verified` / `uncertain_unverified` / `excluded`
  links strictly separated, preserves `missing != 0` (never fabricating 0 when upstream
  omits edges), and attaches explicit non-causality framing.

Workflow B — Offline Local County/City P-Card BYOD Screening + Optional Live Entity Lookup:
  Runs strictly local P-card screening via `research/byod.py` (never uploading private
  files, cardholder names, or PANs). When `--lookup-live` is explicitly requested,
  queries `https://chatwithcongress.com/api/v1/search` using ONLY sanitized public
  vendor names from flagged findings and properly unwraps `{data: {results: [...]}}`.
"""

from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from investigations.runner import InvestigationRunner
from research.byod import PrivateBYODWorkspace
from sources.live_api import (
    LiveCongressApiClient,
    _canonical_relation_group,
    canonical_edge_id,
    canonicalize_entity_id,
    is_valid_evidence_date,
    is_valid_evidence_url,
    reconcile_raw_edges,
)

NON_CAUSALITY_NOTICE = (
    "Documented lobbying disclosures, reviewed PAC-to-client identity links, "
    "campaign contributions, and roll-call votes record public filings and dates only. "
    "Overlap in timing or entities does NOT establish causation, motive, or quid pro quo."
)

_PAN_OR_SSN_RE = re.compile(r"(?:\b\d{3}-\d{2}-\d{4}\b|(?<!\d)(?:\d[ -]?){13,19}(?!\d))")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.\-])?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_public_vendor_name(raw: str) -> str | None:
    """Return a strictly public-safe vendor label suitable for optional live search."""
    if not isinstance(raw, str):
        return None
    cleaned = _PHONE_RE.sub("", _EMAIL_RE.sub("", _PAN_OR_SSN_RE.sub("", raw))).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) < 3:
        return None
    return cleaned[:100]


def _unwrap_api_data(payload: Any) -> dict[str, Any] | None:
    """Unwrap ChatWithCongress `/api/v1/*` `{data: {...}}` envelope cleanly."""
    if not isinstance(payload, dict):
        return None
    inner = payload.get("data")
    if isinstance(inner, dict):
        return inner
    return payload


def _extract_search_results(payload: Any) -> list[dict[str, Any]] | None:
    """Extract results list from `/api/v1/search` (supports both wrapped `{data:{results}}` and direct `{results}`)."""
    unwrapped = _unwrap_api_data(payload)
    if not isinstance(unwrapped, dict):
        return None
    for key in ("results", "items", "entities"):
        val = unwrapped.get(key)
        if isinstance(val, list):
            return val
    return None


def _extract_edges_from_runner_sample(bundle: dict[str, Any], canonical_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run the shipped `bill_lobbying_pac` fixture format through InvestigationRunner and project 4-question edges."""
    runner = InvestigationRunner()
    res = runner.run(
        "bill_lobbying_pac",
        bundle,
        investigation_id=f"offline-{canonical_id.replace(':', '-')}",
        question=bundle.get("question"),
    )
    graph_dict = res.graph.to_dict()
    projected: list[dict[str, Any]] = []
    for edge in graph_dict.get("edges", []):
        if not isinstance(edge, dict):
            continue
        state_raw = str(edge.get("state") or "possible").strip().lower()
        if state_raw == "confirmed":
            norm_state = "verified"
        elif state_raw == "excluded":
            norm_state = "excluded"
        else:
            norm_state = "candidate"
        urls = [u for u in (edge.get("evidence_urls") or []) if isinstance(u, str) and u.startswith("https://")]
        raw_url = edge.get("source_record_url") or edge.get("source_url")
        source_url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip().startswith("https://") else (urls[0] if urls else "")
        what = str(edge.get("connection_what") or edge.get("reason") or edge.get("label") or edge.get("edge_kind") or edge.get("edge_type") or "").strip()
        when = str(edge.get("connection_when") or edge.get("valid_from") or edge.get("event_date") or "").strip()
        scope = str(edge.get("conclusion_scope") or NON_CAUSALITY_NOTICE).strip()
        projected.append(
            {
                "edge_id": edge.get("edge_id") or edge.get("id"),
                "type": edge.get("edge_kind") or edge.get("edge_type"),
                "source": edge.get("source_id"),
                "target": edge.get("target_id"),
                "state": norm_state,
                "connection_what": what,
                "connection_when": when,
                "source_url": source_url,
                "conclusion_scope": scope,
                "attributes": {
                    "confidence": edge.get("confidence"),
                    "view": edge.get("view"),
                    "receipt_sha256": edge.get("receipt_sha256"),
                    "polarity": edge.get("polarity"),
                },
            }
        )
    bill_info = dict(bundle.get("bill") or {})
    bill_info["replay_sha256"] = res.replay_bundle.get("bundle_sha256")
    return bill_info, projected


def _is_fictional_bundle(bundle: dict[str, Any]) -> bool:
    if not isinstance(bundle, dict):
        return False
    origin = str(bundle.get("data_origin") or "").strip().lower()
    if origin in ("fictional_example", "fictional", "demo", "synthetic"):
        return True
    if bundle.get("demonstration_only") is True or bool(bundle.get("fictional_warning")):
        return True
    return False


def run_bill_to_lobbying_investigation(
    bill_id: str,
    *,
    allow_live: bool = True,
    allow_demo: bool = False,
    api_client: LiveCongressApiClient | None = None,
    fixture_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Trace Bill -> Lobbying -> Verified PAC -> Contributions -> Votes with 4-question evidence on every edge.

    Fictional demonstration bundles (`data_origin == 'fictional_example'`) are rejected
    unless `allow_demo=True`, and even under `allow_demo=True` their edges are NEVER
    labeled `verified` (they carry `evidence_state='fictional_example'` and
    `demonstration_only=True`).
    """
    clean_bill = (bill_id or "").strip().lower()
    if not clean_bill:
        raise ValueError("bill_id must be non-empty (e.g. 'bill:119-hr-1' or '119-hr-1')")
    canonical_id = clean_bill if clean_bill.startswith("bill:") else f"bill:{clean_bill}"
    checked_at = _utc_now()

    raw_edges: list[Any] | None = None
    entity_payload: Any = None
    upstream_error: str | None = None
    upstream_truncated: bool | None = None
    nbr_resp_ok = False
    demonstration_only = False
    fictional_warning: str | None = None
    data_origin = "real_public_records"
    client: LiveCongressApiClient | None = api_client

    if fixture_bundle is not None:
        is_fictional = _is_fictional_bundle(fixture_bundle)
        if is_fictional:
            if not allow_demo:
                raise ValueError(
                    "Fictional demonstration fixture is isolated behind --demo (allow_demo=True). "
                    "Use a real public-records snapshot or live API for real investigations."
                )
            demonstration_only = True
            data_origin = "fictional_example"
            fictional_warning = str(
                fixture_bundle.get("fictional_warning")
                or "FICTIONAL DEMONSTRATION ONLY — synthetic records; must never be cited as real government evidence."
            )
            mode = "offline_fictional_demo"
        else:
            mode = "offline_verified_fixture"
            if isinstance(fixture_bundle, dict) and isinstance(fixture_bundle.get("data_origin"), str):
                data_origin = fixture_bundle["data_origin"]

        if isinstance(fixture_bundle, dict) and "bill" in fixture_bundle and (
            "lobbying_filings" in fixture_bundle or "pac_links" in fixture_bundle
        ):
            entity_payload, raw_edges = _extract_edges_from_runner_sample(fixture_bundle, canonical_id)
        elif isinstance(fixture_bundle, dict):
            entity_payload = _unwrap_api_data(fixture_bundle.get("entity"))
            nbr = _unwrap_api_data(fixture_bundle.get("neighborhood"))
            if isinstance(nbr, dict) and isinstance(nbr.get("stats"), dict) and isinstance(nbr["stats"].get("truncated"), bool):
                upstream_truncated = nbr["stats"]["truncated"]
            if isinstance(nbr, dict) and isinstance(nbr.get("edges"), list):
                raw_edges = nbr["edges"]
            elif isinstance(entity_payload, dict) and isinstance(entity_payload.get("edges"), list):
                raw_edges = entity_payload["edges"]
            elif isinstance(fixture_bundle.get("edges"), list):
                raw_edges = fixture_bundle["edges"]
    else:
        if not allow_live or (api_client is not None and getattr(api_client, "offline", False)):
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": "offline",
                "data_origin": data_origin,
                "demonstration_only": False,
                "fictional_warning": None,
                "status": "offline",
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": None,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,  # missing != 0
                "error": "Offline mode active and no local fixture bundle was supplied; zero outbound API requests were sent.",
            }
        client = api_client or LiveCongressApiClient(offline=False)
        mode = "live_api"
        ent_resp = client.get_entity(canonical_id)
        nbr_resp = client.get_graph_neighborhood(canonical_id, depth=1, limit=100)
        if ent_resp["status"] == "invalid_payload" or nbr_resp["status"] == "invalid_payload":
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": mode,
                "data_origin": data_origin,
                "demonstration_only": False,
                "fictional_warning": None,
                "status": "invalid_payload",
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": None,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,  # missing != 0
                "error": ent_resp.get("error") or nbr_resp.get("error") or "Upstream returned a null or malformed payload.",
            }
        if ent_resp["status"] != "ok" and nbr_resp["status"] != "ok":
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": mode,
                "data_origin": data_origin,
                "demonstration_only": False,
                "fictional_warning": None,
                "status": ent_resp["status"],
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": None,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,  # missing != 0
                "error": ent_resp.get("error") or nbr_resp.get("error"),
            }
        entity_payload = _unwrap_api_data(ent_resp.get("data"))
        nbr_payload = _unwrap_api_data(nbr_resp.get("data"))
        if ent_resp["status"] == "ok" and not isinstance(entity_payload, dict):
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": mode,
                "data_origin": data_origin,
                "demonstration_only": False,
                "fictional_warning": None,
                "status": "invalid_payload",
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": None,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,
                "error": "Upstream entity response returned a null or non-object payload.",
            }
        if nbr_resp["status"] == "ok" and not isinstance(nbr_payload, dict):
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": mode,
                "data_origin": data_origin,
                "demonstration_only": False,
                "fictional_warning": None,
                "status": "invalid_payload",
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": None,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,
                "error": "Upstream neighborhood response returned a null or non-object payload.",
            }
        upstream_error = ent_resp.get("error") or nbr_resp.get("error")
        nbr_resp_ok = nbr_resp["status"] == "ok" and isinstance(nbr_payload, dict)
        if nbr_resp_ok:
            if isinstance(nbr_payload.get("stats"), dict) and isinstance(nbr_payload["stats"].get("truncated"), bool):
                upstream_truncated = nbr_payload["stats"]["truncated"]
            elif isinstance(nbr_resp.get("response_truncated"), bool):
                upstream_truncated = nbr_resp["response_truncated"]
        if isinstance(nbr_payload, dict) and isinstance(nbr_payload.get("edges"), list):
            raw_edges = nbr_payload["edges"]
        elif isinstance(entity_payload, dict) and isinstance(entity_payload.get("edges"), list):
            raw_edges = entity_payload["edges"]

    # Confirm returned bill identity and neighborhood center match the requested bill (never attribute another bill).
    if isinstance(entity_payload, dict):
        raw_ent_id = entity_payload.get("entity_id") if isinstance(entity_payload.get("entity_id"), str) else entity_payload.get("id")
        ent_canon = canonicalize_entity_id(raw_ent_id) if isinstance(raw_ent_id, str) else ""
        if (mode == "live_api" and not demonstration_only and not ent_canon) or (
            raw_ent_id is not None and ent_canon != canonical_id
        ):
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": mode,
                "data_origin": data_origin,
                "demonstration_only": demonstration_only,
                "fictional_warning": fictional_warning,
                "status": "invalid_payload",
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": None,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,
                "error": f"Upstream entity identity {raw_ent_id!r} was missing or did not match requested {canonical_id!r}.",
            }
    if not demonstration_only and mode == "live_api" and isinstance(nbr_payload, dict):
        center_obj = nbr_payload.get("center")
        raw_center_id = center_obj.get("id") if isinstance(center_obj, dict) else None
        center_canon = canonicalize_entity_id(raw_center_id) if isinstance(raw_center_id, str) else ""
        if not center_canon or center_canon != canonical_id:
            return {
                "workflow": "bill_to_lobbying_pac_votes",
                "bill_id": canonical_id,
                "mode": mode,
                "data_origin": data_origin,
                "demonstration_only": demonstration_only,
                "fictional_warning": fictional_warning,
                "status": "invalid_payload",
                "checked_at": checked_at,
                "ai_subscription_required": False,
                "non_causality_notice": NON_CAUSALITY_NOTICE,
                "bill": entity_payload,
                "edges": [],
                "verified_edges": [],
                "uncertain_edges": [],
                "excluded_edges": [],
                "fictional_edges": [],
                "indirect_edges": [],
                "counts": None,
                "error": f"Upstream graph center {raw_center_id!r} was missing or did not match requested {canonical_id!r}.",
            }

    # Never fabricate 0 edges when the response shape omitted `edges`!
    if raw_edges is None:
        return {
            "workflow": "bill_to_lobbying_pac_votes",
            "bill_id": canonical_id,
            "mode": mode,
            "data_origin": data_origin,
            "demonstration_only": demonstration_only,
            "fictional_warning": fictional_warning,
            "status": "invalid_payload",
            "checked_at": checked_at,
            "ai_subscription_required": False,
            "non_causality_notice": NON_CAUSALITY_NOTICE,
            "bill": entity_payload,
            "edges": [],
            "verified_edges": [],
            "uncertain_edges": [],
            "excluded_edges": [],
            "fictional_edges": [],
            "indirect_edges": [],
            "counts": None,  # missing != 0
            "error": upstream_error or "Response omitted an `edges` list; refusing to fabricate zero counts.",
        }

    verified_edges: list[dict[str, Any]] = []
    uncertain_edges: list[dict[str, Any]] = []
    excluded_edges: list[dict[str, Any]] = []
    fictional_edges: list[dict[str, Any]] = []
    indirect_edges: list[dict[str, Any]] = []
    normalized_edges: list[dict[str, Any]] = []
    rejected_incomplete = 0
    rejected_unrelated = 0

    reconciled_edges = reconcile_raw_edges(raw_edges) if not demonstration_only else raw_edges
    conflict_lookup = getattr(client, "_conflict_lookup", None) if (client is not None and not demonstration_only) else None
    sync_observed = getattr(client, "_sync_observed_edges", None) if (client is not None and not demonstration_only) else None
    conflict_recorder = getattr(client, "_conflict_recorder", None) if (client is not None and not demonstration_only) else None

    # Record any newly discovered adverse evidence, direction reversals, downgrades, confirmed removals,
    # or receipt updates into the shared live_conflict/cache store BEFORE URL filtering (only after
    # response identity has already been verified!) so Ask -> Explore/CaseFiles stays in complete sync.
    # Only a successful, complete neighborhood response (`nbr_resp_ok`) may confirm removals (never fallback entity edges!).
    if mode == "live_api" and not demonstration_only:
        if callable(sync_observed):
            ask_is_truncated = (
                (bool(upstream_truncated) if upstream_truncated is not None else (len(raw_edges) >= 100))
                if nbr_resp_ok
                else True
            )
            sync_observed(
                raw_edges,
                queried_root=(canonical_id if nbr_resp_ok else None),
                is_truncated=ask_is_truncated,
            )
        elif callable(conflict_recorder):
            excl_rec = frozenset({"excluded", "rejected", "disproved"})
            for r_edge in reconciled_edges:
                if not isinstance(r_edge, dict):
                    continue
                r_src = canonicalize_entity_id(r_edge.get("source")) if isinstance(r_edge.get("source"), str) else ""
                r_dst = canonicalize_entity_id(r_edge.get("target")) if isinstance(r_edge.get("target"), str) else ""
                if not r_src or not r_dst or r_src == r_dst:
                    continue
                r_st = str(r_edge.get("state") or "").strip().lower()
                r_hop = r_edge.get("hop")
                r_ind = (
                    r_edge.get("is_direct") is False
                    or bool(r_edge.get("directness_contradicted"))
                    or (type(r_hop) is int and r_hop >= 2 and not r_edge.get("_client_expansion_hop"))
                )
                r_excl = r_st in excl_rec
                r_adv = r_excl or r_st == "unconfirmed" or bool(r_edge.get("disputed") or r_edge.get("needs_review") or r_edge.get("conflict")) or r_ind
                if r_adv:
                    r_eid_raw = r_edge.get("edge_id") if isinstance(r_edge.get("edge_id"), str) else r_edge.get("id")
                    r_eid = r_eid_raw.strip() if isinstance(r_eid_raw, str) else ""
                    r_rel = _canonical_relation_group(r_edge.get("type"))
                    r_res = "excluded" if r_excl else "unconfirmed"
                    r_reason = str(
                        r_edge.get("review_reason")
                        or (
                            "Transaction marked excluded/rejected/disproved by upstream record."
                            if r_excl
                            else "Conflicting, indirect, or unconfirmed evidence returned by upstream record; human review required."
                        )
                    )
                    conflict_recorder(r_src, r_dst, r_rel, r_eid, r_res, r_reason)
    for edge in reconciled_edges:
        if not isinstance(edge, dict):
            rejected_incomplete += 1
            continue
        state = str(edge.get("state") or "candidate").strip().lower()
        is_disputed = bool(edge.get("disputed") or edge.get("needs_review") or edge.get("conflict"))
        source_url = str(edge.get("source_url") or "").strip() if isinstance(edge.get("source_url"), str) else ""
        what = str(edge.get("connection_what") or "").strip() if isinstance(edge.get("connection_what"), str) else ""
        when = str(edge.get("connection_when") or "").strip() if isinstance(edge.get("connection_when"), str) else ""
        raw_scope = str(edge.get("conclusion_scope") or "").strip() if isinstance(edge.get("conclusion_scope"), str) else ""
        scope = raw_scope or ("" if state == "verified" else NON_CAUSALITY_NOTICE)
        # Enforce unified 4-part evidence standard (complete global HTTPS URL, valid date/period, claim, conclusion limits)
        if (
            not is_valid_evidence_url(source_url)
            or not what
            or not is_valid_evidence_date(when)
            or not scope
        ):
            rejected_incomplete += 1
            continue

        raw_src = edge.get("source")
        raw_dst = edge.get("target")
        esrc = canonicalize_entity_id(raw_src) if isinstance(raw_src, str) else ""
        edst = canonicalize_entity_id(raw_dst) if isinstance(raw_dst, str) else ""
        # Apply persistent active conflict/exclusion locks (shared with Explore & CaseFiles) using the
        # exact same canonical explicit-or-generated edge_id built from the ORIGINAL normalized receipt
        # (`raw_scope`, BEFORE substituting explanatory fallback text)!
        canon_eid, canon_eid_generated = canonical_edge_id(
            {
                **edge,
                "source": esrc,
                "target": edst,
                "connection_what": what,
                "connection_when": when,
                "source_url": source_url,
                "conclusion_scope": raw_scope,
            }
        )
        if callable(conflict_lookup) and esrc and edst:
            rel_grp = _canonical_relation_group(edge.get("type"))
            cinfo = conflict_lookup(esrc, edst, rel_grp, canon_eid)
            if cinfo is not None:
                c_st = str(cinfo[0] or "unconfirmed").strip().lower()
                if c_st in ("excluded", "rejected", "disproved"):
                    state = "excluded"
                elif state not in ("excluded", "rejected", "disproved"):
                    state = "unconfirmed"
                is_disputed = True
        if "hop" in edge:
            raw_hop = edge.get("hop")
            if type(raw_hop) is not int or raw_hop < 1:
                rejected_incomplete += 1
                continue
            hop_num = raw_hop
        else:
            hop_num = 1
        if "is_direct" in edge and type(edge.get("is_direct")) is not bool:
            rejected_incomplete += 1
            continue
        is_explicit_indirect = edge.get("is_direct") is False
        touches_bill = canonical_id.lower() in (esrc.lower(), edst.lower())

        # Always keep hop >= 2 OR is_direct=False edges out of direct bill evidence, even if an endpoint matches the bill.
        if not demonstration_only and (hop_num >= 2 or is_explicit_indirect):
            if not esrc or not edst or esrc == edst:
                rejected_incomplete += 1
                continue
            indirect_edges.append(
                {
                    "edge_id": canon_eid,
                    "edge_id_generated": canon_eid_generated,
                    "type": edge.get("type"),
                    "source": esrc,
                    "target": edst,
                    "hop": hop_num,
                    "is_direct": False,
                    "evidence_state": (
                        "excluded"
                        if state in ("excluded", "rejected", "disproved")
                        else ("verified" if (state == "verified" and not is_disputed) else "uncertain_unverified")
                    ),
                    "needs_review": is_disputed,
                    "disputed": bool(edge.get("disputed")),
                    "connection_what": what,
                    "connection_when": when,
                    "source_url": source_url,
                    "conclusion_scope": scope,
                    "attributes": edge.get("attributes") or {},
                }
            )
            continue

        # On live API queries, direct hop-1 edges MUST connect two DISTINCT endpoints touching the requested bill;
        # self-loops (bill -> bill) and unrelated edges (pointing to another bill) are rejected rather than misattributed.
        if mode == "live_api" and not demonstration_only:
            if not esrc or not edst or esrc == edst:
                rejected_incomplete += 1
                continue
            if not touches_bill:
                rejected_unrelated += 1
                continue

        if demonstration_only:
            ev_state = "fictional_example"
        elif state in ("excluded", "rejected", "disproved"):
            ev_state = "excluded"
        elif is_disputed:
            ev_state = "uncertain_unverified"
        elif state == "verified":
            ev_state = "verified"
        else:
            ev_state = "uncertain_unverified"

        norm = {
            "edge_id": canon_eid,
            "edge_id_generated": canon_eid_generated,
            "type": edge.get("type"),
            "source": esrc or edge.get("source"),
            "target": edst or edge.get("target"),
            "hop": 1,
            "is_direct": True,
            "evidence_state": ev_state,
            "needs_review": is_disputed,
            "disputed": bool(edge.get("disputed")),
            "demonstration_only": demonstration_only,
            "connection_what": what,
            "connection_when": when,
            "source_url": source_url,
            "conclusion_scope": scope,
            "attributes": edge.get("attributes") or {},
        }
        normalized_edges.append(norm)
        if ev_state == "fictional_example":
            fictional_edges.append(norm)
        elif ev_state == "verified":
            verified_edges.append(norm)
        elif ev_state == "excluded":
            excluded_edges.append(norm)
        else:
            uncertain_edges.append(norm)

    return {
        "workflow": "bill_to_lobbying_pac_votes",
        "bill_id": canonical_id,
        "mode": mode,
        "data_origin": data_origin,
        "demonstration_only": demonstration_only,
        "fictional_warning": fictional_warning,
        "status": "ok" if not upstream_error else "partial",
        "checked_at": checked_at,
        "ai_subscription_required": False,
        "non_causality_notice": NON_CAUSALITY_NOTICE,
        "bill": entity_payload,
        "edges": normalized_edges,
        "verified_edges": verified_edges,
        "uncertain_edges": uncertain_edges,
        "excluded_edges": excluded_edges,
        "fictional_edges": fictional_edges,
        "indirect_edges": indirect_edges,
        "counts": {
            "total_edges": len(normalized_edges),
            "verified_edges": len(verified_edges),
            "uncertain_edges": len(uncertain_edges),
            "excluded_edges": len(excluded_edges),
            "fictional_edges": len(fictional_edges),
            "indirect_edges": len(indirect_edges),
            "rejected_incomplete_edges": rejected_incomplete,
            "rejected_unrelated_edges": rejected_unrelated,
            "truncated": upstream_truncated,
        },
        "coverage_truncated": upstream_truncated,
        "error": upstream_error,
    }


def run_local_pcard_screening(
    file_path: Path,
    *,
    layout: str = "standard",
    accounting_mode: str | None = None,
    lookup_live: bool = False,
    max_live_lookups: int = 10,
    api_client: LiveCongressApiClient | None = None,
) -> dict[str, Any]:
    """Run offline-first local P-card BYOD screening with optional sanitized live entity lookup.

    Private source files, cardholder names, and card/account numbers NEVER leave the
    local machine. Only explicitly requested, PII-scrubbed vendor names are queried
    against `/api/v1/search`.
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Local P-card file not found: {path}")

    checked_at = _utc_now()
    eff_layout = None if layout == "standard" else layout
    with tempfile.TemporaryDirectory(prefix="cw_local_pcard_") as tmp_dir:
        ws = PrivateBYODWorkspace(Path(tmp_dir), workspace_id="local_screen")
        doc = ws.ingest_file(path)
        byod_report = ws.screen_spending_rows(
            doc.doc_id,
            layout=eff_layout,
            accounting_mode=accounting_mode,
        )
    findings = byod_report.get("findings") if isinstance(byod_report, dict) else []

    candidate_vendors: list[str] = []
    seen: set[str] = set()
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        for key in ("vendor", "vendor_name", "merchant", "entity_name"):
            raw_v = finding.get(key)
            clean_v = _sanitize_public_vendor_name(raw_v) if isinstance(raw_v, str) else None
            if clean_v and clean_v.upper() not in seen:
                seen.add(clean_v.upper())
                candidate_vendors.append(clean_v)
        metrics = finding.get("metrics") if isinstance(finding.get("metrics"), dict) else {}
        combined_leads = list(finding.get("leads") or []) + list(metrics.get("leads") or [])
        for lead in combined_leads:
            if not isinstance(lead, dict):
                continue
            for key in ("vendor", "vendor_name", "merchant"):
                raw_v = lead.get(key)
                clean_v = _sanitize_public_vendor_name(raw_v) if isinstance(raw_v, str) else None
                if clean_v and clean_v.upper() not in seen:
                    seen.add(clean_v.upper())
                    candidate_vendors.append(clean_v)

    live_lookups: list[dict[str, Any]] = []
    if lookup_live:
        client = api_client or LiveCongressApiClient(offline=False)
        for vendor_name in candidate_vendors[: max(0, int(max_live_lookups))]:
            resp = client.search(vendor_name, limit=5)
            matches = _extract_search_results(resp.get("data")) if resp["status"] == "ok" else None
            live_lookups.append(
                {
                    "queried_vendor_name": vendor_name,
                    "status": resp["status"],
                    "checked_at": resp["checked_at"],
                    "request_url": resp["request_url"],
                    "matches": matches,
                    "error": resp.get("error"),
                }
            )

    return {
        "workflow": "local_pcard_byod_screening",
        "checked_at": checked_at,
        "ai_subscription_required": False,
        "private_file_stayed_local": True,
        "lookup_live_enabled": bool(lookup_live),
        "sanitized_vendor_queries_sent": [x["queried_vendor_name"] for x in live_lookups],
        "local_report": byod_report,
        "live_entity_lookups": live_lookups,
    }


def load_fixture_json(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
