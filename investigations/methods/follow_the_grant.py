"""Reusable Investigation Method: Follow the Grant (Prime Grant -> Subrecipients -> IRS 990)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    EvidenceLevel,
    Finding,
    PrimaryReceipt,
    RelationshipState,
    format_money_decimal,
    parse_money_decimal,
)
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    grant = inputs["grant"]
    grant_id = str(grant["award_id"])
    agency = str(grant["awarding_agency"])
    prime = str(grant["prime_recipient"])
    prime_amt = parse_money_decimal(grant.get("obligation_usd"), field_name="grant.obligation_usd")
    award_date = str(grant.get("award_date") or "").strip() or None
    url = str(grant["source_url"])
    sha = str(grant["blob_sha256"])
    subawards: list[dict[str, Any]] = list(inputs.get("subawards", []))

    agency_node = f"agency:{agency.lower().replace(' ', '_')}"
    prime_node = f"org:prime:{grant_id}"
    graph.add_node(GraphNode(agency_node, agency, "agency", GraphView.RECORD, award_date, None, url))
    graph.add_node(GraphNode(prime_node, prime, "organization", GraphView.RECORD, award_date, None, url))
    graph.add_edge(
        GraphEdge(
            edge_id=f"grant-prime:{grant_id}",
            source_id=agency_node,
            target_id=prime_node,
            view=GraphView.RECORD,
            state=RelationshipState.CONFIRMED,
            connection_what=f"Prime federal grant {grant_id} ({format_money_decimal(prime_amt)})",
            connection_when=award_date or "Award date not reported",
            source_record_url=url,
            conclusion_scope="Establishes prime grant obligation from agency to recipient; subrecipient flows depend on FFATA subaward reporting.",
            valid_from=award_date,
            valid_to=None,
            receipt_sha256=sha,
        )
    )

    sub_total = Decimal("0.00")
    missing_sub_amt = 0
    seen_subs: set[str] = set()
    for idx, sub in enumerate(subawards):
        sid = str(sub.get("subaward_id") or f"sub-{idx}")
        if sid in seen_subs:
            continue
        seen_subs.add(sid)
        sub_name = str(sub["subrecipient_name"])
        sub_amt = parse_money_decimal(sub.get("amount_usd"), field_name=f"subaward[{sid}]")
        sub_date = str(sub.get("action_date") or "").strip() or None
        if sub_amt is None:
            missing_sub_amt += 1
        else:
            sub_total += sub_amt
        s_node = f"org:sub:{sid}"
        graph.add_node(GraphNode(s_node, sub_name, "organization", GraphView.RECORD, sub_date, None, str(sub.get("source_url") or url)))
        graph.add_edge(
            GraphEdge(
                edge_id=f"grant-sub:{grant_id}->{sid}",
                source_id=prime_node,
                target_id=s_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Reported FFATA subaward {sid} ({format_money_decimal(sub_amt)})",
                connection_when=sub_date or "Subaward date not reported",
                source_record_url=str(sub.get("source_url") or url),
                conclusion_scope="Establishes reported downstream subaward; absence of other subawards never implies zero unrecorded pass-throughs.",
                valid_from=sub_date,
                valid_to=None,
                receipt_sha256=str(sub.get("blob_sha256") or sha),
            )
        )

    untracked_remainder = (prime_amt - sub_total) if (prime_amt is not None and missing_sub_amt == 0) else None
    finding = Finding(
        finding_id=f"finding:grant:{grant_id}",
        title=f"Grant flow from {agency} through {prime} ({grant_id})",
        summary=(
            f"{agency} obligated {format_money_decimal(prime_amt)} to {prime} ({grant_id}). "
            f"Indexed subaward records account for {format_money_decimal(sub_total) if subawards else 'Not reported'} across {len(seen_subs)} subrecipient(s)."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.RECORD,
        confidence=ConfidenceTier.STRONG if missing_sub_amt == 0 else ConfidenceTier.SUGGESTIVE,
        confidence_reason="Primary USAspending prime and FFATA subaward filings.",
        receipts=[
            PrimaryReceipt(
                source_id=f"grant:{grant_id}",
                label=f"Federal grant record {grant_id}",
                url=url,
                date=award_date or "unknown",
                date_type="award_action_date",
                scope=f"Prime grant {grant_id} and {len(seen_subs)} reported subaward(s)",
                blob_sha256=sha,
                locator=f"grant/{grant_id}",
            )
        ],
        limitations=[
            "FFATA subaward reporting applies above statutory thresholds and may lag prime obligations.",
            "Remaining prime balance may fund direct program operations rather than unrecorded subgrants.",
        ],
        alternative_explanations=[
            "Prime recipients often perform core work directly and only subaward specialized portions."
        ],
        unresolved_questions=[
            f"Cross-check {prime}'s IRS Form 990 Schedule I for downstream grants below FFATA thresholds."
        ],
        metrics={
            "prime_obligation_usd": {"value": str(prime_amt) if prime_amt is not None else None, "missing": prime_amt is None},
            "reported_subawards_total_usd": {"value": str(sub_total) if subawards and missing_sub_amt == 0 else None, "missing": not subawards or missing_sub_amt > 0},
            "prime_minus_reported_subawards_usd": {"value": str(untracked_remainder) if untracked_remainder is not None else None, "missing": untracked_remainder is None},
            "subrecipient_count": len(seen_subs),
        },
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="follow_the_grant",
    name="Follow the Grant (Prime Award to Downstream Subrecipients)",
    category="follow_the_money",
    summary="Traces federal grant obligations from awarding agency to prime recipient and downstream subrecipients.",
    required_sources=("usaspending", "irs_990"),
    execute=execute,
    example_question="How did federal grant funds flow from the agency through prime recipients to subrecipients?",
    limitations=("FFATA reporting thresholds omit smaller subgrants; prime balance may fund direct operations.",),
)
