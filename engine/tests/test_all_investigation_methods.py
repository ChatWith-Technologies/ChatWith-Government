"""Comprehensive tests for all 14 reusable investigation methods, controlled timing study, and pipeline chaining."""

from __future__ import annotations

import hashlib
import json
import unittest

from investigations.pipeline import PipelineStepSpec, run_investigation_pipeline
from investigations.runner import InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE

SHA = hashlib.sha256(b"chatwith-all-methods-official-test-v1").hexdigest()


class AllInvestigationMethodsTests(unittest.TestCase):
    def test_all_14_methods_registered(self):
        runner = InvestigationRunner()
        ids = {m["method_id"] for m in runner.list_methods()}
        expected = {
            "bill_lobbying_pac",
            "follow_the_contract",
            "follow_the_grant",
            "procurement_competition",
            "repeat_purchases",
            "contractor_compliance",
            "corporate_ownership_history",
            "nonprofit_money_flows",
            "bank_history",
            "district_funding",
            "legislative_diff_and_similarity",
            "lobbying_position_analysis",
            "revolving_door",
            "controlled_timing_study",
        }
        self.assertTrue(expected.issubset(ids), f"Missing: {expected - ids}")

    def test_grant_procurement_ownership_nonprofit_bank_district_diff_revdoor(self):
        runner = InvestigationRunner()

        # 1. follow_the_grant
        g_res = runner.run(
            "follow_the_grant",
            {
                "grant": {
                    "award_id": "GR-2025-100",
                    "awarding_agency": "Department of Energy",
                    "prime_recipient": "Mid-Atlantic Grid Consortium",
                    "obligation_usd": "1000000.00",
                    "award_date": "2025-04-01",
                    "source_url": "https://www.usaspending.gov/award/GR-2025-100",
                    "blob_sha256": SHA,
                },
                "subawards": [
                    {"subaward_id": "SUB-1", "subrecipient_name": "River Valley Energy Lab", "amount_usd": "250000.00", "action_date": "2025-05-15"}
                ],
            },
        )
        self.assertTrue(g_res.evaluations[0].passed)
        self.assertEqual(g_res.findings[0].metrics["prime_minus_reported_subawards_usd"]["value"], "750000.00")

        # 2. procurement_competition keeps Emergency separate from Sole Source!
        p_res = runner.run(
            "procurement_competition",
            {
                "awards": [
                    {"award_id": "A1", "vendor_name": "Alpha LLC", "amount_usd": "100000.00", "procurement_method": "Competitive Bid"},
                    {"award_id": "A2", "vendor_name": "Beta Inc.", "amount_usd": "80000.00", "procurement_method": "Emergency"},
                    {"award_id": "A3", "vendor_name": "Gamma Corp.", "amount_usd": "90000.00", "procurement_method": "Sole Source"},
                    {"award_id": "A3", "vendor_name": "Gamma Corp.", "amount_usd": "90000.00", "procurement_method": "Sole Source"},  # duplicate
                ],
                "blob_sha256": SHA,
            },
        )
        self.assertTrue(p_res.evaluations[0].passed)
        counts = p_res.findings[0].metrics["counts_by_method"]
        self.assertEqual(counts["emergency"], 1)
        self.assertEqual(counts["sole_source"], 1)
        self.assertEqual(p_res.findings[0].metrics["duplicate_rows_deduped"], 1)

        # 3. corporate_ownership_history
        o_res = runner.run(
            "corporate_ownership_history",
            {
                "parent": {
                    "entity_id": "parent-1",
                    "name": "Cascade Holdings Corporation",
                    "cik": "0001900001",
                    "filing_date": "2025-02-18",
                    "source_url": "https://www.sec.gov/edgar/browse/?CIK=0001900001",
                    "blob_sha256": SHA,
                },
                "subsidiaries": [
                    {"entity_id": "sub-a", "name": "Cascade Aerospace Systems Inc.", "acquired_date": "2019-06-01", "source_filing": "10-K Exhibit 21"},
                    {"entity_id": "sub-b", "name": "Legacy Parts Co.", "acquired_date": "2015-01-01", "divested_date": "2022-08-10", "source_filing": "10-K Exhibit 21"},
                ],
            },
        )
        self.assertTrue(o_res.evaluations[0].passed)
        self.assertEqual(o_res.findings[0].metrics["divested_subsidiaries"], 1)

        # 4. nonprofit_money_flows
        n_res = runner.run(
            "nonprofit_money_flows",
            {
                "organization": {
                    "ein": "52-1842109",
                    "organization_name": "Civic Transparency Research Institute",
                    "tax_period": "202512",
                    "total_revenue_usd": "4820150.00",
                    "total_expenses_usd": "4390200.00",
                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                    "blob_sha256": SHA,
                },
                "grants_paid": [{"recipient_name": "Local Data Initiative", "recipient_ein": "47-1112223", "amount_usd": "125000.00"}],
                "related_organizations": [{"name": "Civic Action 501(c)(4)", "ein": "52-1842999", "relationship_type": "501(c)(4) affiliate"}],
            },
        )
        self.assertTrue(n_res.evaluations[0].passed)

        # 5. bank_history
        b_res = runner.run(
            "bank_history",
            {
                "institution": {
                    "cert": "90412",
                    "name": "Three Rivers Commercial Bank",
                    "state": "PA",
                    "active": True,
                    "assets_thousands_usd": "14250000",
                    "holding_company_name": "Three Rivers Bancorp Inc.",
                    "as_of_date": "2026-09-30",
                    "event_history": [{"date": "2022-10-15", "event": "Merger"}],
                    "blob_sha256": SHA,
                }
            },
        )
        self.assertTrue(b_res.evaluations[0].passed)

        # 6. district_funding
        d_res = runner.run(
            "district_funding",
            {
                "congressional_district": "PA-12",
                "acs": {
                    "vintage": "2020-2024 ACS 5-Year (119th Congress)",
                    "population": 764200,
                    "population_moe": 3120,
                    "median_household_income_usd": "72450.00",
                    "income_moe_usd": "1480.00",
                    "as_of_date": "2025-12-10",
                    "blob_sha256": SHA,
                },
                "awards": [{"obligation_usd": "7642000.00"}],
            },
        )
        self.assertTrue(d_res.evaluations[0].passed)
        self.assertEqual(d_res.findings[0].metrics["per_capita_awards_usd"]["value"], "10.00")

        # 7. legislative_diff_and_similarity
        l_res = runner.run(
            "legislative_diff_and_similarity",
            {
                "bill_id": "119-hr-1968",
                "versions": [
                    {"version_code": "ih", "date": "2025-03-10", "text": "Sec. 1104. Funds prohibited in FY2024.\n"},
                    {"version_code": "enr", "date": "2025-03-15", "text": "Sec. 1104. Funds specifically prohibited in FY2024.\n"},
                ],
                "comparison_bills": [
                    {"bill_id": "112-hr-1473", "title": "FY2011 Full-Year CR", "text": "Sec. 1105. Funds specifically prohibited in FY2010."}
                ],
                "blob_sha256": SHA,
            },
        )
        self.assertTrue(l_res.evaluations[0].passed)
        self.assertGreater(l_res.findings[0].metrics["similarities"][0]["jaccard_similarity"], 0.3)

        # 8. revolving_door (preserves names as filed; rejects private street address!)
        rd_res = runner.run(
            "revolving_door",
            {
                "transitions": [
                    {
                        "person_name_as_filed": "Alex Jordan",
                        "covered_government_position": "Senior Legislative Assistant",
                        "government_office": "House Armed Services Committee",
                        "government_end_date": "2023-06-30",
                        "lobbying_client": "Cascade Aerospace Systems Inc.",
                        "lobbying_start_date": "2024-09-01",
                    }
                ],
                "blob_sha256": SHA,
            },
        )
        self.assertTrue(rd_res.evaluations[0].passed)
        with self.assertRaisesRegex(ValueError, "private_street_address"):
            runner.run(
                "revolving_door",
                {
                    "transitions": [
                        {
                            "person_name_as_filed": "Alex Jordan",
                            "covered_government_position": "Staffer",
                            "government_office": "Senate",
                            "lobbying_client": "Acme",
                            "private_street_address": "123 Main St",
                        }
                    ]
                },
            )

    def test_lobbying_position_analysis_two_bills_mixed_missing_and_changed_text(self):
        runner = InvestigationRunner()
        res = runner.run(
            "lobbying_position_analysis",
            {
                "organization_name": "Great Lakes Manufacturing Alliance",
                "targets": [
                    {
                        "bill_id": "119-hr-1968",
                        "provision": "Section 1104",
                        "bill_version": "ih (March 10, 2025)",
                        "statements": [
                            {
                                "text": "We ask lawmakers to remove the reporting requirement in Section 1104.",
                                "source_url": "https://lda.senate.gov/api/v1/filings/example-1/",
                                "date": "2025-03-10",
                                "blob_sha256": SHA,
                            }
                        ],
                    },
                    {
                        "bill_id": "119-hr-2040",
                        "provision": "full bill",
                        "bill_version": "ih",
                        "lda_mention_only": True,
                        "lda_receipt": {
                            "source_url": "https://lda.senate.gov/api/v1/filings/example-1/",
                            "date": "2025-04-18",
                            "blob_sha256": SHA,
                        },
                    },
                    {
                        "bill_id": "119-s-500",
                        "provision": "Title II",
                        "bill_version": "es (amended text)",
                        "statements": [
                            {"text": "We support Title II tax credits.", "source_url": "https://lda.senate.gov/api/v1/filings/a/", "date": "2025-05-01", "blob_sha256": SHA},
                            {"text": "We oppose Section 204 compliance rules.", "source_url": "https://lda.senate.gov/api/v1/filings/b/", "date": "2025-05-12", "blob_sha256": SHA},
                        ],
                    },
                ],
            },
        )
        self.assertEqual(len(res.findings), 3)
        self.assertTrue(all(ev.passed for ev in res.evaluations))
        stances = [f.metrics["stance"] for f in res.findings]
        # Bill 1 opposes, Bill 2 stays UNCLEAR (never propagated from Bill 1!), Bill 3 is MIXED!
        self.assertEqual(stances, ["opposes", "unclear", "mixed"])

    def test_controlled_timing_study_on_simulated_null_seasonal_and_planted_effect_data(self):
        runner = InvestigationRunner()

        # A. Simulated NULL seasonal data: all 6 firms in same stratum donate on same election-cycle
        #    fundraising days and receive awards on staggered fiscal dates -> p-value must stay non-significant (null!)
        null_firms = []
        base_award_days = ["2025-02-15", "2025-04-20", "2025-06-10", "2025-08-18", "2025-10-22", "2025-12-05"]
        for i in range(6):
            null_firms.append(
                {
                    "firm_id": f"null-firm-{i}",
                    "family_id": f"fam-{i}",
                    "agency": "DOD",
                    "industry_naics": "336411",
                    "size_tier": "large",
                    "link_state": "confirmed",
                    "awards": [
                        {"award_id": f"AW-{i}-1", "action_type": "new", "date": base_award_days[i]},
                        {"award_id": f"AW-{i}-MOD", "action_type": "modification", "date": "2025-03-01"},
                    ],
                    "gifts": [
                        {"transaction_id": f"G-{i}-1", "date": "2025-03-25", "amount_usd": "5000.00"},
                        {"transaction_id": f"G-{i}-2", "date": "2025-09-25", "amount_usd": "5000.00"},
                        {"transaction_id": f"G-{i}-REF", "date": "2025-02-01", "amount_usd": "-500.00", "is_refund": True},
                    ],
                }
            )

        res_null = runner.run(
            "controlled_timing_study",
            {"firms": null_firms, "primary_window_days": 30, "n_permutations": 500, "seed": 42, "blob_sha256": SHA},
        )
        self.assertTrue(res_null.evaluations[0].passed)
        m_null = res_null.findings[0].metrics
        self.assertEqual(m_null["modifications_excluded"], 6)
        self.assertEqual(m_null["refunds_excluded"], 6)
        self.assertGreaterEqual(m_null["p_value_upper"], 0.05)

        # B. Simulated PLANTED effect: every firm donates 10 days before its own unique award date (zero overlap across peers)
        planted_dates = [
            ("2025-02-20", "2025-02-10"),
            ("2025-04-20", "2025-04-10"),
            ("2025-06-20", "2025-06-10"),
            ("2025-08-20", "2025-08-10"),
            ("2025-10-20", "2025-10-10"),
            ("2025-12-20", "2025-12-10"),
        ]
        planted_firms = [
            {
                "firm_id": f"plant-{i}",
                "family_id": f"pfam-{i}",
                "agency": "DOD",
                "industry_naics": "336411",
                "size_tier": "large",
                "link_state": "confirmed",
                "awards": [{"award_id": f"PAW-{i}", "action_type": "new", "date": aw_d}],
                "gifts": [{"transaction_id": f"PG-{i}", "date": g_d, "amount_usd": "2500.00"}],
            }
            for i, (aw_d, g_d) in enumerate(planted_dates)
        ]
        res_planted = runner.run(
            "controlled_timing_study",
            {"firms": planted_firms, "primary_window_days": 30, "n_permutations": 500, "seed": 42, "blob_sha256": SHA},
        )
        self.assertTrue(res_planted.evaluations[0].passed)
        m_plant = res_planted.findings[0].metrics
        self.assertEqual(m_plant["observed"]["before_rate"], 1.0)
        self.assertLess(m_plant["p_value_upper"], 0.01)
        # Never emits forbidden SUSPICIOUS / CRITICAL wording!
        self.assertNotIn("SUSPICIOUS", res_planted.findings[0].summary.upper())
        self.assertNotIn("CRITICAL", res_planted.findings[0].summary.upper())

    def test_investigation_pipeline_chaining(self):
        sample = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        chained = run_investigation_pipeline(
            pipeline_id="chain-119-hr-1968",
            question="Trace lobbying, PAC gifts, votes, and downstream contract modifications on H.R. 1968",
            steps=[
                PipelineStepSpec(step_id="step1", method_id="bill_lobbying_pac", inputs=sample),
                PipelineStepSpec(
                    step_id="step2",
                    method_id="follow_the_contract",
                    inputs={
                        "bill_id": "119-hr-1968",
                        "enacted_on": "2025-03-15",
                        "contractor_name": "Cascade Aerospace Systems Inc.",
                        "award_id": "CONT_AWD_EXAMPLE_001",
                        "award_start_date": "2021-01-10",
                        "source_url": "https://www.usaspending.gov/award/CONT_AWD_EXAMPLE_001",
                        "blob_sha256": SHA,
                        "modifications": [{"date": "2025-07-29", "amount_usd": 4717968.13}],
                    },
                ),
            ],
        )
        self.assertEqual(len(chained.step_results), 2)
        self.assertIn("bundle_sha256", chained.replay_bundle)
        self.assertGreater(len(chained.merged_graph.edges()), 10)


if __name__ == "__main__":
    unittest.main()
