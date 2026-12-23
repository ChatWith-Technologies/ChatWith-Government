"""Cross-case briefing over local synthetic ledgers."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_company_reviews import A
from engine.tests.test_lead_watches import add_history, change, new_roll


def scenario(root):
    api, one = leads_fixture(root)
    add_history(root)

    def call(action, cid, **kw):
        return api.respond({"case": cid, "action": action, **kw})

    call("prepareBriefing", one)
    two = call("create", one, name="Contract review")["id"]
    call("save", two, kind="company", id=A)
    call("prepareBriefing", two)
    new_roll(root)
    change(
        root,
        "history",
        "UPDATE event SET raw=json_set(raw,'$[8]','120.00') WHERE kind='action' AND amend=1",
    )
    for cid in (one, two):
        call("prepareBriefing", cid)
    return api, one, two


class MorningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.one, self.two = scenario(self.root)

    def overview(self, **kw):
        return self.api.respond({"action": "morning", **kw})

    def test_priority_and_review(self):
        page = self.overview()
        self.assertEqual(
            page["counts"], {"changed": 2, "flagged": 2, "new": 2, "missing": 2}
        )
        self.assertEqual(
            [r["change"] for r in page["items"]],
            ["changed"] * 2 + ["new"] * 2 + ["missing"] * 2,
        )
        self.assertEqual(len({r["token"] for r in page["items"]}), 6)
        self.assertEqual(self.overview(filter="flagged")["total"], 2)
        item = self.overview(filter="new")["items"][0]
        req = {
            "action": "briefing",
            "case": item["case"],
            "day": page["day"],
            "focus": item["token"],
            "checked": item["checked"],
        }
        result = self.api.respond(req)
        self.assertTrue(
            any(r["lead"]["token"] == item["token"] for r in result["items"])
        )
        with self.assertRaises(ValueError):
            self.api.respond({**req, "case": self.two})
        self.api.respond({"action": "prepareBriefing", "case": item["case"]})
        with self.assertRaises(ValueError):
            self.api.respond(req)

    def test_coverage_and_case_isolation(self):
        self.api.respond({"action": "create", "name": "Unstarted"})
        out = self.overview()
        self.assertEqual([r["status"] for r in out["cases"]].count("not_checked"), 1)
        change(
            self.root,
            "case-files",
            f"UPDATE cases SET snapshot='older' WHERE id='{self.two}'",
        )
        out = self.overview()
        self.assertEqual(len(out["cases"]), 2)
        self.assertEqual(out["total"], 5)
        self.assertNotIn("Contract review", str(out))
        with self.assertRaises(ValueError):
            self.overview(day="2024-02-31")
        with self.assertRaises(ValueError):
            self.overview(filter="other")
        with self.assertRaises(ValueError):
            self.overview(offset=True)

    def test_old_or_unreadable_results_are_not_an_empty_check(self):
        change(
            self.root,
            "case-files",
            f"UPDATE brief_day SET latest=x'01' WHERE case_id='{self.one}'",
        )
        self.assertIn("unavailable", [r["status"] for r in self.overview()["cases"]])
        self.assertEqual(self.overview()["total"], 1)
        change(
            self.root,
            "case-files",
            "INSERT INTO refresh_state(snapshot,successful,status) SELECT snapshot,'2099-01-01T00:00:00+00:00','partial' FROM cases LIMIT 1",
        )
        self.assertEqual(
            [r["status"] for r in self.overview()["cases"]], ["older", "older"]
        )
        self.assertFalse(self.overview()["items"])

    def test_previous_day(self):
        earlier = (datetime.now().date() - timedelta(days=1)).isoformat()
        change(self.root, "case-files", f"UPDATE brief_day SET day='{earlier}'")
        self.assertEqual(self.overview()["total"], 0)
        self.assertEqual(self.overview(day=earlier)["total"], 6)
