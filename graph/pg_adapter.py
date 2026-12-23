"""Private, read-only projection from an explicitly supplied cross-source database.

The standalone installation has no xs schema. It can project offline rows without
a database. Access to this adapter does not authorize publication or money totals.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from urllib.parse import quote

from evidence.models import RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView

WORKING_BILL_LOBBYING_SQL = """
SELECT
  lcb.bill_id,
  lcb.lda_client_native_id,
  lcb.client_name,
  lcb.filing_year,
  lcb.filing_period,
  lcb.filing_uuid,
  pl.fec_committee_id,
  pl.status AS verdict,
  pl.review_reason AS reason,
  pl.review_class AS evidence_class,
  pl.review_file_sha256,
  pl.reviewed_at,
  pl.review_evidence -> 'urls' ->> 0 AS evidence_url
FROM xs.lda_client_bill AS lcb
LEFT JOIN xs.pac_lda_client_link AS pl
  ON pl.lda_client_native_id = lcb.lda_client_native_id
 AND pl.status IN ('accepted', 'candidate', 'rejected')
WHERE lcb.bill_id = %s
ORDER BY lcb.filing_year DESC NULLS LAST, lcb.lda_client_native_id, lcb.filing_uuid, pl.fec_committee_id
LIMIT %s
"""

DIAGNOSTIC_VIEW_COUNTS_SQL = {
    "xs.lda_client_bill": "SELECT COUNT(*) FROM xs.lda_client_bill",
    "xs.pac_lda_client_link": "SELECT COUNT(*) FROM xs.pac_lda_client_link",
    "xs.graph_rel_bill_filing": "SELECT COUNT(*) FROM xs.graph_rel_bill_filing",
    "xs.graph_rel_bill_reference_official": "SELECT COUNT(*) FROM xs.graph_rel_bill_reference_official",
}

VERDICT_TO_STATE = {
    "accepted": RelationshipState.CONFIRMED,
    "verified": RelationshipState.CONFIRMED,
    "candidate": RelationshipState.POSSIBLE,
    "possible": RelationshipState.POSSIBLE,
    "rejected": RelationshipState.EXCLUDED,
    "excluded": RelationshipState.EXCLUDED,
}


def diagnose_pg_graph_views(conn: Any) -> dict[str, Any]:
    """Inspect working vs legacy PostgreSQL graph views fail-closed without mutating data."""
    counts: dict[str, int | None] = {}
    warnings: list[str] = []
    for view_name, sql in DIAGNOSTIC_VIEW_COUNTS_SQL.items():
        try:
            # A missing optional view otherwise aborts the caller's whole transaction.
            scope = conn.transaction() if hasattr(conn, "transaction") else nullcontext()
            with scope:
                row = conn.execute(sql).fetchone()
            if isinstance(row, dict):
                value = next(iter(row.values()), None)
            else:
                value = row[0] if row else None
            counts[view_name] = int(value) if value is not None else None
        except Exception:
            counts[view_name] = None
            warnings.append(f"{view_name}: unavailable")

    if counts.get("xs.graph_rel_bill_filing") == 0 or counts.get("xs.graph_rel_bill_reference_official") == 0:
        warnings.append(
            "One or more legacy views returned 0 rows."
        )
    path = ["xs.lda_client_bill", "xs.pac_lda_client_link"]
    available = all(counts.get(name) is not None for name in path)
    if not available:
        warnings.append("The optional cross-source database is unavailable. Use offline records.")
    return {
        "recommended_path": path if available else [],
        "view_counts": counts,
        "warnings": warnings,
    }


def project_bill_lobbying_pac_rows(
    bill_id: str,
    rows: list[dict[str, Any]],
    *,
    graph: KnowledgeGraph | None = None,
    include_possible: bool = True,
    include_excluded: bool = True,
) -> KnowledgeGraph:
    """Project rows from `xs.lda_client_bill JOIN xs.pac_lda_client_link` into a KnowledgeGraph.

    Works identically on live Postgres query results or offline test rows.
    Preserves Verified / Possible / Set aside states strictly on every edge!
    """
    kg = graph or KnowledgeGraph()
    bill_node = f"bill:{bill_id}"
    kg.add_node(
        GraphNode(
            node_id=bill_node,
            label=f"Bill {bill_id}",
            node_type="bill",
            view=GraphView.RECORD,
            source_url=f"https://www.congress.gov/search?q={bill_id}",
            metadata={"bill_id": bill_id},
        )
    )

    for r in rows:
        if r.get("bill_id", bill_id) != bill_id:
            raise ValueError("Filing references a different bill")
        if not str(r.get("lda_client_native_id") or "").strip():
            raise ValueError("Missing client identifier")
        cid = str(r["lda_client_native_id"])
        cname = str(r.get("client_name") or cid)
        year = str(r.get("filing_year") or "").strip() or None
        period = str(r.get("filing_period") or "").strip() or "period not reported"
        filing_uuid = str(r.get("filing_uuid") or "").strip()
        if not filing_uuid:
            raise ValueError("Missing filing identifier")
        filing_url = f"https://lda.gov/filings/public/filing/{quote(filing_uuid, safe='')}/print/"
        org_node = f"org:{cid}"
        kg.add_node(
            GraphNode(
                node_id=org_node,
                label=cname,
                node_type="organization",
                view=GraphView.RECORD,
                source_url=filing_url,
            )
        )
        kg.add_edge(
            GraphEdge(
                edge_id=f"lda:{cid}->{bill_id}:{filing_uuid}",
                source_id=org_node,
                target_id=bill_node,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"LDA filing {filing_uuid} named {bill_id} ({period})",
                connection_when=f"{year or 'Year not reported'} ({period})",
                source_record_url=filing_url,
                conclusion_scope="Documents only that the lobbying filing listed this bill; does not prove support or opposition.",
            )
        )

        pac_id = str(r.get("fec_committee_id") or "").strip()
        if pac_id:
            verdict_raw = str(r.get("verdict") or "candidate").strip().lower()
            state = VERDICT_TO_STATE.get(verdict_raw, RelationshipState.POSSIBLE)
            if state is RelationshipState.POSSIBLE and not include_possible:
                continue
            if state is RelationshipState.EXCLUDED and not include_excluded:
                continue
            # connected_org_text is the sponsor's name, not the committee's.
            pac_name = str(r.get("fec_committee_name") or "").strip()
            evidence = str(r.get("evidence_url") or "")
            if not evidence.startswith(("https://lda.gov/", "https://www.fec.gov/", "https://docquery.fec.gov/")):
                evidence = f"https://www.fec.gov/data/committee/{pac_id}/"
            loaded = r.get("reviewed_at")
            pac_node = f"pac:{pac_id}"
            kg.add_node(
                GraphNode(
                    node_id=pac_node,
                    label=f"{pac_name} ({pac_id})" if pac_name else pac_id,
                    node_type="pac",
                    view=GraphView.RECORD,
                    source_url=f"https://www.fec.gov/data/committee/{pac_id}/",
                )
            )
            reason = str(r.get("reason") or "Reviewed comparison")
            kg.add_edge(
                GraphEdge(
                    edge_id=f"pac-link:{cid}->{pac_id}:{state.value}",
                    source_id=org_node,
                    target_id=pac_node,
                    view=GraphView.RECORD,
                    state=state,
                    connection_what=f"[{state.public_label}] {reason} ({r.get('evidence_class') or 'unclassified'})",
                    connection_when=f"Review loaded {loaded}" if loaded else "Review load date unavailable",
                    source_record_url=evidence,
                    receipt_sha256=r.get("review_file_sha256"),
                    conclusion_scope=(
                        "Verified organization link only. This comparison does not establish a payment."
                        if state is RelationshipState.CONFIRMED
                        else (
                            "This comparison was set aside. No payment is attributed to it."
                            if state is RelationshipState.EXCLUDED
                            else "This possible link is excluded from verified dollar totals."
                        )
                    ),
                    polarity="supports" if state is RelationshipState.CONFIRMED else ("contradicts" if state is RelationshipState.EXCLUDED else "contextual"),
                )
            )
    return kg


def load_bill_graph_from_postgres(
    conn: Any,
    bill_id: str,
    *,
    limit: int = 200,
    include_possible: bool = True,
    include_excluded: bool = True,
) -> KnowledgeGraph:
    """Execute read-only parameterized query against working xs.lda_client_bill + xs.pac_lda_client_link."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("limit must be a positive number of rows")
    scope = conn.transaction() if hasattr(conn, "transaction") else nullcontext()
    try:
        with scope:
            records = conn.execute(WORKING_BILL_LOBBYING_SQL, (bill_id, limit)).fetchall()
    except Exception as exc:
        if getattr(exc, "sqlstate", None) in {"42P01", "3F000", "42703", "42501"}:
            raise RuntimeError("The optional cross-source graph tables are unavailable. Use offline records.") from exc
        raise
    cols = [
        "bill_id",
        "lda_client_native_id",
        "client_name",
        "filing_year",
        "filing_period",
        "filing_uuid",
        "fec_committee_id",
        "verdict",
        "reason",
        "evidence_class",
        "review_file_sha256",
        "reviewed_at",
        "evidence_url",
    ]
    rows = [r if isinstance(r, dict) else dict(zip(cols, r, strict=True)) for r in records]
    return project_bill_lobbying_pac_rows(
        bill_id,
        rows,
        include_possible=include_possible,
        include_excluded=include_excluded,
    )
