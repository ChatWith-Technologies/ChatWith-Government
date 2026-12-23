-- Fail-closed database security & governance invariants for ChatWith Government.
-- Runs after migrations on every fresh PostgreSQL 17 setup and CI verification.

DO $$
DECLARE
  bad_roles integer;
  non_pending integer;
  wrong_owner integer;
  reader_writes boolean;
BEGIN
  -- 1. Core service roles must remain NOLOGIN and non-superuser (local dev uses SET ROLE or dedicated login wrapper)
  SELECT count(*) INTO bad_roles
  FROM pg_roles
  WHERE rolname IN ('cw_owner', 'cw_ingest', 'cw_reader', 'cw_review')
    AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb);
  IF bad_roles <> 0 THEN
    RAISE EXCEPTION 'Invariant failed: % core cw_* role(s) have unsafe login or admin flags', bad_roles;
  END IF;

  -- 2. Every fresh database starts with all release policies pending_approval (forks never inherit upstream approvals)
  SELECT count(*) INTO non_pending
  FROM ingest.feature_policy
  WHERE status <> 'pending_approval';
  IF non_pending <> 0 THEN
    RAISE EXCEPTION 'Invariant failed: % feature_policy row(s) are not pending_approval on fresh baseline', non_pending;
  END IF;

  -- 3. All engine, domain, sources, graph, & investigation tables must be owned by cw_owner
  SELECT count(*) INTO wrong_owner
  FROM pg_tables
  WHERE schemaname IN ('entity', 'ingest', 'congress', 'fda', 'epa', 'osha', 'irs', 'sources', 'graph', 'investigation')
    AND tableowner <> 'cw_owner';
  IF wrong_owner <> 0 THEN
    RAISE EXCEPTION 'Invariant failed: % table(s) in engine/domain schemas are not owned by cw_owner', wrong_owner;
  END IF;

  -- 4. cw_reader must not have any write privileges on engine, domain, sources, graph, or investigation tables
  SELECT EXISTS (
    SELECT 1
    FROM pg_tables
    WHERE schemaname IN ('entity', 'ingest', 'congress', 'fda', 'epa', 'osha', 'irs', 'sources', 'graph', 'investigation')
      AND (
        has_table_privilege('cw_reader', format('%I.%I', schemaname, tablename), 'INSERT')
        OR has_table_privilege('cw_reader', format('%I.%I', schemaname, tablename), 'UPDATE')
        OR has_table_privilege('cw_reader', format('%I.%I', schemaname, tablename), 'DELETE')
        OR has_table_privilege('cw_reader', format('%I.%I', schemaname, tablename), 'TRUNCATE')
      )
  ) INTO reader_writes;
  IF reader_writes THEN
    RAISE EXCEPTION 'Invariant failed: cw_reader has write privileges on an engine or domain table';
  END IF;
END $$;
