"""Knowledge graph builder with real coverage dates (zero hardcoded 2012/2026 fallbacks) and deterministic hashing."""

from __future__ import annotations

import json
import re
from typing import Any

from engine.runtime.runner import sha256_bytes
from evidence.models import (
    ALLOWED_DATA_ORIGINS,
    DataOrigin,
    FICTIONAL_WARNING,
    RelationshipState,
    is_synthetic_placeholder_sha256,
)
from graph.models import GraphEdge, GraphNode, GraphView
from sources.library import SourceLibrary

YEAR_RANGE_RE = re.compile(r"\b(19\d{2}|20\d{2})\s*-\s*(present|19\d{2}|20\d{2})\b", re.IGNORECASE)


def _extract_coverage_bounds(available_years: str) -> tuple[str | None, str | None]:
    """Parse real documented start/end years if stated; otherwise return (None, None) — NEVER fabricate dates."""
    m = YEAR_RANGE_RE.search(str(available_years or ""))
    if not m:
        return None, None
    start_yr = m.group(1)
    end_raw = m.group(2).lower()
    valid_from = f"{start_yr}-01-01"
    valid_to = None if end_raw == "present" else f"{end_raw}-12-31"
    return valid_from, valid_to


class KnowledgeGraph:
    """Multi-view temporal knowledge graph with stable edge IDs and deterministic membership hash."""

    def __init__(
        self,
        *,
        data_origin: str = DataOrigin.OFFICIAL_RECORD.value,
        fictional_warning: str | None = None,
    ) -> None:
        self._nodes: dict[str, GraphNode] = {}
        self._edges: dict[str, GraphEdge] = {}
        self.data_origin: str = data_origin if data_origin in ALLOWED_DATA_ORIGINS else DataOrigin.OFFICIAL_RECORD.value
        self.fictional_warning: str | None = (
            fictional_warning
            if fictional_warning is not None
            else (FICTIONAL_WARNING if self.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value else None)
        )

    def set_data_origin(self, data_origin: str, *, fictional_warning: str | None = None) -> None:
        """Record explicit data_origin on this graph and attach mandatory warning for fictional examples."""
        if data_origin in ALLOWED_DATA_ORIGINS:
            self.data_origin = data_origin
        if self.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value:
            self.fictional_warning = fictional_warning or FICTIONAL_WARNING
        else:
            self.fictional_warning = fictional_warning

    def _effective_origin(self) -> tuple[str, str | None]:
        if self.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value:
            return DataOrigin.FICTIONAL_EXAMPLE.value, self.fictional_warning or FICTIONAL_WARNING
        if any(is_synthetic_placeholder_sha256(e.receipt_sha256) for e in self._edges.values()):
            return DataOrigin.FICTIONAL_EXAMPLE.value, self.fictional_warning or FICTIONAL_WARNING
        for n in self._nodes.values():
            if n.data_origin == DataOrigin.FICTIONAL_EXAMPLE.value or (
                isinstance(n.metadata, dict)
                and (
                    n.metadata.get("data_origin") == DataOrigin.FICTIONAL_EXAMPLE.value
                    or n.metadata.get("demonstration_only") is True
                )
            ):
                return DataOrigin.FICTIONAL_EXAMPLE.value, self.fictional_warning or FICTIONAL_WARNING
        return self.data_origin, self.fictional_warning

    def add_node(self, node: GraphNode) -> None:
        self._nodes[node.node_id] = node

    def add_edge(self, edge: GraphEdge) -> None:
        errs = edge.validate()
        if errs:
            raise ValueError("; ".join(errs))
        if edge.source_id not in self._nodes:
            raise ValueError(f"edge `{edge.edge_id}` references missing source node `{edge.source_id}`")
        if edge.target_id not in self._nodes:
            raise ValueError(f"edge `{edge.edge_id}` references missing target node `{edge.target_id}`")
        self._edges[edge.edge_id] = edge

    def get_node(self, node_id: str) -> GraphNode | None:
        return self._nodes.get(node_id)

    def get_edge(self, edge_id: str) -> GraphEdge | None:
        return self._edges.get(edge_id)

    def challenge_edge(self, edge_id: str, *, reason: str) -> GraphEdge:
        """Mark an edge as disputed while preserving its original state and audit trail."""
        edge = self._edges.get(edge_id)
        if edge is None:
            raise KeyError(f"Unknown edge_id: {edge_id}")
        edge.disputed = True
        edge.dispute_note = reason.strip()
        return edge

    def nodes(self, *, view: GraphView | None = None) -> list[GraphNode]:
        items = list(self._nodes.values())
        if view is not None:
            items = [n for n in items if n.view is view]
        return sorted(items, key=lambda n: n.node_id)

    def edges(
        self,
        *,
        view: GraphView | None = None,
        states: set[RelationshipState] | None = None,
        as_of_date: str | None = None,
        include_disputed: bool = True,
    ) -> list[GraphEdge]:
        items = list(self._edges.values())
        if view is not None:
            items = [e for e in items if e.view is view]
        if states is not None:
            items = [e for e in items if e.state in states]
        if not include_disputed:
            items = [e for e in items if not e.disputed]
        if as_of_date:
            items = [e for e in items if e.is_active_on(as_of_date)]
        return sorted(items, key=lambda e: e.edge_id)

    def timeline_years(self) -> list[int]:
        years: set[int] = set()
        for e in self._edges.values():
            if e.view is GraphView.SOURCE:
                continue
            for d in (e.valid_from, e.valid_to):
                if d and len(d) >= 4 and d[:4].isdigit():
                    years.add(int(d[:4]))
        return sorted(years)

    def membership_hash(self) -> str:
        """Deterministic SHA-256 membership hash (inspired by cwingest/graph.py)."""
        canonical = json.dumps(
            {
                "nodes": [n.to_dict() for n in self.nodes()],
                "edges": [e.to_dict() for e in self.edges()],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        return sha256_bytes(canonical)

    def add_source_library_view(self, library: SourceLibrary) -> None:
        """Populate View 1 (Source relationships): distinguishes possible source joins from documented relationships.

        Uses documented source coverage bounds or None (never fabricates hardcoded date ranges).
        """
        entries = library.all()
        for entry in entries:
            v_from, v_to = _extract_coverage_bounds(entry.available_years)
            self.add_node(
                GraphNode(
                    node_id=f"src:{entry.source_id}",
                    label=entry.name,
                    node_type="source",
                    view=GraphView.SOURCE,
                    valid_from=v_from,
                    valid_to=v_to,
                    source_url=entry.official_url,
                    metadata={
                        "source_id": entry.source_id,
                        "agency": entry.agency,
                        "status": entry.status,
                        "jurisdiction": entry.jurisdiction,
                        "authority_tier": entry.authority_tier,
                        "refresh_cadence": entry.refresh_cadence,
                        "available_years": entry.available_years,
                        "join_keys": list(entry.join_keys),
                        "safe_joins": list(entry.safe_joins),
                        "prohibited_joins": list(entry.prohibited_joins),
                        "known_limitations": list(entry.known_limitations),
                    },
                )
            )

        seen_pairs: set[tuple[str, str]] = set()
        for entry in entries:
            a_from, a_to = _extract_coverage_bounds(entry.available_years)
            for other, shared_keys in library.connected_sources(entry.source_id):
                pair = tuple(sorted((entry.source_id, other.source_id)))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                b_from, b_to = _extract_coverage_bounds(other.available_years)
                overlap_from = max(a_from, b_from) if (a_from and b_from) else (a_from or b_from)
                overlap_to = min(a_to, b_to) if (a_to and b_to) else (a_to or b_to)
                keys_desc = ", ".join(shared_keys) if shared_keys else "documented cross-reference"
                # A shared column between two datasets is ALWAYS a possible source join, never an entity relationship!
                self.add_edge(
                    GraphEdge(
                        edge_id=f"src-join:{pair[0]}--{pair[1]}",
                        source_id=f"src:{pair[0]}",
                        target_id=f"src:{pair[1]}",
                        view=GraphView.SOURCE,
                        state=RelationshipState.POSSIBLE,
                        edge_kind="possible_source_join",
                        connection_what=f"Possible source join via key(s): {keys_desc}",
                        connection_when=f"{entry.available_years} / {other.available_years}",
                        source_record_url=entry.official_url,
                        conclusion_scope=(
                            "Indicates these two datasets share potential join keys for searching; "
                            "a separate primary record must establish any actual relationship between entities."
                        ),
                        valid_from=overlap_from,
                        valid_to=overlap_to,
                        polarity="contextual",
                    )
                )

    def to_network_graph_payload(self, *, view: GraphView = GraphView.RECORD) -> dict[str, Any]:
        """Export payload compatible with ChatWithCongress NetworkGraph / KnowledgeGraph3D WITH stable edge IDs."""
        origin, warning = self._effective_origin()
        return {
            "data_origin": origin,
            "fictional_warning": warning,
            "nodes": [
                {
                    "id": n.node_id,
                    "label": n.label,
                    "type": n.node_type,
                    "metadata": dict(n.metadata),
                }
                for n in self.nodes(view=view)
            ],
            "links": [
                {
                    "id": e.edge_id,  # Stable relationship ID for unambiguous multi-edge selection
                    "source": e.source_id,
                    "target": e.target_id,
                    "type": e.edge_kind,
                    "state": e.state.value,
                    "public_label": "Disputed" if e.disputed else e.state.public_label,
                    "label": e.connection_what,
                    "metadata": {
                        "connection_when": e.connection_when,
                        "source_record_url": e.source_record_url,
                        "conclusion_scope": e.conclusion_scope,
                        "receipt_sha256": e.receipt_sha256,
                        "disputed": e.disputed,
                    },
                }
                for e in self.edges(view=view)
            ],
        }

    def to_dict(
        self,
        *,
        view: GraphView | None = None,
        states: set[RelationshipState] | None = None,
        as_of_date: str | None = None,
    ) -> dict[str, Any]:
        filtered_edges = self.edges(view=view, states=states, as_of_date=as_of_date)
        filtered_nodes = self.nodes(view=view) if view is not None else self.nodes()
        origin, warning = self._effective_origin()
        return {
            "schema": "chatwith.knowledge-graph.v2",
            "membership_hash": self.membership_hash(),
            "data_origin": origin,
            "fictional_warning": warning,
            "views": [v.value for v in GraphView],
            "timeline_years": self.timeline_years(),
            "counts": {
                "nodes": len(filtered_nodes),
                "edges": len(filtered_edges),
                "confirmed_edges": sum(1 for e in filtered_edges if e.state is RelationshipState.CONFIRMED and not e.disputed),
                "possible_edges": sum(1 for e in filtered_edges if e.state is RelationshipState.POSSIBLE and not e.disputed),
                "disputed_edges": sum(1 for e in filtered_edges if e.disputed),
                "excluded_edges": sum(1 for e in filtered_edges if e.state is RelationshipState.EXCLUDED),
            },
            "nodes": [n.to_dict() for n in filtered_nodes],
            "edges": [e.to_dict() for e in filtered_edges],
        }
