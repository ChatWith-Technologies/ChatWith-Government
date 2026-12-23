"""Core evidence models enforcing ChatWith's Evidence Standard.

Separates:
  - Inspecting a primary record (always available to readers, even if an evaluator is offline)
  - Publishing an analytical interpretation (explicitly typed and gated)

Claim kinds (labeled right next to text):
  - record: Directly reported primary government fact.
  - estimate: Quantitative estimate with stated uncertainty/methodology.
  - inference: Narrow organization-level interpretation (e.g. lobbying stance) from cited passages.
  - pattern: Noncausal descriptive comparison with denominator, baseline, and limitations.
  - explanation: Competing or benign alternative reading.
  - opinion: Clearly labeled commentary, never mixed with official records.

Confidence vocabulary (plain language — never invented AI percentages):
  - exploratory | suggestive | strong
Chain confidence propagates by the weakest necessary link.

Evidence availability statuses (never conflating missing with zero or deleted):
  - verified | partial | checked_with_no_result | unavailable | withheld | unreadable | not_requested | stale | contradictory
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any

from engine.loaders.common import validate_sha256

HTTPS_URL_RE = re.compile(r"^https://\S+$")
ISO_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_ACCUSATORY_RE = re.compile(
    r"\b(?:SUSPICIOUS|CRITICAL\s+RISK|BRIBERY|CORRUPT(?:ION)?|PAY[\s-]TO[\s-]PLAY|BOUGHT\s+VOTE|QUID\s+PRO\s+QUO\s+PROVEN)\b",
    re.IGNORECASE,
)

FICTIONAL_WARNING = "Demonstration — fictional records. Do not report as an actual government investigation."

_FICTIONAL_FLAG_KEYS = frozenset(
    {
        "is_fictional_sample",
        "is_fictional",
        "fictional",
        "sample_only",
        "is_sample",
        "sample",
        "demonstration_only",
    }
)
_SHA_FIELD_KEYS = frozenset({"blob_sha256", "sha256", "receipt_sha256", "input_sha256"})


class DataOrigin(str, Enum):
    FICTIONAL_EXAMPLE = "fictional_example"
    OFFICIAL_RECORD = "official_record"
    LIVE_GOVERNMENT = "live_government"
    PRIVATE_BYOD = "private_byod"


ALLOWED_DATA_ORIGINS = frozenset(origin.value for origin in DataOrigin)


def is_synthetic_placeholder_sha256(value: Any) -> bool:
    """Detect synthetic placeholder SHA-256 strings (e.g. 0000..., 1111..., aaaa..., abab...)."""
    if not isinstance(value, str):
        return False
    cleaned = value.strip().lower()
    if not HEX64_RE.fullmatch(cleaned):
        return False
    if len(set(cleaned)) <= 2:
        return True
    for period in (1, 2, 4, 8):
        if cleaned == cleaned[:period] * (64 // period):
            return True
    if cleaned == "0123456789abcdef" * 4 or cleaned == "fedcba9876543210" * 4:
        return True
    return False


def _is_truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1"}
    return False


def detect_fictional_inputs(payload: Any, *, _max_depth: int = 8) -> tuple[bool, list[str]]:
    """Inspect an input or metrics payload for explicit fictional markers or synthetic placeholder hashes."""
    reasons: list[str] = []

    def _walk(obj: Any, path: str, depth: int) -> None:
        if depth > _max_depth or obj is None:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                key_low = str(k).strip().lower()
                child_path = f"{path}.{k}" if path else str(k)
                if key_low == "data_origin" and str(v or "").strip().lower() in {
                    DataOrigin.FICTIONAL_EXAMPLE.value,
                    "fictional",
                    "demonstration",
                    "demonstration_only",
                }:
                    reasons.append(f"{child_path}={v!r}")
                elif key_low in _FICTIONAL_FLAG_KEYS and _is_truthy_flag(v):
                    reasons.append(f"{child_path}=true")
                elif key_low in _SHA_FIELD_KEYS and is_synthetic_placeholder_sha256(v):
                    reasons.append(f"synthetic placeholder SHA-256 at {child_path} ({str(v)[:12]}...)")
                elif isinstance(v, (dict, list, tuple)):
                    _walk(v, child_path, depth + 1)
        elif isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                if isinstance(item, (dict, list, tuple)):
                    _walk(item, f"{path}[{idx}]", depth + 1)

    _walk(payload, "", 0)
    # Deduplicate preserving order
    unique = list(dict.fromkeys(reasons))
    return bool(unique), unique


def resolve_data_origin(
    payload: Any,
    *,
    default: str = DataOrigin.OFFICIAL_RECORD.value,
) -> str:
    """Resolve explicit data_origin, failing closed to fictional_example if fictional markers are detected."""
    is_fict, _ = detect_fictional_inputs(payload)
    if is_fict:
        return DataOrigin.FICTIONAL_EXAMPLE.value
    if isinstance(payload, dict):
        raw = str(payload.get("data_origin") or "").strip().lower()
        if raw in ALLOWED_DATA_ORIGINS:
            return raw
    return default if default in ALLOWED_DATA_ORIGINS else DataOrigin.OFFICIAL_RECORD.value


class EvidenceLevel(str, Enum):
    DEMONSTRATION_ONLY = "demonstration_only"
    RESEARCH_LEAD = "research_lead"
    SUPPORTED_FINDING = "supported_finding"
    PUBLISHED_FINDING = "published_finding"

    @property
    def audience(self) -> str:
        if self is EvidenceLevel.DEMONSTRATION_ONLY:
            return "demonstration_only"
        if self is EvidenceLevel.RESEARCH_LEAD:
            return "investigator_only"
        if self is EvidenceLevel.SUPPORTED_FINDING:
            return "investigator_and_collaborators"
        return "public"


class RelationshipState(str, Enum):
    CONFIRMED = "confirmed"
    POSSIBLE = "possible"
    EXCLUDED = "excluded"

    @property
    def public_label(self) -> str:
        if self is RelationshipState.CONFIRMED:
            return "Verified"
        if self is RelationshipState.POSSIBLE:
            return "Possible"
        return "Set aside"


class ClaimKind(str, Enum):
    RECORD = "record"
    ESTIMATE = "estimate"
    INFERENCE = "inference"
    PATTERN = "pattern"
    EXPLANATION = "explanation"
    OPINION = "opinion"


class ConfidenceTier(str, Enum):
    EXPLORATORY = "exploratory"
    SUGGESTIVE = "suggestive"
    STRONG = "strong"


class EvidenceAvailability(str, Enum):
    VERIFIED = "verified"
    PARTIAL = "partial"
    CHECKED_WITH_NO_RESULT = "checked_with_no_result"
    UNAVAILABLE = "unavailable"
    WITHHELD = "withheld"
    UNREADABLE = "unreadable"
    NOT_REQUESTED = "not_requested"
    STALE = "stale"
    CONTRADICTORY = "contradictory"


CONFIDENCE_RANK = {
    ConfidenceTier.EXPLORATORY: 0,
    ConfidenceTier.SUGGESTIVE: 1,
    ConfidenceTier.STRONG: 2,
}


def weakest_confidence(tiers: list[ConfidenceTier]) -> ConfidenceTier:
    """Propagate chain strength using the weakest necessary link."""
    if not tiers:
        return ConfidenceTier.EXPLORATORY
    return min(tiers, key=lambda t: CONFIDENCE_RANK[t])


def parse_money_decimal(value: Any, *, field_name: str = "amount") -> Decimal | None:
    """Parse monetary amount using exact Decimal arithmetic (never floating-point rounding)."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"))
    raw = str(value).strip().replace("$", "").replace(",", "")
    if not raw:
        return None
    try:
        return Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary Decimal for `{field_name}`: {value!r}") from exc


