"""Reusable Investigation Method: Contractor Compliance & Nonprofit Cross-Check.

Connects federal contractors to EPA ECHO environmental enforcement, OSHA workplace
safety inspections, and IRS Form 990 nonprofit filings using fail-closed entity matching.
"""

from __future__ import annotations

from typing import Any

from evidence.entity_resolution import EntityRecord, EntityResolver
from evidence.models import EvidenceLevel, Finding, PrimaryReceipt, RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    contractor = inputs["contractor"]
    contractor_rec = EntityRecord(
        entity_id=str(contractor["entity_id"]),
        name=str(contractor["name"]),
        entity_kind="organization",
        identifiers=dict(contractor.get("identifiers") or {}),
        state=contractor.get("state"),
        source_url=str(contractor["source_url"]),
        receipt_sha256=str(contractor["blob_sha256"]),
    )

    epa_records: list[dict[str, Any]] = list(inputs.get("epa_records", []))
    osha_records: list[dict[str, Any]] = list(inputs.get("osha_records", []))
    irs_records: list[dict[str, Any]] = list(inputs.get("irs_records", []))

    resolver = EntityResolver()
    c_node = f"org:{contractor_rec.entity_id}"
    graph.add_node(
        GraphNode(
            node_id=c_node,
            label=contractor_rec.name,
            node_type="organization",
            view=GraphView.RECORD,
            source_url=contractor_rec.source_url,
            metadata={"identifiers": contractor_rec.identifiers, "state": contractor_rec.state},
        )
    )

    matched_items: list[dict[str, Any]] = []
    receipts: list[PrimaryReceipt] = [
        PrimaryReceipt(
            source_id=f"contractor:{contractor_rec.entity_id}",
            label=f"Contractor profile ({contractor_rec.name})",
            url=str(contractor["source_url"]),
            date=str(contractor.get("as_of_date") or "unknown"),
            date_type="snapshot_date",
            scope="Federal contractor registry snapshot",
            blob_sha256=str(contractor["blob_sha256"]),
            locator=f"contractor/{contractor_rec.entity_id}",
        )
    ]

    for kind, records, id_key, name_key, date_key in (
        ("epa_echo", epa_records, "registry_id", "facility_name", "last_inspection_date"),
        ("osha_inspections", osha_records, "activity_nr", "estab_name", "open_date"),
        ("irs_990", irs_records, "ein", "organization_name", "tax_period"),
    ):
        for rec in records:
            rec_id = str(rec[id_key])
            rec_name = str(rec[name_key])
            cand = EntityRecord(
                entity_id=f"{kind}:{rec_id}",
                name=rec_name,
                entity_kind="organization",
                identifiers=dict(rec.get("identifiers") or {}),
                state=rec.get("state") or rec.get("site_state"),
            )
            match = resolver.compare(contractor_rec, cand)
            if not match.matched and match.state is not RelationshipState.POSSIBLE:
                continue
            node_id = f"{kind}:{rec_id}"
            reported = str(rec.get(date_key) or "").strip()
            # An IRS filing period is a month. It does not establish a day on the timeline.
            period = reported if date_key == "tax_period" and len(reported) == 6 and reported.isdigit() else None
            obs_date = None if period else (reported or None)
            graph.add_node(
                GraphNode(
                    node_id=node_id,
                    label=f"{kind.upper()} {rec_id}: {rec_name}",
                    node_type=kind,
                    view=GraphView.RECORD,
                    valid_from=obs_date,
                    valid_to=obs_date,
                    source_url=str(rec["source_url"]),
                    metadata=dict(rec),
                )
            )
            edge_state = match.state or RelationshipState.POSSIBLE
            graph.add_edge(
                GraphEdge(
                    edge_id=f"comp:{contractor_rec.entity_id}->{node_id}",
                    source_id=c_node,
                    target_id=node_id,
                    view=GraphView.RECORD,
                    state=edge_state,
                    connection_what=f"{kind} record match ({match.basis})",
                    connection_when=f"Tax period {period}" if period else (obs_date or "Date not reported"),
                    source_record_url=str(rec["source_url"]),
                    conclusion_scope=(
                        "Confirmed via authoritative ID."
                        if edge_state is RelationshipState.CONFIRMED
                        else "Name-based possible match requiring primary facility/entity verification."
                    ),
                    valid_from=obs_date,
                    valid_to=obs_date,
                    receipt_sha256=str(rec["blob_sha256"]),
                    polarity="supports" if edge_state is RelationshipState.CONFIRMED else "contextual",
                )
            )
            matched_items.append(
                {
                    "source": kind,
                    "record_id": rec_id,
                    "name": rec_name,
                    "match_state": edge_state.value,
                    "basis": match.basis,
                }
            )
            receipts.append(
                PrimaryReceipt(
                    source_id=node_id,
                    label=f"{kind} record {rec_id} ({rec_name})",
                    url=str(rec["source_url"]),
                    date=obs_date or "unknown",
                    date_type="agency_record_date",
                    scope=f"{kind} tax period {period}" if period else f"{kind} snapshot",
                    blob_sha256=str(rec["blob_sha256"]),
                    locator=f"{kind}/{rec_id}",
                )
            )

    has_confirmed = any(m["match_state"] == "confirmed" for m in matched_items)
    finding = Finding(
        finding_id=f"finding:compliance:{contractor_rec.entity_id}",
        title=f"Regulatory & nonprofit record screen for {contractor_rec.name}",
        summary=(
            f"Matched {len(matched_items)} EPA/OSHA/IRS record(s) for {contractor_rec.name} "
            f"({sum(1 for m in matched_items if m['match_state'] == 'confirmed')} confirmed by authoritative ID, "
            f"{sum(1 for m in matched_items if m['match_state'] == 'possible')} possible name matches)."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING if has_confirmed else EvidenceLevel.RESEARCH_LEAD,
        receipts=receipts,
        limitations=[
            "Absence of EPA, OSHA, or IRS 990 matches in a bounded snapshot never implies zero inspections, penalties, or filings.",
            "Name-only matches remain `possible` until verified against EIN, UEI, or facility address records.",
        ],
        alternative_explanations=[
            "Subsidiaries or operating facilities may report under distinct EINs or legal names.",
            "Initial OSHA citations or EPA notices may be contested, reduced, or closed on appeal.",
        ],
        unresolved_questions=[
            "Verify parent-subsidiary corporate structure and check whether any OSHA citations were contested or amended."
        ],
        metrics={
            "matched_count": len(matched_items),
            "epa_checked": len(epa_records),
            "osha_checked": len(osha_records),
            "irs_checked": len(irs_records),
            "matches": matched_items,
        },
    )

    return {
        "findings": [finding],
        "unresolved_questions": finding.unresolved_questions,
        "followup_requests": [
            f"Verify EPA Registry IDs, OSHA case close dates, and IRS EIN ownership for {contractor_rec.name}."
        ],
    }


METHOD = InvestigationMethod(
    method_id="contractor_compliance",
    name="Contractor Regulatory & Nonprofit Compliance Cross-Check",
    category="regulatory_history",
    summary=(
        "Cross-checks federal contractors against EPA ECHO environmental enforcement, "
        "OSHA workplace safety inspections, and IRS Form 990 nonprofit records using fail-closed entity matching."
    ),
    required_sources=("epa_echo", "osha_inspections", "irs_990"),
    execute=execute,
    example_question="Which companies receiving federal contracts also appear in EPA ECHO, OSHA inspection, or IRS Form 990 records?",
    limitations=("Bounded snapshot absence never implies zero inspections or zero violations.",),
)
