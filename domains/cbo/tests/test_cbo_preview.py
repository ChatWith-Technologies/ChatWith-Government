"""Deterministic tests for domains/cbo static HTML preview builder, policy rules, and atomic rebuilds."""

import json
import tempfile
import unittest
from pathlib import Path

from domains.cbo.preview.build_preview import DEFAULT_FIXTURE, build_preview, validate_estimate


class CboPreviewTests(unittest.TestCase):
    def test_builds_static_preview_with_verified_records_and_snapshot_absence_wording(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            summary = build_preview(out_dir=out)

            self.assertEqual(summary["record_count"], 5)
            self.assertTrue((out / "index.html").exists())
            self.assertTrue((out / "methodology.html").exists())
            self.assertTrue((out / "assets" / "reader.css").exists())
            self.assertTrue((out / "assets" / "reader.js").exists())
            self.assertTrue((out / "estimates" / "119-hjres-1.html").exists())
            self.assertTrue((out / "estimates" / "119-hr-3633.html").exists())

            index_html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("Congressional Budget Office", index_html)
            # Verified exact CBO publication URLs (H.R. 3633 -> 61542, H.J. Res. 1 -> 62597)
            self.assertIn("https://www.cbo.gov/publication/61542", index_html)
            self.assertIn("https://www.cbo.gov/publication/62597", index_html)
            self.assertIn("No estimate found in this snapshot", index_html)
            self.assertIn("never means $0", index_html)
            # Zero internal approval references leaked into public HTML/JSON
            self.assertNotIn("owner-delegate", index_html)

            detail_html = (out / "estimates" / "119-hjres-1.html").read_text(encoding="utf-8")
            self.assertIn("budget_figures: false", detail_html)
            self.assertIn("Supreme Court of the United States be composed of nine justices", detail_html)
            self.assertNotIn("owner-delegate", detail_html)

            data = json.loads((out / "estimates.json").read_text(encoding="utf-8"))
            self.assertNotIn("approval_ref", data)
            self.assertEqual(len(data["estimates"]), 5)

    def test_atomic_rebuild_removes_stale_detail_pages(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dist"
            build_preview(out_dir=out)
            self.assertTrue((out / "estimates" / "119-s-5765.html").exists())

            # Rebuild with 119-s-5765 removed — stale page MUST be gone!
            data = json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))
            data["estimates"] = [e for e in data["estimates"] if e["bill_id"] != "119-s-5765"]
            trimmed = Path(td) / "trimmed.json"
            trimmed.write_text(json.dumps(data), encoding="utf-8")

            build_preview(out_dir=out, fixture_path=trimmed)
            self.assertFalse((out / "estimates" / "119-s-5765.html").exists())
            self.assertTrue((out / "estimates" / "119-hr-3633.html").exists())

    def test_rejects_non_cbo_url_and_synthesized_budget_figures(self):
        valid = {
            "bill_id": "119-hr-1",
            "ordinal": 1,
            "published_at": "2026-07-01T12:00:00Z",
            "title": "H.R. 1, Example Act",
            "description": "As ordered reported by committee",
            "url": "https://www.cbo.gov/publication/99999",
            "blob_sha256": "a" * 64,
            "locator": "BILLSTATUS-119hr1.xml#/billStatus/bill/cboCostEstimates/item[1]",
        }
        self.assertEqual(validate_estimate(valid)["bill_label"], "H.R. 1")

        with self.assertRaisesRegex(ValueError, "cbo.gov"):
            validate_estimate(dict(valid, url="https://example.com/fake"))
        with self.assertRaisesRegex(ValueError, "budget_figures: false"):
            validate_estimate(dict(valid, estimated_cost="$500M"))
        with self.assertRaisesRegex(ValueError, "budget_figures: false"):
            validate_estimate(dict(valid, title="H.R. 1 costs $12 billion"))


if __name__ == "__main__":
    unittest.main()
