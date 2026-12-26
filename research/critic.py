"""Muckwire-inspired Independent Critic and Coverage Ledger.

Records explicitly what was searched, matched, checked with no result, skipped,
withheld, or unavailable, and runs an independent critic challenge pass separate
from the writer/synthesizer.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from engine.runtime.runner import utc_now_iso
from evidence.models import EvidenceLevel, Finding, check_nonaccusatory_wording
from research.llm import LLMBackend


SEARCH_OUTCOMES = {"searched_matched", "checked_with_no_result"}


@dataclass(frozen=True)
class CoverageEntry:
    source_id: str
    query_scope: str
    outcome: str  # searched_matched | checked_with_no_result | skipped | withheld | unavailable | disabled_pending_legal_review
    record_count: int | None
    detail: str
    fetch_mode: str | None = None
    is_fictional_sample: bool | None = None
    checked_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CoverageLedger:
    """Explicit ledger of everything searched AND everything not searched or unavailable."""

    def __init__(self) -> None:
        self._entries: list[CoverageEntry] = []

    def record(
        self,
        *,
        source_id: str,
        query_scope: str,
        outcome: str,
        record_count: int | None = None,
        detail: str = "",
        fetch_mode: str | None = None,
        is_fictional_sample: bool | None = None,
    ) -> CoverageEntry:
        if outcome in SEARCH_OUTCOMES:
            if fetch_mode != "live_verified" or is_fictional_sample is not False:
                raise ValueError("Search outcomes require a real source query with explicit provenance.")
            if type(record_count) is not int or record_count < 0 or (record_count == 0) != (outcome == "checked_with_no_result"):
                raise ValueError("Record count must agree with the source query outcome.")
        entry = CoverageEntry(
            source_id=source_id,
            query_scope=query_scope,
            outcome=outcome,
            record_count=record_count,
            detail=detail,
            fetch_mode=fetch_mode,
            is_fictional_sample=is_fictional_sample,
        )
        self._entries.append(entry)
        return entry

    def entries(self) -> list[CoverageEntry]:
        return list(self._entries)

    def summary(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for e in self._entries:
            counts[e.outcome] = counts.get(e.outcome, 0) + 1
        return {
            "total_entries": len(self._entries),
            "total_checks": sum(counts.get(key, 0) for key in SEARCH_OUTCOMES),
            "by_outcome": counts,
            "entries": [e.to_dict() for e in self._entries],
        }


@dataclass
class CriticReview:
    verdict: str  # cleared_with_notes | challenges_found | critic_unavailable
    critic_mode: str
    challenges: list[str] = field(default_factory=list)
    missing_checks: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reviewed_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class IndependentCritic:
    """Challenges investigation findings independently of the writer/synthesizer."""

    def __init__(self, *, critic_backend: LLMBackend | None = None) -> None:
        self._backend = critic_backend

    def review(
        self,
        *,
        question: str,
        findings: list[Finding],
        coverage: CoverageLedger,
        force_deterministic: bool = False,
    ) -> CriticReview:
        challenges: list[str] = []
        missing_checks: list[str] = []
        notes: list[str] = []

        if not findings:
            missing_checks.append("No findings were produced for review.")

        for f in findings:
            wording_issues = check_nonaccusatory_wording(f"{f.title} {f.summary}")
            challenges.extend(wording_issues)
            if not f.receipts:
                challenges.append(f"Finding `{f.finding_id}` lacks primary receipts.")
            if not f.limitations:
                challenges.append(f"Finding `{f.finding_id}` does not disclose explicit limitations.")
            if f.level is EvidenceLevel.PUBLISHED_FINDING and not f.editorial_approval:
                challenges.append(f"Finding `{f.finding_id}` marked published_finding without editorial approval.")
            if not f.contradictions and not f.alternative_explanations:
                missing_checks.append(f"Finding `{f.finding_id}` should document at least one alternative explanation.")

        cov_entries = coverage.entries()
        if not any(e.outcome in SEARCH_OUTCOMES for e in cov_entries):
            missing_checks.append("No source records were searched. Catalog entries and supplied examples cannot verify findings.")
        elif findings and not any(e.outcome == "searched_matched" for e in cov_entries):
            missing_checks.append("No record matched the search. Check the evidence for each finding.")
        unavailable = [e.source_id for e in cov_entries if e.outcome in ("unavailable", "withheld", "disabled_pending_legal_review")]
        if unavailable:
            notes.append(f"Coverage gaps remain open for: {', '.join(sorted(set(unavailable)))}.")

        critic_mode = "deterministic_critic"
        if self._backend is not None and not force_deterministic:
            try:
                resp = self._backend.complete(
                    role="independent_critic",
                    model_tier="flagship",
                    system_prompt="Challenge every finding for missing evidence, overclaiming, or omitted counterevidence.",
                    user_prompt=f"Question: {question}\nFindings: {[f.summary for f in findings]}",
                )
                critic_mode = f"independent_llm:{resp.get('model', 'unknown')}"
                notes.append(str(resp.get("content") or ""))
            except Exception as exc:
                return CriticReview(
                    verdict="critic_unavailable",
                    critic_mode="critic_backend_error",
                    challenges=challenges + [f"Independent critic backend unavailable ({exc}); failing closed on critic pass."],
                    missing_checks=missing_checks,
                    notes=notes,
                )

        verdict = "challenges_found" if challenges or missing_checks else "cleared_with_notes"
        return CriticReview(
            verdict=verdict,
            critic_mode=critic_mode,
            challenges=challenges,
            missing_checks=missing_checks,
            notes=notes,
        )
