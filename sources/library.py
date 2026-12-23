"""Searchable Government Data Library with full source profiles, join discovery, and rights validation."""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / "catalog" / "sources.json"
HTTPS_URL_RE = re.compile(r"^https://\S+$")
ALLOWED_STATUSES = frozenset({"collected", "cataloged_gap", "claimed", "proposed"})
ALLOWED_JURISDICTIONS = frozenset({"federal", "state", "local", "external_investigative"})


@dataclass
class SourceEntry:
    source_id: str
    name: str
    agency: str
    jurisdiction: str
    authority_tier: str
    status: str
    domain_pack: str | None
    official_url: str
    terms_url: str
    copyright_status: str
    redistribution_allowed: bool
    contains_individual_pii: bool
    refresh_cadence: str
    available_years: str
    fields: list[str] = field(default_factory=list)
    join_keys: list[str] = field(default_factory=list)
    connects_to: list[str] = field(default_factory=list)
    known_limitations: list[str] = field(default_factory=list)
    required_to_add: list[str] = field(default_factory=list)
    claimed_by: str | None = None
    # Expanded source profile fields
    missing_periods: list[str] = field(default_factory=list)
    access_method: str = ""
    stable_ids: list[str] = field(default_factory=list)
    field_meanings: dict[str, str] = field(default_factory=dict)
    safe_joins: list[str] = field(default_factory=list)
    prohibited_joins: list[str] = field(default_factory=list)
    quality_notes: str = ""
    attribution: str = ""
    permission_by_use: dict[str, str] = field(default_factory=dict)
    unlocked_questions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def validate(self, repo_root: Path | None = None) -> list[str]:
        errs: list[str] = []
        if not self.source_id.strip():
            errs.append("source entry missing source_id")
        if self.status not in ALLOWED_STATUSES:
            errs.append(f"{self.source_id}: invalid status {self.status!r}")
        if self.jurisdiction not in ALLOWED_JURISDICTIONS:
            errs.append(f"{self.source_id}: invalid jurisdiction {self.jurisdiction!r}")
        if not HTTPS_URL_RE.fullmatch(self.official_url.strip()):
            errs.append(f"{self.source_id}: invalid official_url {self.official_url!r}")
        if not HTTPS_URL_RE.fullmatch(self.terms_url.strip()):
            errs.append(f"{self.source_id}: invalid terms_url {self.terms_url!r}")
        if "UNVERIFIED_REQUIRED" in json.dumps(self.to_dict()):
            errs.append(f"{self.source_id}: contains UNVERIFIED_REQUIRED placeholder")
        if not self.known_limitations:
            errs.append(f"{self.source_id}: must document at least one known limitation")
        if self.jurisdiction == "external_investigative" and self.authority_tier == "primary_government":
            errs.append(f"{self.source_id}: external investigative source cannot be labeled primary_government")
        if self.status == "collected" and self.domain_pack and repo_root is not None:
            if not (repo_root / self.domain_pack / "domain.yaml").is_file():
                errs.append(f"{self.source_id}: collected domain_pack missing domain.yaml at {self.domain_pack}")
        return errs


