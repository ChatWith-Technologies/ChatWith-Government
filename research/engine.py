"""Bounded Concurrent Multi-Role Research Coordinator with Pause/Cancel/Redirect/Retry/Resume.

Implements Pillar 2 of the complete platform:
  - Dependent & independent task DAG executed concurrently with ThreadPoolExecutor,
    chaining upstream dependency outputs into downstream review, fact-checking, and editing roles.
  - Bounded depth, max steps, work-item limit, and wall-clock time budget.
  - Result caching & duplicate-work detection by task signature hash.
  - Live session controls: pause, cancel, redirect, retry, and disk-persisted resume.
  - Connects the 8 specialized roles to allowlisted read-only tools (NO shell access).
  - Integrates Muckwire's IndependentCritic + CoverageLedger and Deep-Loop's FailureReviewLedger.
  - Explicitly distinguishes local_llm vs remote_openai vs remote_anthropic vs deterministic_tool
    vs offline_deterministic per task, reporting model used, runtime_ms, and honest cost estimates.
"""

from __future__ import annotations

import inspect
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engine.runtime.runner import sha256_bytes, utc_now_iso
from evidence.evaluator import IndependentEvaluator
from evidence.models import EvidenceLevel
from investigations.runner import InvestigationResult, InvestigationRunner
from research.critic import CoverageLedger, CriticReview, IndependentCritic
from research.failure_review import FailureReviewLedger
from research.llm import (
    LLMBackend,
    LLMConfig,
    LLMUnavailableError,
    OfflineDeterministicBackend,
    create_llm_backend,
    guard_private_byod_for_backend,
    is_remote_backend,
)
from research.roles import RESEARCH_ROLES
from research.steps import ApprovedResearchToolbox
from sources.curator import IntegrationProposal, SourceCurator
from sources.library import SourceLibrary

_SEARCH_STOPWORDS = frozenset(
    {
        "who", "what", "where", "when", "why", "how", "did", "does", "the", "and", "for",
        "with", "from", "that", "this", "into", "about", "have", "has", "had", "are", "was",
        "were", "been", "can", "could", "would", "should", "any", "all", "which", "tried",
        "shape", "gave", "show", "list", "find", "check", "look", "their", "they", "them",
        "our", "your", "over", "under", "more", "most", "some", "many", "much", "than",
        "then", "there", "here", "found", "made", "make", "get", "got", "use", "used",
    }
)

_TOKEN_NORMALIZATIONS: dict[str, str] = {
    "lobbied": "lobby",
    "lobbying": "lobby",
    "lobbyists": "lobby",
    "lobbyist": "lobby",
    "bills": "bill",
    "votes": "vote",
    "voted": "vote",
    "voting": "vote",
    "lawmakers": "congress",
    "lawmaker": "congress",
    "senators": "senate",
    "contracts": "contract",
    "contractors": "contract",
    "contractor": "contract",
    "grants": "grant",
    "inspections": "inspection",
    "violations": "violation",
    "recalls": "recall",
    "banks": "bank",
    "purchases": "purchas",
    "purchasing": "purchas",
    "nonprofits": "nonprofit",
    "contributions": "contribution",
    "donations": "contribution",
    "disbursements": "disbursement",
    "filings": "filing",
    "facilities": "facility",
    "amendments": "amendment",
    "environmental": "epa",
}

_LEGISLATIVE_PREFERRED = frozenset(
    {"bill", "vote", "congress", "senate", "house", "amendment", "statute", "law", "regulation", "rule", "cbo", "register", "lobby", "clause"}
)
_FINANCIAL_PREFERRED = frozenset(
    {"campaign", "money", "pac", "fec", "contribution", "disbursement", "contract", "grant", "spending", "purchas", "checkbook", "bank", "fdic", "990", "nonprofit", "irs", "procurement", "award", "lobby"}
)

# Per-million-token (input, output) reference pricing for remote API cost estimation
_REMOTE_USD_PER_M_TOKENS: dict[tuple[str, str], tuple[float, float]] = {
    ("remote_openai", "small"): (0.15, 0.60),
    ("remote_openai", "flagship"): (2.50, 10.00),
    ("remote_anthropic", "small"): (0.80, 4.00),
    ("remote_anthropic", "flagship"): (3.00, 15.00),
}


