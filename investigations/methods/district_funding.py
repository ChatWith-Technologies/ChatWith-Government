"""Reusable Investigation Method: District Federal Funding with Census ACS Demographics & MOE."""

from __future__ import annotations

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


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    district = str(inputs["congressional_district"])
    acs = inputs["acs"]
    awards: list[dict[str, Any]] = list(inputs.get("awards", []))
    url = str(acs.get("source_url") or "https://www.census.gov/data/developers/data-sets/acs-5year.html")
    sha = validate_sha256(acs.get("blob_sha256"))

    pop = acs.get("population")
    pop_moe = acs.get("population_moe")
    vintage = str(acs.get("vintage") or "Vintage not reported")
    income = parse_money_decimal(acs.get("median_household_income_usd"), field_name="median_household_income_usd")
    income_moe = parse_money_decimal(acs.get("income_moe_usd"), field_name="income_moe_usd")

    total_awards = Decimal("0.00")
    missing_awards = 0
    for idx, aw in enumerate(awards):
        amt = parse_money_decimal(aw.get("obligation_usd", aw.get("amount_usd")), field_name=f"award[{idx}]")
        if amt is None:
            missing_awards += 1
        else:
            total_awards += amt

    per_capita = (
        (total_awards / Decimal(int(pop))).quantize(Decimal("0.01"))
        if pop and int(pop) > 0 and missing_awards == 0 and awards
        else None
    )

    population = f"{pop:,}" if pop is not None else "not reported"
    margin = f"{pop_moe:,}" if pop_moe is not None else "not reported"
    finding = Finding(
        finding_id=f"finding:district:{district}",
        title=f"Federal awards and Census ACS demographic context for {district}",
        summary=(
            f"District {district} ({vintage}, population {population} +/- {margin} MOE; median income "
            f"{format_money_decimal(income)} +/- {format_money_decimal(income_moe)}) recorded "
            f"{format_money_decimal(total_awards) if awards and missing_awards == 0 else 'Not reported'} "
            f"across {len(awards)} federal award(s)"
            + (f" (~{format_money_decimal(per_capita)} per resident)." if per_capita is not None else ".")
        ),
        level=EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.ESTIMATE,
        confidence=ConfidenceTier.SUGGESTIVE,
        confidence_reason="Combines USAspending place-of-performance obligations with Census ACS 5-year sample estimates (90% MOE).",
        receipts=[
            PrimaryReceipt(
                source_id=f"acs:{district}",
                label=f"Census ACS 5-Year Profile ({district}, {vintage})",
                url=url,
                date=str(acs.get("as_of_date") or "unknown"),
                date_type="acs_vintage_release",
                scope=f"{district} ({vintage})",
                blob_sha256=sha,
                locator=f"acs/{district}",
            )
        ],
        limitations=[
            "ACS 5-year figures are survey estimates with 90% margins of error and depend on redistricting boundary vintage.",
            "Federal prime awards credited to a district's place of performance may be subcontracted outside the district.",
        ],
        alternative_explanations=["Major military installations, universities, or state capitals concentrate prime awards in specific districts."],
        unresolved_questions=["Check subaward place-of-performance records to separate pass-through spending from local economic activity."],
        metrics={
            "congressional_district": district,
            "acs_vintage": vintage,
            "population": pop,
            "population_moe": pop_moe,
            "median_household_income_usd": str(income) if income is not None else None,
            "income_moe_usd": str(income_moe) if income_moe is not None else None,
            "total_awards_usd": {"value": str(total_awards) if awards and missing_awards == 0 else None, "missing": not awards or missing_awards > 0},
            "per_capita_awards_usd": {"value": str(per_capita) if per_capita is not None else None, "missing": per_capita is None},
        },
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="district_funding",
    name="Congressional District Funding & Census ACS Context",
    category="geographic",
    summary="Pairs district federal awards with Census ACS population/income estimates while preserving vintage and margins of error.",
    required_sources=("usaspending", "census_acs"),
    execute=execute,
    example_question="How much federal contract and grant funding went to this congressional district per resident?",
    limitations=("Place-of-performance prime obligations omit out-of-district subcontracts; ACS carries 90% MOE.",),
)