class SourceLibrary:
    """In-memory and JSON-backed Government Data Library."""

    def __init__(self, entries: list[SourceEntry]) -> None:
        self._entries: dict[str, SourceEntry] = {e.source_id: e for e in entries}

    @classmethod
    def load_default(cls, path: Path = DEFAULT_CATALOG_PATH) -> "SourceLibrary":
        payload = json.loads(path.read_text(encoding="utf-8"))
        entries = [SourceEntry(**item) for item in payload.get("sources", [])]
        return cls(entries)

    def all(self) -> list[SourceEntry]:
        return list(self._entries.values())

    def get(self, source_id: str) -> SourceEntry | None:
        return self._entries.get(source_id)

    def add(self, entry: SourceEntry) -> None:
        self._entries[entry.source_id] = entry

    def search(
        self,
        query: str = "",
        *,
        status: str | None = None,
        jurisdiction: str | None = None,
        join_key: str | None = None,
    ) -> list[SourceEntry]:
        q = query.strip().lower()
        results: list[SourceEntry] = []
        for entry in self._entries.values():
            if status and entry.status != status:
                continue
            if jurisdiction and entry.jurisdiction != jurisdiction:
                continue
            if join_key and join_key not in entry.join_keys:
                continue
            if q:
                hay = " ".join(
                    [
                        entry.source_id,
                        entry.name,
                        entry.agency,
                        entry.jurisdiction,
                        entry.access_method,
                        " ".join(entry.fields),
                        " ".join(entry.join_keys),
                        " ".join(entry.unlocked_questions),
                        " ".join(entry.known_limitations),
                    ]
                ).lower()
                if not all(tok in hay for tok in q.split()):
                    continue
            results.append(entry)
        results.sort(key=lambda e: (e.status != "collected", e.source_id))
        return results

    def suggest_next_searches(self, source_id: str) -> list[dict[str, Any]]:
        """Suggest next connected datasets & questions unlocked from a given source."""
        suggestions: list[dict[str, Any]] = []
        for other, shared in self.connected_sources(source_id)[:6]:
            suggestions.append(
                {
                    "target_source_id": other.source_id,
                    "target_name": other.name,
                    "shared_join_keys": shared,
                    "status": other.status,
                    "unlocked_questions": list(other.unlocked_questions[:2]),
                }
            )
        return suggestions

    def claim_gap(self, source_id: str, contributor: str) -> SourceEntry:
        entry = self._entries.get(source_id)
        if entry is None:
            raise KeyError(f"Unknown source_id: {source_id}")
        if entry.status == "collected":
            raise ValueError(f"Source `{source_id}` is already collected ({entry.domain_pack})")
        if not contributor.strip():
            raise ValueError("contributor identifier must be non-empty")
        entry.status = "claimed"
        entry.claimed_by = contributor.strip()
        return entry

    def connected_sources(self, source_id: str) -> list[tuple[SourceEntry, list[str]]]:
        src = self._entries.get(source_id)
        if src is None:
            return []
        out: list[tuple[SourceEntry, list[str]]] = []
        for other_id, other in self._entries.items():
            if other_id == source_id:
                continue
            shared = sorted(set(src.join_keys) & set(other.join_keys))
            if other_id in src.connects_to or source_id in other.connects_to or shared:
                out.append((other, shared))
        out.sort(key=lambda pair: (pair[0].status != "collected", -len(pair[1]), pair[0].source_id))
        return out

    def find_join_path(self, start_id: str, end_id: str) -> list[str] | None:
        if start_id not in self._entries or end_id not in self._entries:
            return None
        if start_id == end_id:
            return [start_id]
        queue: deque[list[str]] = deque([[start_id]])
        visited = {start_id}
        while queue:
            path = queue.popleft()
            curr = path[-1]
            for neighbor, _ in self.connected_sources(curr):
                nid = neighbor.source_id
                if nid == end_id:
                    return path + [nid]
                if nid not in visited:
                    visited.add(nid)
                    queue.append(path + [nid])
        return None

    def coverage_summary(self) -> dict[str, Any]:
        entries = self.all()
        return {
            "total_cataloged": len(entries),
            "collected": sum(1 for e in entries if e.status == "collected"),
            "cataloged_gap": sum(1 for e in entries if e.status == "cataloged_gap"),
            "claimed": sum(1 for e in entries if e.status == "claimed"),
            "external_investigative": sum(1 for e in entries if e.jurisdiction == "external_investigative"),
        }

    def validate_all(self, repo_root: Path | None = None) -> list[str]:
        errors: list[str] = []
        for entry in self.all():
            errors.extend(entry.validate(repo_root=repo_root))
            for target_id in entry.connects_to:
                if target_id not in self._entries:
                    errors.append(f"{entry.source_id}: connects_to references unknown source `{target_id}`")
        return errors
