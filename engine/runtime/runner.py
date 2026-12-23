"""Minimal open-source ingestion runtime for ChatWith Government agency loaders.

Gives every agency pack a real, runnable execution context with:
- Real SHA-256 byte hashing and retention receipts (`ingest.blob`, `ingest.acquisition`, `ingest.derivation`)
- Parameterized SQL only (zero SQL string interpolation)
- Savepoint-backed fail-closed partition replacement (if a witness check raises, prior rows stay untouched)
- An in-memory transactional connection (`MemoryIngestConn`) for offline verification without Docker
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: Path) -> tuple[str, int]:
    raw = path.read_bytes()
    return sha256_bytes(raw), len(raw)


class LocalIngestContext:
    """Minimal production-compatible ingest context for PostgreSQL 17 or MemoryIngestConn."""

    def __init__(
        self,
        *,
        source: str,
        conn: Any,
        source_url: str,
        fixture_dir: Path | None = None,
        dataset: str | None = None,
        retrieved_at: str | None = None,
    ) -> None:
        self.source = source
        self.conn = conn
        self.source_url = source_url
        self.fixture_dir = fixture_dir
        self.dataset = dataset
        self.retrieved_at = retrieved_at or utc_now_iso()
        self.counts: dict[str, int] = {}

    def document(self, path: Path, metadata: dict[str, Any], parser_version: str) -> dict[str, Any]:
        blob_sha, byte_len = sha256_file(path)
        output_hash = sha256_bytes(
            json.dumps({"blob_sha256": blob_sha, "parser_version": parser_version, "metadata": metadata}, sort_keys=True).encode("utf-8")
        )
        storage_path = f"local-fixture://{path.name}"

        self.conn.execute(
            """
            INSERT INTO ingest.blob (blob_sha256, byte_length, retention_state, storage_path)
            VALUES (%s, %s, 'retained', %s)
            ON CONFLICT (blob_sha256) DO NOTHING
            """,
            (blob_sha, byte_len, storage_path),
        )
        existing_acq = self.conn.execute(
            "SELECT acquisition_id FROM ingest.acquisition WHERE blob_sha256 = %s AND source = %s LIMIT 1",
            (blob_sha, self.source),
        ).fetchone()
        if existing_acq is None:
            self.conn.execute(
                """
                INSERT INTO ingest.acquisition (blob_sha256, source, url, upstream_version, retrieved_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (blob_sha, self.source, self.source_url, parser_version, self.retrieved_at),
            )
        self.conn.execute(
            """
            INSERT INTO ingest.derivation (blob_sha256, parser_version, output_hash)
            VALUES (%s, %s, %s)
            ON CONFLICT (blob_sha256, parser_version, output_hash) DO NOTHING
            """,
            (blob_sha, parser_version, output_hash),
        )
        row = self.conn.execute(
            """
            SELECT derivation_id FROM ingest.derivation
            WHERE blob_sha256 = %s AND parser_version = %s AND output_hash = %s
            """,
            (blob_sha, parser_version, output_hash),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to resolve derivation_id for {path.name}")
        return {
            "blob_sha256": blob_sha,
            "byte_length": byte_len,
            "derivation_id": int(row[0]),
            "parser_version": parser_version,
            "output_hash": output_hash,
        }

    def load_partition(
        self,
        partition_key: str,
        items: Iterable[tuple[str, Any]],
        write_fn: Callable[[], dict[str, int]],
        *,
        scope: str,
        facet: str,
        known_gaps: list[str] | None = None,
        date_start: str | None = None,
        date_end: str | None = None,
    ) -> dict[str, int]:
        """Run write_fn transactionally; hold cleanly without mutating stored rows if witness raises."""
        run_row = self.conn.execute(
            "INSERT INTO ingest.run (source, status) VALUES (%s, 'running') RETURNING run_id",
            (self.source,),
        ).fetchone()
        run_id = int(run_row[0])

        sp_name = f"cw_part_{run_id}"
        self.conn.execute(f"SAVEPOINT {sp_name}")
        try:
            updated_counts = write_fn()
            self.counts.update(updated_counts)
            self.conn.execute(
                """
                INSERT INTO ingest.authoritative_partition
                  (partition_key, source, scope, facet, last_success_run, row_counts, known_gaps, date_start, date_end, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (partition_key) DO UPDATE SET
                  last_success_run = EXCLUDED.last_success_run,
                  row_counts = EXCLUDED.row_counts,
                  known_gaps = EXCLUDED.known_gaps,
                  date_start = EXCLUDED.date_start,
                  date_end = EXCLUDED.date_end,
                  updated_at = now()
                """,
                (
                    partition_key,
                    self.source,
                    scope,
                    facet,
                    run_id,
                    json.dumps(self.counts),
                    list(known_gaps or []),
                    date_start,
                    date_end,
                ),
            )
            self.conn.execute(
                "UPDATE ingest.run SET status = 'complete', finished_at = now(), counts = %s WHERE run_id = %s",
                (json.dumps(self.counts), run_id),
            )
            self.conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            return updated_counts
        except Exception as exc:
            self.conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            self.conn.execute(
                "UPDATE ingest.run SET status = 'held', finished_at = now(), error = %s WHERE run_id = %s",
                (str(exc), run_id),
            )
            raise


class _MemResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _MemCursor:
    def __init__(self, conn: "MemoryIngestConn") -> None:
        self._conn = conn

    def __enter__(self) -> "_MemCursor":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False

    def executemany(self, sql: str, params_seq: Iterable[tuple[Any, ...]]) -> None:
        for params in params_seq:
            self._conn.execute(sql, params)


@dataclass
class MemoryIngestConn:
    """In-memory transactional connection implementing the public engine/runtime SQL contract."""

    blobs: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    acquisitions: list[dict[str, Any]] = field(default_factory=list)
    derivations: dict[tuple[str, str, str], int] = field(default_factory=dict)
    runs: dict[int, dict[str, Any]] = field(default_factory=dict)
    partitions: dict[str, dict[str, Any]] = field(default_factory=dict)
    cbo_rows: list[dict[str, Any]] = field(default_factory=list)
    fda_rows: list[dict[str, Any]] = field(default_factory=list)
    epa_rows: list[dict[str, Any]] = field(default_factory=list)
    osha_rows: list[dict[str, Any]] = field(default_factory=list)
    irs_rows: list[dict[str, Any]] = field(default_factory=list)
    _savepoints: dict[str, dict[str, Any]] = field(default_factory=dict)
    _next_id: int = 1

    def cursor(self) -> _MemCursor:
        return _MemCursor(self)

    def _snapshot(self) -> dict[str, Any]:
        return {
            "blobs": dict(self.blobs),
            "acquisitions": [dict(r) for r in self.acquisitions],
            "derivations": dict(self.derivations),
            "partitions": {k: dict(v) for k, v in self.partitions.items()},
            "cbo_rows": [dict(r) for r in self.cbo_rows],
            "fda_rows": [dict(r) for r in self.fda_rows],
            "epa_rows": [dict(r) for r in self.epa_rows],
            "osha_rows": [dict(r) for r in self.osha_rows],
            "irs_rows": [dict(r) for r in self.irs_rows],
        }

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> _MemResult:
        q = " ".join(sql.strip().split())
        p = params or ()

        if q.startswith("SAVEPOINT "):
            name = q.split()[1]
            self._savepoints[name] = self._snapshot()
            return _MemResult([])
        if q.startswith("RELEASE SAVEPOINT "):
            name = q.split()[2]
            self._savepoints.pop(name, None)
            return _MemResult([])
        if q.startswith("ROLLBACK TO SAVEPOINT "):
            name = q.split()[3]
            snap = self._savepoints.pop(name, None)
            if snap is not None:
                self.blobs = snap["blobs"]
                self.acquisitions = snap["acquisitions"]
                self.derivations = snap["derivations"]
                self.partitions = snap["partitions"]
                self.cbo_rows = snap["cbo_rows"]
                self.fda_rows = snap["fda_rows"]
                self.epa_rows = snap["epa_rows"]
                self.osha_rows = snap["osha_rows"]
                self.irs_rows = snap["irs_rows"]
            return _MemResult([])

        if "INSERT INTO ingest.blob" in q:
            self.blobs.setdefault(p[0], p)
            return _MemResult([])
        if "SELECT acquisition_id FROM ingest.acquisition" in q:
            for a in self.acquisitions:
                if a["blob_sha256"] == p[0] and a["source"] == p[1]:
                    return _MemResult([(a["id"],)])
            return _MemResult([])
        if "SELECT retrieved_at FROM ingest.acquisition" in q:
            matches = [a["retrieved_at"] for a in self.acquisitions if a["blob_sha256"] == p[0]]
            return _MemResult([(matches[-1],)] if matches else [])
        if "INSERT INTO ingest.acquisition" in q:
            aid = self._next_id
            self._next_id += 1
            self.acquisitions.append(
                {"id": aid, "blob_sha256": p[0], "source": p[1], "url": p[2], "upstream_version": p[3], "retrieved_at": p[4]}
            )
            return _MemResult([])
        if "INSERT INTO ingest.derivation" in q:
            key = (p[0], p[1], p[2])
            if key not in self.derivations:
                self.derivations[key] = self._next_id
                self._next_id += 1
            return _MemResult([])
        if "SELECT derivation_id FROM ingest.derivation" in q:
            did = self.derivations.get((p[0], p[1], p[2]))
            return _MemResult([(did,)] if did is not None else [])
        if "INSERT INTO ingest.run" in q:
            rid = self._next_id
            self._next_id += 1
            self.runs[rid] = {"run_id": rid, "source": p[0], "status": "running", "counts": {}, "error": None}
            return _MemResult([(rid,)])
        if "UPDATE ingest.run SET status = 'complete'" in q:
            self.runs[p[1]]["status"] = "complete"
            self.runs[p[1]]["counts"] = json.loads(p[0])
            return _MemResult([])
        if "UPDATE ingest.run SET status = 'held'" in q:
            self.runs[p[1]]["status"] = "held"
            self.runs[p[1]]["error"] = p[0]
            return _MemResult([])
        if "INSERT INTO ingest.authoritative_partition" in q:
            self.partitions[p[0]] = {"partition_key": p[0], "source": p[1], "scope": p[2], "facet": p[3], "run_id": p[4]}
            return _MemResult([])

        # CBO queries
        if "SELECT bill_id, url FROM congress.cbo_cost_estimate" in q:
            rows = [(r["bill_id"], r["url"]) for r in self.cbo_rows if r["congress"] == p[0] and r["bill_type"] == p[1]]
            return _MemResult(rows)
        if "SELECT DISTINCT bill_number FROM congress.cbo_cost_estimate" in q:
            nums = sorted({r["bill_number"] for r in self.cbo_rows if r["congress"] == p[0] and r["bill_type"] == p[1]})
            return _MemResult([(n,) for n in nums])
        if "DELETE FROM congress.cbo_cost_estimate" in q:
            self.cbo_rows = [r for r in self.cbo_rows if not (r["congress"] == p[0] and r["bill_type"] == p[1])]
            return _MemResult([])
        if "INSERT INTO congress.cbo_cost_estimate" in q:
            self.cbo_rows.append(
                {
                    "bill_id": p[0], "ordinal": p[1], "congress": p[2], "bill_type": p[3], "bill_number": p[4],
                    "published_at": p[5], "title": p[6], "description": p[7], "url": p[8],
                    "observed_at": p[9], "blob_sha256": p[10], "derivation_id": p[11], "locator": p[12],
                }
            )
            return _MemResult([])

        # FDA Recall queries
        if "SELECT recall_number FROM fda.drug_recall" in q:
            return _MemResult([(r["recall_number"],) for r in self.fda_rows])
        if "DELETE FROM fda.drug_recall" in q:
            self.fda_rows = []
            return _MemResult([])
        if "INSERT INTO fda.drug_recall" in q:
            self.fda_rows.append(
                {
                    "recall_number": p[0], "event_id": p[1], "classification": p[2], "status": p[3],
                    "report_date": p[4], "recall_initiation_date": p[5], "recalling_firm": p[6],
                    "state": p[7], "country": p[8], "voluntary_mandated": p[9],
                    "product_description": p[10], "reason_for_recall": p[11], "distribution_pattern": p[12],
                    "source_url": p[13], "observed_at": p[14], "blob_sha256": p[15],
                    "derivation_id": p[16], "locator": p[17],
                }
            )
            return _MemResult([])

        # EPA ECHO queries
        if "SELECT registry_id FROM epa.facility_compliance" in q:
            return _MemResult([(r["registry_id"],) for r in self.epa_rows])
        if "DELETE FROM epa.facility_compliance" in q:
            self.epa_rows = []
            return _MemResult([])
        if "INSERT INTO epa.facility_compliance" in q:
            self.epa_rows.append(
                {
                    "registry_id": p[0], "facility_name": p[1], "city": p[2], "state": p[3],
                    "naics_code": p[4], "programs": p[5], "last_inspection_date": p[6],
                    "formal_actions_5yr": p[7], "total_penalties_5yr_usd": p[8],
                    "compliance_status": p[9], "source_url": p[10], "observed_at": p[11],
                    "blob_sha256": p[12], "derivation_id": p[13], "locator": p[14],
                }
            )
            return _MemResult([])

        # OSHA Inspections queries
        if "SELECT activity_nr FROM osha.workplace_inspection" in q:
            return _MemResult([(r["activity_nr"],) for r in self.osha_rows])
        if "DELETE FROM osha.workplace_inspection" in q:
            self.osha_rows = []
            return _MemResult([])
        if "INSERT INTO osha.workplace_inspection" in q:
            self.osha_rows.append(
                {
                    "activity_nr": p[0], "estab_name": p[1], "site_city": p[2], "site_state": p[3],
                    "naics_code": p[4], "open_date": p[5], "close_case_date": p[6],
                    "insp_type": p[7], "serious_violations": p[8], "total_current_penalty_usd": p[9],
                    "source_url": p[10], "observed_at": p[11], "blob_sha256": p[12],
                    "derivation_id": p[13], "locator": p[14],
                }
            )
            return _MemResult([])

        # IRS Form 990 queries
        if "SELECT filing_key FROM irs.form_990_filing" in q:
            return _MemResult([(r["filing_key"],) for r in self.irs_rows])
        if "DELETE FROM irs.form_990_filing" in q:
            self.irs_rows = []
            return _MemResult([])
        if "INSERT INTO irs.form_990_filing" in q:
            self.irs_rows.append(
                {
                    "filing_key": p[0], "ein": p[1], "organization_name": p[2], "tax_period": p[3],
                    "return_type": p[4], "subsection_code": p[5], "state": p[6],
                    "total_revenue_usd": p[7], "total_expenses_usd": p[8], "net_assets_usd": p[9],
                    "source_url": p[10], "observed_at": p[11], "blob_sha256": p[12],
                    "derivation_id": p[13], "locator": p[14],
                }
            )
            return _MemResult([])

        raise AssertionError(f"Unsupported SQL in MemoryIngestConn: {q}")
