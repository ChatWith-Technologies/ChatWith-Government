"""Reusable Investigation Method: Organization Lobbying Position Inference (Lighter Inference Card).

Implements Evidence Standard organization-level lobbying position rules:
  - Scoped strictly to ONE organization, ONE bill/provision, and ONE dated version at a time.
  - NEVER propagates a position from Bill A to Bill B in the same quarterly filing!
  - If an LDA filing merely names a bill without stated position, returns `unclear`.
  - Distinguishes: explicit_support | explicit_oppose | inferred_support | inferred_oppose | mixed | monitoring | unclear.
  - Emits labeled ClaimKind.INFERENCE with plain-language confidence reason, strongest competing
    reading, counterevidence, and explicit `what_would_change` conditions (never about a person's motive).
"""

from __future__ import annotations

import re
from typing import Any

from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    EvidenceLevel,
    Finding,
    PrimaryReceipt,
)
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationMethod

SUPPORT_RE = re.compile(r"\b(?:support(?:s|ed|ing)?|endorse(?:s|d)?|urge(?:s|d)?\s+passage|in\s+favor\s+of|retain\s+section)\b", re.IGNORECASE)
OPPOSE_RE = re.compile(r"\b(?:oppose(?:s|d|ing)?|remove\s+(?:the\s+)?(?:section|clause|reporting|provision)|strike\s+section|urge(?:s|d)?\s+rejection|against\s+passage)\b", re.IGNORECASE)
MONITOR_RE = re.compile(r"\b(?:monitor(?:ed|ing)?|track(?:ed|ing)?|general\s+issues\s+related\s+to)\b", re.IGNORECASE)


