"""Reusable Investigation Method: Repeat, Split, Near-Limit, Single-Card, and Year-End Purchases.

Implements ChatWith's purchasing-card analysis (`pcard-usd/2`) with exact transaction-collapse parity
with `ChatWithCongress/packages/investigations/normalize.ts` and `city-collapse.json`:
  - Uses exact Decimal integer cents (never float rounding) and never turns missing/blank amounts into 0.
  - Supports exact multi-line transaction collapse via `accounting_mode` / `layout`:
      * `none` (default): each row is treated as one purchase.
      * `repeated_amount` (layout=`denver`): rows sharing `transaction_ref`/`reference_number` repeat the
        full charge total — validates date, vendor, card, and amount match, counts ONCE, and omits
        conflicting groups as `excluded_conflict`.
      * `sum_lines` (layout=`austin`): rows sharing `transaction_ref`/`txn_number` are additive line
        items — validates date, vendor, and card match, sums exact integer cents into one purchase, and
        omits conflicting groups as `excluded_conflict`.
  - Drops cardholder/staff/approver names and personal PII columns at ingest (never included in output).
  - Uses exact vendor labels (never fuzzy-merging distinct names such as
    "Northstar Consulting LLC" vs. "Northstar Technology Inc.").
  - Surfaces repeat identical charges, same-day split charges reaching an approval threshold,
    recurring near-limit charges, single-card vendor concentration, and fiscal year-end spikes.
  - Always pairs every lead with benign alternative explanations, row-level receipts, and a public records question.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import date as dt_date
from decimal import Decimal, InvalidOperation
from typing import Any

from evidence.models import (
    DataOrigin,
    EvidenceLevel,
    FICTIONAL_WARNING,
    Finding,
    PrimaryReceipt,
    detect_fictional_inputs,
    resolve_data_origin,
)
from evidence.replay import extract_pan_digits, scrub_sensitive_number, scrub_sensitive_text
from graph.builder import KnowledgeGraph
from investigations.runner import InvestigationMethod

SCRUBBED_PERSON_FIELDS = frozenset(
    {
        "cardholder",
        "cardholder_name",
        "card_holder",
        "card_nickname",
        "employee",
        "employee_name",
        "employee_id",
        "emp_id",
        "employee_number",
        "ch_signoff_fullname",
        "signoff_name",
        "signoff_fullname",
        "signoff_full_name",
        "staff_name",
        "approver",
        "approver_name",
        "buyer_name",
        "person_name",
        "email",
        "e_mail",
        "email_address",
        "phone",
        "phone_number",
        "telephone",
        "mobile",
        "home_phone",
        "home_address",
        "street_address",
        "residential_address",
        "card_number",
        "credit_card",
        "credit_card_number",
        "pan",
        "ssn",
        "social_security",
        "social_security_number",
    }
)

LAYOUT_ACCOUNTING_MODES: dict[str, str] = {
    "denver": "repeated_amount",
    "austin": "sum_lines",
    "chicago": "none",
    "nyc": "none",
    "atlanta": "none",
    "dc": "none",
    "nashville": "none",
    "delaware": "none",
    "baton-rouge": "none",
}

ALLOWED_ACCOUNTING_MODES = frozenset({"none", "repeated_amount", "sum_lines"})

_ISO_DATE_SUFFIX_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?|[+-]\d{2}:\d{2})$"
)
_US_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+12:00:00\s+AM)?$", re.IGNORECASE)
_CARD_PAN_RE = re.compile(r"^[0-9][0-9 \-]{11,22}[0-9]$")


def _luhn_valid(digits: str) -> bool:
    total = 0
    alt = False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _safe_card_code(raw_card: Any) -> tuple[str, bool]:
    """Keep short/pseudonymous card IDs intact (including 0 / Decimal('0')), but hash any raw payment
    card number (int, float, Decimal, formatted, '.0' string, or scientific-notation string)."""
    if raw_card is None:
        return "", False
    pan_digits = extract_pan_digits(raw_card)
    if pan_digits is not None:
        digest = hashlib.sha256(pan_digits.encode("utf-8")).hexdigest()[:12]
        return f"card:{digest}", True
    text = str(raw_card).strip()
    if not text:
        return "", False
    scrubbed_hits: set[str] = set()
    scrub_sensitive_text(text, field_label="card_id", scrubbed_fields=scrubbed_hits)
    if scrubbed_hits:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        return f"card:{digest}", True
    return text, False


def _first_present(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


_ISO_DATE_ONLY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _normalize_date(raw: Any) -> str:
    """Parse strict calendar dates (YYYY-MM-DD, ISO-8601 prefix, or MM/DD/YYYY). Invalid text -> '' (never echoed)."""
    text = ("" if raw is None else str(raw)).strip()
    if not text:
        return ""
    m_iso_only = _ISO_DATE_ONLY_RE.fullmatch(text)
    if m_iso_only:
        yyyy, mm, dd = int(m_iso_only.group(1)), int(m_iso_only.group(2)), int(m_iso_only.group(3))
        try:
            return dt_date(yyyy, mm, dd).isoformat()
        except ValueError:
            return ""
    m_iso = _ISO_DATE_SUFFIX_RE.fullmatch(text)
    if m_iso:
        yyyy, mm, dd = (int(p) for p in m_iso.group(1).split("-"))
        try:
            return dt_date(yyyy, mm, dd).isoformat()
        except ValueError:
            return ""
    m_us = _US_DATE_RE.fullmatch(text)
    if m_us:
        mm, dd, yyyy = int(m_us.group(1)), int(m_us.group(2)), int(m_us.group(3))
        try:
            return dt_date(yyyy, mm, dd).isoformat()
        except ValueError:
            return ""
    return ""


_AMOUNT_KEYS = ("amount_usd", "amount", "transaction_amount", "item_total", "merchandise_amt", "amt")
_VENDOR_KEYS = ("vendor", "merchant", "vendor_name", "merchant_name", "firmname")
_DATE_KEYS = ("date", "transaction_date", "purchase_date", "posting_date", "payment_date", "post_date", "trans_dt", "award_dt")


def _raw_vendor(raw: Any) -> str:
    return " ".join(("" if raw is None else str(raw)).strip().split())


def _scrub_ref_value(raw_ref: Any, scrubbed_columns: set[str]) -> str:
    """Scrub payment card numbers (including int/float/Decimal values) and inline PII in transaction refs."""
    if raw_ref is None:
        return ""
    redacted_num, was_redacted = scrub_sensitive_number(
        raw_ref, field_label="transaction_ref", scrubbed_fields=scrubbed_columns
    )
    if was_redacted:
        return str(redacted_num)
    text = str(raw_ref).strip()
    if not text:
        return ""
    m_float_pan = re.fullmatch(r"(\d{13,19})\.0+", text)
    if m_float_pan and _luhn_valid(m_float_pan.group(1)):
        scrubbed_columns.add("transaction_ref")
        return "[REDACTED_CARD_NUMBER]"
    return scrub_sensitive_text(text, field_label="transaction_ref", scrubbed_fields=scrubbed_columns)


def _normalize_vendor(raw: Any, scrubbed_columns: set[str] | None = None) -> str:
    cleaned = _raw_vendor(raw)
    if not cleaned:
        return ""
    return scrub_sensitive_text(cleaned, field_label="vendor", scrubbed_fields=scrubbed_columns)


def _parse_cents(raw: Any) -> int | None:
    """Parse an exact USD amount into integer cents. Missing/blank/invalid -> None (never 0)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            return None
        return int((raw * Decimal(100)).quantize(Decimal("1")))
    if isinstance(raw, int):
        return raw * 100
    text = str(raw).strip()
    if not text or text.lower() in {"null", "none", "n/a", "na", "not reported", "-"}:
        return None
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    elif text.startswith("(") or text.endswith(")"):
        return None
    cleaned = text.replace("$", "").replace(",", "").strip()
    if not cleaned:
        return None
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    if negative:
        dec = -abs(dec)
    return int((dec * Decimal(100)).quantize(Decimal("1")))


