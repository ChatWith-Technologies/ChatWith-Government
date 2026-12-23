"""Fictional cases with controlled changes between checks."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.case_files import CaseFiles
from app.case_leads import lead_token
from app.lead_priority import quarter, quarter_name, spike
from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_company_reviews import A, B
from graph.company_reviews import StaleDecision

MEMBER = "member:Z000001"


def change(root, source, sql):
    with closing(sqlite3.connect(root / (source + ".sqlite"))) as db:
        db.execute(sql)
        db.commit()


def new_roll(root):
    with closing(sqlite3.connect(root / "congress.sqlite")) as db:
        # A backfilled roll before the previously known one.
        db.execute("""INSERT INTO event SELECT 8,'vote','2026-01-12',
          json_set(raw,'$[1]','another-edition','$[2]','2026-01-12','$[6]',5)
          FROM event WHERE id=6""")
        db.execute("INSERT INTO measure VALUES('119-hr-1',8)")
        db.execute("INSERT INTO person VALUES('Z000001',8,'Yea','Z000001')")
        db.commit()


def add_history(root):
    # Same recipient, distinct awards. No new matching pairs. Include a missing quarter.
    with closing(sqlite3.connect(root / "history.sqlite")) as db:
        for i in range(10):
            day = "2025-04-01" if i < 5 else "2025-10-01"
            db.execute(
                """INSERT INTO event SELECT a,b,?,kind,0,ownership,label,
                 json_set(raw,'$[7]',?,'$[5]',?,'$[6]',?,'$[8]',?),0
                 FROM event WHERE kind='action' ORDER BY rowid LIMIT 1""",
                (
                    day,
                    day,
                    "tx" + str(i),
                    "award" + str(i),
                    "25.00" if i < 9 else "50.00",
                ),
            )
        db.commit()


class WatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = leads_fixture(self.root)

    def call(self, action="leads", **body):
        return self.api.respond({"case": self.cid, "action": action, **body})

    def watch(self, target, **body):
        return self.call("addWatch", target=target, **body)["id"]

    def check(self):
        return {w["id"]: w for w in self.call("checkWatches")["items"]}

    def test_member_company_backfill_and_read(self):
        company = self.watch(B)
        member = self.watch(MEMBER)
        other = self.watch(A)
        self.assertEqual(self.check()[member]["unread"], 0)
        self.assertEqual(self.call(watch=member, unread=True)["total"], 0)
        with self.assertRaises(ValueError):
            self.watch(MEMBER)
        with self.assertRaises(ValueError):
            self.watch("member:W000001")
        new_roll(self.root)
        self.api = CaseFiles(self.root)
        status = self.check()
        self.assertEqual(
            [status[k]["unread"] for k in (member, company, other)], [1, 2, 0]
        )
        row = self.call(watch=member, unread=True)["items"][0]
        self.assertIn("Yea", row["records"][-1]["summary"])
        self.assertEqual(self.check()[member]["unread"], 1)
        self.call("readWatch", watch=member, token=row["token"])
        self.assertEqual(self.check()[member]["unread"], 0)
        self.assertEqual(self.check()[company]["unread"], 2)
        self.assertEqual(self.call(watch=member, state="new")["total"], 2)
        self.call("stopWatch", watch=member)
        self.assertNotIn(member, self.check())
        with self.assertRaises(StaleDecision):
            self.call(watch=member)
        self.assertEqual(self.check()[company]["unread"], 2)

    def test_isolation_inactive_and_restore(self):
        key = self.watch(B)
        original = self.cid
        self.cid = self.call("create", name="Other")["id"]
        self.call("save", kind="company", id=B)
        for action in ("leads", "readWatch", "stopWatch"):
            with self.assertRaises(StaleDecision):
                self.call(action, watch=key)
        self.assertEqual(self.check(), {})
        self.cid = original
        saved = self.call("open")["entries"]
        self.call(
            "remove",
            entry=next(
                i["key"] for i in saved if i["data"].get("center", {}).get("id") == B
            ),
        )
        self.assertIsNone(self.check()[key]["unread"])
        self.call("save", kind="company", id=B)
        self.assertEqual(self.check()[key]["unread"], 0)
        (self.root / "congress.sqlite").unlink()
        self.assertFalse(self.check()[key]["active"])
        with self.assertRaises(ValueError):
            self.watch(A)

    def test_settings_and_review_independence(self):
        short = self.watch(A, window=7)
        long = self.watch(A, window=90)
        key = self.watch(MEMBER, leads=False)
        status = self.check()
        self.assertEqual(status[short]["total"], 0)
        self.assertEqual(status[long]["total"], 1)
        self.assertEqual(status[key]["total"], 1)
        one = self.call(watch=key, leads=True, window=7)
        self.assertEqual(one["total"], 1)
        item = one["items"][0]
        self.call(
            "reviewLead",
            watch=key,
            token=item["token"],
            version=0,
            decision="dismissed",
        )
        self.assertEqual(self.call(watch=key, state="dismissed")["total"], 1)
        change(
            self.root,
            "activity",
            "UPDATE event SET raw=json_set(raw,'$[18]','later check')",
        )
        self.assertEqual(self.check()[key]["unread"], 0)
        self.assertEqual(self.call(watch=key, state="dismissed")["total"], 1)
        with self.assertRaises(ValueError):
            self.watch(B, window=15)

    def test_upgrade_preserves_exact_previous_review(self):
        with patch(
            "app.case_leads.lead_token",
            lambda cid, match: lead_token(cid, match, legacy=True),
        ):
            token = self.call(rule="award")["items"][0]["token"]
            self.call(
                "reviewLead",
                token=token,
                version=0,
                decision="dismissed",
                note="Reviewed",
            )
        item = self.call(rule="award")["items"][0]
        self.assertNotEqual(item["token"], token)
        change(
            self.root,
            "history",
            """UPDATE event SET raw=json_set(raw,
            '$[4]',99) WHERE kind='action'""",
        )
        restored = self.call(rule="award")["items"][0]["review"]
        self.assertEqual(restored["state"], "dismissed")
        self.assertEqual(restored["note"], "Reviewed")

    def test_refresh_keeps_watches_and_reviews(self):
        company = self.watch(B)
        recipient = self.watch(A)
        before = {}
        for rule in ("measure", "award"):
            token = self.call(rule=rule)["items"][0]["token"]
            before[rule] = self.call(
                "reviewLead", token=token, version=0, decision="kept", board=True
            )["finding"]
        change(
            self.root,
            "history",
            """UPDATE event SET raw=json_set(raw,
            '$[12]','recapture','$[13]',4,'$[14]',2) WHERE kind='lda'""",
        )
        change(
            self.root,
            "history",
            """UPDATE event SET raw=json_set(raw,
            '$[3]','FY2026_All_Contracts_Full_20261106_2.csv','$[4]',99,
            '$[12]','2026-02-01') WHERE kind='action'""",
        )
        change(
            self.root,
            "congress",
            """UPDATE event SET raw=json_set(raw,
            '$[10]','later fetch') WHERE kind='meeting'""",
        )
        status = self.check()
        self.assertEqual([status[k]["unread"] for k in (company, recipient)], [0, 0])
        for rule, finding in before.items():
            review = self.call(rule=rule)["items"][0]["review"]
            self.assertEqual(review["finding"], finding)
            self.assertEqual(review["state"], "kept")
        change(
            self.root,
            "history",
            """UPDATE event SET raw=json_set(raw,
            '$[8]','60.00') WHERE kind='action' AND amend=1""",
        )
        self.assertEqual(self.check()[recipient]["unread"], 1)
        self.assertEqual(self.call(rule="award")["items"][0]["review"]["state"], "new")

    def test_calendar_and_ratio(self):
        self.assertEqual(quarter_name(quarter("2024-02-29")), "2024 Q1")
        self.assertEqual(quarter("2025-01-01"), quarter("2024-12-31") + 1)
        self.assertEqual(quarter_name(quarter("2025-04-01")), "2025 Q2")
        self.assertFalse(spike(100, [1]))
        self.assertFalse(spike(5, [2, 4]))
        self.assertTrue(spike(6, [2, 4]))
        self.assertFalse(spike(6, [0, 0]))

    def test_priority_no_future_leakage_or_review_reset(self):
        key = self.watch(A)
        item = self.call(rule="award")["items"][0]
        self.assertFalse(item["priority"]["enough"])
        self.assertEqual(self.call(priority="unusual")["total"], 0)
        self.call("reviewLead", token=item["token"], version=0, decision="kept")
        add_history(self.root)
        out = self.call()
        scored = out["items"][0]
        self.assertEqual(scored["token"], item["token"])
        self.assertEqual(scored["review"]["state"], "kept")
        self.assertEqual(self.check()[key]["unread"], 0)
        self.assertEqual(out["unusual"], 1)
        self.assertEqual(self.call(priority="limited")["total"], 3)
        p = scored["priority"]
        self.assertEqual(p["periods"], {"2025 Q2": 5, "2025 Q4": 5})
        self.assertEqual(p["amount"]["lower"], 9)
        self.assertEqual(p["amount"]["threshold"], "$50.00")
        self.assertTrue(p["larger"])
        change(
            self.root,
            "history",
            """INSERT INTO event SELECT a,b,'2026-01-19',kind,0,ownership,label,
            json_set(raw,'$[7]','2026-01-19','$[5]','after','$[6]','other'),0 FROM event WHERE kind='action' LIMIT 1""",
        )
        self.assertEqual(self.call(priority="unusual")["items"][0]["priority"], p)
        with self.assertRaises(ValueError):
            self.call(priority="fraud")

    def test_earlier_volume_and_duplicates(self):
        change(
            self.root,
            "history",
            """INSERT INTO event SELECT a,b,'2025-02-03',kind,0,ownership,label,
            json_set(raw,'$[7]','2025-02-03','$[5]','old','$[6]','old'),0 FROM event WHERE kind='action' LIMIT 1""",
        )
        change(
            self.root,
            "history",
            """INSERT INTO event SELECT a,b,'2025-09-03',kind,0,ownership,label,
            json_set(raw,'$[7]','2025-09-03','$[5]','other','$[6]','other'),0 FROM event WHERE kind='action' LIMIT 1""",
        )
        change(
            self.root,
            "history",
            """INSERT INTO event SELECT a,b,'2026-01-01',kind,0,ownership,label,
            json_set(raw,'$[7]','2026-01-01','$[5]','third','$[6]','third'),0 FROM event WHERE kind='action' LIMIT 1""",
        )
        change(
            self.root,
            "history",
            "INSERT INTO event SELECT * FROM event WHERE kind='action'",
        )
        flag = self.call(priority="unusual")["items"][0]
        self.assertTrue(flag["priority"]["surge"])
        self.assertEqual(flag["priority"]["count"], 3)
        self.call(
            "reviewLead", token=flag["token"], version=0, decision="kept", board=True
        )
        self.assertIn("Prior average", self.call("board")["findings"][0]["notes"])
