"""Fail-closed unit tests for domains/irs_990 loader and static preview."""

import json
import tempfile
import unittest
from pathlib import Path

from domains.irs_990.loader import irs_990
from domains.irs_990.preview.build_preview import DEFAULT_FIXTURE, build_preview
from engine.runtime.runner import LocalIngestContext, MemoryIngestConn


class Irs990DomainTests(unittest.TestCase):
    def test_load_and_reject_schedule_b_donor_pii(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="irs_990",
            conn=conn,
            source_url="https://www.irs.gov/charities-non-profits/form-990-series-downloads",
            retrieved_at="2026-12-15T12:00:00Z",
        )
        counts = irs_990.load(ctx, conn, [DEFAULT_FIXTURE])
        self.assertEqual(counts["filings_loaded"], 3)
        pf_row = next(r for r in conn.irs_rows if r["ein"] == "47-3109822")
        self.assertIsNone(pf_row["total_expenses_usd"])

        bad = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
        bad["results"][0]["schedule_b_donors"] = ["Private Individual"]
        with self.assertRaisesRegex(ValueError, "forbidden individual donor PII"):
            irs_990.parse(bad)

    def test_witness_holds_on_vanished_filing(self):
        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source="irs_990",
            conn=conn,
            source_url="https://www.irs.gov/charities-non-profits/form-990-series-downloads",
            retrieved_at="2026-12-15T12:00:00Z",
        )
        irs_990.load(ctx, conn, [DEFAULT_FIXTURE])
        original = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
        truncated = {"meta": original["meta"], "results": original["results"][:1]}

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "trunc.json"
            p.write_text(json.dumps(truncated), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing snapshot replacement"):
                irs_990.load(ctx, conn, [p])
            self.assertEqual(len(conn.irs_rows), 3)

    def test_preview_renders_not_reported_for_missing_schedules(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            summary = build_preview(out_dir=out)
            self.assertEqual(summary["record_count"], 3)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("Not reported in snapshot", html)
            self.assertTrue((out / "filings" / "52-1842109-202512.html").is_file())


if __name__ == "__main__":
    unittest.main()
