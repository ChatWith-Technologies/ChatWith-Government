#!/usr/bin/env python3
"""Local setup & static preview builder for ChatWith Government.

Two explicit modes (no silent target switching):
  1. Offline previews (default, zero Docker required):
       python3 scripts/local_setup.py --preview-only
     Builds offline static HTML previews for verified public-domain packs (`cbo`, `fda_recalls`)
     and clearly labeled fictional demonstration packs (`epa_echo`, `osha_inspections`, `irs_990`,
     and the H.R. 1968 demonstration graph).

  2. Local PostgreSQL 17 database bootstrap:
       docker compose up -d
       python3 scripts/local_setup.py --backend psycopg --dsn "postgresql://postgres:local_dev_only_password@127.0.0.1:54329/cwv2"
     Applies the squashed public baseline migrations, verifies NOLOGIN/pending_approval invariants,
     runs the real open-source agency loaders through `engine/runtime/runner.py` with bound parameters,
     and builds static HTML previews from Postgres.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.apply_migrations import (
    DEFAULT_DSN,
    apply_migrations_docker,
    apply_migrations_psycopg,
    validate_dsn_host_safety,
)


def build_all_previews(*, dsn: str | None = None, include_demo: bool = False) -> list[dict]:
    from domains.cbo.preview.build_preview import build_preview as build_cbo
    from domains.fda_recalls.preview.build_preview import build_preview as build_fda

    results = [
        build_cbo(dsn=dsn),
        build_fda(dsn=dsn),
    ]
    if include_demo:
        from domains.epa_echo.preview.build_preview import build_preview as build_epa
        from domains.irs_990.preview.build_preview import build_preview as build_irs
        from domains.osha_inspections.preview.build_preview import build_preview as build_osha
        from investigations.samples.build_flagship_preview import build_flagship_preview

        results.extend(
            [
                build_epa(dsn=dsn),
                build_osha(dsn=dsn),
                build_irs(dsn=dsn),
                build_flagship_preview(),
            ]
        )
    return results


def wait_for_target(*, backend: str, dsn: str, service: str, timeout_s: int = 20) -> None:
    """Wait for the single explicitly selected PostgreSQL target; fail fast if daemon is stopped."""
    if backend == "psycopg":
        validate_dsn_host_safety(dsn)
    deadline = time.time() + timeout_s
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        if backend == "psycopg":
            try:
                import psycopg

                with psycopg.connect(dsn, connect_timeout=2) as conn:
                    conn.execute("SELECT 1")
                return
            except Exception as exc:
                last_err = str(exc)
        else:
            probe = subprocess.run(
                ["docker", "compose", "exec", "-T", service, "pg_isready", "-U", "postgres", "-d", "cwv2"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if probe.returncode == 0:
                return
            last_err = (probe.stderr or probe.stdout or "").strip()
            err_low = last_err.lower()
            if attempt >= 2 and (
                "failed to connect" in err_low
                or "cannot connect" in err_low
                or "is not running" in err_low
                or "no such service" in err_low
            ):
                break
        time.sleep(1.0)

    raise RuntimeError(
        f"Selected target (--backend {backend}) is not reachable: {last_err}\n"
        "Start local Postgres with `docker compose up -d`, or run offline previews with "
        "`python3 scripts/local_setup.py --preview-only` (Windows: `py -3.12 scripts/local_setup.py --preview-only`)."
    )


def run_loaders_into_postgres(dsn: str, *, include_demo: bool = False) -> dict[str, dict]:
    import psycopg
    from domains.cbo.loader import cbo_reports
    from domains.fda_recalls.loader import fda_recalls
    from engine.runtime.runner import LocalIngestContext

    cbo_zip = REPO_ROOT / "domains" / "cbo" / "tests" / "fixtures" / "cbo_reports" / "BILLSTATUS-119-hjres.zip"
    fda_sample = REPO_ROOT / "domains" / "fda_recalls" / "fixtures" / "openfda_drug_enforcement_sample.json"

    loaded: dict[str, dict] = {}
    with psycopg.connect(dsn, autocommit=False) as conn:
        cbo_ctx = LocalIngestContext(
            source="cbo_reports",
            conn=conn,
            source_url="https://www.govinfo.gov/bulkdata/BILLSTATUS/119/hjres/BILLSTATUS-119-hjres.zip",
            retrieved_at="2026-11-18T06:10:20Z",
        )
        loaded["cbo"] = cbo_reports.load(cbo_ctx, conn, [cbo_zip])

        fda_ctx = LocalIngestContext(
            source="fda_recalls",
            conn=conn,
            source_url="https://api.fda.gov/drug/enforcement.json",
            retrieved_at="2026-12-06T23:00:00Z",
        )
        loaded["fda_recalls"] = fda_recalls.load(fda_ctx, conn, [fda_sample])

        if include_demo:
            from domains.epa_echo.loader import epa_echo
            from domains.irs_990.loader import irs_990
            from domains.osha_inspections.loader import osha_inspections

            epa_sample = REPO_ROOT / "domains" / "epa_echo" / "fixtures" / "epa_echo_sample.json"
            osha_sample = REPO_ROOT / "domains" / "osha_inspections" / "fixtures" / "osha_inspections_sample.json"
            irs_sample = REPO_ROOT / "domains" / "irs_990" / "fixtures" / "irs_990_sample.json"

            epa_ctx = LocalIngestContext(
                source="epa_echo",
                conn=conn,
                source_url="https://echo.epa.gov/tools/web-services",
                retrieved_at="2026-12-15T12:00:00Z",
            )
            loaded["epa_echo"] = epa_echo.load(epa_ctx, conn, [epa_sample])

            osha_ctx = LocalIngestContext(
                source="osha_inspections",
                conn=conn,
                source_url="https://enforcedata.dol.gov/views/data_catalogs.php",
                retrieved_at="2026-12-15T12:00:00Z",
            )
            loaded["osha_inspections"] = osha_inspections.load(osha_ctx, conn, [osha_sample])

            irs_ctx = LocalIngestContext(
                source="irs_990",
                conn=conn,
                source_url="https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                retrieved_at="2026-12-15T12:00:00Z",
            )
            loaded["irs_990"] = irs_990.load(irs_ctx, conn, [irs_sample])
        conn.commit()
    return loaded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build offline agency previews or bootstrap local Postgres 17.")
    parser.add_argument("--preview-only", action="store_true", help="Build offline static HTML previews for verified public-domain packs (add --demo for fictional examples)")
    parser.add_argument("--demo", action="store_true", help="Include fictional demonstration packs (epa_echo, osha_inspections, irs_990, flagship demo)")
    parser.add_argument("--backend", choices=("docker", "psycopg"), default=None, help="Explicit DB backend (required unless --preview-only)")
    parser.add_argument("--dsn", default=DEFAULT_DSN, help="PostgreSQL DSN (used with --backend psycopg)")
    parser.add_argument("--service", default="cwv2-postgres", help="Compose service (used with --backend docker)")
    args = parser.parse_args(argv)

    if args.preview_only:
        results = build_all_previews(dsn=None, include_demo=args.demo)
        fictional_domains = {"epa_echo", "osha_inspections", "irs_990", "investigation:bill_lobbying_pac"}
        for r in results:
            is_fictional = (
                bool(r.get("is_fictional_sample"))
                or r.get("data_origin") == "fictional_example"
                or r.get("domain") in fictional_domains
            )
            label = "fictional demonstration record(s)" if is_fictional else "verified public-domain record(s)"
            print(f"[preview-only] {r['domain']}: {r['record_count']} {label} -> {r['index_path']}")
        return 0

    if not args.backend:
        print(
            "ERROR: Specify either `--preview-only` (offline, no Docker) or an explicit database target "
            "`--backend psycopg` / `--backend docker`.",
            file=sys.stderr,
        )
        return 2

    try:
        wait_for_target(backend=args.backend, dsn=args.dsn, service=args.service)
        if args.backend == "docker":
            mig = apply_migrations_docker(service=args.service, verify=True)
            print(f"[1/2] Migrations & invariants (docker): {mig['applied']} applied, {mig['skipped']} skipped")
            results = build_all_previews(dsn=None, include_demo=args.demo)
            for r in results:
                print(f"[2/2] {r['domain']} static preview -> {r['index_path']}")
        else:
            mig = apply_migrations_psycopg(dsn=args.dsn, verify=True)
            print(f"[1/3] Migrations & invariants (psycopg): {mig['applied']} applied, {mig['skipped']} skipped")
            loaded = run_loaders_into_postgres(args.dsn, include_demo=args.demo)
            print(f"[2/3] Real loaders ran through engine/runtime: {loaded}")
            results = build_all_previews(dsn=args.dsn, include_demo=args.demo)
            for r in results:
                print(f"[3/3] {r['domain']} static preview from Postgres -> {r['index_path']}")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
