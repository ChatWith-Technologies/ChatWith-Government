"""Wave 1A-1 regression tests: evidence honesty, pcard-usd/2 collapse parity, replay PII scrubbing,
real hashed Denver quickstart, fictional preview guards, citation-only Gate 1, and repo hygiene.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

from domains.epa_echo.preview.build_preview import build_preview as build_epa_preview
from domains.irs_990.preview.build_preview import build_preview as build_irs_preview
from domains.osha_inspections.preview.build_preview import build_preview as build_osha_preview
from evidence.evaluator import IndependentEvaluator
from evidence.models import (
    DataOrigin,
    EvidenceLevel,
    FICTIONAL_WARNING,
    Finding,
    PrimaryReceipt,
    is_synthetic_placeholder_sha256,
)
from evidence.replay import build_replay_bundle, verify_replay_bundle
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE, build_flagship_preview
from scripts.check_public_gates import gate1_domains

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_SHA = hashlib.sha256(b"chatwith-wave1a-verified-official-record").hexdigest()
DENVER_CSV = REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_sample.csv"
DENVER_JSON = REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_quickstart.json"


class EvidenceHonestyAndFictionalCapTests(unittest.TestCase):
    def test_synthetic_sha256_placeholders_are_detected_and_real_sha256_passes(self):
        for fake in ("0" * 64, "1" * 64, "a" * 64, "f" * 64, "ab" * 32, "0123" * 16):
            self.assertTrue(is_synthetic_placeholder_sha256(fake), fake)
        self.assertFalse(is_synthetic_placeholder_sha256(REAL_SHA))

    def test_fictional_hr1968_sample_never_reaches_supported_or_published_finding(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        runner = InvestigationRunner()
        res = runner.run("bill_lobbying_pac", inputs, investigation_id="wave1a-hr1968")
        f = res.findings[0]
        ev = res.evaluations[0]

        self.assertNotIn(f.level, (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING))
        self.assertTrue(f.demonstration_only)
        self.assertEqual(f.data_origin, DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(f.fictional_warning, FICTIONAL_WARNING)
        self.assertEqual(f.to_dict()["tier"], "demonstration_only")
        self.assertFalse(f.to_dict()["supported"])

        self.assertFalse(ev.passed)
        self.assertEqual(ev.tier, "demonstration_only")
        self.assertFalse(ev.supported)
        self.assertTrue(ev.demonstration_only)
        self.assertEqual(ev.data_origin, DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(ev.fictional_warning, FICTIONAL_WARNING)

        # Even with editorial approval, promote() MUST refuse supported_finding and published_finding
        f.editorial_approval = {"reviewer": "Lead Editor", "reviewed_on": "2026-12-21"}
        evaluator = IndependentEvaluator()
        ok_sup, res_sup = evaluator.promote(f, EvidenceLevel.SUPPORTED_FINDING, inputs=inputs)
        self.assertFalse(ok_sup)
        self.assertEqual(res_sup.tier, "demonstration_only")
        self.assertFalse(res_sup.supported)

        ok_pub, res_pub = evaluator.promote(f, EvidenceLevel.PUBLISHED_FINDING, inputs=inputs)
        self.assertFalse(ok_pub)
        self.assertEqual(res_pub.tier, "demonstration_only")
        self.assertFalse(res_pub.supported)
        self.assertNotIn(f.level, (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING))

        # Graph payloads and replay bundle propagate data_origin & fictional_warning
        g_dict = res.graph.to_dict()
        g_net = res.graph.to_network_graph_payload(view=GraphView.RECORD)
        self.assertEqual(g_dict["data_origin"], DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(g_dict["fictional_warning"], FICTIONAL_WARNING)
        self.assertEqual(g_net["data_origin"], DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(g_net["fictional_warning"], FICTIONAL_WARNING)
        self.assertEqual(res.replay_bundle["data_origin"], DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(res.replay_bundle["fictional_warning"], FICTIONAL_WARNING)

    def test_fictional_flag_blocks_promotion_even_with_real_sha256_and_official_passes(self):
        receipt = PrimaryReceipt(
            source_id="official-rec-1",
            label="Official filing",
            url="https://www.govinfo.gov/content/pkg/BILLS-119hr1968enr/xml/BILLS-119hr1968enr.xml",
            date="2025-03-15",
            date_type="enactment_date",
            scope="119th Congress",
            blob_sha256=REAL_SHA,
            locator="section-1104",
        )
        # Explicit fictional_example origin capped even when SHA-256 is non-repeated
        fict_finding = Finding(
            finding_id="f-fict",
            title="Public records show example pattern",
            summary="Demonstration record.",
            level=EvidenceLevel.SUPPORTED_FINDING,
            data_origin=DataOrigin.FICTIONAL_EXAMPLE.value,
            receipts=[receipt],
            limitations=["Demonstration only."],
            alternative_explanations=["Routine scheduling."],
        )
        ev_fict = IndependentEvaluator().evaluate(fict_finding)
        self.assertFalse(ev_fict.passed)
        self.assertEqual(ev_fict.tier, "demonstration_only")
        self.assertFalse(ev_fict.supported)
        self.assertEqual(ev_fict.data_origin, DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(ev_fict.fictional_warning, FICTIONAL_WARNING)

        # Genuine official record passes cleanly
        real_finding = Finding(
            finding_id="f-real",
            title="Public records show verified filing",
            summary="Official filing verified.",
            level=EvidenceLevel.SUPPORTED_FINDING,
            data_origin=DataOrigin.OFFICIAL_RECORD.value,
            receipts=[receipt],
            limitations=["Bounded to 119th Congress snapshot."],
            alternative_explanations=["Routine appropriation renewal."],
        )
        ev_real = IndependentEvaluator().evaluate(real_finding)
        self.assertTrue(ev_real.passed, ev_real.blocking_reasons)
        self.assertEqual(ev_real.tier, "supported_finding")
        self.assertTrue(ev_real.supported)
        self.assertFalse(ev_real.demonstration_only)
        self.assertEqual(ev_real.data_origin, DataOrigin.OFFICIAL_RECORD.value)
        self.assertIsNone(ev_real.fictional_warning)

    def test_graph_builder_auto_flags_synthetic_edge_hashes_as_fictional(self):
        kg = KnowledgeGraph()
        kg.add_node(GraphNode("a", "Entity A", "organization", GraphView.RECORD))
        kg.add_node(GraphNode("b", "Entity B", "bill", GraphView.RECORD))
        kg.add_edge(
            GraphEdge(
                edge_id="e1",
                source_id="a",
                target_id="b",
                view=GraphView.RECORD,
                state=kg._edges.get("x") or __import__("evidence.models", fromlist=["RelationshipState"]).RelationshipState.CONFIRMED,
                connection_what="Listed bill",
                connection_when="2025-01-01",
                source_record_url="https://lda.senate.gov/api/",
                conclusion_scope="Lists bill only.",
                receipt_sha256="1" * 64,
            )
        )
        payload = kg.to_dict()
        self.assertEqual(payload["data_origin"], DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(payload["fictional_warning"], FICTIONAL_WARNING)


class PcardMathParityTests(unittest.TestCase):
    def test_denver_two_400_rows_same_reference_number_collapse_to_one_400_purchase_and_zero_leads(self):
        """Reproduce & prove fix for Denver repeated_amount double-count bug ($400 x 2 -> $400, NOT $800!)."""
        rows = [
            {
                "reference_number": "DEN-REF-001",
                "merchant": "ACME MUNICIPAL SUPPLY",
                "transaction_date": "2025-11-24-08:00",
                "transaction_amount": "400.00",
            },
            {
                "reference_number": "DEN-REF-001",
                "merchant": "ACME MUNICIPAL SUPPLY",
                "transaction_date": "2025-11-24-08:00",
                "transaction_amount": "400.00",
            },
        ]
        runner = InvestigationRunner()

        # Without collapse (accounting_mode='none'), the naive screen sees 2 rows -> $800 and 1 repeat lead
        naive = runner.run("repeat_purchases", {"purchases": rows, "accounting_mode": "none"})
        m_naive = naive.findings[0].metrics
        self.assertEqual(m_naive["transactions_screened"], 2)
        self.assertEqual(m_naive["total_screened_usd"], "800.00")
        self.assertEqual(m_naive["leads_count"], 1)

        # With Denver layout shorthand -> collapses into ONE $400.00 purchase and ZERO repeat leads!
        for opts in ({"layout": "denver"}, {"accounting_mode": "repeated_amount"}):
            res = runner.run("repeat_purchases", {"purchases": rows, **opts})
            m = res.findings[0].metrics
            self.assertEqual(m["accounting_mode"], "repeated_amount")
            self.assertEqual(m["rows_input"], 2)
            self.assertEqual(m["transactions_screened"], 1)
            self.assertEqual(m["rows_collapsed"], 1)
            self.assertEqual(m["total_screened_cents"], 40000)
            self.assertEqual(m["total_screened_usd"], "400.00")
            self.assertEqual(m["leads_count"], 0)
            self.assertEqual(m["leads"], [])

    def test_denver_conflicting_group_is_omitted_as_excluded_conflict(self):
        runner = InvestigationRunner()
        res = runner.run(
            "repeat_purchases",
            {
                "layout": "denver",
                "purchases": [
                    {"reference_number": "REF-CONFLICT", "vendor": "Vendor A", "date": "2025-11-24", "amount": "400.00"},
                    {"reference_number": "REF-CONFLICT", "vendor": "Vendor A", "date": "2025-11-24", "amount": "450.00"},
                    {"reference_number": "REF-OK", "vendor": "Vendor B", "date": "2025-11-24", "amount": "300.00"},
                ],
            },
        )
        m = res.findings[0].metrics
        self.assertEqual(m["excluded_conflict"], 2)
        self.assertEqual(m["conflicting_transaction_refs"], ["REF-CONFLICT"])
        self.assertEqual(m["transactions_screened"], 1)
        self.assertEqual(m["total_screened_usd"], "300.00")

    def test_austin_sum_lines_exact_decimal_cents_conflict_and_missing_amount(self):
        runner = InvestigationRunner()
        res = runner.run(
            "repeat_purchases",
            {
                "layout": "austin",
                "purchases": [
                    # Two additive lines that would suffer binary float error (0.10 + 0.20)
                    {"txn_number": "TXN-1", "vendor": "Austin Paper Co", "date": "2025-11-10", "card_id": "C1", "amount": "150.10"},
                    {"txn_number": "TXN-1", "vendor": "Austin Paper Co", "date": "2025-11-10", "card_id": "C1", "amount": Decimal("249.90")},
                    # Conflicting vendor on same txn_number -> excluded_conflict
                    {"txn_number": "TXN-BAD", "vendor": "Vendor X", "date": "2025-11-10", "card_id": "C1", "amount": "100.00"},
                    {"txn_number": "TXN-BAD", "vendor": "Vendor Y", "date": "2025-11-10", "card_id": "C1", "amount": "100.00"},
                    # Missing amount -> excluded_missing_amount (never 0!)
                    {"txn_number": "TXN-MISS", "vendor": "Vendor Z", "date": "2025-11-10", "card_id": "C1", "amount": ""},
                ],
            },
        )
        m = res.findings[0].metrics
        self.assertEqual(m["accounting_mode"], "sum_lines")
        self.assertEqual(m["transactions_screened"], 1)
        self.assertEqual(m["total_screened_cents"], 40000)
        self.assertEqual(m["total_screened_usd"], "400.00")
        self.assertEqual(m["excluded_conflict"], 2)
        self.assertEqual(m["excluded_missing_amount"], 1)
        self.assertEqual(m["leads_count"], 0)


class ReplayPrivacyScrubbingTests(unittest.TestCase):
    def test_replay_bundle_and_runner_scrub_all_cardholder_pii_and_raw_card_numbers(self):
        runner = InvestigationRunner()
        res = runner.run(
            "repeat_purchases",
            {
                "layout": "denver",
                "purchases": [
                    {
                        "reference_number": "R-1",
                        "vendor": "Civic Supplies LLC",
                        "date": "2026-03-01",
                        "amount_usd": "350.00",
                        "cardholder": "Jordan Sensitive",
                        "card_nickname": "JORDAN-CARD",
                        "employee_name": "Jordan Employee",
                        "ch_signoff_fullname": "Pat Signoff",
                        "staff_name": "Sam Staff",
                        "approver_name": "Alex Approver",
                        "email": "jordan@example.gov",
                        "phone": "555-867-5309",
                        "home_address": "742 Evergreen Terrace",
                        "card_number": "4532-0151-1283-0366",
                        "card_id": "4532015112830366",
                    },
                    {
                        "reference_number": "R-2",
                        "vendor": "Civic Supplies LLC",
                        "date": "2026-03-01",
                        "amount_usd": "350.00",
                        "cardholder": "Jordan Sensitive",
                        "card_id": "4532015112830366",
                    },
                ],
            },
        )
        dumped_replay = json.dumps(res.replay_bundle)
        dumped_full = json.dumps(res.to_dict())
        for secret in (
            "Jordan Sensitive",
            "JORDAN-CARD",
            "Jordan Employee",
            "Pat Signoff",
            "Sam Staff",
            "Alex Approver",
            "jordan@example.gov",
            "555-867-5309",
            "742 Evergreen Terrace",
            "4532-0151-1283-0366",
            "4532015112830366",
        ):
            self.assertNotIn(secret, dumped_replay, f"Leaked in replay_bundle: {secret}")
            self.assertNotIn(secret, dumped_full, f"Leaked in InvestigationResult: {secret}")

        self.assertTrue(res.replay_bundle["privacy_scrubbed"])
        self.assertIn("cardholder", res.replay_bundle["scrubbed_fields"])
        self.assertIn("home_address", res.replay_bundle["scrubbed_fields"])
        ok, errs = verify_replay_bundle(res.replay_bundle)
        self.assertTrue(ok, errs)

        # Direct build_replay_bundle call also scrubs automatically
        direct = build_replay_bundle(
            investigation_id="direct-1",
            method_id="repeat_purchases",
            question="Test scrubbing",
            inputs={"employee_name": "Taylor Private", "email": "taylor@agency.gov", "raw_card": "4532-0151-1283-0366"},
            findings=[],
        )
        direct_str = json.dumps(direct)
        self.assertNotIn("Taylor Private", direct_str)
        self.assertNotIn("taylor@agency.gov", direct_str)
        self.assertNotIn("4532-0151-1283-0366", direct_str)
        self.assertTrue(verify_replay_bundle(direct)[0])


class FictionalPreviewsAndLocalSetupTests(unittest.TestCase):
    def test_fictional_domain_and_flagship_previews_show_banner_and_disable_live_agency_links(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            epa_out = root / "epa"
            irs_out = root / "irs"
            osha_out = root / "osha"
            flag_out = root / "flagship"

            s_epa = build_epa_preview(out_dir=epa_out)
            s_irs = build_irs_preview(out_dir=irs_out)
            s_osha = build_osha_preview(out_dir=osha_out)
            s_flag = build_flagship_preview(out_dir=flag_out)

            for summary in (s_epa, s_irs, s_osha, s_flag):
                self.assertEqual(summary["data_origin"], DataOrigin.FICTIONAL_EXAMPLE.value)
                self.assertTrue(summary["is_fictional_sample"])

            # Verify prominent top banner and ZERO live clickable agency links to echo.epa.gov / apps.irs.gov / osha.gov
            for html_file, forbidden_href in (
                (epa_out / "index.html", "href=\"https://echo.epa.gov"),
                (epa_out / "facilities" / "110000342101.html", "href=\"https://echo.epa.gov"),
                (irs_out / "index.html", "href=\"https://apps.irs.gov"),
                (irs_out / "filings" / "52-1842109-202512.html", "href=\"https://apps.irs.gov"),
                (irs_out / "filings" / "47-3109822-202512.html", "href=\"https://apps.irs.gov"),
                (irs_out / "filings" / "25-0965412-202512.html", "href=\"https://apps.irs.gov"),
                (osha_out / "index.html", "href=\"https://www.osha.gov"),
                (osha_out / "inspections" / "1742089.html", "href=\"https://www.osha.gov"),
                (flag_out / "index.html", "href=\"https://apps.irs.gov"),
                (flag_out / "graph.html", "href=\"https://echo.epa.gov"),
            ):
                txt = html_file.read_text(encoding="utf-8")
                self.assertIn("FICTIONAL DEMONSTRATION — NOT REAL GOVERNMENT RECORDS", txt, str(html_file))
                self.assertNotIn(forbidden_href, txt, f"Live link remained in {html_file}")

    def test_local_setup_preview_only_labels_fictional_domains_honestly(self):
        src = (REPO_ROOT / "scripts" / "local_setup.py").read_text(encoding="utf-8")
        self.assertIn("fictional demonstration record(s)", src)
        self.assertNotIn("{r['record_count']} verified record(s)", src)


class RealDenverQuickstartTests(unittest.TestCase):
    def test_real_denver_quickstart_csv_hash_hygiene_and_fast_offline_cli(self):
        self.assertTrue(DENVER_CSV.is_file())
        self.assertTrue(DENVER_JSON.is_file())

        actual_sha = hashlib.sha256(DENVER_CSV.read_bytes()).hexdigest()
        spec = json.loads(DENVER_JSON.read_text(encoding="utf-8"))
        self.assertEqual(spec["blob_sha256"], actual_sha)
        self.assertFalse(is_synthetic_placeholder_sha256(actual_sha))
        self.assertEqual(spec["data_origin"], "official_record")
        self.assertEqual(spec["source_url"], "https://data.colorado.gov/d/66zf-qjdd")
        self.assertEqual(spec["license"], "Public Domain (City and County of Denver)")
        self.assertEqual(spec["layout"], "denver")
        self.assertEqual(spec["accounting_mode"], "repeated_amount")
        self.assertEqual(spec["approval_limit_usd"], 50000)

        with DENVER_CSV.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = list(reader.fieldnames or [])
            rows = list(reader)

        self.assertEqual(headers, ["reference_number", "transaction_date", "transaction_amount", "merchant", "program_area"])
        self.assertGreaterEqual(len(rows), 150)
        self.assertLessEqual(len(rows), 250)
        self.assertEqual(len(rows), len(spec["purchases"]))

        protected_re = re.compile(r"\b(police|sheriff|courts?|public\s+safety|prosecutor|attorney)\b", re.I)
        for row in rows:
            self.assertFalse(protected_re.search(f"{row['program_area']} {row['merchant']}"), row)

        # Run CLI end-to-end offline and verify < 2 seconds + real receipted repeat lead + multi-line collapse!
        t0 = time.perf_counter()
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "scripts/investigate.py",
                "run",
                "--method",
                "repeat_purchases",
                "--input",
                str(DENVER_JSON),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        elapsed = time.perf_counter() - t0
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 2.0, f"Denver quickstart took {elapsed:.2f}s (expected < 2s)")

        out = json.loads(proc.stdout)
        finding = out["findings"][0]
        self.assertEqual(finding["data_origin"], "official_record")
        self.assertIsNone(finding["fictional_warning"])
        self.assertFalse(finding["demonstration_only"])
        self.assertEqual(finding["receipts"][0]["blob_sha256"], actual_sha)

        metrics = finding["metrics"]
        self.assertEqual(metrics["accounting_mode"], "repeated_amount")
        self.assertEqual(metrics["layout"], "denver")
        self.assertGreater(metrics["multi_line_transactions"], 5)
        self.assertGreater(metrics["rows_collapsed"], 10)
        self.assertGreaterEqual(metrics["leads_count"], 1)
        lead = metrics["leads"][0]
        self.assertEqual(lead["vendor"], "SP INCREDIBLE COOKIES")
        self.assertEqual(lead["count"], 2)
        self.assertEqual(lead["total_usd_exact"], "3974.04")
        self.assertEqual(len(lead["transaction_refs"]), 2)
        self.assertTrue(out["evaluations"][0]["passed"])


class RepoHygieneAndCitationOnlyGateTests(unittest.TestCase):
    def _make_pack(self, root: Path, license_yaml: str, *, include_fixture: bool = False) -> None:
        (root / "domains" / "_template").mkdir(parents=True, exist_ok=True)
        (root / "domains" / "_template" / "SOURCE_LICENSE.yaml").write_text(
            (REPO_ROOT / "domains" / "_template" / "SOURCE_LICENSE.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        pack = root / "domains" / "state_cit"
        (pack / "loader").mkdir(parents=True)
        (pack / "preview").mkdir(parents=True)
        (pack / "tests").mkdir(parents=True)
        (root / "engine" / "db" / "migrations").mkdir(parents=True, exist_ok=True)
        (root / "engine" / "db" / "migrations" / "0099_state.sql").write_text("SELECT 1;\n", encoding="utf-8")
        (pack / "loader" / "load.py").write_text("# loader\n", encoding="utf-8")
        (pack / "preview" / "build.py").write_text("# preview\n", encoding="utf-8")
        if include_fixture:
            (pack / "fixtures").mkdir(parents=True)
            (pack / "fixtures" / "raw.json").write_text("{}\n", encoding="utf-8")

        (pack / "domain.yaml").write_text(
            "slug: state_cit\n"
            "name: State Registry\n"
            "site_host: preview-only.local\n"
            "status: preview_reference\n"
            "target_schema: state\n"
            "record_id_field: entity_id\n"
            "date_type: filing_date\n"
            "coverage_note: Citation-only reference.\n"
            "schema_migration: engine/db/migrations/0099_state.sql\n"
            "loader_module: domains/state_cit/loader/load.py\n"
            "preview_builder: domains/state_cit/preview/build.py\n"
            "test_dir: domains/state_cit/tests\n"
            "primary_sources:\n"
            "  - name: State Registry\n"
            "    url: https://www.example.gov/registry\n"
            "evidence_gates:\n"
            "  missing_is_never_zero: true\n"
            "  fail_closed_witness: true\n"
            "  no_individual_pii: true\n",
            encoding="utf-8",
        )
        (pack / "SOURCE_LICENSE.yaml").write_text(license_yaml, encoding="utf-8")

    def test_citation_only_gate_passes_without_fixtures_and_fails_if_raw_fixtures_bundled(self):
        citation_yaml = (
            "sources:\n"
            "  - source_id: state_registry\n"
            "    terms_url: https://www.example.gov/terms\n"
            "    redistribution_allowed: false\n"
            "    citation_allowed: true\n"
            "    retrieve_allowed: true\n"
            "    analyze_allowed: true\n"
            "    display_facts_allowed: true\n"
            "    commercial_use_allowed: false\n"
            "    contains_individual_pii: false\n"
            '    verified_date: "2026-12-21"\n'
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._make_pack(root, citation_yaml, include_fixture=False)
            self.assertEqual(gate1_domains(root), [])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._make_pack(root, citation_yaml, include_fixture=True)
            errs = gate1_domains(root)
            self.assertTrue(any("raw fixtures are bundled" in e for e in errs), errs)

        # Missing explicit retrieve_allowed fails citation-only gate
        incomplete_citation = citation_yaml.replace("    retrieve_allowed: true\n", "")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._make_pack(root, incomplete_citation, include_fixture=False)
            errs = gate1_domains(root)
            self.assertTrue(any("retrieve_allowed" in e for e in errs), errs)

    def test_version_unification_dead_domain_removal_docs_and_comment_hygiene(self):
        self.assertIn('version = "0.4.0"', (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("version: 0.4.0", (REPO_ROOT / "docs" / "openapi-readonly.yaml").read_text(encoding="utf-8"))
        conn_txt = (REPO_ROOT / "sources" / "connectors.py").read_text(encoding="utf-8")
        self.assertIn("ChatWithGovernment/0.4", conn_txt)
        self.assertNotIn("ChatWithGovernment/0.2", conn_txt)

        for rel in ("domains/cbo/domain.yaml", "domains/cbo/README.md"):
            txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("chatwithcbo.com", txt)
            self.assertIn("preview-only.local", txt)

        std = (REPO_ROOT / "EVIDENCE-STANDARD.md").read_text(encoding="utf-8")
        self.assertIn("auto_verified_edition", std)
        self.assertIn("published_finding", std)
        self.assertIn("demonstration_only", std)

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Investigate public spending on your own computer.", readme)
        self.assertIn("real_denver_pcard_quickstart.json", readme)
        self.assertIn('export CHATWITH_LLM_PROVIDER="openai"', readme)
        self.assertIn('export CHATWITH_LLM_PROVIDER="anthropic"', readme)
        self.assertIn("ChatWith Congress", readme)
        self.assertIn("ChatWithPGH", readme)
        self.assertIn("ChatWith Labs", readme)
        for jargon in ("Cestus", "Muckwire", "Hermes", "Deep-Loop"):
            self.assertNotIn(jargon, readme)

        self.assertFalse((REPO_ROOT / "engine" / "tests" / "test_codex_fixes_and_evidence.py").exists())
        self.assertTrue((REPO_ROOT / "engine" / "tests" / "test_evidence_and_reconciliation.py").is_file())

    def test_inline_card_numbers_in_vendor_question_lists_and_persistent_export_are_scrubbed(self):
        from research.persistent import scrub_shareable_bundle

        test_pan = "4532-0151-1283-0366"
        res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "question": f"Check purchases for card {test_pan} and contact jane@example.org",
                "blob_sha256": hashlib.sha256(b"pan-vendor-test").hexdigest(),
                "notes": [f"Inline PAN {test_pan} in list item"],
                "purchases": [
                    {"vendor": f"MERCHANT {test_pan}", "date": "2026-04-01", "amount_usd": "450.00"},
                    {"vendor": f"MERCHANT {test_pan}", "date": "2026-04-01", "amount_usd": "450.00"},
                ],
            },
        )
        finding_json = json.dumps(res.findings[0].to_dict())
        replay_json = json.dumps(res.replay_bundle)
        self.assertNotIn(test_pan, finding_json)
        self.assertNotIn("4532015112830366", finding_json)
        self.assertNotIn(test_pan, replay_json)
        self.assertNotIn("jane@example.org", replay_json)
        self.assertIn("[REDACTED_CARD_NUMBER]", finding_json)
        self.assertIn("[REDACTED_CARD_NUMBER]", replay_json)

        # Persistent shareable scrubber also catches inline PANs & URL-embedded emails
        raw_bundle = {
            "question": f"Audit {test_pan}",
            "source_url": "https://example.gov/report?contact=alice@example.org",
            "notes": [f"See {test_pan}"],
            "cardholder": "Private Person",
            "bundle_sha256": hashlib.sha256(b"dummy").hexdigest(),
        }
        shareable, extracted = scrub_shareable_bundle(raw_bundle)
        shareable_json = json.dumps(shareable)
        self.assertNotIn(test_pan, shareable_json)
        self.assertNotIn("alice@example.org", shareable_json)
        self.assertNotIn("Private Person", shareable_json)
        self.assertGreaterEqual(len(extracted), 4)

    def test_austin_exact_field_names_txn_ref_pan_scrub_and_pre_redaction_conflict_check(self):
        test_pan = "4532-0151-1283-0366"
        # 1. Exact Austin export headers (txn_number, purchase_date, item_total, vendor_name) sum cleanly
        austin_res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "layout": "austin",
                "blob_sha256": hashlib.sha256(b"austin-exact-headers").hexdigest(),
                "purchases": [
                    {
                        "txn_number": "TXN-100",
                        "purchase_date": "2026-04-01",
                        "item_total": "200.00",
                        "vendor_name": "ATX SUPPLY LLC",
                    },
                    {
                        "txn_number": "TXN-100",
                        "purchase_date": "2026-04-01",
                        "item_total": "300.00",
                        "vendor_name": "ATX SUPPLY LLC",
                    },
                ],
            },
        )
        austin_metrics = austin_res.findings[0].metrics
        self.assertEqual(austin_metrics["rows_screened"], 1)
        self.assertEqual(austin_metrics["excluded_missing_amount"], 0)
        self.assertEqual(austin_metrics["total_screened_usd"], "500.00")

        # 2. Card number in conflicting transaction_ref is redacted in findings AND replay
        # 3. Two Denver lines sharing a ref with DIFFERENT emails in vendor still trigger conflict
        conflict_res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "layout": "denver",
                "blob_sha256": hashlib.sha256(b"denver-conflict-pan-ref").hexdigest(),
                "purchases": [
                    {
                        "reference_number": test_pan,
                        "transaction_date": "2026-04-02",
                        "transaction_amount": "400.00",
                        "merchant": "VENDOR alice@example.org",
                    },
                    {
                        "reference_number": test_pan,
                        "transaction_date": "2026-04-02",
                        "transaction_amount": "400.00",
                        "merchant": "VENDOR bob@example.org",
                    },
                ],
            },
        )
        conflict_metrics = conflict_res.findings[0].metrics
        self.assertEqual(conflict_metrics["rows_screened"], 0)
        self.assertEqual(conflict_metrics["excluded_conflict"], 2)
        finding_json = json.dumps(conflict_res.findings[0].to_dict())
        self.assertNotIn(test_pan, finding_json)
        self.assertNotIn("alice@example.org", finding_json)
        self.assertNotIn("bob@example.org", finding_json)

    def test_numeric_pan_in_replay_url_encoded_emails_and_distinct_raw_vendor_grouping(self):
        from evidence.replay import scrub_sensitive_text
        from research.persistent import scrub_shareable_bundle

        pan_int = 4532015112830366
        pan_str = str(pan_int)

        # 1. Numeric/scientific/stringified-.0 JSON PAN in transaction_ref & reference_number is scrubbed cleanly in BOTH findings and replay
        sci_pan = Decimal("4.532015112830366E+15")
        for ref_key in ("transaction_ref", "reference_number"):
            for pan_val in (pan_int, float(pan_int), Decimal(pan_str), sci_pan, f"{pan_str}.0"):
                res = InvestigationRunner().run(
                    "repeat_purchases",
                    {
                        "layout": "denver",
                        "blob_sha256": hashlib.sha256(f"numeric-pan-{ref_key}-{pan_val!r}".encode()).hexdigest(),
                        "purchases": [
                            {
                                ref_key: pan_val,
                                "transaction_date": "2026-04-03",
                                "transaction_amount": "450.00",
                                "merchant": "CIVIC SUPPLY CO",
                            },
                            {
                                ref_key: pan_val,
                                "transaction_date": "2026-04-03",
                                "transaction_amount": "550.00",
                                "merchant": "CIVIC SUPPLY CO",
                            },
                        ],
                    },
                )
                finding_json = json.dumps(res.findings[0].to_dict())
                replay_json = json.dumps(res.replay_bundle)
                self.assertNotIn(pan_str, finding_json)
                self.assertNotIn(pan_str, replay_json)
                self.assertNotIn("4.532015112830366", finding_json)
                self.assertNotIn("4.532015112830366", replay_json)
                self.assertNotIn("[REDACTED_CARD_NUMBER].0", finding_json)
                self.assertNotIn("[REDACTED_CARD_NUMBER].0", replay_json)
                self.assertEqual(res.findings[0].metrics["conflicting_transaction_refs"], ["[REDACTED_CARD_NUMBER]"])
                self.assertEqual(
                    res.replay_bundle["inputs"]["purchases"][0][ref_key],
                    "[REDACTED_CARD_NUMBER]",
                )

        # 2. Persistent shareable scrubber also catches numeric PANs and URL-encoded emails (%40 / %2540)
        encoded_email = "alice%40example.org"
        double_encoded = "bob%2540example.org"
        self.assertNotIn(
            encoded_email,
            scrub_sensitive_text(f"https://example.gov/p?contact=contact%20{encoded_email}"),
        )
        self.assertIn(
            "contact%20[REDACTED_EMAIL]",
            scrub_sensitive_text(f"https://example.gov/p?contact=contact%20{encoded_email}"),
        )
        raw_bundle = {
            "question": f"Review https://example.gov/?u={encoded_email}&v={double_encoded}",
            "inputs": {"purchases": [{"reference_number": pan_int, "amount_cents": 45000}]},
            "bundle_sha256": hashlib.sha256(b"num-and-encoded").hexdigest(),
        }
        shareable, extracted = scrub_shareable_bundle(raw_bundle)
        shareable_json = json.dumps(shareable)
        self.assertNotIn(pan_str, shareable_json)
        self.assertNotIn("alice%40example.org", shareable_json)
        self.assertNotIn("bob%2540example.org", shareable_json)
        self.assertEqual(shareable["inputs"]["purchases"][0]["amount_cents"], 45000)
        self.assertGreaterEqual(len(extracted), 2)

        # 3. Distinct raw vendors that scrub to the same redacted display label are NEVER merged into one lead
        distinct_res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "layout": "denver",
                "blob_sha256": hashlib.sha256(b"distinct-url-email-vendors").hexdigest(),
                "purchases": [
                    {
                        "reference_number": "REF-A",
                        "transaction_date": "2026-04-04",
                        "transaction_amount": "400.00",
                        "merchant": "https://alice@example.org",
                    },
                    {
                        "reference_number": "REF-B",
                        "transaction_date": "2026-04-04",
                        "transaction_amount": "400.00",
                        "merchant": "https://bob@example.org",
                    },
                ],
            },
        )
        dm = distinct_res.findings[0].metrics
        self.assertEqual(dm["rows_screened"], 2)
        self.assertEqual(dm["distinct_vendor_count"], 2)
        self.assertEqual(dm["leads_count"], 0)
        self.assertEqual(dm["leads"], [])
        distinct_dump = json.dumps(distinct_res.to_dict())
        self.assertNotIn("alice@example.org", distinct_dump)
        self.assertNotIn("bob@example.org", distinct_dump)

        # Same raw vendor twice STILL produces a repeat lead with redacted display label
        same_res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "layout": "denver",
                "blob_sha256": hashlib.sha256(b"same-url-email-vendor").hexdigest(),
                "purchases": [
                    {
                        "reference_number": "REF-1",
                        "transaction_date": "2026-04-04",
                        "transaction_amount": "400.00",
                        "merchant": "https://alice@example.org",
                    },
                    {
                        "reference_number": "REF-2",
                        "transaction_date": "2026-04-04",
                        "transaction_amount": "400.00",
                        "merchant": "https://alice@example.org",
                    },
                ],
            },
        )
        sm = same_res.findings[0].metrics
        self.assertEqual(sm["distinct_vendor_count"], 1)
        self.assertEqual(sm["leads_count"], 1)
        self.assertEqual(sm["leads"][0]["vendor"], "https://[REDACTED_EMAIL]")
        self.assertNotIn("alice@example.org", json.dumps(same_res.to_dict()))

        # 4. Zero-valued Decimal('0') in card_id or vendor is preserved as "0" (never treated as empty!)
        zero_res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "blob_sha256": hashlib.sha256(b"decimal-zero-ids").hexdigest(),
                "purchases": [
                    {"vendor": Decimal("0"), "date": "2026-04-05", "amount_usd": "3000.00", "card_id": Decimal("0")},
                    {"vendor": Decimal("0"), "date": "2026-04-05", "amount_usd": "3000.00", "card_id": Decimal("0")},
                    {"vendor": Decimal("0"), "date": "2026-04-06", "amount_usd": "3000.00", "card_id": Decimal("0")},
                    {"vendor": Decimal("0"), "date": "2026-04-07", "amount_usd": "3000.00", "card_id": Decimal("0")},
                    {"vendor": "OTHER VENDOR", "date": "2026-04-08", "amount_usd": "100.00", "card_id": "1"},
                ],
            },
        )
        zm = zero_res.findings[0].metrics
        self.assertEqual(zm["rows_screened"], 5)
        self.assertEqual(zm["excluded_incomplete"], 0)
        self.assertIn("0", zm["distinct_vendors"])
        lead_rules = {(l["rule"], l["card_id"]) for l in zm["leads"]}
        self.assertIn(("repeat_equal_charges", "0"), lead_rules)
        self.assertIn(("single_card_vendor_concentration", "0"), lead_rules)

        # 5. Huge Decimal (e.g. Decimal('1e5000')) in card_id or transaction_ref never raises conversion errors
        huge_res = InvestigationRunner().run(
            "repeat_purchases",
            {
                "blob_sha256": hashlib.sha256(b"huge-decimal").hexdigest(),
                "purchases": [
                    {
                        "vendor": "CIVIC VENDOR",
                        "date": "2026-04-08",
                        "amount_usd": "300.00",
                        "card_id": Decimal("1e5000"),
                        "reference_number": Decimal("1e5000"),
                    }
                ],
            },
        )
        self.assertEqual(huge_res.findings[0].metrics["rows_screened"], 1)

        # 6. card_id supplied as float, '.0' string, or any equivalent scientific-notation string hashes identically in findings & scrubs in replay
        expected_card_hash = f"card:{hashlib.sha256(pan_str.encode('utf-8')).hexdigest()[:12]}"
        for card_val in (
            float(pan_int),
            f"{pan_str}.0",
            "4.532015112830366E+15",
            "4.532015112830366e15",
            "45.32015112830366e14",
            "4532015112830366e0",
            Decimal("4.532015112830366E+15"),
        ):
            card_res = InvestigationRunner().run(
                "repeat_purchases",
                {
                    "blob_sha256": hashlib.sha256(f"card-pan-{card_val!r}".encode()).hexdigest(),
                    "purchases": [
                        {"vendor": "CARD TEST VENDOR", "date": "2026-04-09", "amount_usd": "350.00", "card_id": card_val},
                        {"vendor": "CARD TEST VENDOR", "date": "2026-04-09", "amount_usd": "350.00", "card_id": card_val},
                    ],
                },
            )
            finding_json = json.dumps(card_res.findings[0].to_dict())
            replay_json = json.dumps(card_res.replay_bundle)
            self.assertNotIn(pan_str, finding_json)
            self.assertNotIn("4.532015112830366", finding_json)
            self.assertNotIn("45.32015112830366", finding_json)
            self.assertNotIn(pan_str, replay_json)
            self.assertNotIn("4.532015112830366", replay_json)
            self.assertNotIn("45.32015112830366", replay_json)
            self.assertEqual(card_res.findings[0].metrics["leads"][0]["card_id"], expected_card_hash)
            self.assertEqual(
                card_res.replay_bundle["inputs"]["purchases"][0]["card_id"],
                "[REDACTED_CARD_NUMBER]",
            )
        # Adjacent text touching scientific or .0 card tokens is still redacted
        self.assertEqual(scrub_sensitive_text("card4.532015112830366E+15"), "card[REDACTED_CARD_NUMBER]")
        self.assertEqual(scrub_sensitive_text("4.532015112830366E+15USD"), "[REDACTED_CARD_NUMBER]USD")
        self.assertEqual(scrub_sensitive_text("card4532015112830366.0USD"), "card[REDACTED_CARD_NUMBER]USD")


if __name__ == "__main__":
    unittest.main()
