"""Synthetic insider positions, event dates, corrections and source retention."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from engine.tests.test_company_history import example


def sample(root):
    api, cid = example(root)
    with closing(sqlite3.connect(root / "history.sqlite")) as db:
        meta = json.loads(db.execute("select data from meta").fetchone()[0])
        meta["insiders"] = {
            "2026q1": ["https://www.sec.gov/files/2026q1_form345.zip", "a" * 64, {}]
        }
        db.execute("update meta set data=?", (json.dumps(meta),))
        for i, (kind, form, stamp, amount, balance) in enumerate(
            [
                ("holding", "3", "2025-12-31", "", "2000"),
                ("trade", "4", "2026-01-04", "10.125", "2010.125"),
                ("trade", "4/A", "2026-01-04", "11.125", "2011.125"),
                ("trade", "4", "2026-01-04", "12", ""),
            ]
        ):
            group = [["12345", "Sample Reporter", "Officer", "President"]]
            if i == 3:
                group.append(["56789", "Co-reporter", "Director", ""])
            row = [
                kind,
                "123",
                f"0000000123-26-{i:06d}",
                form,
                "2026-01-07",
                stamp,
                "",
                "TEST",
                group,
                "DERIV_TRANS"
                if i == 3
                else ("NONDERIV_TRANS" if i else "NONDERIV_HOLDING"),
                str(i),
                "Common Stock",
                "D",
                "",
                "" if i == 3 else balance,
                "",
                stamp,
                "P" if i else "",
                amount,
                "0" if i == 1 else "",
                "A",
                ["Common", "4", "2027", "120"] if i == 3 else [],
                "2026q1",
            ]
            db.execute(
                "insert into event values('sec:123','',?,?,?,1,?,?,0)",
                (
                    stamp,
                    kind,
                    form.endswith("/A"),
                    ("a" if i == 3 else "b") * 64,
                    json.dumps(row),
                ),
            )
        db.commit()
    return api, cid


class InsiderTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.api, self.cid = sample(Path(t.name))

    def records(self, **kw):
        return self.api.respond(dict(action="history", case=self.cid, **kw))["records"]

    def test_series_keeps_correction_and_report_date(self):
        rows = self.records(series="b" * 64, oldest=True)
        self.assertEqual([r["form"] for r in rows], ["3", "4", "4/A"])
        self.assertEqual(rows[0]["dateLabel"], "Report period")
        self.assertEqual(rows[1]["date"], "2026-01-04")
        self.assertEqual(rows[1]["filed"], "2026-01-07")
        self.assertIn("10.125 shares acquired at $0.00", rows[1]["action"])
        self.assertEqual(rows[2]["position"], "2,011.125 shares")
        self.assertIn("amendment", rows[2]["limit"])
        self.assertEqual(len(self.records(source="trade", mode="amended")), 1)
        self.assertEqual(len(self.records(mode="actions")), 3)
        self.assertEqual(len(self.records(source="trade", query="12345")), 3)
        self.assertEqual(len(self.records(mode="positions")), 4)
        self.assertEqual(len(self.records(mode="buys")), 3)
        self.assertEqual(len(self.records(mode="sales")), 0)
        self.assertEqual(len(self.records(mode="ordinary")), 3)
        self.assertEqual(len(self.records(mode="derivatives")), 1)
        with self.assertRaises(ValueError):
            self.records(series="bad")

    def test_joint_derivative_is_one_event(self):
        (r,) = self.records(query="Co-reporter")
        self.assertIn("Joint filing", r["limit"])
        self.assertEqual(r["position"], "Quantity unknown")
        self.assertEqual(r["instrument"], "Derivative")
        self.assertIn("12 units", r["action"])
        self.assertNotIn("$0", r["action"])
        self.assertIn("0000000123-26-000003-index.html", r["url"])
        self.api.respond(
            {
                "action": "save",
                "case": self.cid,
                "kind": "history",
                "row": r["id"],
                "key": r["key"],
            }
        )
        entries = self.api.respond({"action": "board", "case": self.cid})["events"]
        self.assertEqual(
            next(e for e in entries if e["pin"])["record"]["detail"], r["detail"]
        )
