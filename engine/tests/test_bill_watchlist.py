"""Offline watchlist tests using saved public records and simulated client responses."""

import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, call, patch

from investigations.bill_watchlist import diff_bills, load_watchlist, sync_watchlist, write_csv

ROOT = Path(__file__).resolve().parents[2]
WATCHLIST = ROOT / "investigations/watchlists/ai_legislation_watchlist.json"
SAMPLE = ROOT / "investigations/samples/real_bill_119_hr_1968_snapshot.json"
IDS = ["119-s-5953", "119-hr-11301", "119-s-2938"]
URL = "https://www.congress.gov/bill/119th-congress/house-bill/1968"


class BillWatchlistTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.watchlist = load_watchlist(WATCHLIST, [])

    def test_seed_and_order(self):
        watchlist = load_watchlist(WATCHLIST, ["bill:119-S-5953", "119-hr-1", "119-hr-1"])
        self.assertEqual(list(watchlist["bills"]), IDS + ["119-hr-1"])
        self.assertEqual(list(watchlist["bills"].values()), [
            "Frontier Model Visibility Act", "TRACE Act", "Artificial Intelligence Risk Evaluation Act of 2025", None,
        ])
        with self.assertRaises(ValueError):
            load_watchlist(None, [])

    def test_live_client_contract_and_gaps(self):
        client = Mock(base_url="https://chatwithcongress.com")
        client.get_entity.side_effect = [
            {"status": "not_found", "http_status": 404, "data": None},
            TimeoutError("transport detail"),
            {"status": "ok", "data": {"data": {"entity_id": "bill:119-s-2938",
                                                "record": {"title": "Test title"}}}},
        ]
        snapshot = sync_watchlist(self.watchlist, api_client=client)
        self.assertEqual(client.get_entity.call_args_list, [call("bill:" + key) for key in IDS])
        self.assertEqual(snapshot["source_api_base"], client.base_url)
        missing, error, found = snapshot["bills"]
        self.assertEqual(missing["lookup_status"], "not_found")
        self.assertEqual(missing["short_name"], "Frontier Model Visibility Act")
        self.assertEqual(missing["watchlist_name"], self.watchlist["name"])
        self.assertEqual(error["lookup_status"], "error")
        self.assertNotIn("transport detail", json.dumps(snapshot))
        for row in (missing, error):
            self.assertTrue(row["coverage_gap"])
            self.assertEqual(row["official_citations"], [])
            for field in ("title", "latest_action", "latest_action_date"):
                self.assertIsNone(row[field])
        self.assertEqual(found["title"], "Test title")
        self.assertIsNone(found["latest_action_date"])

    @patch("investigations.bill_watchlist.LiveCongressApiClient")
    def test_offline_missing_and_mismatched_identity(self, client):
        fixture = {"entities": {IDS[0]: self.sample["entity"], IDS[1]: {"status": "not_found"}}}
        rows = sync_watchlist(self.watchlist, fixture_bundle=fixture)["bills"]
        client.assert_not_called()
        self.assertEqual([r["lookup_status"] for r in rows], ["error", "not_found", "offline_missing"])
        for row in rows:
            self.assertTrue(row["coverage_gap"])
            self.assertIsNone(row["title"])

    def test_reject_fictional_replay_and_previous(self):
        for marker in ({"sample_only": True}, {"sha256": "a" * 64}, {"data_origin": "fictional_example"}):
            with self.assertRaises(ValueError):
                sync_watchlist(self.watchlist, fixture_bundle={**self.sample, **marker})
            with self.assertRaises(ValueError):
                sync_watchlist(self.watchlist, previous={"bills": [], **marker})

    def test_diff_and_csv(self):
        entity = self.sample["entity"]
        record = entity["data"]["record"]
        record["title"] = 'Test, "quoted" — bill'
        record["latest_action_text"] = "First line\nSecond line"
        gpo = "https://www.govinfo.gov/app/details/BILLS-119hr1968enr"
        record["citations"].extend([gpo, "http://congress.gov/", "https://congress.gov.example.org/"])
        watchlist = load_watchlist(None, ["119-hr-1968", *IDS])
        baseline = sync_watchlist(watchlist, fixture_bundle=self.sample)
        old = dict(baseline["bills"][0], title="Old", latest_action="Introduced",
                   latest_action_date="2025-03-10", official_citations=[])
        previous = {"bills": [old, dict(baseline["bills"][1], lookup_status="not_found"),
                              dict(baseline["bills"][2], retrieved_at="earlier"), {"bill_id": "119-s-1"}]}
        snapshot = sync_watchlist(watchlist, fixture_bundle=self.sample, previous=previous)
        diff = snapshot["diff"]
        self.assertTrue(diff["has_changes"])
        self.assertEqual(diff["added_bills"], [IDS[2]])
        self.assertEqual(diff["removed_bills"], ["119-s-1"])
        self.assertEqual(diff["unchanged_count"], 1)
        first, second = diff["changed_bills"]
        fields = ["title", "latest_action", "latest_action_date", "official_citations"]
        self.assertEqual(first["changes"], [
            {"field": field, "before": old[field], "after": snapshot["bills"][0][field]} for field in fields
        ])
        self.assertEqual(second, {"bill_id": IDS[0], "changes": [
            {"field": "lookup_status", "before": "not_found", "after": "offline_missing"},
        ]})
        self.assertFalse(diff_bills(snapshot["bills"], baseline)["has_changes"])
        path = self.folder / "out.csv"
        write_csv(snapshot, path)
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], [
            "bill_id", "short_name", "lookup_status", "title", "latest_action", "latest_action_date",
            "official_citations", "retrieved_at", "coverage_gap", "changed_fields",
            "data_origin", "record_sha256", "source_version", "claim_type",
        ])
        self.assertEqual(rows[1], [
            "119-hr-1968", "", "found", record["title"], record["latest_action_text"], "2025-03-15",
            URL + ";" + gpo, entity["retrieved_at"], "", ";".join(fields),
            "official_record", hashlib.sha256(json.dumps(
                record, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()).hexdigest(), entity["version"], "record",
        ])
        self.assertEqual(rows[2], [
            IDS[0], "", "offline_missing", "", "", "", "", "",
            "Bill absent from offline fixture.", "lookup_status", "official_record", "", "", "",
        ])

    def test_both_commands_and_snapshot(self):
        path = self.folder / "snapshot.json"
        csv_path = self.folder / "snapshot.csv"
        args = ["--watchlist", str(WATCHLIST), "--bill", "119-hr-1968", "--offline-fixture", str(SAMPLE)]
        subprocess.run([sys.executable, str(ROOT / "scripts/sync_bill_watchlist.py"), *args,
                        "--json-out", str(path), "--csv-out", str(csv_path)], check=True, cwd=self.folder)
        self.assertTrue(csv_path.is_file())
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(snapshot), {
            "data_origin", "schema_version", "generated_at", "source_api_base", "watchlist", "summary",
            "bills", "diff", "methodology_note",
        })
        self.assertEqual(snapshot["schema_version"], 1)
        self.assertEqual(snapshot["summary"], {"total": 4, "by_status": {"offline_missing": 3, "found": 1}})
        row = snapshot["bills"][-1]
        self.assertEqual(row["lookup_status"], "found")
        self.assertEqual(row["title"], "Full-Year Continuing Appropriations and Extensions Act, 2025")
        self.assertEqual(row["latest_action"], "Became Public Law No: 119-4.")
        self.assertEqual(row["latest_action_date"], "2025-03-15")
        self.assertEqual(row["official_citations"], [URL])
        for stamp in (snapshot["generated_at"], row["retrieved_at"]):
            self.assertEqual(datetime.fromisoformat(stamp).utcoffset(), timedelta(0))
        result = subprocess.run([sys.executable, str(ROOT / "scripts/investigate.py"), "watchlist-sync",
                                 *args, "--previous", str(path)], check=True, cwd=self.folder,
                                capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout)["diff"]["unchanged_count"], 4)


if __name__ == "__main__":
    unittest.main()
