"""Regression tests for evidence verification, event ledger, PRR lifecycle, and PAC-LDA reconciliation."""

from __future__ import annotations

import copy
import hashlib
import json
import unittest
from decimal import Decimal

from evidence.entity_resolution import EntityRecord, EntityResolver, evaluate_entity_resolution
from evidence.evaluator import IndependentEvaluator
from evidence.ledger import EvidenceEventLedger, RecordsRequestTracker
from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    EvidenceAvailability,
    EvidenceLevel,
    Finding,
    PrimaryReceipt,
    RelationshipState,
    weakest_confidence,
)
from evidence.reconcile_pac_lda import (
    OrganizationPairComparison,
    attribute_payments_without_multiplication,
    filter_comparisons,
    summarize_comparisons,
)
from investigations.runner import InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE

VALID_SHA = hashlib.sha256(b"chatwith-evidence-reconciliation-test-v1").hexdigest()


class EvidenceAndReconciliationTests(unittest.TestCase):
    def test_fec_form1_flag_never_overrides_explicit_exclusion_and_preserves_disagreement(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        # Add an explicit exclusion matching an org+pac pair that ALSO has fec_statement_of_organization_confirmed=True
        inputs["excluded_links"].append(
            {
                "entity_a_id": "org-aerospace-prime",
                "entity_a_name": "Cascade Aerospace Systems Inc.",
                "entity_b_id": "C00900001",
                "entity_b_name": "Cascade Aerospace Employees PAC",
                "reason": "Reviewed and set aside: conflicting registration history.",
                "source_url": "https://www.fec.gov/data/committee/C00900001/",
                "reviewed_on": "2025-05-10",
            }
        )
        res = InvestigationRunner().run("bill_lobbying_pac", inputs, investigation_id="reg-excl")
        f = res.findings[0]
        # Link MUST remain excluded (Set aside), disagreement preserved, and transactions skipped!
        pac_row = next(p for p in f.metrics["pac_links"] if p["pac_id"] == "C00900001")
        self.assertEqual(pac_row["state"], "excluded")
        self.assertEqual(pac_row["public_label"], "Set aside")
        self.assertTrue(any("Disagreement preserved" in c for c in f.contradictions))
        self.assertEqual(f.metrics["excluded_pac_transactions_skipped"], 2)
        # Graph edge must reflect excluded state and never assert unsupported corporate-treasury claim
        edge = next(e for e in res.graph.edges() if e.edge_id == "org-pac:org-aerospace-prime->C00900001")
        self.assertEqual(edge.state, RelationshipState.EXCLUDED)
        self.assertNotIn("corporate treasury", edge.conclusion_scope.lower())

    def test_missing_dates_never_default_to_2024_and_open_ended_plus_out_of_window_handled(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        # PAC 1: missing valid_from AND missing valid_to (must stay None, NEVER 2024-01-01!)
        inputs["pac_links"][0].pop("valid_from", None)
        inputs["pac_links"][0].pop("valid_to", None)
        # PAC 2: expired BEFORE vote_date (2025-03-11) -> out-of-window downgrade from Verified to Possible!
        inputs["pac_links"][1]["valid_from"] = "2022-01-01"
        inputs["pac_links"][1]["valid_to"] = "2024-12-31"

        res = InvestigationRunner().run("bill_lobbying_pac", inputs, investigation_id="reg-dates")
        f = res.findings[0]
        p1 = next(p for p in f.metrics["pac_links"] if p["pac_id"] == "C00900001")
        self.assertIsNone(p1["valid_from"])
        self.assertIsNone(p1["valid_to"])
        edge1 = next(e for e in res.graph.edges() if e.edge_id == "org-pac:org-aerospace-prime->C00900001")
        self.assertIsNone(edge1.valid_from)
        self.assertIn("not reported", edge1.connection_when.lower())

        p2 = next(p for p in f.metrics["pac_links"] if p["pac_id"] == "C00900002")
        self.assertEqual(p2["state"], "possible")
        self.assertTrue(any("Date scope mismatch" in c for c in f.contradictions))

    def test_fictional_amendment_acceptance_example_with_exact_decimal_math(self):
        # Amendment acceptance example: $500 May 7, $1,000 June 8, $500 June 16; vote June 10.
        # Amendment moves June 8 gift to June 18 -> before-vote drops from $1,500.00 to $500.00, total stays $2,000.00.
        base = {
            "bill": {
                "bill_id": "119-hr-9999",
                "congress": 119,
                "title": "Fictional Amendment Acceptance Bill",
                "vote_date": "2025-06-10",
                "source_url": "https://www.govinfo.gov/content/pkg/BILLS-119hr9999ih/xml/BILLS-119hr9999ih.xml",
                "blob_sha256": VALID_SHA,
            },
            "lobbying_filings": [
                {
                    "filing_id": "F-1",
                    "organization_id": "org-a",
                    "organization_name": "Civic Example Corp.",
                    "filing_period": "2025 Q2",
                    "period_start": "2025-04-01",
                    "period_end": "2025-06-30",
                    "filing_date": "2025-07-15",
                    "source_url": "https://lda.senate.gov/api/v1/filings/F-1/",
                    "blob_sha256": VALID_SHA,
                }
            ],
            "pac_links": [
                {
                    "organization_id": "org-a",
                    "pac_id": "C00888888",
                    "pac_name": "Civic Example PAC",
                    "connected_organization": "Civic Example Corp.",
                    "fec_statement_of_organization_confirmed": True,
                    "valid_from": "2025-01-01",
                    "valid_to": None,  # open-ended active record
                    "source_url": "https://www.fec.gov/data/committee/C00888888/",
                    "blob_sha256": VALID_SHA,
                }
            ],
            "votes": [
                {
                    "member_id": "M1",
                    "member_name": "Rep. Sample",
                    "party": "I",
                    "state": "PA",
                    "vote": "Yea",
                    "source_url": "https://clerk.house.gov/Votes/2025999",
                    "blob_sha256": VALID_SHA,
                }
            ],
            "contributions": [
                {"transaction_id": "TX1", "pac_id": "C00888888", "member_id": "M1", "amount_usd": "500.00", "transaction_date": "2025-05-07", "source_url": "https://www.fec.gov/data/disbursements/", "blob_sha256": VALID_SHA},
                {"transaction_id": "TX2", "pac_id": "C00888888", "member_id": "M1", "amount_usd": "1000.00", "transaction_date": "2025-06-08", "source_url": "https://www.fec.gov/data/disbursements/", "blob_sha256": VALID_SHA},
                {"transaction_id": "TX3", "pac_id": "C00888888", "member_id": "M1", "amount_usd": "500.00", "transaction_date": "2025-06-16", "source_url": "https://www.fec.gov/data/disbursements/", "blob_sha256": VALID_SHA},
            ],
        }
        runner = InvestigationRunner()
        r1 = runner.run("bill_lobbying_pac", base, investigation_id="amend-1")
        m1 = r1.findings[0].metrics
        self.assertEqual(m1["itemized_before_vote_usd"]["value"], "1500.00")
        self.assertEqual(m1["itemized_after_vote_usd"]["value"], "500.00")
        self.assertEqual(m1["verified_cycle_total_usd"]["value"], "2000.00")

        # Now amend TX2 -> TX2-AMEND dated June 18 (must supersede TX2 and NEVER count twice!)
        amended = copy.deepcopy(base)
        amended["contributions"].append(
            {
                "transaction_id": "TX2-AMEND",
                "supersedes_transaction_id": "TX2",
                "pac_id": "C00888888",
                "member_id": "M1",
                "amount_usd": "1000.00",
                "transaction_date": "2025-06-18",
                "source_url": "https://www.fec.gov/data/disbursements/",
                "blob_sha256": VALID_SHA,
            }
        )
        r2 = runner.run("bill_lobbying_pac", amended, investigation_id="amend-2")
        m2 = r2.findings[0].metrics
        self.assertEqual(m2["itemized_before_vote_usd"]["value"], "500.00")
        self.assertEqual(m2["itemized_after_vote_usd"]["value"], "1500.00")
        self.assertEqual(m2["verified_cycle_total_usd"]["value"], "2000.00")
        self.assertEqual(m2["superseded_amendments_excluded"], 1)

    def test_evaluator_keeps_records_inspectable_when_offline_and_rejects_accusatory_labels(self):
        rec = PrimaryReceipt(
            source_id="src-1",
            label="Official filing",
            url="https://www.govinfo.gov/content/pkg/BILLS-119hr1968enr/xml/BILLS-119hr1968enr.xml",
            date="2025-03-15",
            date_type="enactment_date",
            scope="119th Congress",
            blob_sha256=VALID_SHA,
            locator="section-1104",
        )
        bad_wording = Finding(
            finding_id="f-bad",
            title="SUSPICIOUS CRITICAL RISK payment",
            summary="Marked suspicious.",
            level=EvidenceLevel.SUPPORTED_FINDING,
            receipts=[rec],
            limitations=["Limited"],
            alternative_explanations=["Alt"],
        )
        res_bad = IndependentEvaluator().evaluate(bad_wording)
        self.assertFalse(res_bad.passed)
        self.assertTrue(res_bad.records_inspectable)
        self.assertTrue(any("Disallowed accusatory" in b for b in res_bad.blocking_reasons))

        # Lighter org-level Inference schema
        inf = Finding(
            finding_id="f-inf",
            title="Organization position on Section 1104",
            summary="Organization letter asked to remove reporting clause.",
            level=EvidenceLevel.SUPPORTED_FINDING,
            claim_kind=ClaimKind.INFERENCE,
            confidence=ConfidenceTier.SUGGESTIVE,
            confidence_reason="Dated public letter specifically names the clause.",
            receipts=[rec],
            limitations=["Position covers one provision only, not the entire bill."],
            alternative_explanations=["Organization may still support the broader bill."],
            what_would_change=["A later letter supporting revised language."],
        )
        res_inf = IndependentEvaluator().evaluate(inf)
        self.assertTrue(res_inf.passed, res_inf.blocking_reasons)
        self.assertEqual(weakest_confidence([ConfidenceTier.STRONG, ConfidenceTier.SUGGESTIVE]), ConfidenceTier.SUGGESTIVE)

    def test_event_ledger_and_prr_lifecycle_and_entity_eval(self):
        ledger = EvidenceEventLedger()
        ledger.record_version(
            doc_id="bill-1",
            source_url="https://www.govinfo.gov/",
            content_text="Section 1104 shall apply to FY2024 funds.",
            archive_url="https://web.archive.org/web/20250315/https://www.govinfo.gov/",
        )
        p1 = ledger.verify_passage(doc_id="bill-1", locator="sec-1104", quote="FY2024 funds")
        self.assertTrue(p1["resolved"])

        # Version 2 changes text -> passage verification reports stale & diff captures change
        ledger.record_version(
            doc_id="bill-1",
            source_url="https://www.govinfo.gov/",
            content_text="Section 1104 shall apply to FY2025 funds.",
        )
        p2 = ledger.verify_passage(doc_id="bill-1", locator="sec-1104", quote="FY2024 funds")
        self.assertFalse(p2["resolved"])
        self.assertEqual(p2["status"], EvidenceAvailability.STALE.value)
        diff = ledger.diff_versions("bill-1", 1, 2)
        self.assertTrue(diff["changed"])
        self.assertIn("-Section 1104 shall apply to FY2024 funds.", diff["unified_diff"])

        # Privacy rule: private doc cannot be sent to external archive URL
        with self.assertRaisesRegex(ValueError, "Privacy violation"):
            ledger.record_version(
                doc_id="priv-1",
                source_url="https://example.org/private",
                content_text="secret",
                archive_url="https://web.archive.org/save/x",
                is_private=True,
            )

        # PRR lifecycle: starts as draft (never auto-sent), user sends -> sourced deadline computed -> response + appeal
        prr = RecordsRequestTracker()
        req = prr.create_draft(
            request_id="prr-1",
            investigation_id="inv-1",
            missing_question="Signed contract modification P00326",
            agency_name="Department of the Air Force",
            requested_records=["Signed modification P00326 and accounting lines"],
            jurisdiction_rule_key="us_federal_foia",
        )
        self.assertEqual(req.status, "draft")
        self.assertIsNone(req.sent_date)
        prr.mark_sent_by_user("prr-1", sent_date="2026-12-01", tracking_ref="FOIA-2026-001")
        self.assertEqual(req.status, "sent_by_user")
        self.assertEqual(req.statutory_due_date, "2026-12-29")  # 20 business days
        prr.record_response(
            "prr-1",
            received_date="2026-12-12",
            outcome="partial_response",
            summary="Released 12 pages; redacted 2 pricing lines under Exemption 4.",
            redactions=[{"page": "4", "exemption": "5 U.S.C. 552(b)(4)"}],
            linked_finding_id="finding:contract:1",
        )
        self.assertEqual(req.status, "partial_response")
        self.assertEqual(len(req.redactions), 1)
        prr.record_appeal("prr-1", filed_date="2026-12-14", status="pending_administrative_appeal", note="Appealing b(4) redaction")
        self.assertEqual(req.status, "appealed")

        # Reversible entity link & precision/recall benchmark
        resolver = EntityResolver()
        resolver.link_reversible("alias-1", "canon-1", reason="Same EIN")
        self.assertEqual(resolver.canonical_id("alias-1"), "canon-1")
        self.assertTrue(resolver.unlink_reversible("alias-1", reason="Amended filing"))
        self.assertEqual(resolver.canonical_id("alias-1"), "alias-1")

        labeled = [
            (EntityRecord("a1", "Acme Corp", identifiers={"ein": "11-1111111"}), EntityRecord("a2", "Acme Corp.", identifiers={"ein": "11-1111111"}), "confirmed"),
            (EntityRecord("b1", "Northstar Consulting LLC", state="OH"), EntityRecord("b2", "Northstar Technology Inc.", state="OH"), "not_linked"),
            (EntityRecord("c1", "River Valley Health LLC", state="PA"), EntityRecord("c2", "River Valley Health Inc.", state="PA"), "possible"),
        ]
        metrics = evaluate_entity_resolution(resolver, labeled)
        self.assertEqual(metrics["confirmed_precision"], 1.0)
        self.assertEqual(metrics["confirmed_fp"], 0)
        self.assertEqual(metrics["abstained_to_possible"], 1)

    def test_pac_lda_reconciliation_never_multiplies_one_payment_across_33_possible_matches(self):
        # Construct 33 possible matches for one committee + 1 verified match for another
        pairs = [
            OrganizationPairComparison(
                fec_committee_id="C00248716",
                lda_client_native_id=f"client-{i}",
                state=RelationshipState.POSSIBLE,
                evidence_class="C_NAME_ONLY",
                reason="Name only",
                fec_committee_name="Multi Match PAC",
                connected_org_text="Example Group",
                fec_state="DC",
                lda_client_name="Example Group",
                lda_client_state="DC",
                self_filed=False,
                evidence_urls=("https://www.fec.gov/data/committee/C00248716/",),
                review_date="2026-11-10",
                db_applied_date="2026-11-28",
            )
            for i in range(33)
        ]
        pairs.append(
            OrganizationPairComparison(
                fec_committee_id="C00000885",
                lda_client_native_id="verified-1",
                state=RelationshipState.CONFIRMED,
                evidence_class="A_LD203_PACNAME",
                reason="LD-203 verified",
                fec_committee_name="Dual Decision PAC",
                connected_org_text="Verified Corp",
                fec_state="VA",
                lda_client_name="Verified Corp",
                lda_client_state="VA",
                self_filed=True,
                evidence_urls=("https://www.fec.gov/data/committee/C00000885/",),
                review_date="2026-11-10",
                db_applied_date="2026-11-28",
            )
        )
        pairs.append(
            OrganizationPairComparison(
                fec_committee_id="C00000885",
                lda_client_native_id="possible-2",
                state=RelationshipState.POSSIBLE,
                evidence_class="C_NAME_ANCHORED",
                reason="Outside firm name only",
                fec_committee_name="Dual Decision PAC",
                connected_org_text="Verified Corp",
                fec_state="VA",
                lda_client_name="Verified Corp",
                lda_client_state="DC",
                self_filed=False,
                evidence_urls=("https://www.fec.gov/data/committee/C00000885/",),
                review_date="2026-11-10",
                db_applied_date="2026-11-28",
            )
        )
        summary = summarize_comparisons(pairs)
        self.assertEqual(summary["max_possible_matches_committee"]["possible_count"], 33)
        self.assertIn("C00000885", summary["committees_with_multiple_decisions"])
        self.assertEqual(len(filter_comparisons(pairs, tab="all", query="C00000885")), 2)

        # 1 payment of $1,000 from C00248716 (33 possible) + 1 payment of $500 from C00000885 (1 verified + 1 possible)
        attr = attribute_payments_without_multiplication(
            pairs,
            [
                {"transaction_id": "P1", "pac_id": "C00248716", "amount_usd": "1000.00"},
                {"transaction_id": "P2", "pac_id": "C00000885", "amount_usd": "500.00"},
                {"transaction_id": "P2", "pac_id": "C00000885", "amount_usd": "500.00"},  # duplicate tx
            ],
        )
        self.assertEqual(attr["verified_attributed_total_usd"], "500.00")
        self.assertEqual(attr["unattributed_total_usd"], "1000.00")
        self.assertEqual(attr["duplicate_transactions_deduped"], 1)


if __name__ == "__main__":
    unittest.main()
