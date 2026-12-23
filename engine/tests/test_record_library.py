"""Tests use in-memory responses and temporary local stores only."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dataclasses import replace

from app.workspace_state import LocalAppState
from sources.connectors import ConnectorResult, fetch_source, _public_rows


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = LocalAppState(Path(tmp.name), allow_demo=True)

    def test_examples_never_appear_in_official_results(self):
        report = self.app.index_all_offline_sources()
        self.assertEqual(report["indexed_sources"], 24)
        self.assertEqual(self.app.search_records("")["total_stored"], 0)
        self.assertGreater(self.app.search_records("aerospace", examples=True)["total_stored"], 25)
        self.assertTrue(self.app.search_records("aerospace", examples=True)["records"])
        self.assertEqual(self.app.search_records("---", examples=True)["records"], [])
        self.assertTrue(self.app.search_records("", examples=True)["more"])

    def test_reordering_and_revisions(self):
        idx = self.app.official_index
        rows = [{"document_number": "A-1", "title": "First"}, {"document_number": "B-2", "title": "Second"}]
        result = ConnectorResult("federal_register", "live_verified", False, "https://example.org/1", "2026-12-01", rows)
        idx.index_connector_result(result)
        moved = replace(result, records=rows[::-1], source_url="https://example.org/2")
        self.assertEqual(idx.index_connector_result(moved)["deduplicated"], 2)
        self.assertEqual(idx.search("A-1")[0]["source_url"], moved.source_url)
        amended = replace(moved, records=[dict(rows[0], title="Updated")], source_url="https://example.org/3")
        self.assertEqual(idx.index_connector_result(amended)["amended"], 1)
        self.assertEqual(idx.search("Updated")[0]["source_url"], amended.source_url)
        self.assertFalse(idx.search("First"))
        self.assertEqual(len(idx.amendment_history("federal_register", "A-1")), 1)

    def test_separate_refresh_failures_and_replay(self):
        success = ConnectorResult("federal_register", "live_verified", False, "", "2026-12-01",
                                  [{"document_number": "A-1", "title": "Notice"}])
        failure = ConnectorResult("fda_recalls", "live_unavailable", False, "", "2026-12-01", error="offline")
        with patch("app.workspace_state.fetch_source", side_effect=[success, failure,
                    replace(failure, source_id="federal_register"), failure]):
            self.assertEqual([d["received"] for d in self.app.refresh_official_records()["details"]], [1, None])
            self.app.refresh_official_records()
        self.assertEqual(len(self.app.search_records("notice")["records"]), 1)

    def test_omit_addresses_and_refuse_bad_agency_responses(self):
        r = {"recall_number": "X", "product_description": "Drug", "address_1": "omit", "address_2": "omit"}
        self.assertNotIn("omit", str(_public_rows("fda_recalls", {"results": [r]})))
        for response in [{}, {"results": [{}]}, {"results": [r, r]}]:
            with self.assertRaises(ValueError):
                _public_rows("fda_recalls", response)

    def test_estimate_identity_and_fixture_isolation(self):
        for r in fetch_source("cbo").records:
            self.assertIn(r["url"], r["record_id"])
        fetch_source("fec", allow_demo=True).records[0]["committee_name"] = "Mutated"
        self.assertNotEqual(fetch_source("fec", allow_demo=True).records[0]["committee_name"], "Mutated")
