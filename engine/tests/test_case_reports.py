"""Private guides on synthetic cases and versioned source rows."""

import tempfile
import unittest
from pathlib import Path

from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_company_reviews import A, B
from engine.tests.test_lead_watches import add_history, change
from graph.company_reviews import StaleDecision, respond


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = leads_fixture(self.root)

    def call(self, action="leads", **body):
        return self.api.respond({"action": action, "case": self.cid, **body})

    def begin(self, rule="award", **opts):
        lead = self.call(rule=rule, **opts)["items"][0]
        return self.call(
            "startReport", token=lead["token"], packet={"subject": "invented"}, **opts
        )

    def test_evidence_for_all_six_rules(self):
        for peer in (A, B):
            pair = respond(self.root, {"action": "add", "a": "sec:123", "b": peer})
            respond(
                self.root,
                {
                    "action": "decide",
                    "id": pair["id"],
                    "snapshot": pair["snapshot"],
                    "version": 0,
                    "status": "approved",
                },
            )
        for rule, question in (
            ("comparison", "identity"),
            ("stockvote", "motion"),
            ("award", "terms"),
            ("ownership", "owner"),
            ("campaign", "recipient"),
            ("measure", "attendance"),
        ):
            r = self.begin(rule, approved=True)
            packet = r["packet"]
            self.assertNotIn("invented", r["text"])
            ids = {f["id"] for f in packet["facts"]}
            self.assertIn(question, {c["id"] for c in packet["checks"]})
            for check in packet["checks"]:
                self.assertTrue(check["refs"] and set(check["refs"]) <= ids)
                self.assertIn(check["next"], r["text"])
            for fact in packet["facts"]:
                self.assertIn(fact["record"]["title"], r["text"])
                self.assertIn(fact["record"]["limit"], r["text"])
            if rule == "ownership":
                self.assertIn("share a date", r["text"])
                self.assertIn("spouse as owner", r["text"])
        self.assertEqual(len(self.call("reports")["items"]), 6)
        self.assertFalse(self.call("board")["findings"])

    def test_earlier_example_specific_to_award_and_date(self):
        add_history(self.root)
        self.assertEqual(self.begin()["packet"]["prior"]["count"], 0)
        for day in ("2025-03-01", "2025-03-01", "2024-02-01"):
            change(
                self.root,
                "history",
                f"""INSERT INTO event SELECT a,b,'{day}',kind,0,ownership,label,
                json_set(raw,'$[7]','{day}','$[5]','earlier'),0 FROM event WHERE kind='action' ORDER BY rowid LIMIT 1""",
            )
        packet = self.begin()["packet"]
        self.assertEqual(packet["prior"]["count"], 1)
        self.assertEqual(packet["facts"][-1]["record"]["date"], "2025-03-01")
        self.assertEqual(packet["facts"][-1]["role"], "Earlier example")

    def test_saved_brief_and_lost_match(self):
        self.call("prepareBriefing")
        change(
            self.root,
            "history",
            "UPDATE event SET raw=json_set(raw,'$[8]','120.00') WHERE kind='action' AND amend=1",
        )
        page = self.call("prepareBriefing")
        args = {
            "day": page["day"],
            "checked": page["checked"],
            "token": page["items"][0]["lead"]["token"],
        }
        report = self.call("startReport", **args)
        self.assertIsNone(report["packet"]["prior"])
        self.assertIn("Earlier version", report["text"])
        self.assertIn("$120", report["text"])
        change(self.root, "history", "DELETE FROM event WHERE kind='action'")
        page = self.call("prepareBriefing")
        with self.assertRaises(ValueError):
            self.call("startReport", **args)
        with self.assertRaises(StaleDecision):
            self.call("startReport", token=args["token"])
        missing = self.call(
            "startReport",
            day=page["day"],
            checked=page["checked"],
            token=page["items"][0]["lead"]["token"],
        )
        self.assertIn("Earlier match only", missing["text"])
        self.assertEqual(report, self.call("report", id=report["id"]))

    def test_manual_review_cannot_rewrite_sources(self):
        r = self.begin()
        key = r["id"]
        self.assertEqual(self.begin()["id"], key)
        other = self.call("create", name="Other")["id"]
        self.assertEqual(self.call("reports", case=other)["items"], [])
        with self.assertRaises(ValueError):
            self.call("report", id=key, case=other)
        answer = {"outcome": "challenges", "note": "Compare schedule"}
        for source in (
            None,
            {"kind": "fact", "id": "E99"},
            {"kind": "pin", "id": "outside"},
        ):
            with self.assertRaises(ValueError):
                self.call(
                    "saveReport",
                    version=1,
                    id=key,
                    answers={"terms": dict(answer, source=source)},
                )
        saved = self.call(
            "saveReport",
            version=1,
            id=key,
            answers={
                "terms": dict(
                    answer, source={"kind": "fact", "id": "E01", "label": "bogus"}
                )
            },
        )
        self.assertNotIn("bogus", saved["text"])
        with self.assertRaises(StaleDecision):
            self.call("saveReport", version=1, id=key, answers={})
        reviewed = self.call("reviewReport", version=2, id=key, answers={})
        self.assertTrue(reviewed["reviewed"])
        self.assertIn("Compare schedule", reviewed["text"])
        edited = self.call("saveReport", version=3, id=key, answers={})
        self.assertFalse(edited["reviewed"])
        self.assertEqual(edited["packet"], r["packet"])

    def test_document_requires_digest_locator_and_note(self):
        doc = self.call("upload", name="terms.txt", content="QUJD")["document"]
        key = self.begin()["id"]
        src = {
            "kind": "document",
            "id": doc["id"],
            "sha256": doc["sha256"],
            "locator": "line 1",
        }
        answer = {"outcome": "supports", "note": "Check this line", "source": src}
        for bad in (
            dict(answer, note=""),
            dict(answer, source=dict(src, sha256="bad")),
            dict(answer, source=dict(src, locator="")),
        ):
            with self.assertRaises(ValueError):
                self.call("saveReport", id=key, version=1, answers={"terms": bad})
        r = self.call("saveReport", id=key, version=1, answers={"terms": answer})
        self.assertIn("terms.txt", r["text"])
        self.assertIn(doc["sha256"], r["text"])
        with self.assertRaisesRegex(ValueError, "private report"):
            self.call("removeDocument", document=doc["id"], sha256=doc["sha256"])
        self.call("reviewReport", id=key, version=2)
        self.call("saveReport", id=key, version=3, answers={})
        self.call("removeDocument", document=doc["id"], sha256=doc["sha256"])

    def test_ticker_context_only_and_protected_pin(self):
        r = self.begin("ownership")
        answer = {
            "outcome": "supports",
            "note": "Recheck owner",
            "source": {"kind": "fact", "id": "E01"},
        }
        with self.assertRaisesRegex(ValueError, "ticker"):
            self.call("saveReport", id=r["id"], version=1, answers={"owner": answer})
        self.call(
            "reviewLead",
            token=r["packet"]["token"],
            version=0,
            decision="kept",
            board=True,
        )
        pin = next(
            e
            for e in self.call("open")["entries"]
            if e["kind"] == "history" and e["data"]["record"]["kind"] == "ptr"
        )
        answer.update(
            source={"kind": "pin", "id": pin["key"], "locator": "Owner field"}
        )
        with self.assertRaisesRegex(ValueError, "ticker"):
            self.call("saveReport", id=r["id"], version=1, answers={"owner": answer})
        answer["outcome"] = "inconclusive"
        self.call("saveReport", id=r["id"], version=1, answers={"owner": answer})
        with self.assertRaisesRegex(ValueError, "private report"):
            self.call("remove", entry=pin["key"])
