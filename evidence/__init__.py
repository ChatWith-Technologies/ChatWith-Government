"""ChatWith Evidence: verification, entity resolution, event ledger, PRR tracker, and reconciliation."""

from evidence.entity_resolution import (
    EntityMatch,
    EntityRecord,
    EntityResolver,
    ExclusionRule,
    evaluate_entity_resolution,
)
from evidence.evaluator import EvaluationCheck, EvaluationResult, IndependentEvaluator
from evidence.ledger import (
    DocumentVersion,
    EvidenceEventLedger,
    KNOWN_SOURCED_RULES,
    RecordsRequestRecord,
    RecordsRequestTracker,
    StatutoryDeadlineRule,
)
from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    EvidenceAvailability,
    EvidenceLevel,
    Finding,
    PrimaryReceipt,
    RelationshipState,
    format_money_decimal,
    make_passage_id,
    parse_money_decimal,
    weakest_confidence,
)
from evidence.reconcile_pac_lda import (
    OrganizationPairComparison,
    attribute_payments_without_multiplication,
    filter_comparisons,
    load_pac_lda_verdicts_csv,
    summarize_comparisons,
)
from evidence.replay import build_replay_bundle, verify_replay_bundle

__all__ = [
    "ClaimKind",
    "ConfidenceTier",
    "DocumentVersion",
    "EntityMatch",
    "EntityRecord",
    "EntityResolver",
    "EvaluationCheck",
    "EvaluationResult",
    "EvidenceAvailability",
    "EvidenceEventLedger",
    "EvidenceLevel",
    "ExclusionRule",
    "Finding",
    "IndependentEvaluator",
    "KNOWN_SOURCED_RULES",
    "OrganizationPairComparison",
    "PrimaryReceipt",
    "RecordsRequestRecord",
    "RecordsRequestTracker",
    "RelationshipState",
    "StatutoryDeadlineRule",
    "attribute_payments_without_multiplication",
    "build_replay_bundle",
    "evaluate_entity_resolution",
    "filter_comparisons",
    "format_money_decimal",
    "load_pac_lda_verdicts_csv",
    "make_passage_id",
    "parse_money_decimal",
    "summarize_comparisons",
    "verify_replay_bundle",
    "weakest_confidence",
]
