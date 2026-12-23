"""Fail-closed openFDA Drug Enforcement recall loader (non-Congress reference domain).

Parses dated FDA enforcement bulletins JSON, validates classification & YYYYMMDD dates,
and refuses snapshot replacement if previously recorded recall numbers vanish without
explicit reviewed withdrawal evidence.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

SOURCE = "fda_recalls"
ALLOWED_CLASSES = frozenset({"Class I", "Class II", "Class III"})
YYYYMMDD_RE = re.compile(r"^[0-9]{8}$")
RECALL_ID_RE = re.compile(r"^[A-Z]-[0-9]{4}-[0-9]{4}$")
FDA_URL_RE = re.compile(r"^https://(api\.fda\.gov|www\.accessdata\.fda\.gov|open\.fda\.gov)/\S+$")

KNOWN_GAPS = [
    "openFDA enforcement reports reflect FDA weekly enforcement bulletins, not real-time pharmacy inventory",
    "absence from this snapshot never implies zero recalls or product safety",
    "do not rely on openFDA to make decisions regarding medical care",
]


def _parse_yyyymmdd(value: Any, field: str, *, required: bool) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise ValueError(f"missing required date field `{field}`")
        return None
    if not YYYYMMDD_RE.fullmatch(raw):
        raise ValueError(f"invalid YYYYMMDD date for `{field}`: {raw!r}")
    dt = datetime.strptime(raw, "%Y%m%d")
    return dt.strftime("%Y-%m-%d")


def parse(payload: dict[str, Any], *, source_file: str = "openfda_drug_enforcement.json") -> list[dict[str, Any]]:
    """Pure fail-closed parser: openFDA JSON dict -> validated recall rows."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("format drift: expected top-level JSON object with `results` list")
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("format drift: missing `meta` object")
    source_url = str(meta.get("source_url") or "https://api.fda.gov/drug/enforcement.json").strip()
    if not FDA_URL_RE.fullmatch(source_url):
        raise ValueError(f"untrusted FDA source_url: {source_url!r}")

    results = payload["results"]
    if not results:
        raise ValueError("empty openFDA enforcement results list")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(results):
        if not isinstance(item, dict):
            raise ValueError(f"results[{idx}]: expected JSON object")
        recall_number = str(item.get("recall_number") or "").strip()
        if not RECALL_ID_RE.fullmatch(recall_number):
            raise ValueError(f"results[{idx}]: invalid recall_number {recall_number!r}")
        if recall_number in seen:
            raise ValueError(f"results[{idx}]: duplicate recall_number {recall_number}")
        seen.add(recall_number)

        event_id = str(item.get("event_id") or "").strip()
        classification = str(item.get("classification") or "").strip()
        status = str(item.get("status") or "").strip()
        recalling_firm = str(item.get("recalling_firm") or "").strip()
        product_description = str(item.get("product_description") or "").strip()
        reason_for_recall = str(item.get("reason_for_recall") or "").strip()

        if classification not in ALLOWED_CLASSES:
            raise ValueError(f"{recall_number}: unexpected classification {classification!r}")
        if not event_id or not status or not recalling_firm or not product_description or not reason_for_recall:
            raise ValueError(f"{recall_number}: missing required enforcement fields")

        report_date = _parse_yyyymmdd(item.get("report_date"), "report_date", required=True)
        init_date = _parse_yyyymmdd(item.get("recall_initiation_date"), "recall_initiation_date", required=False)

        rows.append(
            {
                "recall_number": recall_number,
                "event_id": event_id,
                "classification": classification,
                "status": status,
                "report_date": report_date,
                "recall_initiation_date": init_date,
                "recalling_firm": recalling_firm,
                "state": (str(item.get("state") or "").strip() or None),
                "country": (str(item.get("country") or "").strip() or None),
                "voluntary_mandated": (str(item.get("voluntary_mandated") or "").strip() or None),
                "product_description": product_description,
                "reason_for_recall": reason_for_recall,
                "distribution_pattern": (str(item.get("distribution_pattern") or "").strip() or None),
                "source_url": source_url,
                "locator": f"{source_file}#/results/{idx}",
            }
        )
    return rows


COLUMNS = (
    "recall_number",
    "event_id",
    "classification",
    "status",
    "report_date",
    "recall_initiation_date",
    "recalling_firm",
    "state",
    "country",
    "voluntary_mandated",
    "product_description",
    "reason_for_recall",
    "distribution_pattern",
    "source_url",
)


def load(ctx: Any, conn: Any, paths: list[Path], *, reviewed_withdrawals: dict[str, str] | None = None) -> dict[str, int]:
    """Load openFDA drug recall JSON snapshots fail-closed through engine/runtime."""
    withdrawals = dict(reviewed_withdrawals or {})
    for key, note in withdrawals.items():
        if not isinstance(note, str) or not note.strip():
            raise ValueError(f"reviewed withdrawal for {key} requires non-empty evidence note")

    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = parse(payload, source_file=path.name)
        dates = sorted(r["report_date"] for r in rows if r["report_date"])
        new_ids = {r["recall_number"] for r in rows}

        def write(path=path, rows=rows, new_ids=new_ids):
            doc = ctx.document(path, {"recalls": len(rows)}, "openfda-drug-enforcement-v1")
            observed = conn.execute(
                "SELECT retrieved_at FROM ingest.acquisition WHERE blob_sha256 = %s ORDER BY retrieved_at DESC LIMIT 1",
                (doc["blob_sha256"],),
            ).fetchone()[0]

            prev_ids = {row[0] for row in conn.execute("SELECT recall_number FROM fda.drug_recall").fetchall()}
            dropped = sorted(rid for rid in (prev_ids - new_ids) if rid not in withdrawals)
            if dropped:
                raise ValueError(
                    f"fda_recalls: refusing snapshot replacement; {len(dropped)} previously recorded recall(s) "
                    f"vanished without reviewed withdrawal evidence (first: {dropped[:5]})"
                )

            conn.execute("DELETE FROM fda.drug_recall")
            with conn.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO fda.drug_recall ({', '.join(COLUMNS)}, observed_at, blob_sha256, derivation_id, locator) "
                    f"VALUES ({', '.join(['%s'] * (len(COLUMNS) + 4))})",
                    [
                        tuple(r[c] for c in COLUMNS) + (observed, doc["blob_sha256"], doc["derivation_id"], r["locator"])
                        for r in rows
                    ],
                )
            return {"recalls_loaded": ctx.counts.get("recalls_loaded", 0) + len(rows)}

        ctx.load_partition(
            f"{SOURCE}:drug-enforcement",
            [(r["recall_number"], r) for r in rows],
            write,
            scope="drug-enforcement",
            facet="recalls",
            known_gaps=KNOWN_GAPS,
            date_start=dates[0] if dates else None,
            date_end=dates[-1] if dates else None,
        )
    return dict(ctx.counts)
