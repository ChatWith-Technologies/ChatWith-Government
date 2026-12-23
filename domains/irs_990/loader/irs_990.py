"""Fail-closed IRS Form 990 organization-level filing loader (Schedule B PII excluded)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SOURCE = "irs_990"
EIN_RE = re.compile(r"^[0-9]{2}-[0-9]{7}$")
TAX_PERIOD_RE = re.compile(r"^[0-9]{6}$")
IRS_URL_RE = re.compile(r"^https://(www\.irs\.gov|apps\.irs\.gov)/\S+$")
ALLOWED_RETURN_TYPES = frozenset({"990", "990EZ", "990PF"})
FORBIDDEN_PII_FIELDS = frozenset({"schedule_b_donors", "contributor_name", "contributor_address", "ssn"})

KNOWN_GAPS = [
    "Schedule B individual donor names are non-public under IRC 6104 and strictly rejected by this loader",
    "Small nonprofits filing Form 990-N postcard returns do not report full revenue/expense schedules",
    "Missing financial schedules remain NULL (Not reported), never $0",
]


def _opt_money(val: Any) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    return round(float(val), 2)


def parse(payload: dict[str, Any], *, source_file: str = "irs_990.json") -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("format drift: expected top-level JSON object with `results` list")
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("format drift: missing `meta` object")
    source_url = str(meta.get("source_url") or "https://www.irs.gov/charities-non-profits/form-990-series-downloads").strip()
    if not IRS_URL_RE.fullmatch(source_url):
        raise ValueError(f"untrusted IRS source_url: {source_url!r}")

    results = payload["results"]
    if not results:
        raise ValueError("empty IRS Form 990 results list")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(results):
        if not isinstance(item, dict):
            raise ValueError(f"results[{idx}]: expected JSON object")
        bad_pii = sorted(set(item.keys()) & FORBIDDEN_PII_FIELDS)
        if bad_pii:
            raise ValueError(f"results[{idx}]: forbidden individual donor PII field(s) rejected: {bad_pii}")

        ein = str(item.get("ein") or "").strip()
        if not EIN_RE.fullmatch(ein):
            raise ValueError(f"results[{idx}]: invalid EIN {ein!r}")
        tax_period = str(item.get("tax_period") or "").strip()
        if not TAX_PERIOD_RE.fullmatch(tax_period):
            raise ValueError(f"results[{idx}]: invalid YYYYMM tax_period {tax_period!r}")
        filing_key = str(item.get("filing_key") or f"{ein}-{tax_period}").strip()
        if filing_key in seen:
            raise ValueError(f"results[{idx}]: duplicate filing_key {filing_key}")
        seen.add(filing_key)

        return_type = str(item.get("return_type") or "").strip()
        if return_type not in ALLOWED_RETURN_TYPES:
            raise ValueError(f"{filing_key}: unsupported return_type {return_type!r}")
        org_name = str(item.get("organization_name") or "").strip()
        subsection = str(item.get("subsection_code") or "").strip()
        if not org_name or not subsection:
            raise ValueError(f"{filing_key}: missing organization_name or subsection_code")

        rows.append(
            {
                "filing_key": filing_key,
                "ein": ein,
                "organization_name": org_name,
                "tax_period": tax_period,
                "return_type": return_type,
                "subsection_code": subsection,
                "state": (str(item.get("state") or "").strip() or None),
                "total_revenue_usd": _opt_money(item.get("total_revenue_usd")),
                "total_expenses_usd": _opt_money(item.get("total_expenses_usd")),
                "net_assets_usd": _opt_money(item.get("net_assets_usd")),
                "source_url": source_url,
                "locator": f"{source_file}#/results/{idx}",
            }
        )
    return rows


COLUMNS = (
    "filing_key",
    "ein",
    "organization_name",
    "tax_period",
    "return_type",
    "subsection_code",
    "state",
    "total_revenue_usd",
    "total_expenses_usd",
    "net_assets_usd",
    "source_url",
)


def load(ctx: Any, conn: Any, paths: list[Path], *, reviewed_withdrawals: dict[str, str] | None = None) -> dict[str, int]:
    """Load IRS Form 990 organization filings fail-closed through engine/runtime."""
    withdrawals = dict(reviewed_withdrawals or {})
    for key, note in withdrawals.items():
        if not isinstance(note, str) or not note.strip():
            raise ValueError(f"reviewed withdrawal for {key} requires non-empty evidence note")

    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = parse(payload, source_file=path.name)
        periods = sorted(f"{r['tax_period'][:4]}-{r['tax_period'][4:6]}-01" for r in rows)
        new_ids = {r["filing_key"] for r in rows}

        def write(path=path, rows=rows, new_ids=new_ids):
            doc = ctx.document(path, {"filings": len(rows)}, "irs-form-990-v1")
            observed = conn.execute(
                "SELECT retrieved_at FROM ingest.acquisition WHERE blob_sha256 = %s ORDER BY retrieved_at DESC LIMIT 1",
                (doc["blob_sha256"],),
            ).fetchone()[0]

            prev_ids = {row[0] for row in conn.execute("SELECT filing_key FROM irs.form_990_filing").fetchall()}
            dropped = sorted(rid for rid in (prev_ids - new_ids) if rid not in withdrawals)
            if dropped:
                raise ValueError(
                    f"irs_990: refusing snapshot replacement; {len(dropped)} previously recorded filing(s) "
                    f"vanished without reviewed withdrawal evidence (first: {dropped[:5]})"
                )

            conn.execute("DELETE FROM irs.form_990_filing")
            with conn.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO irs.form_990_filing ({', '.join(COLUMNS)}, observed_at, blob_sha256, derivation_id, locator) "
                    f"VALUES ({', '.join(['%s'] * (len(COLUMNS) + 4))})",
                    [
                        tuple(r[c] for c in COLUMNS) + (observed, doc["blob_sha256"], doc["derivation_id"], r["locator"])
                        for r in rows
                    ],
                )
            return {"filings_loaded": ctx.counts.get("filings_loaded", 0) + len(rows)}

        ctx.load_partition(
            f"{SOURCE}:form-990",
            [(r["filing_key"], r) for r in rows],
            write,
            scope="form-990",
            facet="nonprofits",
            known_gaps=KNOWN_GAPS,
            date_start=periods[0] if periods else None,
            date_end=periods[-1] if periods else None,
        )
    return dict(ctx.counts)
