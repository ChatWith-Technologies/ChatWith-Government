-- migrate:up
-- Agency Domain Pack #2 (non-Congress): U.S. Food & Drug Administration (FDA) Drug Recall Enforcement Reports.
-- Demonstrates multi-agency schema independence: zero Congress/bill/chamber dependencies.
-- Release policy starts pending_approval on every fresh database.

CREATE SCHEMA IF NOT EXISTS fda;
REVOKE ALL ON SCHEMA fda FROM PUBLIC;
GRANT USAGE ON SCHEMA fda TO cw_owner, cw_ingest, cw_reader, cw_review;

CREATE TABLE fda.drug_recall (
  recall_number text PRIMARY KEY CHECK (length(btrim(recall_number)) > 0),
  event_id text NOT NULL CHECK (length(btrim(event_id)) > 0),
  classification text NOT NULL CHECK (classification IN ('Class I', 'Class II', 'Class III')),
  status text NOT NULL CHECK (length(btrim(status)) > 0),
  report_date date NOT NULL,
  recall_initiation_date date,
  recalling_firm text NOT NULL CHECK (length(btrim(recalling_firm)) > 0),
  state text,
  country text,
  voluntary_mandated text,
  product_description text NOT NULL CHECK (length(btrim(product_description)) > 0),
  reason_for_recall text NOT NULL CHECK (length(btrim(reason_for_recall)) > 0),
  distribution_pattern text,
  source_url text NOT NULL CHECK (source_url ~ '^https://(api\.fda\.gov|www\.accessdata\.fda\.gov|open\.fda\.gov)/\S+$'),
  observed_at timestamptz NOT NULL,
  blob_sha256 text NOT NULL,
  derivation_id bigint NOT NULL,
  locator text NOT NULL CHECK (length(btrim(locator)) > 0),
  FOREIGN KEY (derivation_id, blob_sha256) REFERENCES ingest.derivation(derivation_id, blob_sha256)
);

COMMENT ON TABLE fda.drug_recall IS
  'FDA drug recall enforcement bulletins sourced from openFDA. Absence from a snapshot never implies zero recalls or product safety.';

ALTER TABLE fda.drug_recall OWNER TO cw_owner;
REVOKE ALL ON fda.drug_recall FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON fda.drug_recall TO cw_ingest;
GRANT SELECT ON fda.drug_recall TO cw_reader, cw_review;

INSERT INTO ingest.source (source_key) VALUES ('fda_recalls') ON CONFLICT DO NOTHING;
INSERT INTO ingest.feature_policy (source_key, feature)
SELECT 'fda_recalls', f FROM unnest(enum_range(NULL::ingest.feature_kind)) f
ON CONFLICT DO NOTHING;
INSERT INTO ingest.notice (source_key, notice_key, text) VALUES
  ('fda_recalls', 'openfda_disclaimer',
   'Do not rely on openFDA to make decisions regarding medical care. Always speak to your health provider about the risks and benefits of FDA-regulated products.')
ON CONFLICT DO NOTHING;

-- migrate:down
DO $$ BEGIN RAISE EXCEPTION 'forward-only migration: down is unsupported'; END $$;
