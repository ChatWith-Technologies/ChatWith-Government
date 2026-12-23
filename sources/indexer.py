"""Local SQLite + FTS5 Source Indexer with deduplication, amendment history, and coverage reconciliation."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

from engine.runtime.runner import sha256_bytes, utc_now_iso
from sources.connectors import ConnectorResult


class LocalSourceIndex:
    """Zero-dependency SQLite + FTS5 local index for civic source records."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS indexed_record (
                    source_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    fetch_mode TEXT NOT NULL,
                    is_fictional INTEGER NOT NULL DEFAULT 0,
                    content_sha256 TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    searchable_text TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    first_indexed_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (source_id, record_id)
                );
                CREATE TABLE IF NOT EXISTS record_amendment (
                    amendment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    prior_sha256 TEXT NOT NULL,
                    new_sha256 TEXT NOT NULL,
                    prior_payload_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS refresh_state (
                    source_id TEXT PRIMARY KEY,
                    fetch_mode TEXT NOT NULL,
                    last_attempt_at TEXT NOT NULL,
                    last_success_at TEXT,
                    record_count INTEGER NOT NULL DEFAULT 0,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    cadence TEXT DEFAULT 'manual'
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS indexed_record_fts USING fts5(
                    source_id,
                    record_id,
                    searchable_text
                );
                """
            )

    def index_connector_result(self, result: ConnectorResult, *, cadence: str = "manual") -> dict[str, Any]:
        """Index records with deduplication and amendment history preservation."""
        now = utc_now_iso()
        if result.fetch_mode in ("disabled_pending_legal_review", "live_unavailable", "demo_disabled"):
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO refresh_state (source_id, fetch_mode, last_attempt_at, last_error, cadence, retry_count)
                    VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT(source_id) DO UPDATE SET
                      fetch_mode = excluded.fetch_mode,
                      last_attempt_at = excluded.last_attempt_at,
                      last_error = excluded.last_error,
                      retry_count = refresh_state.retry_count + 1
                    """,
                    (result.source_id, result.fetch_mode, now, result.error, cadence),
                )
            return {
                "source_id": result.source_id,
                "fetch_mode": result.fetch_mode,
                "inserted": 0,
                "amended": 0,
                "deduplicated": 0,
                "blocked": True,
                "error": result.error,
            }

        inserted = amended = deduped = 0
        with self._connect() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            for idx, rec in enumerate(result.records):
                rid = str(
                    rec.get("record_id")
                    or rec.get("document_number")
                    or rec.get("registry_id")
                    or rec.get("activity_nr")
                    or rec.get("filing_key")
                    or rec.get("recall_number")
                    or rec.get("bill_id")
                    or f"{result.source_id}-{idx}"
                )
                payload_str = json.dumps(rec, sort_keys=True, ensure_ascii=True)
                content_sha = sha256_bytes(payload_str.encode("utf-8"))
                searchable = " ".join(str(v) for v in rec.values() if v is not None)

                existing = conn.execute(
                    "SELECT content_sha256, payload_json FROM indexed_record WHERE source_id = ? AND record_id = ?",
                    (result.source_id, rid),
                ).fetchone()

                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO indexed_record
                          (source_id, record_id, fetch_mode, is_fictional, content_sha256, payload_json, searchable_text, source_url, first_indexed_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            result.source_id,
                            rid,
                            result.fetch_mode,
                            1 if result.is_fictional_sample else 0,
                            content_sha,
                            payload_str,
                            searchable,
                            result.source_url,
                            now,
                            now,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO indexed_record_fts (source_id, record_id, searchable_text) VALUES (?, ?, ?)",
                        (result.source_id, rid, searchable),
                    )
                    inserted += 1
                elif existing["content_sha256"] == content_sha:
                    conn.execute(
                        """UPDATE indexed_record SET fetch_mode=?, is_fictional=?, source_url=?, updated_at=?
                           WHERE source_id=? AND record_id=?""",
                        (result.fetch_mode, int(result.is_fictional_sample), result.source_url, now, result.source_id, rid),
                    )
                    deduped += 1
                else:
                    # Preserve prior version in record_amendment before updating!
                    conn.execute(
                        """
                        INSERT INTO record_amendment (source_id, record_id, prior_sha256, new_sha256, prior_payload_json, recorded_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (result.source_id, rid, existing["content_sha256"], content_sha, existing["payload_json"], now),
                    )
                    conn.execute(
                        """
                        UPDATE indexed_record
                        SET fetch_mode = ?, is_fictional = ?, source_url = ?, content_sha256 = ?, payload_json = ?, searchable_text = ?, updated_at = ?
                        WHERE source_id = ? AND record_id = ?
                        """,
                        (result.fetch_mode, int(result.is_fictional_sample), result.source_url, content_sha, payload_str, searchable, now, result.source_id, rid),
                    )
                    conn.execute(
                        "DELETE FROM indexed_record_fts WHERE source_id = ? AND record_id = ?",
                        (result.source_id, rid),
                    )
                    conn.execute(
                        "INSERT INTO indexed_record_fts (source_id, record_id, searchable_text) VALUES (?, ?, ?)",
                        (result.source_id, rid, searchable),
                    )
                    amended += 1

            total_rows = conn.execute(
                "SELECT COUNT(*) FROM indexed_record WHERE source_id = ?",
                (result.source_id,),
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO refresh_state (source_id, fetch_mode, last_attempt_at, last_success_at, record_count, retry_count, last_error, cadence)
                VALUES (?, ?, ?, ?, ?, 0, NULL, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                  fetch_mode = excluded.fetch_mode,
                  last_attempt_at = excluded.last_attempt_at,
                  last_success_at = excluded.last_success_at,
                  record_count = excluded.record_count,
                  retry_count = 0,
                  last_error = NULL,
                  cadence = excluded.cadence
                """,
                (result.source_id, result.fetch_mode, now, now, total_rows, cadence),
            )
        return {
            "source_id": result.source_id,
            "fetch_mode": result.fetch_mode,
            "inserted": inserted,
            "amended": amended,
            "deduplicated": deduped,
            "blocked": False,
        }

    def search(
        self,
        query: str,
        *,
        source_id: str | None = None,
        limit: int = 25,
        include_demo: bool = False,
    ) -> list[dict[str, Any]]:
        # Treat search text literally. Punctuation alone is not a match-all.
        tokens = re.findall(r"[^\W_]+", query, re.UNICODE)[:6]
        if query.strip() and not tokens:
            return []
        args: list[Any] = []
        where = []
        if not include_demo:
            where.append("r.is_fictional = 0")
        sql = "SELECT r.* FROM indexed_record r "
        if tokens:
            sql += ("JOIN indexed_record_fts f ON r.source_id=f.source_id AND r.record_id=f.record_id ")
            where.append("indexed_record_fts MATCH ?")
            args.append(" ".join(f'"{token}"*' for token in tokens))
        if source_id:
            where.append("r.source_id=?")
            args.append(source_id)
        if where:
            sql += "WHERE " + " AND ".join(where)
        sql += " ORDER BY r.updated_at DESC, r.source_id, r.record_id LIMIT ?"
        args.append(max(0, min(limit, 100)))
        with self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [
            {
                "source_id": r["source_id"],
                "record_id": r["record_id"],
                "fetch_mode": r["fetch_mode"],
                "is_fictional": bool(r["is_fictional"]),
                "content_sha256": r["content_sha256"],
                "source_url": r["source_url"],
                "updated_at": r["updated_at"],
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]

    def amendment_history(self, source_id: str, record_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM record_amendment WHERE source_id = ? AND record_id = ? ORDER BY amendment_id ASC",
                (source_id, record_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def reconcile_coverage(self) -> dict[str, Any]:
        with self._connect() as conn:
            states = [dict(r) for r in conn.execute("SELECT * FROM refresh_state ORDER BY source_id").fetchall()]
            total_records = conn.execute("SELECT COUNT(*) FROM indexed_record").fetchone()[0]
            total_amendments = conn.execute("SELECT COUNT(*) FROM record_amendment").fetchone()[0]
        return {
            "total_indexed_records": total_records,
            "total_amendments_preserved": total_amendments,
            "sources": states,
        }
