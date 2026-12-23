"""Eight specialized AI investigation roles with model-tier routing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ResearchRole:
    role_id: str
    title: str
    model_tier: str  # 'small' for bounded extraction, 'flagship' for planning/review/editing
    responsibility: str
    system_prompt: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


RESEARCH_ROLES: dict[str, ResearchRole] = {
    "investigation_planner": ResearchRole(
        role_id="investigation_planner",
        title="Investigation Planner",
        model_tier="flagship",
        responsibility="Decompose a complex civic question into bounded, verifiable sub-tasks and required datasets.",
        system_prompt=(
            "Break the user question into concrete, verifiable sub-questions mapped to primary government datasets. "
            "Never generate SQL or assert facts without primary citations."
        ),
    ),
    "legislative_researcher": ResearchRole(
        role_id="legislative_researcher",
        title="Legislative Researcher",
        model_tier="small",
        responsibility="Examine bills, amendments, statutory provisions, CBO cost estimates, and recorded votes.",
        system_prompt="Extract exact bill identifiers, clause numbers, amendment dates, and roll-call votes with primary URLs.",
    ),
    "financial_researcher": ResearchRole(
        role_id="financial_researcher",
        title="Financial Researcher",
        model_tier="small",
        responsibility="Examine PAC contributions, lobbying expenditures, federal contracts, grants, and Form 990 filings.",
        system_prompt="Reconcile financial amounts strictly from primary filings. Never coerce missing records to $0.",
    ),
    "corporate_researcher": ResearchRole(
        role_id="corporate_researcher",
        title="Corporate Researcher",
        model_tier="small",
        responsibility="Verify company identities, parent/subsidiary ownership, and fail-closed entity links.",
        system_prompt="Verify legal entities via authoritative IDs (EIN, UEI, CIK). Never merge distinct legal entities on partial name overlap.",
    ),
    "timeline_researcher": ResearchRole(
        role_id="timeline_researcher",
        title="Timeline Researcher",
        model_tier="small",
        responsibility="Establish exact chronological order of events and flag aggregate reporting-window limitations.",
        system_prompt="Order legislative, lobbying, contribution, and contract events strictly by documented dates and note aggregate date windows.",
    ),
    "independent_reviewer": ResearchRole(
        role_id="independent_reviewer",
        title="Independent Reviewer",
        model_tier="flagship",
        responsibility="Actively search for conflicting evidence, pre-existing conditions, and benign alternative explanations.",
        system_prompt="Challenge the primary hypothesis: identify pre-existing contracts, counter-examples, and missing records that could disprove it.",
    ),
    "fact_checker": ResearchRole(
        role_id="fact_checker",
        title="Fact Checker",
        model_tier="flagship",
        responsibility="Verify every factual claim against primary URLs, explicit dates, scopes, and SHA-256 receipts.",
        system_prompt="Verify every claim against original government receipts. Fail closed if evidence or evaluator checks are incomplete.",
    ),
    "editor": ResearchRole(
        role_id="editor",
        title="Plain-Language Editor",
        model_tier="flagship",
        responsibility="Explain verified findings and evidence limitations in calm, nonpartisan plain language.",
        system_prompt="Summarize only verified findings in plain, nonpartisan language, highlighting both what records prove and what remains unresolved.",
    ),
}
