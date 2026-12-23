"""Cestus-inspired immutable Event Ledger & Public Records Request (FOIA/PRR) Tracker.

Combines:
  - Cestus event history: preserves before/after document versions, text diffs, retractions,
    unavailable/withheld/unreadable states, and passage re-index verification (`muck`).
  - Muckwire archive references: lawful public archive links (e.g. Wayback) without ever
    submitting private URLs to external archive services.
  - Foundry file integrity checks: SHA-256 verification of locally retained snapshots.
  - Full Public Records Request lifecycle: missing answer -> request draft (user controls
    sending; never auto-marked sent!) -> submitted (explicit user action) -> response intake
    -> redactions -> appeal status -> statutory deadline tracking ONLY from cited rules ->
    updated finding linkage.
"""

from __future__ import annotations

import difflib
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from engine.runtime.runner import sha256_bytes, utc_now_iso
from evidence.models import EvidenceAvailability, make_passage_id


@dataclass
class DocumentVersion:
    doc_id: str
    version_num: int
    source_url: str
    content_sha256: str
    content_text: str
    observed_at: str
    availability: str = EvidenceAvailability.VERIFIED.value
    archive_url: str | None = None
    retracted: bool = False
    retraction_note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["content_preview"] = self.content_text[:240]
        return d


class EvidenceEventLedger:
    """Append-only event history preserving document versions, diffs, and passage resolution."""

    def __init__(self) -> None:
        self._versions: dict[str, list[DocumentVersion]] = {}
        self._events: list[dict[str, Any]] = []

    def record_version(
        self,
        *,
        doc_id: str,
        source_url: str,
        content_text: str,
        availability: EvidenceAvailability = EvidenceAvailability.VERIFIED,
        archive_url: str | None = None,
        is_private: bool = False,
        observed_at: str | None = None,
    ) -> DocumentVersion:
        if is_private and archive_url:
            raise ValueError("Privacy violation: never attach external archive URLs to private documents")
        hist = self._versions.setdefault(doc_id, [])
        sha = sha256_bytes(content_text.encode("utf-8"))
        ver = DocumentVersion(
            doc_id=doc_id,
            version_num=len(hist) + 1,
            source_url=source_url,
            content_sha256=sha,
            content_text=content_text,
            observed_at=observed_at or utc_now_iso(),
            availability=availability.value,
            archive_url=archive_url,
        )
        hist.append(ver)
        self._events.append(
            {
                "event_type": "version_recorded",
                "doc_id": doc_id,
                "version_num": ver.version_num,
                "content_sha256": sha,
                "availability": ver.availability,
                "recorded_at": ver.observed_at,
            }
        )
        return ver

    def record_retraction(self, *, doc_id: str, note: str, observed_at: str | None = None) -> None:
        hist = self._versions.get(doc_id)
        if not hist:
            raise KeyError(f"Unknown doc_id: {doc_id}")
        latest = hist[-1]
        latest.retracted = True
        latest.retraction_note = note
        self._events.append(
            {
                "event_type": "retraction_recorded",
                "doc_id": doc_id,
                "version_num": latest.version_num,
                "note": note,
                "recorded_at": observed_at or utc_now_iso(),
            }
        )

    def versions(self, doc_id: str) -> list[DocumentVersion]:
        return list(self._versions.get(doc_id, []))

    def diff_versions(self, doc_id: str, from_ver: int, to_ver: int) -> dict[str, Any]:
        hist = self._versions.get(doc_id, [])
        v1 = next((v for v in hist if v.version_num == from_ver), None)
        v2 = next((v for v in hist if v.version_num == to_ver), None)
        if not v1 or not v2:
            raise KeyError(f"Version {from_ver} or {to_ver} not found for {doc_id}")
        diff_lines = list(
            difflib.unified_diff(
                v1.content_text.splitlines(),
                v2.content_text.splitlines(),
                fromfile=f"{doc_id}@v{from_ver}",
                tofile=f"{doc_id}@v{to_ver}",
                lineterm="",
            )
        )
        return {
            "doc_id": doc_id,
            "from_version": from_ver,
            "to_version": to_ver,
            "changed": v1.content_sha256 != v2.content_sha256,
            "from_sha256": v1.content_sha256,
            "to_sha256": v2.content_sha256,
            "unified_diff": "\n".join(diff_lines),
        }

    def verify_passage(self, *, doc_id: str, locator: str, quote: str) -> dict[str, Any]:
        """Verify whether a cited passage still resolves in the latest indexed version."""
        hist = self._versions.get(doc_id, [])
        if not hist:
            return {
                "resolved": False,
                "status": EvidenceAvailability.UNAVAILABLE.value,
                "detail": f"Document `{doc_id}` not present in local ledger.",
            }
        latest = hist[-1]
        pid = make_passage_id(latest.content_sha256, locator)
        if latest.retracted:
            return {
                "resolved": False,
                "passage_id": pid,
                "status": EvidenceAvailability.STALE.value,
                "detail": f"Document retracted: {latest.retraction_note}",
            }
        if quote in latest.content_text:
            return {
                "resolved": True,
                "passage_id": pid,
                "version_num": latest.version_num,
                "status": EvidenceAvailability.VERIFIED.value,
                "detail": "Exact passage resolved in latest version.",
            }
        # Check if it existed in an older version
        prior_match = [v.version_num for v in hist[:-1] if quote in v.content_text]
        return {
            "resolved": False,
            "passage_id": pid,
            "version_num": latest.version_num,
            "prior_versions_matching": prior_match,
            "status": EvidenceAvailability.STALE.value if prior_match else EvidenceAvailability.CONTRADICTORY.value,
            "detail": (
                f"Passage matched prior version(s) {prior_match} but changed in v{latest.version_num}."
                if prior_match
                else "Cited quote does not resolve in any recorded version."
            ),
        }

    def events(self) -> list[dict[str, Any]]:
        return list(self._events)


