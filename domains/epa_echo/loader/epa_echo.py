"""Fail-closed EPA ECHO facility compliance loader.

Validates 12-digit EPA Registry IDs, ISO dates, allowed EPA URLs, preserves NULL
for unreported inspection counts or penalties (never coercing missing to 0), and
holds snapshot replacement if previously recorded facilities disappear without
reviewed withdrawal evidence.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

SOURCE = "epa_echo"
REGISTRY_ID_RE = re.compile(r"^[0-9]{12}$")
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
EPA_URL_RE = re.compile(r"^https://(echo\.epa\.gov|ofmpub\.epa\.gov)/\S+$")

KNOWN_GAPS = [
    "EPA ECHO records are informational and do not constitute formal legal compliance determinations",
    "absence from a bounded snapshot never implies zero inspections or zero penalties",
    "unreported counts or penalty totals remain NULL (Not reported) rather than 0",
]


def _parse_optional_date(val: Any, field: str) -> str | None:
    if val is None or str(val).strip() == "":
        return None
    raw = str(val).strip()
    if not ISO_DATE_RE.fullmatch(raw):
        raise ValueError(f"invalid ISO date for `{field}`: {raw!r}")
    datetime.strptime(raw, "%Y-%m-%d")
    return raw


def _parse_optional_int(val: Any, field: str) -> int | None:
    if val is None or str(val).strip() == "":
        return None
    parsed = int(val)
    if parsed < 0:
        raise ValueError(f"negative value not allowed for `{field}`: {parsed}")
    return parsed


def _parse_optional_money(val: Any, field: str) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    parsed = round(float(val), 2)
    if parsed < 0:
        raise ValueError(f"negative penalty not allowed for `{field}`: {parsed}")
    return parsed


def parse(payload: dict[str, Any], *, source_file: str = "epa_echo.json") -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("format drift: expected top-level JSON object with `results` list")
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("format drift: missing `meta` object")
    source_url = str(meta.get("source_url") or "https://echo.epa.gov/tools/web-services").strip()
    if not EPA_URL_RE.fullmatch(source_url):
        raise ValueError(f"untrusted EPA source_url: {source_url!r}")

    results = payload["results"]
    if not results:
        raise ValueError("empty EPA ECHO results list")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(results):
        if not isinstance(item, dict):
            raise ValueError(f"results[{idx}]: expected JSON object")
        reg_id = str(item.get("registry_id") or "").strip()
        if not REGISTRY_ID_RE.fullmatch(reg_id):
            raise ValueError(f"results[{idx}]: invalid 12-digit EPA registry_id {reg_id!r}")
        if reg_id in seen:
            raise ValueError(f"results[{idx}]: duplicate registry_id {reg_id}")
        seen.add(reg_id)

        facility_name = str(item.get("facility_name") or "").strip()
        programs = str(item.get("programs") or "").strip()
        compliance_status = str(item.get("compliance_status") or "").strip()
        if not facility_name or not programs or not compliance_status:
            raise ValueError(f"{reg_id}: missing required facility_name, programs, or compliance_status")

        rows.append(
            {
                "registry_id": reg_id,
                "facility_name": facility_name,
                "city": (str(item.get("city") or "").strip() or None),
                "state": (str(item.get("state") or "").strip() or None),
                "naics_code": (str(item.get("naics_code") or "").strip() or None),
                "programs": programs,
                "last_inspection_date": _parse_optional_date(item.get("last_inspection_date"), "last_inspection_date"),
                "formal_actions_5yr": _parse_optional_int(item.get("formal_actions_5yr"), "formal_actions_5yr"),
                "total_penalties_5yr_usd": _parse_optional_money(item.get("total_penalties_5yr_usd"), "total_penalties_5yr_usd"),
                "compliance_status": compliance_status,
                "source_url": source_url,
                "locator": f"{source_file}#/results/{idx}",
            }
        )
    return rows


COLUMNS = (
    "registry_id",
    "facility_name",
    "city",
    "state",
    "naics_code",
    "programs",
    "last_inspection_date",
    "formal_actions_5yr",
    "total_penalties_5yr_usd",
    "compliance_status",
    "source_url",
)


def load(ctx: Any, conn: Any, paths: list[Path], *, reviewed_withdrawals: dict[str, str] | None = None) -> dict[str, int]:
    """Load EPA ECHO snapshots fail-closed through engine/runtime."""
    withdrawals = dict(reviewed_withdrawals or {})
    for key, note in withdrawals.items():
        if not isinstance(note, str) or not note.strip():
            raise ValueError(f"reviewed withdrawal for {key} requires non-empty evidence note")

    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = parse(payload, source_file=path.name)
        dates = sorted(r["last_inspection_date"] for r in rows if r["last_inspection_date"])
        new_ids = {r["registry_id"] for r in rows}

        def write(path=path, rows=rows, new_ids=new_ids):
            doc = ctx.document(path, {"facilities": len(rows)}, "epa-echo-v1")
            observed = conn.execute(
                "SELECT retrieved_at FROM ingest.acquisition WHERE blob_sha256 = %s ORDER BY retrieved_at DESC LIMIT 1",
                (doc["blob_sha256"],),
            ).fetchone()[0]

            prev_ids = {row[0] for row in conn.execute("SELECT registry_id FROM epa.facility_compliance").fetchall()}
            dropped = sorted(rid for rid in (prev_ids - new_ids) if rid not in withdrawals)
            if dropped:
                raise ValueError(
                    f"epa_echo: refusing snapshot replacement; {len(dropped)} previously recorded facility(s) "
                    f"vanished without reviewed withdrawal evidence (first: {dropped[:5]})"
                )

            conn.execute("DELETE FROM epa.facility_compliance")
            with conn.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO epa.facility_compliance ({', '.join(COLUMNS)}, observed_at, blob_sha256, derivation_id, locator) "
                    f"VALUES ({', '.join(['%s'] * (len(COLUMNS) + 4))})",
                    [
                        tuple(r[c] for c in COLUMNS) + (observed, doc["blob_sha256"], doc["derivation_id"], r["locator"])
                        for r in rows
                    ],
                )
            return {"facilities_loaded": ctx.counts.get("facilities_loaded", 0) + len(rows)}

        ctx.load_partition(
            f"{SOURCE}:facility-compliance",
            [(r["registry_id"], r) for r in rows],
            write,
            scope="facility-compliance",
            facet="enforcement",
            known_gaps=KNOWN_GAPS,
            date_start=dates[0] if dates else None,
            date_end=dates[-1] if dates else None,
        )
    return dict(ctx.counts)
