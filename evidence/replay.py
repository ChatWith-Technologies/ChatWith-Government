"""Portable, cryptographically verifiable investigation replay bundles with privacy scrubbing."""

from __future__ import annotations

import json
import math
import re
from decimal import Decimal
from typing import Any

from engine.runtime.runner import sha256_bytes, utc_now_iso
from evidence.models import DataOrigin, FICTIONAL_WARNING, detect_fictional_inputs, resolve_data_origin

REPLAY_SCHEMA = "chatwith.replay-bundle.v1"

SENSITIVE_PII_KEYS = frozenset(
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
        "private_street_address",
        "residential_address",
        "card_number",
        "card_num",
        "credit_card",
        "credit_card_number",
        "account_number",
        "bank_account",
        "routing_number",
        "pan",
        "ssn",
        "social_security",
        "social_security_number",
        "dob",
        "date_of_birth",
    }
)

_CARD_CANDIDATE_RE = re.compile(r"^[0-9][0-9 \-]{11,22}[0-9]$")
_SSN_RE = re.compile(r"^\d{3}-\d{2}-\d{4}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


_INLINE_FLOAT_PAN_RE = re.compile(r"(?<!\d)(\d{13,19})\.0+(?!\d)")
_INLINE_SCI_PAN_RE = re.compile(r"(?<!\d)\d+(?:\.\d+)?[eE][+\-]?\d{1,3}(?!\d)")
_INLINE_CARD_RE = re.compile(r"(?<!\d)\d(?:[\s\-]?\d){12,}(?!\d)")
_INLINE_SSN_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_INLINE_EMAIL_RE = re.compile(
    r"(?:(?<=%[0-9A-Fa-f]{2})|(?<![A-Za-z0-9._+\-%]))(?:[A-Za-z0-9._+\-]|%(?:2B|2E|2D|5F))+(?:@|%40|%2540)[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b",
    re.IGNORECASE,
)
_NON_CARD_NUMERIC_KEYS = frozenset(
    {
        "cents",
        "total_cents",
        "total_screened_cents",
        "amount_cents",
        "baseline_median_cents",
        "timestamp_ms",
        "epoch_ms",
    }
)


def _normalize_key(key: str) -> str:
    return re.sub(r"[\s\-]+", "_", str(key).strip().lower())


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


def _looks_like_card_number(value: str) -> bool:
    s = value.strip()
    if not _CARD_CANDIDATE_RE.fullmatch(s):
        return False
    digits = re.sub(r"[\s\-]", "", s)
    return 13 <= len(digits) <= 19 and digits.isdigit() and _luhn_valid(digits)


def scrub_sensitive_text(
    text: str,
    *,
    field_label: str = "text",
    scrubbed_fields: set[str] | None = None,
) -> str:
    """Redact Luhn-valid payment card numbers, SSNs, and email addresses anywhere inside a string."""
    if not text:
        return text
    out = text

    def _replace_float_pan(match: re.Match[str]) -> str:
        digits = match.group(1)
        if 13 <= len(digits) <= 19 and digits.isdigit() and _luhn_valid(digits):
            if scrubbed_fields is not None:
                scrubbed_fields.add(field_label)
            return "[REDACTED_CARD_NUMBER]"
        return match.group(0)

    out = _INLINE_FLOAT_PAN_RE.sub(_replace_float_pan, out)

    def _replace_sci_pan(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            dec = Decimal(raw)
        except Exception:
            return raw
        if dec.is_finite() and _MIN_PAN_DEC <= dec <= _MAX_PAN_DEC and dec == dec.to_integral_value():
            digits = str(int(dec))
            if 13 <= len(digits) <= 19 and digits.isdigit() and _luhn_valid(digits):
                if scrubbed_fields is not None:
                    scrubbed_fields.add(field_label)
                return "[REDACTED_CARD_NUMBER]"
        return raw

    out = _INLINE_SCI_PAN_RE.sub(_replace_sci_pan, out)

    def _replace_card(match: re.Match[str]) -> str:
        raw = match.group(0)
        digit_positions = [(i, ch) for i, ch in enumerate(raw) if ch.isdigit()]
        all_digits = "".join(ch for _, ch in digit_positions)
        if 13 <= len(all_digits) <= 19 and _luhn_valid(all_digits):
            if scrubbed_fields is not None:
                scrubbed_fields.add(field_label)
            return "[REDACTED_CARD_NUMBER]"
        # Sliding token-boundary-aligned Luhn scan so a valid 13-19 digit PAN followed
        # or preceded by adjacent digits (e.g., an expiry `12/28`) is still redacted
        # without falsely slicing unseparated 20+ digit reference IDs.
        n = len(digit_positions)
        starts = [0] + [k for k in range(1, n) if digit_positions[k][0] > digit_positions[k - 1][0] + 1]
        ends = [k for k in range(1, n) if digit_positions[k][0] > digit_positions[k - 1][0] + 1] + [n]
        pieces: list[str] = []
        cursor = 0
        s_idx = 0
        matched_any = False
        while s_idx < len(starts):
            si = starts[s_idx]
            if digit_positions[si][0] < cursor:
                s_idx += 1
                continue
            chosen_end: int | None = None
            for ei in reversed(ends):
                length = ei - si
                if 13 <= length <= 19 and _luhn_valid(all_digits[si:ei]):
                    chosen_end = ei
                    break
            if chosen_end is not None:
                span_start = digit_positions[si][0]
                span_end = digit_positions[chosen_end - 1][0] + 1
                pieces.append(raw[cursor:span_start])
                pieces.append("[REDACTED_CARD_NUMBER]")
                cursor = span_end
                matched_any = True
            s_idx += 1
        if matched_any:
            pieces.append(raw[cursor:])
            if scrubbed_fields is not None:
                scrubbed_fields.add(field_label)
            return "".join(pieces)
        return raw

    out = _INLINE_CARD_RE.sub(_replace_card, out)

    def _replace_ssn(match: re.Match[str]) -> str:
        if scrubbed_fields is not None:
            scrubbed_fields.add(field_label)
        return "[REDACTED_SSN]"

    out = _INLINE_SSN_RE.sub(_replace_ssn, out)

    def _replace_email(match: re.Match[str]) -> str:
        if scrubbed_fields is not None:
            scrubbed_fields.add(field_label)
        return "[REDACTED_EMAIL]"

    out = _INLINE_EMAIL_RE.sub(_replace_email, out)

    return out


_MIN_PAN_INT = 10**12
_MAX_PAN_INT = 10**19 - 1
_MIN_PAN_DEC = Decimal(_MIN_PAN_INT)
_MAX_PAN_DEC = Decimal(_MAX_PAN_INT)


def extract_pan_digits(value: Any) -> str | None:
    """Return canonical 13-19 Luhn-valid digits if `value` represents a payment card number
    (int, float, Decimal, formatted string, '.0+' string, or scientific-notation string), else None.
    Strictly bounds numeric range BEFORE int/str conversion to avoid huge-number DoS."""
    if value is None or isinstance(value, bool):
        return None
    digits: str | None = None
    if isinstance(value, int):
        if _MIN_PAN_INT <= value <= _MAX_PAN_INT:
            digits = str(value)
    elif isinstance(value, float):
        if math.isfinite(value) and 1e12 <= value < 1e19 and value.is_integer():
            digits = f"{value:.0f}"
    elif isinstance(value, Decimal):
        if value.is_finite() and _MIN_PAN_DEC <= value <= _MAX_PAN_DEC and value == value.to_integral_value():
            digits = str(int(value))
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if _CARD_CANDIDATE_RE.fullmatch(s):
            digits = re.sub(r"[\s\-]", "", s)
        else:
            m_float = _INLINE_FLOAT_PAN_RE.fullmatch(s)
            if m_float:
                digits = m_float.group(1)
            elif _INLINE_SCI_PAN_RE.fullmatch(s):
                try:
                    dec = Decimal(s)
                except Exception:
                    return None
                if dec.is_finite() and _MIN_PAN_DEC <= dec <= _MAX_PAN_DEC and dec == dec.to_integral_value():
                    digits = str(int(dec))
    if digits and 13 <= len(digits) <= 19 and digits.isdigit() and _luhn_valid(digits):
        return digits
    return None


def scrub_sensitive_number(
    value: Any,
    *,
    field_label: str = "value",
    scrubbed_fields: set[str] | None = None,
) -> tuple[Any, bool]:
    """Redact numeric JSON values (int/float/Decimal) that represent Luhn-valid 13-19 digit card numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return value, False
    if _normalize_key(field_label) in _NON_CARD_NUMERIC_KEYS:
        return value, False
    if extract_pan_digits(value) is not None:
        if scrubbed_fields is not None:
            scrubbed_fields.add(field_label)
        return "[REDACTED_CARD_NUMBER]", True
    return value, False


def scrub_for_replay(
    obj: Any,
    *,
    scrubbed_fields: set[str] | None = None,
    _field_label: str = "value",
) -> Any:
    """Recursively remove cardholder/personal PII fields and raw payment card numbers from replay payloads."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, Decimal):
        redacted, was_redacted = scrub_sensitive_number(
            obj, field_label=_field_label, scrubbed_fields=scrubbed_fields
        )
        return redacted if was_redacted else str(obj)
    if isinstance(obj, (int, float)):
        redacted, _ = scrub_sensitive_number(
            obj, field_label=_field_label, scrubbed_fields=scrubbed_fields
        )
        return redacted
    if isinstance(obj, str):
        return scrub_sensitive_text(obj, field_label=_field_label, scrubbed_fields=scrubbed_fields)
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            norm_k = _normalize_key(str(k))
            if norm_k in SENSITIVE_PII_KEYS:
                if scrubbed_fields is not None:
                    scrubbed_fields.add(str(k))
                continue
            cleaned[k] = scrub_for_replay(v, scrubbed_fields=scrubbed_fields, _field_label=str(k))
        return cleaned
    if isinstance(obj, list):
        return [scrub_for_replay(item, scrubbed_fields=scrubbed_fields, _field_label=_field_label) for item in obj]
    if isinstance(obj, tuple):
        return [scrub_for_replay(item, scrubbed_fields=scrubbed_fields, _field_label=_field_label) for item in obj]
    return obj


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def build_replay_bundle(
    *,
    investigation_id: str,
    method_id: str,
    question: str,
    inputs: dict[str, Any],
    findings: list[dict[str, Any]],
    graph_snapshot: dict[str, Any] | None = None,
    evaluations: list[dict[str, Any]] | None = None,
    created_at: str | None = None,
    data_origin: str | None = None,
    fictional_warning: str | None = None,
    extra_scrubbed_fields: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Create a privacy-scrubbed, self-contained replay bundle with a deterministic SHA-256 content hash."""
    scrubbed_fields: set[str] = set(extra_scrubbed_fields or ())
    safe_question = scrub_sensitive_text(str(question), field_label="question", scrubbed_fields=scrubbed_fields)
    safe_inputs = scrub_for_replay(inputs, scrubbed_fields=scrubbed_fields)
    safe_findings = scrub_for_replay(findings, scrubbed_fields=scrubbed_fields)
    safe_evaluations = scrub_for_replay(list(evaluations or []), scrubbed_fields=scrubbed_fields)
    safe_graph = scrub_for_replay(graph_snapshot or {"nodes": [], "edges": []}, scrubbed_fields=scrubbed_fields)

    is_fict_in, _ = detect_fictional_inputs(safe_inputs)
    is_fict_f = any(
        isinstance(f, dict) and (f.get("data_origin") == DataOrigin.FICTIONAL_EXAMPLE.value or f.get("demonstration_only"))
        for f in safe_findings
    )
    is_fict_ev = any(
        isinstance(e, dict) and (e.get("data_origin") == DataOrigin.FICTIONAL_EXAMPLE.value or e.get("demonstration_only"))
        for e in safe_evaluations
    )
    if data_origin == DataOrigin.FICTIONAL_EXAMPLE.value or is_fict_in or is_fict_f or is_fict_ev:
        effective_origin = DataOrigin.FICTIONAL_EXAMPLE.value
        effective_warning: str | None = fictional_warning or FICTIONAL_WARNING
    else:
        effective_origin = data_origin or resolve_data_origin(safe_inputs)
        effective_warning = fictional_warning

    body: dict[str, Any] = {
        "schema": REPLAY_SCHEMA,
        "investigation_id": investigation_id,
        "method_id": method_id,
        "question": safe_question,
        "created_at": created_at or utc_now_iso(),
        "data_origin": effective_origin,
        "fictional_warning": effective_warning,
        "privacy_scrubbed": True,
        "scrubbed_fields": sorted(scrubbed_fields),
        "inputs": safe_inputs,
        "findings": safe_findings,
        "evaluations": safe_evaluations,
        "graph_snapshot": safe_graph,
    }
    bundle_sha256 = sha256_bytes(_canonical_json(body))
    return {
        **body,
        "bundle_sha256": bundle_sha256,
    }


def verify_replay_bundle(bundle: dict[str, Any]) -> tuple[bool, list[str]]:
    """Verify schema and SHA-256 integrity of an exported replay bundle."""
    errors: list[str] = []
    if not isinstance(bundle, dict):
        return False, ["replay bundle must be a JSON object"]
    if bundle.get("schema") != REPLAY_SCHEMA:
        errors.append(f"unexpected replay schema: {bundle.get('schema')!r}")
    recorded_sha = str(bundle.get("bundle_sha256") or "")
    if not recorded_sha:
        errors.append("missing bundle_sha256")
    else:
        body = {k: v for k, v in bundle.items() if k != "bundle_sha256"}
        computed = sha256_bytes(_canonical_json(body))
        if computed != recorded_sha:
            errors.append(f"bundle_sha256 mismatch (recorded={recorded_sha}, computed={computed})")
    return len(errors) == 0, errors
