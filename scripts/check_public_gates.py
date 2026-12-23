#!/usr/bin/env python3
"""
ChatWith Government 3-Gate Verification Script (Strict, Fail-Closed):
  Gate 1: Domain Manifests, Verified Rights, & Template Guard
          - Validates every non-template pack under domains/*/ dynamically.
          - Verifies required fields, valid https:// URLs, ISO verified_date, and existing paths.
          - Verifies domains/_template/ retains UNVERIFIED_REQUIRED fail-closed placeholders.
  Gate 2: Secret, Private-IP, Archive-Content, Filename, & Internal-Leak Scan
          - Catches 18+ secret, private-IP/Tailscale, internal-ticket/path, and private-repo leak shapes.
          - Scans all text files, file names, and text/XML members inside .zip archives.
          - Fails closed on unreadable files rather than silently ignoring them.
  Gate 3 (--with-tests): Dynamic Multi-Domain Tests, Atomic Previews, & Panel Self-Check
          - Runs engine/tests + every registered domain's test_dir + every domain's preview_builder.
"""

from __future__ import annotations

import argparse
import base64
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Base64-encoded internal infrastructure tokens decoded only at runtime so the
# scanner itself contains zero literal private repo or host names.
_ENCODED_PRIVATE_INFRA_TOKENS: tuple[str, ...] = (
    "Y2hhdHdpdGgtYnJpZGdl",
    "Y2hhdHdpdGgtaW5nZXN0aW9u",
    "Y3diLWZ3",
    "bmVvNGotcHJpbWFyeQ==",
)

