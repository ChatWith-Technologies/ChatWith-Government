"""Reusable Investigation Method: Procurement Competition, Sole-Source, and Emergency Awards.

Explicitly preserves each source's actual procurement method:
  - Competitive Bid / Full & Open Competition
  - Sole Source / Not Competed
  - Emergency Procurement (NEVER collapsed into Sole Source)
  - Unknown / Not Reported
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

from engine.loaders.common import validate_sha256
from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    EvidenceLevel,
    Finding,
    PrimaryReceipt,
    format_money_decimal,
    parse_money_decimal,
)
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationMethod


def _classify_method(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return "not_reported"
    if "emergency" in s or "urgent" in s:
        return "emergency"
    if "sole" in s or "not competed" in s or "only one source" in s:
        return "sole_source"
    if "full" in s or "open" in s or "competitive" in s or "bid" in s:
        return "competitive"
    return "other_documented"


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    awards: list[dict[str, Any]] = list(inputs.get("awards", []))
    source_url = str(inputs.get("source_url") or "https://www.usaspending.gov/download_center/award_data_archive")
    sha = validate_sha256(inputs.get("blob_sha256"))
    snapshot_date = str(inputs.get("snapshot_date") or "unknown")

    by_bucket_count: dict[str, int] = defaultdict(int)
    by_bucket_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    vendor_repeat_counts: dict[str, int] = defaultdict(int)
    seen_ids: set[str] = set()
    deduped = 0
    missing_amt = 0

    for idx, aw in enumerate(awards):
        aid = str(aw.get("award_id") or aw.get("payment_id") or f"row-{idx}")
        if aid in seen_ids:
            deduped += 1
            continue
        seen_ids.add(aid)
        bucket = _classify_method(aw.get("procurement_method") or aw.get("extent_competed"))
        by_bucket_count[bucket] += 1
        amt = parse_money_decimal(aw.get("amount_usd") or aw.get("federal_action_obligation_usd"), field_name=f"award[{aid}]")
        if amt is None:
            missing_amt += 1
        else:
            by_bucket_usd[bucket] += amt
        vendor = str(aw.get("vendor_name") or aw.get("recipient_name") or "").strip()
        if vendor:
            vendor_repeat_counts[vendor] += 1

    repeat_vendors = {v: c for v, c in sorted(vendor_repeat_counts.items()) if c >= 2}
    finding = Finding(
        finding_id="finding:procurement-competition",
        title="Procurement competition breakdown (Competitive vs Sole Source vs Emergency)",
        summary=(
            f"Classified {len(seen_ids)} deduplicated award(s): {by_bucket_count['competitive']} competitive "
            f"({format_money_decimal(by_bucket_usd['competitive'])}), {by_bucket_count['sole_source']} sole-source "
            f"({format_money_decimal(by_bucket_usd['sole_source'])}), {by_bucket_count['emergency']} emergency "
            f"({format_money_decimal(by_bucket_usd['emergency'])}, kept distinct from sole-source), "
            f"and {by_bucket_count['not_reported']} with unreported method."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.PATTERN,
        confidence=ConfidenceTier.STRONG if missing_amt == 0 else ConfidenceTier.SUGGESTIVE,
        confidence_reason="Direct classification of documented agency procurement_method / extent_competed fields.",
        receipts=[
            PrimaryReceipt(
                source_id="procurement-awards",
                label="Procurement awards snapshot",
                url=source_url,
                date=snapshot_date,
                date_type="snapshot_date",
                scope=f"{len(seen_ids)} unique award action(s)",
                blob_sha256=sha,
                locator="awards",
            )
        ],
        limitations=[
            "Emergency procurements are preserved in their own category and never merged into sole-source counts.",
            "Sole-source awards may carry valid statutory Justification & Approval (J&A) documents (e.g. proprietary IP or safety urgency).",
        ],
        alternative_explanations=[
            "Specialized safety or proprietary maintenance contracts can legitimately qualify for statutory single-source awards."
        ],
        unresolved_questions=[
            "Obtain written Justification & Approval (J&A) memos and bid tabulations for sole-source and emergency awards."
        ],
        metrics={
            "total_unique_awards": len(seen_ids),
            "duplicate_rows_deduped": deduped,
            "missing_amount_rows": missing_amt,
            "counts_by_method": dict(by_bucket_count),
            "totals_usd_by_method": {k: str(v) for k, v in by_bucket_usd.items()},
            "repeat_vendors": repeat_vendors,
        },
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="procurement_competition",
    name="Procurement Competition, Sole-Source, and Emergency Award Check",
    category="procurement",
    summary="Separates competitive bids, sole-source awards, and emergency procurements while flagging repeat awards.",
    required_sources=("usaspending", "pittsburgh_open_checkbook"),
    execute=execute,
    example_question="What share of contracts were competitively bid, sole-source, or emergency procurements?",
    limitations=("Sole-source and emergency awards require reviewing underlying J&A records before evaluating appropriateness.",),
)
