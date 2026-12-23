"""Reusable Investigation Method: Corporate Ownership & Subsidiary History Over Time."""

from __future__ import annotations

from typing import Any

from evidence.models import ClaimKind, ConfidenceTier, EvidenceLevel, Finding, PrimaryReceipt, RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    parent = inputs["parent"]
    parent_id = str(parent["entity_id"])
    parent_name = str(parent["name"])
    parent_url = str(parent["source_url"])
    parent_sha = str(parent["blob_sha256"])
    subsidiaries: list[dict[str, Any]] = list(inputs.get("subsidiaries", []))

    p_node = f"org:{parent_id}"
    graph.add_node(
        GraphNode(
            p_node,
            parent_name,
            "organization",
            GraphView.RECORD,
            valid_from=str(parent.get("founded_date") or "").strip() or None,
            valid_to=None,
            source_url=parent_url,
            metadata={"cik": parent.get("cik"), "state": parent.get("state")},
        )
    )

    active_count = 0
    divested_count = 0
    for idx, sub in enumerate(subsidiaries):
        sid = str(sub.get("entity_id") or f"sub-{idx}")
        sname = str(sub["name"])
        acq = str(sub.get("acquired_date") or "").strip() or None
        div = str(sub.get("divested_date") or "").strip() or None
        if div:
            divested_count += 1
        else:
            active_count += 1
        s_node = f"org:{sid}"
        s_url = str(sub.get("source_url") or parent_url)
        s_sha = str(sub.get("blob_sha256") or parent_sha)
        graph.add_node(GraphNode(s_node, sname, "organization", GraphView.RECORD, acq, div, s_url, {"state": sub.get("state")}))
        when_txt = (
            f"Owned {acq} to {div} (divested)"
            if acq and div
            else (f"Owned since {acq} (active / no divestiture date reported)" if acq else "Ownership dates not reported")
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"owns:{parent_id}->{sid}",
                source_id=p_node,
                target_id=s_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED if sub.get("source_filing") else RelationshipState.POSSIBLE,
                connection_what=f"Parent-subsidiary ownership ({sub.get('source_filing') or 'unverified filing'})",
                connection_when=when_txt,
                source_record_url=s_url,
                conclusion_scope="Establishes documented parent/subsidiary ownership during the stated period only; do not project past ownership onto later dates.",
                valid_from=acq,
                valid_to=div,
                receipt_sha256=s_sha,
            )
        )

    finding = Finding(
        finding_id=f"finding:ownership:{parent_id}",
        title=f"Corporate ownership timeline for {parent_name}",
        summary=(
            f"Documented {len(subsidiaries)} subsidiary relationship(s) for {parent_name}: "
            f"{active_count} active/open-ended and {divested_count} divested."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.RECORD,
        confidence=ConfidenceTier.STRONG,
        confidence_reason="Derived from dated SEC Exhibit 21 / corporate registry filings.",
        receipts=[
            PrimaryReceipt(
                source_id=f"sec-ex21:{parent_id}",
                label=f"Corporate subsidiary filings ({parent_name})",
                url=parent_url,
                date=str(parent.get("filing_date") or "unknown"),
                date_type="sec_filing_date",
                scope=f"{len(subsidiaries)} documented subsidiary link(s)",
                blob_sha256=parent_sha,
                locator="exhibit-21",
            )
        ],
        limitations=[
            "SEC Exhibit 21 lists material subsidiaries only and may omit smaller affiliates or joint ventures.",
            "Ownership must be checked at the specific date of a contract, lobbying filing, or enforcement event.",
        ],
        alternative_explanations=["Subsidiaries may operate independently with separate compliance teams or legacy names."],
        unresolved_questions=["Check current state corporate registry filings for any non-material LLCs or post-10-K acquisitions."],
        metrics={"active_subsidiaries": active_count, "divested_subsidiaries": divested_count, "total_subsidiaries": len(subsidiaries)},
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="corporate_ownership_history",
    name="Corporate Ownership & Subsidiary Lineage Over Time",
    category="corporate",
    summary="Maps parent-subsidiary acquisitions and divestitures with explicit validity windows from SEC/state filings.",
    required_sources=("sec_edgar", "ma_corporate_registry"),
    execute=execute,
    example_question="Which subsidiaries did this corporation own, and when were they acquired or divested?",
    limitations=("Exhibit 21 covers material subsidiaries of public issuers only.",),
)