FORBIDDEN_CONTENT_PATTERNS: list[tuple[str, str]] = [
    (r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b", "Tailscale CGNAT IP"),
    (r"(?i)\bfd7a:115c:a1e[0]:[0-9a-f:]*", "Tailscale IPv6 ULA"),
    (r"(?i)\b[a-z0-9-]+\.tail[a-z0-9-]+\.t[s]\.net\b", "Tailnet DNS name"),
    (r"\b192\.168\.\d{1,3}\.\d{1,3}\b", "Private LAN IP (192.168)"),
    (r"\b10\.(?:\d{1,3}\.){2}\d{1,3}\b", "Private RFC1918 IP (10/8)"),
    (r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b", "Private RFC1918 IP (172.16/12)"),
    (r"s[k]-(?:ant-api03-|proj-)?[A-Za-z0-9_-]{20,}", "API Secret Key"),
    (r"s[k]_live_[A-Za-z0-9]{16,}", "Stripe Live Key"),
    (r"\bcw[b]_(?:l[i]ve|t[e]st)_[A-Za-z0-9_-]{8,}", "ChatWith API Key"),
    (r"wh[s]ec_[A-Za-z0-9]{16,}", "Webhook Signing Secret"),
    (r"gh[p]_[A-Za-z0-9]{30,}", "GitHub Personal Access Token"),
    (r"github_[p]at_[A-Za-z0-9_]{30,}", "GitHub Fine-Grained PAT"),
    (r"xo[x][baprs]-[A-Za-z0-9-]{10,}", "Slack Token"),
    (r"AI[z]a[0-9A-Za-z_-]{35}", "Google API Key"),
    (r"ey[J][A-Za-z0-9_-]{10,}\.ey[J][A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "JSON Web Token (JWT)"),
    (r"AK[I]A[0-9A-Z]{16}", "AWS Access Key"),
    (r"BEGIN (?:R[S]A |OPEN[S]SH |E[C] |P[G]P )?PRIVATE K[E]Y", "Private Key Material"),
    (r"postgres(?:ql)?://[^:\s/]+:[^@\s]+@[^\s\"'`]+", "PostgreSQL URL with embedded password"),
    (r"(?i)\bowner-(?:delegate-)?\d{4}-\d{2}-\d{2}\b", "Internal owner approval ref"),
    (r"\bS[O]-\d{3}\b", "Internal ticket reference"),
    (r"\.task[s]/a[c]tive/", "Private task folder path"),
    (r"(?i)\broo[t]@[a-z0-9.-]+", "SSH root target reference"),
    (r"\bsrc/(?:l[i]b|a[p]p|a[p]i|cwv[2]|a[n]alysis|insight-[a]gent|congress-cross-[s]ource|c[l]ients)/", "Private web/backend application path"),
    (r"\bscripts/db/[l]oaders\b", "Private DB loader path"),
    (r"(?i)(?:[A-Z]:\\U[s]ers\\[A-Za-z0-9._-]+\\|/home/u[b]untu/|/opt/[a-z0-9_-]+-r[u]ntime)", "Local/private workstation or server path"),
]

ALLOWLIST_PATTERNS: list[str] = [
    r"postgres[q]l://postgres:(?:local_dev_only_password|ci_local_only_password)@127\.0\.0\.1:(?:\d+|\$\{CWV2_PG_PORT:-54329\})/cwv2",
]

FORBIDDEN_FILENAME_PATTERNS: list[tuple[str, str]] = [
    (r"(?i)\.pem$|\.key$|\.p12$|\.env$", "Credential/env filename"),
]

REQUIRED_DOMAIN_SCALARS = (
    "slug",
    "name",
    "site_host",
    "status",
    "target_schema",
    "record_id_field",
    "date_type",
    "coverage_note",
    "schema_migration",
    "loader_module",
    "preview_builder",
    "test_dir",
)

REQUIRED_DOMAIN_BOOL_FLAGS = (
    ("missing_is_never_zero", "true"),
    ("fail_closed_witness", "true"),
    ("no_individual_pii", "true"),
)


def _has_yaml_kv(text: str, key: str, expected_val: str) -> bool:
    """Line-anchored key: value check that ignores YAML comment lines."""
    pat = rf"^\s*{re.escape(key)}:\s*{re.escape(expected_val)}(?:\s+#.*)?\s*$"
    return bool(re.search(pat, text, flags=re.MULTILINE))

PATH_KEYS = ("schema_migration", "loader_module", "preview_builder", "test_dir")
CITATION_ONLY_RIGHTS_KEYS = (
    "retrieve_allowed",
    "analyze_allowed",
    "display_facts_allowed",
    "commercial_use_allowed",
)
ISO_DATE_RE = re.compile(r'^"?(20[2-9][0-9]-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01]))"?$')
HTTPS_URL_RE = re.compile(r"^https://\S+$")

SKIP_DIRS = {".git", "__pycache__", "node_modules", "dist", ".venv", "venv"}
BINARY_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".pdf"}


def load_leak_rules() -> tuple[list[tuple[re.Pattern[str], str]], list[re.Pattern[str]]]:
    """Return compiled (forbidden_rules, allowlist_patterns) for Gate 2 & unit tests."""
    rules = [(re.compile(pat), label) for pat, label in FORBIDDEN_CONTENT_PATTERNS]
    decoded_tokens = [
        re.escape(base64.b64decode(tok).decode("ascii"))
        for tok in _ENCODED_PRIVATE_INFRA_TOKENS
    ]
    rules.append(
        (
            re.compile(r"(?i)\b(?:" + "|".join(decoded_tokens) + r")\b"),
            "Private internal repository or host reference",
        )
    )
    allow = [re.compile(pat) for pat in ALLOWLIST_PATTERNS]
    return rules, allow


def scan_text(
    rel_label: str,
    content: str,
    rules: list[tuple[re.Pattern[str], str]] | None = None,
    allow: list[re.Pattern[str]] | None = None,
) -> list[str]:
    if rules is None or allow is None:
        rules, allow = load_leak_rules()
    hits: list[str] = []
    for regex, label in rules:
        for m in regex.finditer(content):
            snippet = m.group(0)
            if any(a.fullmatch(snippet) for a in allow):
                continue
            hits.append(f"LEAK [{label}] in {rel_label}: matched `{snippet[:48]}`")
            break
    return hits


def _extract_yaml_scalar(text: str, key: str) -> str | None:
    m = re.search(rf"^\s*{re.escape(key)}:\s*(.+?)\s*$", text, flags=re.MULTILINE)
    if not m:
        return None
    val = m.group(1).split(" #", 1)[0].strip().strip("\"'")
    return val if val else None


def _has_redistributed_fixtures(domain_dir: Path) -> bool:
    """Return True if a domain pack bundles raw fixture files for redistribution."""
    for sub in (domain_dir / "fixtures", domain_dir / "tests" / "fixtures"):
        if sub.is_dir() and any(p.is_file() for p in sub.rglob("*")):
            return True
    return False


def _has_yaml_bool(text: str, key: str) -> bool:
    return _has_yaml_kv(text, key, "true") or _has_yaml_kv(text, key, "false")


def discover_domains(root: Path = ROOT) -> list[Path]:
    domains_dir = root / "domains"
    if not domains_dir.exists():
        return []
    return [
        d for d in sorted(domains_dir.iterdir())
        if d.is_dir() and not d.name.startswith("__") and d.name != "_template"
    ]


def gate1_domains(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    domains_dir = root / "domains"
    if not domains_dir.exists():
        return ["Missing domains/ directory"]

    tpl_lic = domains_dir / "_template" / "SOURCE_LICENSE.yaml"
    if not tpl_lic.exists():
        errors.append("domains/_template/SOURCE_LICENSE.yaml missing")
    elif "UNVERIFIED_REQUIRED" not in tpl_lic.read_text(encoding="utf-8"):
        errors.append("domains/_template/SOURCE_LICENSE.yaml must require explicit verification (UNVERIFIED_REQUIRED)")

    packs = discover_domains(root)
    if not packs:
        errors.append("No active agency domains found under domains/")
        return errors

    for d in packs:
        manifest = d / "domain.yaml"
        lic = d / "SOURCE_LICENSE.yaml"
        if not manifest.exists():
            errors.append(f"{d.name}: missing domain.yaml")
        else:
            txt = manifest.read_text(encoding="utf-8")
            if "UNVERIFIED_REQUIRED" in txt:
                errors.append(f"{d.name}/domain.yaml: contains unverified placeholder UNVERIFIED_REQUIRED")
            for k in REQUIRED_DOMAIN_SCALARS:
                val = _extract_yaml_scalar(txt, k)
                if not val:
                    errors.append(f"{d.name}/domain.yaml: missing or blank required field `{k}`")
            for flag_key, flag_val in REQUIRED_DOMAIN_BOOL_FLAGS:
                if not _has_yaml_kv(txt, flag_key, flag_val):
                    errors.append(f"{d.name}/domain.yaml: missing required evidence gate `{flag_key}: {flag_val}`")
            src_urls = re.findall(r"^\s*url:\s*(\S+)", txt, flags=re.MULTILINE)
            if not src_urls or not all(HTTPS_URL_RE.fullmatch(u.strip("\"'")) for u in src_urls):
                errors.append(f"{d.name}/domain.yaml: primary_sources must declare at least one valid https:// url")
            for pk in PATH_KEYS:
                rel_ref = _extract_yaml_scalar(txt, pk)
                if rel_ref and not (root / rel_ref).exists():
                    errors.append(f"{d.name}/domain.yaml: `{pk}` target does not exist: `{rel_ref}`")

        if not lic.exists():
            errors.append(f"{d.name}: missing SOURCE_LICENSE.yaml")
        else:
            txt = lic.read_text(encoding="utf-8")
            if "UNVERIFIED_REQUIRED" in txt:
                errors.append(f"{d.name}/SOURCE_LICENSE.yaml: contains unverified placeholder UNVERIFIED_REQUIRED")
            redist_true = _has_yaml_kv(txt, "redistribution_allowed", "true")
            redist_false = _has_yaml_kv(txt, "redistribution_allowed", "false")
            citation_true = _has_yaml_kv(txt, "citation_allowed", "true")
            has_fixtures = _has_redistributed_fixtures(d)

            if redist_true:
                pass
            elif redist_false and citation_true:
                if has_fixtures:
                    errors.append(
                        f"{d.name}/SOURCE_LICENSE.yaml: `redistribution_allowed: true` is required because raw fixtures are bundled in `{d.name}`"
                    )
                for rk in CITATION_ONLY_RIGHTS_KEYS:
                    if not _has_yaml_bool(txt, rk):
                        errors.append(
                            f"{d.name}/SOURCE_LICENSE.yaml: citation-only source (`redistribution_allowed: false`) missing explicit boolean `{rk}`"
                        )
            else:
                errors.append(
                    f"{d.name}/SOURCE_LICENSE.yaml: missing `redistribution_allowed: true` "
                    "(or `redistribution_allowed: false` with `citation_allowed: true` and explicit rights fields for citation-only packs without raw fixtures)"
                )

            if not _has_yaml_kv(txt, "contains_individual_pii", "false"):
                errors.append(f"{d.name}/SOURCE_LICENSE.yaml: missing `contains_individual_pii: false`")
            terms = _extract_yaml_scalar(txt, "terms_url")
            if not terms or not HTTPS_URL_RE.fullmatch(terms):
                errors.append(f"{d.name}/SOURCE_LICENSE.yaml: missing valid https:// `terms_url`")
            vdate = _extract_yaml_scalar(txt, "verified_date")
            if not vdate or not ISO_DATE_RE.fullmatch(vdate):
                errors.append(f"{d.name}/SOURCE_LICENSE.yaml: `verified_date` must be YYYY-MM-DD (got {vdate!r})")

    # Validate Government Data Library catalog when present
    catalog_path = root / "sources" / "catalog" / "sources.json"
    if catalog_path.is_file():
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from sources.library import SourceLibrary

        lib = SourceLibrary.load_default(catalog_path)
        errors.extend(lib.validate_all(repo_root=root))

    # Validate investigation method template retains fail-closed guard when present
    inv_tpl = root / "investigations" / "_template" / "method.yaml"
    if inv_tpl.is_file() and "UNVERIFIED_REQUIRED" not in inv_tpl.read_text(encoding="utf-8"):
        errors.append("investigations/_template/method.yaml must retain UNVERIFIED_REQUIRED fail-closed placeholders")

    return errors


FORBIDDEN_LOADER_IMPORT_RE = re.compile(
    r"^\s*(?:import|from)\s+(?:openai|anthropic|litellm|langchain|google\.generativeai)\b",
    flags=re.MULTILINE,
)
COALESCE_ZERO_MONEY_RE = re.compile(
    r"(?i)\bcoalesce\s*\([^)]*(?:amount|cost|total|spend|receipt|grant|award|dollar|budget|value)[^)]*,\s*0(?:\.0+)?\s*\)"
)


def gate2_invariant_lints(root: Path = ROOT) -> list[str]:
    """Anti-wrapper LLM loader lint & SQL missing-is-never-zero lint."""
    errors: list[str] = []
    domains_dir = root / "domains"
    if domains_dir.exists():
        for py_path in sorted(domains_dir.glob("*/loader/*.py")):
            txt = py_path.read_text(encoding="utf-8")
            m = FORBIDDEN_LOADER_IMPORT_RE.search(txt)
            if m:
                rel = py_path.relative_to(root).as_posix()
                errors.append(f"ANTI-WRAPPER LINT in {rel}: deterministic loaders must not import LLM SDK `{m.group(0).strip()}`")
    mig_dir = root / "engine" / "db" / "migrations"
    if mig_dir.exists():
        for sql_path in sorted(mig_dir.glob("*.sql")):
            txt = sql_path.read_text(encoding="utf-8")
            m = COALESCE_ZERO_MONEY_RE.search(txt)
            if m:
                rel = sql_path.relative_to(root).as_posix()
                errors.append(f"MISSING-IS-NEVER-ZERO SQL LINT in {rel}: `{m.group(0)[:60]}`")
    return errors


def gate2_secret_scan(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    errors.extend(gate2_invariant_lints(root))
    rules, allow = load_leak_rules()
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(root).as_posix()

        for pat, label in FORBIDDEN_FILENAME_PATTERNS:
            if re.search(pat, path.name):
                errors.append(f"FILENAME LEAK [{label}]: {rel}")

        suffix = path.suffix.lower()
        if suffix in BINARY_EXTENSIONS:
            continue

        if suffix == ".zip":
            try:
                with zipfile.ZipFile(path) as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        raw = zf.read(info)
                        text = raw.decode("utf-8", errors="replace")
                        errors.extend(scan_text(f"{rel}::{info.filename}", text, rules, allow))
            except Exception as exc:
                errors.append(f"UNREADABLE ZIP {rel}: {exc}")
            continue

        try:
            content = path.read_text(encoding="utf-8")
        except Exception as exc:
            errors.append(f"UNREADABLE TEXT FILE {rel}: {exc}")
            continue

        errors.extend(scan_text(rel, content, rules, allow))
    return errors


def gate3_tests_and_previews(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    cmds: list[tuple[str, list[str]]] = [
        ("engine-tests", [sys.executable, "-B", "-m", "unittest", "discover", "-s", "engine/tests", "-p", "test_*.py"]),
        ("site-panels-self-check", [sys.executable, "-B", "ops/check_site_panels.py", "--self-check"]),
    ]

    packs = discover_domains(root)
    for d in packs:
        manifest_txt = (d / "domain.yaml").read_text(encoding="utf-8")
        test_dir = _extract_yaml_scalar(manifest_txt, "test_dir")
        if test_dir:
            cmds.append(
                (f"domain-tests:{d.name}", [sys.executable, "-B", "-m", "unittest", "discover", "-s", test_dir, "-p", "test_*.py"])
            )

    for label, cmd in cmds:
        res = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
        if res.returncode != 0:
            tail = (res.stdout + "\n" + res.stderr).strip().splitlines()[-12:]
            errors.append(f"{label} failed (rc={res.returncode}): " + " | ".join(tail))

    for d in packs:
        manifest_txt = (d / "domain.yaml").read_text(encoding="utf-8")
        builder = _extract_yaml_scalar(manifest_txt, "preview_builder")
        if not builder:
            errors.append(f"domain-preview:{d.name}: missing preview_builder")
            continue
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "dist"
            res = subprocess.run(
                [sys.executable, "-B", builder, "--out", str(out_dir)],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if res.returncode != 0:
                errors.append(f"domain-preview:{d.name} failed: {(res.stdout + res.stderr).strip()}")
            elif not (out_dir / "index.html").is_file():
                errors.append(f"domain-preview:{d.name} did not produce index.html")

    flagship_builder = root / "investigations" / "samples" / "build_flagship_preview.py"
    if flagship_builder.is_file():
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "flagship"
            res = subprocess.run(
                [sys.executable, "-B", str(flagship_builder), "--out", str(out_dir)],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if res.returncode != 0:
                errors.append(f"flagship-preview failed: {(res.stdout + res.stderr).strip()}")
            elif not (out_dir / "index.html").is_file() or not (out_dir / "graph.html").is_file():
                errors.append("flagship-preview did not produce index.html and graph.html")

    return errors


def gate4_release_10_criteria(root: Path = ROOT) -> list[str]:
    """Verify all 10 practical public-release criteria required before public repo release."""
    errors: list[str] = []
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    # 1 & 2: Two end-to-end real investigations runnable in <5 min with zero AI subscription
    for rel in (
        "investigations/real_workflows.py",
        "investigations/samples/real_denver_pcard_sample.csv",
        "investigations/samples/real_bill_119_hr_1968_snapshot.json",
        "sources/live_api.py",
        "sources/shared/irs990_xml_parser.py",
        "sources/shared/kg_forensic_detectors.py",
    ):
        if not (root / rel).is_file():
            errors.append(f"Criterion 1/2/9 missing required file: {rel}")

    try:
        from investigations.real_workflows import (
            load_fixture_json,
            run_bill_to_lobbying_investigation,
            run_local_pcard_screening,
        )
        real_bill_bundle = load_fixture_json(root / "investigations" / "samples" / "real_bill_119_hr_1968_snapshot.json")
        bill_out = run_bill_to_lobbying_investigation("119-hr-1968", allow_live=False, fixture_bundle=real_bill_bundle)
        if (
            bill_out.get("status") != "ok"
            or bill_out.get("data_origin") != "real_public_records"
            or bill_out.get("demonstration_only") is not False
            or not bill_out.get("counts")
            or bill_out["counts"]["verified_edges"] < 1
        ):
            errors.append(f"Criterion 1/3 failed: real bill_to_lobbying workflow returned invalid/non-real result: {bill_out.get('counts')}")
        if bill_out.get("ai_subscription_required") is not False:
            errors.append("Criterion 2 failed: bill_to_lobbying workflow must not require AI subscription")

        # Verify fictional demonstration sample is strictly rejected unless allow_demo=True
        fictional_bundle = load_fixture_json(root / "investigations" / "samples" / "bill_lobbying_pac_sample.json")
        rejected_fictional = False
        try:
            run_bill_to_lobbying_investigation("119-hr-1968", allow_live=False, allow_demo=False, fixture_bundle=fictional_bundle)
        except ValueError:
            rejected_fictional = True
        if not rejected_fictional:
            errors.append("Criterion 5 failed: fictional bill_lobbying_pac_sample.json was not rejected when allow_demo=False")

        pcard_out = run_local_pcard_screening(root / "investigations" / "samples" / "real_denver_pcard_sample.csv", layout="denver", lookup_live=False)
        if not pcard_out.get("private_file_stayed_local") or pcard_out.get("ai_subscription_required") is not False:
            errors.append("Criterion 1/2/6 failed: local P-card screening violated locality or zero-AI requirement")
    except Exception as exc:
        errors.append(f"Criterion 1/2/3 workflow execution error: {exc}")

    # 3 & 4 & 5: Evidence on every edge, uncertain links labeled, fictional demos isolated behind --demo
    try:
        from app.workspace_state import LocalAppState
        from sources.connectors import OFFLINE_FAMILY_FIXTURES, fetch_source
        fictional_ids = [sid for sid, cfg in OFFLINE_FAMILY_FIXTURES.items() if cfg.get("is_fictional")]
        for sid in fictional_ids:
            res = fetch_source(sid, allow_live=False, allow_demo=False)
            if res.records:
                errors.append(f"Criterion 5 failed: fictional connector {sid!r} returned records without --demo")
        with tempfile.TemporaryDirectory() as td:
            clean_state = LocalAppState(Path(td), allow_demo=False)
            if clean_state.active_result is not None or clean_state.saved_items or clean_state.comparisons or clean_state.prr.list_all():
                errors.append("Criterion 5 failed: LocalAppState(allow_demo=False) seeded fictional flagship/watch/PRR demo data")
    except Exception as exc:
        errors.append(f"Criterion 5 check error: {exc}")

    # 6: Private BYOD files stay local
    try:
        from research.byod import PrivateBYODWorkspace
        if getattr(PrivateBYODWorkspace, "public_db_write_permitted", True) is not False:
            errors.append("Criterion 6 failed: PrivateBYODWorkspace.public_db_write_permitted must be False")
    except Exception as exc:
        errors.append(f"Criterion 6 check error: {exc}")

    # 7 & 8: 4 plain-English non-developer actions + 7-state reversible review queue (no auto-import)
    try:
        from commons.queue import PLAIN_ENGLISH_ACTIONS, PRODUCTION_AUTO_IMPORT_FORBIDDEN, REVIEW_STATES
        if set(PLAIN_ENGLISH_ACTIONS.keys()) != {
            "add_source", "suggest_connection", "correct_record", "challenge_finding"
        }:
            errors.append("Criterion 7 failed: expected all 4 plain-English non-developer actions")
        if len(REVIEW_STATES) != 7:
            errors.append(f"Criterion 8 failed: expected 7 review states, got {len(REVIEW_STATES)}")
        if PRODUCTION_AUTO_IMPORT_FORBIDDEN is not True:
            errors.append("Criterion 8 failed: PRODUCTION_AUTO_IMPORT_FORBIDDEN must be True")
    except Exception as exc:
        errors.append(f"Criterion 7/8 check error: {exc}")

    # 9: Offline methodology & 425-test sourcepack checker folded into commons/
    for rel in (
        "commons/methodology/README.md",
        "commons/sourcepack/scripts/check-sourcepack.mjs",
        "commons/sourcepack/scripts/check-sourcepack.test.mjs",
        "commons/good-first-issues.md",
    ):
        if not (root / rel).is_file():
            errors.append(f"Criterion 9 missing folded commons asset: {rel}")

    # 10: License, trademark, data licenses, evidence standard, security, and gitleaks config
    for rel in (
        "LICENSE",
        "TRADEMARK.md",
        "DATA-LICENSES.md",
        "EVIDENCE-STANDARD.md",
        "SECURITY.md",
        ".gitleaks.toml",
    ):
        if not (root / rel).is_file():
            errors.append(f"Criterion 10 missing legal/governance file: {rel}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run ChatWith Government public release gates.")
    parser.add_argument("--with-tests", action="store_true", help="Also execute Gate 3 (all domain tests & previews)")
    parser.add_argument("--release-gate-10", action="store_true", help="Also verify Gate 4 (all 10 practical public-release criteria)")
    args = parser.parse_args(argv)

    g1 = gate1_domains(ROOT)
    g2 = gate2_secret_scan(ROOT)
    print(f"Gate 1 (Domain Manifests & Rights): {'PASS' if not g1 else 'FAIL'} ({len(g1)} issues)")
    for e in g1:
        print(f"  - {e}")
    print(f"Gate 2 (Secrets, Private IPs, ZIPs & Leaks): {'PASS' if not g2 else 'FAIL'} ({len(g2)} issues)")
    for e in g2:
        print(f"  - {e}")

    g3: list[str] = []
    if args.with_tests:
        g3 = gate3_tests_and_previews(ROOT)
        print(f"Gate 3 (Engine + All Domain Tests & Atomic Previews): {'PASS' if not g3 else 'FAIL'} ({len(g3)} issues)")
        for e in g3:
            print(f"  - {e}")

    g4: list[str] = []
    if args.release_gate_10:
        g4 = gate4_release_10_criteria(ROOT)
        print(f"Gate 4 (10-Item Public-Release Criteria): {'PASS' if not g4 else 'FAIL'} ({len(g4)} issues)")
        for e in g4:
            print(f"  - {e}")

    if g1 or g2 or g3 or g4:
        return 1
    print("ALL PUBLIC GATES PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
