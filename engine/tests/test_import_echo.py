"""Offline tests for a private, area-scoped EPA source index."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scripts.import_echo import MEMBER, REPORT, SCOPE, SOURCE, import_echo
from sources.indexer import LocalSourceIndex


def fixture():
    records = []
    for n, name in enumerate(("North", "South"), 2):
        key = str(100000000000 + n)
        records.append({
            "csv_records": [n],
            "fields": {"registry_id": key, "state": "PA", "facility": name, "city": None,
                       "last_inspection": "2025-01-03" if n == 2 else None, "report": REPORT + key},
        })
    return {
        "source": SOURCE, "member": MEMBER, "scope": SCOPE, "state": "PA", "zip": "15222",
        "archive_member_timestamp": "2026-12-13T00:32:02", "sha256": "a" * 64,
        "counts": {"scanned": 8, "selected": 2, "unknown_zip": 2, "repeated": 0,
                   "invalid_id": 0, "other_or_missing_state": 0, "facilities": 2},
        "records": records,
    }


class EchoImportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.src = self.root / "local.json"
        self.target = self.root / "workspace"
        self.db = self.target / "official_v2.sqlite"

    def load(self, doc):
        data = json.dumps(doc).encode()
        self.src.write_bytes(data)
        return import_echo(self.src, hashlib.sha256(data).hexdigest(), self.target)

    def test_exact_pin_replay_provenance_and_missing_date(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected download")):
            self.assertEqual(self.load(fixture())["inserted"], 2)
            self.assertEqual(self.load(fixture())["deduplicated"], 2)
        index = LocalSourceIndex(self.db)
        row, = index.search("South")
        self.assertEqual(row["fetch_mode"], "retained_extract")
        self.assertFalse(row["is_fictional"])
        self.assertEqual(row["source_url"], SOURCE)
        self.assertEqual(row["record_id"], "PA:15222:100000000003")
        self.assertIsNone(row["payload"]["last_inspection"])
        self.assertEqual(row["payload"]["csv_records"], [3])
        self.assertEqual(row["payload"]["archive_sha256"], "a" * 64)
        self.assertEqual(row["payload"]["report"], REPORT + "100000000003")
        self.assertEqual(row["payload"]["extract_sha256"], hashlib.sha256(self.src.read_bytes()).hexdigest())
        self.assertEqual(index.reconcile_coverage()["total_amendments_preserved"], 0)

    def test_invalid_identifier_cannot_withdraw_a_facility(self):
        self.load(fixture())
        damaged = fixture()
        damaged["archive_member_timestamp"] = "2026-12-14T00:00:00"
        damaged["records"].pop()
        damaged["counts"].update(invalid_id=1, facilities=1)
        with self.assertRaisesRegex(ValueError, "invalid registry"):
            self.load(damaged)
        index = LocalSourceIndex(self.db)
        self.assertEqual(len(index.search("South")), 1)
        self.assertEqual(index.reconcile_coverage()["total_indexed_records"], 2)

    def test_rejects_bad_pins_and_unexpected_fields_before_creating_index(self):
        self.src.write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            import_echo(self.src, "0" * 64, self.target)
        for mutate in (
            lambda d: d.update(street="private"),
            lambda d: d["records"][0]["fields"].update(latitude=1),
            lambda d: d["records"][0].update(person="name"),
            lambda d: d["records"][0]["fields"].update(city={"street": "private"}),
            lambda d: d["records"][0]["fields"].update(report=REPORT + "100000000003"),
            lambda d: d["records"][0]["fields"].update(state="OH"),
            lambda d: d["records"][0]["fields"].update(last_inspection="2026-02-29"),
            lambda d: d["records"][0].update(csv_records=[3]),
            lambda d: d["records"][0].update(csv_records=[10]),
            lambda d: d["records"][0].update(fields=d["records"][1]["fields"]),
            lambda d: d.update(records=[]),
            lambda d: d["counts"].update(scanned=1),
            lambda d: d.update(scope="extraneous details"),
            lambda d: d.update(archive_member_timestamp="yesterday"),
            lambda d: d.update(source="https://example.org/"),
        ):
            doc = fixture()
            mutate(doc)
            with self.assertRaises(ValueError):
                self.load(doc)
        self.assertFalse(self.db.exists())

    def replacement(self):
        doc = fixture()
        doc["archive_member_timestamp"] = "2026-12-20T00:32:02"
        doc["sha256"] = "b" * 64
        doc["records"].pop()
        doc["records"][0]["fields"]["facility"] = "Revised"
        doc["counts"].update(selected=1, facilities=1)
        return doc

    def test_scoped_refresh_withdrawal_history_and_failed_rollback(self):
        self.load(fixture())
        self.load({**fixture(), "zip": "15223"})
        index = LocalSourceIndex(self.db)
        self.assertEqual(len(index.search("South")), 2)
        with patch.object(LocalSourceIndex, "index_connector_result", side_effect=sqlite3.Error("write failed")):
            with self.assertRaises(sqlite3.Error):
                self.load(self.replacement())
        self.assertEqual(len(index.search("South")), 2)
        self.assertEqual(index.reconcile_coverage()["total_indexed_records"], 4)
        summary = self.load(self.replacement())
        self.assertEqual((summary["withdrawn"], summary["amended"]), (1, 1))
        self.assertEqual(index.search("South")[0]["payload"]["zip"], "15223")
        self.assertEqual(len(index.search("Revised")), 1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM echo_area_history").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM indexed_record_fts").fetchone()[0], 3)
        self.assertEqual(index.reconcile_coverage()["sources"][0]["record_count"], 3)
        self.assertEqual(index.reconcile_coverage()["total_amendments_preserved"], 1)
        for old in (fixture(), {**self.replacement(), "sha256": "c" * 64}):
            with self.assertRaisesRegex(ValueError, "Older or conflicting"):
                self.load(old)
        self.assertEqual(len(index.search("Revised")), 1)
