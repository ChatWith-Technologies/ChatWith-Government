"""Tests for municipal P-card presets (#17 Chicago, #19 Austin, #21 NYC/FOIL), journalist quickstart (#26), and CLI packaging."""

from __future__ import annotations

import csv
import importlib
import io
import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from research.byod import PrivateBYODWorkspace
from scripts import investigate as investigate_cli
from scripts import mcp_stdio_server
from scripts.check_public_gates import scan_text

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _write_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        writer.writerows(rows)


class CityPresetsAndPackagingTests(unittest.TestCase):
    def test_austin_sum_lines_vs_denver_repeated_amount_split_accounting_and_aux_doc_ids(self) -> None:
        """Issue #19: additive Austin splits sum to 1 purchase, Denver counts once, and extra Document IDs never override TXN/Ref IDs."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            austin_csv = root / "austin_split_accounting.csv"
            _write_csv(
                austin_csv,
                ["Vendor Name", "Transaction Date", "Transaction Amount", "TXN Number", "Document ID", "Card ID", "Cardholder Name"],
                [
                    # One single purchase split across 2 accounting lines with DISTINCT Document IDs -> still 1 purchase ($5,000.02, 0 split alerts!)
                    ["Travis Civic Supplies LLC", "2026-04-10", "2500.01", "TXN-1001", "DOC-A1", "AUST-01", "Alex Example"],
                    ["Travis Civic Supplies LLC", "2026-04-10", "2500.01", "TXN-1001", "DOC-A2", "AUST-01", "Alex Example"],
                    # One conflicting TXN group (different vendor on same TXN Number) -> excluded_conflict
                    ["Conflicting Vendor A", "2026-04-11", "400.00", "TXN-9999", "DOC-C1", "AUST-02", "Pat Example"],
                    ["Conflicting Vendor B", "2026-04-11", "400.00", "TXN-9999", "DOC-C2", "AUST-02", "Pat Example"],
                    # One blank amount row -> preserved as excluded_missing_amount (missing != 0)
                    ["Blank Row Vendor LLC", "2026-04-12", "", "TXN-1002", "DOC-B1", "AUST-01", "Alex Example"],
                ],
            )
            ws = PrivateBYODWorkspace(root / "ws", workspace_id="austin-test")
            doc = ws.ingest_file(austin_csv)
            report = ws.screen_spending_rows(doc.doc_id, layout="austin", approval_limit_usd="5000.00")
            metrics = report["findings"][0]["metrics"]

            self.assertEqual(metrics["accounting_mode"], "sum_lines")
            self.assertEqual(metrics["transactions_screened"], 1)
            self.assertEqual(metrics["total_screened_usd"], "5000.02")
            self.assertEqual(metrics["multi_line_transactions"], 1)
            self.assertEqual(metrics["rows_collapsed"], 1)
            self.assertEqual(metrics["excluded_conflict"], 2)
            self.assertEqual(metrics["excluded_missing_amount"], 1)
            lead_rules = {lead["rule"] for lead in metrics["leads"]}
            self.assertNotIn("same_day_split_reaching_limit", lead_rules)
            self.assertNotIn("same_day_vendor_payments_reaching_limit", lead_rules)
            serialized = json.dumps(report)
            self.assertNotIn("Alex Example", serialized)
            self.assertNotIn("Pat Example", serialized)

            # Contrast with Denver repeated_amount WITH distinct Document IDs: two $2,500.01 lines sharing Reference Number count ONCE ($2,500.01)
            denver_csv = root / "denver_repeated_amount.csv"
            _write_csv(
                denver_csv,
                ["Merchant Name", "Transaction Date", "Transaction Amount", "Reference Number", "Document ID", "Card ID"],
                [
                    ["Front Range Supply Co.", "2026-04-10", "2500.01", "REF-5001", "DOC-D1", "DEN-01"],
                    ["Front Range Supply Co.", "2026-04-10", "2500.01", "REF-5001", "DOC-D2", "DEN-01"],
                ],
            )
            doc_den = ws.ingest_file(denver_csv)
            rep_den = ws.screen_spending_rows(doc_den.doc_id, layout="denver", approval_limit_usd="5000.00")
            m_den = rep_den["findings"][0]["metrics"]
            self.assertEqual(m_den["accounting_mode"], "repeated_amount")
            self.assertEqual(m_den["transactions_screened"], 1)
            self.assertEqual(m_den["total_screened_usd"], "2500.01")
            self.assertEqual(m_den["rows_collapsed"], 1)
            self.assertEqual(m_den["leads"], [])

    def test_chicago_official_6_col_csv_triggers_vendor_split_and_blocks_pii_leaks(self) -> None:
        """Issue #17: Official 6-column Chicago Vendor Payments CSV (no CARD_ID) triggers vendor-level split indicator; PII/PANs never leak."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Exact official 6-column Chicago Vendor Payments schema (data.cityofchicago.org/d/pkr3-4xv7)
            chicago_official = root / "chicago_official_6col.csv"
            _write_csv(
                chicago_official,
                ["VOUCHER NUMBER", "AMOUNT", "CHECK DATE", "DEPARTMENT NAME", "CONTRACT NUMBER", "VENDOR NAME"],
                [
                    ["VCH-001", "2600.00", "05/14/2026", "Assets & Info", "CTR-77", "Lakefront Civic Consulting LLC"],
                    ["VCH-002", "2700.00", "05/14/2026", "Assets & Info", "CTR-77", "Lakefront Civic Consulting LLC"],
                    ["VCH-003", "150.00", "05/15/2026", "Fleet", "CTR-88", "Midwest Hardware Co."],
                ],
            )
            ws = PrivateBYODWorkspace(root / "ws", workspace_id="chicago-test")
            doc_off = ws.ingest_file(chicago_official)
            rep_off = ws.screen_spending_rows(doc_off.doc_id, layout="chicago", approval_limit_usd="5000.00")
            m_off = rep_off["findings"][0]["metrics"]

            self.assertEqual(m_off["accounting_mode"], "none")
            self.assertEqual(m_off["transactions_screened"], 3)
            self.assertEqual(m_off["total_screened_usd"], "5450.00")
            vendor_splits = [lead for lead in m_off["leads"] if lead["rule"] == "same_day_vendor_payments_reaching_limit"]
            self.assertEqual(len(vendor_splits), 1)
            self.assertEqual(vendor_splits[0]["vendor"], "Lakefront Civic Consulting LLC")
            self.assertEqual(vendor_splits[0]["total_usd_exact"], "5300.00")
            self.assertIs(vendor_splits[0]["card_evidence_available"], False)
            self.assertIn("does not include card or buyer identifiers", vendor_splits[0]["alternative_explanation"])

            # 2. Chicago CSV with sensitive columns, card+expiry in notes, accented custom redaction, & misplaced PII in CHECK DATE
            chicago_pii = root / "chicago_with_pii.csv"
            raw_pan = "4532 0151 1283 0366"
            _write_csv(
                chicago_pii,
                [
                    "VOUCHER NUMBER",
                    "AMOUNT",
                    "CHECK DATE",
                    "DEPARTMENT NAME",
                    "CONTRACT NUMBER",
                    "VENDOR NAME",
                    "CARD_ID",
                    "Card Holder Name",
                    "Employee First Name",
                    "Employee Last Name",
                    "Notes",
                ],
                [
                    ["VCH-010", "2600.00", "05/14/2026", "Assets & Info", "CTR-77", "Renée Example Services LLC", raw_pan, "Jordan Sensitive", "Chris", "Hidden", f"Paid via {raw_pan} 12/28"],
                    ["VCH-011", "2700.00", "05/14/2026", "Assets & Info", "CTR-77", "Renée Example Services LLC", raw_pan, "Jordan Sensitive", "Chris", "Hidden", "Follow-up order"],
                    ["VCH-012", "800.00", raw_pan, "Assets & Info", "CTR-77", "Misplaced Pan Date LLC", "CHI-09", "Sam Private", "Pat", "Secret", ""],
                    ["VCH-013", "800.00", "leak.person@example.org", "Assets & Info", "CTR-77", "Misplaced Email Date LLC", "CHI-09", "Sam Private", "Pat", "Secret", ""],
                ],
            )
            doc_pii = ws.ingest_file(chicago_pii)
            rep_pii = ws.screen_spending_rows(doc_pii.doc_id, layout="chicago", approval_limit_usd="5000.00")
            m_pii = rep_pii["findings"][0]["metrics"]
            self.assertEqual(m_pii["transactions_screened"], 2)
            self.assertEqual(m_pii["excluded_incomplete"], 2)

            bundle = ws.export_selective_share([doc_pii.doc_id], redact_terms=["Renée Example"])
            bundle_json = json.dumps(bundle, ensure_ascii=False)
            for payload in (json.dumps(rep_pii, ensure_ascii=False), bundle_json):
                self.assertNotIn("4532 0151 1283 0366", payload)
                self.assertNotIn("4532015112830366", payload)
                self.assertNotIn("Jordan Sensitive", payload)
                self.assertNotIn("Sam Private", payload)
                self.assertNotIn("leak.person@example.org", payload)
            self.assertNotIn("Chris", bundle_json)
            self.assertNotIn("Hidden", bundle_json)
            self.assertNotIn("Renée Example", bundle_json)
            self.assertNotIn("Ren\\u00e9e Example", json.dumps(bundle))
            self.assertIn("[REDACTED-TERM]", bundle_json)
            self.assertIn("[REDACTED_CARD_NUMBER]", bundle_json)

            # 3. Headerless CSV with PAN in row 1 & emails in column headings (incl. removed cardholder heading) never leak in share bundle or redaction log
            header_leak_csv = root / "header_pii_leak.csv"
            _write_csv(
                header_leak_csv,
                [raw_pan, "Notes (header.leak@example.org)", "Cardholder (removed.header@example.org)"],
                [
                    ["Row 2 safe text", "More text", "Secret Person"],
                ],
            )
            doc_hl = ws.ingest_file(header_leak_csv)
            hl_bundle_json = json.dumps(ws.export_selective_share([doc_hl.doc_id]), ensure_ascii=False)
            self.assertNotIn("4532 0151 1283 0366", hl_bundle_json)
            self.assertNotIn("4532015112830366", hl_bundle_json)
            self.assertNotIn("header.leak@example.org", hl_bundle_json)
            self.assertNotIn("removed.header@example.org", hl_bundle_json)
            self.assertNotIn("Secret Person", hl_bundle_json)

            # 4. Unrelated blank-card row must NOT cause distinct known cards (A vs B) to fire a false split alert!
            mixed_cards_csv = root / "mixed_cards.csv"
            _write_csv(
                mixed_cards_csv,
                ["Vendor Name", "Payment Date", "Amount", "Card ID"],
                [
                    ["Distinct Card Vendor LLC", "2026-05-20", "2600.00", "CARD-A"],
                    ["Distinct Card Vendor LLC", "2026-05-20", "2700.00", "CARD-B"],
                    ["Unrelated Coffee Shop", "2026-05-20", "5.00", ""],
                ],
            )
            doc_mixed = ws.ingest_file(mixed_cards_csv)
            rep_mixed = ws.screen_spending_rows(doc_mixed.doc_id, layout="standard", approval_limit_usd="5000.00")
            mixed_rules = {lead["rule"] for lead in rep_mixed["findings"][0]["metrics"]["leads"]}
            self.assertNotIn("same_day_split_reaching_limit", mixed_rules)
            self.assertNotIn("same_day_vendor_payments_reaching_limit", mixed_rules)

    def test_nyc_checkbook_preset_missing_not_zero_share_redaction_and_foil_template(self) -> None:
        """Issue #21: Checkbook NYC CSV preserves missing != 0, rejects PII dates, redacts share bundles, and drafts qualified NY FOIL."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            nyc_csv = root / "checkbook_nyc.csv"
            raw_pan = "5425-2334-3010-9903"
            _write_csv(
                nyc_csv,
                ["Agency", "Payee Name", "Issue Date", "Check Amount", "Document ID", "Card ID", "Employee Name"],
                [
                    ["Dept of Citywide Services", "Hudson Civic Analytics Inc.", "2026-06-01", "4850.00", "DOC-101", raw_pan, "Taylor Hidden"],
                    ["Dept of Citywide Services", "Hudson Civic Analytics Inc.", "2026-06-02", "4900.00", "DOC-102", raw_pan, "Taylor Hidden"],
                    ["Dept of Citywide Services", "Hudson Civic Analytics Inc.", "2026-06-03", "", "DOC-103", raw_pan, "Taylor Hidden"],
                    ["Dept of Citywide Services", "Borough Stationery Corp.", "2026-06-04", "0.00", "DOC-104", "NYC-04", "Morgan Hidden"],
                    ["Dept of Citywide Services", "Bad Date Corp.", "bad.email@example.org", "900.00", "DOC-105", "NYC-04", "Morgan Hidden"],
                ],
            )
            ws = PrivateBYODWorkspace(root / "ws", workspace_id="nyc-test")
            doc = ws.ingest_file(nyc_csv)
            report = ws.screen_spending_rows(doc.doc_id, layout="nyc", approval_limit_usd="5000.00")
            metrics = report["findings"][0]["metrics"]

            self.assertEqual(metrics["accounting_mode"], "none")
            self.assertEqual(metrics["transactions_screened"], 2)
            self.assertEqual(metrics["total_screened_usd"], "9750.00")
            self.assertEqual(metrics["excluded_missing_amount"], 1)
            self.assertEqual(metrics["excluded_credits_or_zero"], 1)
            self.assertEqual(metrics["excluded_incomplete"], 1)

            bundle = ws.export_selective_share([doc.doc_id])
            for payload in (json.dumps(report), json.dumps(bundle)):
                self.assertNotIn("5425-2334-3010-9903", payload)
                self.assertNotIn("5425233430109903", payload)
                self.assertNotIn("Taylor Hidden", payload)
                self.assertNotIn("Morgan Hidden", payload)
                self.assertNotIn("bad.email@example.org", payload)

            foil = ws.draft_records_request(
                agency_name="New York City Department of Citywide Administrative Services",
                items_requested=["Itemized invoices for DOC-101 and DOC-102"],
                jurisdiction="nyc",
            )
            self.assertIn("New York Freedom of Information Law", foil)
            self.assertIn("N.Y. Pub. Off. Law", foil)
            self.assertIn("granting access, issuing a written denial, or acknowledging receipt", foil)
            self.assertIn("reasonably feasible", foil)

            il_draft = ws.draft_records_request(agency_name="City of Chicago", items_requested=["VCH-001"], jurisdiction="chicago")
            self.assertIn("5 ILCS 140/3(e)", il_draft)
            tx_draft = ws.draft_records_request(agency_name="City of Austin", items_requested=["TXN-1001"], jurisdiction="austin")
            self.assertIn("previous determination", tx_draft)
            co_draft = ws.draft_records_request(agency_name="City of Denver", items_requested=["REF-5001"], jurisdiction="denver")
            self.assertIn("seven additional working days", co_draft)

    def test_cli_entrypoints_forward_sys_argv_and_walkthrough_shows_live_lookup(self) -> None:
        """Issue #26 + CLI entrypoints: pyproject [project.scripts] resolve & forward argv (incl. chatwith-mcp --offline/--help) and walkthrough passes Gate 2."""
        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = pyproject["project"]["scripts"]
        for cli_name in ("chatwith-government", "chatwith-investigate", "chatwith-mcp"):
            self.assertIn(cli_name, scripts)
            mod_name, fn_name = scripts[cli_name].split(":", 1)
            mod = importlib.import_module(mod_name)
            self.assertTrue(callable(getattr(mod, fn_name)), f"{cli_name} target not callable")

        # Verify chatwith-mcp installed entrypoint (`cli_main`) honors sys.argv --help and --offline
        mcp_mod_name, mcp_fn_name = scripts["chatwith-mcp"].split(":", 1)
        mcp_entry = getattr(importlib.import_module(mcp_mod_name), mcp_fn_name)
        with mock.patch.object(sys, "argv", ["chatwith-mcp", "--help"]), mock.patch("sys.stdout", new=io.StringIO()) as out:
            with self.assertRaises(SystemExit) as cm:
                mcp_entry()
            self.assertEqual(cm.exception.code, 0)
            self.assertIn("--offline", out.getvalue())

        captured_kwargs: dict[str, object] = {}

        def _fake_client(**kwargs: object) -> object:
            captured_kwargs.update(kwargs)
            return mock.MagicMock()

        with (
            mock.patch.object(sys, "argv", ["chatwith-mcp", "--offline"]),
            mock.patch.object(sys, "stdin", new=io.StringIO("")),
            mock.patch.object(mcp_stdio_server, "LiveCongressApiClient", side_effect=_fake_client),
        ):
            rc = mcp_entry()
        self.assertEqual(rc, 0)
        self.assertIs(captured_kwargs.get("offline"), True)

        # Verify pcard-screen --lookup-live --summary prints the queried vendor lookup summary
        fake_res = {
            "private_file_stayed_local": True,
            "local_report": {
                "findings": [
                    {
                        "metrics": {
                            "input_sha256": "abc123",
                            "transactions_screened": 2,
                            "rows_input": 2,
                            "rows_collapsed": 0,
                            "total_screened_usd": "5300.00",
                            "excluded_missing_amount": 0,
                            "excluded_credits_or_zero": 0,
                            "scrubbed_person_columns": [],
                            "leads": [],
                        }
                    }
                ],
                "replay_bundle": {"bundle_sha256": "def456"},
            },
            "live_entity_lookups": [
                {
                    "queried_vendor_name": "SP INCREDIBLE COOKIES",
                    "matches": [{"label": "Example Lobbying Client", "entity_id": "lobbying:1"}],
                    "error": None,
                }
            ],
        }
        with (
            mock.patch.object(investigate_cli, "run_local_pcard_screening", return_value=fake_res),
            mock.patch("sys.stdout", new=io.StringIO()) as out,
        ):
            rc = investigate_cli.main(
                [
                    "pcard-screen",
                    "--file",
                    str(REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_sample.csv"),
                    "--layout",
                    "denver",
                    "--lookup-live",
                    "--summary",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertIn("Live vendor lookups", out.getvalue())
        self.assertIn("SP INCREDIBLE COOKIES", out.getvalue())

        guide_path = REPO_ROOT / "docs" / "JOURNALIST-QUICKSTART-5MIN.md"
        self.assertTrue(guide_path.is_file())
        guide_text = guide_path.read_text(encoding="utf-8")
        self.assertIn("real_denver_pcard_sample.csv", guide_text)
        self.assertIn("https://chatwithcongress.com/api/v1/search", guide_text)
        self.assertIn("export_selective_share", guide_text)
        self.assertIn("Path.home()", guide_text)
        self.assertNotIn("./my-local-desk", guide_text)
        self.assertEqual(scan_text("docs/JOURNALIST-QUICKSTART-5MIN.md", guide_text), [])


if __name__ == "__main__":
    unittest.main()
