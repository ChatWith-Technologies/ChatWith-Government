# `engine/db` — Public PostgreSQL 17 Baseline Schema

This directory holds the squashed, schema-only public baseline migrations (`migrations/`) and fail-closed security/policy invariant checks (`verify/`).

- **`0001_engine_core.sql`**: Core schemas (`entity`, `ingest`, `congress`), `NOLOGIN` roles (`cw_owner`, `cw_ingest`, `cw_reader`, `cw_review`), immutable provenance tables (`ingest.blob`, `ingest.acquisition`, `ingest.derivation`), release policy registry (`ingest.feature_policy` defaulting to `pending_approval`), runs, and partitions.
- **`0002_domain_cbo.sql`**: `congress.cbo_cost_estimate` table + `cbo_reports` source registration (`pending_approval`).
- **`0003_domain_fda_recalls.sql`**: `fda.drug_recall` table + `fda_recalls` source registration (`pending_approval`) — demonstrating non-Congress agency schema isolation.
- **`verify/0001_public_invariants.sql`**: Fails closed if `cw_*` roles gain unsafe `LOGIN`/admin flags, if any fresh database inherits non-`pending_approval` release flags, if tables are not owned by `cw_owner`, or if `cw_reader` holds write grants.

> **Why a squashed public baseline?** Private production operational history (e.g. site-specific editorial adjudications, private internal tables, and owner release sign-offs) stays in the private hosted repository. Public forks start cleanly at `pending_approval` and evolve forward with versioned migrations from here.
