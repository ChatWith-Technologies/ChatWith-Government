"""Contract tests with synthetic records. No network or hosted account required."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from investigations.bill_graph import MAX_BYTES, bill_url, fetch, project, run
from investigations.bill_report import render


BILL = "119-hr-1"
CLIENT = "lobbying:12:34"
PAC = "pac:C12345678"
FORM = "abc11111-1234-4567-8910-abc123456789"
LD = f"https://lda.gov/filings/public/filing/{FORM}/print/"
CONTRIBUTION = LD.replace("/filing/", "/contribution/")


class BillGraphTests(unittest.TestCase):
    def setUp(self):
        center = {"id": "bill:" + BILL, "kind": "bill", "label": "A bill", "source_url": bill_url(BILL)}
        self.mention = {"source": CLIENT, "target": center["id"], "type": "NAMED_IN_LD2",
                        "state": "verified", "attributes": {"filing_uuid": FORM}, "source_url": LD}
        self.link = {"source": CLIENT, "target": PAC, "type": "LINKED_PAC", "state": "verified",
                     "attributes": {"review_class": "A_LD203_PACNAME", "ld203_filing_uuid": FORM},
                     "source_url": CONTRIBUTION}
        self.data = {
            "center": center, "released_panels": ["lobby_pacs", "lobbying"], "held_panels": [],
            "nodes": [center, {"id": CLIENT, "kind": "lobbying", "label": "Sample <script>bad()</script>"},
                      {"id": PAC, "kind": "pac", "label": "Sample PAC"}],
            "edges": [self.link, self.mention],
            "stats": {"node_count": 3, "edge_count": 2, "truncated": False},
        }

    def raw(self):
        self.data["stats"]["edge_count"] = len(self.data["edges"])
        return json.dumps({"data": self.data, "schema": "chatwith.public-api.v1",
                           "retrieved_at": "2026-12-21T12:00:00Z", "coverage": {"complete": True}}).encode()

    def test_order_deduplication_and_unknown_date(self):
        self.data["edges"] *= 2
        r = project(BILL, self.raw())
        self.assertEqual(len(r["records"][0]["pacs"]), 1)
        self.assertEqual(r["graph"]["counts"]["confirmed_edges"], 2)
        self.assertTrue(all(e["valid_from"] is None for e in r["graph"]["edges"]))
        self.assertNotIn("<script>bad", render(r))
        self.assertNotIn("$0", render(r))

    def test_legacy_contribution_path_only_with_matching_id(self):
        self.link["source_url"] = LD
        result = project(BILL, self.raw())
        self.assertEqual(result["corrected_urls"], 1)
        self.assertEqual(result["records"][0]["pacs"][0]["url"], CONTRIBUTION)
        self.link["source_url"] = LD.replace("abc", "bac")
        self.assertFalse(project(BILL, self.raw())["records"][0]["pacs"])

    def test_form_one(self):
        self.link.update(attributes={"review_class": "B_FEC_F1_SELF_FILED_STATE"},
                         source_url="https://www.fec.gov/data/committee/C12345678/")
        self.assertIn("Form 1", render(project(BILL, self.raw())))

    def test_untrusted_and_disconnected_sources(self):
        for change in ({"source_url": "https://example.invalid/"}, {"state": "possible"},
                       {"target": "bill:119-s-1"}, {"disputed": True}):
            self.data["edges"] = [self.link, {**self.mention, **change}]
            r = project(BILL, self.raw())
            self.assertEqual(r["graph"]["counts"]["edges"], 0)
            self.assertTrue(r["warnings"])

    def test_client_alias_does_not_hide_a_challenge(self):
        self.data["nodes"][1]["id"] = "lobbying:12-34"
        self.mention["source"] = "lobbying:12-34"
        self.link["source"] = "lobbying:12-34"
        result = project(BILL, self.raw())
        self.assertEqual(result["records"][0]["id"], CLIENT)
        self.assertEqual(len(result["records"][0]["pacs"]), 1)
        self.data["edges"].append({**self.link, "source": CLIENT, "disputed": True})
        self.assertFalse(project(BILL, self.raw())["records"][0]["pacs"])

    def test_challenge_overrides_verified_copy(self):
        self.data["edges"].append({**self.link, "disputed": True})
        self.assertFalse(project(BILL, self.raw())["records"][0]["pacs"])

    def test_held_and_limited(self):
        self.data["held_panels"] = ["lobby_pacs"]
        self.data["stats"]["truncated"] = True
        r = project(BILL, self.raw())
        self.assertIn("Partial results", render(r))
        self.assertFalse(r["records"][0]["pacs"])

    def test_empty_and_missing_differ(self):
        self.data["edges"] = []
        self.assertIn("No matching filings", render(project(BILL, self.raw())))
        self.data["released_panels"] = []
        self.assertIn("unavailable", render(project(BILL, self.raw())))

    def test_bound_and_bill_mismatch(self):
        with self.assertRaises(ValueError):
            project(BILL, b" " * (MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            project("119-s-5", self.raw())
        with patch("investigations.bill_graph.build_opener") as opener:
            with self.assertRaises(ValueError):
                fetch("119-hr-1&note=private")
            opener.assert_not_called()

    def test_replay_has_no_network_or_overwrite(self):
        with tempfile.TemporaryDirectory() as temp, patch("investigations.bill_graph.fetch") as live:
            snapshot = Path(temp) / "sample.json"
            snapshot.write_bytes(self.raw())
            output = Path(temp) / "review"
            report = run(BILL, output, snapshot)
            self.assertEqual(report["graph"]["counts"]["confirmed_edges"], 0)
            self.assertEqual((output / "response.json").read_bytes(), snapshot.read_bytes())
            with self.assertRaises(FileExistsError):
                run(BILL, output, None)
            live.assert_not_called()
