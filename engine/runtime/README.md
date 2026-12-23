# `engine/runtime` — Minimal Open-Source Ingestion Runtime

Provides `LocalIngestContext` so contributors can execute agency loaders (`domains/cbo/loader/cbo_reports.py`, `domains/fda-recalls/loader/fda_recalls.py`, and new agency packs) end-to-end against either:

1. **Local PostgreSQL 17 (`psycopg`)** — writes real file SHA-256 receipts into `ingest.blob`, `ingest.acquisition`, `ingest.derivation`, `ingest.run`, and `ingest.authoritative_partition`, enforcing rollback on witness holds.
2. **In-memory contract runner (`MemoryIngestConn`)** — lets offline unit tests and CI verify real loader + witness + rollback behavior without requiring Docker.
