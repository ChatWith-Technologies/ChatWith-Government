"""Deterministic tests for non-Congress domains/fda_recalls loader, runtime witness, and atomic preview."""

import json
import tempfile
import unittest
from pathlib import Path

from domains.fda_recalls.loader import fda_recalls as fda
from domains.fda_recalls.preview.build_preview import DEFAULT_FIXTURE, build_preview
from engine.runtime.runner import LocalIngestContext, MemoryIngestConn


class FdaRecallsTests(unittest.TestCase):
    def test_loads_real_openfda_sample_and_holds_unexplained_drops(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="fda_recalls",
            conn=conn,
            source_url="https://api.fda.gov/drug/enforcement.json",
            retrieved_at="2026-12-06T23:00:00Z",
        )
        fda.load(ctx, conn, [DEFAULT_FIXTURE])
        self.assertEqual(len(conn.fda_rows), 3)
        self.assertEqual(len(conn.blobs), 1)

        # Dropping a previously recorded recall without withdrawal evidence MUST HOLD and keep prior 3 rows
        with tempfile.TemporaryDirectory() as td:
            data = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
            dropped_id = data["results"].pop()["recall_number"]
            shrunk = Path(td) / "shrunk.json"
            shrunk.write_text(json.dumps(data), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "reviewed withdrawal evidence"):
                fda.load(ctx, conn, [shrunk])
            self.assertEqual(len(conn.fda_rows), 3)
            self.assertEqual(list(conn.runs.values())[-1]["status"], "held")

            # Explicit reviewed withdrawal allows clean replacement
            fda.load(ctx, conn, [shrunk], reviewed_withdrawals={dropped_id: "FDA terminated recall notice"})
            self.assertEqual(len(conn.fda_rows), 2)

    def test_rejects_format_drift_and_invalid_classification(self):
        with self.assertRaisesRegex(ValueError, "format drift"):
            fda.parse({"meta": {}, "items": []})
        data = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
        data["results"][0]["classification"] = "Class IV"
        with self.assertRaisesRegex(ValueError, "unexpected classification"):
            fda.parse(data)

    def test_builds_non_congress_preview_and_purges_stale_pages_on_rebuild(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            summary = build_preview(out_dir=out)
            self.assertEqual(summary["record_count"], 3)

            idx = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("No recall found in this snapshot", idx)
            self.assertIn("Do not rely on openFDA to make decisions regarding medical care", idx)
            # Zero Congress assumptions in non-Congress pack!
            self.assertNotIn("chatwithcongress.com", idx)
            self.assertNotIn("bill_id", idx)

            # Atomic rebuild removes stale detail page when a recall is dropped
            self.assertTrue((out / "recalls" / "D-0108-2027.html").exists())
            data = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
            data["results"] = [r for r in data["results"] if r["recall_number"] != "D-0108-2027"]
            trimmed = Path(td) / "trimmed.json"
            trimmed.write_text(json.dumps(data), encoding="utf-8")
            build_preview(out_dir=out, fixture_path=trimmed)
            self.assertFalse((out / "recalls" / "D-0108-2027.html").exists())
            self.assertTrue((out / "recalls" / "D-0189-2027.html").exists())


if __name__ == "__main__":
    unittest.main()
