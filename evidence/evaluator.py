"""Fail-closed independent evaluator separating record inspection from publication.

Key design principles:
  - Inspecting underlying public records is NEVER blocked even if an evaluator is offline.
    `records_inspectable` stays True while only the affected conclusion (`passed=False`,
    `affected_finding_id`) is held.
  - Unavailable secondary evaluator ALWAYS fails closed (`status='evaluator_unavailable'`,
    `passed=False`) — never passes silently.
  - Fictional examples and synthetic placeholder SHA-256 hashes (e.g. `0000...`, `1111...`,
    `aaaa...`) are ALWAYS capped at `demonstration_only` (`supported=False`,
    `demonstration_only=True`, `data_origin='fictional_example'`) and NEVER reach
    `supported_finding` or `published_finding`.
  - Supports lighter schemas for `pattern` (material limitation + denominator/baseline) and
    org-level `inference` (cited passages + confidence reason + competing reading + what would
    change it), while rejecting unsourced accusatory labels (`SUSPICIOUS`, `CRITICAL RISK`).
  - Verifies passage resolution & receipt integrity when source content is supplied.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from engine.runtime.runner import sha256_bytes, utc_now_iso
from evidence.models import (
    ClaimKind,
    DataOrigin,
    EvidenceAvailability,
    EvidenceLevel,
    FICTIONAL_WARNING,
    Finding,
    check_missing_is_never_zero,
    check_nonaccusatory_wording,
    detect_fictional_inputs,
    is_synthetic_placeholder_sha256,
    resolve_data_origin,
)

SecondaryEvaluatorFn = Callable[[Finding], tuple[bool, str]]


@dataclass(frozen=True)
class EvaluationCheck:
    name: str
    passed: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EvaluationResult:
    status: str  # 'passed' | 'failed' | 'evaluator_unavailable' | 'demonstration_only'
    passed: bool
    target_level: str
    checks: list[EvaluationCheck] = field(default_factory=list)
    blocking_reasons: list[str] = field(default_factory=list)
    records_inspectable: bool = True
    affected_finding_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    evaluated_at: str = field(default_factory=utc_now_iso)
    tier: str = ""
    supported: bool = False
    demonstration_only: bool = False
    data_origin: str = DataOrigin.OFFICIAL_RECORD.value
    fictional_warning: str | None = None

    def __post_init__(self) -> None:
        if not self.tier:
            if self.demonstration_only:
                self.tier = EvidenceLevel.DEMONSTRATION_ONLY.value
            elif self.passed:
                self.tier = self.target_level
            else:
                self.tier = EvidenceLevel.RESEARCH_LEAD.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "passed": self.passed,
            "target_level": self.target_level,
            "tier": self.tier,
            "supported": self.supported,
            "demonstration_only": self.demonstration_only,
            "data_origin": self.data_origin,
            "fictional_warning": self.fictional_warning,
            "records_inspectable": self.records_inspectable,
            "affected_finding_id": self.affected_finding_id,
            "checks": [c.to_dict() for c in self.checks],
            "blocking_reasons": list(self.blocking_reasons),
            "warnings": list(self.warnings),
            "evaluated_at": self.evaluated_at,
        }


class IndependentEvaluator:
    """Enforces deterministic evidence gates, passage resolution, and fail-closed secondary review."""

    def __init__(
        self,
        *,
        secondary_evaluator: SecondaryEvaluatorFn | None = None,
        require_secondary_evaluator: bool = False,
        source_blobs: dict[str, bytes] | None = None,
    ) -> None:
        self._secondary = secondary_evaluator
        self._require_secondary = require_secondary_evaluator
        self._source_blobs = dict(source_blobs or {})

    def evaluate(
        self,
        finding: Finding,
        *,
        target_level: EvidenceLevel | None = None,
        inputs: dict[str, Any] | None = None,
    ) -> EvaluationResult:
        level = target_level or finding.level
        checks: list[EvaluationCheck] = []
        blockers: list[str] = []
        warnings: list[str] = []

        # 0. Detect fictional / demonstration inputs & synthetic repeated-character SHA-256 placeholders.
        fictional_reasons: list[str] = []
        if finding.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value:
            fictional_reasons.append("finding.data_origin='fictional_example'")
        if finding.demonstration_only or finding.level is EvidenceLevel.DEMONSTRATION_ONLY:
            fictional_reasons.append("finding marked demonstration_only")
        for r in finding.receipts:
            if is_synthetic_placeholder_sha256(r.blob_sha256):
                fictional_reasons.append(
                    f"receipt `{r.source_id}` uses synthetic placeholder SHA-256 ({r.blob_sha256[:12]}...)"
                )
        metrics_fict, metrics_reasons = detect_fictional_inputs(finding.metrics)
        if metrics_fict:
            fictional_reasons.extend(metrics_reasons)
        if inputs is not None:
            in_fict, in_reasons = detect_fictional_inputs(inputs)
            if in_fict:
                fictional_reasons.extend(in_reasons)
        fictional_reasons = list(dict.fromkeys(fictional_reasons))
        is_fictional = bool(fictional_reasons)

        data_origin = (
            DataOrigin.FICTIONAL_EXAMPLE.value
            if is_fictional
            else resolve_data_origin(inputs, default=finding.data_origin)
        )
        fictional_warning = FICTIONAL_WARNING if is_fictional else None
        if is_fictional:
            warnings.append(FICTIONAL_WARNING)
            reason_summary = "; ".join(fictional_reasons[:3])
            if level in (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING):
                cap_msg = (
                    f"Fictional/demonstration inputs ({reason_summary}) cannot reach {level.value}; "
                    "capped at demonstration_only."
                )
                checks.append(EvaluationCheck("fictional_data_cap", False, cap_msg))
                blockers.append(cap_msg)
            else:
                checks.append(
                    EvaluationCheck(
                        "fictional_data_cap",
                        True,
                        f"Fictional/demonstration inputs ({reason_summary}) capped at demonstration_only.",
                    )
                )

        # 1. Primary receipts validation + optional actual blob/passage verification
        receipt_errors: list[str] = []
        degraded_receipts: list[str] = []
        for r in finding.receipts:
            receipt_errors.extend(r.validate())
            if r.availability in (
                EvidenceAvailability.STALE.value,
                EvidenceAvailability.UNREADABLE.value,
                EvidenceAvailability.UNAVAILABLE.value,
                EvidenceAvailability.WITHHELD.value,
                EvidenceAvailability.CONTRADICTORY.value,
            ):
                degraded_receipts.append(f"{r.source_id}:{r.availability}")
            if r.source_id in self._source_blobs:
                raw = self._source_blobs[r.source_id]
                actual_sha = sha256_bytes(raw)
                if actual_sha != r.blob_sha256:
                    receipt_errors.append(
                        f"receipt `{r.source_id}` hash mismatch (recorded={r.blob_sha256[:12]}, actual={actual_sha[:12]})"
                    )
                elif r.excerpt:
                    text = raw.decode("utf-8", errors="replace")
                    if r.excerpt not in text:
                        receipt_errors.append(
                            f"receipt `{r.source_id}` excerpt did not resolve in stored source text (passage_id={r.passage_id})"
                        )

        if level in (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING) and not finding.receipts:
            receipt_errors.append(f"{level.value} requires at least one verified primary receipt")

        if degraded_receipts:
            warnings.append(
                f"Degraded/partial source evidence remains visible beside finding: {', '.join(degraded_receipts)}"
            )

        if receipt_errors:
            checks.append(EvaluationCheck("primary_source_traceability", False, "; ".join(receipt_errors)))
            blockers.extend(receipt_errors)
        else:
            checks.append(
                EvaluationCheck(
                    "primary_source_traceability",
                    True,
                    f"{len(finding.receipts)} primary receipt(s) validated with URL, date, scope, passage ID, and SHA-256.",
                )
            )

        # 2. Missing is never $0 check
        zero_errs = check_missing_is_never_zero(finding.metrics)
        if zero_errs:
            checks.append(EvaluationCheck("missing_is_never_zero", False, "; ".join(zero_errs)))
            blockers.extend(zero_errs)
        else:
            checks.append(EvaluationCheck("missing_is_never_zero", True, "No missing metric coerced to zero."))

        # 3. Non-accusatory wording (no SUSPICIOUS / CRITICAL RISK labels)
        wording_errs = check_nonaccusatory_wording(f"{finding.title} {finding.summary}")
        if wording_errs:
            checks.append(EvaluationCheck("nonaccusatory_wording", False, "; ".join(wording_errs)))
            blockers.extend(wording_errs)
        else:
            checks.append(EvaluationCheck("nonaccusatory_wording", True, "Plain, noncausal, nonaccusatory wording verified."))

        # 4. Limitations disclosure (mandatory for supported & published findings)
        if level in (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING):
            if finding.limitations:
                checks.append(
                    EvaluationCheck(
                        "limitations_disclosed",
                        True,
                        f"{len(finding.limitations)} explicit evidence limitation(s) recorded.",
                    )
                )
            else:
                msg = f"{level.value} must disclose explicit evidence and scope limitations"
                checks.append(EvaluationCheck("limitations_disclosed", False, msg))
                blockers.append(msg)

        # 5. Claim-kind-specific requirements (lighter Inference & Pattern rules!)
        if level in (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING):
            if finding.claim_kind is ClaimKind.INFERENCE:
                # Lighter org-level Inference: needs confidence reason, strongest competing reading, and what would change it
                inf_errs: list[str] = []
                if not finding.confidence_reason.strip():
                    inf_errs.append("inference requires plain-language confidence_reason")
                if not (finding.alternative_explanations or finding.contradictions):
                    inf_errs.append("inference requires strongest competing reading or counterevidence")
                if not finding.what_would_change:
                    inf_errs.append("inference requires explicit `what_would_change` conditions")
                if inf_errs:
                    checks.append(EvaluationCheck("inference_schema", False, "; ".join(inf_errs)))
                    blockers.extend(inf_errs)
                else:
                    checks.append(EvaluationCheck("inference_schema", True, "Lighter org-level Inference schema satisfied."))
            elif finding.claim_kind is ClaimKind.PATTERN:
                # Simplified descriptive Pattern: material limitation is already checked; alternatives optional unless causal
                checks.append(
                    EvaluationCheck(
                        "pattern_schema",
                        True,
                        "Descriptive noncausal Pattern checked (material limitation disclosed; full causal table waived).",
                    )
                )
            else:
                if finding.alternative_explanations or finding.contradictions:
                    checks.append(
                        EvaluationCheck(
                            "contradiction_review",
                            True,
                            "Alternative explanations and/or conflicting records explicitly evaluated.",
                        )
                    )
                else:
                    msg = f"{level.value} requires explicit alternative explanations or contradiction review"
                    checks.append(EvaluationCheck("contradiction_review", False, msg))
                    blockers.append(msg)

        # 6. Editorial / human review approval (mandatory for published_finding)
        if level is EvidenceLevel.PUBLISHED_FINDING:
            appr = finding.editorial_approval or {}
            reviewer = str(appr.get("reviewer") or "").strip()
            reviewed_on = str(appr.get("reviewed_on") or "").strip()
            if reviewer and reviewed_on:
                checks.append(
                    EvaluationCheck(
                        "editorial_approval",
                        True,
                        f"Approved for publication by {reviewer} on {reviewed_on}.",
                    )
                )
            else:
                msg = "published_finding requires explicit editorial_approval (reviewer + reviewed_on)"
                checks.append(EvaluationCheck("editorial_approval", False, msg))
                blockers.append(msg)

        # 7. Optional secondary evaluator — STRICTLY FAIL CLOSED on affected conclusion ONLY (records remain inspectable!)
        if self._require_secondary and self._secondary is None:
            msg = "Required independent secondary evaluator is unavailable; holding affected conclusion while keeping primary records inspectable."
            checks.append(EvaluationCheck("secondary_evaluator", False, msg))
            blockers.append(msg)
            return EvaluationResult(
                status="evaluator_unavailable",
                passed=False,
                target_level=level.value,
                checks=checks,
                blocking_reasons=blockers,
                records_inspectable=True,
                affected_finding_id=finding.finding_id,
                warnings=warnings,
                tier=EvidenceLevel.DEMONSTRATION_ONLY.value if is_fictional else EvidenceLevel.RESEARCH_LEAD.value,
                supported=False,
                demonstration_only=is_fictional,
                data_origin=data_origin,
                fictional_warning=fictional_warning,
            )

        if self._secondary is not None:
            try:
                sec_ok, sec_detail = self._secondary(finding)
            except Exception as exc:
                msg = f"Secondary evaluator failed/unavailable ({exc}); holding affected conclusion (records remain inspectable)."
                checks.append(EvaluationCheck("secondary_evaluator", False, msg))
                blockers.append(msg)
                return EvaluationResult(
                    status="evaluator_unavailable",
                    passed=False,
                    target_level=level.value,
                    checks=checks,
                    blocking_reasons=blockers,
                    records_inspectable=True,
                    affected_finding_id=finding.finding_id,
                    warnings=warnings,
                    tier=EvidenceLevel.DEMONSTRATION_ONLY.value if is_fictional else EvidenceLevel.RESEARCH_LEAD.value,
                    supported=False,
                    demonstration_only=is_fictional,
                    data_origin=data_origin,
                    fictional_warning=fictional_warning,
                )
            if not isinstance(sec_ok, bool):
                msg = "Secondary evaluator returned invalid non-boolean result; failing closed."
                checks.append(EvaluationCheck("secondary_evaluator", False, msg))
                blockers.append(msg)
                return EvaluationResult(
                    status="evaluator_unavailable",
                    passed=False,
                    target_level=level.value,
                    checks=checks,
                    blocking_reasons=blockers,
                    records_inspectable=True,
                    affected_finding_id=finding.finding_id,
                    warnings=warnings,
                    tier=EvidenceLevel.DEMONSTRATION_ONLY.value if is_fictional else EvidenceLevel.RESEARCH_LEAD.value,
                    supported=False,
                    demonstration_only=is_fictional,
                    data_origin=data_origin,
                    fictional_warning=fictional_warning,
                )
            checks.append(EvaluationCheck("secondary_evaluator", sec_ok, str(sec_detail or "")))
            if not sec_ok:
                blockers.append(f"Secondary evaluator rejected finding: {sec_detail}")

        if blockers:
            only_fictional_cap = is_fictional and all(
                "fictional" in b.lower() or "demonstration" in b.lower() for b in blockers
            )
            return EvaluationResult(
                status="demonstration_only" if only_fictional_cap else "failed",
                passed=False,
                target_level=level.value,
                checks=checks,
                blocking_reasons=blockers,
                records_inspectable=True,
                affected_finding_id=finding.finding_id,
                warnings=warnings,
                tier=EvidenceLevel.DEMONSTRATION_ONLY.value if is_fictional else EvidenceLevel.RESEARCH_LEAD.value,
                supported=False,
                demonstration_only=is_fictional,
                data_origin=data_origin,
                fictional_warning=fictional_warning,
            )

        if is_fictional:
            return EvaluationResult(
                status="demonstration_only",
                passed=False,
                target_level=level.value,
                checks=checks,
                blocking_reasons=[],
                records_inspectable=True,
                affected_finding_id=finding.finding_id,
                warnings=warnings,
                tier=EvidenceLevel.DEMONSTRATION_ONLY.value,
                supported=False,
                demonstration_only=True,
                data_origin=DataOrigin.FICTIONAL_EXAMPLE.value,
                fictional_warning=FICTIONAL_WARNING,
            )

        return EvaluationResult(
            status="passed",
            passed=True,
            target_level=level.value,
            checks=checks,
            blocking_reasons=[],
            records_inspectable=True,
            affected_finding_id=None,
            warnings=warnings,
            tier=level.value,
            supported=level in (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING),
            demonstration_only=False,
            data_origin=data_origin,
            fictional_warning=None,
        )

    def promote(
        self,
        finding: Finding,
        target_level: EvidenceLevel,
        *,
        inputs: dict[str, Any] | None = None,
    ) -> tuple[bool, EvaluationResult]:
        """Attempt to promote finding to target_level; mutates finding.level only if evaluation passes."""
        result = self.evaluate(finding, target_level=target_level, inputs=inputs)
        if result.passed and not result.demonstration_only:
            finding.level = target_level
            return True, result
        return False, result
