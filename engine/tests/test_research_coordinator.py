"""Tests for concurrent bounded coordinator, pause/redirect/retry/resume, critic, coverage log, and deep-loop."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE
from research.critic import CoverageLedger, IndependentCritic
from research.engine import AutonomousInvestigationEngine, ResearchSession
from research.failure_review import FailureReviewLedger


class ResearchCoordinatorTests(unittest.TestCase):
    def test_concurrent_dag_caching_coverage_ledger_and_independent_critic(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        engine = AutonomousInvestigationEngine(max_workers=4)
        self.assertFalse(engine.toolbox.shell_access_permitted)

        r1 = engine.investigate(inputs["question"], inputs=inputs, investigation_id="coord-1")
        self.assertEqual(r1.session_status, "completed")
        self.assertEqual(len(r1.plan), 8)
        # The flagship sample exercises the analysis, not a record search.
        self.assertEqual(r1.critic_review["verdict"], "challenges_found")
        self.assertEqual(r1.coverage_ledger["total_checks"], 0)
        self.assertGreaterEqual(r1.coverage_ledger["total_entries"], 1)
        self.assertNotIn("searched_matched", r1.coverage_ledger["by_outcome"])
        self.assertIn("supplied inputs", r1.editorial_brief)

        # Second run with same question reuses cached task outputs (duplicate-work detection)
        r2 = engine.investigate(inputs["question"], inputs=inputs, investigation_id="coord-2")
        self.assertGreaterEqual(r2.duplicate_tasks_reused, 4)

        # Never replay cached sample analysis in a catalog-only run.
        r3 = engine.investigate(inputs["question"])
        self.assertEqual(r3.duplicate_tasks_reused, 0)
        self.assertEqual(engine.investigate("Any OSHA inspections?").duplicate_tasks_reused, 0)

    def test_catalog_and_paused_runs_are_neither_hits_nor_negative_searches(self):
        engine = AutonomousInvestigationEngine()
        for steps in (0, 16):
            report = engine.investigate("Which OSHA inspections found hazards?", max_steps=steps)
            entries = report.coverage_ledger["entries"]
            osha = next(e for e in entries if e["source_id"] == "osha_inspections")
            self.assertEqual(osha["outcome"], "skipped")
            self.assertIsNone(osha["record_count"])
            self.assertEqual(report.coverage_ledger["total_checks"], 0)
            self.assertNotIn("checked_with_no_result", report.coverage_ledger["by_outcome"])
            self.assertIn("No source records were searched", report.editorial_brief)
            self.assertEqual(report.critic_review["verdict"], "challenges_found")
            self.assertTrue(report.critic_review["missing_checks"])

    def test_ledger_rejects_samples_missing_provenance_and_contradictory_counts(self):
        ledger = CoverageLedger()
        for mode, sample, count in (
            (None, None, 1),
            ("offline_fixture", False, 1),
            ("live_verified", True, 1),
            ("live_verified", False, 0),
            ("live_verified", False, None),
        ):
            with self.assertRaises(ValueError):
                ledger.record(source_id="osha_inspections", query_scope="test", outcome="searched_matched",
                              fetch_mode=mode, is_fictional_sample=sample, record_count=count)
        self.assertEqual(ledger.summary()["total_checks"], 0)

    def test_real_query_outcomes_are_separate_and_a_no_hit_cannot_clear_a_finding(self):
        inputs = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        findings = AutonomousInvestigationEngine().runner.run("bill_lobbying_pac", inputs).findings
        ledger = CoverageLedger()
        critic = IndependentCritic()
        params = dict(source_id="osha_inspections", query_scope="test", fetch_mode="live_verified",
                      is_fictional_sample=False)
        ledger.record(**params, outcome="checked_with_no_result", record_count=0)
        self.assertEqual(critic.review(question="test", findings=findings, coverage=ledger).verdict, "challenges_found")
        ledger.record(**params, outcome="searched_matched", record_count=2)
        self.assertEqual(ledger.summary()["total_checks"], 2)
        self.assertEqual(ledger.summary()["by_outcome"], {"checked_with_no_result": 1, "searched_matched": 1})
        self.assertEqual(critic.review(question="test", findings=[], coverage=ledger).verdict, "challenges_found")

    def test_pause_redirect_retry_and_checkpoint_resume(self):
        engine = AutonomousInvestigationEngine()
        q = "Which federal contractors had OSHA workplace safety violations?"
        with tempfile.TemporaryDirectory() as td:
            ckpt_dir = Path(td) / "sessions"
            tasks = engine.decompose_tasks(q, "contractor_compliance")
            sess = ResearchSession(investigation_id="sess-1", question=q, tasks=tasks, checkpoint_dir=ckpt_dir)
            sess.pause()

            # Paused session halts cleanly without running tasks
            r_paused = engine.investigate(q, session=sess)
            self.assertEqual(r_paused.session_status, "paused")
            self.assertTrue(all(t.status == "pending" for t in r_paused.plan))

            # Reload from disk checkpoint, redirect, and resume!
            reloaded = ResearchSession.load_checkpoint(ckpt_dir / "sess-1.session.json")
            reloaded.redirect("Focus on Pennsylvania manufacturing facilities first")
            r_resumed = engine.investigate(q, session=reloaded)
            self.assertEqual(r_resumed.session_status, "completed")
            self.assertIn("Focus on Pennsylvania manufacturing facilities first", r_resumed.redirect_history)

            # Retry a specific task cleanly
            reloaded.mark_retry("t8-edit")
            self.assertEqual(next(t for t in reloaded.tasks if t.task_id == "t8-edit").status, "pending")

    def test_deep_loop_opt_in_failure_review_turns_repeated_gaps_into_proposals(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = FailureReviewLedger(store_path=Path(td) / "failures.json", opt_in=True)
            ledger.record_failure(failure_key="missing-src-usaspending", category="missing_source", topic_label="USAspending", source_id="usaspending")
            ledger.record_failure(failure_key="missing-src-usaspending", category="missing_source", topic_label="USAspending", source_id="usaspending")
            props = ledger.generate_improvement_proposals(min_occurrences=2)
            self.assertEqual(len(props), 1)
            self.assertTrue(props[0]["requires_human_approval"])
            self.assertIn("source_integration_proposal", props[0])
            self.assertIn("def test_regression_", props[0]["regression_test_stub"])

            # Opt-out records nothing
            off = FailureReviewLedger(opt_in=False)
            self.assertIsNone(off.record_failure(failure_key="x", category="missing_source", topic_label="x"))


if __name__ == "__main__":
    unittest.main()
