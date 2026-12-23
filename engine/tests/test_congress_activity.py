"""Private activity paths. Only invented records enter this fixture."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from engine.tests.test_company_activity import combined
from engine.tests.test_company_reviews import A, B

BILL = "119-hr-1"
BIO = "Z000001"
FORM = "df43feb5-5b87-40ad-ba35-628f383b54f4"


def congress(root):
    api, cid = combined(root)
    with closing(sqlite3.connect(root / "activity.sqlite")) as src:
        tag = src.execute("select data from meta").fetchone()[0]
    with closing(sqlite3.connect(root / "congress.sqlite")) as db:
        db.executescript("""CREATE TABLE meta(data TEXT);
        CREATE TABLE event(id INTEGER PRIMARY KEY,kind TEXT,stamp TEXT,raw TEXT);
        CREATE TABLE person(bio TEXT,id INTEGER,position TEXT,native TEXT);
        CREATE TABLE measure(bill TEXT,id INTEGER);
        CREATE TABLE hearing(code TEXT,id INTEGER);
        CREATE TABLE mention(uid TEXT,filing TEXT,digest TEXT,bill TEXT);""")
        db.execute(
            "INSERT INTO meta VALUES(?)",
            (
                json.dumps(
                    {
                        "checked": "2026-12-23",
                        "activity": hashlib.sha256(tag.encode()).hexdigest(),
                    }
                ),
            ),
        )
        db.execute("INSERT INTO mention VALUES(?,?,?,?)", (B, FORM, "d" * 64, BILL))
        rows = [
            [
                "bill",
                BILL,
                "2026-01-03",
                "Sample bill",
                "https://www.congress.gov/bill/1",
                "xml",
                "X000001",
                "Example sponsor",
            ],
            ["step", BILL, "2026-01-04", "Referred", 1, "Referral", "House", "item[1]"],
            [
                "seat",
                "HSJU",
                "2026-12-22",
                "Example committee",
                BIO,
                "Sample member",
                "Chair",
            ],
            [
                "meeting",
                "42",
                "2026-01-05",
                "A hearing",
                "house",
                "Hearing",
                "Canceled",
                [BILL],
                ["hsju00"],
                ["Example committee"],
                "2026-02-01",
                "abc",
            ],
            [
                "print",
                "p1",
                "2026-02-11",
                "Published hearing",
                "https://www.govinfo.gov/test",
                ["2026-01-14"],
                ["Example committee"],
                ["hsju00"],
                "xyz",
            ],
            [
                "vote",
                "id",
                "2026-01-05",
                BILL,
                "house",
                2,
                9,
                "On amendment",
                "Passed",
                "https://clerk.house.gov/evs/test",
                "abc",
                None,
            ],
            [
                "vote",
                "other",
                "2026-01-06",
                None,
                "senate",
                2,
                10,
                "On nomination",
                "Confirmed",
                "https://www.senate.gov/vote",
                "xyz",
                None,
            ],
        ]
        for n, r in enumerate(rows, 1):
            db.execute(
                "INSERT INTO event VALUES(?,?,?,?)", (n, r[0], r[2], json.dumps(r))
            )
        db.executemany(
            "INSERT INTO measure VALUES(?,?)", [(BILL, n) for n in (1, 2, 4, 6)]
        )
        db.executemany(
            "INSERT INTO person VALUES(?,?,?,?)",
            [
                ("X000001", 1, None, None),
                (BIO, 3, None, None),
                (BIO, 6, "Nay", BIO),
                ("W000001", 7, "Yea", "S01"),
            ],
        )
        db.executemany("INSERT INTO hearing VALUES(?,?)", [("HSJU", 4), ("HSJU", 5)])
        db.commit()
    return api, cid


class CongressionalActivity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = congress(self.root)

    def call(self, action="history", **args):
        return self.api.respond(
            dict(action=action, case=self.cid, activity=True, **args)
        )

    def test_named_filing_and_vote_date(self):
        out = self.call(bill=BILL, oldest=True)
        self.assertEqual(
            [r["kind"] for r in out["records"]],
            ["bill", "step", "vote", "meeting", "lda"],
        )
        self.assertEqual(out["records"][-1]["measures"], [BILL])
        self.assertIn("Canceled", out["records"][3]["summary"])
        self.assertEqual(self.call(bill=BILL, member="X000001")["total"], 1)
        self.assertEqual(self.call(bill=BILL, company=A)["total"], 0)
        with self.assertRaises(ValueError):
            self.call(bill="118-hr-1")
        with closing(sqlite3.connect(self.root / "congress.sqlite")) as db:
            db.execute("UPDATE mention SET digest='other'")
            db.commit()
        self.assertEqual(self.call(bill=BILL)["total"], 0)

    def test_committee_is_context_and_position_is_explicit(self):
        out = self.call(member=BIO)
        self.assertEqual(out["counts"]["hearings"], 2)
        records = {r["kind"]: r for r in out["records"]}
        self.assertEqual(records["seat"]["dateLabel"], "Roster observed")
        self.assertIn("2026-01-14", records["print"]["summary"])
        self.assertEqual(records["print"]["activityDate"], "2026-02-11")
        self.assertEqual(self.call(member="W000001")["total"], 0)
        self.assertEqual(
            self.call(member=BIO, company="sec:123", leads=False)["total"], 0
        )
        self.assertEqual(
            self.call(member=BIO, company=B, leads=False)["counts"]["votes"], 1
        )
        both = self.call(member=BIO, bill=BILL)["records"]
        self.assertEqual(len(both), 1)
        self.assertIn("Nay", both[0]["summary"])
        self.assertIn("Passed", both[0]["title"])
        self.assertFalse(both[0]["contextOnly"])
        self.assertEqual(self.call(member=BIO, bill=BILL, to="2026-01-04")["total"], 0)
        self.assertEqual(self.call(member=BIO, bill="119-s-2")["total"], 0)

    def test_lead_pins_and_case_isolation(self):
        r = self.call(groups=["votes"], member=BIO, company="sec:123")["records"][0]
        self.assertTrue(r["contextOnly"])
        args = {"row": r["id"], "key": r["key"], "member": BIO, "kind": "history"}
        with self.assertRaises(ValueError):
            self.call("save", company="sec:123", leads=False, **args)
        with self.assertRaises(ValueError):
            self.call("save", company=A, **args)
        saved = self.call("save", company="sec:123", **args)
        key = next(e["key"] for e in saved["entries"] if e["kind"] == "history")
        with self.assertRaisesRegex(ValueError, "context"):
            self.call(
                "saveFinding",
                title="Held",
                sources=[{"kind": "pin", "id": key, "role": "supports"}],
                status="checked",
            )
        self.cid = self.api.respond({"action": "create", "name": "Separate"})["id"]
        self.call("save", kind="company", id=A)
        with self.assertRaises(ValueError):
            self.call("save", **args)

    def test_stale_and_absent(self):
        path = self.root / "congress.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE meta SET data=?", (json.dumps({"activity": "wrong"}),))
            db.commit()
        with self.assertRaisesRegex(ValueError, "index"):
            self.call()
        path.unlink()
        self.assertFalse(self.call()["congressChecked"])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.call(bill=BILL)
