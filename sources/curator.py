"""Self-maintaining coverage-gap curator & reviewable integration proposal generator.

Privacy rule:
  Private investigator prompts, uploaded BYOD filenames, and unpublished research
  stay private. Only anonymized topic/dataset coverage gaps enter the public queue,
  and every proposed integration requires explicit human maintainer approval.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from engine.runtime.runner import utc_now_iso
from sources.library import SourceLibrary

TOPIC_TO_SOURCE_HINTS: dict[str, list[str]] = {
    "epa": ["epa_echo"],
    "environmental": ["epa_echo"],
    "pollution": ["epa_echo"],
    "facility": ["epa_echo", "osha_inspections"],
    "osha": ["osha_inspections"],
    "workplace": ["osha_inspections"],
    "safety": ["osha_inspections", "fda_recalls"],
    "nonprofit": ["irs_990"],
    "charity": ["irs_990"],
    "990": ["irs_990"],
    "lobby": ["senate_lda"],
    "lobbying": ["senate_lda"],
    "contract": ["usaspending", "sam_gov"],
    "contractor": ["usaspending", "sam_gov"],
    "grant": ["usaspending", "irs_990"],
    "pac": ["fec"],
    "campaign": ["fec", "ma_campaign_finance"],
    "contribution": ["fec"],
    "subsidiary": ["sec_edgar"],
    "corporate": ["sec_edgar", "ma_corporate_registry"],
    "bank": ["fdic_bankfind"],
    "sanction": ["ofac_sdn"],
    "municipal": ["boston_open_checkbook"],
    "checkbook": ["boston_open_checkbook"],
    "recall": ["fda_recalls"],
    "drug": ["fda_recalls"],
    "budget": ["cbo"],
    "cost estimate": ["cbo"],
    "district": ["census_acs"],
}

SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    return SLUG_RE.sub("_", value.lower()).strip("_")[:48] or "proposed_source"


@dataclass
class CoverageGap:
    gap_id: str
    source_id: str
    topic_label: str
    jurisdiction: str
    reason: str
    anonymized: bool = True
    occurrences: int = 1
    first_seen: str = field(default_factory=utc_now_iso)
    last_seen: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class IntegrationProposal:
    proposal_id: str
    source_id: str
    proposed_domain_dir: str
    requires_human_approval: bool
    approval_status: str
    official_url: str
    terms_url: str
    join_keys: list[str]
    connects_to: list[str]
    required_files: list[str]
    negative_test_cases: list[str]
    license_checklist: list[str]
    scaffold_domain_yaml: str
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SourceCurator:
    """Detects missing government datasets during investigations and drafts reviewable proposals."""

    def __init__(self, library: SourceLibrary) -> None:
        self.library = library
        self._gaps: dict[str, CoverageGap] = {}

    def required_sources_for_question(self, question: str) -> list[str]:
        q = question.lower()
        found: list[str] = []
        for keyword, source_ids in TOPIC_TO_SOURCE_HINTS.items():
            if keyword in q:
                for sid in source_ids:
                    if sid not in found:
                        found.append(sid)
        return found

    def detect_coverage_gaps(self, question: str) -> dict[str, Any]:
        """Identify which relevant sources are already collected vs cataloged gaps."""
        relevant = self.required_sources_for_question(question)
        collected: list[str] = []
        gaps: list[dict[str, Any]] = []
        for sid in relevant:
            entry = self.library.get(sid)
            if entry is None:
                continue
            if entry.status == "collected":
                collected.append(sid)
            else:
                gaps.append(
                    {
                        "source_id": entry.source_id,
                        "name": entry.name,
                        "status": entry.status,
                        "jurisdiction": entry.jurisdiction,
                        "official_url": entry.official_url,
                        "required_to_add": list(entry.required_to_add),
                    }
                )
        return {
            "relevant_sources": relevant,
            "collected_sources": collected,
            "missing_sources": gaps,
        }

    def record_anonymized_gap(
        self,
        *,
        source_id: str,
        topic_label: str,
        jurisdiction: str = "federal",
        reason: str = "Required to answer an investigation question",
    ) -> CoverageGap:
        """Record an anonymized coverage gap without retaining private investigator text."""
        clean_topic = re.sub(r"\s+", " ", topic_label.strip())[:120]
        gap_id = f"gap-{_slugify(source_id)}"
        existing = self._gaps.get(gap_id)
        if existing is not None:
            existing.occurrences += 1
            existing.last_seen = utc_now_iso()
            return existing
        gap = CoverageGap(
            gap_id=gap_id,
            source_id=source_id,
            topic_label=clean_topic,
            jurisdiction=jurisdiction,
            reason=reason,
            anonymized=True,
        )
        self._gaps[gap_id] = gap
        return gap

    def list_gaps(self) -> list[CoverageGap]:
        return sorted(self._gaps.values(), key=lambda g: (-g.occurrences, g.gap_id))

    def generate_integration_proposal(
        self,
        source_id: str,
        *,
        custom_name: str | None = None,
        custom_url: str | None = None,
        custom_terms_url: str | None = None,
        custom_jurisdiction: str = "federal",
    ) -> IntegrationProposal:
        """Draft a reviewable integration proposal aligned with domains/_template/ and Gate 1."""
        entry = self.library.get(source_id)
        slug = _slugify(source_id)
        name = entry.name if entry else (custom_name or f"Proposed Source ({slug})")
        official_url = entry.official_url if entry else (custom_url or "https://www.example.gov/data")
        terms_url = entry.terms_url if entry else (custom_terms_url or "https://www.example.gov/terms")
        join_keys = list(entry.join_keys) if entry else ["organization_name", "state"]
        connects_to = list(entry.connects_to) if entry else ["usaspending"]
        jurisdiction = entry.jurisdiction if entry else custom_jurisdiction

        domain_dir = f"domains/{slug}"
        scaffold_yaml = (
            f"# Proposed Declarative Agency Domain Manifest (REQUIRES HUMAN APPROVAL)\n"
            f"slug: {slug}\n"
            f"name: {name}\n"
            f"site_host: preview-only.local\n"
            f"status: proposed_pending_review\n"
            f"target_schema: {slug}\n"
            f"record_id_field: UNVERIFIED_REQUIRED_record_id\n"
            f"date_type: UNVERIFIED_REQUIRED_date_type\n"
            f"coverage_note: Bounded snapshot; absence never implies zero records.\n"
            f"schema_migration: engine/db/migrations/NNNN_domain_{slug}.sql\n"
            f"loader_module: {domain_dir}/loader/{slug}.py\n"
            f"preview_builder: {domain_dir}/preview/build_preview.py\n"
            f"test_dir: {domain_dir}/tests\n"
            f"evidence_gates:\n"
            f"  missing_is_never_zero: true\n"
            f"  fail_closed_witness: true\n"
            f"  no_individual_pii: true\n"
        )

        return IntegrationProposal(
            proposal_id=f"proposal-{slug}",
            source_id=source_id,
            proposed_domain_dir=domain_dir,
            requires_human_approval=True,
            approval_status="pending_maintainer_review",
            official_url=official_url,
            terms_url=terms_url,
            join_keys=join_keys,
            connects_to=connects_to,
            required_files=[
                f"{domain_dir}/domain.yaml",
                f"{domain_dir}/SOURCE_LICENSE.yaml",
                f"engine/db/migrations/NNNN_domain_{slug}.sql",
                f"{domain_dir}/loader/{slug}.py",
                f"{domain_dir}/preview/build_preview.py",
                f"{domain_dir}/tests/test_{slug}.py",
            ],
            negative_test_cases=[
                "Reject format drift or missing required identifiers fail-closed.",
                "Refuse snapshot replacement if previously recorded IDs disappear without reviewed withdrawal evidence.",
                "Ensure missing monetary or count fields stay None/Not reported and never coerce to 0.",
                "Keep distinct similarly named organizations separate (e.g. Northstar Consulting LLC vs Northstar Technology Inc.).",
            ],
            license_checklist=[
                f"Verify redistribution rights directly at {terms_url} (jurisdiction={jurisdiction}).",
                "Confirm contains_individual_pii: false before publishing fixtures or previews.",
                "Run scripts/check_public_gates.py --with-tests before requesting maintainer approval.",
            ],
            scaffold_domain_yaml=scaffold_yaml,
        )
