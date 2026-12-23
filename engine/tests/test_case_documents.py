"""Synthetic cover for app.case_files.CaseFiles document actions.

Upload text, search, download after restart, duplicate handling, per-case
removal isolation, and rejection on a wrong sha256 receipt. Synthetic
temporary documents only; no ledger, UI, or graph assertions.
"""

import base64
import hashlib
import tempfile
import unittest
from pathlib import Path

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import fixture as company_fixture
from graph.company_reviews import StaleDecision


class CaseDocumentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        company_fixture(self.root)
        self.files = CaseFiles(self.root)

    def create_case(self, name):
        return self.files.respond({"action": "create", "name": name})["id"]

    def upload(self, files, cid, name, content):
        body = {
            "action": "upload",
            "case": cid,
            "name": name,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        }
        return files.respond(body)

    def list_documents(self, files, cid, query=""):
        return files.respond({"action": "documents", "case": cid, "query": query})[
            "documents"
        ]

    def download(self, files, cid, doc_id):
        return files.respond({"action": "download", "case": cid, "document": doc_id})

    def test_upload_text_lists_document_with_receipt(self):
        cid = self.create_case("Example case")
        content = "Local note about the zebra records for the example audit."
        result = self.upload(self.files, cid, "notes.txt", content)
        doc = result["document"]
        self.assertFalse(result["duplicate"])
        self.assertEqual(doc["name"], "notes.txt")
        self.assertEqual(
            doc["sha256"], hashlib.sha256(content.encode("utf-8")).hexdigest()
        )
        self.assertEqual(doc["size"], len(content.encode("utf-8")))
        self.assertTrue(doc["id"].startswith("doc-"))
        listed = self.list_documents(self.files, cid)
        self.assertEqual([d["id"] for d in listed], [doc["id"]])

    def test_search_matches_text_token_and_filename(self):
        cid = self.create_case("Example case")
        alpha = self.upload(
            self.files, cid, "alpha.txt", "Secret zebra logs only inside alpha file."
        )["document"]
        beta = self.upload(self.files, cid, "beta.txt", "Ordinary bystander content.")[
            "document"
        ]
        by_token = self.list_documents(self.files, cid, "zebra")
        self.assertEqual([d["id"] for d in by_token], [alpha["id"]])
        by_name = self.list_documents(self.files, cid, "beta")
        self.assertEqual([d["id"] for d in by_name], [beta["id"]])

    def test_download_after_restart_returns_original_bytes(self):
        cid = self.create_case("Example case")
        content = "Persistent bytes survive the process restart: CAFE 01234."
        raw = content.encode("utf-8")
        doc = self.upload(self.files, cid, "restart.txt", content)["document"]
        # A fresh CaseFiles stands in for a restart; only disk state remains.
        restarted = CaseFiles(self.root)
        result = self.download(restarted, cid, doc["id"])
        self.assertEqual(result["name"], "restart.txt")
        self.assertEqual(base64.b64decode(result["content"]), raw)

    def test_duplicate_upload_flag_and_single_stored_copy(self):
        cid = self.create_case("Example case")
        content = "Identical payload uploaded twice on purpose."
        first = self.upload(self.files, cid, "dupe.txt", content)["document"]
        second = self.upload(self.files, cid, "dupe.txt", content)
        # Same content dedupes on the sha256 receipt, whatever the filename.
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["document"]["id"], first["id"])
        distinct = self.upload(self.files, cid, "dupe-renamed.txt", content)["document"]
        self.assertEqual(distinct["id"], first["id"])
        self.assertTrue(
            self.upload(self.files, cid, "dupe-renamed.txt", content)["duplicate"]
        )
        listing = self.list_documents(self.files, cid)
        self.assertEqual([d["id"] for d in listing], [first["id"]])
        self.assertEqual(listing[0]["name"], "dupe.txt")

    def test_remove_one_case_leaves_the_other_untouched(self):
        first_case = self.create_case("First case")
        second_case = self.create_case("Second case")
        content = "Shared payload copied into two separate cases."
        one = self.upload(self.files, first_case, "shared.txt", content)["document"]
        self.assertNotEqual(one["id"], "")
        two = self.upload(self.files, second_case, "shared.txt", content)["document"]
        removed = self.files.respond(
            {
                "action": "removeDocument",
                "case": first_case,
                "document": one["id"],
                "sha256": one["sha256"],
            }
        )
        self.assertTrue(removed["removed"])
        self.assertEqual(self.list_documents(self.files, first_case), [])
        kept = self.list_documents(self.files, second_case)
        self.assertEqual([d["id"] for d in kept], [two["id"]])
        result = self.download(self.files, second_case, two["id"])
        self.assertEqual(base64.b64decode(result["content"]), content.encode("utf-8"))

    def test_remove_with_wrong_receipt_is_rejected(self):
        cid = self.create_case("Example case")
        doc = self.upload(self.files, cid, "guarded.txt", "Guarded content.")[
            "document"
        ]
        wrong = "a" * 64 if doc["sha256"] != "a" * 64 else "b" * 64
        with self.assertRaises(StaleDecision):
            self.files.respond(
                {
                    "action": "removeDocument",
                    "case": cid,
                    "document": doc["id"],
                    "sha256": wrong,
                }
            )
        listed = self.list_documents(self.files, cid)
        self.assertEqual([d["id"] for d in listed], [doc["id"]])


if __name__ == "__main__":
    unittest.main()
