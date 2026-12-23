"""Offline unit tests for squashed public baseline migrations, atomic publish, and strict Gate 1 & Gate 2 checks."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from engine.loaders.common import atomic_publish_dir, validate_sha256
from scripts.apply_migrations import (
    MIGRATIONS_DIR,
    VERIFY_DIR,
    extract_up_sql,
    list_validated_migrations,
    validate_dsn_host_safety,
)
from scripts.check_public_gates import gate1_domains, gate2_invariant_lints, gate2_secret_scan


class PublicBaselineAndGatesTests(unittest.TestCase):
    def test_squashed_baseline_migrations_are_clean_ascii_and_pending_approval(self):
        migs = list_validated_migrations(MIGRATIONS_DIR)
        versions = [v for v, _, _ in migs]
        self.assertEqual(versions, ["0001", "0002", "0003", "0004", "0005", "0006", "0007"])
        for ver, checksum, path in migs:
            validate_sha256(checksum, "migration_sha256")
            raw = path.read_text(encoding="utf-8")
            # Stock Windows cp1252 safety: baseline SQL stays pure ASCII
            self.assertTrue(all(ord(c) < 128 for c in raw), f"{path.name} contains non-ASCII")
            up = extract_up_sql(path)
            self.assertNotIn("forward-only migration: down is unsupported", up)
            # Forks must never inherit upstream approvals or LOGIN flags
            self.assertNotIn("UPDATE ingest.feature_policy", up)
            self.assertNotIn("ALTER ROLE cw_", up)

        inv = (VERIFY_DIR / "0001_public_invariants.sql").read_text(encoding="utf-8")
        self.assertIn("rolcanlogin", inv)
        self.assertIn("pending_approval", inv)

    def test_migration_runner_rejects_duplicate_and_invalid_versions(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "0001_a.sql").write_text("-- migrate:up\nSELECT 1;\n", encoding="utf-8")
            (d / "0001_b.sql").write_text("-- migrate:up\nSELECT 2;\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate migration version"):
                list_validated_migrations(d)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "bad-name.sql").write_text("-- migrate:up\nSELECT 1;\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid migration filename"):
                list_validated_migrations(d)

    def test_atomic_publish_purges_stale_files_and_aborts_on_missing_index(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            out.mkdir()
            (out / "stale.html").write_text("old", encoding="utf-8")

            atomic_publish_dir(out, lambda s: (s / "index.html").write_text("new", encoding="utf-8"))
            self.assertFalse((out / "stale.html").exists())
            self.assertEqual((out / "index.html").read_text(encoding="utf-8"), "new")

            with self.assertRaisesRegex(RuntimeError, "missing required output"):
                atomic_publish_dir(out, lambda s: (s / "other.html").write_text("x", encoding="utf-8"))
            # Previous good output stays intact when staged build fails verification
            self.assertEqual((out / "index.html").read_text(encoding="utf-8"), "new")

    def test_gate1_rejects_unverified_template_copy_and_blank_verified_date(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "domains" / "_template").mkdir(parents=True)
            (root / "domains" / "_template" / "SOURCE_LICENSE.yaml").write_text("UNVERIFIED_REQUIRED\n", encoding="utf-8")
            bad = root / "domains" / "bad_pack"
            bad.mkdir(parents=True)
            (bad / "domain.yaml").write_text("slug: bad_pack\n", encoding="utf-8")
            (bad / "SOURCE_LICENSE.yaml").write_text(
                "# redistribution_allowed: true\nredistribution_allowed: false\n"
                "# contains_individual_pii: false\ncontains_individual_pii: true\nverified_date:\n",
                encoding="utf-8",
            )
            errs = gate1_domains(root)
            self.assertTrue(any("redistribution_allowed" in e for e in errs), errs)
            self.assertTrue(any("contains_individual_pii" in e for e in errs), errs)
            self.assertTrue(any("verified_date" in e for e in errs), errs)
            self.assertTrue(any("terms_url" in e for e in errs), errs)
            self.assertTrue(any("missing or blank required field `loader_module`" in e for e in errs), errs)

    def test_migration_runner_refuses_dev_password_on_non_local_host(self):
        pw = "local_dev_only_" + "password"
        ci_pw = "ci_local_only_" + "password"
        scheme = "postgresql://"
        validate_dsn_host_safety(scheme + f"postgres:{pw}@127.0.0.1:54329/cwv2")
        validate_dsn_host_safety(scheme + f"postgres:{ci_pw}@localhost:5432/cwv2")
        with self.assertRaisesRegex(ValueError, "non-local host"):
            validate_dsn_host_safety(scheme + f"postgres:{pw}@db.example.com:5432/cwv2")
        with self.assertRaisesRegex(ValueError, "non-local host"):
            validate_dsn_host_safety(f"host=db.example.com user=postgres password={pw} dbname=cwv2")

    def test_gate2_catches_planted_leaks_in_text_filenames_and_zips(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Assemble test fixtures dynamically so static scanners never self-match this test file.
            cgnat_ip = ".".join(["100", "69", "84", "5"])
            approval_ref = "-".join(["owner", "delegate", "2026", "11", "28"]) + ":foo"
            fake_key = "sk-" + "1234567890" + "abcdefghij1234"
            ssh_root = "root@" + "internal-host.example"
            task_path = ".task" + "s/active/plan.md"

            (root / "a.txt").write_text(f"host={cgnat_ip}", encoding="utf-8")
            (root / "b.txt").write_text(f"ref={approval_ref}", encoding="utf-8")
            (root / "c.txt").write_text(f"key={fake_key}", encoding="utf-8")
            (root / "d.txt").write_text(f"ssh {ssh_root}", encoding="utf-8")
            (root / "secret.pem").write_text("not empty", encoding="utf-8")
            with zipfile.ZipFile(root / "sample.zip", "w") as zf:
                zf.writestr("inner.xml", f"<note>{task_path}</note>")

            errs = gate2_secret_scan(root)
            joined = "\n".join(errs)
            self.assertIn("Tailscale CGNAT IP", joined)
            self.assertIn("Internal owner approval ref", joined)
            self.assertIn("API Secret Key", joined)
            self.assertIn("SSH root target reference", joined)
            self.assertIn("FILENAME LEAK", joined)
            self.assertIn("sample.zip::inner.xml", joined)

    def test_gate2_invariant_lints_catch_llm_wrapper_and_coalesce_zero_sql(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "domains" / "bad" / "loader").mkdir(parents=True)
            (root / "domains" / "bad" / "loader" / "x.py").write_text("import openai\n", encoding="utf-8")
            (root / "engine" / "db" / "migrations").mkdir(parents=True)
            (root / "engine" / "db" / "migrations" / "0009_bad.sql").write_text(
                "SELECT COALESCE(award_amount, 0) FROM t;\n", encoding="utf-8"
            )
            errs = "\n".join(gate2_invariant_lints(root))
            self.assertIn("ANTI-WRAPPER LINT", errs)
            self.assertIn("MISSING-IS-NEVER-ZERO SQL LINT", errs)


if __name__ == "__main__":
    unittest.main()
