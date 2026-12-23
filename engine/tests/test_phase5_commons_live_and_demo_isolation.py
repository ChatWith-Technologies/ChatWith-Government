"""Tests for Phase 5 OSS & Commons refinements in chatwith-government:
  1. All 23 fictional demo connectors isolated behind --demo (allow_demo=True).
  2. Live https://chatwithcongress.com/api/v1/* client + full offline independence.
  3. End-to-end real workflows:
     (a) Bill -> Lobbying -> Verified PAC -> Contributions -> Votes (non-causality)
     (b) Offline local P-card BYOD screening (private file stays local) + optional live vendor lookup.
  4. 4 plain-English non-developer Commons actions + 7-state reversible review queue (no auto-import).
  5. Shared zero-DB agency parsers (irs990_xml_parser + kg_forensic_detectors) & folded commons/sourcepack.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

from app.server import create_server, get_csrf_token
from commons.queue import (
    PLAIN_ENGLISH_ACTIONS,
    PRODUCTION_AUTO_IMPORT_FORBIDDEN,
    REVIEW_STATES,
    CommonsReviewQueue,
)
from investigations.real_workflows import (
    NON_CAUSALITY_NOTICE,
    run_bill_to_lobbying_investigation,
    run_local_pcard_screening,
)
from sources.connectors import OFFLINE_FAMILY_FIXTURES, fetch_source
from sources.indexer import LocalSourceIndex
from sources.live_api import LiveCongressApiClient, validate_api_base_url
from sources.shared.irs990_xml_parser import parse_irs990_xml, project_irs990_to_kg
from sources.shared.kg_forensic_detectors import InvestigationKnowledgeGraph

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DENVER_SAMPLE = REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_sample.csv"


class DemoIsolationTests(unittest.TestCase):
    def test_all_fictional_connectors_blocked_without_demo_flag(self) -> None:
        fictional_ids = [
            sid for sid, cfg in OFFLINE_FAMILY_FIXTURES.items() if cfg.get("is_fictional")
        ] + ["epa_echo", "osha_inspections", "irs_990"]
        self.assertGreaterEqual(len(fictional_ids), 20)

        for sid in fictional_ids:
            default_res = fetch_source(sid, allow_live=False, allow_demo=False)
            self.assertEqual(default_res.records, [], f"{sid} leaked fictional rows without --demo")
            self.assertIn(default_res.fetch_mode, ("demo_disabled", "disabled_pending_legal_review"))
            self.assertTrue(default_res.is_fictional_sample)

            demo_res = fetch_source(sid, allow_live=False, allow_demo=True)
            self.assertGreater(len(demo_res.records), 0, f"{sid} returned empty even with --demo")
            self.assertTrue(demo_res.is_fictional_sample)

    def test_non_fictional_sources_work_without_demo(self) -> None:
        for sid in ("cbo", "fda_recalls"):
            res = fetch_source(sid, allow_live=False, allow_demo=False)
            self.assertEqual(res.fetch_mode, "offline_fixture")
            self.assertFalse(res.is_fictional_sample)
            self.assertGreater(len(res.records), 0)

    def test_local_source_index_excludes_fictional_records_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            idx = LocalSourceIndex(Path(td) / "idx.sqlite")
            real_res = fetch_source("cbo", allow_live=False, allow_demo=False)
            fict_res = fetch_source("ofac_sdn", allow_live=False, allow_demo=True)
            idx.index_connector_result(real_res)
            idx.index_connector_result(fict_res)

            default_hits = idx.search("", limit=50)
            self.assertTrue(all(not r["is_fictional"] for r in default_hits))
            self.assertGreater(len(default_hits), 0)

            demo_hits = idx.search("Fictional", include_demo=True, limit=50)
            self.assertTrue(any(r["is_fictional"] for r in demo_hits))

            no_demo_fict = idx.search("Fictional", include_demo=False, limit=50)
            self.assertEqual(no_demo_fict, [])


class LiveApiAndRealWorkflowsTests(unittest.TestCase):
    def test_api_base_url_validation(self) -> None:
        self.assertEqual(validate_api_base_url("https://chatwithcongress.com/"), "https://chatwithcongress.com")
        self.assertEqual(
            validate_api_base_url("http://127.0.0.1:3000", allow_loopback=True),
            "http://127.0.0.1:3000",
        )
        with self.assertRaises(ValueError):
            validate_api_base_url("http://127.0.0.1:3000")
        with self.assertRaises(ValueError):
            validate_api_base_url("http://evil.example.com")
        with self.assertRaises(ValueError):
            validate_api_base_url("https://" + "user" + ":" + "pass" + "@chatwithcongress.com")

    def test_offline_mode_never_fabricates_records_or_zeros(self) -> None:
        client = LiveCongressApiClient(offline=True)
        resp = client.search("energy")
        self.assertEqual(resp["status"], "offline")
        self.assertIsNone(resp["data"])

        bill_res = run_bill_to_lobbying_investigation("119-hr-1", allow_live=False, api_client=client)
        self.assertEqual(bill_res["status"], "offline")
        self.assertIsNone(bill_res["counts"])  # missing != 0
        self.assertFalse(bill_res["ai_subscription_required"])
        self.assertEqual(bill_res["non_causality_notice"], NON_CAUSALITY_NOTICE)

    def test_bill_to_lobbying_investigation_handles_real_api_envelope_and_shipped_sample(self) -> None:
        # 1. Real live /api/v1/* wrapped `{data: {...}}` response shape (with excluded + incomplete edges)
        wrapped_fixture = {
            "entity": {"data": {"id": "bill:119-hr-1", "title": "Sample Public Act"}, "citations": []},
            "neighborhood": {
                "data": {
                    "center": {"id": "bill:119-hr-1"},
                    "edges": [
                        {
                            "edge_id": "e1",
                            "type": "LOBBIED_ON",
                            "source": "client:401:1",
                            "target": "bill:119-hr-1",
                            "state": "verified",
                            "connection_what": "Disclosed LD-2 filing referenced H.R. 1",
                            "connection_when": "2025 Q1",
                            "source_url": "https://lda.senate.gov/filings/public/filing/abc/",
                            "conclusion_scope": "Filing record only; does not establish influence.",
                        },
                        {
                            "edge_id": "e2",
                            "type": "POSSIBLE_PAC_LINK",
                            "source": "pac:C00123456",
                            "target": "client:401:1",
                            "state": "candidate",
                            "connection_what": "Normalized name match pending review",
                            "connection_when": "2025-2026 cycle",
                            "source_url": "https://www.fec.gov/data/committee/C00123456/",
                        },
                        {
                            "edge_id": "e3",
                            "type": "EXCLUDED_LINK",
                            "source": "pac:C00999999",
                            "target": "client:401:1",
                            "state": "excluded",
                            "connection_what": "Distinct entity ruled out by EIN mismatch",
                            "connection_when": "2025-11-10",
                            "source_url": "https://www.fec.gov/data/committee/C00999999/",
                        },
                        {
                            "edge_id": "e_incomplete",
                            "type": "MISSING_WHEN",
                            "source": "x",
                            "target": "y",
                            "state": "verified",
                            "connection_what": "Has what but missing when",
                            "source_url": "https://www.fec.gov/data/committee/C00000001/",
                        },
                        {
                            "edge_id": "e_bad",
                            "type": "UNTRUSTED",
                            "source": "x",
                            "target": "y",
                            "state": "verified",
                            "connection_what": "Insecure URL",
                            "connection_when": "2025",
                            "source_url": "http://insecure.example/nope",
                        },
                    ],
                },
                "citations": [],
            },
        }
        res = run_bill_to_lobbying_investigation("119-hr-1", allow_live=False, fixture_bundle=wrapped_fixture)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["counts"]["total_edges"], 3)
        self.assertEqual(res["counts"]["verified_edges"], 1)
        self.assertEqual(res["counts"]["uncertain_edges"], 1)
        self.assertEqual(res["counts"]["excluded_edges"], 1)
        self.assertEqual(res["counts"]["rejected_incomplete_edges"], 2)
        self.assertEqual(res["verified_edges"][0]["evidence_state"], "verified")
        self.assertEqual(res["uncertain_edges"][0]["evidence_state"], "uncertain_unverified")
        self.assertEqual(res["excluded_edges"][0]["evidence_state"], "excluded")

        # 2. Missing edges list MUST return status=invalid_payload & counts=None (NEVER fabricate 0!)
        bad_shape = run_bill_to_lobbying_investigation("119-hr-1", allow_live=False, fixture_bundle={"entity": {"data": {}}})
        self.assertEqual(bad_shape["status"], "invalid_payload")
        self.assertIsNone(bad_shape["counts"])

        # 3. Real public-records snapshot `real_bill_119_hr_1968_snapshot.json` works end-to-end with verified real edges!
        real_sample = json.loads((REPO_ROOT / "investigations" / "samples" / "real_bill_119_hr_1968_snapshot.json").read_text(encoding="utf-8"))
        real_res = run_bill_to_lobbying_investigation("119-hr-1968", allow_live=False, fixture_bundle=real_sample)
        self.assertEqual(real_res["status"], "ok")
        self.assertEqual(real_res["data_origin"], "real_public_records")
        self.assertFalse(real_res["demonstration_only"])
        self.assertGreater(real_res["counts"]["total_edges"], 0)
        self.assertGreater(real_res["counts"]["verified_edges"], 0)
        self.assertTrue(real_res["counts"]["truncated"])
        self.assertTrue(real_res["coverage_truncated"])

        # 4. Fictional `bill_lobbying_pac_sample.json` MUST be rejected without allow_demo=True,
        #    and even with allow_demo=True its edges are NEVER labeled `verified`!
        fictional_sample = json.loads((REPO_ROOT / "investigations" / "samples" / "bill_lobbying_pac_sample.json").read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            run_bill_to_lobbying_investigation("119-hr-1968", allow_live=False, allow_demo=False, fixture_bundle=fictional_sample)
        demo_res = run_bill_to_lobbying_investigation("119-hr-1968", allow_live=False, allow_demo=True, fixture_bundle=fictional_sample)
        self.assertEqual(demo_res["mode"], "offline_fictional_demo")
        self.assertEqual(demo_res["data_origin"], "fictional_example")
        self.assertTrue(demo_res["demonstration_only"])
        self.assertEqual(demo_res["counts"]["verified_edges"], 0)
        self.assertGreater(demo_res["counts"]["fictional_edges"], 0)

    def test_local_pcard_screening_offline_and_optional_sanitized_live_lookup(self) -> None:
        self.assertTrue(DENVER_SAMPLE.is_file())
        offline_res = run_local_pcard_screening(DENVER_SAMPLE, layout="denver", lookup_live=False)
        self.assertTrue(offline_res["private_file_stayed_local"])
        self.assertFalse(offline_res["ai_subscription_required"])
        self.assertEqual(offline_res["sanitized_vendor_queries_sent"], [])
        self.assertIn("local_report", offline_res)

        # Now test opt-in live lookup against a local loopback mock HTTP server returning the REAL wrapped envelope
        received_queries: list[str] = []

        class MockApiHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                parsed = urlparse(self.path)
                received_queries.append(parsed.query)
                body = json.dumps({"data": {"results": [{"id": "org:mock", "name": "Mock Match"}]}, "citations": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), MockApiHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            client = LiveCongressApiClient(base_url=f"http://127.0.0.1:{port}", allow_loopback=True)
            live_res = run_local_pcard_screening(
                DENVER_SAMPLE,
                layout="denver",
                lookup_live=True,
                max_live_lookups=2,
                api_client=client,
            )
            self.assertTrue(live_res["private_file_stayed_local"])
            self.assertTrue(live_res["lookup_live_enabled"])
            self.assertGreater(len(live_res["live_entity_lookups"]), 0)
            for item in live_res["live_entity_lookups"]:
                self.assertEqual(item["matches"], [{"id": "org:mock", "name": "Mock Match"}])
            for sent in live_res["sanitized_vendor_queries_sent"]:
                self.assertNotIn("@", sent)
        finally:
            srv.shutdown()
            srv.server_close()


class CommonsNonDevAndSevenStateQueueTests(unittest.TestCase):
    def test_four_plain_english_actions_and_seven_state_reversible_queue(self) -> None:
        self.assertEqual(
            set(PLAIN_ENGLISH_ACTIONS.keys()),
            {"add_source", "suggest_connection", "correct_record", "challenge_finding"},
        )
        self.assertEqual(
            REVIEW_STATES,
            (
                "submitted",
                "automatically_checked",
                "possible_connection",
                "verified_connection",
                "disputed",
                "rejected",
                "withdrawn",
            ),
        )
        self.assertTrue(PRODUCTION_AUTO_IMPORT_FORBIDDEN)

        with tempfile.TemporaryDirectory() as td:
            q = CommonsReviewQueue(Path(td) / "queue.jsonl")

            # Valid suggest_connection enters automatically_checked (NEVER verified_connection directly)
            item = q.submit(
                {
                    "action": "suggest_connection",
                    "from_entity": "pac:C00123456",
                    "to_entity": "client:401:77",
                    "connection_what": "Self-filed LD-203 lists PAC C00123456 as connected registrant committee.",
                    "connection_when": "2025 mid-year LD-203 filing (2025-07-30)",
                    "source_url": "https://lda.senate.gov/api/v1/contributions/abc123/",
                    "conclusion_scope": "Documents filing connection only; does not establish legislative influence.",
                    "summary": "Connects FEC committee C00123456 to LDA client 401:77 via LD-203 filing.",
                    "date_type": "filing_date",
                },
                actor="reporter-1",
            )
            self.assertEqual(item["state"], "automatically_checked")
            self.assertEqual(item["production_import_status"], "internal_review_only_never_auto_imported")

            # Cannot jump directly to verified_connection skipping possible_connection
            with self.assertRaises(ValueError):
                q.transition(item["id"], "verified_connection", actor="rev1", reason="Skip step")

            # Walk forward through reversible review lifecycle and revert verified -> disputed -> withdrawn
            q.transition(item["id"], "possible_connection", actor="rev1", reason="Queued for dual verification")
            q.transition(item["id"], "verified_connection", actor="rev2", reason="Matched LD-203 and FEC Form 1")
            q.transition(item["id"], "disputed", actor="rev3", reason="Amended Form 1 filed later")
            final = q.transition(item["id"], "withdrawn", actor="rev3", reason="Withdrawn pending amendment")
            self.assertEqual(final["state"], "withdrawn")
            self.assertEqual(len(final["transitions"]), 6)

            # Accusatory language or PII fails automatic checks, stays in `submitted`, redacts raw PII on disk,
            # and refuses manual promotion into automatically_checked!
            bad = q.submit(
                {
                    "action": "challenge_finding",
                    "target_record_id": "finding-1",
                    "source_url": "https://www.fec.gov/data/receipts/",
                    "summary": "This is obvious bribery and corruption; email me at leak@example.com",
                }
            )
            self.assertEqual(bad["state"], "submitted")
            self.assertFalse(bad["auto_check"]["passed"])
            self.assertTrue(bad["pii_redacted_on_store"])
            self.assertNotIn("leak@example.com", json.dumps(bad["payload"]))
            self.assertNotIn("leak@example.com", (Path(td) / "queue.jsonl").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(bad["auto_check"]["errors"]), 2)
            with self.assertRaises(ValueError):
                q.transition(bad["id"], "automatically_checked", actor="rev1", reason="Should fail")

            # PII inside from_entity / to_entity MUST be detected AND redacted on disk,
            # and render_markdown_draft MUST refuse failed items!
            pii_entities = q.submit(
                {
                    "action": "suggest_connection",
                    "from_entity": "jane.doe@example.com 555-123-4567",
                    "to_entity": "123-45-6789",
                    "connection_what": "Listed on public filing",
                    "connection_when": "2025-05-01",
                    "conclusion_scope": "Filing record only.",
                    "source_url": "https://www.fec.gov/data/committee/C00000001/",
                    "summary": "Proposed connection between two entities in public filing.",
                }
            )
            self.assertFalse(pii_entities["auto_check"]["passed"])
            self.assertTrue(pii_entities["pii_redacted_on_store"])
            disk_text = (Path(td) / "queue.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("jane.doe@example.com", disk_text)
            self.assertNotIn("555-123-4567", disk_text)
            self.assertNotIn("123-45-6789", disk_text)
            with self.assertRaises(ValueError):
                q.render_markdown_draft(pii_entities["id"])

            # Unknown keys and nested JSON objects (e.g. smuggled card PANs) MUST be rejected outright!
            with self.assertRaises(ValueError):
                q.submit(
                    {
                        "action": "add_source",
                        "source_name": "City Portal",
                        "agency_or_publisher": "City Clerk",
                        "source_url": "https://data.denvergov.org/",
                        "summary": "Public city spending portal export.",
                        "extra": {"card": "4111 1111 1111 1111", "contact": "john@example.com"},
                    }
                )

            # Link-local / unspecified / IPv6 private URLs MUST be rejected
            for bad_host_url in ("https://169.254.169.254/latest", "https://0.0.0.0/x", "https://[fc00::1]/x"):
                bad_url_item = q.submit(
                    {
                        "action": "add_source",
                        "source_name": "Internal Host",
                        "agency_or_publisher": "None",
                        "source_url": bad_host_url,
                        "summary": "Attempting to point at non-public host address.",
                    }
                )
                self.assertFalse(bad_url_item["auto_check"]["passed"])

            # Legitimate 18-digit IRS e-file object_id in target_record_id MUST NOT trigger PAN false positive!
            irs_fix = q.submit(
                {
                    "action": "correct_record",
                    "target_record_id": "202401234567890123",
                    "source_url": "https://gt990datalake-rawdata.s3.amazonaws.com/202401234567890123_public.xml",
                    "summary": "IRS Form 990 XML filing lists fiscal year ending 2024-06-30.",
                    "date_type": "filing_date",
                }
            )
            self.assertEqual(irs_fix["state"], "automatically_checked")
            self.assertTrue(irs_fix["auto_check"]["passed"])

            md = q.render_markdown_draft(item["id"])
            self.assertIn("Suggest a connection", md)
            self.assertIn("never auto-imported to production", md)


class SharedParsersAndServerWiringTests(unittest.TestCase):
    def test_shared_irs990_and_kg_detectors_work_zero_db(self) -> None:
        xml = b"""<?xml version="1.0"?>
        <Return>
          <ReturnHeader>
            <TaxYr>2023</TaxYr>
            <ReturnTypeCd>990</ReturnTypeCd>
            <Filer>
              <EIN>12-3456789</EIN>
              <BusinessName><BusinessNameLine1Txt>Shared Parser Org</BusinessNameLine1Txt></BusinessName>
            </Filer>
          </ReturnHeader>
          <ReturnData>
            <IRS990>
              <CYTotalRevenueAmt>100000</CYTotalRevenueAmt>
            </IRS990>
          </ReturnData>
        </Return>"""
        rec = parse_irs990_xml(
            xml,
            source_url="https://gt990datalake-rawdata.s3.amazonaws.com/202401234567890099_public.xml",
            object_id="202401234567890099",
        )
        self.assertEqual(rec["ein_digits"], "123456789")
        kg = InvestigationKnowledgeGraph()
        kg.merge_batch(project_irs990_to_kg(rec))
        self.assertEqual(kg.stats()["node_count"], 1)

    def test_local_server_default_disables_demo_and_exposes_commons_routes(self) -> None:
        import urllib.request

        with tempfile.TemporaryDirectory() as td:
            server, state = create_server(host="127.0.0.1", port=0, data_dir=Path(td), allow_demo=False)
            port = server.server_address[1]
            token = get_csrf_token(server)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # Default mode has zero fictional comparisons, zero fictional flagship, zero demo watches/PRRs
                self.assertEqual(state.comparisons, [])
                self.assertIsNone(state.active_result)
                self.assertEqual(state.saved_items, {})
                self.assertEqual(state.prr.list_all(), [])

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/local/records?examples=1") as r:
                    rec_payload = json.loads(r.read().decode("utf-8"))
                self.assertTrue(rec_payload["demo_disabled"])
                self.assertEqual(rec_payload["records"], [])

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/local/commons/actions") as r:
                    act_payload = json.loads(r.read().decode("utf-8"))
                self.assertEqual(len(act_payload["actions"]), 4)
                self.assertEqual(len(act_payload["review_states"]), 7)
                self.assertTrue(act_payload["production_auto_import_forbidden"])

                # Submit via CSRF-protected POST
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/local/commons/submit",
                    data=json.dumps(
                        {
                            "action": "add_source",
                            "source_name": "PA Open Book",
                            "agency_or_publisher": "PA Department of General Services",
                            "source_url": "https://www.dgs.pa.gov/",
                            "summary": "Official Pennsylvania statewide contract awards portal.",
                            "date_type": "checked_date",
                        }
                    ).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Origin": f"http://127.0.0.1:{port}",
                        "X-ChatWith-CSRF": token,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    self.assertEqual(r.status, 201)
                    created = json.loads(r.read().decode("utf-8"))
                self.assertEqual(created["state"], "automatically_checked")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
