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
from sources.live_api import LiveCongressApiClient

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
    demonstration_only = False
    fictional_warning: str | None = None
    data_origin = "real_public_records"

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
        client = api_client or LiveCongressApiClient(offline=not allow_live)
        mode = "live_api" if allow_live and not client.offline else "offline"
        ent_resp = client.get_entity(canonical_id)
        nbr_resp = client.get_graph_neighborhood(canonical_id, depth=1, limit=100)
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
                "counts": None,  # missing != 0
                "error": ent_resp.get("error") or nbr_resp.get("error"),
            }
        entity_payload = _unwrap_api_data(ent_resp.get("data"))
        nbr_payload = _unwrap_api_data(nbr_resp.get("data"))
        upstream_error = ent_resp.get("error") or nbr_resp.get("error")
        if isinstance(nbr_payload, dict) and isinstance(nbr_payload.get("stats"), dict) and isinstance(nbr_payload["stats"].get("truncated"), bool):
            upstream_truncated = nbr_payload["stats"]["truncated"]
        if isinstance(nbr_payload, dict) and isinstance(nbr_payload.get("edges"), list):
            raw_edges = nbr_payload["edges"]
        elif isinstance(entity_payload, dict) and isinstance(entity_payload.get("edges"), list):
            raw_edges = entity_payload["edges"]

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
            "counts": None,  # missing != 0
            "error": upstream_error or "Response omitted an `edges` list; refusing to fabricate zero counts.",
        }

    verified_edges: list[dict[str, Any]] = []
    uncertain_edges: list[dict[str, Any]] = []
    excluded_edges: list[dict[str, Any]] = []
    fictional_edges: list[dict[str, Any]] = []
    normalized_edges: list[dict[str, Any]] = []
    rejected_incomplete = 0

    for edge in raw_edges:
        if not isinstance(edge, dict):
            rejected_incomplete += 1
            continue
        state = str(edge.get("state") or "candidate").strip().lower()
        source_url = str(edge.get("source_url") or "").strip()
        what = str(edge.get("connection_what") or "").strip()
        when = str(edge.get("connection_when") or "").strip()
        scope = str(edge.get("conclusion_scope") or NON_CAUSALITY_NOTICE).strip()
        # Enforce full 4-question edge proof on every admitted edge
        if not source_url.startswith("https://") or not what or not when or not scope:
            rejected_incomplete += 1
            continue

        if demonstration_only:
            ev_state = "fictional_example"
        elif state == "verified":
            ev_state = "verified"
        elif state == "excluded":
            ev_state = "excluded"
        else:
            ev_state = "uncertain_unverified"

        norm = {
            "edge_id": edge.get("edge_id") or edge.get("id"),
            "type": edge.get("type"),
            "source": edge.get("source"),
            "target": edge.get("target"),
            "evidence_state": ev_state,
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
        "counts": {
            "total_edges": len(normalized_edges),
            "verified_edges": len(verified_edges),
            "uncertain_edges": len(uncertain_edges),
            "excluded_edges": len(excluded_edges),
            "fictional_edges": len(fictional_edges),
            "rejected_incomplete_edges": rejected_incomplete,
            "truncated": upstream_truncated,
        },
        "coverage_truncated": upstream_truncated,
        "error": upstream_error,
    }


def run_local_pcard_screening(
    file_path: Path,
    *,
    layout: str = "standard",
    accounting_mode: str = "none",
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
