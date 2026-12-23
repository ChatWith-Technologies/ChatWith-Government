"""Fail-closed unit tests for domains/epa_echo loader and static preview."""

import json
import tempfile
import unittest
from pathlib import Path

from domains.epa_echo.loader import epa_echo
from domains.epa_echo.preview.build_preview import DEFAULT_FIXTURE, build_preview
from engine.runtime.runner import LocalIngestContext, MemoryIngestConn


class EpaEchoDomainTests(unittest.TestCase):
    def test_load_and_missing_penalties_never_zero(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="epa_echo",
            conn=conn,
            source_url="https://echo.epa.gov/tools/web-services",
            retrieved_at="2026-12-15T12:00:00Z",
        )
        counts = epa_echo.load(ctx, conn, [DEFAULT_FIXTURE])
        self.assertEqual(counts["facilities_loaded"], 3)
        unknown_row = next(r for r in conn.epa_rows if r["registry_id"] == "110000771904")
        self.assertIsNone(unknown_row["formal_actions_5yr"])
        self.assertIsNone(unknown_row["total_penalties_5yr_usd"])

    def test_witness_holds_on_vanished_facility_without_withdrawal(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="epa_echo",
            conn=conn,
            source_url="https://echo.epa.gov/tools/web-services",
            retrieved_at="2026-12-15T12:00:00Z",
        )
        epa_echo.load(ctx, conn, [DEFAULT_FIXTURE])
        original = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
        truncated = {"meta": original["meta"], "results": original["results"][:1]}

        with tempfile.TemporaryDirectory() as td:
            trunc_path = Path(td) / "trunc.json"
            trunc_path.write_text(json.dumps(truncated), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing snapshot replacement"):
                epa_echo.load(ctx, conn, [trunc_path])
            # Prior 3 rows stay intact via savepoint rollback
            self.assertEqual(len(conn.epa_rows), 3)

    def test_preview_renders_not_reported_instead_of_zero(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            summary = build_preview(out_dir=out)
            self.assertEqual(summary["record_count"], 3)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("Not reported in snapshot", html)
            self.assertTrue((out / "facilities" / "110000342101.html").is_file())


if __name__ == "__main__":
    unittest.main()