def _assess_single_target(org_name: str, target: dict[str, Any]) -> Finding:
    bill_id = str(target["bill_id"])
    provision = str(target.get("provision") or "full bill")
    bill_version = str(target.get("bill_version") or "version not specified")
    statements: list[dict[str, Any]] = list(target.get("statements", []))
    lda_mention_only = bool(target.get("lda_mention_only", False))

    sup_hits: list[dict[str, Any]] = []
    opp_hits: list[dict[str, Any]] = []
    mon_hits: list[dict[str, Any]] = []
    receipts: list[PrimaryReceipt] = []

    for idx, st in enumerate(statements):
        txt = str(st.get("text") or "")
        if SUPPORT_RE.search(txt):
            sup_hits.append(st)
        if OPPOSE_RE.search(txt):
            opp_hits.append(st)
        if MONITOR_RE.search(txt) and not SUPPORT_RE.search(txt) and not OPPOSE_RE.search(txt):
            mon_hits.append(st)
        receipts.append(
            PrimaryReceipt(
                source_id=str(st.get("source_id") or f"stmt:{bill_id}:{idx}"),
                label=str(st.get("label") or f"Statement by {org_name} on {bill_id}"),
                url=str(st["source_url"]),
                date=str(st.get("date") or "unknown"),
                date_type=str(st.get("date_type") or "statement_date"),
                scope=f"{org_name} on {bill_id} ({provision}, {bill_version})",
                blob_sha256=str(st["blob_sha256"]),
                locator=str(st.get("locator") or f"statement/{idx}"),
                excerpt=txt[:220],
            )
        )

    contradictions: list[str] = []
    if sup_hits and opp_hits:
        stance = "mixed"
        claim_kind = ClaimKind.INFERENCE
        confidence = ConfidenceTier.SUGGESTIVE
        conf_reason = "Cited documents contain both supportive and opposing statements across provisions or dates."
        contradictions.append(
            f"Conflicting statements: {len(sup_hits)} supportive passage(s) vs {len(opp_hits)} opposing passage(s)."
        )
        competing = "The organization may support the overall bill while opposing a specific provision (or shifted stance after amendments)."
    elif sup_hits:
        explicit = any("support" in str(s.get("text", "")).lower() or "endorse" in str(s.get("text", "")).lower() for s in sup_hits)
        stance = "supports"
        claim_kind = ClaimKind.RECORD if explicit else ClaimKind.INFERENCE
        confidence = ConfidenceTier.STRONG if explicit and len(sup_hits) >= 2 else ConfidenceTier.SUGGESTIVE
        conf_reason = "Organization's own dated statement expresses support for this specific bill/provision."
        competing = "Support for this provision or draft does not establish support for later amended text."
    elif opp_hits:
        explicit = any("oppose" in str(s.get("text", "")).lower() for s in opp_hits)
        stance = "opposes"
        claim_kind = ClaimKind.RECORD if explicit else ClaimKind.INFERENCE
        confidence = ConfidenceTier.STRONG if explicit and len(opp_hits) >= 2 else ConfidenceTier.SUGGESTIVE
        conf_reason = "Organization's own dated statement requests removal or opposes this specific provision/bill."
        competing = "Opposing one clause as drafted does not establish opposition to the entire bill or revised wording."
    elif mon_hits:
        stance = "monitoring"
        claim_kind = ClaimKind.RECORD
        confidence = ConfidenceTier.EXPLORATORY
        conf_reason = "Filing describes monitoring/tracking activity without taking a stated position."
        competing = "Organization may hold an unstated preference not recorded in the LDA summary."
    else:
        stance = "unclear"
        claim_kind = ClaimKind.INFERENCE
        confidence = ConfidenceTier.EXPLORATORY
        conf_reason = (
            "LDA report only lists the bill without stating support or opposition."
            if lda_mention_only or not statements
            else "Available passages do not express a clear support/oppose position on this version."
        )
        competing = "Absence of a public stance statement means the organization's position on this bill remains unknown."

    if not receipts and target.get("lda_receipt"):
        lr = target["lda_receipt"]
        receipts.append(
            PrimaryReceipt(
                source_id=str(lr.get("source_id") or f"lda:{bill_id}"),
                label=str(lr.get("label") or f"LDA filing naming {bill_id}"),
                url=str(lr["source_url"]),
                date=str(lr.get("date") or "unknown"),
                date_type="lda_filing_date",
                scope=f"{org_name} LDA mention of {bill_id}",
                blob_sha256=str(lr["blob_sha256"]),
                locator=str(lr.get("locator") or bill_id),
            )
        )

    return Finding(
        finding_id=f"finding:stance:{org_name.lower().replace(' ', '_')}:{bill_id}:{provision.lower().replace(' ', '_')}",
        title=f"Lobbying position assessment ({stance}): {org_name} on {bill_id} ({provision})",
        summary=(
            f"Assessed position of {org_name} on {bill_id} ({provision}, {bill_version}): **{stance}** "
            f"(confidence: {confidence.value}). Scope is strictly limited to this bill/provision and is never "
            "propagated to other bills listed in the same quarterly filing."
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=claim_kind,
        confidence=confidence,
        confidence_reason=conf_reason,
        receipts=receipts,
        limitations=[
            "Organization-level position assessment only; never infers any lawmaker's motive or whether lobbying affected a vote.",
            "Positions on one bill or version are never propagated to other bills named in the same quarterly LDA report.",
        ],
        alternative_explanations=[competing],
        contradictions=contradictions,
        unresolved_questions=[
            f"Check whether {org_name} issued a revised letter after {bill_version} was amended."
        ],
        what_would_change=[
            "A later dated public letter addressing amended bill language.",
            "An amended LDA filing or direct statement clarifying support/opposition on this exact version.",
        ],
        metrics={
            "organization_name": org_name,
            "bill_id": bill_id,
            "provision": provision,
            "bill_version": bill_version,
            "stance": stance,
            "support_passages_count": len(sup_hits),
            "oppose_passages_count": len(opp_hits),
            "monitoring_passages_count": len(mon_hits),
        },
    )


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    org_name = str(inputs["organization_name"])
    targets: list[dict[str, Any]] = list(inputs.get("targets", []))
    findings = [_assess_single_target(org_name, t) for t in targets]
    unresolved = [q for f in findings for q in f.unresolved_questions]
    return {"findings": findings, "unresolved_questions": unresolved}


METHOD = InvestigationMethod(
    method_id="lobbying_position_analysis",
    name="Organization Lobbying Position Inference (Per Bill, Provision & Version)",
    category="legislative",
    summary=(
        "Evaluates an organization's stated or inferred stance (supports/opposes/mixed/monitoring/unclear) "
        "strictly per bill, provision, and version without propagating stances across bills."
    ),
    required_sources=("senate_lda", "congress_bills_votes"),
    execute=execute,
    example_question="What position did this organization take on each specific bill version and provision?",
    limitations=("Org-level only; a bare LDA bill mention stays `unclear`; never propagates across bills.",),
)
