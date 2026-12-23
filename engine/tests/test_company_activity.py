"""Combined timeline across independent case records and candidate issuer leads."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import A, B
from engine.tests.test_insider_history import sample
from graph.company_reviews import respond


def combined(folder):
    api, cid = sample(folder)
    for uid in (A, B):
        api.respond({"action": "save", "case": cid, "kind": "company", "id": uid})
    with closing(sqlite3.connect(folder / "history.sqlite")) as db:
        meta = db.execute("select data from meta").fetchone()[0]
        lda = [
            "lda",
            "11:12",
            11,
            "2026-01-08",
            "df43feb5-5b87-40ad-ba35-628f383b54f4",
            "4",
            "Disclosure",
            2025,
            "fourth_quarter",
            "100",
            None,
            "d" * 64,
            "x",
            1,
            1,
        ]
        action = [
            "action",
            A.split(":")[1],
            "",
            "FY2026_All_Contracts_Full_20261106_1.csv",
            2,
            "key",
            "award",
            "2026-01-09",
            "-15",
            "001",
            "Dept",
            "https://www.usaspending.gov/award/1",
            "2026-01-09",
            "2026-01-09",
            "1",
            "Change",
        ]
        for uid, row in ((B, lda), (A, action)):
            db.execute(
                "insert into event values(?,'',?,?,0,0,'',?,0)",
                (uid, row[3] if uid == B else row[7], row[0], json.dumps(row)),
            )
        db.commit()
    with closing(sqlite3.connect(folder / "activity.sqlite")) as db:
        db.executescript("""CREATE TABLE meta(data TEXT);
        CREATE TABLE event(a TEXT,b TEXT,stamp TEXT,kind TEXT,amend INTEGER,ownership INTEGER,
        label TEXT,raw TEXT,superseded INTEGER);""")
        db.execute(
            "insert into meta values(?)",
            (
                json.dumps(
                    {
                        "snapshot": "b" * 64,
                        "history": hashlib.sha256(meta.encode()).hexdigest(),
                        "checked": "2026-12-23",
                    }
                ),
            ),
        )
        ptr = [
            "ptr",
            123,
            "2026-01-06",
            "2026-01-07",
            "trade-2",
            "report",
            2,
            "house",
            "Z000001",
            "Sample member",
            "spouse",
            "purchase",
            "$1,001 - $15,000",
            "TEST",
            "Stock",
            "https://disclosures-clerk.house.gov/a",
            "a" * 64,
            "initial",
            "2026-12-20",
            "c" * 64,
            "line 5",
            "proposal",
            "01/06/2026",
            "Purchase",
            "doc",
            None,
            False,
            False,
        ]
        gift = [
            "contribution",
            "C123",
            "2026-01-07",
            "25.00",
            2026,
            "100",
            "A PAC",
            "C234",
            "Sample Committee",
            "candidate",
            "Z000001",
            "Sample member",
            "reviewed",
            "1234",
            "tx",
            "file",
            "N",
            "report",
            "2026-02-01",
            "direct_gift",
        ]
        for uid, row in (("sec:123", ptr), ("pac:C123", gift)):
            db.execute(
                "insert into event values(?,'',?,?,0,0,'',?,0)",
                (uid, row[2], row[0], json.dumps(row)),
            )
        db.commit()
    return api, cid


class ActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = combined(self.root)

    def call(self, action="history", **args):
        return self.api.respond(
            dict(action=action, case=self.cid, activity=True, **args)
        )

    def test_all_sources_by_day(self):
        rows = self.call(oldest=True)
        self.assertEqual(
            rows["counts"],
            {"ptr": 1, "contribution": 1, "insider": 4, "lda": 1, "award": 1},
        )
        self.assertEqual(
            [r["kind"] for r in rows["records"]][-4:],
            ["ptr", "contribution", "lda", "action"],
        )
        self.assertEqual(rows["records"][-1]["amount"], "-$15.00")
        self.assertEqual(self.call(leads=False)["total"], 7)
        self.assertEqual(self.call(groups=["award", "lda"])["total"], 2)
        self.assertEqual(self.call(query="sample member")["total"], 2)
        self.assertEqual(
            self.call(to="2026-01-07", **{"from": "2026-01-06"})["total"], 2
        )
        self.assertEqual(self.call(company=A)["total"], 1)
        self.assertEqual(self.call(company=B)["total"], 2)
        self.assertEqual(self.call(company=B, linked=False)["total"], 1)

    def test_same_member_and_citations(self):
        gift, trade = self.call(member="Z000001")["records"]
        self.assertIn("Sample Committee", gift["title"])
        self.assertEqual(gift["clientNames"], ["Example Company"])
        self.assertEqual(trade["amount"], "$1,001 - $15,000")
        self.assertIn("Spouse", trade["title"])
        self.assertTrue(trade["contextOnly"])
        with self.assertRaises(ValueError):
            self.call("save", kind="history", row=trade["id"], key=gift["key"])
        saved = self.call("save", kind="history", row=trade["id"], key=trade["key"])
        key = next(e["key"] for e in saved["entries"] if e["kind"] == "history")
        with self.assertRaisesRegex(ValueError, "context"):
            self.call(
                "saveFinding",
                title="Test",
                sources=[{"kind": "pin", "id": key, "role": "supports"}],
                status="checked",
            )
        self.call(
            "saveFinding",
            title="Check",
            sources=[{"kind": "pin", "id": key, "role": "context"}],
            status="draft",
        )
        self.api = CaseFiles(self.root)
        (self.root / "activity.sqlite").unlink()
        self.assertTrue(
            any(
                e.get("record", {}).get("contextOnly")
                for e in self.call("board")["events"]
            )
        )
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.call()

    def test_reject_other_case_and_stale_index(self):
        trade = self.call(groups=["ptr"])["records"][0]
        self.cid = self.api.respond({"action": "create", "name": "Separate"})["id"]
        self.call("save", kind="company", id=A)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.call("save", kind="history", row=trade["id"], key=trade["key"])
        with closing(sqlite3.connect(self.root / "history.sqlite")) as db:
            db.execute("update meta set data=data||' '")
            db.commit()
        with self.assertRaisesRegex(ValueError, "index"):
            self.call()

    def test_only_explicitly_approved_comparisons(self):
        key = respond(self.root, {"action": "list", "record": A})["items"][0]["id"]
        case = respond(self.root, {"action": "case", "id": key})
        self.assertEqual(self.call(company=A, approved=True)["total"], 1)
        respond(
            self.root,
            {
                "action": "decide",
                "id": key,
                "status": "approved",
                "version": 0,
                "note": "Evidence checked",
                "snapshot": case["snapshot"],
            },
        )
        self.assertEqual(self.call(company=A)["total"], 1)
        self.assertEqual(self.call(company=A, approved=True)["total"], 3)

        gift = self.call(company=A, approved=True, groups=["contribution"])["records"][
            0
        ]
        self.assertIn(B, gift["comparison"])
        self.call(
            "save",
            kind="history",
            company=A,
            approved=True,
            row=gift["id"],
            key=gift["key"],
        )
        pinned = next(
            e["record"] for e in self.call("board")["events"] if e.get("record")
        )
        self.assertIn(
            ["Your approved comparison", gift["comparison"]], pinned["detail"]
        )
        self.assertNotIn(
            "comparison",
            self.call(company=B, groups=["contribution"], approved=True)["records"][0],
        )

    def test_retrieval_clocks_do_not_duplicate_pins(self):
        before = self.call(member="Z000001")["records"]
        for r in before:
            self.call("save", kind="history", row=r["id"], key=r["key"])
        with closing(sqlite3.connect(self.root / "activity.sqlite")) as db:
            db.execute("update event set raw=json_set(raw,'$[18]','new clock')")
            db.execute(
                "update event set raw=json_set(raw,'$[25]','new retrieval') where kind='ptr'"
            )
            db.commit()
        current = self.call(member="Z000001")["records"]
        self.assertTrue(all(r["pin"] for r in current))
        self.assertEqual([r["key"] for r in before], [r["key"] for r in current])
        with closing(sqlite3.connect(self.root / "activity.sqlite")) as db:
            db.execute(
                "update event set raw=json_set(raw,'$[3]','55') where kind='contribution'"
            )
            db.commit()
        self.assertFalse(self.call(groups=["contribution"])["records"][0]["pin"])

    def test_future_award_is_held_out_of_order(self):
        with closing(sqlite3.connect(self.root / "history.sqlite")) as db:
            db.execute("update event set stamp='2029-05-01' where kind='action'")
            db.commit()
        held = self.call(undated=True)["records"]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["activityDate"], "")
        self.assertEqual(held[0]["date"], "2029-05-01")
        self.assertEqual(self.call(**{"from": "2029-01-01"})["total"], 0)

    def test_invalid_filters(self):
        for args in (
            {"offset": -1},
            {"groups": []},
            {"groups": ["unlisted"]},
            {"to": "2026-02-30"},
            {"member": "?"},
        ):
            with self.assertRaises(ValueError):
                self.call(**args)
