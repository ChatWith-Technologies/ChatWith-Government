"""Regressions for the private workspace on disk. All records here are temporary examples."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from evidence.entity_resolution import EntityRecord
from research.byod import PrivateBYODWorkspace


class WorkspaceRestartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "workspaces"
        self.first = self.root / "invoice.txt"
        self.first.write_text("Uncorrected draft", encoding="utf-8")
        self.second = self.root / "log.csv"
        self.second.write_text("vendor,date,amount\nTest Vendor LLC,2025-01-01,200.00\n", encoding="utf-8")

    def open(self):
        return PrivateBYODWorkspace(self.folder, "tester")

    def test_restore_table_and_corrected_text_and_delete_only_selected_document(self):
        original = self.open()
        doc = original.ingest_file(self.first)
        original.apply_extraction_correction(doc.doc_id, corrected_text="Corrected Northstar LLC", note="Manual")
        reopened = self.open()
        same = reopened.ingest_file(self.first)
        self.assertEqual(same.to_dict(), doc.to_dict())
        self.assertEqual(len(reopened._docs), 1)
        another = reopened.ingest_file(self.second)
        current = self.open()
        self.assertEqual([d.doc_id for d in current._docs], [doc.doc_id, another.doc_id])
        self.assertEqual(current.search_private_documents("Uncorrected"), [])
        self.assertEqual(len(current.search_private_documents("Corrected")), 1)
        self.assertEqual(current.export_selective_share([doc.doc_id])["documents"][0]["redacted_excerpt"],
                         "Corrected Northstar LLC")
        self.assertEqual(current._rows_by_doc[another.doc_id][0]["vendor"], "Test Vendor LLC")
        self.assertGreaterEqual(len(current.build_private_graph().edges()), 2)
        current.cross_reference_public_records([EntityRecord("org", "Corrected Northstar LLC")])
        self.assertTrue(current._proposed_connections)
        self.assertTrue(current.delete_document(doc.doc_id))
        self.assertFalse(current._proposed_connections)
        self.assertFalse(current.delete_document(doc.doc_id))
        after = self.open()
        self.assertEqual(after.search_private_documents("Corrected"), [])
        self.assertEqual(len(after.search_private_documents("Vendor")), 1)
        self.assertEqual([d.doc_id for d in after._docs], [another.doc_id])
        self.assertEqual(len(list(after._files_dir.iterdir())), 1)
        self.assertTrue(self.first.exists())  # The source outside the workspace stays untouched.

    def test_interrupted_removal_leaves_other_documents_available(self):
        from unittest.mock import patch

        ws = self.open()
        removed = ws.ingest_file(self.first)
        kept = ws.ingest_file(self.second)
        with patch.object(ws, "_save_manifest", side_effect=OSError("Interrupted")):
            with self.assertRaises(OSError):
                ws.delete_document(removed.doc_id)
        reopened = self.open()
        self.assertEqual([d.doc_id for d in reopened._docs], [kept.doc_id])
        self.assertEqual(reopened.search_private_documents("Uncorrected"), [])
        self.assertTrue(reopened.search_private_documents("Vendor"))
        self.assertEqual(len(list(reopened._files_dir.iterdir())), 1)
        self.assertTrue(self.first.exists())
        self.assertEqual([d.doc_id for d in self.open()._docs], [kept.doc_id])

    def test_interrupted_cleanup_never_removes_changed_bytes(self):
        from unittest.mock import patch

        ws = self.open()
        removed = ws.ingest_file(self.first)
        path = ws._stored_path(removed.doc_id, removed.filename)
        with patch.object(ws, "_finish_removals", side_effect=OSError("Interrupted")):
            with self.assertRaises(OSError):
                ws.delete_document(removed.doc_id)
        path.write_bytes(b"Different document")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.open()
        self.assertEqual(path.read_bytes(), b"Different document")
        self.assertTrue(self.first.exists())

    def test_recovers_indexed_document_dropped_from_legacy_manifest(self):
        ws = self.open()
        a = ws.ingest_file(self.first)
        ws.apply_extraction_correction(a.doc_id, corrected_text="Recovered text", note="Manual")
        b = ws.ingest_file(self.second)
        payload = json.loads(ws._manifest_path.read_text(encoding="utf-8"))
        payload["documents"] = [b.to_dict()]
        ws._manifest_path.write_text(json.dumps(payload), encoding="utf-8")
        reopened = self.open()
        docs = {d.doc_id: d for d in reopened._docs}
        self.assertEqual(set(docs), {a.doc_id, b.doc_id})
        self.assertFalse(docs[a.doc_id].ingested_at)
        self.assertIn("history unavailable", docs[a.doc_id].extraction_failures[0])
        self.assertIn("Recovered text", reopened.export_selective_share([a.doc_id])["documents"][0]["redacted_excerpt"])
        self.assertTrue(reopened.delete_document(a.doc_id))
        self.assertEqual([d.doc_id for d in self.open()._docs], [b.doc_id])

    def test_rebuild_unmodified_index_but_never_silently_drop_corrections(self):
        ws = self.open()
        doc = ws.ingest_file(self.first)
        ws._index_db.unlink()
        restored = self.open()
        self.assertEqual(len(restored.search_private_documents("Uncorrected")), 1)
        restored.apply_extraction_correction(doc.doc_id, corrected_text="Replacement text", note="Manual")
        ws._index_db.unlink()
        with self.assertRaisesRegex(ValueError, "Corrected text missing"):
            self.open()
        self.assertTrue((ws._files_dir / f"{doc.doc_id}_{doc.filename}").is_file())

    def test_reject_unsafe_or_unknown_paths_and_changed_bytes(self):
        ws = self.open()
        doc = ws.ingest_file(self.first)
        copied = ws._files_dir / f"{doc.doc_id}_{doc.filename}"
        for unknown in ("*", "doc-*", "../invoice", "doc-111111111111", "..\\invoice", ""):
            self.assertFalse(ws.delete_document(unknown))
        self.assertTrue(copied.is_file())
        with self.assertRaises(ValueError):
            PrivateBYODWorkspace(self.folder, "../tester")
        original = ws._manifest_path.read_bytes()
        payload = json.loads(original)
        for unsafe in ("../secret", "..\\secret", "C:secret", "/secret"):
            payload["documents"][0]["filename"] = unsafe
            ws._manifest_path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid private document path"):
                self.open()
        ws._manifest_path.write_bytes(original)
        copied.write_text("Different original", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            ws.delete_document(doc.doc_id)
        self.assertEqual(copied.read_text(encoding="utf-8"), "Different original")
        self.assertEqual(len(ws.search_private_documents("Uncorrected")), 1)

    def test_stale_workspace_cannot_replace_another_session_manifest(self):
        ws = self.open()
        other = self.open()
        doc = ws.ingest_file(self.first)
        with self.assertRaisesRegex(ValueError, "workspace changed"):
            other.ingest_file(self.second)
        self.assertEqual([d.doc_id for d in self.open()._docs], [doc.doc_id])

    def test_previous_copies_with_different_names_are_all_removed_for_known_content(self):
        ws = self.open()
        doc = ws.ingest_file(self.first)
        copy = ws._files_dir / f"{doc.doc_id}_old.txt"
        copy.write_bytes(self.first.read_bytes())
        self.assertTrue(self.open().delete_document(doc.doc_id))
        self.assertEqual(list(ws._files_dir.iterdir()), [])
        self.assertTrue(self.first.exists())

    def test_reject_invalid_identity_in_index_after_manifest_loss(self):
        ws = self.open()
        doc = ws.ingest_file(self.first)
        ws._manifest_path.unlink()
        with sqlite3.connect(ws._index_db) as db:
            db.execute("UPDATE private_doc SET sha256 = ?", ("0" * 64,))
        db.close()
        with self.assertRaisesRegex(ValueError, "receipt disagree"):
            self.open()
        self.assertTrue((ws._files_dir / f"{doc.doc_id}_{doc.filename}").is_file())
