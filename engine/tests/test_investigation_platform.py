"""Comprehensive unit tests for ChatWith Government v0.2 investigation platform.

Covers:
  - Fail-closed entity resolution (including Northstar Consulting LLC vs Northstar Technology Inc.)
  - Fail-closed IndependentEvaluator (evaluator_unavailable never passes) & 3-tier output standard
  - Government Data Library (17 sources) & self-improving coverage-gap proposal curator
  - All 4 reusable investigation methods & Phase 1 flagship sample + replay bundle integrity
  - 8-role Autonomous Investigation Engine (offline deterministic + local client validation)
  - Isolated BYOD private workspace (CSV, JSON, XLSX, TXT)
  - Persistent investigations, corrections, and conclusion/evidence diff tracking
  - 3-view temporal Knowledge Graph Explorer with 4 mandatory edge answers
"""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from engine.reader.graph_explorer import publish_investigation_preview
from evidence.entity_resolution import EntityRecord, EntityResolver, ExclusionRule
from evidence.evaluator import IndependentEvaluator
from evidence.models import DataOrigin, EvidenceLevel, FICTIONAL_WARNING, Finding, PrimaryReceipt, RelationshipState
from evidence.replay import verify_replay_bundle
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE
from research.byod import PrivateBYODWorkspace
from research.engine import AutonomousInvestigationEngine
from research.persistent import PersistentInvestigationStore
from sources.curator import SourceCurator
from sources.library import SourceLibrary

VALID_SHA = hashlib.sha256(b"chatwith-official-test-record-v1").hexdigest()


def _sample_receipt(source_id: str = "gov-rec-1") -> PrimaryReceipt:
    return PrimaryReceipt(
        source_id=source_id,
        label="Primary test record",
        url="https://www.govinfo.gov/content/pkg/BILLS-119hr1968enr/xml/BILLS-119hr1968enr.xml",
        date="2025-03-15",
        date_type="enactment_date",
        scope="119th Congress",
        blob_sha256=VALID_SHA,
        locator="section/1104",
    )


def _create_minimal_xlsx(path: Path) -> None:
    """Create a valid minimal OOXML .xlsx file using Python stdlib only."""
    shared_strings = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="7" uniqueCount="7">'
        "<si><t>vendor</t></si>"
        "<si><t>date</t></si>"
        "<si><t>amount</t></si>"
        "<si><t>Northstar Consulting LLC</t></si>"
        "<si><t>Northstar Technology Inc.</t></si>"
        "<si><t>2026-01-15</t></si>"
        "<si><t>2026-01-15</t></si>"
        "</sst>"
    )
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" t="s"><v>5</v></c><c r="C2"><v>500.00</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3" t="s"><v>5</v></c><c r="C3"><v>500.00</v></c></row>'
        '<row r="4"><c r="A4" t="s"><v>4</v></c><c r="B4" t="s"><v>6</v></c><c r="C4"><v>500.00</v></c></row>'
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", shared_strings)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)


