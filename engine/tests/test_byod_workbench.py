"""Tests for Private BYOD Workbench: PDF/table/OCR failure reporting, corrections, FTS5 search, redaction, deletion & isolation."""

from __future__ import annotations

import tempfile
import unittest
import zlib
from pathlib import Path

from evidence.entity_resolution import EntityRecord
from research.byod import PrivateBYODWorkspace


def _build_text_pdf(path: Path, lines: list[str]) -> None:
    stream_body = "\n".join(f"({line}) Tj" for line in lines).encode("latin-1")
    compressed = zlib.compress(stream_body)
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        b"4 0 obj << /Filter /FlateDecode /Length " + str(len(compressed)).encode("ascii") + b" >>\nstream\n"
        + compressed
        + b"\nendstream\nendobj\n%%EOF\n"
    )
    path.write_bytes(pdf)


def _build_scanned_empty_pdf(path: Path) -> None:
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R >> endobj\n"
        b"%%EOF\n"
    )
    path.write_bytes(pdf)


class ByodWorkbenchTests(unittest.TestCase):
    def test_pdf_text_and_table_extraction_scanned_failure_correction_graph_redaction_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf_ok = root / "foia_response.pdf"
            _build_text_pdf(
                pdf_ok,
                [
                    "Public Records Response for Cascade Aerospace Systems Inc.",
                    "Contact: jane.doe@example.org | 412-555-0199 | 742 Evergreen Street",
                    "Vendor | Date | Amount",
                    "Northstar Consulting LLC | 2026-01-15 | $500.00",
                ],
            )
            pdf_scan = root / "scanned_scan.pdf"
            _build_scanned_empty_pdf(pdf_scan)

            ws1 = PrivateBYODWorkspace(root / "workspaces", workspace_id="reporter-a")
            ws2 = PrivateBYODWorkspace(root / "workspaces", workspace_id="reporter-b")

            # 1. Text PDF extraction + table detection + FTS5 private search
            d1 = ws1.ingest_file(pdf_ok)
            self.assertEqual(d1.format, "pdf")
            self.assertEqual(d1.extraction_failures, [])
            self.assertGreaterEqual(len(d1.detected_tables), 1)
            self.assertEqual(len(ws1.search_private_documents("Cascade")), 1)
            # Cross-workspace isolation: ws2 sees ZERO of ws1's private docs!
            self.assertEqual(ws2.search_private_documents("Cascade"), [])

            # 2. Scanned image-only PDF honestly reports extraction failure; user corrects it
            d2 = ws1.ingest_file(pdf_scan)
            self.assertTrue(len(d2.extraction_failures) >= 1)
            ws1.apply_extraction_correction(
                d2.doc_id,
                corrected_text="Manual OCR transcript mentioning Allegheny River Materials LLC.",
                note="Transcribed scanned invoice page 1",
            )
            self.assertEqual(d2.extraction_failures, [])
            self.assertEqual(len(ws1.search_private_documents("Allegheny")), 1)

            # 3. Private document graph construction
            priv_graph = ws1.build_private_graph()
            self.assertGreaterEqual(len(priv_graph.edges()), 2)

            # 4. Proposed public connections review (accept/reject before linking)
            xref = ws1.cross_reference_public_records(
                [EntityRecord("pub-casc", "Cascade Aerospace Systems Inc.", state="WA")]
            )
            self.assertEqual(len(xref["proposed_connections"]), 1)
            prop_id = xref["proposed_connections"][0]["proposal_id"]
            decided = ws1.decide_proposed_connection(prop_id, decision="accepted")
            self.assertEqual(decided["user_decision"], "accepted")

            # 5. Redaction & selective sharing (strips email, phone, street address!)
            shared = ws1.export_selective_share([d1.doc_id], redact_terms=["Cascade Aerospace Systems Inc."])
            excerpt = shared["documents"][0]["redacted_excerpt"]
            self.assertNotIn("jane.doe@example.org", excerpt)
            self.assertNotIn("412-555-0199", excerpt)
            self.assertNotIn("742 Evergreen Street", excerpt)
            self.assertNotIn("Cascade Aerospace Systems Inc.", excerpt)
            self.assertIn("[REDACTED-EMAIL]", excerpt)
            self.assertIn("[REDACTED-ADDRESS]", excerpt)

            # 6. Complete deletion removes raw file AND private FTS5 search hits
            self.assertTrue(ws1.delete_document(d1.doc_id))
            self.assertEqual(ws1.search_private_documents("Cascade"), [])

            # 7. Workspace destruction cleans up directory completely
            ws1.destroy_workspace()
            self.assertFalse(ws1.root.exists())


if __name__ == "__main__":
    unittest.main()
