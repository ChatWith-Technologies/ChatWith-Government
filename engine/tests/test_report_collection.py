"""Synthetic public filing rows. No server or external sources required."""

import gzip
import hashlib
import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from app.case_brief import compare_cases
from app.filing_sources import digest, excerpt
from engine.tests.test_case_leads import leads_fixture
from graph.company_reviews import StaleDecision

FILING = "df43feb5-5b87-40ad-ba35-628f383b54f4"
AMENDMENT = "201418ac-472b-4593-895b-678c037c0ade"
QUOTE = "\U0001f4c4 H.R. 1\u2028Public works"
BASE = [
    "lda",
    FILING,
    "d" * 64,
    "11:12",
    "2025",
    "fourth_quarter",
    "Q4",
    "2026-01-08",
    "300",
    None,
    "capture",
    2,
    3,
]
REVISION = [
    "lda",
    AMENDMENT,
    "a" * 64,
    "11:12",
    "2025",
    "fourth_quarter",
    "4A",
    "2026-01-18",
    "450",
    None,
    "new",
    3,
    4,
]
GIFT = [
    "gift",
    2026,
    "100",
    "file",
    "C123",
    "C234",
    "tx",
    "2026-01-07",
    "250",
    "Q4",
    "N",
    True,
    "newfile",
    "image",
]
PTR = [
    "ptr",
    "trade-2",
    "report",
    "a" * 64,
    2,
    "2026-01-06",
    "spouse",
    "purchase",
    "1001 to 15000",
    "TEST",
    "Description",
    "Read the attachment",
    "2026-01-07",
    "new",
    "TEST",
]


def insert_lda(db, raw, text):
    part = dict(
        excerpt(text, "description"),
        index=0,
        bill="119-HR-1",
        context="Reporting year",
        match="/lobbying_activities/0/description",
    )
    db.execute(
        "INSERT INTO lda VALUES(?,?,?,?,?,?,?,?,?)",
        (*raw[1:8], json.dumps(raw + [digest(text)]), json.dumps([part])),
    )


def example(folder):
    api, cid = leads_fixture(folder)
    with closing(sqlite3.connect(folder / "filings.sqlite")) as db:
        db.executescript("""
        CREATE TABLE meta(checked);
        INSERT INTO meta VALUES ('2026-02-01');
        CREATE TABLE lda(filing,digest,client,year,period,code,posted,raw,quotes);
        CREATE TABLE gift(cycle TEXT,id,file,pac,receiver,tx,superseded,raw);
        CREATE TABLE ptr(id,raw);
        CREATE TABLE link(original,amended,status);
        """)
        insert_lda(db, BASE, QUOTE)
        db.execute("INSERT INTO ptr VALUES(?,?)", (PTR[1], json.dumps(PTR)))
        db.execute("INSERT INTO link VALUES('trade-2','other','proposed')")
        other = GIFT.copy()
        other[2:4] = ["101", "newfile"]
        other[8:13] = ["150", "Q4", "A", False, None]
        for row in (GIFT, other):
            db.execute(
                "INSERT INTO gift VALUES(?,?,?,?,?,?,?,?)",
                (*row[1:7], row[12], json.dumps(row)),
            )
        db.commit()
    return api, cid


def amend(folder):
    with closing(sqlite3.connect(folder / "filings.sqlite")) as db:
        insert_lda(db, REVISION, "H.R. 1 corrected summary")
        db.commit()


def bridge_fixture(path):
    # Offline stream helper for local filing extraction tests.
    with gzip.open(path, "wt", encoding="utf8") as f:
        for row in [
            ["snapshot", "2026-02-01"],
            BASE + [["119-HR-1"], [{"description": QUOTE}]],
            REVISION + [["119-HR-1"], [{"description": "H.R. 1 " + "word " * 250}]],
            PTR,
            GIFT,
            ["end"],
        ]:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


class CollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.api, self.cid = example(self.folder)

    def call(self, action, **data):
        return self.api.respond({"case": self.cid, "action": action, **data})

    def begin(self, rule="measure"):
        lead = self.call("leads", rule=rule)["items"][0]
        return self.call("startReport", token=lead["token"])

    def test_daily_reopens_only_for_changes_preserving_citations(self):
        item = self.begin()
        key = item["id"]
        self.assertIn("Public works", item["text"])
        self.assertIn(digest(QUOTE), item["text"])
        self.assertEqual(
            item["collection"]["sources"][0]["quotes"][0]["end"], len(QUOTE)
        )
        answer = {
            "outcome": "inconclusive",
            "note": "Read the summary",
            "source": {"id": "S01", "kind": "supplement", "label": "invented"},
        }
        self.call(
            "saveReport",
            id=key,
            version=1,
            answers={"position": answer},
            memo="Retain this",
        )
        reviewed = self.call("reviewReport", id=key, version=2)
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            db.execute("UPDATE lda SET raw=json_set(raw,'$[10]','recaptured')")
            db.commit()
        self.assertEqual(compare_cases(self.api), 0)
        self.assertTrue(self.call("report", id=key)["reviewed"])
        amend(self.folder)
        self.assertEqual(compare_cases(self.api), 0)
        changed = self.call("report", id=key)
        self.assertFalse(changed["reviewed"])
        self.assertTrue(self.call("reports")["items"][0]["pending"])
        self.assertEqual(changed["packet"], item["packet"])
        self.assertEqual(changed["notes"], reviewed["notes"])
        self.assertNotIn("invented", changed["text"])
        self.assertIn("300 \u2192 450", changed["text"])
        self.assertIn("Possible related", changed["text"])
        with self.assertRaises(StaleDecision):
            self.call("collectReport", id=key, version=3)
        with self.assertRaises(ValueError):
            self.call(
                "saveReport",
                id=key,
                version=4,
                answers={
                    "position": dict(
                        answer,
                        outcome="supports",
                        source={"kind": "supplement", "id": "S02"},
                    )
                },
            )
        reviewed = self.call("reviewReport", id=key, version=4)
        self.assertFalse(reviewed["collection"]["pending"])
        self.assertEqual(self.call("collectReport", id=key, version=5)["version"], 5)

    def test_prior_attachments_become_context_only(self):
        key = self.begin()["id"]
        answer = {
            "outcome": "supports",
            "note": "Check records",
            "source": {"kind": "supplement", "id": "S01"},
        }
        self.call("saveReport", id=key, version=1, answers={"position": answer})
        (self.folder / "filings.sqlite").unlink()
        result = self.call("collectReport", id=key, version=2)
        self.assertIn("Earlier citation only", result["text"])
        with self.assertRaisesRegex(ValueError, "Older copies"):
            self.call("reviewReport", id=key, version=3)
        answer["outcome"] = "inconclusive"
        self.call("saveReport", id=key, version=3, answers={"position": answer})
        self.assertTrue(self.call("reviewReport", id=key, version=4)["reviewed"])

    def test_missing_source_retains_original_and_stays_case_local(self):
        item = self.begin()
        (self.folder / "filings.sqlite").unlink()
        r = self.call("collectReport", id=item["id"], version=1)
        self.assertIn("Older copy only", r["text"])
        self.assertIn("Public works", r["text"])
        self.assertIn("Could not verify", r["text"])
        other = self.call("create", name="Other")["id"]
        with self.assertRaises(ValueError):
            self.call("collectReport", case=other, id=item["id"], version=2)

    def test_do_not_pair_by_name_or_year(self):
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            for code in ("4T", "4@", "RA", "1A"):
                row = REVISION.copy()
                row[6] = code
                insert_lda(db, row, "Wrong quarter")
            for i in (3, 4, 5):
                row = REVISION.copy()
                row[i] = "unrelated"
                insert_lda(db, row, "Wrong quarter")
            db.commit()
        self.assertNotIn("Wrong quarter", self.begin()["text"])

    def test_tampered_quote_and_changed_digest_are_held(self):
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            db.execute(
                "UPDATE lda SET quotes=json_set(quotes,'$[0].text','unverified prose')"
            )
            db.commit()
        item = self.begin()
        self.assertFalse(item["collection"]["sources"])
        self.assertNotIn("unverified prose", item["text"])
        amend(self.folder)
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            db.execute("UPDATE lda SET digest='mismatch'")
            db.commit()
        self.assertFalse(
            self.call("collectReport", id=item["id"], version=1)["collection"][
                "sources"
            ]
        )

    def test_disclosure_proposal_excluded_and_explicit_gift_compared(self):
        r = self.begin("ownership")
        self.assertIn("proposed trade amendment", r["text"])
        self.assertIn("Read the attachment", r["text"])
        self.assertNotIn("Linked disclosure comparison", r["text"])
        self.assertIn("250 \u2192 150", self.begin("campaign")["text"])
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            db.execute("UPDATE gift SET tx='different' WHERE id='101'")
            db.commit()
        latest = self.call("collectReport", id=self.begin("campaign")["id"], version=1)
        self.assertFalse(
            any(
                s["current"] and s["title"].startswith("Linked contribution")
                for s in latest["collection"]["sources"]
            )
        )

    def test_award_archive_and_supplement_citations(self):
        r = self.begin("award")
        self.assertIn("Next indexed award action", r["text"])
        self.assertTrue(
            next(
                s
                for s in r["collection"]["sources"]
                if s["title"] == "Next indexed award action"
            )["context"]
        )
        answer = {
            "outcome": "supports",
            "note": "Check",
            "source": {"id": "S99", "kind": "supplement"},
        }
        with self.assertRaises(ValueError):
            self.call("saveReport", id=r["id"], version=1, answers={"terms": answer})

    def test_accepted_trade_link_and_conflicting_document(self):
        second = PTR.copy()
        second[1:4] = ["other", "second", "c" * 64]
        second[8] = "corrected band"
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            db.execute("INSERT INTO ptr VALUES(?,?)", (second[1], json.dumps(second)))
            db.execute("UPDATE link SET status='accepted'")
            db.commit()
        report = self.begin("ownership")
        self.assertIn("corrected band", report["text"])
        self.assertTrue(all(s["context"] for s in report["collection"]["sources"]))
        with closing(sqlite3.connect(self.folder / "filings.sqlite")) as db:
            db.execute(
                "UPDATE ptr SET raw=json_set(raw,'$[3]','changed') WHERE id='trade-2'"
            )
            db.commit()
        updated = self.call("collectReport", id=report["id"], version=1)
        self.assertFalse(any(s["current"] for s in updated["collection"]["sources"]))

    def test_archive_footnote_row_link_and_digest(self):
        from app.filing_archives import sec

        q = self.folder / "insider"
        q.mkdir()
        path = q / "2026q1_form345.zip"
        submission = "ACCESSION_NUMBER\tISSUERCIK\tDOCUMENT_TYPE\tFILING_DATE\tREMARKS\nacc\t00123\t4\t07-JAN-2026\tRemarks\n"
        trade = "ACCESSION_NUMBER\tNONDERIV_TRANS_SK\tTRANS_DATE\tTRANS_CODE\tTRANS_SHARES_FN\nacc\t1\t06-JAN-2026\tP\tF1\nacc\t2\t06-JAN-2026\tP\tF2\n"
        notes = "ACCESSION_NUMBER\tFOOTNOTE_ID\tFOOTNOTE_TXT\nacc\tF1\tSchedule A\nacc\tF2\tOther line\n"
        with zipfile.ZipFile(path, "w") as z:
            for name, raw in (
                ("SUBMISSION", submission),
                ("NONDERIV_TRANS", trade),
                ("FOOTNOTES", notes),
            ):
                z.writestr(name + ".tsv", raw)
        d = {
            "Quarterly extract": path.name,
            "SEC table": "NONDERIV_TRANS",
            "Accession": "acc",
            "Filed": "2026-01-07",
            "Archive SHA-256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "Issuer CIK": "123",
            "Form": "4",
            "Row": "1",
            "Reported trade date": "06-JAN-2026",
            "Transaction code": "P",
        }
        records = []
        gaps = []
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(
                "CREATE TABLE event(a,kind,raw,stamp,amend);CREATE TABLE meta(data);"
            )
            db.execute(
                "INSERT INTO meta VALUES(?)",
                (json.dumps({"insiders": {"2026q1": ["address", "sha"]}}),),
            )
            raw = [
                "trade",
                "123",
                "acc",
                "4",
                "2026-01-07",
                "2026-01-06",
                "",
                "TEST",
                [["123"]],
                "NONDERIV_TRANS",
                "1",
                "Stock",
                "D",
                "",
                "12",
                "",
                "06-JAN-2026",
                "P",
                "10",
                "2",
                "A",
                [],
                "2026q1",
            ]
            db.execute(
                "INSERT INTO event VALUES('sec:123','trade',?,'2026-01-06',0)",
                (json.dumps(raw),),
            )
            raw[2:5] = ["later", "4/A", "2026-01-10"]
            raw[6] = "07-JAN-2026"
            raw[18] = "15"
            db.execute(
                "INSERT INTO event VALUES('sec:123','trade',?,'2026-01-06',1)",
                (json.dumps(raw),),
            )
            sec(self.folder, db, d, records.append, gaps.append)
            self.assertEqual(
                [q["text"] for q in records[0]["quotes"]], ["Schedule A", "Remarks"]
            )
            self.assertIn("Quantity · 10 → 15", records[1]["details"])
            self.assertTrue(records[1]["context"])
            with self.assertRaises(ValueError):
                sec(
                    self.folder,
                    db,
                    {**d, "Archive SHA-256": "wrong"},
                    records.append,
                    gaps.append,
                )
