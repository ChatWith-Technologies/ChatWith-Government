"""Local persistent state for Notebooks, Bookmarks, Watches, Change Inbox, PRR Tracker, and Comparisons."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from commons.queue import CommonsReviewQueue
from engine.runtime.runner import utc_now_iso
from evidence.ledger import RecordsRequestTracker
from evidence.models import RelationshipState
from evidence.reconcile_pac_lda import OrganizationPairComparison, filter_comparisons
from evidence.replay import verify_replay_bundle
from graph.analytics import compute_centrality_and_communities
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationResult, InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE
from research.byod import PrivateBYODWorkspace
from research.engine import AutonomousInvestigationEngine
from research.llm import OfflineDeterministicBackend, describe_backend, is_remote_backend
from research.persistent import PersistentInvestigationStore
from sources.connectors import LIVE_FIELDS, fetch_source
from sources.indexer import LocalSourceIndex
from sources.library import SourceLibrary
from sources.live_api import LiveCongressApiClient


def _default_sample_comparisons() -> list[OrganizationPairComparison]:
    """Redistributable fictional comparison pairs mirroring the public Possible/Verified/Set aside/All workflow."""
    return [
        OrganizationPairComparison(
            fec_committee_id="C00900001",
            lda_client_native_id="401001:1001",
            state=RelationshipState.CONFIRMED,
            evidence_class="A_LD203_PACNAME",
            reason="Self-filed LDA registrant listed this PAC on LD-203 and FEC Form 1 connected org matches.",
            fec_committee_name="Cascade Aerospace Employees PAC",
            connected_org_text="Cascade Aerospace Systems Inc.",
            fec_state="WA",
            lda_client_name="Cascade Aerospace Systems Inc.",
            lda_client_state="WA",
            self_filed=True,
            evidence_urls=("https://www.fec.gov/data/committee/C00900001/", "https://lda.senate.gov/api/v1/filings/LDA-2025-Q1-001/"),
            review_date="2026-11-10",
            db_applied_date="2026-11-28",
        ),
        OrganizationPairComparison(
            fec_committee_id="C00900002",
            lda_client_native_id="401002:1002",
            state=RelationshipState.POSSIBLE,
            evidence_class="C_NAME_ONLY",
            reason="Exact normalized name only (filed by an outside lobbying firm; no LD-203 confirmation).",
            fec_committee_name="Northstar Consulting Good Government Committee",
            connected_org_text="Northstar Consulting LLC",
            fec_state="OH",
            lda_client_name="Northstar Consulting LLC",
            lda_client_state="OH",
            self_filed=False,
            evidence_urls=("https://www.fec.gov/data/committee/C00900002/", "https://lda.senate.gov/api/v1/filings/LDA-2025-Q1-002/"),
            review_date="2026-11-10",
            db_applied_date="2026-11-28",
        ),
        OrganizationPairComparison(
            fec_committee_id="C00900002",
            lda_client_native_id="401003:1003",
            state=RelationshipState.EXCLUDED,
            evidence_class="R_DISTINCT_ENTITY",
            reason="Distinct EINs and state registrations; Northstar Technology Inc. is unrelated to Northstar Consulting LLC.",
            fec_committee_name="Northstar Consulting Good Government Committee",
            connected_org_text="Northstar Consulting LLC",
            fec_state="OH",
            lda_client_name="Northstar Technology Inc.",
            lda_client_state="OH",
            self_filed=False,
            evidence_urls=("https://www.fec.gov/data/committee/C00900002/",),
            review_date="2026-11-10",
            db_applied_date="2026-11-28",
        ),
    ]


class LocalAppState:
    """Unified in-process + local-disk state backing the Web App, Read-Only API, and CLI."""

    def __init__(
        self,
        data_dir: Path,
        *,
        allow_demo: bool = False,
        api_base_url: str | None = None,
        api_key: str | None = None,
        offline: bool | None = None,
        _allow_loopback_for_tests: bool = False,
        _allow_insecure_http_auth_for_tests: bool = False,
    ) -> None:
        self.data_dir = data_dir.resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.allow_demo = bool(allow_demo)
        self.local_archive_pinned = (self.data_dir / "connections.sqlite").is_file()
        effective_offline = True if self.local_archive_pinned else offline
        self.library = SourceLibrary.load_default()
        self.runner = InvestigationRunner(library=self.library)
        self.live_api = LiveCongressApiClient(
            base_url=api_base_url,
            api_key=api_key,
            data_dir=self.data_dir,
            offline=effective_offline,
            offline_check=lambda: self.is_local_archive_pinned,
            allow_loopback=_allow_loopback_for_tests,
            allow_insecure_http_auth=_allow_insecure_http_auth_for_tests,
        )
        default_engine = AutonomousInvestigationEngine(library=self.library)
        if (self.live_api.offline or self.local_archive_pinned) and is_remote_backend(default_engine.backend):
            self.engine = AutonomousInvestigationEngine(
                library=self.library,
                backend=OfflineDeterministicBackend(),
            )
        else:
            self.engine = default_engine
        self.persistent = PersistentInvestigationStore(self.data_dir / "watches")
        # Segregate records from the original mixed index, which has unreliable provenance.
        self.source_index = LocalSourceIndex(self.data_dir / "examples_v2.sqlite")
        self.official_index = LocalSourceIndex(self.data_dir / "official_v2.sqlite")
        self.byod = PrivateBYODWorkspace(self.data_dir / "private_byod", workspace_id="local_user")
        self.commons = CommonsReviewQueue(self.data_dir / "commons_queue.jsonl")
        self.prr = RecordsRequestTracker()
        self.comparisons = _default_sample_comparisons() if self.allow_demo else []

        self.saved_items: dict[str, dict[str, Any]] = {}
        self.bookmarks: list[dict[str, Any]] = []
        self.notes: list[dict[str, Any]] = []
        self.change_inbox: list[dict[str, Any]] = []
        self.recent_runs: list[dict[str, Any]] = []
        self.flagship_inputs: dict[str, Any] | None = None
        self.active_result: InvestigationResult | None = None

        # Fictional demonstration flagship, saved watch, and demo PRR draft are STRICTLY
        # isolated behind allow_demo=True (--demo) so default mode starts clean with zero
        # synthetic records.
        if self.allow_demo:
            self.flagship_inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
            self.active_result = self.runner.run(
                "bill_lobbying_pac",
                self.flagship_inputs,
                investigation_id="flagship-119-hr-1968",
                question=self.flagship_inputs.get("question"),
            )
            self.recent_runs.append(
                {
                    "investigation_id": self.active_result.investigation_id,
                    "method_id": self.active_result.method_id,
                    "question": self.active_result.question,
                    "replay_sha256": self.active_result.replay_bundle["bundle_sha256"],
                    "ran_at": utc_now_iso(),
                }
            )
            self.save_watch(self.active_result)
            self.prr.create_draft(
                request_id="prr-demo-001",
                investigation_id="flagship-119-hr-1968",
                missing_question="Itemized Schedule B dates for aggregate-window PAC disbursement",
                agency_name="Federal Election Commission",
                requested_records=["Amended Form 3X Schedule B itemized disbursement records for Q1 2025"],
                jurisdiction_rule_key="us_federal_foia",
            )

    def active_graph(self) -> KnowledgeGraph:
        if self.active_result is not None:
            return self.active_result.graph
        return KnowledgeGraph()

    def save_watch(self, result: InvestigationResult) -> dict[str, Any]:
        saved = self.persistent.save(result)
        self.saved_items[result.investigation_id] = {
            "investigation_id": result.investigation_id,
            "method_id": result.method_id,
            "question": result.question,
            "revision": saved["revision"],
            "replay_sha256": result.replay_bundle["bundle_sha256"],
            "updated_at": utc_now_iso(),
        }
        if saved["diff"]:
            self.change_inbox.insert(0, saved["diff"])
        return saved

    def add_bookmark(self, *, label: str, item_type: str, target_id: str, note: str = "") -> dict[str, Any]:
        bm = {
            "bookmark_id": f"bm-{len(self.bookmarks) + 1}",
            "label": label.strip(),
            "item_type": item_type,
            "target_id": target_id,
            "note": note.strip(),
            "saved_at": utc_now_iso(),
        }
        self.bookmarks.append(bm)
        return bm

    def compare_groups(self, *, tab: str = "possible", query: str = "") -> dict[str, Any]:
        rows = filter_comparisons(self.comparisons, tab=tab, query=query)
        if self.allow_demo:
            return {
                "tab": tab,
                "query": query,
                "count": len(rows),
                "is_fictional_sample": True,
                "notice": "These three pairs are fictional examples. Only verified connections count toward the sample totals.",
                "pairs": [r.to_dict() for r in rows],
            }
        return {
            "tab": tab,
            "query": query,
            "count": len(rows),
            "is_fictional_sample": False,
            "notice": "No local group comparisons loaded yet. Use Company review (/companies) to compare live public records, or start with --demo for fictional examples.",
            "pairs": [r.to_dict() for r in rows],
        }

    def index_all_offline_sources(self, *, allow_demo: bool | None = None) -> dict[str, Any]:
        demo_enabled = self.allow_demo if allow_demo is None else bool(allow_demo)
        results = []
        for entry in self.library.all():
            conn_res = fetch_source(entry.source_id, allow_live=False, allow_demo=demo_enabled)
            results.append(self.source_index.index_connector_result(conn_res))
        return {
            "allow_demo": demo_enabled,
            "indexed_sources": sum(not row["blocked"] for row in results),
            "coverage": self.source_index.reconcile_coverage(),
            "details": results,
        }

    @property
    def is_local_archive_pinned(self) -> bool:
        return bool(self.local_archive_pinned or (self.data_dir / "connections.sqlite").is_file())

    def refresh_official_records(self, *, offline_override: bool = False) -> dict[str, Any]:
        # Fixed public feeds only. No user text or document contents go to either agency.
        if offline_override or getattr(self.live_api, "offline", False) or self.is_local_archive_pinned:
            checked_at = utc_now_iso()
            return {
                "status": "offline",
                "offline": True,
                "error": "Offline or pinned local-archive mode is active; external agency refreshes are disabled.",
                "details": [
                    {
                        "source_id": key,
                        "blocked": True,
                        "offline": True,
                        "received": None,
                        "checked_at": checked_at,
                    }
                    for key in LIVE_FIELDS
                ],
            }
        details = []
        interrupted_offline = False
        for key in LIVE_FIELDS:
            if offline_override or getattr(self.live_api, "offline", False) or self.is_local_archive_pinned:
                interrupted_offline = True
                details.append(
                    {
                        "source_id": key,
                        "blocked": True,
                        "offline": True,
                        "received": None,
                        "checked_at": utc_now_iso(),
                    }
                )
                continue
            result = fetch_source(key, allow_live=True)
            if result.fetch_mode not in {"live_verified", "live_unavailable"} or result.is_fictional_sample:
                raise ValueError("Expected an official feed")
            status = self.official_index.index_connector_result(result)
            details.append({
                "source_id": key, "blocked": status["blocked"],
                "received": None if status["blocked"] else len(result.records),
                "checked_at": result.retrieved_at,
            })
        if interrupted_offline:
            return {
                "status": "offline",
                "offline": True,
                "error": "Offline or pinned local-archive mode activated during refresh; remaining external requests skipped.",
                "details": details,
            }
        return {"details": details}

    def search_records(self, query: str, *, examples: bool = False) -> dict[str, Any]:
        if examples and not self.allow_demo:
            return {
                "examples": True,
                "demo_disabled": True,
                "records": [],
                "more": False,
                "total_stored": 0,
                "notice": "Fictional demo examples are isolated behind --demo; default search returns real records only.",
            }
        index = self.source_index if examples else self.official_index
        hits = index.search(query, limit=26, include_demo=bool(examples and self.allow_demo))
        return {
            "examples": examples,
            "demo_disabled": False,
            "records": hits[:25],
            "more": len(hits) > 25,
            "total_stored": index.reconcile_coverage()["total_indexed_records"],
        }

    def draft_representative_letter(self, *, recipient_name: str, question: str, summary: str, citation_urls: list[str]) -> str:
        cites = "\n".join(f"  - {u}" for u in citation_urls[:8])
        return (
            f"DRAFT CONSTITUENT LETTER (NOT SENT — USER CONTROLS SENDING)\n"
            f"To: {recipient_name}\n"
            f"Subject: Public Record Question — {question}\n\n"
            f"Dear {recipient_name},\n\n"
            f"I reviewed public government records regarding: {question}\n\n"
            f"Summary of cited public records:\n{summary}\n\n"
            f"Primary records referenced:\n{cites}\n\n"
            "Could your office clarify the open questions noted in these public filings?\n"
        )

    def import_replay_bundle(self, bundle: dict[str, Any]) -> dict[str, Any]:
        ok, errs = verify_replay_bundle(bundle)
        if not ok:
            return {"imported": False, "errors": errs}
        inv_id = str(bundle.get("investigation_id") or "imported")
        self.saved_items[inv_id] = {
            "investigation_id": inv_id,
            "method_id": bundle.get("method_id"),
            "question": bundle.get("question"),
            "revision": 1,
            "replay_sha256": bundle.get("bundle_sha256"),
            "updated_at": utc_now_iso(),
            "imported": True,
        }
        return {"imported": True, "investigation_id": inv_id, "bundle_sha256": bundle.get("bundle_sha256")}

    def llm_status(self) -> dict[str, Any]:
        """Return active LLM provider metadata so API and UI disclose where prompts run."""
        return describe_backend(self.engine.backend)

    def api_tier_status(self) -> dict[str, Any]:
        """Return sanitized live public API tier status (never exposes raw API key)."""
        info = dict(self.live_api.tier_info())
        pinned = self.is_local_archive_pinned
        info["local_archive_pinned"] = pinned
        if pinned:
            info["offline"] = True
            info["status_note"] = "Pinned local SQLite archive active — outbound public API lookups are disabled."
        return info

    def dashboard_snapshot(self) -> dict[str, Any]:
        active = self.active_result
        return {
            "allow_demo": self.allow_demo,
            "api_tier": self.api_tier_status(),
            "active_investigation": (
                {
                    "investigation_id": active.investigation_id,
                    "method_id": active.method_id,
                    "question": active.question,
                    "findings": [f.to_dict() for f in active.findings],
                    "evaluations": [e.to_dict() for e in active.evaluations],
                    "replay_sha256": active.replay_bundle["bundle_sha256"],
                    "analytics": compute_centrality_and_communities(active.graph),
                }
                if active is not None
                else None
            ),
            "llm_status": self.llm_status(),
            "recent_runs": self.recent_runs[:15],
            "saved_watches": list(self.saved_items.values()),
            "bookmarks": self.bookmarks,
            "change_inbox": self.change_inbox[:20],
            "records_requests": [r.to_dict() for r in self.prr.list_all()],
            "source_summary": self.library.coverage_summary(),
            "methods_count": len(self.runner.list_methods()),
            "byod_documents": [d.to_dict() for d in self.byod._docs],
        }
