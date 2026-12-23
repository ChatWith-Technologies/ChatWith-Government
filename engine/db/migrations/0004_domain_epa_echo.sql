-- migrate:up
-- Agency Domain Pack #3: U.S. EPA Enforcement and Compliance History Online (ECHO).
-- Release policy starts pending_approval on every fresh database.
-- Absence or null penalties/inspections must remain NULL (never coerced to 0).

CREATE SCHEMA IF NOT EXISTS epa;
REVOKE ALL ON SCHEMA epa FROM PUBLIC;
GRANT USAGE ON SCHEMA epa TO cw_owner, cw_ingest, cw_reader, cw_review;

CREATE TABLE epa.facility_compliance (
  registry_id text PRIMARY KEY CHECK (length(btrim(registry_id)) > 0),
  facility_name text NOT NULL CHECK (length(btrim(facility_name)) > 0),
  city text,
  state text,
  naics_code text,
  programs text NOT NULL CHECK (length(btrim(programs)) > 0),
  last_inspection_date date,
  formal_actions_5yr integer CHECK (formal_actions_5yr IS NULL OR formal_actions_5yr >= 0),
  total_penalties_5yr_usd numeric(14,2) CHECK (total_penalties_5yr_usd IS NULL OR total_penalties_5yr_usd >= 0),
  compliance_status text NOT NULL CHECK (length(btrim(compliance_status)) > 0),
  source_url text NOT NULL CHECK (source_url ~ '^https://(echo\.epa\.gov|ofmpub\.epa\.gov)/\S+$'),
  observed_at timestamptz NOT NULL,
  blob_sha256 text NOT NULL,
  derivation_id bigint NOT NULL,
  locator text NOT NULL CHECK (length(btrim(locator)) > 0),
  FOREIGN KEY (derivation_id, blob_sha256) REFERENCES ingest.derivation(derivation_id, blob_sha256)
);

COMMENT ON TABLE epa.facility_compliance IS
  'EPA ECHO facility compliance and enforcement summary records. ECHO records do not constitute formal legal compliance determinations; snapshot absence never implies zero inspections or zero penalties.';

ALTER TABLE epa.facility_compliance OWNER TO cw_owner;
REVOKE ALL ON epa.facility_compliance FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON epa.facility_compliance TO cw_ingest;
GRANT SELECT ON epa.facility_compliance TO cw_reader, cw_review;

INSERT INTO ingest.source (source_key) VALUES ('epa_echo') ON CONFLICT DO NOTHING;
INSERT INTO ingest.feature_policy (source_key, feature)
SELECT 'epa_echo', f FROM unnest(enum_range(NULL::ingest.feature_kind)) f
ON CONFLICT DO NOTHING;
INSERT INTO ingest.notice (source_key, notice_key, text) VALUES
  ('epa_echo', 'epa_disclaimer',
   'EPA ECHO records are informational and do not constitute formal legal compliance determinations. Absence from this snapshot never implies zero inspections or penalties.')
ON CONFLICT DO NOTHING;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
