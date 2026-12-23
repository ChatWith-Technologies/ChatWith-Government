"""Reusable Investigation Method: FDIC Bank Charter, Merger, and Holding-Company History."""

from __future__ import annotations

from typing import Any

from engine.loaders.common import validate_sha256
from evidence.models import ClaimKind, ConfidenceTier, EvidenceLevel, Finding, PrimaryReceipt, RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    bank = inputs["institution"]
    cert = str(bank["cert"])
    name = str(bank["name"])
    url = str(bank.get("source_url") or "https://banks.data.fdic.gov/docs/")
    sha = validate_sha256(bank.get("blob_sha256"))
    events: list[dict[str, Any]] = list(bank.get("event_history", []))
    holding_co = str(bank.get("holding_company_name") or "").strip() or None

    b_node = f"fdic:{cert}"
    graph.add_node(GraphNode(b_node, f"{name} (CERT {cert})", "bank", GraphView.RECORD, None, None, url, {"state": bank.get("state"), "active": bank.get("active")}))
    if holding_co:
        h_node = f"org:bhc:{cert}"
        graph.add_node(GraphNode(h_node, f"{holding_co} (Holding Company)", "organization", GraphView.RECORD, None, None, url))
        graph.add_edge(
            GraphEdge(
                edge_id=f"bhc:{cert}",
                source_id=h_node,
                target_id=b_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what="FDIC-reported parent bank holding company",
                connection_when=str(bank.get("as_of_date") or "As reported in FDIC snapshot"),
                source_record_url=url,
                conclusion_scope="Depository institution filings (FDIC) remain distinct from parent holding company filings (SEC / Federal Reserve).",
                receipt_sha256=sha,
            )
        )

    finding = Finding(
        finding_id=f"finding:bank:{cert}",
        title=f"FDIC institution & merger history for {name} (CERT {cert})",
        summary=(
            f"{name} (FDIC CERT {cert}, state {bank.get('state') or 'not reported'}, active={bank.get('active')}) "
            f"records {len(events)} structural history event(s)"
            + (f" under holding company {holding_co}." if holding_co else ".")
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.RECORD,
        confidence=ConfidenceTier.STRONG,
        confidence_reason="Keyed directly by authoritative FDIC CERT identifier.",
        receipts=[
            PrimaryReceipt(
                source_id=f"fdic:{cert}",
                label=f"FDIC BankFind Institution Profile (CERT {cert})",
                url=url,
                date=str(bank.get("as_of_date") or "unknown"),
                date_type="fdic_snapshot_date",
                scope=f"FDIC CERT {cert}",
                blob_sha256=sha,
                locator=f"institutions/{cert}",
            )
        ],
        limitations=[
            "FDIC BankFind covers insured depository institutions; non-bank affiliates and parent holding companies appear in SEC / Federal Reserve records."
        ],
        alternative_explanations=["Charter conversions and regional bank mergers are routine structural events."],
        unresolved_questions=["Cross-check parent holding company SEC filings and lobbying disclosures separately from the insured bank."],
        metrics={
            "cert": cert,
            "active": bank.get("active"),
            "assets_thousands_usd": bank.get("assets_thousands_usd"),
            "event_count": len(events),
            "holding_company_name": holding_co,
        },
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="bank_history",
    name="Bank Charter, Merger & Holding-Company History (FDIC BankFind)",
    category="financial",
    summary="Traces an insured bank's charter history, mergers, assets, and separate parent holding company by FDIC CERT.",
    required_sources=("fdic_bankfind", "sec_edgar"),
    execute=execute,
    example_question="What is the charter, merger, and holding-company history of this federally insured bank?",
    limitations=("Depository institution records stay separate from non-bank holding-company filings.",),
)
