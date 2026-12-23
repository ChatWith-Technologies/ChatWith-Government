-- migrate:up
-- Agency Domain Pack #4: U.S. Department of Labor OSHA Workplace Safety Inspections.
-- Release policy starts pending_approval on every fresh database.
-- Missing violation counts or penalty totals stay NULL (never coerced to 0).

CREATE SCHEMA IF NOT EXISTS osha;
REVOKE ALL ON SCHEMA osha FROM PUBLIC;
GRANT USAGE ON SCHEMA osha TO cw_owner, cw_ingest, cw_reader, cw_review;

CREATE TABLE osha.workplace_inspection (
  activity_nr text PRIMARY KEY CHECK (length(btrim(activity_nr)) > 0),
  estab_name text NOT NULL CHECK (length(btrim(estab_name)) > 0),
  site_city text,
  site_state text,
  naics_code text,
  open_date date NOT NULL,
  close_case_date date,
  insp_type text NOT NULL CHECK (length(btrim(insp_type)) > 0),
  serious_violations integer CHECK (serious_violations IS NULL OR serious_violations >= 0),
  total_current_penalty_usd numeric(14,2) CHECK (total_current_penalty_usd IS NULL OR total_current_penalty_usd >= 0),
  source_url text NOT NULL CHECK (source_url ~ '^https://(www\.osha\.gov|enforcedata\.dol\.gov|apiprod\.dol\.gov)/\S+$'),
  observed_at timestamptz NOT NULL,
  blob_sha256 text NOT NULL,
  derivation_id bigint NOT NULL,
  locator text NOT NULL CHECK (length(btrim(locator)) > 0),
  FOREIGN KEY (derivation_id, blob_sha256) REFERENCES ingest.derivation(derivation_id, blob_sha256)
);

COMMENT ON TABLE osha.workplace_inspection IS
  'OSHA workplace safety inspection records from DOL Enforcement Data. Initial citations may be contested or amended prior to close_case_date; snapshot absence never implies zero incidents or violations.';

ALTER TABLE osha.workplace_inspection OWNER TO cw_owner;
REVOKE ALL ON osha.workplace_inspection FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON osha.workplace_inspection TO cw_ingest;
GRANT SELECT ON osha.workplace_inspection TO cw_reader, cw_review;

INSERT INTO ingest.source (source_key) VALUES ('osha_inspections') ON CONFLICT DO NOTHING;
INSERT INTO ingest.feature_policy (source_key, feature)
SELECT 'osha_inspections', f FROM unnest(enum_range(NULL::ingest.feature_kind)) f
ON CONFLICT DO NOTHING;
INSERT INTO ingest.notice (source_key, notice_key, text) VALUES
  ('osha_inspections', 'osha_contest_notice',
   'OSHA citations may be contested, modified, or vacated on appeal. Check close_case_date and official OSHA establishment records.')
ON CONFLICT DO NOTHING;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
