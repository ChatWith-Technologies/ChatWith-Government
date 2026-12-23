"""Persistent Investigations & Automated Conclusion/Evidence Diff Tracking (Idea 6).

Allows an investigator to save an ongoing question, re-run it when new or amended
government records arrive, record corrections, and receive clear structured diffs
explaining *what changed and why it matters*.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from engine.runtime.runner import sha256_bytes, utc_now_iso
from evidence.replay import (
    SENSITIVE_PII_KEYS,
    _canonical_json,
    scrub_sensitive_number,
    scrub_sensitive_text,
    verify_replay_bundle,
)
from investigations.runner import InvestigationResult, InvestigationRunner

SCRUBBED_PERSONAL_FIELDS: frozenset[str] = SENSITIVE_PII_KEYS


def _normalize_field_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower().strip()).strip("_")


def scrub_personal_fields(payload: Any, *, _path: str = "$") -> tuple[Any, list[dict[str, Any]]]:
    """Recursively remove cardholder/personal PII keys and inline/numeric card/SSN/email tokens from shareable payloads.

    Returns `(shareable_copy, extracted_local_private_fields)` so local private fields
    can be stored separately from shareable exports without mutating the caller's object.
    """
    extracted: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        clean: dict[str, Any] = {}
        for k, v in payload.items():
            norm = _normalize_field_name(str(k))
            if norm in SCRUBBED_PERSONAL_FIELDS:
                extracted.append({"path": f"{_path}.{k}", "field": str(k), "value": copy.deepcopy(v)})
                continue
            sub_clean, sub_ext = scrub_personal_fields(v, _path=f"{_path}.{k}")
            clean[k] = sub_clean
            extracted.extend(sub_ext)
        return clean, extracted
    if isinstance(payload, (list, tuple)):
        clean_list: list[Any] = []
        for idx, item in enumerate(payload):
            sub_clean, sub_ext = scrub_personal_fields(item, _path=f"{_path}[{idx}]")
            clean_list.append(sub_clean)
            extracted.extend(sub_ext)
        return clean_list, extracted
    if isinstance(payload, str):
        hit_fields: set[str] = set()
        redacted = scrub_sensitive_text(payload, field_label=_path, scrubbed_fields=hit_fields)
        if redacted != payload:
            extracted.append({"path": _path, "field": "inline_sensitive_text", "value": payload})
        return redacted, extracted
    if not isinstance(payload, bool) and isinstance(payload, (int, float, Decimal)):
        field_key = _path.rsplit(".", 1)[-1].split("[", 1)[0]
        hit_fields = set()
        redacted_num, was_redacted = scrub_sensitive_number(
            payload, field_label=field_key, scrubbed_fields=hit_fields
        )
        if was_redacted:
            extracted.append({"path": _path, "field": "inline_sensitive_number", "value": copy.deepcopy(payload)})
            return redacted_num, extracted
        return (str(payload) if isinstance(payload, Decimal) else copy.deepcopy(payload)), extracted
    return copy.deepcopy(payload), extracted


def scrub_shareable_bundle(bundle: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Scrub personal/cardholder fields from a replay bundle and re-sign SHA-256 if changed."""
    body = {k: v for k, v in bundle.items() if k != "bundle_sha256"}
    clean_body, extracted = scrub_personal_fields(body)
    if not extracted:
        return copy.deepcopy(bundle), []
    new_sha = sha256_bytes(_canonical_json(clean_body))
    return {**clean_body, "bundle_sha256": new_sha}, extracted


