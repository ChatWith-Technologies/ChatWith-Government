"""Fail-closed OSHA workplace safety inspection loader."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

SOURCE = "osha_inspections"
ACTIVITY_NR_RE = re.compile(r"^[0-9]{6,12}$")
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
OSHA_URL_RE = re.compile(r"^https://(www\.osha\.gov|enforcedata\.dol\.gov|apiprod\.dol\.gov)/\S+$")
ALLOWED_TYPES = frozenset({"Accident", "Complaint", "Referral", "Planned", "FollowUp", "Unprog Rel", "Program Related"})

KNOWN_GAPS = [
    "OSHA citations may be contested, modified, or vacated on appeal prior to close_case_date",
    "State-plan OSHA jurisdictions synchronize on separate reporting schedules",
    "Open cases or unretrieved violation counts remain NULL (Not reported), never 0",
]


def _parse_date(val: Any, field: str, *, required: bool) -> str | None:
    if val is None or str(val).strip() == "":
        if required:
            raise ValueError(f"missing required date field `{field}`")
        return None
    raw = str(val).strip()
    if not ISO_DATE_RE.fullmatch(raw):
        raise ValueError(f"invalid ISO date for `{field}`: {raw!r}")
    datetime.strptime(raw, "%Y-%m-%d")
    return raw


def parse(payload: dict[str, Any], *, source_file: str = "osha_inspections.json") -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("format drift: expected top-level JSON object with `results` list")
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("format drift: missing `meta` object")
    source_url = str(meta.get("source_url") or "https://enforcedata.dol.gov/views/data_catalogs.php").strip()
    if not OSHA_URL_RE.fullmatch(source_url):
        raise ValueError(f"untrusted OSHA source_url: {source_url!r}")

    results = payload["results"]
    if not results:
        raise ValueError("empty OSHA inspection results list")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(results):
        if not isinstance(item, dict):
            raise ValueError(f"results[{idx}]: expected JSON object")
        act = str(item.get("activity_nr") or "").strip()
        if not ACTIVITY_NR_RE.fullmatch(act):
            raise ValueError(f"results[{idx}]: invalid OSHA activity_nr {act!r}")
        if act in seen:
            raise ValueError(f"results[{idx}]: duplicate activity_nr {act}")
        seen.add(act)

        estab_name = str(item.get("estab_name") or "").strip()
        insp_type = str(item.get("insp_type") or "").strip()
        if not estab_name or insp_type not in ALLOWED_TYPES:
            raise ValueError(f"{act}: missing estab_name or unexpected insp_type {insp_type!r}")

        open_date = _parse_date(item.get("open_date"), "open_date", required=True)
        close_date = _parse_date(item.get("close_case_date"), "close_case_date", required=False)

        sv_raw = item.get("serious_violations")
        serious_violations = None if sv_raw is None or str(sv_raw).strip() == "" else int(sv_raw)
        if serious_violations is not None and serious_violations < 0:
            raise ValueError(f"{act}: negative serious_violations {serious_violations}")

        pen_raw = item.get("total_current_penalty_usd")
        penalty = None if pen_raw is None or str(pen_raw).strip() == "" else round(float(pen_raw), 2)
        if penalty is not None and penalty < 0:
            raise ValueError(f"{act}: negative penalty {penalty}")

        rows.append(
            {
                "activity_nr": act,
                "estab_name": estab_name,
                "site_city": (str(item.get("site_city") or "").strip() or None),
                "site_state": (str(item.get("site_state") or "").strip() or None),
                "naics_code": (str(item.get("naics_code") or "").strip() or None),
                "open_date": open_date,
                "close_case_date": close_date,
                "insp_type": insp_type,
                "serious_violations": serious_violations,
                "total_current_penalty_usd": penalty,
                "source_url": source_url,
                "locator": f"{source_file}#/results/{idx}",
            }
        )
    return rows


COLUMNS = (
    "activity_nr",
    "estab_name",
    "site_city",
    "site_state",
    "naics_code",
    "open_date",
    "close_case_date",
    "insp_type",
    "serious_violations",
    "total_current_penalty_usd",
    "source_url",
)


def load(ctx: Any, conn: Any, paths: list[Path], *, reviewed_withdrawals: dict[str, str] | None = None) -> dict[str, int]:
    """Load OSHA inspection snapshots fail-closed through engine/runtime."""
    withdrawals = dict(reviewed_withdrawals or {})
    for key, note in withdrawals.items():
        if not isinstance(note, str) or not note.strip():
            raise ValueError(f"reviewed withdrawal for {key} requires non-empty evidence note")

    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = parse(payload, source_file=path.name)
        dates = sorted(r["open_date"] for r in rows if r["open_date"])
        new_ids = {r["activity_nr"] for r in rows}

        def write(path=path, rows=rows, new_ids=new_ids):
            doc = ctx.document(path, {"inspections": len(rows)}, "osha-inspections-v1")
            observed = conn.execute(
                "SELECT retrieved_at FROM ingest.acquisition WHERE blob_sha256 = %s ORDER BY retrieved_at DESC LIMIT 1",
                (doc["blob_sha256"],),
            ).fetchone()[0]

            prev_ids = {row[0] for row in conn.execute("SELECT activity_nr FROM osha.workplace_inspection").fetchall()}
            dropped = sorted(rid for rid in (prev_ids - new_ids) if rid not in withdrawals)
            if dropped:
                raise ValueError(
                    f"osha_inspections: refusing snapshot replacement; {len(dropped)} previously recorded inspection(s) "
                    f"vanished without reviewed withdrawal evidence (first: {dropped[:5]})"
                )

            conn.execute("DELETE FROM osha.workplace_inspection")
            with conn.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO osha.workplace_inspection ({', '.join(COLUMNS)}, observed_at, blob_sha256, derivation_id, locator) "
                    f"VALUES ({', '.join(['%s'] * (len(COLUMNS) + 4))})",
                    [
                        tuple(r[c] for c in COLUMNS) + (observed, doc["blob_sha256"], doc["derivation_id"], r["locator"])
                        for r in rows
                    ],
                )
            return {"inspections_loaded": ctx.counts.get("inspections_loaded", 0) + len(rows)}

        ctx.load_partition(
            f"{SOURCE}:workplace-inspections",
            [(r["activity_nr"], r) for r in rows],
            write,
            scope="workplace-inspections",
            facet="safety",
            known_gaps=KNOWN_GAPS,
            date_start=dates[0] if dates else None,
            date_end=dates[-1] if dates else None,
        )
    return dict(ctx.counts)