def _format_usd(cents: int) -> float:
    return float((Decimal(cents) / Decimal(100)).quantize(Decimal("0.01")))


def _format_usd_exact(cents: int) -> str:
    return str((Decimal(cents) / Decimal(100)).quantize(Decimal("0.01")))


def _input_sha256(rows: list[dict[str, Any]], explicit: str) -> str:
    if explicit:
        return explicit
    canonical = json.dumps(rows, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _resolve_accounting_mode(inputs: dict[str, Any]) -> tuple[str, str | None]:
    layout_raw = str(inputs.get("layout") or "").strip().lower()
    layout = layout_raw or None
    mode_raw = str(inputs.get("accounting_mode") or "").strip().lower()
    if mode_raw:
        if mode_raw not in ALLOWED_ACCOUNTING_MODES:
            raise ValueError(
                f"Unknown accounting_mode {mode_raw!r}; expected one of {sorted(ALLOWED_ACCOUNTING_MODES)}"
            )
        return mode_raw, layout
    if layout is not None:
        if layout not in LAYOUT_ACCOUNTING_MODES:
            raise ValueError(
                f"Unknown layout {layout!r}; expected one of {sorted(LAYOUT_ACCOUNTING_MODES)}"
            )
        return LAYOUT_ACCOUNTING_MODES[layout], layout
    return "none", None


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    raw_rows: list[dict[str, Any]] = list(inputs.get("purchases", []))
    accounting_mode, layout = _resolve_accounting_mode(inputs)
    limit_cents = _parse_cents(inputs.get("approval_limit_usd"))
    repeat_min_cents = _parse_cents(inputs.get("repeat_min_usd", "250.00"))
    if repeat_min_cents is None:
        repeat_min_cents = 25000
    fiscal_end_month_raw = inputs.get("fiscal_end_month")
    fiscal_end_month = (
        int(fiscal_end_month_raw)
        if isinstance(fiscal_end_month_raw, int) and 1 <= fiscal_end_month_raw <= 12
        else None
    )
    source_url = str(inputs.get("source_url") or "")
    snapshot_date = str(inputs.get("snapshot_date") or "unknown")
    explicit_sha = str(inputs.get("blob_sha256") or "").strip() or None

    is_fictional, _ = detect_fictional_inputs(inputs)
    default_origin = DataOrigin.OFFICIAL_RECORD.value if source_url else DataOrigin.PRIVATE_BYOD.value
    data_origin = resolve_data_origin(inputs, default=default_origin)
    fictional_warning = FICTIONAL_WARNING if is_fictional else None
    graph.set_data_origin(data_origin, fictional_warning=fictional_warning)

    # Scrub person/cardholder columns at ingest before hashing or grouping
    scrubbed_columns: set[str] = set()
    scrubbed_rows: list[dict[str, Any]] = []
    for r in raw_rows:
        cleaned_row: dict[str, Any] = {}
        for k, v in r.items():
            norm_k = re.sub(r"[\s\-]+", "_", str(k).strip().lower())
            if norm_k in SCRUBBED_PERSON_FIELDS:
                scrubbed_columns.add(k)
            else:
                cleaned_row[k] = v
        scrubbed_rows.append(cleaned_row)
    rows_payload_sha = _input_sha256(scrubbed_rows, "")

    sanitized: list[dict[str, Any]] = []
    excluded_missing_amount = 0
    excluded_missing_key = 0
    excluded_incomplete = 0
    excluded_conflict = 0
    excluded_credits_or_zero = 0
    conflicting_transaction_refs: list[str] = []
    rows_collapsed = 0

    if accounting_mode == "none":
        for idx, r in enumerate(scrubbed_rows):
            cents = _parse_cents(_first_present(r, _AMOUNT_KEYS))
            if cents is None:
                excluded_missing_amount += 1
                continue
            raw_v = _raw_vendor(_first_present(r, _VENDOR_KEYS))
            vendor = _normalize_vendor(raw_v, scrubbed_columns)
            date = _normalize_date(_first_present(r, _DATE_KEYS))
            if not raw_v or not date:
                excluded_incomplete += 1
                continue
            if cents <= 0:
                excluded_credits_or_zero += 1
                continue
            card_raw, was_pan = _safe_card_code(_first_present(r, ("card_id", "card_code", "card")))
            if was_pan:
                scrubbed_columns.add("card_id")
            ref_val = _first_present(r, ("transaction_ref", "reference_number", "txn_number"))
            safe_ref = _scrub_ref_value(ref_val, scrubbed_columns) or None
            sanitized.append(
                {
                    "row_index": idx,
                    "row_indexes": [idx],
                    "record_number": idx + 2,  # 1-based CSV row including header
                    "record_numbers": [idx + 2],
                    "vendor_key": raw_v,
                    "vendor": vendor,
                    "date": date,
                    "cents": cents,
                    "card_id": card_raw,
                    "transaction_ref": safe_ref,
                    "line_count": 1,
                }
            )
    else:
        # Collapse multi-line transactions per pcard-usd/2 (Denver repeated_amount / Austin sum_lines)
        grouped: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        raw_ref_by_key: dict[str, Any] = {}
        for idx, r in enumerate(scrubbed_rows):
            ref_val = _first_present(r, ("transaction_ref", "reference_number", "txn_number"))
            ref_raw = str(ref_val if ref_val is not None else "").strip()
            if not ref_raw:
                cents = _parse_cents(_first_present(r, _AMOUNT_KEYS))
                if cents is None:
                    excluded_missing_amount += 1
                else:
                    excluded_missing_key += 1
                continue
            grouped[ref_raw].append((idx, r))
            if ref_raw not in raw_ref_by_key:
                raw_ref_by_key[ref_raw] = ref_val

        for ref, members in grouped.items():
            safe_ref = _scrub_ref_value(raw_ref_by_key.get(ref, ref), scrubbed_columns)
            parsed_members: list[dict[str, Any]] = []
            missing_amt_in_group = 0
            incomplete_in_group = False
            for idx, r in members:
                cents = _parse_cents(_first_present(r, _AMOUNT_KEYS))
                raw_v = _raw_vendor(_first_present(r, _VENDOR_KEYS))
                vendor = _normalize_vendor(raw_v, scrubbed_columns)
                date = _normalize_date(_first_present(r, _DATE_KEYS))
                card_raw, was_pan = _safe_card_code(_first_present(r, ("card_id", "card_code", "card")))
                if was_pan:
                    scrubbed_columns.add("card_id")
                if cents is None:
                    missing_amt_in_group += 1
                if not raw_v or not date:
                    incomplete_in_group = True
                parsed_members.append(
                    {
                        "idx": idx,
                        "cents": cents,
                        "vendor_raw": raw_v,
                        "vendor": vendor,
                        "date": date,
                        "card_id": card_raw,
                    }
                )

            if missing_amt_in_group > 0:
                excluded_missing_amount += missing_amt_in_group
                excluded_incomplete += len(members) - missing_amt_in_group
                continue
            if incomplete_in_group:
                excluded_incomplete += len(members)
                continue

            first = parsed_members[0]
            conflict = False
            for item in parsed_members[1:]:
                if (
                    item["date"] != first["date"]
                    or item["vendor_raw"] != first["vendor_raw"]
                    or item["card_id"] != first["card_id"]
                ):
                    conflict = True
                    break
                if accounting_mode == "repeated_amount" and item["cents"] != first["cents"]:
                    conflict = True
                    break
            if conflict:
                excluded_conflict += len(members)
                conflicting_transaction_refs.append(safe_ref)
                continue

            if accounting_mode == "repeated_amount":
                collapsed_cents = int(first["cents"])
            else:  # sum_lines
                collapsed_cents = sum(int(item["cents"]) for item in parsed_members)

            if collapsed_cents <= 0:
                excluded_credits_or_zero += 1
                continue

            row_indexes = [item["idx"] for item in parsed_members]
            rows_collapsed += len(row_indexes) - 1
            sanitized.append(
                {
                    "row_index": row_indexes[0],
                    "row_indexes": row_indexes,
                    "record_number": row_indexes[0] + 2,
                    "record_numbers": [i + 2 for i in row_indexes],
                    "vendor_key": first["vendor_raw"],
                    "vendor": first["vendor"],
                    "date": first["date"],
                    "cents": collapsed_cents,
                    "card_id": first["card_id"],
                    "transaction_ref": safe_ref,
                    "line_count": len(row_indexes),
                }
            )

    all_have_cards = bool(sanitized) and all(bool(r["card_id"]) for r in sanitized)
    leads: list[dict[str, Any]] = []

    def _collect_rows(items: list[dict[str, Any]]) -> tuple[list[int], list[int], list[str]]:
        r_idxs: list[int] = []
        rec_nums: list[int] = []
        refs: list[str] = []
        for x in items:
            r_idxs.extend(x["row_indexes"])
            rec_nums.extend(x["record_numbers"])
            if x.get("transaction_ref"):
                refs.append(str(x["transaction_ref"]))
        return r_idxs, rec_nums, refs

    # 1. Repeat equal charges on same date + exact raw vendor identity (+ card if universally present)
    repeat_groups: dict[tuple[str, str, int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in sanitized:
        card = r["card_id"] if all_have_cards else ""
        if r["cents"] >= repeat_min_cents:
            repeat_groups[(r["vendor_key"], r["date"], r["cents"], card)].append(r)

    for (_, date, cents, card), items in sorted(
        repeat_groups.items(),
        key=lambda kv: (kv[1][0]["vendor"], kv[0][1], kv[0][2], kv[0][3], kv[1][0]["row_index"]),
    ):
        if len(items) >= 2:
            r_idxs, rec_nums, refs = _collect_rows(items)
            tot_cents = cents * len(items)
            lead: dict[str, Any] = {
                "rule": "repeat_equal_charges",
                "vendor": items[0]["vendor"],
                "date": date,
                "card_id": card or None,
                "count": len(items),
                "total_cents": tot_cents,
                "total_usd": _format_usd(tot_cents),
                "total_usd_exact": _format_usd_exact(tot_cents),
                "row_indexes": r_idxs,
                "record_numbers": rec_nums,
                "alternative_explanation": "The vendor may have billed separate invoices for identical items on the same day.",
                "records_question": "Can the agency provide each itemized invoice and any subsequent credits?",
            }
            if refs:
                lead["transaction_refs"] = refs
            leads.append(lead)

    # 2. Split charges: 2+ smaller charges on same date, exact raw vendor, summing >= limit
    #    Evaluate card availability per (vendor, date) group so a missing card ID on an unrelated
    #    row never discards known card evidence or creates false split alerts for distinct cards.
    if limit_cents is not None:
        by_vendor_date: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for r in sanitized:
            if 0 < r["cents"] < limit_cents:
                by_vendor_date[(r["vendor_key"], r["date"])].append(r)

        for (_, date), group_items in sorted(
            by_vendor_date.items(),
            key=lambda kv: (kv[1][0]["vendor"], kv[0][1], kv[1][0]["row_index"]),
        ):
            with_card = [x for x in group_items if x["card_id"]]
            without_card = [x for x in group_items if not x["card_id"]]

            if with_card:
                by_card: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for x in with_card:
                    by_card[x["card_id"]].append(x)
                for card, items in sorted(by_card.items(), key=lambda kv: (kv[0], kv[1][0]["row_index"])):
                    tot = sum(x["cents"] for x in items)
                    if len(items) >= 2 and tot >= limit_cents:
                        r_idxs, rec_nums, refs = _collect_rows(items)
                        lead = {
                            "rule": "same_day_split_reaching_limit",
                            "vendor": items[0]["vendor"],
                            "date": date,
                            "card_id": card,
                            "count": len(items),
                            "total_cents": tot,
                            "total_usd": _format_usd(tot),
                            "total_usd_exact": _format_usd_exact(tot),
                            "row_indexes": r_idxs,
                            "record_numbers": rec_nums,
                            "alternative_explanation": "Separate legitimate orders from different staff or deliveries can post on the same day.",
                            "records_question": "Can the agency provide the purchase orders and supervisor approvals for that date?",
                        }
                        if refs:
                            lead["transaction_refs"] = refs
                        leads.append(lead)
            elif len(without_card) >= 2:
                tot = sum(x["cents"] for x in without_card)
                if tot >= limit_cents:
                    r_idxs, rec_nums, refs = _collect_rows(without_card)
                    lead = {
                        "rule": "same_day_vendor_payments_reaching_limit",
                        "vendor": without_card[0]["vendor"],
                        "date": date,
                        "card_id": None,
                        "card_evidence_available": False,
                        "count": len(without_card),
                        "total_cents": tot,
                        "total_usd": _format_usd(tot),
                        "total_usd_exact": _format_usd_exact(tot),
                        "row_indexes": r_idxs,
                        "record_numbers": rec_nums,
                        "alternative_explanation": (
                            "This dataset does not include card or buyer identifiers, so it cannot establish whether "
                            "these same-day payments came from one card, one buyer, or separate departments/orders."
                        ),
                        "records_question": "Can the agency provide the underlying vouchers, purchase orders, and approving department records for that date?",
                    }
                    if refs:
                        lead["transaction_refs"] = refs
                    leads.append(lead)

    # 3. Near-limit pattern: 6+ charges to same exact raw vendor between 85% and <100% of limit
    if limit_cents is not None:
        lower = (limit_cents * 85 + 50) // 100
        near_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for r in sanitized:
            if lower <= r["cents"] < limit_cents:
                card = r["card_id"] if all_have_cards else ""
                near_groups[(r["vendor_key"], card)].append(r)
        for (_, card), items in sorted(
            near_groups.items(),
            key=lambda kv: (kv[1][0]["vendor"], kv[0][1], kv[1][0]["row_index"]),
        ):
            if len(items) >= 6:
                r_idxs, rec_nums, refs = _collect_rows(items)
                tot = sum(x["cents"] for x in items)
                lead = {
                    "rule": "recurring_near_limit",
                    "vendor": items[0]["vendor"],
                    "date": "multi-date",
                    "card_id": card or None,
                    "count": len(items),
                    "total_cents": tot,
                    "total_usd": _format_usd(tot),
                    "total_usd_exact": _format_usd_exact(tot),
                    "row_indexes": r_idxs,
                    "record_numbers": rec_nums,
                    "alternative_explanation": "A recurring service agreement or subscription can legitimately carry a fixed price below the threshold.",
                    "records_question": "What contract pricing schedule and approval threshold governed these recurring payments?",
                }
                if refs:
                    lead["transaction_refs"] = refs
                leads.append(lead)

    # 4. Single-card vendor concentration: 1 card accounts for all 4+ charges >= $10,000 to a vendor (when 2+ cards exist overall)
    if all_have_cards:
        distinct_cards = {r["card_id"] for r in sanitized}
        if len(distinct_cards) >= 2:
            by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in sanitized:
                by_vendor[r["vendor_key"]].append(r)
            for _, items in sorted(
                by_vendor.items(),
                key=lambda kv: (kv[1][0]["vendor"], kv[1][0]["row_index"]),
            ):
                cards_used = {x["card_id"] for x in items}
                tot = sum(x["cents"] for x in items)
                if len(cards_used) == 1 and len(items) >= 4 and tot >= 1_000_000:
                    sole_card = next(iter(cards_used))
                    r_idxs, rec_nums, refs = _collect_rows(items)
                    lead = {
                        "rule": "single_card_vendor_concentration",
                        "vendor": items[0]["vendor"],
                        "date": "multi-date",
                        "card_id": sole_card,
                        "count": len(items),
                        "total_cents": tot,
                        "total_usd": _format_usd(tot),
                        "total_usd_exact": _format_usd_exact(tot),
                        "row_indexes": r_idxs,
                        "record_numbers": rec_nums,
                        "alternative_explanation": "A specialist supplier may legitimately serve a single department or program.",
                        "records_question": "How was this vendor selected, and does any other department use it?",
                    }
                    if refs:
                        lead["transaction_refs"] = refs
                    leads.append(lead)

    # 5. Fiscal year-end spike (>= 3x prior 11-month median when all 12 months have purchases)
    if fiscal_end_month is not None:
        by_month: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for r in sanitized:
            if len(r["date"]) >= 7 and r["date"][4] == "-":
                try:
                    y, m = int(r["date"][:4]), int(r["date"][5:7])
                except ValueError:
                    continue
                if 1 <= m <= 12:
                    by_month[y * 12 + (m - 1)].append(r)
        for month_idx, items in sorted(by_month.items()):
            if month_idx % 12 != fiscal_end_month - 1:
                continue
            prior_months = [by_month.get(month_idx - 11 + offset, []) for offset in range(11)]
            if any(not grp for grp in prior_months):
                continue
            prior_totals = sorted(sum(x["cents"] for x in grp) for grp in prior_months)
            median_cents = prior_totals[5]
            curr_total = sum(x["cents"] for x in items)
            if curr_total >= 3 * median_cents:
                r_idxs, rec_nums, refs = _collect_rows(items)
                lead = {
                    "rule": "fiscal_year_end_spike",
                    "vendor": "agency-wide",
                    "date": items[0]["date"][:7],
                    "card_id": None,
                    "count": len(items),
                    "total_cents": curr_total,
                    "total_usd": _format_usd(curr_total),
                    "total_usd_exact": _format_usd_exact(curr_total),
                    "baseline_median_usd": _format_usd(median_cents),
                    "row_indexes": r_idxs,
                    "record_numbers": rec_nums,
                    "alternative_explanation": "Annual renewals, multi-month supply orders, or seasonal projects often settle before fiscal close.",
                    "records_question": "Which multi-month contracts or capital approvals explain this fiscal year-end total?",
                }
                if refs:
                    lead["transaction_refs"] = refs
                leads.append(lead)

    distinct_vendor_keys = {r["vendor_key"] for r in sanitized}
    distinct_vendors = sorted({r["vendor"] for r in sanitized})
    total_screened_cents = sum(r["cents"] for r in sanitized)
    multi_line_tx_count = sum(1 for r in sanitized if r["line_count"] > 1)

    collapse_summary = (
        f"accounting_mode={accounting_mode}"
        + (f" (layout={layout})" if layout else "")
        + (f"; collapsed {rows_collapsed} duplicate/item line(s) across {multi_line_tx_count} multi-line transaction(s)" if rows_collapsed else "")
        + (f"; {excluded_conflict} row(s) omitted for transaction-group conflict" if excluded_conflict else "")
    )

    finding = Finding(
        finding_id="finding:repeat-purchases-screen",
        title="Purchasing-card and municipal spending lead screen",
        summary=(
            f"Public records show {len(sanitized)} eligible purchase transaction(s) totaling "
            f"${_format_usd_exact(total_screened_cents)} (from {len(raw_rows)} input row(s); {collapse_summary}; "
            f"{excluded_missing_amount} omitted for missing amount, {excluded_missing_key} missing transaction ref, "
            f"{excluded_credits_or_zero} credits/zeros, {excluded_incomplete} incomplete) across "
            f"{len(distinct_vendor_keys)} distinct exact vendor label(s); identified {len(leads)} research lead(s) worth asking about."
        ),
        level=EvidenceLevel.RESEARCH_LEAD,
        data_origin=data_origin,
        demonstration_only=is_fictional,
        fictional_warning=fictional_warning,
        receipts=[
            PrimaryReceipt(
                source_id="spending-ledger",
                label=str(inputs.get("dataset_name") or "Submitted spending ledger snapshot"),
                url=source_url,
                date=snapshot_date,
                date_type="snapshot_date",
                scope=(
                    f"{len(sanitized)} eligible transaction(s) from {len(raw_rows)} row(s); "
                    f"accounting_mode={accounting_mode}; exact vendor label grouping"
                ),
                blob_sha256=str(inputs.get("blob_sha256") or ""),
                locator=str(inputs.get("csv_path") or "purchases"),
            )
        ] if source_url and inputs.get("blob_sha256") else [],
        limitations=[
            "Exact vendor labels are kept strictly separate so similarly named distinct businesses are never conflated.",
            "Missing or blank amounts are excluded and never converted to zero.",
            "Cardholder and staff names are scrubbed at ingest.",
            f"Transaction collapse mode `{accounting_mode}` applied before totals and pattern checks; conflicting transaction-ref groups are omitted rather than guessed.",
            "Transaction rows alone cannot prove policy violations; itemized invoices and approval logs are required.",
        ],
        alternative_explanations=[
            "Duplicate amounts on the same date may reflect separate valid invoices, partial shipments, or fixed-price retainers."
        ],
        unresolved_questions=[
            "Obtain itemized invoices, purchase orders, and credit memos for each flagged group."
        ],
        metrics={
            "playbook": "pcard-usd/2",
            "data_origin": data_origin,
            "accounting_mode": accounting_mode,
            "layout": layout,
            "rows_input": len(raw_rows),
            "rows_screened": len(sanitized),
            "transactions_screened": len(sanitized),
            "rows_collapsed": rows_collapsed,
            "multi_line_transactions": multi_line_tx_count,
            "total_screened_cents": total_screened_cents,
            "total_screened_usd": _format_usd_exact(total_screened_cents),
            "excluded_missing_amount": excluded_missing_amount,
            "excluded_missing_key": excluded_missing_key,
            "excluded_conflict": excluded_conflict,
            "conflicting_transaction_refs": conflicting_transaction_refs,
            "excluded_credits_or_zero": excluded_credits_or_zero,
            "excluded_incomplete": excluded_incomplete,
            "scrubbed_person_columns": sorted(scrubbed_columns),
            "input_sha256": explicit_sha,
            "rows_payload_sha256": rows_payload_sha,
            "distinct_vendor_count": len(distinct_vendor_keys),
            "distinct_vendors": distinct_vendors,
            "leads_count": len(leads),
            "leads": leads,
        },
    )

    followups = [lead["records_question"] for lead in leads] or [
        "No repeat, split, near-limit, concentration, or year-end leads detected under current thresholds; absence of leads does not guarantee completeness."
    ]

    return {
        "findings": [finding],
        "unresolved_questions": finding.unresolved_questions,
        "followup_requests": followups,
    }


METHOD = InvestigationMethod(
    method_id="repeat_purchases",
    name="Repeat, Split, and Near-Limit Purchase Screen",
    category="procurement",
    summary=(
        "Screens purchasing-card or municipal spending ledgers (pcard-usd/2) with exact Denver/Austin "
        "transaction collapse, equal same-day charges, same-day split purchases, recurring near-limit payments, "
        "single-card vendor concentration, and fiscal year-end spikes while scrubbing cardholder names and "
        "keeping missing amounts distinct from zero."
    ),
    required_sources=("boston_open_checkbook",),
    execute=execute,
    example_question="Which recurring or same-day municipal purchases warrant itemized invoice verification?",
    limitations=("Flagged patterns are research leads only and never establish wrongdoing without underlying invoices.",),
)
