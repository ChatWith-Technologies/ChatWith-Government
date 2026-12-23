"""Commons Non-Developer Intake & 7-State Reversible Review Queue.

Supports 4 plain-English non-developer actions requiring zero Git or JSON:
  1. `add_source`         — Add a source
  2. `suggest_connection` — Suggest a connection (enforces the 4-question edge proof)
  3. `correct_record`     — Correct a record
  4. `challenge_finding`  — Challenge a finding

Enforces the explicit 7-state reversible review lifecycle:
  submitted -> automatically_checked -> possible_connection ->
    verified_connection | disputed | rejected | withdrawn

HARD INVARIANT:
  A GitHub PR merge or local submission NEVER auto-imports into production `cwv2`.
  Every merged or submitted item enters internal review (`submitted` /
  `automatically_checked`) and requires explicit, reversible human review before
  becoming `verified_connection`.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

PRODUCTION_AUTO_IMPORT_FORBIDDEN: bool = True

PLAIN_ENGLISH_ACTIONS: dict[str, dict[str, str]] = {
    "add_source": {
        "label": "Add a source",
        "description": "Nominate a public government dataset, portal, or agency filing feed for inclusion.",
    },
    "suggest_connection": {
        "label": "Suggest a connection",
        "description": "Propose a documented link between two public entities using the 4-question evidence proof.",
    },
    "correct_record": {
        "label": "Correct a record",
        "description": "Flag a typo, wrong date, broken primary-source link, or entity mismatch with a primary source.",
    },
    "challenge_finding": {
        "label": "Challenge a finding",
        "description": "Dispute an interpretation, add missing context, or cite an alternative primary record.",
    },
}

REVIEW_STATES: tuple[str, ...] = (
    "submitted",
    "automatically_checked",
    "possible_connection",
    "verified_connection",
    "disputed",
    "rejected",
    "withdrawn",
)

# Explicit reversible transition graph. Every final state remains reversible back to
# `possible_connection`, `disputed`, or `withdrawn` so mistakes can always be undone.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "submitted": frozenset({"automatically_checked", "rejected", "withdrawn"}),
    "automatically_checked": frozenset({"possible_connection", "rejected", "withdrawn"}),
    "possible_connection": frozenset({"verified_connection", "disputed", "rejected", "withdrawn"}),
    "verified_connection": frozenset({"disputed", "possible_connection", "withdrawn"}),
    "disputed": frozenset({"possible_connection", "verified_connection", "rejected", "withdrawn"}),
    "rejected": frozenset({"possible_connection", "withdrawn"}),
    "withdrawn": frozenset({"submitted"}),
}

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.\-])?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)")
_CARD_PAN_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PRIVATE_HOST_RE = re.compile(
    r"^(?:localhost|127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|::1$)",
    re.IGNORECASE,
)
_ACCUSATORY_RE = re.compile(
    r"\b(?:corrupt|corruption|bribe|bribery|kickback|pay[- ]to[- ]play|criminal|illegal|fraud|fraudulent|guilty|conspiracy|crooked)\b",
    re.IGNORECASE,
)


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _contains_card_pan(text: str) -> bool:
    for m in _CARD_PAN_RE.finditer(text):
        digits = re.sub(r"[^0-9]", "", m.group(0))
        if _luhn_valid(digits):
            return True
    return False


_ALLOWED_PAYLOAD_KEYS: frozenset[str] = frozenset({
    "action",
    "actor",
    "source_url",
    "summary",
    "date_type",
    "from_entity",
    "to_entity",
    "connection_what",
    "connection_when",
    "conclusion_scope",
    "source_name",
    "agency_or_publisher",
    "target_record_id",
})


def _is_private_or_unsafe_host(hostname: str) -> bool:
    host = hostname.strip().lower().strip("[]")
    if not host or host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_unspecified
            or ip.is_reserved
            or ip.is_multicast
        )
    except ValueError:
        return bool(_PRIVATE_HOST_RE.search(host))


def _redact_pii_string(text: str, *, include_pan: bool = True) -> str:
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    redacted = _SSN_RE.sub("[REDACTED_SSN]", redacted)
    redacted = _PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    if not include_pan:
        return redacted

    def _mask_pan(match: re.Match[str]) -> str:
        digits = re.sub(r"[^0-9]", "", match.group(0))
        return "[REDACTED_CARD_NUMBER]" if _luhn_valid(digits) else match.group(0)

    return _CARD_PAN_RE.sub(_mask_pan, redacted)


def _redact_pii_value(value: Any, *, key: str = "") -> Any:
    if isinstance(value, str):
        # Always redact emails/SSNs/phones across every field (including from_entity,
        # to_entity, target_record_id, and source_url); skip Luhn PAN check only on
        # structured target_record_id so 18-digit IRS object_ids are preserved.
        return _redact_pii_string(value, include_pan=(key != "target_record_id"))
    if isinstance(value, list):
        return [_redact_pii_value(v, key=key) for v in value]
    if isinstance(value, dict):
        return {str(k): _redact_pii_value(v, key=str(k)) for k, v in value.items()}
    return value


def _redact_pii_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in payload.items():
        if k in ("id", "state", "action"):
            out[k] = v
        else:
            out[k] = _redact_pii_value(v, key=k)
    return out


def _collect_strings(value: Any, *, key: str = "", exclude_keys: frozenset[str] = frozenset()) -> list[str]:
    if key in exclude_keys:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_collect_strings(item, key=key, exclude_keys=exclude_keys))
        return out
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            out.extend(_collect_strings(v, key=str(k), exclude_keys=exclude_keys))
        return out
    return []


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _validate_primary_https_url(url: str) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return "Primary source URL is required."
    u = url.strip()
    if any(ord(c) <= 32 or ord(c) == 127 for c in u):
        return "Primary source URL must not contain whitespace or control characters."
    parsed = urlsplit(u)
    if parsed.scheme != "https" or not parsed.hostname:
        return "Primary source URL must use https:// with a public hostname."
    if parsed.username is not None or parsed.password is not None:
        return "Primary source URL must not contain embedded credentials."
    if _is_private_or_unsafe_host(parsed.hostname):
        return "Primary source URL must point to a public primary record, not a private/loopback host."
    return None


def run_automatic_checks(submission: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic privacy, neutral-wording, and 4-question evidence checks."""
    errors: list[str] = []
    warnings: list[str] = []

    action = submission.get("action")
    if action not in PLAIN_ENGLISH_ACTIONS:
        errors.append(f"Unsupported action {action!r}; must be one of {sorted(PLAIN_ENGLISH_ACTIONS)}.")

    source_url = submission.get("source_url", "")
    url_err = _validate_primary_https_url(source_url)
    if url_err:
        errors.append(url_err)

    summary = str(submission.get("summary") or "").strip()
    if len(summary) < 12:
        errors.append("Summary must explain the record in at least 12 characters of plain English.")

    # Action-specific 4-question edge proof for `suggest_connection`
    if action == "suggest_connection":
        for field_name in ("connection_what", "connection_when", "conclusion_scope", "from_entity", "to_entity"):
            val = str(submission.get(field_name) or "").strip()
            if not val:
                errors.append(f"suggest_connection requires non-empty `{field_name}`.")

    if action == "add_source":
        for field_name in ("source_name", "agency_or_publisher"):
            if not str(submission.get(field_name) or "").strip():
                errors.append(f"add_source requires non-empty `{field_name}`.")

    if action in ("correct_record", "challenge_finding"):
        if not str(submission.get("target_record_id") or "").strip():
            errors.append(f"{action} requires non-empty `target_record_id`.")

    # Reject unknown keys or nested structures so unvalidated PII cannot smuggle past checks
    for k, v in submission.items():
        if k in ("id", "state", "transitions", "auto_check", "submission_sha256", "production_import_status"):
            continue
        if k not in _ALLOWED_PAYLOAD_KEYS:
            errors.append(f"Unsupported submission field `{k}`; only documented flat fields are accepted.")
        elif v is not None and not isinstance(v, str):
            errors.append(f"Field `{k}` must be a plain string (nested objects/arrays are not permitted).")

    # Recursively scan every string value (including from_entity/to_entity/target_record_id)
    # for PII and accusatory language; exclude only structured target_record_id from PAN scan.
    text_blob = "\n".join(
        _collect_strings(submission, exclude_keys=frozenset({"source_url", "id", "state"}))
    )
    free_text_for_pan = "\n".join(
        _collect_strings(submission, exclude_keys=frozenset({"source_url", "id", "state", "target_record_id"}))
    )
    if _EMAIL_RE.search(text_blob) or (isinstance(source_url, str) and _EMAIL_RE.search(source_url)):
        errors.append("Submission contains an email address; remove personal contact details.")
    if _SSN_RE.search(text_blob):
        errors.append("Submission contains an SSN-like pattern; remove personal identifiers.")
    if _PHONE_RE.search(text_blob):
        errors.append("Submission contains a phone number; remove personal contact details.")
    if _contains_card_pan(free_text_for_pan):
        errors.append("Submission contains a 13-19 digit card/account number; remove payment identifiers.")

    accusatory_match = _ACCUSATORY_RE.search(text_blob)
    if accusatory_match:
        errors.append(
            f"Submission uses accusatory or legal-conclusion wording (`{accusatory_match.group(0)}`); "
            "describe only what the cited public record shows."
        )

    if not str(submission.get("date_type") or "").strip():
        warnings.append("Specify date_type (e.g. filing_date, event_date, publication_date, checked_date).")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checked_at": _utc_now(),
        "production_auto_import_forbidden": PRODUCTION_AUTO_IMPORT_FORBIDDEN,
    }


