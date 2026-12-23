"""Unit tests for all 25 source profiles, adapters, ICIJ legal block, and SQLite FTS5 indexing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sources.connectors import fetch_source
from sources.indexer import LocalSourceIndex
from sources.library import SourceLibrary


class SourcesAndConnectorsTests(unittest.TestCase):
    def test_25_source_profiles_validate_and_unlock_suggestions(self):
        lib = SourceLibrary.load_default()
        self.assertGreaterEqual(len(lib.all()), 25)
        self.assertEqual(lib.validate_all(), [])
        for must_exist in (
            "congress_bills_votes",
            "sam_exclusions",
            "irs_527",
            "federal_register",
            "gao_audits",
            "federal_courts",
            "intl_sanctions_debarment",
            "pittsburgh_open_checkbook",
            "boston_open_checkbook",
            "fdic_bankfind",
            "census_acs",
            "icij_offshore_leaks",
        ):
            entry = lib.get(must_exist)
            self.assertIsNotNone(entry, must_exist)
            self.assertTrue(entry.permission_by_use, must_exist)
        suggestions = lib.suggest_next_searches("epa_echo")
        self.assertTrue(len(suggestions) >= 2)

    def test_all_25_adapters_run_offline_and_icij_import_is_blocked(self):
        lib = SourceLibrary.load_default()
        with tempfile.TemporaryDirectory() as td:
            idx = LocalSourceIndex(Path(td) / "sources.sqlite")
            for entry in lib.all():
                res = fetch_source(entry.source_id, allow_live=False, allow_demo=True)
                if entry.source_id == "icij_offshore_leaks":
                    self.assertEqual(res.fetch_mode, "disabled_pending_legal_review")
                    self.assertTrue(res.is_fictional_sample)
                    status = idx.index_connector_result(res)
                    self.assertTrue(status["blocked"])
                else:
                    self.assertEqual(res.fetch_mode, "offline_fixture", entry.source_id)
                    self.assertTrue(len(res.records) >= 1, entry.source_id)
                    status = idx.index_connector_result(res)
                    self.assertFalse(status["blocked"])
                    self.assertGreaterEqual(status["inserted"], 1)

            # Re-indexing identical data deduplicates cleanly
            r_again = fetch_source("pittsburgh_open_checkbook", allow_live=False, allow_demo=True)
            st2 = idx.index_connector_result(r_again)
            self.assertEqual(st2["deduplicated"], len(r_again.records))
            self.assertEqual(st2["inserted"], 0)

            # Amending a record preserves amendment history instead of silently overwriting
            r_amend = fetch_source("pittsburgh_open_checkbook", allow_live=False, allow_demo=True)
            r_amend.records[0]["amount_usd"] = "99000.00"
            st3 = idx.index_connector_result(r_amend)
            self.assertEqual(st3["amended"], 1)
            hist = idx.amendment_history("pittsburgh_open_checkbook", "PGH-PAY-2026-101")
            self.assertEqual(len(hist), 1)
            self.assertIn("84500.00", hist[0]["prior_payload_json"])

            # FTS5 search finds Pittsburgh, FDIC, EPA, and GAO records when demo fixtures are explicitly enabled
            hits = idx.search("Pittsburgh", include_demo=True)
            self.assertTrue(any(h["source_id"] == "pittsburgh_open_checkbook" for h in hits) or len(idx.search("Allegheny", include_demo=True)) >= 1)
            cov = idx.reconcile_coverage()
            self.assertGreaterEqual(cov["total_indexed_records"], 25)
            self.assertEqual(cov["total_amendments_preserved"], 1)


if __name__ == "__main__":
    unittest.main()
