-- migrate:up
-- ChatWith Government Platform Schemas: Sources Library, Temporal Knowledge Graph, and Persistent Investigations.
-- Supports 3-tier evidence levels, 3-state temporal graph edges with 4 mandatory answers,
-- anonymized coverage gap tracking, and persistent investigation diff history.

CREATE SCHEMA IF NOT EXISTS sources;
CREATE SCHEMA IF NOT EXISTS graph;
CREATE SCHEMA IF NOT EXISTS investigation;

REVOKE ALL ON SCHEMA sources, graph, investigation FROM PUBLIC;
GRANT USAGE ON SCHEMA sources, graph, investigation TO cw_owner, cw_ingest, cw_reader, cw_review;

-- 1. Government Data Library catalog & anonymized coverage gaps
CREATE TABLE sources.catalog_entry (
  source_id text PRIMARY KEY CHECK (length(btrim(source_id)) > 0),
  name text NOT NULL CHECK (length(btrim(name)) > 0),
  agency text NOT NULL CHECK (length(btrim(agency)) > 0),
  jurisdiction text NOT NULL CHECK (jurisdiction IN ('federal', 'state', 'local', 'external_investigative')),
  authority_tier text NOT NULL CHECK (length(btrim(authority_tier)) > 0),
  status text NOT NULL CHECK (status IN ('collected', 'cataloged_gap', 'claimed', 'proposed')),
  official_url text NOT NULL CHECK (official_url ~ '^https://\S+$'),
  terms_url text NOT NULL CHECK (terms_url ~ '^https://\S+$'),
  redistribution_allowed boolean NOT NULL DEFAULT false,
  contains_individual_pii boolean NOT NULL DEFAULT false,
  join_keys text[] NOT NULL DEFAULT '{}'::text[],
  known_limitations text[] NOT NULL DEFAULT '{}'::text[],
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sources.coverage_gap (
  gap_id text PRIMARY KEY CHECK (length(btrim(gap_id)) > 0),
  source_id text NOT NULL,
  topic_label text NOT NULL CHECK (length(btrim(topic_label)) > 0),
  jurisdiction text NOT NULL,
  anonymized boolean NOT NULL DEFAULT true CHECK (anonymized = true),
  occurrences integer NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
  approval_status text NOT NULL DEFAULT 'pending_maintainer_review',
  first_seen timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL DEFAULT now()
);

-- 2. Temporal 3-view Knowledge Graph (Source, Record, Investigation)
CREATE TABLE graph.node (
  node_id text PRIMARY KEY CHECK (length(btrim(node_id)) > 0),
  label text NOT NULL CHECK (length(btrim(label)) > 0),
  node_type text NOT NULL CHECK (length(btrim(node_type)) > 0),
  view_kind text NOT NULL CHECK (view_kind IN ('source', 'record', 'investigation')),
  valid_from date,
  valid_to date,
  source_url text,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE graph.edge (
  edge_id text PRIMARY KEY CHECK (length(btrim(edge_id)) > 0),
  source_node_id text NOT NULL REFERENCES graph.node(node_id),
  target_node_id text NOT NULL REFERENCES graph.node(node_id),
  view_kind text NOT NULL CHECK (view_kind IN ('source', 'record', 'investigation')),
  relationship_state text NOT NULL CHECK (relationship_state IN ('confirmed', 'possible', 'excluded')),
  connection_what text NOT NULL CHECK (length(btrim(connection_what)) > 0),
  connection_when text NOT NULL CHECK (length(btrim(connection_when)) > 0),
  source_record_url text NOT NULL CHECK (source_record_url ~ '^https://\S+$'),
  conclusion_scope text NOT NULL CHECK (length(btrim(conclusion_scope)) > 0),
  valid_from date,
  valid_to date,
  receipt_sha256 text CHECK (receipt_sha256 IS NULL OR receipt_sha256 ~ '^[0-9a-f]{64}$'),
  polarity text NOT NULL DEFAULT 'supports' CHECK (polarity IN ('supports', 'contradicts', 'unresolved', 'contextual'))
);

-- 3. Persistent Investigations, 3-tier Findings, and Revision Diffs
CREATE TABLE investigation.run (
  investigation_id text PRIMARY KEY CHECK (length(btrim(investigation_id)) > 0),
  method_id text NOT NULL CHECK (length(btrim(method_id)) > 0),
  question text NOT NULL CHECK (length(btrim(question)) > 0),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'archived')),
  latest_bundle_sha256 text CHECK (latest_bundle_sha256 IS NULL OR latest_bundle_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE investigation.finding (
  finding_id text PRIMARY KEY CHECK (length(btrim(finding_id)) > 0),
  investigation_id text NOT NULL REFERENCES investigation.run(investigation_id),
  evidence_level text NOT NULL CHECK (evidence_level IN ('research_lead', 'supported_finding', 'published_finding')),
  title text NOT NULL CHECK (length(btrim(title)) > 0),
  summary text NOT NULL CHECK (length(btrim(summary)) > 0),
  evaluator_status text NOT NULL CHECK (evaluator_status IN ('passed', 'failed', 'evaluator_unavailable')),
  receipts jsonb NOT NULL DEFAULT '[]'::jsonb,
  limitations text[] NOT NULL DEFAULT '{}'::text[],
  contradictions text[] NOT NULL DEFAULT '{}'::text[],
  unresolved_questions text[] NOT NULL DEFAULT '{}'::text[],
  editorial_approval jsonb,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE investigation.revision (
  revision_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  investigation_id text NOT NULL REFERENCES investigation.run(investigation_id),
  revision_number integer NOT NULL CHECK (revision_number >= 1),
  bundle_sha256 text NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
  diff_summary jsonb NOT NULL DEFAULT '{}'::jsonb,
  conclusion_changed boolean NOT NULL DEFAULT false,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (investigation_id, revision_number)
);

-- Ownership and least-privilege grants
ALTER TABLE sources.catalog_entry OWNER TO cw_owner;
ALTER TABLE sources.coverage_gap OWNER TO cw_owner;
ALTER TABLE graph.node OWNER TO cw_owner;
ALTER TABLE graph.edge OWNER TO cw_owner;
ALTER TABLE investigation.run OWNER TO cw_owner;
ALTER TABLE investigation.finding OWNER TO cw_owner;
ALTER TABLE investigation.revision OWNER TO cw_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA sources, graph, investigation FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON sources.catalog_entry, sources.coverage_gap TO cw_ingest;
GRANT SELECT, INSERT, UPDATE ON graph.node, graph.edge TO cw_ingest;
GRANT SELECT, INSERT, UPDATE ON investigation.run, investigation.finding, investigation.revision TO cw_ingest;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA investigation TO cw_ingest;
GRANT SELECT ON ALL TABLES IN SCHEMA sources, graph, investigation TO cw_reader, cw_review;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