@dataclass
class StatutoryDeadlineRule:
    """Explicitly sourced statutory response deadline rule (never guessed)."""

    jurisdiction: str
    statute_citation: str
    source_url: str
    business_days: int


KNOWN_SOURCED_RULES: dict[str, StatutoryDeadlineRule] = {
    "us_federal_foia": StatutoryDeadlineRule(
        jurisdiction="US Federal (FOIA)",
        statute_citation="5 U.S.C. 552(a)(6)(A)(i)",
        source_url="https://www.law.cornell.edu/uscode/text/5/552",
        business_days=20,
    ),
    "pa_rtkl": StatutoryDeadlineRule(
        jurisdiction="Pennsylvania (Right-to-Know Law)",
        statute_citation="65 P.S. 67.901",
        source_url="https://www.openrecords.pa.gov/RTKL/CitizensGuide.cfm",
        business_days=5,
    ),
    "ma_public_records": StatutoryDeadlineRule(
        jurisdiction="Massachusetts (Public Records Law)",
        statute_citation="M.G.L. c. 66, s. 10(a)",
        source_url="https://www.sec.state.ma.us/divisions/public-records/public-records.htm",
        business_days=10,
    ),
}


def _add_business_days(start_iso: str, days: int) -> str:
    cur = date.fromisoformat(start_iso[:10])
    added = 0
    while added < days:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            added += 1
    return cur.isoformat()


