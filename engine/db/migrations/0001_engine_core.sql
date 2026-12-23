-- migrate:up
-- ChatWith Government Public Baseline (v1) - Core Engine Schemas, Roles, and Provenance.
-- Forward-only. Fresh databases start with all release policies at 'pending_approval'
-- so forks never inherit upstream publication approvals.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE SCHEMA IF NOT EXISTS entity;
CREATE SCHEMA IF NOT EXISTS ingest;
CREATE SCHEMA IF NOT EXISTS congress;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cw_owner') THEN
    CREATE ROLE cw_owner NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cw_ingest') THEN
    CREATE ROLE cw_ingest NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cw_reader') THEN
    CREATE ROLE cw_reader NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cw_review') THEN
    CREATE ROLE cw_review NOLOGIN;
  END IF;
END $$;

REVOKE ALL ON SCHEMA entity, ingest, congress FROM PUBLIC;
GRANT USAGE ON SCHEMA entity, ingest, congress TO cw_owner, cw_ingest, cw_reader, cw_review;

-- Typed feature & release-policy enums (fail-closed: everything starts pending_approval)
CREATE TYPE ingest.feature_kind AS ENUM ('free_site', 'public_export', 'api');
CREATE TYPE ingest.policy_status AS ENUM ('pending_approval', 'allowed_with_conditions', 'held', 'denied');

-- Immutable primary-source provenance ledger
CREATE TABLE ingest.blob (
  blob_sha256 text PRIMARY KEY,
  byte_length bigint,
  retention_state text NOT NULL,
  storage_path text,
  CONSTRAINT blob_sha256_format CHECK (blob_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT blob_retention_state CHECK (retention_state IN ('retained', 'not_retained', 'held')),
  CONSTRAINT blob_path_matches_state CHECK (
    (retention_state = 'retained' AND storage_path IS NOT NULL AND byte_length IS NOT NULL AND byte_length >= 0)
    OR (retention_state = 'not_retained' AND storage_path IS NULL)
    OR (retention_state = 'held' AND storage_path IS NULL)
  )
);

CREATE TABLE ingest.acquisition (
  acquisition_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  blob_sha256 text NOT NULL REFERENCES ingest.blob (blob_sha256),
  source text NOT NULL,
  url text NOT NULL,
  upstream_version text,
  retrieved_at timestamptz NOT NULL
);

CREATE TABLE ingest.derivation (
  derivation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  blob_sha256 text NOT NULL REFERENCES ingest.blob (blob_sha256),
  parser_version text NOT NULL,
  output_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT derivation_output_hash CHECK (output_hash ~ '^[0-9a-f]{64}$'),
  CONSTRAINT derivation_identity UNIQUE (blob_sha256, parser_version, output_hash),
  CONSTRAINT derivation_fk_target UNIQUE (derivation_id, blob_sha256)
);

CREATE FUNCTION ingest.reject_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'immutable: %.% cannot be updated or deleted', TG_TABLE_SCHEMA, TG_TABLE_NAME;
END;
$$;

CREATE TRIGGER acquisition_immutable
  BEFORE UPDATE OR DELETE ON ingest.acquisition
  FOR EACH ROW EXECUTE FUNCTION ingest.reject_mutation();

CREATE TRIGGER derivation_immutable
  BEFORE UPDATE OR DELETE ON ingest.derivation
  FOR EACH ROW EXECUTE FUNCTION ingest.reject_mutation();

-- Source registry, fail-closed release policy, notices, runs, and authoritative partitions
CREATE TABLE ingest.source (
  source_key text PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ingest.feature_policy (
  source_key text NOT NULL REFERENCES ingest.source (source_key),
  feature ingest.feature_kind NOT NULL,
  status ingest.policy_status NOT NULL DEFAULT 'pending_approval',
  conditions jsonb NOT NULL DEFAULT '{}'::jsonb,
  approval_ref text,
  decided_at timestamptz,
  PRIMARY KEY (source_key, feature)
);

CREATE TABLE ingest.notice (
  source_key text NOT NULL REFERENCES ingest.source (source_key),
  notice_key text NOT NULL,
  text text NOT NULL CHECK (length(btrim(text)) > 0),
  PRIMARY KEY (source_key, notice_key)
);

CREATE TABLE ingest.run (
  run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source text NOT NULL REFERENCES ingest.source (source_key),
  status text NOT NULL CHECK (status IN ('running', 'complete', 'failed', 'held')),
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  counts jsonb NOT NULL DEFAULT '{}'::jsonb,
  error text
);

CREATE TABLE ingest.authoritative_partition (
  partition_key text PRIMARY KEY,
  source text NOT NULL REFERENCES ingest.source (source_key),
  scope text NOT NULL,
  facet text NOT NULL,
  last_success_run bigint REFERENCES ingest.run (run_id),
  row_counts jsonb NOT NULL DEFAULT '{}'::jsonb,
  known_gaps text[] NOT NULL DEFAULT '{}'::text[],
  date_start date,
  date_end date,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Shared typed entity cross-reference table (extensible across agencies)
CREATE TABLE entity.xref (
  entity_kind text NOT NULL CHECK (length(btrim(entity_kind)) > 0),
  entity_id text NOT NULL CHECK (length(btrim(entity_id)) > 0),
  id_type text NOT NULL CHECK (length(btrim(id_type)) > 0),
  id_value text NOT NULL CHECK (length(btrim(id_value)) > 0),
  valid_from timestamptz,
  valid_to timestamptz,
  PRIMARY KEY (entity_kind, id_type, id_value, entity_id)
);

-- Ownership and least-privilege grants
ALTER TABLE ingest.blob OWNER TO cw_owner;
ALTER TABLE ingest.acquisition OWNER TO cw_owner;
ALTER TABLE ingest.derivation OWNER TO cw_owner;
ALTER TABLE ingest.source OWNER TO cw_owner;
ALTER TABLE ingest.feature_policy OWNER TO cw_owner;
ALTER TABLE ingest.notice OWNER TO cw_owner;
ALTER TABLE ingest.run OWNER TO cw_owner;
ALTER TABLE ingest.authoritative_partition OWNER TO cw_owner;
ALTER TABLE entity.xref OWNER TO cw_owner;
ALTER FUNCTION ingest.reject_mutation() OWNER TO cw_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA ingest, entity FROM PUBLIC;
GRANT SELECT, INSERT ON ingest.blob, ingest.acquisition, ingest.derivation TO cw_ingest;
GRANT SELECT, INSERT, UPDATE ON ingest.run, ingest.authoritative_partition TO cw_ingest;
GRANT SELECT ON ingest.source, ingest.feature_policy, ingest.notice TO cw_ingest, cw_reader, cw_review;
GRANT SELECT ON ingest.blob, ingest.acquisition, ingest.derivation, ingest.authoritative_partition, entity.xref TO cw_reader, cw_review;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA ingest TO cw_ingest;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
