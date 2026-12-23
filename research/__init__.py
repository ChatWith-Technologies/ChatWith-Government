"""ChatWith Research: concurrent AI coordinator, critic, coverage log, reusable steps, BYOD, and watch/diff."""

from research.critic import CoverageEntry, CoverageLedger, CriticReview, IndependentCritic
from research.engine import AutonomousInvestigationEngine, AutonomousInvestigationReport, ResearchSession, SubTask
from research.failure_review import FailureRecord, FailureReviewLedger
from research.llm import LLMConfig, LLMUnavailableError, LocalOpenAIClient, OfflineDeterministicBackend
from research.roles import RESEARCH_ROLES, ResearchRole
from research.steps import ApprovedResearchToolbox, ResearchStepRecipe, StepExecutionRecord

__all__ = [
    "ApprovedResearchToolbox",
    "AutonomousInvestigationEngine",
    "AutonomousInvestigationReport",
    "CoverageEntry",
    "CoverageLedger",
    "CriticReview",
    "FailureRecord",
    "FailureReviewLedger",
    "IndependentCritic",
    "LLMConfig",
    "LLMUnavailableError",
    "LocalOpenAIClient",
    "OfflineDeterministicBackend",
    "RESEARCH_ROLES",
    "ResearchRole",
    "ResearchSession",
    "ResearchStepRecipe",
    "StepExecutionRecord",
    "SubTask",
]
