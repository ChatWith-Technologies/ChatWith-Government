"""Exercise private screening in the real case service with fictional records."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import A, B
from engine.tests.test_congress_activity import congress
from graph.company_reviews import StaleDecision, respond


def leads_fixture(root):
    api, cid = congress(root)
    with closing(sqlite3.connect(root / "congress.sqlite")) as db:
        db.execute(
            """UPDATE event SET stamp='2026-01-14', raw=json_set(raw,'$[2]','2026-01-14') WHERE id=6"""
        )
        db.execute(
            """UPDATE event SET stamp='2026-01-10', raw=json_set(raw,'$[2]','2026-01-10','$[6]','Scheduled') WHERE id=4"""
        )
        db.commit()
    with closing(sqlite3.connect(root / "history.sqlite")) as db:
        db.execute(
            """UPDATE event SET stamp='2026-01-07',raw=json_set(raw,'$[5]','2026-01-07') WHERE kind='trade' AND amend=0 AND json_extract(raw,'$[9]')='NONDERIV_TRANS'"""
        )
        db.execute(
            """UPDATE event SET raw=json_set(raw,'$[8]','50.00') WHERE kind='action'"""
        )
        db.execute("""INSERT INTO event SELECT a,b,'2026-01-18',kind,1,ownership,label,
            json_set(raw,'$[7]','2026-01-18','$[5]','new-action','$[9]','002'),0 FROM event WHERE kind='action'""")
        db.commit()
    return api, cid


class LeadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = leads_fixture(self.root)

    def call(self, action="leads", **kwargs):
        return self.api.respond(dict(action=action, case=self.cid, **kwargs))

    def item(self, rule, **kwargs):
        items = self.call(rule=rule, **kwargs)["items"]
        self.assertEqual(len(items), 1)
        return items[0]

    def modify(self, name, sql):
        with closing(sqlite3.connect(self.root / (name + ".sqlite"))) as db:
            db.execute(sql)
            db.commit()

    def test_source_and_order(self):
        out = self.call()
        self.assertEqual(out["total"], 4)
        self.assertEqual(self.call(window=7)["total"], 3)
        self.assertEqual(self.call(company=A)["total"], 1)
        self.assertEqual(self.call(company=B)["total"], 2)
        self.assertEqual(self.call(leads=False)["total"], 3)
        campaign = self.item("campaign")
        self.assertEqual(campaign["days"], 7)
        self.assertEqual(
            [r["kind"] for r in campaign["records"]], ["contribution", "lda", "vote"]
        )
        self.assertIn("Nay", campaign["records"][-1]["summary"])
        self.assertIn("Association evidence", dict(campaign["records"][-1]["detail"]))
        self.assertEqual(self.item("measure")["records"][1]["kind"], "meeting")
        self.assertEqual(self.item("award")["records"][-1]["amount"], "$50.00")
        self.assertTrue(self.item("ownership")["ticker"])
        for w in (False, 1, 7.0, "30", 91):
            with self.assertRaises(ValueError):
                self.call(window=w)

    def test_no_calendar_guess_or_unsupported_position(self):
        self.modify(
            "congress",
            "UPDATE event SET raw=json_set(raw,'$[6]','Canceled') WHERE id=4",
        )
        self.assertEqual(len(self.item("measure")["records"]), 2)
        self.modify("congress", "UPDATE person SET position='Not Voting' WHERE id=6")
        self.assertEqual(self.call(rule="campaign")["total"], 0)
        self.modify("congress", "UPDATE mention SET digest='old'")
        self.assertEqual(self.call(rule="measure")["total"], 0)

    def test_missing_sources_and_reversals(self):
        self.modify(
            "history", "UPDATE event SET superseded=1 WHERE kind='action' AND amend=1"
        )
        self.modify(
            "activity",
            "UPDATE event SET raw=json_set(raw,'$[3]','-10') WHERE kind='contribution'",
        )
        self.modify("activity", "UPDATE event SET stamp='' WHERE kind='ptr'")
        self.assertEqual(self.call()["total"], 1)
        (self.root / "congress.sqlite").unlink()
        out = self.call()
        self.assertFalse(out["congress"])
        self.assertEqual(out["total"], 0)

    def test_no_cross_case_injection_or_stale_evidence(self):
        token = self.item("campaign")["token"]
        change = {"decision": "kept", "board": True, "token": token, "version": 0}
        self.modify("congress", "UPDATE person SET position='Yea' WHERE id=6")
        with self.assertRaises(StaleDecision):
            self.call("reviewLead", **change)
        change["token"] = self.item("campaign")["token"]
        self.cid = self.call("create", name="Another")["id"]
        self.call("save", kind="company", id=B)
        with self.assertRaises(StaleDecision):
            self.call("reviewLead", **change)
        self.assertFalse(self.call("board")["findings"])

    def test_retrieval_times_do_not_reset_reviews(self):
        before = {}
        for rule in ("campaign", "ownership"):
            token = self.item(rule)["token"]
            before[rule] = self.call(
                "reviewLead",
                token=token,
                version=0,
                decision="kept",
                note="Verify amounts",
                board=True,
            )
        self.modify(
            "activity", "UPDATE event SET raw=json_set(raw,'$[18]','later build')"
        )
        self.modify(
            "activity",
            "UPDATE event SET raw=json_set(raw,'$[25]','later fetch') WHERE kind='ptr'",
        )
        for rule, saved in before.items():
            item = self.item(rule)
            self.assertEqual(item["review"]["finding"], saved["finding"])
            self.assertEqual(item["review"]["note"], "Verify amounts")
            self.assertEqual(item["review"]["state"], "kept")
            with self.assertRaises(ValueError):
                self.call(
                    "reviewLead",
                    token=item["token"],
                    version=1,
                    decision="kept",
                    board=True,
                )
        self.assertEqual(len(self.call("board")["findings"]), 2)
        self.modify(
            "activity",
            "UPDATE event SET raw=json_set(raw,'$[3]','60') WHERE kind='contribution'",
        )
        self.assertEqual(self.item("campaign")["review"]["state"], "new")

    def test_private_review_and_existing_pins(self):
        item = self.item("campaign")
        token = item["token"]
        record = item["records"][0]
        self.call(
            "save", kind="history", activity=True, row=record["id"], key=record["key"]
        )
        self.call(
            "reviewLead", token=token, version=0, decision="dismissed", note="Recheck"
        )
        self.api = CaseFiles(self.root)
        self.assertEqual(
            self.item("campaign", window=7, state="dismissed")["review"]["note"],
            "Recheck",
        )
        with self.assertRaises(StaleDecision):
            self.call("reviewLead", token=token, version=0, decision="new")
        self.call("reviewLead", token=token, version=1, decision="new")
        self.call(
            "reviewLead",
            token=token,
            version=2,
            decision="kept",
            board=True,
            note="Check",
        )
        with self.assertRaises(ValueError):
            self.call("reviewLead", token=token, version=3, decision="kept", board=True)
        self.assertEqual(
            sum(e["kind"] == "history" for e in self.call("open")["entries"]), 3
        )
        (self.root / "congress.sqlite").unlink()
        board = self.call("board")
        finding = board["findings"][0]
        self.assertEqual(finding["status"], "question")
        self.assertEqual([s["role"] for s in finding["sources"]], ["context"] * 3)

    def test_direct_review_only(self):
        for peer, rule in ((A, "comparison"), (B, "stockvote")):
            case = respond(self.root, {"action": "add", "a": "sec:123", "b": peer})
            self.assertEqual(self.call(rule=rule, approved=True)["total"], 0)
            params = {
                "action": "decide",
                "id": case["id"],
                "snapshot": case["snapshot"],
            }
            respond(self.root, dict(params, version=0, status="approved"))
            self.assertEqual(self.call(rule=rule)["total"], 0)
            self.assertEqual(
                self.call(rule=rule, approved=True, leads=False)["total"], 0
            )
            item = self.item(rule, approved=True)
            self.assertTrue(item["ticker"] and item["comparison"])
            respond(self.root, dict(params, version=1, status="pending"))
            with self.assertRaises(StaleDecision):
                self.call(
                    "reviewLead",
                    approved=True,
                    token=item["token"],
                    version=0,
                    decision="kept",
                )
