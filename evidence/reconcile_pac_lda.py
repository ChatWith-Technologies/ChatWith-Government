"""Public PAC-to-Lobbying-Client Comparison & Reconciliation Engine (Dec 15 Decision).

Implements:
  - Public four-tab filter: Possible | Verified | Set aside | All
  - Zero dollar multiplication: if one PAC has N possible matches (e.g. 33), its payments
    are NEVER multiplied N times and NEVER summed across unverified pairs.
  - Preserves review date separately from database application date.
  - Only Verified links attribute dollar totals; Possible and Set aside remain inspectable
    with reasons, contradictory evidence, and both agency source links.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from evidence.models import RelationshipState, parse_money_decimal


@dataclass(frozen=True)
class OrganizationPairComparison:
    fec_committee_id: str
    lda_client_native_id: str
    state: RelationshipState
    evidence_class: str
    reason: str
    fec_committee_name: str
    connected_org_text: str
    fec_state: str | None
    lda_client_name: str
    lda_client_state: str | None
    self_filed: bool
    evidence_urls: tuple[str, ...]
    review_date: str
    db_applied_date: str | None = None
    ld203_filing_uuid: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        d["public_label"] = self.state.public_label
        d["evidence_urls"] = list(self.evidence_urls)
        return d


VERDICT_MAP = {
    "accepted": RelationshipState.CONFIRMED,
    "verified": RelationshipState.CONFIRMED,
    "candidate": RelationshipState.POSSIBLE,
    "possible": RelationshipState.POSSIBLE,
    "rejected": RelationshipState.EXCLUDED,
    "set_aside": RelationshipState.EXCLUDED,
    "excluded": RelationshipState.EXCLUDED,
}


def load_pac_lda_verdicts_csv(
    csv_path: Path,
    *,
    review_date: str = "2026-11-10",
    db_applied_date: str = "2026-11-28",
) -> list[OrganizationPairComparison]:
    """Load PAC-to-LDA review CSV while preserving review_date vs db_applied_date."""
    pairs: list[OrganizationPairComparison] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            verdict_raw = str(row.get("verdict") or "").strip().lower()
            state = VERDICT_MAP.get(verdict_raw)
            if state is None:
                raise ValueError(f"Unknown verdict value in review CSV: {verdict_raw!r}")
            urls = tuple(u.strip() for u in str(row.get("evidence_urls") or "").split() if u.strip())
            pairs.append(
                OrganizationPairComparison(
                    fec_committee_id=str(row.get("fec_committee_id") or "").strip(),
                    lda_client_native_id=str(row.get("lda_client_native_id") or "").strip(),
                    state=state,
                    evidence_class=str(row.get("evidence_class") or "").strip(),
                    reason=str(row.get("reason") or "").strip(),
                    fec_committee_name=str(row.get("fec_committee_name") or "").strip(),
                    connected_org_text=str(row.get("connected_org_text") or "").strip(),
                    fec_state=str(row.get("fec_state") or "").strip() or None,
                    lda_client_name=str(row.get("lda_client_name") or "").strip(),
                    lda_client_state=str(row.get("lda_client_state") or "").strip() or None,
                    self_filed=str(row.get("self_filed") or "").strip().lower() == "true",
                    evidence_urls=urls,
                    review_date=review_date,
                    db_applied_date=db_applied_date,
                    ld203_filing_uuid=str(row.get("ld203_filing_uuid") or "").strip() or None,
                )
            )
    return pairs


def summarize_comparisons(pairs: list[OrganizationPairComparison]) -> dict[str, Any]:
    """Summarize counts across Possible, Verified, Set aside, All, and multi-match committees."""
    by_state = Counter(p.state.public_label for p in pairs)
    by_class = Counter(p.evidence_class for p in pairs if p.state is RelationshipState.POSSIBLE)
    by_comm: dict[str, list[OrganizationPairComparison]] = defaultdict(list)
    for p in pairs:
        by_comm[p.fec_committee_id].append(p)
    multi_decision = sorted(
        cid for cid, items in by_comm.items() if len({i.state for i in items}) > 1
    )
    max_possible_comm = max(
        ((cid, sum(1 for i in items if i.state is RelationshipState.POSSIBLE)) for cid, items in by_comm.items()),
        key=lambda x: x[1],
        default=("", 0),
    )
    return {
        "total_pairs": len(pairs),
        "verified_count": by_state.get("Verified", 0),
        "possible_count": by_state.get("Possible", 0),
        "set_aside_count": by_state.get("Set aside", 0),
        "possible_by_evidence_class": dict(by_class),
        "committees_with_multiple_decisions": multi_decision,
        "max_possible_matches_committee": {"committee_id": max_possible_comm[0], "possible_count": max_possible_comm[1]},
        "review_dates": sorted({p.review_date for p in pairs}),
        "db_applied_dates": sorted({p.db_applied_date for p in pairs if p.db_applied_date}),
    }


def filter_comparisons(
    pairs: list[OrganizationPairComparison],
    *,
    tab: str = "possible",  # possible | verified | set_aside | all
    query: str = "",
) -> list[OrganizationPairComparison]:
    tab_norm = tab.strip().lower().replace("-", "_").replace(" ", "_")
    q = query.strip().lower()
    out: list[OrganizationPairComparison] = []
    for p in pairs:
        if tab_norm == "possible" and p.state is not RelationshipState.POSSIBLE:
            continue
        if tab_norm == "verified" and p.state is not RelationshipState.CONFIRMED:
            continue
        if tab_norm in ("set_aside", "excluded") and p.state is not RelationshipState.EXCLUDED:
            continue
        if q:
            hay = " ".join(
                [p.fec_committee_id, p.lda_client_native_id, p.fec_committee_name, p.connected_org_text, p.lda_client_name, p.reason]
            ).lower()
            if q not in hay:
                continue
        out.append(p)
    return out


def attribute_payments_without_multiplication(
    pairs: list[OrganizationPairComparison],
    payments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Safely attribute PAC payments using exact Decimal math with ZERO multiplication across matches.

    Invariants:
      1. Only `Verified` links can attribute dollars to a lobbying client.
      2. A single payment (keyed by transaction_id) is counted AT MOST ONCE in verified totals,
         even if the committee appears in 33 `Possible` pairs or multiple `Verified` rows.
      3. `Possible` and `Set aside` pairs NEVER inflate or alter verified dollar totals.
    """
    verified_clients_by_pac: dict[str, set[str]] = defaultdict(set)
    possible_count_by_pac: dict[str, int] = Counter()
    for p in pairs:
        if p.state is RelationshipState.CONFIRMED:
            verified_clients_by_pac[p.fec_committee_id].add(p.lda_client_native_id)
        elif p.state is RelationshipState.POSSIBLE:
            possible_count_by_pac[p.fec_committee_id] += 1

    seen_tx: set[str] = set()
    verified_total = Decimal("0.00")
    unattributed_total = Decimal("0.00")
    duplicate_tx_skipped = 0
    missing_amount_count = 0
    verified_tx_count = 0

    for idx, pay in enumerate(payments):
        tx_id = str(pay.get("transaction_id") or f"row-{idx}")
        if tx_id in seen_tx:
            duplicate_tx_skipped += 1
            continue
        seen_tx.add(tx_id)
        pac_id = str(pay.get("pac_id") or pay.get("fec_committee_id") or "").strip()
        amt = parse_money_decimal(pay.get("amount_usd"), field_name=f"payment[{tx_id}]")
        if amt is None:
            missing_amount_count += 1
            continue
        if verified_clients_by_pac.get(pac_id):
            verified_total += amt
            verified_tx_count += 1
        else:
            unattributed_total += amt

    return {
        "verified_attributed_total_usd": str(verified_total) if verified_tx_count > 0 else None,
        "verified_transaction_count": verified_tx_count,
        "unattributed_total_usd": str(unattributed_total),
        "duplicate_transactions_deduped": duplicate_tx_skipped,
        "missing_amount_transactions": missing_amount_count,
        "possible_links_never_summed": True,
        "possible_match_counts_by_pac": dict(possible_count_by_pac),
    }
