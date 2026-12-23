"""Tests for unified Knowledge Graph fixes, analytics, multi-path, PG working-path adapter, and Demo Mode."""

from __future__ import annotations

import json
import unittest

from evidence.models import RelationshipState
from graph.analytics import (
    compare_entities,
    compute_centrality_and_communities,
    expand_neighborhood,
    find_evidence_paths,
    mask_graph_for_demo,
    query_graph_natural_language,
)
from graph.builder import KnowledgeGraph
from graph.models import GraphView
from graph.pg_adapter import diagnose_pg_graph_views, project_bill_lobbying_pac_rows
from investigations.runner import InvestigationRunner
from investigations.samples.build_flagship_preview import DEFAULT_SAMPLE
from sources.library import SourceLibrary


class GraphPlatformTests(unittest.TestCase):
    def test_source_view_has_no_hardcoded_2012_2026_dates_and_marks_possible_source_joins(self):
        kg = KnowledgeGraph()
        kg.add_source_library_view(SourceLibrary.load_default())
        src_edges = kg.edges(view=GraphView.SOURCE)
        self.assertGreater(len(src_edges), 20)
        # No source edge should have fabricated 2026-12-31 end date
        self.assertFalse(any(e.valid_to == "2026-12-31" for e in src_edges))
        # Every source library link is explicitly typed as a possible_source_join (never confirmed entity link)
        self.assertTrue(all(e.edge_kind == "possible_source_join" for e in src_edges))
        self.assertTrue(all(e.state is RelationshipState.POSSIBLE for e in src_edges))

    def test_multi_path_ranking_centrality_communities_compare_challenge_nl_and_demo_mask(self):
        sample = json.loads(DEFAULT_SAMPLE.read_text(encoding="utf-8"))
        res = InvestigationRunner().run("bill_lobbying_pac", sample, investigation_id="graph-test")
        kg = res.graph

        # 1. Stable edge_id exported in NetworkGraph/KnowledgeGraph3D payload
        payload = kg.to_network_graph_payload(view=GraphView.RECORD)
        self.assertTrue(all(link.get("id") for link in payload["links"]))
        self.assertEqual(len({link["id"] for link in payload["links"]}), len(payload["links"]))

        # 2. Evidence-ranked paths from organization to lawmaker (excludes Set aside edges!)
        paths = find_evidence_paths(kg, "org:org-aerospace-prime", "member:M000101", view=GraphView.RECORD)
        self.assertGreaterEqual(len(paths), 1)
        self.assertEqual(paths[0]["weakest_link_label"], "Verified")

        # 3. Challenge edge -> marks Disputed and degrades weakest_link_label
        kg.challenge_edge("org-pac:org-aerospace-prime->C00900001", reason="Checking amended Form 1")
        edge = kg.get_edge("org-pac:org-aerospace-prime->C00900001")
        self.assertTrue(edge.disputed)
        paths_after = find_evidence_paths(kg, "org:org-aerospace-prime", "member:M000101", view=GraphView.RECORD)
        self.assertTrue(any(p["weakest_link_label"] == "Disputed" for p in paths_after))

        # 4. Expand neighborhood, centrality & communities, compare entities, NL query
        exp = expand_neighborhood(kg, "bill:119-hr-1968", depth=2, view=GraphView.RECORD)
        self.assertGreaterEqual(exp["node_count"], 5)

        analytics = compute_centrality_and_communities(kg, view=GraphView.RECORD)
        self.assertGreaterEqual(len(analytics["top_central_nodes"]), 4)
        self.assertGreaterEqual(len(analytics["communities"]), 1)

        cmp = compare_entities(kg, "org:org-aerospace-prime", "org:org-northstar-consulting", view=GraphView.RECORD)
        self.assertTrue(any(n["node_id"] == "bill:119-hr-1968" for n in cmp["shared_neighbors"]))

        nl_excl = query_graph_natural_language(kg, "Show excluded links")
        self.assertEqual(nl_excl["intent"], "excluded_links")
        self.assertEqual(len(nl_excl["edges"]), 1)

        nl_cent = query_graph_natural_language(kg, "Most central organizations and communities")
        self.assertEqual(nl_cent["intent"], "network_analytics")

        # 5. Demo mode masks real org/person names cleanly
        masked = mask_graph_for_demo(kg.to_dict(view=GraphView.RECORD))
        self.assertTrue(masked["demo_mode_masked"])
        raw_str = json.dumps(masked)
        self.assertNotIn("Cascade Aerospace Systems Inc.", raw_str)
        self.assertNotIn("Jordan Rivera", raw_str)

    def test_pg_adapter_uses_working_xs_views_and_diagnoses_empty_legacy_views(self):
        class _FakeConn:
            def execute(self, sql):
                counts = {
                    "xs.lda_client_bill": 223226,
                    "xs.pac_lda_client_link": 3686,
                    "xs.graph_rel_bill_filing": 0,
                    "xs.graph_rel_bill_reference_official": 0,
                }
                for k, v in counts.items():
                    if k in sql:
                        return type("R", (), {"fetchone": lambda self, v=v: (v,)})()
                return type("R", (), {"fetchone": lambda self: (0,)})()

        diag = diagnose_pg_graph_views(_FakeConn())
        self.assertEqual(diag["view_counts"]["xs.lda_client_bill"], 223226)
        self.assertTrue(any("returned 0 rows" in w for w in diag["warnings"]))

        kg = project_bill_lobbying_pac_rows(
            "119-hr-1968",
            [
                {
                    "bill_id": "119-hr-1968",
                    "lda_client_native_id": "2877:103604",
                    "client_name": "Example Client A",
                    "filing_year": 2025,
                    "filing_period": "Q1",
                    "filing_uuid": "uuid-1",
                    "fec_committee_id": "C00000422",
                    "fec_committee_name": "Example PAC A",
                    "verdict": "accepted",
                    "reason": "LD-203 confirmed",
                    "evidence_class": "A_LD203_PACNAME",
                },
                {
                    "bill_id": "119-hr-1968",
                    "lda_client_native_id": "9999:111111",
                    "client_name": "Example Client B",
                    "filing_year": 2025,
                    "filing_period": "Q1",
                    "filing_uuid": "uuid-2",
                    "fec_committee_id": "C00248716",
                    "fec_committee_name": "Example PAC B",
                    "verdict": "candidate",
                    "reason": "Name only",
                    "evidence_class": "C_NAME_ONLY",
                },
            ],
        )
        pac_edges = [e for e in kg.edges() if e.edge_id.startswith("pac-link:")]
        self.assertEqual(len(pac_edges), 2)
        states = {e.target_id: e.state for e in pac_edges}
        self.assertEqual(states["pac:C00000422"], RelationshipState.CONFIRMED)
        self.assertEqual(states["pac:C00248716"], RelationshipState.POSSIBLE)


if __name__ == "__main__":
    unittest.main()
