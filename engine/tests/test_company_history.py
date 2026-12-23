"""Company-scoped history, immutable receipts and case isolation."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import A, fixture


def example(root):
    fixture(root)
    with closing(sqlite3.connect(root / "history.sqlite")) as db:
        db.executescript("""CREATE TABLE meta(data TEXT);
        CREATE TABLE event(a TEXT,b TEXT,stamp TEXT,kind TEXT,amend INTEGER,ownership INTEGER,
        label TEXT,raw TEXT,superseded INTEGER DEFAULT 0);""")
        meta = {
            "snapshot": "b" * 64,
            "checked": "2026-12-22",
            "archives": {"FY2026_All_Contracts_Full_20261106.zip": "b" * 64},
        }
        db.execute("insert into meta values(?)", (json.dumps(meta),))
        for i in range(41):
            stamp = "2025-10-12" if i else "2025-10-11"
            row = [
                "sec",
                123,
                stamp,
                "4" if i else "4/A",
                f"0000000123-25-{i:06d}",
                stamp,
                "line:1",
                "a" * 64,
                1,
            ]
            db.execute(
                "insert into event values('sec:123','',?,'sec',?,1,'',?,0)",
                (stamp, i == 0, json.dumps(row)),
            )
        lead = [
            "gleif",
            "abc",
            "other",
            "IS_DIRECTLY_CONSOLIDATED_BY",
            "ACTIVE",
            "PUBLISHED",
            None,
            None,
            "e",
            42,
            "https://goldencopy.gleif.org/edition.zip",
            "b" * 64,
        ]
        db.execute(
            "insert into event values('lei:abc','lei:other','','gleif',0,1,'Date unknown',?,0)",
            (json.dumps(lead),),
        )
        db.commit()
    api = CaseFiles(root)
    cid = api.respond({"action": "create", "name": "Sample"})["id"]
    api.respond({"action": "save", "case": cid, "kind": "company", "id": "sec:123"})
    return api, cid


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api, self.cid = example(self.root)

    def call(self, action="history", **args):
        return self.api.respond(dict(action=action, case=self.cid, **args))

    def pin(self, r):
        entries = self.call("save", kind="history", row=r["id"], key=r["key"])[
            "entries"
        ]
        return next(e["key"] for e in entries if e["kind"] == "history")

    def test_pages_filters_and_no_lost_ties(self):
        first = self.call(mode="ownership")
        self.assertEqual(first["total"], 42)
        second = self.call(offset=40)
        self.assertEqual(
            len({r["key"] for r in first["records"] + second["records"]}), 42
        )
        self.assertEqual(second["records"][-1]["date"], "")
        self.assertEqual(self.call(linked=False)["total"], 41)
        self.assertEqual(self.call(mode="amended")["total"], 1)
        self.assertEqual(self.call(query="0000000123-25-000007")["total"], 1)
        self.assertEqual(self.call(**{"from": "2025-10-12"})["total"], 40)
        self.assertEqual(self.call(oldest=True)["records"][0]["date"], "2025-10-11")
        self.assertEqual(self.call(source="lda")["total"], 0)
        with self.assertRaises(ValueError):
            self.call(to="2025-02-31")

    def test_future_date_keeps_the_warning_with_the_pin(self):
        with closing(sqlite3.connect(self.root / "history.sqlite")) as db:
            db.execute("update event set stamp='2027-02-01' where rowid=1")
            db.commit()
        r = self.call()["records"][0]
        self.assertIn("Dated after export", r["title"])
        self.pin(r)
        self.assertIn(
            "after the local export",
            next(e for e in self.call("board")["events"] if e["pin"])["record"][
                "limit"
            ],
        )

    def test_case_scope_and_snapshot(self):
        r = self.call()["records"][0]
        with self.assertRaises(ValueError):
            self.pin(dict(r, key="x"))
        self.cid = self.api.respond({"action": "create", "name": "Different"})["id"]
        self.call("save", kind="company", id=A)
        self.assertEqual(self.call()["total"], 0)
        with self.assertRaises(ValueError):
            self.call(company="sec:123")
        with self.assertRaises(ValueError):
            self.pin(r)
        with closing(sqlite3.connect(self.root / "history.sqlite")) as db:
            db.execute("update meta set data=?", (json.dumps({"snapshot": "a" * 64}),))
            db.commit()
        with self.assertRaisesRegex(ValueError, "another graph"):
            self.call()

    def test_receipt_survives_restart_and_missing_index(self):
        r = self.call(mode="amended")["records"][0]
        key = self.pin(r)
        self.assertEqual(key, self.pin(r))
        self.call(
            "saveFinding",
            title="Filing",
            status="checked",
            sources=[{"kind": "pin", "id": key, "role": "supports"}],
        )
        self.api = CaseFiles(self.root)
        (self.root / "history.sqlite").unlink()
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.call()
        event = next(e for e in self.call("board")["events"] if e["pin"] == key)
        self.assertEqual(event["record"]["detail"], r["detail"])
        with self.assertRaisesRegex(ValueError, "cited"):
            self.call("remove", entry=key)

    def test_unreviewed_relationship_is_context_only(self):
        key = self.pin(self.call(source="gleif")["records"][0])
        with self.assertRaisesRegex(ValueError, "context"):
            self.call(
                "saveFinding",
                title="Lead",
                status="checked",
                sources=[{"kind": "pin", "id": key, "role": "supports"}],
            )


if __name__ == "__main__":
    unittest.main()