@dataclass
class InvestigationDiff:
    investigation_id: str
    from_revision: int
    to_revision: int
    conclusion_changed: bool
    conclusion_invalidated: bool
    new_receipts: list[str] = field(default_factory=list)
    removed_receipts: list[str] = field(default_factory=list)
    amended_receipts: list[str] = field(default_factory=list)
    resolved_questions: list[str] = field(default_factory=list)
    new_unresolved_questions: list[str] = field(default_factory=list)
    new_contradictions: list[str] = field(default_factory=list)
    metric_changes: dict[str, dict[str, Any]] = field(default_factory=dict)
    notifications: list[str] = field(default_factory=list)
    recorded_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _index_receipts(bundle: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in bundle.get("findings", []):
        for r in f.get("receipts", []):
            out[str(r["source_id"])] = str(r["blob_sha256"])
    return out


def _collect_set(bundle: dict[str, Any], field_name: str) -> set[str]:
    vals: set[str] = set()
    for f in bundle.get("findings", []):
        for item in f.get(field_name, []):
            vals.add(str(item))
    return vals


def _flatten_metrics(bundle: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in bundle.get("findings", []):
        fid = str(f.get("finding_id") or "finding")
        for k, v in (f.get("metrics") or {}).items():
            out[f"{fid}.{k}"] = v
    return out


def added_receipts(previous, current):
    """Find unseen receipt IDs for replay bundles and private case watches."""
    return sorted(set(current) - set(previous))


def compute_bundle_diff(
    prev_bundle: dict[str, Any],
    next_bundle: dict[str, Any],
    *,
    from_revision: int,
    to_revision: int,
) -> InvestigationDiff:
    """Compare two replay bundles and explain what changed and why it matters."""
    inv_id = str(next_bundle.get("investigation_id") or prev_bundle.get("investigation_id") or "unknown")
    prev_rec = _index_receipts(prev_bundle)
    next_rec = _index_receipts(next_bundle)

    new_receipts = added_receipts(prev_rec, next_rec)
    removed_receipts = sorted(set(prev_rec) - set(next_rec))
    amended_receipts = sorted(k for k in (set(prev_rec) & set(next_rec)) if prev_rec[k] != next_rec[k])

    prev_q = _collect_set(prev_bundle, "unresolved_questions")
    next_q = _collect_set(next_bundle, "unresolved_questions")
    resolved_q = sorted(prev_q - next_q)
    new_q = sorted(next_q - prev_q)

    prev_c = _collect_set(prev_bundle, "contradictions")
    next_c = _collect_set(next_bundle, "contradictions")
    new_contradictions = sorted(next_c - prev_c)

    prev_m = _flatten_metrics(prev_bundle)
    next_m = _flatten_metrics(next_bundle)
    metric_changes: dict[str, dict[str, Any]] = {}
    for key in sorted(set(prev_m) | set(next_m)):
        if prev_m.get(key) != next_m.get(key):
            metric_changes[key] = {"before": prev_m.get(key), "after": next_m.get(key)}

    prev_summaries = [(f.get("finding_id"), f.get("level"), f.get("summary")) for f in prev_bundle.get("findings", [])]
    next_summaries = [(f.get("finding_id"), f.get("level"), f.get("summary")) for f in next_bundle.get("findings", [])]
    conclusion_changed = prev_summaries != next_summaries

    # Conclusion invalidated if a previously supported/published finding dropped to research_lead or disappeared
    prev_levels = {f.get("finding_id"): f.get("level") for f in prev_bundle.get("findings", [])}
    next_levels = {f.get("finding_id"): f.get("level") for f in next_bundle.get("findings", [])}
    rank = {"research_lead": 0, "supported_finding": 1, "published_finding": 2}
    conclusion_invalidated = any(
        rank.get(next_levels.get(fid, "research_lead"), 0) < rank.get(lvl, 0)
        for fid, lvl in prev_levels.items()
    )

    notifications: list[str] = []
    if amended_receipts:
        notifications.append(
            f"Amended filing(s) detected ({', '.join(amended_receipts)}): underlying SHA-256 receipt changed."
        )
    if new_receipts:
        notifications.append(f"New primary record(s) added ({', '.join(new_receipts)}).")
    if removed_receipts:
        notifications.append(f"Previously cited record(s) absent in updated snapshot ({', '.join(removed_receipts)}).")
    if resolved_q:
        notifications.append(f"{len(resolved_q)} previously unresolved question(s) answered by updated records.")
    if new_contradictions:
        notifications.append(f"{len(new_contradictions)} new conflicting record(s) surfaced; review conclusion scope.")
    if conclusion_invalidated:
        notifications.append("ALERT: Updated records or verification checks downgraded/invalidated an earlier conclusion.")
    elif conclusion_changed:
        notifications.append("Finding summary or metrics updated based on new evidence.")
    if not notifications:
        notifications.append("No substantive change detected since the previous verified snapshot.")

    return InvestigationDiff(
        investigation_id=inv_id,
        from_revision=from_revision,
        to_revision=to_revision,
        conclusion_changed=conclusion_changed,
        conclusion_invalidated=conclusion_invalidated,
        new_receipts=new_receipts,
        removed_receipts=removed_receipts,
        amended_receipts=amended_receipts,
        resolved_questions=resolved_q,
        new_unresolved_questions=new_q,
        new_contradictions=new_contradictions,
        metric_changes=metric_changes,
        notifications=notifications,
    )


class PersistentInvestigationStore:
    """File-backed store for saving, resuming, correcting, and re-running ongoing investigations."""

    def __init__(self, store_dir: Path) -> None:
        self.store_dir = store_dir.resolve()
        self.store_dir.mkdir(parents=True, exist_ok=True)

    def _inv_dir(self, investigation_id: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", investigation_id).strip("_") or "investigation"
        return self.store_dir / safe

    def save(self, result: InvestigationResult) -> dict[str, Any]:
        ok, errs = verify_replay_bundle(result.replay_bundle)
        if not ok:
            raise ValueError(f"Refusing to save invalid replay bundle: {'; '.join(errs)}")

        shareable_bundle, private_fields = scrub_shareable_bundle(result.replay_bundle)
        scrubbed_names = sorted({item["field"] for item in private_fields})

        inv_dir = self._inv_dir(result.investigation_id)
        inv_dir.mkdir(parents=True, exist_ok=True)
        meta_path = inv_dir / "state.json"

        if meta_path.exists():
            state = json.loads(meta_path.read_text(encoding="utf-8"))
            rev_num = int(state["latest_revision"]) + 1
            prev_bundle = json.loads((inv_dir / f"rev_{rev_num - 1:04d}.json").read_text(encoding="utf-8"))
            diff = compute_bundle_diff(
                prev_bundle,
                shareable_bundle,
                from_revision=rev_num - 1,
                to_revision=rev_num,
            ).to_dict()
        else:
            state = {
                "schema": "chatwith.persistent-investigation.v1",
                "investigation_id": result.investigation_id,
                "method_id": result.method_id,
                "question": result.question,
                "created_at": utc_now_iso(),
                "latest_revision": 0,
                "revisions": [],
                "corrections": [],
            }
            rev_num = 1
            diff = None

        bundle_path = inv_dir / f"rev_{rev_num:04d}.json"
        bundle_path.write_text(json.dumps(shareable_bundle, indent=2) + "\n", encoding="utf-8")

        if private_fields:
            priv_dir = inv_dir / "local_private"
            priv_dir.mkdir(parents=True, exist_ok=True)
            priv_path = priv_dir / f"rev_{rev_num:04d}.private.json"
            priv_payload = {
                "schema": "chatwith.local-private-fields.v1",
                "shareable": False,
                "local_private_only": True,
                "investigation_id": result.investigation_id,
                "revision": rev_num,
                "recorded_at": utc_now_iso(),
                "extracted_fields": private_fields,
            }
            priv_path.write_text(json.dumps(priv_payload, indent=2) + "\n", encoding="utf-8")

        state["latest_revision"] = rev_num
        state["updated_at"] = utc_now_iso()
        state["revisions"].append(
            {
                "revision": rev_num,
                "bundle_file": bundle_path.name,
                "bundle_sha256": shareable_bundle["bundle_sha256"],
                "scrubbed_personal_fields": scrubbed_names,
                "has_local_private_sidecar": bool(private_fields),
                "diff": diff,
                "saved_at": utc_now_iso(),
            }
        )
        meta_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        return {
            "revision": rev_num,
            "diff": diff,
            "state_path": str(meta_path),
            "bundle_sha256": shareable_bundle["bundle_sha256"],
            "scrubbed_personal_fields": scrubbed_names,
            "private_fields_separated": bool(private_fields),
        }

    def export_shareable(self, investigation_id: str, *, revision: int | None = None) -> dict[str, Any]:
        """Export a verified shareable replay bundle with all cardholder/personal fields scrubbed."""
        state = self.load_state(investigation_id)
        rev_num = int(revision if revision is not None else state["latest_revision"])
        bundle_path = self._inv_dir(investigation_id) / f"rev_{rev_num:04d}.json"
        if not bundle_path.is_file():
            raise FileNotFoundError(f"Revision {rev_num} not found for investigation {investigation_id}")
        raw_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        shareable, _ = scrub_shareable_bundle(raw_bundle)
        ok, errs = verify_replay_bundle(shareable)
        if not ok:
            raise ValueError(f"Exported shareable bundle failed verification: {'; '.join(errs)}")
        return shareable

    def load_local_private(self, investigation_id: str, *, revision: int | None = None) -> dict[str, Any] | None:
        """Load local-only private fields separated during save (never included in shareable exports)."""
        state = self.load_state(investigation_id)
        rev_num = int(revision if revision is not None else state["latest_revision"])
        priv_path = self._inv_dir(investigation_id) / "local_private" / f"rev_{rev_num:04d}.private.json"
        if not priv_path.is_file():
            return None
        return json.loads(priv_path.read_text(encoding="utf-8"))

    def load_state(self, investigation_id: str) -> dict[str, Any]:
        meta_path = self._inv_dir(investigation_id) / "state.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Saved investigation not found: {investigation_id}")
        return json.loads(meta_path.read_text(encoding="utf-8"))

    def record_correction(self, investigation_id: str, *, note: str, source_url: str, recorded_by: str) -> dict[str, Any]:
        state = self.load_state(investigation_id)
        entry = {
            "recorded_at": utc_now_iso(),
            "recorded_by": recorded_by,
            "source_url": source_url,
            "note": note,
        }
        state["corrections"].append(entry)
        state["updated_at"] = utc_now_iso()
        (self._inv_dir(investigation_id) / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        return entry

    def rerun_and_diff(
        self,
        investigation_id: str,
        updated_inputs: dict[str, Any],
        *,
        runner: InvestigationRunner | None = None,
    ) -> dict[str, Any]:
        state = self.load_state(investigation_id)
        r = runner or InvestigationRunner()
        res = r.run(
            state["method_id"],
            updated_inputs,
            investigation_id=investigation_id,
            question=state["question"],
        )
        saved = self.save(res)
        return {
            "investigation_id": investigation_id,
            "revision": saved["revision"],
            "diff": saved["diff"],
            "bundle_sha256": saved["bundle_sha256"],
        }
