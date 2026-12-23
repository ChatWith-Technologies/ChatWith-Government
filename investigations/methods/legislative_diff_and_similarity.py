"""Reusable Investigation Method: Legislative Text Diff, Amendment Tracking & Cross-Bill Similarity."""

from __future__ import annotations

import difflib
import re
from typing import Any

from engine.loaders.common import validate_sha256
from evidence.models import ClaimKind, ConfidenceTier, EvidenceLevel, Finding, PrimaryReceipt
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationMethod

WORD_RE = re.compile(r"[a-z0-9]{3,}")


def _token_jaccard(text_a: str, text_b: str) -> float:
    a = set(WORD_RE.findall(text_a.lower()))
    b = set(WORD_RE.findall(text_b.lower()))
    if not a or not b:
        return 0.0
    return round(len(a & b) / len(a | b), 4)


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    bill_id = str(inputs["bill_id"])
    versions: list[dict[str, Any]] = list(inputs.get("versions", []))
    comparison_bills: list[dict[str, Any]] = list(inputs.get("comparison_bills", []))
    if (
        not versions
        or (len(versions) == 1 and not comparison_bills)
        or any(not isinstance(row.get("text"), str) or not row["text"].strip()
               for row in versions + comparison_bills)
    ):
        return {
            "findings": [],
            "unresolved_questions": ["Supply two bill texts or one bill text and another bill to compare."],
        }
    url = str(inputs.get("source_url") or "https://www.govinfo.gov/bulkdata/BILLSTATUS")
    sha = validate_sha256(inputs.get("blob_sha256"))

    diffs: list[dict[str, Any]] = []
    for i in range(len(versions) - 1):
        v1 = versions[i]
        v2 = versions[i + 1]
        lines = list(
            difflib.unified_diff(
                str(v1["text"]).splitlines(),
                str(v2["text"]).splitlines(),
                fromfile=str(v1["version_code"]),
                tofile=str(v2["version_code"]),
                lineterm="",
            )
        )
        added = [l[1:] for l in lines if l.startswith("+") and not l.startswith("+++")]
        removed = [l[1:] for l in lines if l.startswith("-") and not l.startswith("---")]
        diffs.append(
            {
                "from_version": v1["version_code"],
                "to_version": v2["version_code"],
                "from_date": v1.get("date"),
                "to_date": v2.get("date"),
                "added_lines": added,
                "removed_lines": removed,
                "unified_diff": "\n".join(lines),
            }
        )

    latest_text = str(versions[-1]["text"]) if versions else ""
    similarities: list[dict[str, Any]] = []
    for other in comparison_bills:
        sim = _token_jaccard(latest_text, str(other.get("text") or ""))
        similarities.append(
            {
                "other_bill_id": other["bill_id"],
                "title": other.get("title"),
                "jaccard_similarity": sim,
                "interpretation_note": "Shared statutory wording is a research lead only; identical phrases often come from standard legislative precedent or agency technical assistance.",
            }
        )
    similarities.sort(key=lambda x: -x["jaccard_similarity"])

    finding = Finding(
        finding_id=f"finding:leg-diff:{bill_id}",
        title=f"Legislative text changes & similarity screen for {bill_id}",
        summary=(
            f"Compared {len(versions)} bill version(s) of {bill_id} ({len(diffs)} version transition(s)) "
            f"and checked lexical overlap against {len(comparison_bills)} comparison bill(s)."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING if diffs else EvidenceLevel.RESEARCH_LEAD,
        claim_kind=ClaimKind.RECORD,
        confidence=ConfidenceTier.STRONG if diffs else ConfidenceTier.EXPLORATORY,
        confidence_reason="Exact line-level diff over primary bill texts." if diffs else "Word overlap only.",
        receipts=[
            PrimaryReceipt(
                source_id=f"bill-text:{bill_id}",
                label=f"Official bill text versions ({bill_id})",
                url=url,
                date=str(versions[-1].get("date") or "unknown"),
                date_type="bill_version_date",
                scope=f"{len(versions)} version(s) of {bill_id}",
                blob_sha256=sha,
                locator=f"bills/{bill_id}",
            )
        ],
        limitations=[
            "Text similarity across bills or older laws does not establish who drafted or requested a clause.",
            "Standard statutory boilerplate and continuing-resolution precedent frequently produce high lexical overlap.",
        ],
        alternative_explanations=[
            "Matching statutory sentences often reuse Office of Legislative Counsel boilerplate or prior appropriations law."
        ],
        unresolved_questions=["Review committee markup transcripts and sponsor amendment filings to identify clause origin."],
        metrics={"version_diffs": diffs, "similarities": similarities},
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="legislative_diff_and_similarity",
    name="Legislative Text Diff, Amendment Tracking & Cross-Bill Similarity",
    category="legislative",
    summary="Tracks exact language insertions/deletions across bill versions and surfaces shared statutory wording as a lead.",
    required_sources=("congress_bills_votes",),
    execute=execute,
    example_question="When did this clause enter the bill, how did it change across versions, and where else does similar text appear?",
    limitations=("Shared wording is a lead only and never establishes authorship on its own.",),
)