class EvidenceAndEntityResolutionTests(unittest.TestCase):
    def test_northstar_consulting_and_northstar_technology_never_merge(self):
        resolver = EntityResolver()
        a = EntityRecord("ent-1", "Northstar Consulting LLC", state="OH")
        b = EntityRecord("ent-2", "Northstar Technology Inc.", state="OH")
        match = resolver.compare(a, b)
        self.assertFalse(match.matched)
        self.assertIsNone(match.state)
        self.assertEqual(match.basis, "distinct_core_tokens")

    def test_authoritative_id_confirms_and_exclusion_persists(self):
        excl = ExclusionRule(
            entity_a_id="ent-a",
            entity_b_id="ent-b",
            reason="Verified distinct state incorporations",
            source_url="https://www.fec.gov/data/",
            reviewed_on="2026-12-01",
        )
        resolver = EntityResolver(exclusions=[excl])

        # Authoritative ID match -> CONFIRMED
        c1 = EntityRecord("org-1", "Cascade Aerospace Inc.", identifiers={"uei": "CASC12345678"})
        c2 = EntityRecord("org-2", "Cascade Aerospace Systems", identifiers={"uei": "CASC12345678"})
        m_conf = resolver.compare(c1, c2)
        self.assertTrue(m_conf.matched)
        self.assertEqual(m_conf.state, RelationshipState.CONFIRMED)

        # Recorded exclusion stays EXCLUDED
        e1 = EntityRecord("ent-a", "Acme Civic LLC")
        e2 = EntityRecord("ent-b", "Acme Civic Inc.")
        m_excl = resolver.compare(e1, e2)
        self.assertFalse(m_excl.matched)
        self.assertEqual(m_excl.state, RelationshipState.EXCLUDED)

        # Normalized core name match without authoritative ID -> POSSIBLE (never CONFIRMED)
        p1 = EntityRecord("p-1", "Allegheny River Materials LLC", state="PA")
        p2 = EntityRecord("p-2", "Allegheny River Materials Inc.", state="PA")
        m_poss = resolver.compare(p1, p2)
        self.assertTrue(m_poss.matched)
        self.assertEqual(m_poss.state, RelationshipState.POSSIBLE)

    def test_independent_evaluator_fails_closed_when_unavailable_and_enforces_three_tiers(self):
        finding = Finding(
            finding_id="f-1",
            title="Verified check",
            summary="Summary",
            level=EvidenceLevel.RESEARCH_LEAD,
            receipts=[_sample_receipt()],
            limitations=["Bounded snapshot"],
            alternative_explanations=["Routine scheduling"],
        )

        # Unavailable secondary evaluator MUST fail closed (never pass!)
        def broken_secondary(_f: Finding):
            raise ConnectionError("local evaluator offline")

        ev_unavail = IndependentEvaluator(secondary_evaluator=broken_secondary)
        res_unavail = ev_unavail.evaluate(finding, target_level=EvidenceLevel.SUPPORTED_FINDING)
        self.assertFalse(res_unavail.passed)
        self.assertEqual(res_unavail.status, "evaluator_unavailable")

        # Missing required secondary evaluator also fails closed
        ev_req = IndependentEvaluator(require_secondary_evaluator=True)
        res_req = ev_req.evaluate(finding, target_level=EvidenceLevel.SUPPORTED_FINDING)
        self.assertFalse(res_req.passed)
        self.assertEqual(res_req.status, "evaluator_unavailable")

        # Deterministic evaluator allows supported_finding, blocks published_finding without approval
        ev = IndependentEvaluator()
        ok_sup, _ = ev.promote(finding, EvidenceLevel.SUPPORTED_FINDING)
        self.assertTrue(ok_sup)
        self.assertEqual(finding.level, EvidenceLevel.SUPPORTED_FINDING)

        ok_pub, res_pub = ev.promote(finding, EvidenceLevel.PUBLISHED_FINDING)
        self.assertFalse(ok_pub)
        self.assertTrue(any("editorial_approval" in r for r in res_pub.blocking_reasons))

        # Adding editorial approval allows published_finding
        finding.editorial_approval = {"reviewer": "Lead Editor", "reviewed_on": "2026-12-15"}
        ok_pub2, _ = ev.promote(finding, EvidenceLevel.PUBLISHED_FINDING)
        self.assertTrue(ok_pub2)
        self.assertEqual(finding.level, EvidenceLevel.PUBLISHED_FINDING)

    def test_missing_coerced_to_zero_is_rejected(self):
        finding = Finding(
            finding_id="f-zero",
            title="Bad metric test",
            summary="Should fail",
            level=EvidenceLevel.SUPPORTED_FINDING,
            receipts=[_sample_receipt()],
            limitations=["Limited"],
            alternative_explanations=["Alt"],
            metrics={"after_vote_usd": {"value": 0, "missing": True}},
        )
        res = IndependentEvaluator().evaluate(finding)
        self.assertFalse(res.passed)
        self.assertTrue(any("missing=True" in b for b in res.blocking_reasons))


class SourcesAndCuratorTests(unittest.TestCase):
    def test_catalog_has_17_valid_sources_and_join_paths(self):
        lib = SourceLibrary.load_default()
        self.assertGreaterEqual(len(lib.all()), 17)
        self.assertEqual(lib.validate_all(), [])
        icij = lib.get("icij_offshore_leaks")
        self.assertIsNotNone(icij)
        self.assertEqual(icij.jurisdiction, "external_investigative")
        self.assertNotEqual(icij.authority_tier, "primary_government")

        path = lib.find_join_path("epa_echo", "cbo")
        self.assertIsNotNone(path)
        self.assertEqual(path[0], "epa_echo")
        self.assertEqual(path[-1], "cbo")

    def test_curator_detects_gaps_and_generates_human_gated_proposal(self):
        lib = SourceLibrary.load_default()
        curator = SourceCurator(lib)
        gaps = curator.detect_coverage_gaps("Which federal contractors with lobbying filings had OSHA workplace safety violations?")
        self.assertIn("osha_inspections", gaps["collected_sources"])
        missing_ids = {m["source_id"] for m in gaps["missing_sources"]}
        self.assertIn("usaspending", missing_ids)
        self.assertIn("senate_lda", missing_ids)

        gap = curator.record_anonymized_gap(source_id="usaspending", topic_label="Federal contract awards")
        self.assertTrue(gap.anonymized)
        proposal = curator.generate_integration_proposal("usaspending")
        self.assertTrue(proposal.requires_human_approval)
        self.assertEqual(proposal.approval_status, "pending_maintainer_review")
        self.assertIn("UNVERIFIED_REQUIRED", proposal.scaffold_domain_yaml)


