"""Hermes-inspired Portable Reusable Research Steps (Agent-Independent, Read-Only Tools Only).

Security boundary:
  - Research agents ONLY invoke allowlisted read-only operations defined here.
  - NO shell execution (`subprocess`/`os.system`), NO arbitrary SQL, NO network egress unless opted in.
  - Every step records `execution_mode='deterministic_tool'` and exact runtime_ms.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from sources.connectors import fetch_source
from sources.curator import SourceCurator
from sources.library import SourceLibrary


@dataclass(frozen=True)
class ResearchStepRecipe:
    step_id: str
    title: str
    description: str
    allowed_inputs: tuple[str, ...]
    read_only: bool = True
    shell_access: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StepExecutionRecord:
    step_id: str
    status: str  # completed | skipped | failed | cached
    execution_mode: str
    runtime_ms: float
    summary: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ApprovedResearchToolbox:
    """Allowlisted read-only tools bound to the 8 investigation roles (zero shell access)."""

    shell_access_permitted: bool = False

    def __init__(self, library: SourceLibrary | None = None) -> None:
        self.library = library or SourceLibrary.load_default()
        self.curator = SourceCurator(self.library)
        self._recipes: dict[str, tuple[ResearchStepRecipe, Callable[[dict[str, Any]], dict[str, Any]]]] = {}
        self._register_defaults()

    def _register_defaults(self) -> None:
        self.register(
            ResearchStepRecipe(
                step_id="search_source_library",
                title="Search Government Data Library",
                description="Find cataloged datasets, join keys, rights, and limitations matching a question.",
                allowed_inputs=("query", "jurisdiction", "status"),
            ),
            self._tool_search_sources,
        )
        self.register(
            ResearchStepRecipe(
                step_id="detect_coverage_gaps",
                title="Detect Source Coverage Gaps",
                description="Identify collected vs cataloged-gap datasets required to answer a question.",
                allowed_inputs=("question",),
            ),
            self._tool_detect_gaps,
        )
        self.register(
            ResearchStepRecipe(
                step_id="fetch_offline_records",
                title="Inspect Source Adapter Snapshot",
                description="Load deterministic offline snapshot (never fabricates live data; respects legal holds).",
                allowed_inputs=("source_id",),
            ),
            self._tool_fetch_offline,
        )
        self.register(
            ResearchStepRecipe(
                step_id="suggest_join_paths",
                title="Find Cross-Source Join Paths",
                description="Compute shortest documented join path between two government datasets.",
                allowed_inputs=("start_source", "end_source"),
            ),
            self._tool_join_path,
        )

    def register(
        self,
        recipe: ResearchStepRecipe,
        fn: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        if recipe.shell_access:
            raise ValueError("Security invariant: research step recipes cannot enable shell_access")
        self._recipes[recipe.step_id] = (recipe, fn)

    def list_recipes(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r, _ in self._recipes.values()]

    def invoke(self, step_id: str, params: dict[str, Any]) -> StepExecutionRecord:
        if step_id not in self._recipes:
            raise KeyError(f"Unapproved or unknown research tool: {step_id!r}")
        _, fn = self._recipes[step_id]
        t0 = time.perf_counter()
        try:
            data = fn(params)
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return StepExecutionRecord(
                step_id=step_id,
                status="completed",
                execution_mode="deterministic_tool",
                runtime_ms=ms,
                summary=str(data.get("summary") or f"Executed {step_id}"),
                data=data,
            )
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return StepExecutionRecord(
                step_id=step_id,
                status="failed",
                execution_mode="deterministic_tool",
                runtime_ms=ms,
                summary=f"{step_id} failed: {exc}",
                data={"error": str(exc)},
            )

    def _tool_search_sources(self, params: dict[str, Any]) -> dict[str, Any]:
        hits = self.library.search(
            str(params.get("query") or ""),
            status=params.get("status"),
            jurisdiction=params.get("jurisdiction"),
        )
        return {
            "summary": f"Found {len(hits)} cataloged source(s).",
            "source_ids": [h.source_id for h in hits],
            "count": len(hits),
        }

    def _tool_detect_gaps(self, params: dict[str, Any]) -> dict[str, Any]:
        q = str(params.get("question") or "")
        gaps = self.curator.detect_coverage_gaps(q)
        return {
            "summary": (
                f"{len(gaps['collected_sources'])} collected source(s), "
                f"{len(gaps['missing_sources'])} cataloged gap(s)."
            ),
            **gaps,
        }

    def _tool_fetch_offline(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params["source_id"])
        res = fetch_source(sid, allow_live=False)
        return {
            "summary": f"{sid}: fetch_mode={res.fetch_mode}, records={len(res.records)}",
            "source_id": sid,
            "fetch_mode": res.fetch_mode,
            "is_fictional_sample": res.is_fictional_sample,
            "record_count": len(res.records),
            "error": res.error,
        }

    def _tool_join_path(self, params: dict[str, Any]) -> dict[str, Any]:
        path = self.library.find_join_path(str(params["start_source"]), str(params["end_source"]))
        return {
            "summary": f"Join path: {' -> '.join(path)}" if path else "No documented join path found.",
            "path": path,
        }
