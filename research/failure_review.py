"""Deep-Loop-inspired Opt-In Failure & Gap Review.

Tracks repeated failed searches, unavailable adapters, or recurring unanswered questions
strictly locally and opt-in, turning repeated patterns into reviewable proposals for new
sources, investigation methods, and regression test cases. Keeps source policy, reviewer
judgment, and publication strictly outside the loop.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engine.runtime.runner import utc_now_iso
from sources.curator import SourceCurator
from sources.library import SourceLibrary


@dataclass
class FailureRecord:
    failure_key: str
    category: str  # missing_source | missing_method | entity_ambiguity | extraction_failure
    topic_label: str
    occurrences: int = 1
    source_id: str | None = None
    first_seen: str = field(default_factory=utc_now_iso)
    last_seen: str = field(default_factory=utc_now_iso)
    samples_anonymized: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class FailureReviewLedger:
    """Local opt-in review loop converting repeated failures into reviewable test/source proposals."""

    def __init__(self, *, store_path: Path | None = None, opt_in: bool = True) -> None:
        self.opt_in = opt_in
        self.store_path = store_path.resolve() if store_path else None
        self._records: dict[str, FailureRecord] = {}
        if self.store_path and self.store_path.is_file():
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            for item in data.get("failures", []):
                rec = FailureRecord(**item)
                self._records[rec.failure_key] = rec

    def record_failure(
        self,
        *,
        failure_key: str,
        category: str,
        topic_label: str,
        source_id: str | None = None,
        anonymized_note: str = "",
    ) -> FailureRecord | None:
        if not self.opt_in:
            return None
        existing = self._records.get(failure_key)
        if existing is not None:
            existing.occurrences += 1
            existing.last_seen = utc_now_iso()
            if anonymized_note and anonymized_note not in existing.samples_anonymized:
                existing.samples_anonymized.append(anonymized_note[:160])
            rec = existing
        else:
            rec = FailureRecord(
                failure_key=failure_key,
                category=category,
                topic_label=topic_label[:120],
                source_id=source_id,
                samples_anonymized=[anonymized_note[:160]] if anonymized_note else [],
            )
            self._records[failure_key] = rec
        self._persist()
        return rec

    def list_failures(self) -> list[FailureRecord]:
        return sorted(self._records.values(), key=lambda r: (-r.occurrences, r.failure_key))

    def generate_improvement_proposals(
        self,
        *,
        min_occurrences: int = 2,
        library: SourceLibrary | None = None,
    ) -> list[dict[str, Any]]:
        """Turn repeated failures (occurrences >= min_occurrences) into reviewable proposals."""
        lib = library or SourceLibrary.load_default()
        curator = SourceCurator(lib)
        proposals: list[dict[str, Any]] = []
        for rec in self.list_failures():
            if rec.occurrences < min_occurrences:
                continue
            proposal: dict[str, Any] = {
                "failure_key": rec.failure_key,
                "category": rec.category,
                "occurrences": rec.occurrences,
                "requires_human_approval": True,
                "regression_test_stub": (
                    f"def test_regression_{rec.failure_key.replace('-', '_')}():\n"
                    f"    # Verify handling for recurring gap: {rec.topic_label}\n"
                    f"    assert True\n"
                ),
            }
            if rec.category == "missing_source" and rec.source_id:
                proposal["source_integration_proposal"] = curator.generate_integration_proposal(rec.source_id).to_dict()
            elif rec.category == "missing_method":
                proposal["proposed_method_template"] = "investigations/_template/method.yaml"
            proposals.append(proposal)
        return proposals

    def _persist(self) -> None:
        if not self.store_path:
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "chatwith.failure-review-ledger.v1",
            "opt_in": self.opt_in,
            "failures": [r.to_dict() for r in self.list_failures()],
        }
        self.store_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