def format_money_decimal(value: Decimal | None, *, missing_label: str = "Not reported") -> str:
    """Format Decimal currency cleanly; missing stays explicitly labeled, never $0."""
    if value is None:
        return missing_label
    return f"${value:,.2f}"


def make_passage_id(blob_sha256: str, locator: str) -> str:
    """Persistent passage ID (inspired by muck) binding a claim to exact doc hash + locator."""
    clean_loc = re.sub(r"[^a-zA-Z0-9._:/#-]+", "_", str(locator or "root")).strip("_") or "root"
    return f"psg:{blob_sha256[:12]}:{clean_loc}"


@dataclass(frozen=True)
class PrimaryReceipt:
    """Cryptographically verifiable primary record reference with persistent passage ID & archive support."""

    source_id: str
    label: str
    url: str
    date: str
    date_type: str
    scope: str
    blob_sha256: str
    locator: str
    excerpt: str = ""
    passage_id: str = ""
    archive_url: str | None = None
    availability: str = EvidenceAvailability.VERIFIED.value
    version: str | None = None
    verified_against_source: bool = False

    def __post_init__(self) -> None:
        if not self.passage_id and self.blob_sha256:
            object.__setattr__(self, "passage_id", make_passage_id(self.blob_sha256, self.locator))

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.source_id.strip():
            errors.append("receipt missing source_id")
        if not self.label.strip():
            errors.append(f"receipt `{self.source_id}` missing label")
        if not HTTPS_URL_RE.fullmatch(self.url.strip()):
            errors.append(f"receipt `{self.source_id}` has invalid primary URL: {self.url!r}")
        if self.archive_url and not HTTPS_URL_RE.fullmatch(self.archive_url.strip()):
            errors.append(f"receipt `{self.source_id}` has invalid archive_url: {self.archive_url!r}")
        if self.date and self.date != "unknown" and not ISO_DATE_PREFIX_RE.match(self.date.strip()):
            errors.append(f"receipt `{self.source_id}` missing ISO date (YYYY-MM-DD): {self.date!r}")
        if not self.date_type.strip():
            errors.append(f"receipt `{self.source_id}` missing date_type")
        if not self.scope.strip():
            errors.append(f"receipt `{self.source_id}` missing explicit scope")
        if not self.locator.strip():
            errors.append(f"receipt `{self.source_id}` missing locator")
        if self.availability not in {a.value for a in EvidenceAvailability}:
            errors.append(f"receipt `{self.source_id}` has unknown availability status: {self.availability!r}")
        try:
            validate_sha256(self.blob_sha256, label=f"receipt[{self.source_id}].blob_sha256")
        except ValueError as exc:
            errors.append(str(exc))
        return errors

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Finding:
    """A structured investigation finding bounded by explicit evidence & claim-kind rules."""

    finding_id: str
    title: str
    summary: str
    level: EvidenceLevel
    receipts: list[PrimaryReceipt] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    alternative_explanations: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    editorial_approval: dict[str, str] | None = None
    claim_kind: ClaimKind = ClaimKind.RECORD
    confidence: ConfidenceTier = ConfidenceTier.EXPLORATORY
    confidence_reason: str = ""
    what_would_change: list[str] = field(default_factory=list)
    source_statuses: dict[str, str] = field(default_factory=dict)
    data_origin: str = DataOrigin.OFFICIAL_RECORD.value
    demonstration_only: bool = False
    fictional_warning: str | None = None

    def __post_init__(self) -> None:
        if self.data_origin not in ALLOWED_DATA_ORIGINS:
            self.data_origin = DataOrigin.OFFICIAL_RECORD.value
        if self.level is EvidenceLevel.DEMONSTRATION_ONLY or self.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value:
            self.demonstration_only = True
            self.data_origin = DataOrigin.FICTIONAL_EXAMPLE.value
        if self.demonstration_only and not self.fictional_warning:
            self.fictional_warning = FICTIONAL_WARNING

    @property
    def tier(self) -> str:
        if self.demonstration_only:
            return EvidenceLevel.DEMONSTRATION_ONLY.value
        return self.level.value

    @property
    def supported(self) -> bool:
        return (not self.demonstration_only) and self.level in (
            EvidenceLevel.SUPPORTED_FINDING,
            EvidenceLevel.PUBLISHED_FINDING,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "title": self.title,
            "summary": self.summary,
            "level": self.level.value,
            "tier": self.tier,
            "supported": self.supported,
            "demonstration_only": self.demonstration_only,
            "data_origin": self.data_origin,
            "fictional_warning": self.fictional_warning,
            "audience": "demonstration_only" if self.demonstration_only else self.level.audience,
            "claim_kind": self.claim_kind.value,
            "confidence": self.confidence.value,
            "confidence_reason": self.confidence_reason,
            "receipts": [r.to_dict() for r in self.receipts],
            "limitations": list(self.limitations),
            "alternative_explanations": list(self.alternative_explanations),
            "contradictions": list(self.contradictions),
            "unresolved_questions": list(self.unresolved_questions),
            "what_would_change": list(self.what_would_change),
            "source_statuses": dict(self.source_statuses),
            "metrics": _serialize_decimals(self.metrics),
            "editorial_approval": dict(self.editorial_approval) if self.editorial_approval else None,
        }


def _serialize_decimals(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _serialize_decimals(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize_decimals(v) for v in obj]
    return obj


def check_missing_is_never_zero(metrics: dict[str, Any]) -> list[str]:
    """Detect invalid silent coercion of missing numeric/monetary metrics to 0."""
    errors: list[str] = []
    for key, val in metrics.items():
        if isinstance(val, dict):
            if val.get("missing") is True and val.get("value") in (0, 0.0, "0", "0.00", "$0", "$0.00", Decimal("0"), Decimal("0.00")):
                errors.append(f"metric `{key}` marked missing=True must not coerce value to zero ({val.get('value')!r})")
    return errors


def check_nonaccusatory_wording(text: str) -> list[str]:
    """Reject unsourced accusatory labels (SUSPICIOUS / CRITICAL RISK / etc.) per Evidence Standard."""
    hits = FORBIDDEN_ACCUSATORY_RE.findall(text or "")
    if hits:
        return [f"Disallowed accusatory/risk-tier label detected: {sorted(set(hits))}"]
    return []
