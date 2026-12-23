"""Investigation Pipeline Chaining: connect multiple reusable methods into a longer investigation.

Merges findings, evaluations, unresolved questions, and 3-view KnowledgeGraph edges across
chained steps while propagating chain confidence by the weakest necessary link.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from evidence.models import weakest_confidence
from evidence.replay import build_replay_bundle
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationResult, InvestigationRunner


@dataclass
class PipelineStepSpec:
    step_id: str
    method_id: str
    inputs: dict[str, Any]
    question: str | None = None


@dataclass
class ChainedInvestigationResult:
    pipeline_id: str
    question: str
    step_results: list[InvestigationResult] = field(default_factory=list)
    merged_graph: KnowledgeGraph = field(default_factory=KnowledgeGraph)
    chain_confidence: str = "exploratory"
    replay_bundle: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pipeline_id": self.pipeline_id,
            "question": self.question,
            "step_count": len(self.step_results),
            "chain_confidence": self.chain_confidence,
            "steps": [
                {
                    "investigation_id": s.investigation_id,
                    "method_id": s.method_id,
                    "question": s.question,
                    "findings": [f.to_dict() for f in s.findings],
                    "evaluations": [e.to_dict() for e in s.evaluations],
                }
                for s in self.step_results
            ],
            "merged_graph": self.merged_graph.to_dict(),
            "replay_bundle": self.replay_bundle,
        }


def run_investigation_pipeline(
    *,
    pipeline_id: str,
    question: str,
    steps: list[PipelineStepSpec],
    runner: InvestigationRunner | None = None,
) -> ChainedInvestigationResult:
    r = runner or InvestigationRunner()
    merged = KnowledgeGraph()
    merged.add_source_library_view(r.library)

    results: list[InvestigationResult] = []
    all_findings: list[dict[str, Any]] = []
    all_evals: list[dict[str, Any]] = []
    conf_tiers = []

    for step in steps:
        res = r.run(
            step.method_id,
            step.inputs,
            investigation_id=f"{pipeline_id}:{step.step_id}",
            question=step.question or question,
        )
        results.append(res)
        for f in res.findings:
            all_findings.append(f.to_dict())
            conf_tiers.append(f.confidence)
        for e in res.evaluations:
            all_evals.append(e.to_dict())
        for node in res.graph.nodes():
            merged.add_node(node)
        for edge in res.graph.edges():
            merged.add_edge(edge)

    overall_conf = weakest_confidence(conf_tiers).value if conf_tiers else "exploratory"
    replay = build_replay_bundle(
        investigation_id=pipeline_id,
        method_id="pipeline:" + "+".join(s.method_id for s in steps),
        question=question,
        inputs={"step_ids": [s.step_id for s in steps], "methods": [s.method_id for s in steps]},
        findings=all_findings,
        evaluations=all_evals,
        graph_snapshot=merged.to_dict(),
    )
    return ChainedInvestigationResult(
        pipeline_id=pipeline_id,
        question=question,
        step_results=results,
        merged_graph=merged,
        chain_confidence=overall_conf,
        replay_bundle=replay,
    )
