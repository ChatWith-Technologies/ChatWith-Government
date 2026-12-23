"""Reusable Investigation Method: Revolving Door Employment Transitions.

Privacy & Evidence Rules strictly enforced:
  - Preserves staff / lobbyist names strictly as filed on public LDA disclosures.
  - NEVER creates a staff money-and-vote linkage and NEVER includes private street addresses.
  - Validates chronological order (government tenure end vs lobbying registration start).
"""

from __future__ import annotations

from typing import Any

from engine.loaders.common import validate_sha256
from evidence.models import ClaimKind, ConfidenceTier, EvidenceLevel, Finding, PrimaryReceipt, RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    transitions: list[dict[str, Any]] = list(inputs.get("transitions", []))
    url = str(inputs.get("source_url") or "https://lda.senate.gov/api/")
    if any(t.get("private_street_address") for t in transitions):
        raise ValueError("Privacy violation: private_street_address is prohibited in public revolving-door records")
    sha = validate_sha256(inputs.get("blob_sha256"))

    documented = 0
    chronology_warnings: list[str] = []
    for idx, t in enumerate(transitions):
        person = str(t["person_name_as_filed"])
        gov_role = str(t["covered_government_position"])
        gov_office = str(t["government_office"])
        client = str(t["lobbying_client"])
        gov_end = str(t.get("government_end_date") or "").strip() or None
        lobby_start = str(t.get("lobbying_start_date") or "").strip() or None
        t_url = str(t.get("source_url") or url)
        t_sha = str(t.get("blob_sha256") or sha)

        if gov_end and lobby_start and lobby_start < gov_end:
            chronology_warnings.append(
                f"Chronology check for {person}: lobbying_start_date ({lobby_start}) precedes government_end_date ({gov_end}); verify dates."
            )

        p_node = f"person:filed:{idx}"
        g_node = f"gov:{gov_office.lower().replace(' ', '_')}"
        c_node = f"org:client:{client.lower().replace(' ', '_')}"
        graph.add_node(GraphNode(p_node, person, "lobbyist", GraphView.RECORD, gov_end, lobby_start, t_url, {"as_filed": True}))
        graph.add_node(GraphNode(g_node, gov_office, "government_office", GraphView.RECORD, None, gov_end, t_url))
        graph.add_node(GraphNode(c_node, client, "organization", GraphView.RECORD, lobby_start, None, t_url))

        graph.add_edge(
            GraphEdge(
                edge_id=f"revdoor-gov:{idx}",
                source_id=p_node,
                target_id=g_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Disclosed covered government position: {gov_role}",
                connection_when=f"Ended {gov_end}" if gov_end else "Government tenure dates not reported",
                source_record_url=t_url,
                conclusion_scope="Preserved strictly as disclosed on public LDA filing; no private address or staff vote/money link.",
                valid_from=None,
                valid_to=gov_end,
                receipt_sha256=t_sha,
            )
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"revdoor-lob:{idx}",
                source_id=p_node,
                target_id=c_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Registered lobbyist representing {client}",
                connection_when=f"Started {lobby_start}" if lobby_start else "Lobbying start date not reported",
                source_record_url=t_url,
                conclusion_scope="Documents post-government lobbying registration only; employment transitions are lawful subject to statutory cooling-off periods.",
                valid_from=lobby_start,
                valid_to=None,
                receipt_sha256=t_sha,
            )
        )
        documented += 1

    finding = Finding(
        finding_id="finding:revolving-door",
        title="Documented government-to-lobbying transitions (as filed)",
        summary=(
            f"Indexed {documented} documented covered-position transition(s) from public LDA disclosures"
            + (f" ({len(chronology_warnings)} date check warning(s))." if chronology_warnings else ".")
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.RECORD,
        confidence=ConfidenceTier.STRONG if not chronology_warnings else ConfidenceTier.SUGGESTIVE,
        confidence_reason="Taken directly from LDA covered-position disclosures with names preserved as filed.",
        receipts=[
            PrimaryReceipt(
                source_id="lda-covered-positions",
                label="Senate LDA Covered Official Position Disclosures",
                url=url,
                date=str(inputs.get("snapshot_date") or "unknown"),
                date_type="lda_filing_date",
                scope=f"{documented} filed transition record(s)",
                blob_sha256=sha,
                locator="covered_positions",
            )
        ],
        limitations=[
            "LDA covered-position fields are self-reported and often omit exact start/end dates.",
            "Staff names appear strictly as filed; private addresses and staff money-and-vote linkages are prohibited.",
            "Transitioning between government service and private lobbying is lawful subject to statutory cooling-off rules.",
        ],
        alternative_explanations=["Policy expertise in an agency or committee naturally leads to private-sector compliance or advocacy work."],
        contradictions=chronology_warnings,
        unresolved_questions=["Verify exact statutory cooling-off periods and committee jurisdiction overlap on the filing dates."],
        metrics={"documented_transitions": documented, "chronology_warnings": chronology_warnings},
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="revolving_door",
    name="Revolving Door (Documented Government-to-Lobbying Transitions)",
    category="revolving_door",
    summary="Maps LDA covered government positions to lobbying clients with temporal checks and strict staff privacy limits.",
    required_sources=("senate_lda", "congress_bills_votes"),
    execute=execute,
    example_question="Which registered lobbyists for these clients previously disclosed covered government positions?",
    limitations=("Names preserved as filed; no private addresses or staff money-and-vote links; lawful transitions are not wrongdoing.",),
)
