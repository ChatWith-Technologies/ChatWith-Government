"""Controlled comparison of donation and contract award dates.

Shuffle intact award histories among comparable firms outside their own corporate family.
The observed assignment is excluded from valid shuffles by design. For compatibility
p_value_upper is the smoothed upper tail share, not a calibrated significance test.
The central interval describes the shuffled rates, not bootstrap uncertainty.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from engine.loaders.common import validate_sha256
from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    EvidenceLevel,
    Finding,
    PrimaryReceipt,
    parse_money_decimal,
)
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationMethod


def _parse_iso(d: str) -> date:
    return date.fromisoformat(d[:10])


def _window_stats(
    firms: list[dict[str, Any]],
    award_dates_by_firm: dict[str, list[date]],
    *,
    window_days: int,
) -> dict[str, Any]:
    """Compute distinct gift fractions 1..window_days BEFORE, SAME-DAY, and 1..window_days AFTER new awards."""
    total_gifts = 0
    before_gifts = 0
    same_day_gifts = 0
    after_gifts = 0
    total_dollars = Decimal("0.00")
    before_dollars = Decimal("0.00")

    for f in firms:
        fid = str(f["firm_id"])
        aw_dates = award_dates_by_firm.get(fid, [])
        for g in f["clean_gifts"]:
            g_date: date = g["date"]
            g_amt: Decimal = g["amount"]
            total_gifts += 1
            total_dollars += g_amt
            if not aw_dates:
                continue
            hit_before = any(1 <= (ad - g_date).days <= window_days for ad in aw_dates)
            hit_same = any((ad - g_date).days == 0 for ad in aw_dates)
            hit_after = any(1 <= (g_date - ad).days <= window_days for ad in aw_dates)
            if hit_before:
                before_gifts += 1
                before_dollars += g_amt
            if hit_same:
                same_day_gifts += 1
            if hit_after:
                after_gifts += 1

    before_rate = (before_gifts / total_gifts) if total_gifts > 0 else None
    same_rate = (same_day_gifts / total_gifts) if total_gifts > 0 else None
    after_rate = (after_gifts / total_gifts) if total_gifts > 0 else None
    dollar_rate = float(before_dollars / total_dollars) if total_dollars > 0 else None
    return {
        "total_gifts": total_gifts,
        "before_gifts": before_gifts,
        "same_day_gifts": same_day_gifts,
        "after_gifts": after_gifts,
        "before_rate": round(before_rate, 6) if before_rate is not None else None,
        "same_day_rate": round(same_rate, 6) if same_rate is not None else None,
        "after_rate": round(after_rate, 6) if after_rate is not None else None,
        "before_dollar_share": round(dollar_rate, 6) if dollar_rate is not None else None,
    }


def _permute_within_strata(
    strata: dict[tuple[str, str, str], list[dict[str, Any]]],
    rng: random.Random,
) -> dict[str, list[date]] | None:
    """Sample uniformly from valid shuffles, or return no comparison if sampling fails."""
    assigned: dict[str, list[date]] = {}
    for members in strata.values():
        histories = list(members)
        # Rejection sampling avoids bias from repairing only the offending swaps.
        # Never fall back to an invalid draw, even for a highly imbalanced stratum.
        for _ in range(256):
            rng.shuffle(histories)
            if all(a["family_id"] != b["family_id"] for a, b in zip(members, histories)):
                break
        else:
            return None
        for firm, other in zip(members, histories):
            assigned[firm["firm_id"]] = other["new_award_dates"]
    return assigned


def run_controlled_permutation(
    firms_raw: list[dict[str, Any]],
    *,
    primary_window_days: int = 30,
    sensitivity_windows: tuple[int, ...] = (7, 30, 90, 180),
    n_permutations: int = 1000,
    seed: int = 20261215,
) -> dict[str, Any]:
    """Run controlled within-stratum complete-history permutation study."""
    if n_permutations < 1 or primary_window_days < 1:
        raise ValueError("Specify a positive permutation count and primary window.")
    candidates: list[dict[str, Any]] = []
    excluded_firms: list[dict[str, Any]] = []
    exclusions = {
        "modifications_excluded": 0, "incomplete_awards_excluded": 0,
        "refunds_excluded": 0, "incomplete_gifts_excluded": 0, "duplicate_gifts_excluded": 0,
    }
    seen_firms: set[str] = set()
    for item in firms_raw:
        fid = str(item.get("firm_id") or "").strip()
        if not fid or fid in seen_firms:
            raise ValueError("Supply a unique firm_id for each complete award history.")
        seen_firms.add(fid)
        if item.get("link_state") != "confirmed":
            excluded_firms.append({"firm_id": fid, "reason": "PAC link is unverified or missing."})
            continue
        fields = ("family_id", "agency", "industry_naics", "size_tier")
        matching = {key: str(item.get(key) or "").strip() for key in fields}
        missing = [key for key, value in matching.items() if not value]
        if missing:
            excluded_firms.append({"firm_id": fid, "reason": "Missing " + ", ".join(missing)})
            continue

        new_award_dates: list[date] = []
        seen_awards: set[str] = set()
        for aw in item.get("awards", []):
            action = str(aw.get("action_type") or "").strip().lower()
            aid = str(aw.get("award_id") or "").strip()
            if action in {"modification", "payment"}:
                exclusions["modifications_excluded"] += 1
                continue
            if action != "new" or not aid or not aw.get("date"):
                exclusions["incomplete_awards_excluded"] += 1
                continue
            # A modification or undated row must never suppress the original award.
            if aid not in seen_awards:
                new_award_dates.append(_parse_iso(str(aw["date"])))
                seen_awards.add(aid)

        clean_gifts: list[dict[str, Any]] = []
        seen_gifts: set[str] = set()
        for g in item.get("gifts", []):
            gid = str(g.get("transaction_id") or "").strip()
            amt = parse_money_decimal(g.get("amount_usd"), field_name=f"gift[{gid}]")
            if not gid or amt is None or not g.get("date"):
                exclusions["incomplete_gifts_excluded"] += 1
                continue
            if amt <= Decimal("0.00") or g.get("is_refund"):
                exclusions["refunds_excluded"] += 1
                continue
            if gid in seen_gifts:
                exclusions["duplicate_gifts_excluded"] += 1
                continue
            seen_gifts.add(gid)
            clean_gifts.append({"id": gid, "date": _parse_iso(str(g["date"])), "amount": amt})

        if not new_award_dates or not clean_gifts:
            excluded_firms.append({"firm_id": fid, "reason": "Need a dated new award and a dated positive gift."})
            continue
        candidates.append({
            "firm_id": fid, **matching, "new_award_dates": sorted(new_award_dates), "clean_gifts": clean_gifts,
        })

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for f in candidates:
        grouped[(f["agency"], f["industry_naics"], f["size_tier"])].append(f)

    strata = {}
    for key, members in grouped.items():
        counts = Counter(m["family_id"] for m in members)
        # Every family needs enough outsiders to take all of its award histories.
        # Two firms have only one possible swap. Repeated draws add no information.
        if len(members) >= 3 and 2 * max(counts.values()) <= len(members):
            strata[key] = members
        else:
            excluded_firms.extend({"firm_id": m["firm_id"], "reason": "Insufficient independent peers."}
                                  for m in members)

    clean_firms = [m for members in strata.values() for m in members]
    observed_map = {f["firm_id"]: f["new_award_dates"] for f in clean_firms}
    obs = _window_stats(clean_firms, observed_map, window_days=primary_window_days)
    base = {
        "eligible_firms": len(clean_firms),
        "excluded_firms": excluded_firms,
        "exchangeable_strata": len(strata),
        "observed": obs,
        "seed": seed,
        "primary_window_days": primary_window_days,
        **exclusions,
    }

    def descriptive(reason: str) -> dict[str, Any]:
        return {
            **base,
            "status": "descriptive_only_" + reason,
            "n_permutations": 0,
            "p_value_upper": None,
            "expected_null_rate": None,
            "diff_percentage_points": None,
            "sensitivity": {},
            "drop_largest_firm": None,
        }

    if not strata:
        return descriptive("insufficient_strata")

    rng = random.Random(seed)
    null_rates: list[float] = []
    ge_count = 0
    for _ in range(n_permutations):
        perm_map = _permute_within_strata(strata, rng)
        if perm_map is None:
            return descriptive("sampling_failed")
        st = _window_stats(clean_firms, perm_map, window_days=primary_window_days)
        null_rates.append(st["before_rate"])
        if st["before_gifts"] >= obs["before_gifts"]:
            ge_count += 1

    expected_null = sum(null_rates) / len(null_rates)
    p_upper = (ge_count + 1) / (n_permutations + 1)
    diff_pp = round((obs["before_rate"] - expected_null) * 100.0, 2)
    null_sorted = sorted(null_rates)
    ci_low = round(null_sorted[int(0.025 * len(null_sorted))], 6)
    ci_high = round(null_sorted[min(len(null_sorted) - 1, int(0.975 * len(null_sorted)))], 6)

    # Sensitivity across alternative windows
    sensitivity: dict[str, Any] = {}
    for w in sensitivity_windows:
        w_obs = _window_stats(clean_firms, observed_map, window_days=w)
        sensitivity[f"{w}d"] = {
            "observed_before_rate": w_obs["before_rate"],
            "observed_same_day_rate": w_obs["same_day_rate"],
            "observed_after_rate": w_obs["after_rate"],
        }

    # Drop-largest-firm sensitivity check
    largest = max(clean_firms, key=lambda f: len(f["clean_gifts"]) + len(f["new_award_dates"]))
    reduced = [f for f in clean_firms if f["firm_id"] != largest["firm_id"]]
    red_map = {f["firm_id"]: f["new_award_dates"] for f in reduced}
    drop_largest_obs = _window_stats(reduced, red_map, window_days=primary_window_days) if reduced else None

    return {
        **base,
        "status": "completed",
        "n_permutations": n_permutations,
        "expected_null_rate": round(expected_null, 6),
        "null_95_interval": [ci_low, ci_high],
        "diff_percentage_points": diff_pp,
        "p_value_upper": round(p_upper, 6),
        "sensitivity": sensitivity,
        "drop_largest_firm": {
            "dropped_firm_id": largest["firm_id"],
            "before_rate_without_largest": drop_largest_obs["before_rate"] if drop_largest_obs else None,
        },
    }


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    firms = list(inputs.get("firms", []))
    window_days = int(inputs.get("primary_window_days", 30))
    n_perm = int(inputs.get("n_permutations", 1000))
    seed = int(inputs.get("seed", 20261215))
    url = str(inputs.get("source_url") or "https://www.usaspending.gov/download_center/award_data_archive")
    sha = validate_sha256(inputs.get("blob_sha256"))

    stats = run_controlled_permutation(
        firms,
        primary_window_days=window_days,
        n_permutations=n_perm,
        seed=seed,
    )

    if stats["status"] != "completed":
        summary = (
            f"Controlled timing check stopped at descriptive counts ({stats['eligible_firms']} eligible firm(s), "
            f"{stats['exchangeable_strata']} exchangeable stratum/strata): no complete set of valid cross-family comparisons."
        )
        conf = ConfidenceTier.EXPLORATORY
    else:
        obs_pct = round(stats["observed"]["before_rate"] * 100.0, 2)
        exp_pct = round(stats["expected_null_rate"] * 100.0, 2)
        p_val = stats["p_value_upper"]
        summary = (
            f"Within-stratum complete-history permutation study ({stats['eligible_firms']} firms, {n_perm} shuffles, "
            f"seed={seed}, primary window 1-{window_days} days before new awards): observed {obs_pct}% vs expected "
            f"{exp_pct}% ({stats['diff_percentage_points']:+.2f} pp, upper tail share {p_val:.4f}). "
            "No claim of intent, causation, or misconduct follows from timing alone."
        )
        conf = ConfidenceTier.SUGGESTIVE

    finding = Finding(
        finding_id="finding:controlled-timing-study",
        title=f"Controlled PAC-donation and new-award timing comparison (1-{window_days} day window)",
        summary=summary,
        level=EvidenceLevel.SUPPORTED_FINDING if stats["status"] == "completed" else EvidenceLevel.RESEARCH_LEAD,
        claim_kind=ClaimKind.PATTERN,
        confidence=conf,
        confidence_reason=(
            "Complete firm award histories were permuted strictly within matched (agency, industry, size) strata "
            "to preserve election-cycle and procurement seasonality." if stats["status"] == "completed"
            else "No comparison could be calculated."
        ),
        receipts=[
            PrimaryReceipt(
                source_id="timing-study-inputs",
                label="Matched PAC disbursements and federal new-award actions",
                url=url,
                date=str(inputs.get("snapshot_date") or "unknown"),
                date_type="study_snapshot_date",
                scope=f"{stats['eligible_firms']} verified firm(s), {stats['n_permutations']} within-stratum permutations used (seed={seed})",
                blob_sha256=sha,
                locator="controlled_timing_study",
            )
        ],
        limitations=[
            "The upper tail share describes restricted shuffles. It is not a significance test.",
            f"Excluded {len(stats['excluded_firms'])} firm(s), {stats['incomplete_awards_excluded']} incomplete or unclassified award(s) and {stats['incomplete_gifts_excluded']} incomplete gift(s).",
            "Timing proximity never establishes intent, influence, improper benefit, or causation.",
            "Results depend on stratum exchangeability, verified PAC-to-contractor links, and completeness of new-award dates.",
            f"Excluded {stats['modifications_excluded']} modification(s), {stats['refunds_excluded']} refund/non-positive row(s), and {stats['duplicate_gifts_excluded']} duplicate gift(s).",
        ],
        alternative_explanations=[
            "Budget cycles, quarterly earnings/fundraising calendars, and multi-year agency procurement waves can synchronize gifts and awards.",
        ],
        unresolved_questions=[
            "Verify whether results persist across a prior election cycle and unrelated federal agencies."
        ],
        metrics=stats,
    )
    return {"findings": [finding], "unresolved_questions": finding.unresolved_questions}


METHOD = InvestigationMethod(
    method_id="controlled_timing_study",
    name="Controlled Donation & Contract Timing Permutation Study",
    category="statistical_pattern",
    summary=(
        "Pre-registered within-stratum complete-history permutation test comparing PAC donation timing "
        "around new federal awards while preserving election and procurement seasonality (noncausal Pattern output)."
    ),
    required_sources=("fec", "usaspending", "sam_gov"),
    execute=execute,
    example_question="Do contributions by verified connected PACs occur closer to new awards for their associated contractors than to comparable contractors in the same period?",
    limitations=("Noncausal Pattern only; preserves null findings and never asserts wrongdoing or causation.",),
)
