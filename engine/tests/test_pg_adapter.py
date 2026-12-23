"""Exercise the SQL against a minimal cross-source schema without a live database."""

import sqlite3
import unittest
from contextlib import contextmanager

from evidence.models import RelationshipState
from graph.pg_adapter import (
    diagnose_pg_graph_views,
    load_bill_graph_from_postgres,
    project_bill_lobbying_pac_rows,
)


class ProjectionTests(unittest.TestCase):
    def test_join_returns_reviewed_links_once_and_preserves_unmatched_filings(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            ATTACH DATABASE ':memory:' AS xs;
            CREATE TABLE xs.lda_client_bill (
                lda_client_native_id text, bill_id text, filing_uuid text, filing_year integer,
                filing_period text, client_name text, references_in_filing integer
            );
            CREATE TABLE xs.pac_lda_client_link (
                fec_committee_id text, cm_cycle integer, connected_org_text text,
                lda_client_native_id text, lda_client_name text, norm_name text,
                pac_count integer, status text, review_class text, review_reason text,
                reviewed_at text, review_evidence text, review_file_sha256 text
            );
            INSERT INTO xs.lda_client_bill (lda_client_native_id,bill_id,filing_uuid,filing_year,filing_period,client_name,references_in_filing)
            VALUES ('1','119-hr-123','f1',2026,'Q1','Sample One',1),
                   ('1','119-hr-123','f2',2025,'Q4','Sample One',1),
                   ('2','119-hr-123','f3',NULL,NULL,'Sample Two',1),
                   ('1','119-hr-456','f4',2026,'Q3','Sample One',1);
            INSERT INTO xs.pac_lda_client_link(fec_committee_id,cm_cycle,connected_org_text,lda_client_native_id,lda_client_name,norm_name,pac_count,status,review_class,review_reason,reviewed_at,review_evidence,review_file_sha256)
            VALUES ('C00000001',2026,'Sponsor','1','Sample One','SAMPLE',3,'accepted','A_TEST','Paired','2026-01-02 00:00:00+00','{"urls":["https://lda.gov/example"]}','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'),
                   ('C00000002',2026,'Sponsor','1','Sample One','SAMPLE',3,'candidate','C_TEST','Name only',NULL,NULL,NULL),
                   ('C00000003',2026,'Sponsor','1','Sample One','SAMPLE',3,'rejected','R_TEST','Other group',NULL,NULL,NULL),
                   ('C00000004',2026,'Other','2','Sample Two','OTHER',1,'proposed',NULL,NULL,NULL,NULL,NULL);
        """)

        class LocalRead:
            def execute(self, sql, params):
                return db.execute(sql.replace("%s", "?"), params)

        graph = load_bill_graph_from_postgres(LocalRead(), "119-hr-123")
        edges = graph.edges()
        self.assertEqual(len(edges), 6)
        links = {e.target_id: e for e in edges if e.edge_id.startswith("pac-link:")}
        self.assertEqual(links["pac:C00000002"].state, RelationshipState.POSSIBLE)
        self.assertEqual(links["pac:C00000003"].state, RelationshipState.EXCLUDED)
        self.assertEqual(links["pac:C00000001"].state, RelationshipState.CONFIRMED)
        self.assertEqual(links["pac:C00000001"].source_record_url, "https://lda.gov/example")
        self.assertEqual(links["pac:C00000001"].receipt_sha256, "a" * 64)
        self.assertIn("Review loaded 2026-01-02", links["pac:C00000001"].connection_when)
        self.assertEqual(graph.get_node("pac:C00000001").label, "C00000001")
        self.assertIsNone(graph.get_node("pac:C00000004"))
        self.assertIsNotNone(graph.get_node("org:2"))
        self.assertIn("Year not reported", graph.get_edge("lda:2->119-hr-123:f3").connection_when)
        self.assertTrue(all(e.valid_from is None and e.valid_to is None for e in edges))
        filtered = load_bill_graph_from_postgres(
            LocalRead(), "119-hr-123", include_possible=False, include_excluded=False
        )
        self.assertEqual(len(filtered.edges()), 4)
        self.assertEqual(len(load_bill_graph_from_postgres(LocalRead(), "119-hr-123", limit=1).edges()), 2)
        with self.assertRaises(ValueError):
            load_bill_graph_from_postgres(LocalRead(), "119-hr-123", limit=0)

    def test_missing_or_mismatched_references_never_invent_a_filing(self):
        for row in (
            {"lda_client_native_id": "1"},
            {"bill_id": "119-hr-456", "lda_client_native_id": "1", "filing_uuid": "f4"},
            {"filing_uuid": "f4"},
        ):
            with self.assertRaises(ValueError):
                project_bill_lobbying_pac_rows("119-hr-123", [row])

    def test_missing_schema_diagnostics_are_isolated_and_do_not_claim_a_path(self):
        class Missing:
            scopes = 0

            @contextmanager
            def transaction(self):
                self.scopes += 1
                yield

            def execute(self, sql, params=None):
                error = ValueError("private database details")
                error.sqlstate = "42P01"
                raise error

        db = Missing()
        report = diagnose_pg_graph_views(db)
        self.assertEqual(db.scopes, 4)
        self.assertEqual(report["recommended_path"], [])
        self.assertTrue(all(v is None for v in report["view_counts"].values()))
        self.assertNotIn("private database details", str(report))
        with self.assertRaisesRegex(RuntimeError, "optional cross-source"):
            load_bill_graph_from_postgres(db, "119-hr-123")
        self.assertEqual(db.scopes, 5)
