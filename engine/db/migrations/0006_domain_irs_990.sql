-- migrate:up
-- Agency Domain Pack #5: IRS Form 990 Tax-Exempt Organization Filings (TEOS Bulk Data).
-- Schedule B individual donor PII is strictly excluded under IRC 6104.
-- Release policy starts pending_approval on every fresh database.

CREATE SCHEMA IF NOT EXISTS irs;
REVOKE ALL ON SCHEMA irs FROM PUBLIC;
GRANT USAGE ON SCHEMA irs TO cw_owner, cw_ingest, cw_reader, cw_review;

CREATE TABLE irs.form_990_filing (
  filing_key text PRIMARY KEY CHECK (length(btrim(filing_key)) > 0),
  ein text NOT NULL CHECK (ein ~ '^[0-9]{2}-[0-9]{7}$'),
  organization_name text NOT NULL CHECK (length(btrim(organization_name)) > 0),
  tax_period text NOT NULL CHECK (tax_period ~ '^[0-9]{6}$'),
  return_type text NOT NULL CHECK (return_type IN ('990', '990EZ', '990PF')),
  subsection_code text NOT NULL CHECK (length(btrim(subsection_code)) > 0),
  state text,
  total_revenue_usd numeric(16,2),
  total_expenses_usd numeric(16,2),
  net_assets_usd numeric(16,2),
  source_url text NOT NULL CHECK (source_url ~ '^https://(www\.irs\.gov|apps\.irs\.gov)/\S+$'),
  observed_at timestamptz NOT NULL,
  blob_sha256 text NOT NULL,
  derivation_id bigint NOT NULL,
  locator text NOT NULL CHECK (length(btrim(locator)) > 0),
  FOREIGN KEY (derivation_id, blob_sha256) REFERENCES ingest.derivation(derivation_id, blob_sha256)
);

COMMENT ON TABLE irs.form_990_filing IS
  'IRS Form 990 series organization-level public filings under IRC 6104. Individual Schedule B donor names are non-public and strictly excluded. Missing financial schedules remain NULL, never $0.';

ALTER TABLE irs.form_990_filing OWNER TO cw_owner;
REVOKE ALL ON irs.form_990_filing FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON irs.form_990_filing TO cw_ingest;
GRANT SELECT ON irs.form_990_filing TO cw_reader, cw_review;

INSERT INTO ingest.source (source_key) VALUES ('irs_990') ON CONFLICT DO NOTHING;
INSERT INTO ingest.feature_policy (source_key, feature)
SELECT 'irs_990', f FROM unnest(enum_range(NULL::ingest.feature_kind)) f
ON CONFLICT DO NOTHING;
INSERT INTO ingest.notice (source_key, notice_key, text) VALUES
  ('irs_990', 'irs_schedule_b_redaction',
   'Organization-level IRS Form 990 public filings only. Schedule B individual contributor PII is excluded under IRC 6104.')
ON CONFLICT DO NOTHING;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