class InvestigationsGraphAndResearchTests(unittest.TestCase):
    def test_flagship_bill_lobbying_pac_and_3_view_temporal_graph(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        runner = InvestigationRunner()
        res = runner.run("bill_lobbying_pac", inputs, investigation_id="test-flagship")
        self.assertEqual(len(res.findings), 1)
        f = res.findings[0]
        # Fictional H.R. 1968 demonstration sample MUST be capped below supported/published findings
        self.assertNotIn(f.level, (EvidenceLevel.SUPPORTED_FINDING, EvidenceLevel.PUBLISHED_FINDING))
        self.assertTrue(f.demonstration_only)
        self.assertEqual(f.data_origin, DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(f.fictional_warning, FICTIONAL_WARNING)
        self.assertEqual(res.data_origin, DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(res.fictional_warning, FICTIONAL_WARNING)
        ev = res.evaluations[0]
        self.assertFalse(ev.passed)
        self.assertEqual(ev.tier, "demonstration_only")
        self.assertFalse(ev.supported)
        self.assertTrue(ev.demonstration_only)
        self.assertEqual(ev.data_origin, DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(ev.fictional_warning, FICTIONAL_WARNING)
        # Aggregate date window limitation must be explicitly disclosed
        self.assertTrue(any("aggregate date window" in lim.lower() for lim in f.limitations))
        # Conflicting Nay voter who received PAC money must be surfaced
        self.assertTrue(any("Elena Brooks" in c for c in f.contradictions))

        # Verify all 3 graph views + excluded edge + temporal filtering + fictional data_origin propagation
        kg = res.graph
        self.assertEqual(kg.to_dict()["data_origin"], DataOrigin.FICTIONAL_EXAMPLE.value)
        self.assertEqual(kg.to_dict()["fictional_warning"], FICTIONAL_WARNING)
        self.assertTrue(kg.edges(view=GraphView.SOURCE))
        self.assertTrue(kg.edges(view=GraphView.RECORD))
        self.assertTrue(kg.edges(view=GraphView.INVESTIGATION))
        excluded_edges = kg.edges(view=GraphView.RECORD, states={RelationshipState.EXCLUDED})
        self.assertEqual(len(excluded_edges), 1)
        self.assertTrue(len(kg.edges(view=GraphView.RECORD, as_of_date="2025")) >= 5)
        self.assertEqual(len(kg.edges(view=GraphView.RECORD, as_of_date="2019")), 0)

        # Replay bundle SHA-256 passes intact and fails on tamper
        ok, errs = verify_replay_bundle(res.replay_bundle)
        self.assertTrue(ok, errs)
        tampered = copy.deepcopy(res.replay_bundle)
        tampered["question"] = "Tampered question"
        ok2, _ = verify_replay_bundle(tampered)
        self.assertFalse(ok2)

        # Interactive HTML + Graph Explorer preview publishes cleanly
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "preview"
            pub = publish_investigation_preview(res, out_dir=out)
            self.assertTrue((out / "index.html").is_file())
            self.assertTrue((out / "graph.html").is_file())
            self.assertTrue((out / "replay.json").is_file())
            self.assertGreater(pub["graph_edges"], 10)

    def test_graph_enforces_four_mandatory_edge_answers(self):
        kg = KnowledgeGraph()
        kg.add_node(GraphNode("a", "A", "organization", GraphView.RECORD))
        kg.add_node(GraphNode("b", "B", "contract", GraphView.RECORD))
        with self.assertRaisesRegex(ValueError, "answer #4"):
            kg.add_edge(
                GraphEdge(
                    edge_id="bad-1",
                    source_id="a",
                    target_id="b",
                    view=GraphView.RECORD,
                    state=RelationshipState.CONFIRMED,
                    connection_what="Awarded contract",
                    connection_when="2025-01-01",
                    source_record_url="https://www.usaspending.gov/",
                    conclusion_scope="",
                )
            )

    def test_repeat_purchases_keeps_northstar_entities_separate_and_catches_duplicates(self):
        runner = InvestigationRunner()
        res = runner.run(
            "repeat_purchases",
            {
                "purchases": [
                    {"vendor": "Northstar Consulting LLC", "date": "2026-01-15", "amount_usd": 500.0},
                    {"vendor": "Northstar Consulting LLC", "date": "2026-01-15", "amount_usd": 500.0},
                    {"vendor": "Northstar Technology Inc.", "date": "2026-01-15", "amount_usd": 500.0},
                ]
            },
        )
        metrics = res.findings[0].metrics
        self.assertEqual(metrics["distinct_vendors"], ["Northstar Consulting LLC", "Northstar Technology Inc."])
        self.assertEqual(metrics["leads_count"], 1)
        self.assertEqual(metrics["leads"][0]["vendor"], "Northstar Consulting LLC")
        self.assertEqual(metrics["leads"][0]["count"], 2)

    def test_autonomous_engine_runs_all_8_roles_offline_and_proposes_gaps(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        engine = AutonomousInvestigationEngine()
        report = engine.investigate(inputs["question"], inputs=inputs)
        self.assertEqual(report.backend_mode, "offline_deterministic")
        self.assertEqual(report.selected_method_id, "bill_lobbying_pac")
        self.assertEqual(len(report.plan), 8)
        self.assertTrue(all(t.status == "completed" for t in report.plan))
        self.assertTrue(any(t.model_tier == "small" for t in report.plan))
        self.assertTrue(any(t.model_tier == "flagship" for t in report.plan))
        self.assertTrue(len(report.integration_proposals) >= 1)

    def test_byod_private_workspace_ingests_xlsx_and_isolates_from_public_db(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            xlsx_path = td_path / "pcard.xlsx"
            _create_minimal_xlsx(xlsx_path)

            ws = PrivateBYODWorkspace(td_path / "private_ws", workspace_id="journalist-desk")
            self.assertFalse(ws.public_db_write_permitted)
            doc = ws.ingest_file(xlsx_path)
            self.assertEqual(doc.format, "xlsx")
            self.assertEqual(doc.row_count, 3)

            screen = ws.screen_spending_rows(doc.doc_id)
            leads = screen["findings"][0]["metrics"]["leads"]
            self.assertEqual(len(leads), 1)
            self.assertEqual(leads[0]["vendor"], "Northstar Consulting LLC")

            public_catalog = [
                EntityRecord("pub-1", "Northstar Consulting LLC", state="OH"),
                EntityRecord("pub-2", "Northstar Technology Inc.", state="OH"),
            ]
            xref = ws.cross_reference_public_records(public_catalog)
            self.assertTrue(xref["isolated_private_workspace"])
            self.assertFalse(xref["public_db_modified"])
            self.assertEqual(len(xref["matched_entities"]), 2)
            # Each Northstar entity matches ONLY itself, never the other
            for item in xref["matched_entities"]:
                self.assertEqual(len(item["public_matches"]), 1)

            foia = ws.draft_records_request(agency_name="City Procurement Office", items_requested=["Invoices for 2026-01-15"])
            self.assertIn("Public Records Request Draft", foia)

    def test_persistent_investigation_watch_and_diff_detects_amendments_and_resolved_questions(self):
        base_inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        updated_inputs = copy.deepcopy(base_inputs)
        # Amend filing SHA-256 and replace aggregate-window contribution with itemized date
        updated_inputs["lobbying_filings"][0]["blob_sha256"] = "b" * 64
        updated_inputs["contributions"][2] = {
            "transaction_id": "FEC-AGG-2025-Q1",
            "pac_id": "C00900002",
            "member_id": "M000103",
            "amount_usd": 3000.0,
            "date_granularity": "itemized",
            "transaction_date": "2025-03-20",
            "source_url": "https://www.fec.gov/data/committee/C00900002/",
            "blob_sha256": "c" * 64,
        }

        runner = InvestigationRunner()
        with tempfile.TemporaryDirectory() as td:
            store = PersistentInvestigationStore(Path(td) / "store")
            r1 = runner.run("bill_lobbying_pac", base_inputs, investigation_id="watch-119-hr-1968")
            s1 = store.save(r1)
            self.assertEqual(s1["revision"], 1)
            self.assertIsNone(s1["diff"])

            corr = store.record_correction(
                "watch-119-hr-1968",
                note="FEC Q1 itemized Schedule B amendment published.",
                source_url="https://www.fec.gov/data/committee/C00900002/",
                recorded_by="Civic Reviewer",
            )
            self.assertIn("amendment", corr["note"])

            r2 = store.rerun_and_diff("watch-119-hr-1968", updated_inputs, runner=runner)
            self.assertEqual(r2["revision"], 2)
            diff = r2["diff"]
            self.assertTrue(diff["conclusion_changed"])
            self.assertIn("lda:LDA-2025-Q1-001", diff["amended_receipts"])
            self.assertTrue(len(diff["resolved_questions"]) >= 1)
            self.assertTrue(any("Amended filing" in n for n in diff["notifications"]))


if __name__ == "__main__":
    unittest.main()
