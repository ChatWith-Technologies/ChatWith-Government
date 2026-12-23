import base64
import tempfile
import unittest
from pathlib import Path

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import B, fixture
from graph.company_reviews import StaleDecision


class CaseBoardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)
        self.files = CaseFiles(self.root)
        self.case = self.call("create", name="Synthetic case")["id"]

    def call(self, action, **values):
        return self.files.respond({"action": action, **values})

    def save_pin(self, case=None):
        result = self.call(
            "save",
            case=case or self.case,
            kind="pin",
            id=B,
            peer="pac:C123",
            relation="link",
        )
        return next(e for e in result["entries"] if e["kind"] == "pin")

    def upload(self, case=None):
        raw = b"Synthetic local evidence."
        result = self.call(
            "upload",
            case=case or self.case,
            name="evidence.txt",
            content=base64.b64encode(raw).decode("ascii"),
        )
        return result["document"]

    @staticmethod
    def citation(record, kind):
        ref = {
            "kind": kind,
            "id": record["key" if kind == "pin" else "id"],
            "role": "supports",
        }
        if kind == "document":
            ref["sha256"] = record["sha256"]
        return ref

    def test_saved_company_and_pin_are_deduplicated_on_board(self):
        pin = self.save_pin()
        for _ in range(2):
            self.call("save", case=self.case, kind="company", id=B)
            self.save_pin()
        entries = self.call("open", case=self.case)["entries"]
        board = self.call("board", case=self.case)
        self.assertEqual(len(entries), 2)
        self.assertEqual({e["kind"] for e in entries}, {"company", "pin"})
        self.assertEqual(len(board["events"]), 1)
        self.assertEqual(board["events"][0]["pin"], pin["key"])

    def test_finding_save_edit_reload_remove_and_stale_edit(self):
        pin, doc = self.save_pin(), self.upload()
        refs = [self.citation(pin, "pin"), self.citation(doc, "document")]
        saved = self.call(
            "saveFinding",
            case=self.case,
            title="Original",
            status="checked",
            sources=refs,
        )
        edited = self.call(
            "saveFinding",
            case=self.case,
            id=saved["id"],
            version=saved["version"],
            title="Edited",
            status="checked",
            notes="Synthetic note",
            sources=refs,
        )
        with self.assertRaises(StaleDecision):
            self.call(
                "saveFinding",
                case=self.case,
                id=saved["id"],
                version=saved["version"],
                title="Stale",
                status="checked",
                sources=refs,
            )
        board = CaseFiles(self.root).respond({"action": "board", "case": self.case})
        finding = board["findings"][0]
        self.assertEqual((finding["title"], finding["version"]), ("Edited", 2))
        self.assertEqual({r["kind"] for r in finding["sources"]}, {"pin", "document"})
        removed = self.call(
            "removeFinding", case=self.case, id=saved["id"], version=edited["version"]
        )
        self.assertTrue(removed["removed"])
        self.assertEqual(self.call("board", case=self.case)["findings"], [])

    def test_citations_from_another_case_are_rejected(self):
        pin, doc = self.save_pin(), self.upload()
        other = self.call("create", name="Other synthetic case")["id"]
        for ref in (self.citation(pin, "pin"), self.citation(doc, "document")):
            with self.subTest(kind=ref["kind"]), self.assertRaises(ValueError):
                self.call(
                    "saveFinding",
                    case=other,
                    title="Wrong case",
                    status="checked",
                    sources=[ref],
                )
        self.assertEqual(self.call("board", case=other)["findings"], [])

    def test_cited_pin_and_document_cannot_be_deleted(self):
        pin, doc = self.save_pin(), self.upload()
        pin_ref, doc_ref = self.citation(pin, "pin"), self.citation(doc, "document")
        saved = self.call(
            "saveFinding",
            case=self.case,
            title="Guarded",
            status="checked",
            sources=[pin_ref, doc_ref],
        )
        with self.assertRaisesRegex(ValueError, "cited"):
            self.call("remove", case=self.case, entry=pin["key"])
        with self.assertRaisesRegex(ValueError, "cited"):
            self.call(
                "removeDocument",
                case=self.case,
                document=doc["id"],
                sha256=doc["sha256"],
            )
        saved = self.call(
            "saveFinding",
            case=self.case,
            id=saved["id"],
            version=saved["version"],
            title="Guarded",
            status="checked",
            sources=[doc_ref],
        )
        self.call("remove", case=self.case, entry=pin["key"])
        self.call(
            "saveFinding",
            case=self.case,
            id=saved["id"],
            version=saved["version"],
            title="Guarded",
            status="question",
            sources=[],
        )
        self.call(
            "removeDocument", case=self.case, document=doc["id"], sha256=doc["sha256"]
        )

    def test_document_integrity_and_invalid_dates(self):
        doc = self.upload()
        citation = self.citation(doc, "document")

        def save(ref, date):
            return self.call(
                "saveFinding",
                case=self.case,
                title="Review",
                status="draft",
                sources=[ref],
                date=date,
            )

        with self.assertRaises(ValueError):
            save(citation, "2025-02-29")
        with self.assertRaises(ValueError):
            save(citation | {"sha256": "0" * 64}, "2025")
        store = self.files.last_store
        store._stored_path(doc["id"], doc["name"]).write_bytes(b"Other content")
        with self.assertRaises(ValueError):
            save(citation, "2025")
        with self.assertRaisesRegex(ValueError, "receipt check"):
            self.call("preview", case=self.case, document=doc["id"])
        self.assertEqual(self.call("board", case=self.case)["findings"], [])

    def test_unreviewed_parent_is_only_context_and_saved_ends_count_once(self):
        from graph.explorer import build_index

        parent = "lei:parent"
        child = "lei:child"
        build_index(
            self.root / "connections.sqlite",
            [(child, "lei", "Child"), (parent, "lei", "Group")],
            [
                (
                    child,
                    parent,
                    "parent",
                    "2025-08-31",
                    "https://goldencopy.gleif.org/example.zip",
                )
            ],
            info={"sha256": "d" * 64, "checked": "2025-09-12T00:00:00", "omitted": 0},
        )
        case = self.call("create", name="Ownership")["id"]
        for key in (parent, child):
            self.call("save", case=case, kind="company", id=key)
        self.assertEqual(len(self.call("board", case=case)["events"]), 1)
        result = self.call(
            "save", case=case, kind="pin", id=parent, peer=child, relation="parent"
        )
        ref = self.citation(result["entries"][0], "pin")
        with self.assertRaisesRegex(ValueError, "context"):
            self.call(
                "saveFinding", case=case, status="checked", title="Test", sources=[ref]
            )
        self.call(
            "saveFinding",
            case=case,
            status="draft",
            title="Test",
            sources=[ref | {"role": "context"}],
        )
        self.assertEqual(len(self.call("board", case=case)["events"]), 1)

    def test_checked_finding_requires_supporting_citation(self):
        pin = self.save_pin()
        challenged = self.citation(pin, "pin") | {"role": "challenges"}
        for refs in ([], [challenged]):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.call(
                    "saveFinding",
                    case=self.case,
                    title="Unsupported",
                    status="checked",
                    sources=refs,
                )


if __name__ == "__main__":
    unittest.main()
