"""Reusable Investigation Method: Nonprofit Money Flows (IRS Form 990 & Section 527)."""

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
    org = inputs["organization"]
    ein = str(org["ein"])
    name = str(org["organization_name"])
    tax_period = str(org.get("tax_period") or "unknown")
    url = str(org["source_url"])
    sha = str(org["blob_sha256"])

    rev = parse_money_decimal(org.get("total_revenue_usd"), field_name="total_revenue_usd")
    exp = parse_money_decimal(org.get("total_expenses_usd"), field_name="total_expenses_usd")
    grants_paid: list[dict[str, Any]] = list(inputs.get("grants_paid", []))
    related_orgs: list[dict[str, Any]] = list(inputs.get("related_organizations", []))

    org_node = f"irs990:{ein}"
    graph.add_node(GraphNode(org_node, f"{name} (EIN {ein})", "irs_990", GraphView.RECORD, None, None, url, {"tax_period": tax_period}))

    total_grants = Decimal("0.00")
    missing_grant_amt = 0
    for idx, g in enumerate(grants_paid):
        r_name = str(g["recipient_name"])
        r_ein = str(g.get("recipient_ein") or f"unlisted-{idx}")
        amt = parse_money_decimal(g.get("amount_usd"), field_name=f"grant[{idx}]")
        if amt is None:
            missing_grant_amt += 1
        else:
            total_grants += amt
        r_node = f"irs990:{r_ein}"
        graph.add_node(GraphNode(r_node, r_name, "irs_990", GraphView.RECORD, None, None, url))
        graph.add_edge(
            GraphEdge(
                edge_id=f"990-grant:{ein}->{r_ein}:{idx}",
                source_id=org_node,
                target_id=r_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Form 990 Schedule I grant ({format_money_decimal(amt)})",
                connection_when=f"Tax period {tax_period}",
                source_record_url=url,
                conclusion_scope="Establishes organization-to-organization grant reported on IRS Form 990; Schedule B individual donor PII is excluded.",
                receipt_sha256=sha,
            )
        )

    for idx, rel in enumerate(related_orgs):
        rn = str(rel["name"])
        rid = str(rel.get("ein") or f"rel-{idx}")
        r_node = f"org:rel:{rid}"
        graph.add_node(GraphNode(r_node, f"{rn} ({rel.get('relationship_type', 'related')})", "organization", GraphView.RECORD, None, None, url))
        graph.add_edge(
            GraphEdge(
                edge_id=f"990-rel:{ein}->{rid}",
                source_id=org_node,
                target_id=r_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Form 990 Schedule R related organization ({rel.get('relationship_type', 'related')})",
                connection_when=f"Tax period {tax_period}",
                source_record_url=url,
                conclusion_scope="Establishes Schedule R disclosed organizational relationship (e.g. 501(c)(3) / 501(c)(4) / 527 affiliate).",
                receipt_sha256=sha,
            )
        )

    finding = Finding(
        finding_id=f"finding:nonprofit:{ein}:{tax_period}",
        title=f"Nonprofit financial & grant flow summary for {name} (EIN {ein})",
        summary=(
            f"Form 990 ({tax_period}) reported revenue of {format_money_decimal(rev)}, expenses of {format_money_decimal(exp)}, "
            f"{len(grants_paid)} outgoing grant(s) totaling {format_money_decimal(total_grants) if grants_paid and missing_grant_amt == 0 else 'Not reported'}, "
            f"and {len(related_orgs)} Schedule R related organization(s)."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.RECORD,
        confidence=ConfidenceTier.STRONG,
        confidence_reason="Primary IRS Form 990 organization-level filing under IRC 6104.",
        receipts=[
            PrimaryReceipt(
                source_id=f"irs990:{ein}:{tax_period}",
                label=f"IRS Form 990 ({name}, {tax_period})",
                url=url,
                date="unknown",
                date_type="irs_tax_period",
                scope=f"EIN {ein} tax period {tax_period} (Schedule B individual donor PII excluded)",
                blob_sha256=sha,
                locator=f"form990/{ein}/{tax_period}",
            )
        ],
        limitations=[
            "Individual Schedule B donor names are non-public under IRC 6104 and excluded.",
            "Form 990 filings reflect completed fiscal years and may be superseded by amended returns.",
        ],
        alternative_explanations=["Shared boards or 501(c)(3)/501(c)(4) affiliate structures are legally permitted under IRC rules."],
        unresolved_questions=["Check prior and subsequent tax periods for amended returns or Schedule C lobbying elections."],
        metrics={
            "total_revenue_usd": {"value": str(rev) if rev is not None else None, "missing": rev is None},
            "total_expenses_usd": {"value": str(exp) if exp is not None else None, "missing": exp is None},
            "outgoing_grants_total_usd": {"value": str(total_grants) if grants_paid and missing_grant_amt == 0 else None, "missing": not grants_paid or missing_grant_amt > 0},
            "related_organizations_count": len(related_orgs),
        },
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="nonprofit_money_flows",
    name="Nonprofit Grants & Related-Organization Flows (IRS Form 990 / 527)",
    category="follow_the_money",
    summary="Traces IRS Form 990 revenues, Schedule I outgoing grants, and Schedule R related organizations without donor PII.",
    required_sources=("irs_990", "irs_527"),
    execute=execute,
    example_question="Where did this nonprofit's reported grants go, and which related 501(c)(4) or 527 organizations did it disclose?",
    limitations=("Schedule B individual donor PII is non-public and excluded.",),
)
