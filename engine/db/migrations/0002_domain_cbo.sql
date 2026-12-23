-- migrate:up
-- Agency Domain Pack #1: Congressional Budget Office (CBO) Cost Estimates.
-- Records CBO cost estimates as Congress.gov attaches them to bills in GPO BILLSTATUS archives.
-- Titles, dates, version descriptions, and official cbo.gov links only (budget_figures: false).
-- Release policy starts pending_approval on every fresh database.

CREATE TABLE congress.cbo_cost_estimate (
  bill_id text NOT NULL CHECK (bill_id ~ '^[0-9]{1,3}-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-[1-9][0-9]{0,7}$'),
  ordinal smallint NOT NULL CHECK (ordinal > 0),
  congress smallint NOT NULL CHECK (congress > 0),
  bill_type text NOT NULL CHECK (bill_type IN ('hr','s','hjres','sjres','hconres','sconres','hres','sres')),
  bill_number integer NOT NULL CHECK (bill_number > 0),
  published_at timestamptz NOT NULL,
  title text NOT NULL CHECK (length(btrim(title)) > 0),
  description text,
  url text NOT NULL CHECK (url ~ '^https://www\.cbo\.gov/\S+$'),
  observed_at timestamptz NOT NULL,
  blob_sha256 text NOT NULL,
  derivation_id bigint NOT NULL,
  locator text NOT NULL CHECK (length(btrim(locator)) > 0),
  PRIMARY KEY (bill_id, ordinal),
  CHECK (bill_id = congress || '-' || bill_type || '-' || bill_number),
  FOREIGN KEY (derivation_id, blob_sha256) REFERENCES ingest.derivation(derivation_id, blob_sha256)
);

COMMENT ON TABLE congress.cbo_cost_estimate IS
  'CBO cost estimates listed on bills in GPO BILLSTATUS archives. Titles, dates, version strings, and links only; dollar tables stay on cbo.gov.';

ALTER TABLE congress.cbo_cost_estimate OWNER TO cw_owner;
REVOKE ALL ON congress.cbo_cost_estimate FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON congress.cbo_cost_estimate TO cw_ingest;
GRANT SELECT ON congress.cbo_cost_estimate TO cw_reader, cw_review;

INSERT INTO ingest.source (source_key) VALUES ('cbo_reports') ON CONFLICT DO NOTHING;
INSERT INTO ingest.feature_policy (source_key, feature)
SELECT 'cbo_reports', f FROM unnest(enum_range(NULL::ingest.feature_kind)) f
ON CONFLICT DO NOTHING;
INSERT INTO ingest.notice (source_key, notice_key, text) VALUES
  ('cbo_reports', 'cbo_cost_estimate_listing',
   'CBO cost estimates are listed as Congress.gov attaches them to bills in GPO BILLSTATUS data on govinfo.gov. Titles, dates and links are as published; the estimates and their cost figures stay on cbo.gov.')
ON CONFLICT DO NOTHING;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