def _execution_mode_for_backend(backend_mode: str, has_tool: bool) -> str:
    if backend_mode == "local_openai_compatible":
        return "local_llm"
    if backend_mode == "openai_compatible":
        return "remote_openai"
    if backend_mode == "anthropic_compatible":
        return "remote_anthropic"
    return "deterministic_tool" if has_tool else "offline_deterministic"


def _estimate_task_cost_usd(
    execution_mode: str,
    model_tier: str,
    prompt_text: str,
    output_text: str,
    usage: dict[str, Any] | None = None,
) -> float:
    if execution_mode not in ("remote_openai", "remote_anthropic"):
        return 0.0
    tier = "small" if model_tier == "small" else "flagship"
    in_rate, out_rate = _REMOTE_USD_PER_M_TOKENS[(execution_mode, tier)]
    in_tokens = None
    out_tokens = None
    if isinstance(usage, dict):
        in_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
        out_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    if not isinstance(in_tokens, (int, float)) or in_tokens <= 0:
        in_tokens = max(1, len(prompt_text) // 4)
    if not isinstance(out_tokens, (int, float)) or out_tokens <= 0:
        out_tokens = max(1, len(output_text) // 4)
    raw_cost = (float(in_tokens) * in_rate + float(out_tokens) * out_rate) / 1_000_000.0
    return max(0.000001, round(raw_cost, 6))


@dataclass
class SubTask:
    task_id: str
    role_id: str
    model_tier: str
    objective: str
    status: str = "pending"  # pending | running | completed | paused | cancelled | failed | cached
    output_summary: str = ""
    depth: int = 0
    depends_on: list[str] = field(default_factory=list)
    tool_step_id: str | None = None
    execution_mode: str = "offline_deterministic"  # local_llm | remote_openai | remote_anthropic | deterministic_tool | offline_deterministic
    model_used: str = "offline-deterministic"
    runtime_ms: float = 0.0
    estimated_cost_usd: float = 0.0
    signature_hash: str = ""
    attempts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AutonomousInvestigationReport:
    investigation_id: str
    question: str
    backend_mode: str
    selected_method_id: str | None
    plan: list[SubTask]
    method_result: InvestigationResult | None
    coverage_gaps: dict[str, Any]
    integration_proposals: list[IntegrationProposal] = field(default_factory=list)
    editorial_brief: str = ""
    unresolved_questions: list[str] = field(default_factory=list)
    session_status: str = "completed"  # completed | paused | cancelled | budget_reached | llm_unavailable
    llm_error: str | None = None
    coverage_ledger: dict[str, Any] = field(default_factory=dict)
    critic_review: dict[str, Any] | None = None
    duplicate_tasks_reused: int = 0
    total_runtime_ms: float = 0.0
    estimated_cost_usd: float = 0.0
    redirect_history: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "investigation_id": self.investigation_id,
            "question": self.question,
            "backend_mode": self.backend_mode,
            "selected_method_id": self.selected_method_id,
            "session_status": self.session_status,
            "llm_error": self.llm_error,
            "plan": [t.to_dict() for t in self.plan],
            "method_result": self.method_result.to_dict() if self.method_result else None,
            "coverage_gaps": self.coverage_gaps,
            "coverage_ledger": self.coverage_ledger,
            "critic_review": self.critic_review,
            "integration_proposals": [p.to_dict() for p in self.integration_proposals],
            "editorial_brief": self.editorial_brief,
            "unresolved_questions": list(self.unresolved_questions),
            "duplicate_tasks_reused": self.duplicate_tasks_reused,
            "total_runtime_ms": self.total_runtime_ms,
            "estimated_cost_usd": self.estimated_cost_usd,
            "redirect_history": list(self.redirect_history),
        }


class ResearchSession:
    """Stateful, interruptible, resumable investigation session persisted to disk."""

    def __init__(
        self,
        *,
        investigation_id: str,
        question: str,
        tasks: list[SubTask],
        checkpoint_dir: Path | None = None,
    ) -> None:
        self.investigation_id = investigation_id
        self.question = question
        self.tasks = tasks
        self.status = "running"
        self.redirect_history: list[str] = []
        self.checkpoint_dir = checkpoint_dir.resolve() if checkpoint_dir else None
        self.updated_at = utc_now_iso()

    def pause(self) -> None:
        self.status = "paused"
        self.save_checkpoint()

    def cancel(self) -> None:
        self.status = "cancelled"
        for t in self.tasks:
            if t.status in ("pending", "paused"):
                t.status = "cancelled"
        self.save_checkpoint()

    def redirect(self, new_instruction: str) -> None:
        """Steer an in-progress or paused investigation without losing completed work."""
        self.redirect_history.append(new_instruction.strip())
        for t in self.tasks:
            if t.status in ("pending", "paused"):
                t.objective = f"{t.objective} [Steered: {new_instruction.strip()}]"
        if self.status == "paused":
            self.status = "running"
        self.save_checkpoint()

    def mark_retry(self, task_id: str) -> None:
        for t in self.tasks:
            if t.task_id == task_id:
                t.status = "pending"
                t.output_summary = ""
                break
        if self.status in ("paused", "failed"):
            self.status = "running"
        self.save_checkpoint()

    def save_checkpoint(self) -> Path | None:
        if not self.checkpoint_dir:
            return None
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        path = self.checkpoint_dir / f"{self.investigation_id}.session.json"
        payload = {
            "schema": "chatwith.research-session.v1",
            "investigation_id": self.investigation_id,
            "question": self.question,
            "status": self.status,
            "redirect_history": self.redirect_history,
            "updated_at": utc_now_iso(),
            "tasks": [t.to_dict() for t in self.tasks],
        }
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load_checkpoint(cls, path: Path) -> "ResearchSession":
        data = json.loads(path.read_text(encoding="utf-8"))
        tasks = [SubTask(**t) for t in data.get("tasks", [])]
        sess = cls(
            investigation_id=data["investigation_id"],
            question=data["question"],
            tasks=tasks,
            checkpoint_dir=path.parent,
        )
        sess.status = data.get("status", "paused")
        sess.redirect_history = list(data.get("redirect_history", []))
        return sess


class AutonomousInvestigationEngine:
    """Concurrent, bounded multi-role research coordinator with caching, critic, and recovery."""

    def __init__(
        self,
        *,
        library: SourceLibrary | None = None,
        evaluator: IndependentEvaluator | None = None,
        backend: LLMBackend | None = None,
        critic_backend: LLMBackend | None = None,
        llm_config: LLMConfig | None = None,
        failure_ledger: FailureReviewLedger | None = None,
        max_workers: int = 4,
    ) -> None:
        self.library = library or SourceLibrary.load_default()
        self.curator = SourceCurator(self.library)
        self.toolbox = ApprovedResearchToolbox(self.library)
        self.evaluator = evaluator or IndependentEvaluator()
        self.runner = InvestigationRunner(library=self.library, evaluator=self.evaluator)
        self.critic = IndependentCritic(critic_backend=critic_backend)
        self.failure_ledger = failure_ledger or FailureReviewLedger(opt_in=True)
        self.max_workers = max(1, min(8, max_workers))
        self._result_cache: dict[str, dict[str, Any]] = {}
        if backend is not None:
            self.backend: LLMBackend = backend
        else:
            self.backend = create_llm_backend(llm_config)

    def select_method(self, question: str, explicit_method: str | None = None) -> str | None:
        if explicit_method:
            return explicit_method
        q = question.lower()
        if "timing" in q or "permutation" in q or "cluster" in q:
            return "controlled_timing_study"
        if ("stance" in q or "position" in q) and "lobby" in q:
            return "lobbying_position_analysis"
        if "revolving door" in q or "former staff" in q or "covered position" in q:
            return "revolving_door"
        if ("lobb" in q or "pac" in q or "contribut" in q or "campaign money" in q) and (
            "bill" in q or "vote" in q or "shape" in q or "h.r." in q or "lawmaker" in q
        ):
            return "bill_lobbying_pac"
        if "grant" in q and ("subrecipient" in q or "subaward" in q or "flow" in q):
            return "follow_the_grant"
        if "sole source" in q or "sole-source" in q or "competition" in q or "emergency procurement" in q:
            return "procurement_competition"
        if "subsidiar" in q or "ownership" in q or "parent company" in q:
            return "corporate_ownership_history"
        if "bank" in q or "fdic" in q:
            return "bank_history"
        if "district" in q and ("census" in q or "funding" in q or "per capita" in q):
            return "district_funding"
        if "amendment" in q or "bill version" in q or "similar wording" in q:
            return "legislative_diff_and_similarity"
        if "contract" in q and ("bill" in q or "enact" in q or "clause" in q or "lobby" in q):
            return "follow_the_contract"
        if "purchas" in q or "checkbook" in q or "duplicate" in q or "card" in q:
            return "repeat_purchases"
        if any(k in q for k in ("990", "nonprofit", "charity")) and "grant" in q:
            return "nonprofit_money_flows"
        if any(k in q for k in ("epa", "osha", "safety", "environmental", "990", "nonprofit")):
            return "contractor_compliance"
        return None

    def decompose_tasks(self, question: str, method_id: str | None, *, max_depth: int = 3) -> list[SubTask]:
        """Build a bounded DAG of dependent & independent tasks across the 8 roles."""
        specs = [
            ("t1-plan", "investigation_planner", f"Scope question and catalog sources for: {question}", 0, [], "detect_coverage_gaps"),
            ("t2-leg", "legislative_researcher", "Inspect bills, clauses, amendments, and recorded roll-call votes.", 1, ["t1-plan"], "search_source_library"),
            ("t3-fin", "financial_researcher", "Inspect lobbying filings, PAC disbursements, contracts, grants, or spending rows.", 1, ["t1-plan"], "search_source_library"),
            ("t4-corp", "corporate_researcher", "Resolve organizations using fail-closed authoritative IDs and exclusions.", 1, ["t1-plan"], "suggest_join_paths"),
            ("t5-time", "timeline_researcher", "Align chronological sequence and flag aggregate reporting windows.", 1, ["t1-plan"], None),
            ("t6-rev", "independent_reviewer", "Identify pre-existing conditions, conflicting votes, and alternative explanations.", 2, ["t2-leg", "t3-fin", "t4-corp", "t5-time"], None),
            ("t7-fact", "fact_checker", "Run IndependentEvaluator on every finding's URLs, dates, scopes, and SHA-256 receipts.", 2, ["t2-leg", "t3-fin", "t4-corp", "t5-time"], None),
            ("t8-edit", "editor", "Draft plain-language nonpartisan brief stating verified findings and open questions.", 3, ["t6-rev", "t7-fact"], None),
        ]
        tasks: list[SubTask] = []
        for tid, role_id, obj, depth, deps, tool_id in specs:
            if depth > max_depth:
                continue
            role = RESEARCH_ROLES[role_id]
            full_obj = obj + (f" [method={method_id}]" if method_id and role_id == "investigation_planner" else "")
            sig = sha256_bytes(f"{role_id}|{full_obj}|{tool_id}".encode("utf-8"))[:16]
            tasks.append(
                SubTask(
                    task_id=tid,
                    role_id=role_id,
                    model_tier=role.model_tier,
                    objective=full_obj,
                    status="pending",
                    depth=depth,
                    depends_on=list(deps),
                    tool_step_id=tool_id,
                    signature_hash=sig,
                )
            )
        return tasks

    def _derive_search_keyword(self, question: str, role_id: str) -> str:
        """Derive a targeted catalog search keyword dynamically from `question` (never hardcoded)."""
        raw_tokens = re.findall(r"[a-z0-9]+", question.lower())
        candidates: list[str] = []
        seen: set[str] = set()
        for tok in raw_tokens:
            if tok in _SEARCH_STOPWORDS:
                continue
            if len(tok) < 3 and tok not in ("hr",):
                continue
            norm = _TOKEN_NORMALIZATIONS.get(tok, tok)
            for item in (norm, tok):
                if item not in seen:
                    seen.add(item)
                    candidates.append(item)

        preferred_set = (
            _LEGISLATIVE_PREFERRED
            if role_id == "legislative_researcher"
            else _FINANCIAL_PREFERRED
        )
        preferred = [c for c in candidates if c in preferred_set]
        other = [c for c in candidates if c not in preferred_set]

        for tok in preferred:
            if self.library.search(tok):
                return tok
        for tok in other:
            if self.library.search(tok):
                return tok
        if preferred:
            return preferred[0]
        if candidates:
            return candidates[0]
        return ""

    def _complete_with_backend(
        self,
        *,
        role: str,
        model_tier: str,
        system_prompt: str,
        user_prompt: str,
        contains_private_byod: bool,
        backend: LLMBackend | None = None,
    ) -> dict[str, Any]:
        active = backend if backend is not None else self.backend
        guard_private_byod_for_backend(active, contains_private_byod=contains_private_byod)
        kwargs: dict[str, Any] = {
            "role": role,
            "model_tier": model_tier,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
        }
        try:
            sig = inspect.signature(active.complete)
            if "contains_private_byod" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                kwargs["contains_private_byod"] = contains_private_byod
        except (TypeError, ValueError):
            pass
        return active.complete(**kwargs)

    def _run_single_task(
        self,
        task: SubTask,
        question: str,
        context_summary: str,
        *,
        upstream_outputs: dict[str, str] | None = None,
        relevant_sources: list[str] | None = None,
        contains_private_byod: bool = False,
        backend: LLMBackend | None = None,
    ) -> tuple[SubTask, bool]:
        active = backend if backend is not None else self.backend
        upstream_items = sorted((upstream_outputs or {}).items())
        # Most role objectives are shared across questions. Do not reuse a
        # sample analysis or a different question as this run's search result.
        cache_key = sha256_bytes(
            json.dumps([task.signature_hash, question, context_summary, upstream_items, active.mode]).encode("utf-8")
        )
        if cache_key in self._result_cache:
            cached = self._result_cache[cache_key]
            task.status = "cached"
            task.output_summary = cached["output_summary"]
            task.execution_mode = cached["execution_mode"]
            task.model_used = cached["model_used"]
            task.runtime_ms = 0.0
            task.estimated_cost_usd = 0.0
            return task, True

        t0 = time.perf_counter()
        task.attempts += 1
        tool_note = ""
        if task.tool_step_id:
            tool_params: dict[str, Any]
            if task.tool_step_id == "detect_coverage_gaps":
                tool_params = {"question": question}
            elif task.tool_step_id == "search_source_library":
                derived_query = self._derive_search_keyword(question, task.role_id)
                tool_params = {"query": derived_query}
            elif task.tool_step_id == "suggest_join_paths":
                rel = list(relevant_sources or [])
                if len(rel) >= 2:
                    tool_params = {"start_source": rel[0], "end_source": rel[1]}
                else:
                    tool_params = {"start_source": "senate_lda", "end_source": "fec"}
            else:
                tool_params = {}
            rec = self.toolbox.invoke(task.tool_step_id, tool_params)
            query_tag = f"(query={tool_params['query']!r})" if "query" in tool_params else ""
            tool_note = f" [tool:{task.tool_step_id}{query_tag} -> {rec.summary}]"

        upstream_block = ""
        if upstream_items:
            dep_lines = [f"- {dep_id}: {summary}" for dep_id, summary in upstream_items if summary]
            if dep_lines:
                upstream_block = "\nUpstream dependency outputs:\n" + "\n".join(dep_lines)

        role = RESEARCH_ROLES[task.role_id]
        user_prompt = (
            f"Question: {question}\n"
            f"Objective: {task.objective}\n"
            f"Unverified context: {context_summary}{tool_note}{upstream_block}"
        )
        resp = self._complete_with_backend(
            role=role.role_id,
            model_tier=role.model_tier,
            system_prompt=role.system_prompt,
            user_prompt=user_prompt,
            contains_private_byod=contains_private_byod,
            backend=active,
        )
        task.runtime_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        task.status = "completed"
        task.execution_mode = _execution_mode_for_backend(active.mode, bool(task.tool_step_id))
        task.model_used = str(resp.get("model") or active.mode)
        content = str(resp.get("content") or "")
        task.estimated_cost_usd = _estimate_task_cost_usd(
            task.execution_mode,
            role.model_tier,
            role.system_prompt + "\n" + user_prompt,
            content,
            usage=resp.get("usage") if isinstance(resp.get("usage"), dict) else None,
        )
        task.output_summary = content + tool_note
        self._result_cache[cache_key] = {
            "output_summary": task.output_summary,
            "execution_mode": task.execution_mode,
            "model_used": task.model_used,
        }
        return task, False

    def investigate(
        self,
        question: str,
        *,
        method_id: str | None = None,
        inputs: dict[str, Any] | None = None,
        investigation_id: str | None = None,
        target_level: EvidenceLevel | None = None,
        record_coverage_gaps: bool = True,
        max_depth: int = 3,
        max_steps: int = 16,
        time_budget_seconds: float = 60.0,
        session: ResearchSession | None = None,
        checkpoint_dir: Path | None = None,
        contains_private_byod: bool = False,
        local_only: bool = False,
    ) -> AutonomousInvestigationReport:
        t_start = time.perf_counter()
        chosen_method = self.select_method(question, explicit_method=method_id)
        inv_id = investigation_id or (session.investigation_id if session else f"auto-{chosen_method or 'discovery'}")
        has_private_byod = bool(
            contains_private_byod
            or (isinstance(inputs, dict) and (inputs.get("isolated_private_workspace") or inputs.get("private_byod_excerpts")))
            or inv_id.startswith("byod-")
        )
        active_backend: LLMBackend = (
            OfflineDeterministicBackend()
            if (local_only or has_private_byod)
            else self.backend
        )
        guard_private_byod_for_backend(active_backend, contains_private_byod=has_private_byod)

        active_session = session or ResearchSession(
            investigation_id=inv_id,
            question=question,
            tasks=self.decompose_tasks(question, chosen_method, max_depth=max_depth),
            checkpoint_dir=checkpoint_dir,
        )

        # 1. Coverage ledger & gap detection
        coverage = CoverageLedger()
        gaps = self.curator.detect_coverage_gaps(question)
        proposals: list[IntegrationProposal] = []
        # These tools inspect catalog metadata only. A pack, a supplied example or
        # a method result cannot establish that a query ran against agency records.
        for sid in gaps["collected_sources"]:
            coverage.record(
                source_id=sid,
                query_scope=question[:80],
                outcome="skipped",
                detail="Catalog profile found. No source records were searched.",
            )
        for missing in gaps["missing_sources"]:
            sid = missing["source_id"]
            outcome = "disabled_pending_legal_review" if sid == "icij_offshore_leaks" else "skipped"
            coverage.record(
                source_id=sid,
                query_scope=question[:80],
                outcome=outcome,
                detail="Catalog lists a coverage gap. No source records were searched.",
            )
            if record_coverage_gaps:
                self.curator.record_anonymized_gap(
                    source_id=sid,
                    topic_label=missing["name"],
                    jurisdiction=missing["jurisdiction"],
                )
                self.failure_ledger.record_failure(
                    failure_key=f"missing-src-{sid}",
                    category="missing_source",
                    topic_label=missing["name"],
                    source_id=sid,
                )
            proposals.append(self.curator.generate_integration_proposal(sid))

        # 2. Deterministic method execution when inputs are supplied
        method_result: InvestigationResult | None = None
        if chosen_method and inputs is not None:
            method_result = self.runner.run(
                chosen_method,
                inputs,
                investigation_id=inv_id,
                question=question,
                target_level=target_level,
            )

        context_summary = (
            "Analysis of supplied inputs only. " + method_result.findings[0].summary
            if method_result and method_result.findings
            else f"Catalog only. No source records were searched. Profiles: {gaps['relevant_sources']}"
        )

        # 3. Concurrent bounded DAG execution respecting pause/cancel/budget and upstream chaining
        steps_executed = 0
        dup_reused = 0
        session_status = "completed"
        done_states = {"completed", "cached"}

        while True:
            if active_session.status in ("paused", "cancelled"):
                session_status = active_session.status
                break
            if (time.perf_counter() - t_start) > time_budget_seconds or steps_executed >= max_steps:
                session_status = "budget_reached"
                break

            completed_outputs = {
                t.task_id: t.output_summary
                for t in active_session.tasks
                if t.status in done_states
            }
            ready = [
                t for t in active_session.tasks
                if t.status == "pending" and all(dep in completed_outputs for dep in t.depends_on)
            ]
            if not ready:
                break

            remaining_budget = max_steps - steps_executed
            batch = ready[:remaining_budget]
            llm_error_msg: str | None = None
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(batch))) as pool:
                fut_to_task = {
                    pool.submit(
                        self._run_single_task,
                        task,
                        question,
                        context_summary,
                        upstream_outputs={dep: completed_outputs[dep] for dep in task.depends_on if dep in completed_outputs},
                        relevant_sources=gaps["relevant_sources"],
                        contains_private_byod=has_private_byod,
                        backend=active_backend,
                    ): task
                    for task in batch
                }
                for fut in as_completed(fut_to_task):
                    task_obj = fut_to_task[fut]
                    try:
                        _, was_cached = fut.result()
                    except LLMUnavailableError as exc:
                        task_obj.status = "failed"
                        task_obj.output_summary = f"LLM unavailable: {exc}"
                        llm_error_msg = str(exc)
                        session_status = "llm_unavailable"
                        continue
                    steps_executed += 1
                    if was_cached:
                        dup_reused += 1
            active_session.save_checkpoint()
            if session_status == "llm_unavailable":
                break

        # 4. Independent Muckwire-style critic pass
        force_det_critic = bool(local_only or has_private_byod)
        active_critic = (
            IndependentCritic(critic_backend=None)
            if force_det_critic
            else self.critic
        )
        critic_res: CriticReview = active_critic.review(
            question=question,
            findings=method_result.findings if method_result else [],
            coverage=coverage,
            force_deterministic=force_det_critic,
        )

        unresolved = list(method_result.unresolved_questions) if method_result else []
        for missing in gaps["missing_sources"]:
            unresolved.append(
                f"Check the records for {missing['name']} ({missing['source_id']}). The catalog lists a coverage gap."
            )

        t8_task = next((t for t in active_session.tasks if t.task_id == "t8-edit"), None)
        if session_status == "llm_unavailable":
            brief = (
                "Configured LLM backend was unavailable; no model commentary was generated. "
                f"Detail: {llm_error_msg or 'connection error'}. "
                "Deterministic source records remain inspectable without an active model."
            )
        elif (
            active_backend.mode != "offline_deterministic"
            and t8_task is not None
            and t8_task.status in done_states
            and t8_task.output_summary.strip()
        ):
            brief = t8_task.output_summary.strip()
        elif method_result and method_result.findings:
            f0 = method_result.findings[0]
            brief = (
                "Analysis of supplied inputs only. No source records were searched. "
                f"{f0.title}. {f0.summary} "
                f"Critic verdict: {critic_res.verdict}. Unresolved questions: {len(unresolved)}."
            )
        else:
            brief = (
                "No source records were searched. "
                f"Relevant catalog profiles: {', '.join(gaps['relevant_sources']) or 'none identified'}. "
                f"Drafted {len(proposals)} reviewable integration proposal(s) for cataloged source gaps. "
                f"Critic verdict: {critic_res.verdict}."
            )

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        total_cost = round(sum(t.estimated_cost_usd for t in active_session.tasks), 6)
        return AutonomousInvestigationReport(
            investigation_id=inv_id,
            question=question,
            backend_mode=active_backend.mode,
            selected_method_id=chosen_method,
            plan=active_session.tasks,
            method_result=method_result,
            coverage_gaps=gaps,
            integration_proposals=proposals,
            editorial_brief=brief,
            unresolved_questions=unresolved,
            session_status=session_status,
            llm_error=llm_error_msg if session_status == "llm_unavailable" else None,
            coverage_ledger=coverage.summary(),
            critic_review=critic_res.to_dict(),
            duplicate_tasks_reused=dup_reused,
            total_runtime_ms=total_ms,
            estimated_cost_usd=total_cost,
            redirect_history=list(active_session.redirect_history),
        )
