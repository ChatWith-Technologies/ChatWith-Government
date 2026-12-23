"""Reusable Investigation Method: Follow the Contract (Legislation -> Lobbying -> Award Modifications).

Inspired by ChatWith's H.R. 1968 / Boeing clause-funding verification methodology:
  - Separates pre-existing contracts and pre-enactment obligations from post-enactment actions.
  - Explicitly distinguishes whole-award Treasury accounts from modification-level accounting lines.
  - Names the exact signed contract modifications and offices required to establish an exact link.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from evidence.models import EvidenceLevel, Finding, PrimaryReceipt, RelationshipState, format_money_decimal, parse_money_decimal
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    bill_id = str(inputs["bill_id"])
    enacted_on = str(inputs["enacted_on"])
    contractor = str(inputs["contractor_name"])
    award_id = str(inputs["award_id"])
    award_start_date = str(inputs.get("award_start_date") or "").strip() or None
    source_url = str(inputs["source_url"])
    blob_sha = str(inputs["blob_sha256"])
    modifications: list[dict[str, Any]] = list(inputs.get("modifications", []))
    account_years_covered = str(inputs.get("account_years_covered") or "Not reported")
    contracting_office = str(inputs.get("contracting_office") or "Not reported")

    pre_existing = award_start_date < enacted_on if award_start_date else None
    timing = "start date unknown" if pre_existing is None else (
        "pre-existing award" if pre_existing else "award on or after enactment"
    )
    before = after = Decimal("0.00")
    incomplete = not modifications
    for mod in modifications:
        amt = parse_money_decimal(mod.get("amount_usd"))
        action_date = mod.get("date")
        if amt is None or not action_date:
            incomplete = True
        elif str(action_date) < enacted_on:
            before += amt
        else:
            after += amt
    if incomplete:
        before = after = None

    bill_node = f"bill:{bill_id}"
    org_node = f"org:{contractor.lower().replace(' ', '_')}"
    award_node = f"award:{award_id}"

    graph.add_node(
        GraphNode(bill_node, f"Legislation {bill_id} (enacted {enacted_on})", "bill", GraphView.RECORD, enacted_on, enacted_on, source_url)
    )
    graph.add_node(
        GraphNode(org_node, contractor, "organization", GraphView.RECORD, award_start_date, None, source_url)
    )
    graph.add_node(
        GraphNode(award_node, f"Contract {award_id}", "contract", GraphView.RECORD, award_start_date, None, source_url)
    )
    graph.add_edge(
        GraphEdge(
            edge_id=f"contract-award:{org_node}->{award_node}",
            source_id=org_node,
            target_id=award_node,
            view=GraphView.RECORD,
            state=RelationshipState.CONFIRMED,
            connection_what=f"Prime contractor on {award_id} ({timing})",
            connection_when=f"Started {award_start_date or 'unknown'}; enacted {enacted_on}",
            source_record_url=source_url,
            conclusion_scope="Establishes contractor identity and modification action dates; contract obligation is not company profit.",
            valid_from=award_start_date,
            valid_to=None,
            receipt_sha256=blob_sha,
            polarity="supports",
        )
    )
    graph.add_edge(
        GraphEdge(
            edge_id=f"clause-link:{bill_node}->{award_node}",
            source_id=bill_node,
            target_id=award_node,
            view=GraphView.RECORD,
            state=RelationshipState.POSSIBLE,
            connection_what=f"Account-level statutory overlap; line-item accounting lines not yet matched ({account_years_covered})",
            connection_when=f"Enacted {enacted_on}",
            source_record_url=source_url,
            conclusion_scope="Whole-account funding overlap does not prove a specific modification was funded by a specific bill clause.",
            valid_from=enacted_on,
            valid_to=enacted_on,
            receipt_sha256=blob_sha,
            polarity="contextual",
        )
    )

    receipt = PrimaryReceipt(
        source_id=f"award:{award_id}",
        label=f"Federal contract modification history ({award_id})",
        url=source_url,
        date=enacted_on,
        date_type="enactment_date",
        scope=f"Contract {award_id} actions compared against {bill_id} enactment {enacted_on}",
        blob_sha256=blob_sha,
        locator=f"award/{award_id}",
    )

    unresolved = [
        f"Obtain signed contract modifications and line-item accounting citations from contracting office {contracting_office}.",
        f"Verify whether missing post-enactment account-funding rows ({account_years_covered}) reflect reporting lag rather than zero funding.",
    ]

    finding = Finding(
        finding_id=f"finding:contract:{award_id}",
        title=f"Contract modification timeline for {contractor} ({award_id}) around {bill_id}",
        summary=(
            f"Contract {award_id} ({timing}) compared with {bill_id} (enacted {enacted_on}). "
            f"Recorded obligations before enactment were {format_money_decimal(before)}. "
            f"Obligations on or after enactment were {format_money_decimal(after)}. "
            "Account-level records alone do not prove clause-specific funding."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        receipts=[receipt],
        limitations=[
            "USAspending action obligations reflect contract commitments on action_date, not cash outlays or company profit.",
            f"Returned account-funding coverage ({account_years_covered}) does not establish modification-level statutory authority.",
        ],
        alternative_explanations=[
            "Pre-existing multi-year procurement contracts routinely exercise scheduled options independent of new legislation.",
            "Continuing-resolution charge-back provisions can assign earlier obligations to later full-year accounts.",
        ],
        contradictions=[
            f"The majority of recorded obligations ({format_money_decimal(before)}) occurred prior to {bill_id} enactment on {enacted_on}."
        ]
        if before is not None and after is not None and before > after
        else [],
        unresolved_questions=unresolved,
        metrics={
            "pre_existing_contract": pre_existing,
            "obligations_before_enactment_usd": float(before) if before is not None else None,
            "obligations_on_or_after_enactment_usd": float(after) if after is not None else None,
            "modification_count": len(modifications),
        },
    )

    return {
        "findings": [finding],
        "unresolved_questions": unresolved,
        "followup_requests": [
            f"Request signed modifications and accounting classification lines for {award_id} from office {contracting_office}."
        ],
    }


METHOD = InvestigationMethod(
    method_id="follow_the_contract",
    name="Follow the Contract (Legislative Clause & Award Modification Check)",
    category="follow_the_contract",
    summary=(
        "Compares contract award start dates and modification action dates against bill enactment, "
        "separating pre-existing awards and disclosing account-level funding limits."
    ),
    required_sources=("usaspending", "senate_lda", "cbo"),
    execute=execute,
    example_question="Did companies that lobbied on this bill receive new or modified federal contracts after enactment?",
    limitations=("Whole-award Treasury accounts cannot prove a single modification came from one legislative clause.",),
)
