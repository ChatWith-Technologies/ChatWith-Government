"""Fail-closed unit tests for domains/osha_inspections loader and static preview."""

import json
import tempfile
import unittest
from pathlib import Path

from domains.osha_inspections.loader import osha_inspections
from domains.osha_inspections.preview.build_preview import DEFAULT_FIXTURE, build_preview
from engine.runtime.runner import LocalIngestContext, MemoryIngestConn


class OshaInspectionsDomainTests(unittest.TestCase):
    def test_load_and_open_case_stays_null(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="osha_inspections",
            conn=conn,
            source_url="https://enforcedata.dol.gov/views/data_catalogs.php",
            retrieved_at="2026-12-15T12:00:00Z",
        )
        counts = osha_inspections.load(ctx, conn, [DEFAULT_FIXTURE])
        self.assertEqual(counts["inspections_loaded"], 3)
        open_row = next(r for r in conn.osha_rows if r["activity_nr"] == "1789412")
        self.assertIsNone(open_row["serious_violations"])
        self.assertIsNone(open_row["total_current_penalty_usd"])

    def test_witness_holds_when_activity_disappears(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="osha_inspections",
            conn=conn,
            source_url="https://enforcedata.dol.gov/views/data_catalogs.php",
            retrieved_at="2026-12-15T12:00:00Z",
        )
        osha_inspections.load(ctx, conn, [DEFAULT_FIXTURE])
        original = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
        truncated = {"meta": original["meta"], "results": original["results"][:1]}

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "trunc.json"
            p.write_text(json.dumps(truncated), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing snapshot replacement"):
                osha_inspections.load(ctx, conn, [p])
            self.assertEqual(len(conn.osha_rows), 3)

    def test_preview_renders_open_case_caveat(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            summary = build_preview(out_dir=out)
            self.assertEqual(summary["record_count"], 3)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("Open / Not reported in snapshot", html)
            self.assertTrue((out / "inspections" / "1742089.html").is_file())


if __name__ == "__main__":
    unittest.main()
