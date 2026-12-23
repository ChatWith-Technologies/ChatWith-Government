import tempfile
import unittest
from pathlib import Path

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import A, B, fixture
from graph.company_reviews import StaleDecision


class CaseFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)
        self.files = CaseFiles(self.root)
        self.one = self.call("create", name="First case")["id"]
        self.two = self.call("create", name="Second case")["id"]

    def call(self, action, **values):
        return self.files.respond({"action": action, **values})

    def reopen(self, case):
        return CaseFiles(self.root).respond({"action": "open", "case": case})

    def edit(self, case, name, notes, version):
        return self.call("edit", case=case, name=name, notes=notes, version=version)

    def save_company(self, case):
        return self.call("save", case=case, kind="company", id=A)

    def test_separate_cases_preserve_notes_on_reopen(self):
        self.edit(self.one, "First updated", "first private note", 0)
        self.edit(self.two, "Second updated", "second private note", 0)

        self.assertEqual(self.reopen(self.one)["notes"], "first private note")
        self.assertEqual(self.reopen(self.two)["notes"], "second private note")

    def test_stale_edit_is_rejected(self):
        self.edit(self.one, "First updated", "current note", 0)

        with self.assertRaises(StaleDecision):
            self.edit(self.one, "Stale update", "stale note", 0)
        self.assertEqual(self.reopen(self.one)["notes"], "current note")

    def test_removing_one_case_does_not_remove_other_case_entry(self):
        first = self.save_company(self.one)["entries"][0]
        second = self.save_company(self.two)["entries"][0]
        self.assertNotEqual(first["key"], second["key"])

        self.call("remove", case=self.one, entry=first["key"])

        self.assertEqual(self.reopen(self.one)["entries"], [])
        remaining = self.reopen(self.two)["entries"]
        self.assertEqual([entry["key"] for entry in remaining], [second["key"]])
        self.assertEqual(remaining[0]["data"]["center"]["id"], A)

    def test_save_is_idempotent_and_pin_uses_server_graph_data(self):
        saved = self.save_company(self.one)
        key = saved["entries"][0]["key"]
        saved_again = self.save_company(self.one)
        self.assertEqual(len(saved_again["entries"]), 1)
        self.assertEqual(saved_again["entries"][0]["key"], key)

        saved = self.call(
            "save",
            case=self.one,
            kind="pin",
            id=B,
            peer="pac:C123",
            relation="link",
            center={"id": A},
            edge={
                "peer": {"id": A},
                "relation": "gift",
                "url": "https://invalid.example",
            },
        )
        pin = next(entry for entry in saved["entries"] if entry["kind"] == "pin")
        self.assertEqual(pin["data"]["center"]["id"], B)
        self.assertEqual(pin["data"]["edge"]["peer"]["id"], "pac:C123")
        self.assertEqual(pin["data"]["edge"]["relation"], "link")
        self.assertEqual(pin["data"]["edge"]["date"], "2026-01-02")
        self.assertEqual(pin["data"]["edge"]["url"], "https://www.fec.gov/committee/")

    def test_nested_view_requires_real_links_and_original_snapshot(self):
        import sqlite3

        from graph.explorer import search

        results = search(self.root / "connections.sqlite", "Example", "company")
        self.assertIn(B, {r["id"] for r in results})
        self.assertNotIn("pac:C123", {r["id"] for r in results})
        branch = {
            "peer": "pac:C123",
            "relation": "link",
            "shown": 6,
            "offset": 2,
            "children": [
                {"peer": "member:one", "relation": "gift", "offset": 1, "shown": 3}
            ],
        }
        state = {
            "mode": "branches",
            "id": B,
            "trail": [A],
            "within": "PAC",
            "zoom": 1.4,
            "left": 250,
            "branches": [branch],
        }

        def save_view():
            return self.call("save", case=self.one, kind="view", name="Map", view=state)

        key = save_view()["entries"][0]["key"]
        view = self.call("entry", case=self.one, entry=key)
        self.assertEqual(
            view["branches"][0]["children"][0]["edge"]["date"], "2025-03-04"
        )
        self.assertEqual(
            (view["within"], view["left"], view["zoom"]), ("PAC", 250, 1.4)
        )
        with self.assertRaises(ValueError):
            self.call("entry", case=self.two, entry=key)
        branch["children"][0]["peer"] = A
        with self.assertRaises(ValueError):
            save_view()
        db = sqlite3.connect(self.root / "connections.sqlite")
        try:
            db.execute("UPDATE meta SET data=replace(data,?,?)", ("b" * 64, "c" * 64))
            db.commit()
        finally:
            db.close()
        self.assertEqual(self.call("list")["cases"], [])
        with self.assertRaises(ValueError):
            self.reopen(self.one)


if __name__ == "__main__":
    unittest.main()
