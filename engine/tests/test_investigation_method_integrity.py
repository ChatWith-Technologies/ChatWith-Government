"""Evidence and matching boundaries for the reusable investigation methods."""

import random
import unittest
from unittest.mock import patch

from evidence.models import EvidenceLevel
from investigations.methods.controlled_timing_study import _permute_within_strata, run_controlled_permutation
from investigations.runner import InvestigationRunner

SHA = "a" * 64
URL = "https://example.org/record"


def firm(i):
    return {
        "firm_id": str(i), "family_id": f"family-{i}", "agency": "A", "size_tier": "small",
        "industry_naics": "123456", "link_state": "confirmed",
        "awards": [{"award_id": str(i), "date": "2025-02-01", "action_type": "new"}],
        "gifts": [{"transaction_id": str(i), "date": "2025-01-30", "amount_usd": "100.00"}],
    }


class InvestigationMethodIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.runner = InvestigationRunner()

    def test_no_synthetic_source_hashes(self):
        cases = {
            "bank_history": {"institution": {"cert": "X", "name": "Sample"}},
            "controlled_timing_study": {},
            "district_funding": {"congressional_district": "PA-12", "acs": {}},
            "legislative_diff_and_similarity": {"bill_id": "B", "versions": [{"text": "a"}, {"text": "b"}]},
            "procurement_competition": {},
            "revolving_door": {},
        }
        for method, inputs in cases.items():
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "blob_sha256"):
                self.runner.run(method, inputs)

        local = self.runner.run("repeat_purchases", {"purchases": []}).findings[0]
        self.assertEqual(local.receipts, [])
        self.assertIsNone(local.metrics["input_sha256"])
        submitted = self.runner.run("repeat_purchases", {"source_url": URL, "blob_sha256": SHA}).findings[0]
        self.assertEqual(submitted.receipts[0].date, "unknown")

    def test_empty_legislation_never_yields_a_finding(self):
        for versions in ([], [{"text": "one"}], [{"text": "one"}, {"text": "  "}]):
            result = self.runner.run("legislative_diff_and_similarity", {"bill_id": "B", "versions": versions})
            self.assertFalse(result.findings)
            self.assertTrue(result.unresolved_questions)

    def test_undated_contract_and_incomplete_amounts_stay_unknown(self):
        result = self.runner.run("follow_the_contract", {
            "bill_id": "B", "award_id": "X", "contractor_name": "Example",
            "source_url": URL, "blob_sha256": SHA, "enacted_on": "2025-01-01",
            "modifications": [{"date": "2025-02-15"}],
        })
        metrics = result.findings[0].metrics
        self.assertIsNone(metrics["pre_existing_contract"])
        self.assertIsNone(metrics["obligations_before_enactment_usd"])
        self.assertIsNone(metrics["obligations_on_or_after_enactment_usd"])
        edge = next(e for e in result.graph.edges() if e.edge_id.startswith("contract-award:"))
        self.assertIsNone(edge.valid_from)
        self.assertIsNone(edge.valid_to)

    def test_missing_inspection_and_month_only_tax_period_do_not_become_days(self):
        common = {"source_url": URL, "blob_sha256": SHA, "identifiers": {"ein": "123456789"}}
        result = self.runner.run("contractor_compliance", {
            "contractor": {**common, "entity_id": "A", "name": "Example"},
            "epa_records": [{**common, "registry_id": "B", "facility_name": "Example"}],
            "irs_records": [{**common, "ein": "123456789", "organization_name": "Example", "tax_period": "202512"}],
        })
        receipts = result.findings[0].receipts
        self.assertEqual([r.date for r in receipts], ["unknown"] * 3)
        self.assertIn("202512", receipts[-1].scope)
        for edge in result.graph.edges():
            if edge.edge_id.startswith("comp:"):
                self.assertIsNone(edge.valid_from)
                self.assertIsNone(edge.valid_to)

    def test_sparse_district_context_keeps_recorded_zero_separate(self):
        result = self.runner.run("district_funding", {
            "congressional_district": "PA-12", "acs": {"blob_sha256": SHA},
            "awards": [{"obligation_usd": 0, "amount_usd": 150}],
        })
        metrics = result.findings[0].metrics
        self.assertTrue(metrics["per_capita_awards_usd"]["missing"])
        self.assertEqual(metrics["total_awards_usd"]["value"], "0.00")

    def test_unknown_data_cannot_create_a_matched_firm(self):
        for missing in ("link_state", "family_id", "agency", "industry_naics", "size_tier"):
            bad = firm(4)
            del bad[missing]
            stats = run_controlled_permutation([firm(1), firm(2), firm(3), bad], n_permutations=10)
            self.assertEqual(stats["eligible_firms"], 3)
            self.assertEqual(stats["excluded_firms"][0]["firm_id"], "4")

        bad = firm(4)
        del bad["awards"][0]["action_type"]
        stats = run_controlled_permutation([bad])
        self.assertIsNone(stats["observed"]["before_rate"])
        self.assertEqual(stats["incomplete_awards_excluded"], 1)

    def test_modifications_cannot_hide_the_original_award(self):
        first = firm(1)
        first["awards"].insert(0, {"action_type": "modification", "award_id": "1", "date": "2026-02-15"})
        first["gifts"].insert(0, {"transaction_id": "1", "date": "2025-01-05"})
        stats = run_controlled_permutation([first, firm(2), firm(3)], n_permutations=10)
        self.assertEqual(stats["observed"]["before_gifts"], 3)
        self.assertEqual(stats["incomplete_gifts_excluded"], 1)
        self.assertEqual(stats["refunds_excluded"], 0)

    def test_shuffles_never_assign_the_same_family(self):
        members = [
            {"family_id": family, "firm_id": str(i), "new_award_dates": [i]}
            for i, family in enumerate(("a", "a", "b", "b", "c"))
        ]
        for seed in range(100):
            assigned = _permute_within_strata({("a", "b", "c"): members}, random.Random(seed))
            self.assertEqual(sorted(assigned.values()), [[i] for i in range(5)])
            for i, (j,) in assigned.items():
                self.assertNotEqual(members[int(i)]["family_id"], members[j]["family_id"])

    def test_impossible_or_failed_shuffles_return_no_tail_share(self):
        firms = [firm(1), firm(2), firm(3)]
        with patch.object(random.Random, "shuffle", return_value=None):
            stats = run_controlled_permutation(firms, n_permutations=10)
            self.assertEqual(stats["status"], "descriptive_only_sampling_failed")
            self.assertIsNone(stats["p_value_upper"])
        firms[1]["family_id"] = firms[0]["family_id"]
        finding = self.runner.run("controlled_timing_study", {"firms": firms, "blob_sha256": SHA}).findings[0]
        self.assertEqual(finding.level, EvidenceLevel.RESEARCH_LEAD)
        self.assertIsNone(finding.metrics["p_value_upper"])
        self.assertEqual(finding.metrics["n_permutations"], 0)
        self.assertEqual(finding.metrics["exchangeable_strata"], 0)
