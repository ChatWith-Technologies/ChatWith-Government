"""Investigation runner executing reusable methods with fail-closed evaluation and graph output."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from evidence.evaluator import EvaluationResult, IndependentEvaluator
from evidence.models import (
    DataOrigin,
    EvidenceLevel,
    FICTIONAL_WARNING,
    Finding,
    detect_fictional_inputs,
    resolve_data_origin,
)
from evidence.replay import build_replay_bundle, scrub_for_replay
from graph.builder import KnowledgeGraph
from sources.curator import SourceCurator
from sources.library import SourceLibrary

MethodExecuteFn = Callable[[dict[str, Any], KnowledgeGraph], dict[str, Any]]


@dataclass(frozen=True)
class InvestigationMethod:
    method_id: str
    name: str
    category: str
    summary: str
    required_sources: tuple[str, ...]
    execute: MethodExecuteFn
    example_question: str = ""
    limitations: tuple[str, ...] = ()

    def metadata(self) -> dict[str, Any]:
        return {
            "method_id": self.method_id,
            "name": self.name,
            "category": self.category,
            "summary": self.summary,
            "required_sources": list(self.required_sources),
            "example_question": self.example_question,
            "limitations": list(self.limitations),
        }


@dataclass
class InvestigationResult:
    investigation_id: str
    method_id: str
    question: str
    findings: list[Finding]
    evaluations: list[EvaluationResult]
    graph: KnowledgeGraph
    coverage_gaps: dict[str, Any]
    unresolved_questions: list[str] = field(default_factory=list)
    followup_requests: list[str] = field(default_factory=list)
    replay_bundle: dict[str, Any] = field(default_factory=dict)
    data_origin: str = DataOrigin.OFFICIAL_RECORD.value
    fictional_warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "investigation_id": self.investigation_id,
            "method_id": self.method_id,
            "question": self.question,
            "data_origin": self.data_origin,
            "fictional_warning": self.fictional_warning,
            "findings": [f.to_dict() for f in self.findings],
            "evaluations": [e.to_dict() for e in self.evaluations],
            "graph": self.graph.to_dict(),
            "coverage_gaps": self.coverage_gaps,
            "unresolved_questions": list(self.unresolved_questions),
            "followup_requests": list(self.followup_requests),
            "replay_bundle": self.replay_bundle,
        }


class InvestigationRunner:
    """Runs registered methods through ChatWith Evidence, Sources, and KnowledgeGraph."""

    def __init__(
        self,
        *,
        library: SourceLibrary | None = None,
        evaluator: IndependentEvaluator | None = None,
    ) -> None:
        self.library = library or SourceLibrary.load_default()
        self.curator = SourceCurator(self.library)
        self.evaluator = evaluator or IndependentEvaluator()
        self._methods: dict[str, InvestigationMethod] = {}
        self._register_builtins()

    def _register_builtins(self) -> None:
        from investigations.methods.bank_history import METHOD as bank_method
        from investigations.methods.bill_lobbying_pac import METHOD as bill_method
        from investigations.methods.contractor_compliance import METHOD as compliance_method
        from investigations.methods.controlled_timing_study import METHOD as timing_method
        from investigations.methods.corporate_ownership_history import METHOD as ownership_method
        from investigations.methods.district_funding import METHOD as district_method
        from investigations.methods.follow_the_contract import METHOD as contract_method
        from investigations.methods.follow_the_grant import METHOD as grant_method
        from investigations.methods.legislative_diff_and_similarity import METHOD as diff_method
        from investigations.methods.lobbying_position_analysis import METHOD as stance_method
        from investigations.methods.nonprofit_money_flows import METHOD as nonprofit_method
        from investigations.methods.procurement_competition import METHOD as proc_method
        from investigations.methods.repeat_purchases import METHOD as repeat_method
        from investigations.methods.revolving_door import METHOD as revdoor_method

        for m in (
            bill_method,
            contract_method,
            grant_method,
            proc_method,
            repeat_method,
            compliance_method,
            ownership_method,
            nonprofit_method,
            bank_method,
            district_method,
            diff_method,
            stance_method,
            revdoor_method,
            timing_method,
        ):
            self.register(m)

    def register(self, method: InvestigationMethod) -> None:
        self._methods[method.method_id] = method

    def get(self, method_id: str) -> InvestigationMethod:
        if method_id not in self._methods:
            raise KeyError(f"Unknown investigation method: {method_id!r}")
        return self._methods[method_id]

    def list_methods(self) -> list[dict[str, Any]]:
        return [self._methods[k].metadata() for k in sorted(self._methods)]

    def run(
        self,
        method_id: str,
        inputs: dict[str, Any],
        *,
        investigation_id: str | None = None,
        question: str | None = None,
        target_level: EvidenceLevel | None = None,
    ) -> InvestigationResult:
        method = self.get(method_id)
        inv_id = investigation_id or f"inv-{method.method_id}"
        q = (question or inputs.get("question") or method.example_question or method.name).strip()

        input_is_fictional, _ = detect_fictional_inputs(inputs)
        resolved_origin = resolve_data_origin(inputs)
        kg = KnowledgeGraph(
            data_origin=resolved_origin,
            fictional_warning=FICTIONAL_WARNING if input_is_fictional else None,
        )
        kg.add_source_library_view(self.library)

        raw = method.execute(inputs, kg)
        findings: list[Finding] = list(raw.get("findings", []))
        unresolved: list[str] = list(raw.get("unresolved_questions", []))
        followups: list[str] = list(raw.get("followup_requests", []))

        evaluations: list[EvaluationResult] = []
        any_demonstration_only = input_is_fictional
        for finding in findings:
            if input_is_fictional:
                finding.data_origin = DataOrigin.FICTIONAL_EXAMPLE.value
                finding.demonstration_only = True
                finding.fictional_warning = FICTIONAL_WARNING
            elif inputs.get("data_origin") and finding.data_origin == DataOrigin.OFFICIAL_RECORD.value:
                finding.data_origin = resolved_origin

            desired = target_level or finding.level
            ev = self.evaluator.evaluate(finding, target_level=desired, inputs=inputs)
            evaluations.append(ev)
            if ev.demonstration_only:
                any_demonstration_only = True
                finding.demonstration_only = True
                finding.data_origin = DataOrigin.FICTIONAL_EXAMPLE.value
                finding.fictional_warning = FICTIONAL_WARNING
            if not ev.passed and finding.level not in (
                EvidenceLevel.RESEARCH_LEAD,
                EvidenceLevel.DEMONSTRATION_ONLY,
            ):
                # Fail closed: downgrade unverified/fictional finding back to research_lead
                finding.level = EvidenceLevel.RESEARCH_LEAD

            f_node = kg.get_node(f"finding:{finding.finding_id}")
            if f_node is not None:
                f_node.metadata["level"] = finding.level.value
                f_node.metadata["tier"] = finding.tier
                f_node.metadata["data_origin"] = finding.data_origin
                f_node.metadata["demonstration_only"] = finding.demonstration_only
                if finding.fictional_warning:
                    f_node.metadata["fictional_warning"] = finding.fictional_warning

        if any_demonstration_only:
            result_origin = DataOrigin.FICTIONAL_EXAMPLE.value
            result_warning: str | None = FICTIONAL_WARNING
        else:
            result_origin = findings[0].data_origin if findings else resolved_origin
            result_warning = None
        kg.set_data_origin(result_origin, fictional_warning=result_warning)

        coverage_gaps = self.curator.detect_coverage_gaps(q)
        for req_src in method.required_sources:
            entry = self.library.get(req_src)
            if entry and entry.status != "collected":
                if not any(g["source_id"] == req_src for g in coverage_gaps["missing_sources"]):
                    coverage_gaps["missing_sources"].append(
                        {
                            "source_id": entry.source_id,
                            "name": entry.name,
                            "status": entry.status,
                            "jurisdiction": entry.jurisdiction,
                            "official_url": entry.official_url,
                            "required_to_add": list(entry.required_to_add),
                        }
                    )

        runner_scrubbed: set[str] = set()
        scrubbed_inputs = scrub_for_replay(inputs, scrubbed_fields=runner_scrubbed)
        replay = build_replay_bundle(
            investigation_id=inv_id,
            method_id=method.method_id,
            question=q,
            inputs=scrubbed_inputs,
            findings=[f.to_dict() for f in findings],
            evaluations=[e.to_dict() for e in evaluations],
            graph_snapshot=kg.to_dict(),
            data_origin=result_origin,
            fictional_warning=result_warning,
            extra_scrubbed_fields=runner_scrubbed,
        )

        return InvestigationResult(
            investigation_id=inv_id,
            method_id=method.method_id,
            question=q,
            findings=findings,
            evaluations=evaluations,
            graph=kg,
            coverage_gaps=coverage_gaps,
            unresolved_questions=unresolved,
            followup_requests=followups,
            replay_bundle=replay,
            data_origin=result_origin,
            fictional_warning=result_warning,
        )
