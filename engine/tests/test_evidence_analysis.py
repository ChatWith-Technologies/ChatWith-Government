"""Private analysis checks with deterministic test doubles. No model downloads."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.evidence_passages import overlap
from engine.tests.test_report_collection import amend, example
from graph.company_reviews import StaleDecision


def conflict(folder, pairs):
    return [(0.999, 0, 0) for _ in pairs]


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = example(self.root)
        self.score = patch("app.evidence_reader.score", side_effect=conflict).start()
        self.addCleanup(patch.stopall)

    def req(self, action, **body):
        return self.api.respond({"case": self.cid, "action": action, **body})

    def upload(self, name, text):
        return self.req(
            "upload",
            name=name + ".txt",
            content=base64.b64encode(text.encode()).decode(),
        )["document"]

    def lead(self, rule="measure"):
        return self.req(
            "startReport", token=self.req("leads", rule=rule)["items"][0]["token"]
        )

    def test_same_scope_before_language(self):
        def pair(a, b):
            return overlap(
                {"source": "1", "text": a, "anchors": ["project"]},
                {"source": "2", "text": b, "anchors": ["project"]},
            )

        self.assertGreater(
            pair(
                "The payment for project 123 was $325.",
                "The payment for project 123 was $875.",
            ),
            0.4,
        )
        for first, second in (
            ("2025", "2026"),
            ("2025-01-04", "2025-01-05"),
            ("AB34", "AB35"),
            ("Q1", "Q2"),
            ("H.R. 1", "H.R. 2"),
            ("123", "234"),
        ):
            self.assertEqual(
                pair(
                    f"The payment for {first} was $350.",
                    f"The payment for {second} was $300.",
                ),
                0,
            )

    def test_document_only_conflict_and_no_cross_case(self):
        self.cid = self.req("create", name="Only files")["id"]
        with self.assertRaises(ValueError):
            self.req("startDocumentReport")
        self.upload("first", "The first payment for project 44 was $350.")
        self.upload("second", "The first payment for project 44 was $500.")
        report = self.req("startDocumentReport", packet={"facts": ["untrusted"]})
        self.assertEqual(len(report["analysis"]["comparisons"]), 1)
        self.assertIn("first.txt", report["text"])
        self.assertIn("second.txt", report["text"])
        self.assertNotIn("untrusted", report["text"])
        self.assertNotIn("HISTORY AND ALTERNATIVES", report["text"])
        self.assertNotIn("this lead", report["analysis"]["scope"])
        self.assertEqual(report["id"], self.req("startDocumentReport")["id"])
        other = self.req("create", name="Empty")["id"]
        with self.assertRaises(ValueError):
            self.req("report", case=other, id=report["id"])

    def test_matching_files_and_passages_only(self):
        self.upload("third", "Another unrelated supplier objects to H.R. 222.")
        self.upload(
            "first", "Example Company supported H.R. 1. Contact note@example.org"
        )
        self.upload(
            "second", "Example Company opposed H.R. 1. Contact note@example.org"
        )
        r = self.lead()
        self.assertEqual(r["analysis"]["coverage"]["matched"], 2)
        self.assertIn("REDACTED-EMAIL", r["text"])
        self.assertNotIn("note@example.org", r["text"])
        self.assertNotIn("third.txt", r["text"])
        self.assertTrue(
            all(
                p["passage"].startswith("psg:")
                for p in r["analysis"]["passages"].values()
            )
        )

    def test_one_way_disagreement_does_not_count(self):
        self.upload("first", "The project ended May 1.")
        self.upload("second", "The project ended July 1.")
        self.score.side_effect = lambda folder, pairs: (
            [(0.99, 0, 0)] + [(0, 0, 1)] * (len(pairs) - 1)
        )
        report = self.req("startDocumentReport")
        self.assertFalse(report["analysis"]["comparisons"])
        self.assertIn("No strong disagreement", report["analysis"]["reason"])

    def test_revision_is_not_a_contradiction(self):
        amend(self.root)
        r = self.lead()
        self.assertEqual(r["analysis"]["priority"], "revision")
        self.assertIn("S02", r["analysis"]["refs"])
        self.assertIn("Compare the filing versions", r["text"])

    def test_reader_failure_keeps_evidence_accessible(self):
        self.upload("first", "Example Company supports H.R. 1.")
        self.score.side_effect = RuntimeError("do not leak source details")
        r = self.lead()
        self.assertEqual(r["analysis"]["coverage"]["reader"], "unavailable")
        self.assertIn("Local text reader unavailable", r["text"])
        self.assertNotIn("do not leak", r["text"])
        self.assertIn("SOURCE RECORDS", r["text"])

    def test_changed_files_reopen_and_removed_text_disappears(self):
        self.upload("first", "The project ended May 1.")
        d = self.upload("second", "The project ended July 1.")
        r = self.req("startDocumentReport")
        self.req("reviewReport", id=r["id"], version=1)
        self.upload("second", "The project ended July 1.")
        self.assertTrue(self.req("report", id=r["id"])["reviewed"])
        self.req("removeDocument", document=d["id"], sha256=d["sha256"])
        latest = self.req("report", id=r["id"])
        self.assertFalse(latest["reviewed"])
        self.assertNotIn("July 1", latest["text"])
        self.assertTrue(latest["collection"]["pending"])
        with self.assertRaises(StaleDecision):
            self.req("reviewReport", id=r["id"], version=2)

    def test_changed_inputs_block_stale_review(self):
        self.upload("first", "The project ended May 1.")
        r = self.req("startDocumentReport")
        self.upload("second", "The project ended July 1.")
        with self.assertRaises(StaleDecision):
            self.req("reviewReport", id=r["id"], version=1)
        latest = self.req("report", id=r["id"])
        self.assertTrue(latest["analysis"]["comparisons"])
        self.assertGreater(latest["version"], 1)
        with self.assertRaises(StaleDecision):
            self.req("reviewReport", id=r["id"], version=1)

    def test_changed_inputs_block_stale_save(self):
        self.upload("first", "The project ended May 1.")
        r = self.req("startDocumentReport")
        self.upload("second", "The project ended July 1.")
        with self.assertRaises(StaleDecision):
            self.req("saveReport", id=r["id"], version=1, answers={})
        with self.assertRaises(StaleDecision):
            self.req("reviewReport", id=r["id"], version=1)
        latest = self.req("report", id=r["id"])
        self.assertTrue(latest["collection"]["pending"])
        self.assertIn("July 1", latest["text"])

    def test_redact_across_cut_and_keep_offsets(self):
        phone = "(202) 555-0100"
        content = "Start " + "abc " * 76 + phone + " for details on the payment."
        self.score.side_effect = lambda folder, pairs: [(0, 1, 0)] * len(pairs)
        self.upload("first", content)
        r = self.req("startDocumentReport")
        for part in ("202", "555-0100"):
            self.assertFalse(
                any(part in p["text"] for p in r["analysis"]["passages"].values())
            )
        self.assertNotIn("555-0100", r["text"])
        self.assertIn("to " + str(len(content)), r["text"])

    def test_file_digest_and_limits(self):
        d = self.upload("first", "The project ended May 1.")
        self.api.last_store._stored_path(d["id"], d["name"]).write_bytes(
            b"Changed copy"
        )
        r = self.req("startDocumentReport")
        self.assertEqual(r["analysis"]["coverage"]["skipped"], 1)
        self.assertNotIn("Changed copy", r["text"])