@dataclass
class RecordsRequestRecord:
    request_id: str
    investigation_id: str
    missing_question: str
    agency_name: str
    jurisdiction_rule_key: str | None
    draft_text: str
    status: str = "draft"  # draft | sent_by_user | acknowledged | partial_response | withheld | fulfilled | appealed
    sent_date: str | None = None
    statutory_due_date: str | None = None
    statutory_citation: str | None = None
    statutory_source_url: str | None = None
    responses: list[dict[str, Any]] = field(default_factory=list)
    redactions: list[dict[str, str]] = field(default_factory=list)
    appeal_status: str | None = None
    linked_finding_ids: list[str] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RecordsRequestTracker:
    """Tracks a missing answer from draft -> user-controlled send -> response/redactions/appeal -> updated finding."""

    def __init__(self) -> None:
        self._requests: dict[str, RecordsRequestRecord] = {}

    def create_draft(
        self,
        *,
        request_id: str,
        investigation_id: str,
        missing_question: str,
        agency_name: str,
        requested_records: list[str],
        jurisdiction_rule_key: str | None = None,
    ) -> RecordsRequestRecord:
        rule = KNOWN_SOURCED_RULES.get(jurisdiction_rule_key) if jurisdiction_rule_key else None
        items = "\n".join(f"  {i + 1}. {item}" for i, item in enumerate(requested_records))
        citation_line = (
            f"Pursuant to {rule.statute_citation} ({rule.jurisdiction}), "
            if rule
            else "Pursuant to applicable public records law, "
        )
        draft = (
            f"DRAFT PUBLIC RECORDS REQUEST (NOT SENT — USER CONTROLS SENDING)\n"
            f"To: Public Records Officer, {agency_name}\n"
            f"Investigation Question: {missing_question}\n\n"
            f"{citation_line}I request electronic copies of:\n{items}\n\n"
            "Please provide machine-readable formats where maintained electronically and cite specific "
            "statutory exemptions for any redacted or withheld portion.\n"
        )
        rec = RecordsRequestRecord(
            request_id=request_id,
            investigation_id=investigation_id,
            missing_question=missing_question,
            agency_name=agency_name,
            jurisdiction_rule_key=jurisdiction_rule_key if rule else None,
            draft_text=draft,
            status="draft",
            statutory_citation=rule.statute_citation if rule else None,
            statutory_source_url=rule.source_url if rule else None,
            history=[{"action": "draft_created", "at": utc_now_iso(), "note": "Draft ready; not sent."}],
        )
        self._requests[request_id] = rec
        return rec

    def mark_sent_by_user(self, request_id: str, *, sent_date: str, tracking_ref: str = "") -> RecordsRequestRecord:
        """Explicit user action confirming they sent the request; computes deadline ONLY if a sourced rule applies."""
        rec = self._requests[request_id]
        rec.status = "sent_by_user"
        rec.sent_date = sent_date
        if rec.jurisdiction_rule_key and rec.jurisdiction_rule_key in KNOWN_SOURCED_RULES:
            rule = KNOWN_SOURCED_RULES[rec.jurisdiction_rule_key]
            rec.statutory_due_date = _add_business_days(sent_date, rule.business_days)
        rec.history.append(
            {
                "action": "sent_by_user",
                "sent_date": sent_date,
                "tracking_ref": tracking_ref,
                "statutory_due_date": rec.statutory_due_date,
                "at": utc_now_iso(),
            }
        )
        return rec

    def record_response(
        self,
        request_id: str,
        *,
        received_date: str,
        outcome: str,  # partial_response | withheld | fulfilled | unreadable
        summary: str,
        response_sha256: str | None = None,
        redactions: list[dict[str, str]] | None = None,
        linked_finding_id: str | None = None,
    ) -> RecordsRequestRecord:
        rec = self._requests[request_id]
        rec.status = outcome
        rec.responses.append(
            {
                "received_date": received_date,
                "outcome": outcome,
                "summary": summary,
                "response_sha256": response_sha256,
            }
        )
        if redactions:
            rec.redactions.extend(redactions)
        if linked_finding_id and linked_finding_id not in rec.linked_finding_ids:
            rec.linked_finding_ids.append(linked_finding_id)
        rec.history.append({"action": "response_recorded", "outcome": outcome, "received_date": received_date, "at": utc_now_iso()})
        return rec

    def record_appeal(self, request_id: str, *, filed_date: str, status: str, note: str) -> RecordsRequestRecord:
        rec = self._requests[request_id]
        rec.status = "appealed"
        rec.appeal_status = status
        rec.history.append({"action": "appeal_updated", "filed_date": filed_date, "status": status, "note": note, "at": utc_now_iso()})
        return rec

    def get(self, request_id: str) -> RecordsRequestRecord:
        return self._requests[request_id]

    def list_all(self) -> list[RecordsRequestRecord]:
        return list(self._requests.values())
