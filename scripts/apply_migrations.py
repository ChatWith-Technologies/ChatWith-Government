#!/usr/bin/env python3
"""Hardened, idempotent PostgreSQL 17 migration runner for engine/db/migrations/*.sql.

Safety guarantees:
  - Explicit single target (`--backend docker` OR `--backend psycopg --dsn ...`); NEVER silently switches targets.
  - Explicit UTF-8 encoding everywhere (safe on stock Windows cp1252 without PYTHONUTF8=1).
  - Strict filename validation (`^[0-9]{4}_[a-z0-9_]+\\.sql$`) and duplicate-version rejection.
  - PostgreSQL advisory lock (`pg_advisory_lock`) prevents concurrent migration races.
  - SHA-256 checksum recorded in `public.schema_migrations`; fails closed if an applied migration was altered.
  - Keeps `cw_owner`, `cw_ingest`, `cw_reader`, `cw_review` strictly NOLOGIN and runs `engine/db/verify/0001_public_invariants.sql`.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = REPO_ROOT / "engine" / "db" / "migrations"
VERIFY_DIR = REPO_ROOT / "engine" / "db" / "verify"
MIGRATION_NAME_RE = re.compile(r"^([0-9]{4})_[a-z0-9_]+\.sql$")
ADVISORY_LOCK_ID = 72819401
LOCAL_HOSTS = frozenset({"", "127.0.0.1", "localhost", "::1"})
DEV_PASSWORDS = ("local_dev_only_password", "ci_local_only_password")

DEFAULT_DSN = os.environ.get(
    "CWV2_DSN",
    "postgresql://postgres:local_dev_only_password@127.0.0.1:54329/cwv2",
)


def validate_dsn_host_safety(dsn: str) -> None:
    """Refuse to use published local/CI dev passwords against any non-loopback host."""
    if not any(pw in dsn for pw in DEV_PASSWORDS):
        return
    host = ""
    if "://" in dsn:
        host = (urlparse(dsn).hostname or "").strip().lower()
    else:
        m = re.search(r"(?:^|\s)host\s*=\s*([^\s]+)", dsn, flags=re.IGNORECASE)
        if m:
            host = m.group(1).strip("'\"").lower()
    if host not in LOCAL_HOSTS:
        raise ValueError(
            f"Refusing to connect to non-local host {host!r} with a published local/CI dev password"
        )


def list_validated_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[tuple[str, str, Path]]:
    """Return sorted [(version, sha256, path), ...]; fails closed on invalid or duplicate versions."""
    seen: dict[str, Path] = {}
    out: list[tuple[str, str, Path]] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        m = MIGRATION_NAME_RE.fullmatch(path.name)
        if not m:
            raise ValueError(f"Invalid migration filename (must match NNNN_name.sql): {path.name}")
        ver = m.group(1)
        if ver in seen:
            raise ValueError(f"Duplicate migration version {ver}: {seen[ver].name} and {path.name}")
        seen[ver] = path
        up_sql = extract_up_sql(path)
        checksum = hashlib.sha256(up_sql.encode("utf-8")).hexdigest()
        out.append((ver, checksum, path))
    if not out:
        raise ValueError(f"No migrations found in {migrations_dir}")
    return out


def extract_up_sql(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text.split("-- migrate:down", 1)[0]


def migration_version(path: Path) -> str:
    m = MIGRATION_NAME_RE.fullmatch(path.name)
    if not m:
        raise ValueError(f"Invalid migration filename: {path.name}")
    return m.group(1)


def _run_docker_compose_psql(sql: str, *, service: str = "cwv2-postgres") -> str:
    res = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            service,
            "psql",
            "-X",
            "-q",
            "-t",
            "-A",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "cwv2",
        ],
        cwd=REPO_ROOT,
        input=sql,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"psql failed via `docker compose exec -T {service}`:\n{res.stderr.strip()}")
    return res.stdout.strip()


def apply_migrations_docker(*, service: str = "cwv2-postgres", verify: bool = True) -> dict[str, int]:
    migrations = list_validated_migrations()
    _run_docker_compose_psql(
        f"SELECT pg_advisory_lock({ADVISORY_LOCK_ID});"
        "CREATE TABLE IF NOT EXISTS public.schema_migrations ("
        "version text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now());",
        service=service,
    )
    existing_raw = _run_docker_compose_psql(
        "SELECT version || ':' || sha256 FROM public.schema_migrations ORDER BY version;",
        service=service,
    )
    applied: dict[str, str] = {}
    for line in existing_raw.splitlines():
        if ":" in line:
            v, h = line.strip().split(":", 1)
            applied[v] = h

    newly_applied = 0
    for ver, checksum, path in migrations:
        if ver in applied:
            if applied[ver] != checksum:
                raise RuntimeError(
                    f"Migration checksum drift for version {ver} ({path.name}): "
                    f"db={applied[ver]} file={checksum}"
                )
            continue
        up_sql = extract_up_sql(path)
        wrapped = (
            "BEGIN;\n"
            f"SELECT pg_advisory_xact_lock({ADVISORY_LOCK_ID});\n"
            f"{up_sql}\n"
            f"INSERT INTO public.schema_migrations (version, sha256) VALUES ('{ver}', '{checksum}');\n"
            "COMMIT;\n"
        )
        _run_docker_compose_psql(wrapped, service=service)
        newly_applied += 1

    if verify:
        for vpath in sorted(VERIFY_DIR.glob("*.sql")):
            _run_docker_compose_psql(vpath.read_text(encoding="utf-8"), service=service)

    return {"total": len(migrations), "applied": newly_applied, "skipped": len(migrations) - newly_applied}


def apply_migrations_psycopg(*, dsn: str = DEFAULT_DSN, verify: bool = True) -> dict[str, int]:
    validate_dsn_host_safety(dsn)
    import psycopg

    migrations = list_validated_migrations()
    newly_applied = 0
    with psycopg.connect(dsn, autocommit=False) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_ID,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS public.schema_migrations ("
                "version text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            conn.commit()
            applied = {
                row[0]: row[1]
                for row in conn.execute("SELECT version, sha256 FROM public.schema_migrations").fetchall()
            }
            for ver, checksum, path in migrations:
                if ver in applied:
                    if applied[ver] != checksum:
                        raise RuntimeError(
                            f"Migration checksum drift for version {ver} ({path.name}): "
                            f"db={applied[ver]} file={checksum}"
                        )
                    continue
                up_sql = extract_up_sql(path)
                conn.execute(up_sql)
                conn.execute(
                    "INSERT INTO public.schema_migrations (version, sha256) VALUES (%s, %s)",
                    (ver, checksum),
                )
                conn.commit()
                newly_applied += 1

            if verify:
                for vpath in sorted(VERIFY_DIR.glob("*.sql")):
                    conn.execute(vpath.read_text(encoding="utf-8"))
                    conn.commit()
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_ID,))
            conn.commit()

    return {"total": len(migrations), "applied": newly_applied, "skipped": len(migrations) - newly_applied}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply engine/db/migrations/*.sql to a single explicit PostgreSQL 17 target.")
    parser.add_argument("--backend", choices=("docker", "psycopg"), required=True, help="Explicit DB backend (no silent fallback)")
    parser.add_argument("--dsn", default=DEFAULT_DSN, help="PostgreSQL DSN (used only with --backend psycopg)")
    parser.add_argument("--service", default="cwv2-postgres", help="Compose service name (used only with --backend docker)")
    parser.add_argument("--no-verify", action="store_true", help="Skip engine/db/verify/*.sql invariants")
    args = parser.parse_args(argv)

    try:
        if args.backend == "docker":
            result = apply_migrations_docker(service=args.service, verify=not args.no_verify)
        else:
            result = apply_migrations_psycopg(dsn=args.dsn, verify=not args.no_verify)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"Migrations complete ({args.backend}): {result['applied']} applied, "
        f"{result['skipped']} already present ({result['total']} total)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
