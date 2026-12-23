"""Private comparisons over fictional case data. No external data access."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app.case_files import CaseFiles
from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_company_reviews import B
from engine.tests.test_lead_watches import MEMBER, change, new_roll


class DailyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = leads_fixture(self.root)

    def call(self, action="prepareBriefing", **body):
        return self.api.respond({"case": self.cid, "action": action, **body})

    def test_matching_watches_and_backfill(self):
        for target in (MEMBER, B):
            self.call("addWatch", target=target)
        self.assertEqual(self.call()["counts"], {})
        new_roll(self.root)
        out = self.call()
        self.assertEqual(out["counts"], {"new": 2, "missing": 2})
        self.assertEqual(
            [r["change"] for r in out["items"]], ["new", "new", "missing", "missing"]
        )
        gift = next(
            r["lead"]
            for r in out["items"]
            if r["lead"]["rule"] == "campaign" and r["change"] == "new"
        )
        self.assertEqual(len(gift["watches"]), 2)
        self.assertEqual(gift["records"][-1]["date"], "2026-01-12")
        self.assertTrue(gift["fresh"][-1])
        self.assertIn("Yea", gift["records"][-1]["summary"])
        watches = self.call("checkWatches")["items"]
        self.assertEqual(sum(w["unread"] for w in watches), 3)
        for w in watches:
            self.call("readWatch", watch=w["id"], token=gift["token"])
        self.assertEqual(self.call()["counts"], out["counts"])
        self.assertEqual(
            sum(w["unread"] for w in self.call("checkWatches")["items"]), 1
        )

    def test_before_after_and_unavailable_source(self):
        self.call()
        change(
            self.root,
            "history",
            "UPDATE event SET raw=json_set(raw,'$[4]',101) WHERE kind='action'",
        )
        self.assertFalse(self.call()["counts"])
        change(
            self.root,
            "history",
            "UPDATE event SET raw=json_set(raw,'$[8]','120.00') WHERE kind='action' AND amend=1",
        )
        out = self.call()
        self.assertEqual(out["counts"], {"changed": 1})
        item = out["items"][0]
        self.assertIn("50", item["before"]["records"][-1]["amount"])
        self.assertIn("120", item["lead"]["records"][-1]["amount"])
        (self.root / "congress.sqlite").unlink()
        with self.assertRaises(ValueError):
            self.call()
        self.api = CaseFiles(self.root)
        self.assertEqual(self.call("briefing")["items"], out["items"])
        self.cid = self.call("create", name="Separate")["id"]
        self.assertFalse(self.call("briefing")["days"])

    def test_day_rollover(self):
        day = datetime.now().replace(hour=23, minute=59, second=45).astimezone()
        with patch("app.case_files.datetime") as clock:
            clock.now.return_value = day
            first = self.call()
            new_roll(self.root)
            clock.now.return_value = day + timedelta(seconds=30)
            second = self.call()
            self.assertNotEqual(first["day"], second["day"])
            self.assertEqual(second["counts"]["new"], 2)
            self.assertEqual(self.call("briefing", day=first["day"])["counts"], {})
            clock.now.return_value = day + timedelta(days=2)
            self.assertFalse(self.call()["counts"])
            self.assertEqual(
                self.call("briefing", day=second["day"])["counts"]["new"], 2
            )