class CommonsReviewQueue:
    """Local JSONL-backed 7-state reversible review queue for Commons submissions."""

    def __init__(self, storage_path: Path) -> None:
        self.storage_path = Path(storage_path)
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self._items: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.storage_path.exists():
            return
        for line in self.storage_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("id"):
                self._items[str(obj["id"])] = obj

    def _save(self) -> None:
        tmp = self.storage_path.with_suffix(self.storage_path.suffix + ".tmp")
        lines = [
            json.dumps(self._items[k], sort_keys=True, ensure_ascii=False)
            for k in sorted(self._items)
        ]
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        tmp.replace(self.storage_path)

    def submit(self, payload: dict[str, Any], *, actor: str = "citizen") -> dict[str, Any]:
        """Submit a plain-English Commons item, run automatic checks, and place it into review.

        NEVER enters `verified_connection` or live production automatically.
        """
        action = str(payload.get("action") or "").strip()
        if action not in PLAIN_ENGLISH_ACTIONS:
            raise ValueError(f"Unknown Commons action {action!r}; choose from {sorted(PLAIN_ENGLISH_ACTIONS)}")

        now = _utc_now()
        item_id = f"commons-{uuid.uuid4().hex[:12]}"
        clean_payload = {
            k: v
            for k, v in payload.items()
            if k not in ("id", "state", "transitions", "auto_check", "submission_sha256", "production_import_status")
        }
        unknown_keys = sorted(k for k in clean_payload if k not in _ALLOWED_PAYLOAD_KEYS)
        if unknown_keys:
            raise ValueError(f"Unsupported Commons submission fields: {', '.join(unknown_keys)}")
        for k, v in clean_payload.items():
            if v is not None and not isinstance(v, str):
                raise ValueError(f"Commons field `{k}` must be a plain string; nested objects/arrays are rejected.")
        canonical_bytes = json.dumps(clean_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(canonical_bytes).hexdigest()

        checks = run_automatic_checks(clean_payload)
        stored_payload = clean_payload if checks["passed"] else _redact_pii_payload(clean_payload)
        transitions: list[dict[str, Any]] = [
            {
                "from_state": None,
                "to_state": "submitted",
                "at": now,
                "actor": actor,
                "reason": f"Submitted via plain-English action `{action}`.",
            }
        ]
        state = "submitted"
        if checks["passed"]:
            state = "automatically_checked"
            transitions.append(
                {
                    "from_state": "submitted",
                    "to_state": "automatically_checked",
                    "at": checks["checked_at"],
                    "actor": "automatic_checker",
                    "reason": "Passed privacy, primary-source URL, 4-question evidence, and neutral-wording checks.",
                }
            )

        item = {
            "id": item_id,
            "action": action,
            "action_label": PLAIN_ENGLISH_ACTIONS[action]["label"],
            "state": state,
            "created_at": now,
            "updated_at": checks["checked_at"],
            "submission_sha256": digest,
            "payload": stored_payload,
            "pii_redacted_on_store": stored_payload != clean_payload,
            "auto_check": checks,
            "transitions": transitions,
            "production_import_status": "internal_review_only_never_auto_imported",
        }
        self._items[item_id] = item
        self._save()
        return item

    def transition(
        self,
        item_id: str,
        to_state: str,
        *,
        actor: str,
        reason: str,
    ) -> dict[str, Any]:
        """Reversibly transition an item along the 7-state lifecycle with audit trail."""
        if item_id not in self._items:
            raise KeyError(f"Unknown Commons item {item_id!r}")
        if to_state not in REVIEW_STATES:
            raise ValueError(f"Invalid review state {to_state!r}; must be one of {REVIEW_STATES}")
        if not (actor or "").strip() or not (reason or "").strip():
            raise ValueError("Both non-empty `actor` and `reason` are required for every review transition.")

        item = self._items[item_id]
        current = item["state"]
        allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
        if to_state not in allowed:
            raise ValueError(
                f"Transition {current!r} -> {to_state!r} is not allowed (allowed: {sorted(allowed)})"
            )
        if to_state in ("automatically_checked", "possible_connection", "verified_connection") and not item["auto_check"].get("passed"):
            raise ValueError(f"Cannot mark {to_state} unless automatic checks passed.")

        now = _utc_now()
        item["state"] = to_state
        item["updated_at"] = now
        item["transitions"].append(
            {
                "from_state": current,
                "to_state": to_state,
                "at": now,
                "actor": actor.strip(),
                "reason": reason.strip(),
            }
        )
        self._save()
        return item

    def get(self, item_id: str) -> dict[str, Any] | None:
        return self._items.get(item_id)

    def list_items(self, *, state: str | None = None, action: str | None = None) -> list[dict[str, Any]]:
        out = list(self._items.values())
        if state:
            out = [i for i in out if i["state"] == state]
        if action:
            out = [i for i in out if i["action"] == action]
        out.sort(key=lambda i: (i["updated_at"], i["id"]), reverse=True)
        return out

    def render_markdown_draft(self, item_id: str) -> str:
        """Render a clean, human-readable Markdown contribution packet (for optional PR review)."""
        item = self._items.get(item_id)
        if not item:
            raise KeyError(f"Unknown Commons item {item_id!r}")
        if not item.get("auto_check", {}).get("passed"):
            raise ValueError("Cannot render PR Markdown draft for an item that failed automatic privacy/evidence checks.")
        p = _redact_pii_payload(item["payload"])
        lines = [
            f"# {item['action_label']} (`{item['id']}`)",
            "",
            f"- **Review state:** `{item['state']}` (internal review only — never auto-imported to production)",
            f"- **Submission SHA-256:** `{item['submission_sha256']}`",
            f"- **Primary source URL:** {p.get('source_url', '')}",
            f"- **Date type:** {p.get('date_type') or 'not_specified'}",
            "",
            "## Summary",
            str(p.get("summary") or ""),
            "",
        ]
        if item["action"] == "suggest_connection":
            lines.extend(
                [
                    "## 4-Question Evidence Proof",
                    f"- **From entity:** {p.get('from_entity', '')}",
                    f"- **To entity:** {p.get('to_entity', '')}",
                    f"- **What connects them:** {p.get('connection_what', '')}",
                    f"- **When:** {p.get('connection_when', '')}",
                    f"- **Primary source:** {p.get('source_url', '')}",
                    f"- **What this does and does not conclude:** {p.get('conclusion_scope', '')}",
                    "",
                ]
            )
        return "\n".join(lines)
