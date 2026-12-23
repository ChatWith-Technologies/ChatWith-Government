"""Graph Analytics, Multi-Path Evidence Search, Centrality, Communities, NL Query, and Demo Masking.

Combines clean-room implementations of:
  - Community detection and evidence-weighted graph analytics
  - Mobile-friendly evidence paths (ranking evidence-supported paths & exposing weakest step)
  - Deterministic entity-name redaction for screenshots/recordings
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from typing import Any

from evidence.models import RelationshipState
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphView

STATE_STRENGTH = {
    RelationshipState.CONFIRMED: 3,
    RelationshipState.POSSIBLE: 2,
    RelationshipState.EXCLUDED: 0,
}


def _edge_strength(edge: GraphEdge) -> tuple[int, str]:
    if edge.state is RelationshipState.EXCLUDED:
        return 0, "Set aside (excluded)"
    if edge.disputed:
        return 1, "Disputed"
    if edge.state is RelationshipState.POSSIBLE:
        return 2, "Possible"
    return 3, "Verified"


def expand_neighborhood(
    graph: KnowledgeGraph,
    start_node_id: str,
    *,
    depth: int = 2,
    view: GraphView = GraphView.RECORD,
    include_possible: bool = True,
    include_excluded: bool = True,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Expand arbitrary-depth neighborhood around a node with explicit edge filters."""
    allowed_states = {RelationshipState.CONFIRMED}
    if include_possible:
        allowed_states.add(RelationshipState.POSSIBLE)
    if include_excluded:
        allowed_states.add(RelationshipState.EXCLUDED)

    all_edges = graph.edges(view=view, states=allowed_states, as_of_date=as_of_date)
    adj: dict[str, list[GraphEdge]] = defaultdict(list)
    for e in all_edges:
        adj[e.source_id].append(e)
        adj[e.target_id].append(e)

    visited = {start_node_id: 0}
    queue: deque[str] = deque([start_node_id])
    collected_edges: dict[str, GraphEdge] = {}

    while queue:
        curr = queue.popleft()
        d = visited[curr]
        if d >= depth:
            continue
        for e in adj.get(curr, []):
            collected_edges[e.edge_id] = e
            nxt = e.target_id if e.source_id == curr else e.source_id
            if nxt not in visited:
                visited[nxt] = d + 1
                queue.append(nxt)

    nodes_out = []
    for nid, hop in sorted(visited.items(), key=lambda x: (x[1], x[0])):
        n = graph.get_node(nid)
        if n is not None:
            d_node = n.to_dict()
            d_node["hop_distance"] = hop
            nodes_out.append(d_node)

    return {
        "start_node_id": start_node_id,
        "depth": depth,
        "node_count": len(nodes_out),
        "edge_count": len(collected_edges),
        "nodes": nodes_out,
        "edges": [e.to_dict() for e in sorted(collected_edges.values(), key=lambda x: x.edge_id)],
    }


def find_evidence_paths(
    graph: KnowledgeGraph,
    start_node_id: str,
    end_node_id: str,
    *,
    view: GraphView = GraphView.RECORD,
    max_depth: int = 5,
    max_paths: int = 5,
    include_possible: bool = True,
    as_of_date: str | None = None,
) -> list[dict[str, Any]]:
    """Find shortest and alternative paths ranked by weakest-link evidence strength first, then length.

    Excluded (Set aside) edges are NEVER traversed as positive connecting steps.
    """
    allowed = {RelationshipState.CONFIRMED}
    if include_possible:
        allowed.add(RelationshipState.POSSIBLE)
    all_edges = graph.edges(view=view, states=allowed, as_of_date=as_of_date)

    adj: dict[str, list[tuple[str, str, GraphEdge]]] = defaultdict(list)
    for e in all_edges:
        adj[e.source_id].append((e.target_id, "forward", e))
        adj[e.target_id].append((e.source_id, "reverse", e))

    found: list[list[tuple[str, str, str, GraphEdge]]] = []

    def dfs(curr: str, visited: set[str], steps: list[tuple[str, str, str, GraphEdge]]) -> None:
        if len(found) >= max_paths * 4:
            return
        if curr == end_node_id and steps:
            found.append(list(steps))
            return
        if len(steps) >= max_depth:
            return
        for nxt, direction, edge in adj.get(curr, []):
            if nxt in visited:
                continue
            visited.add(nxt)
            steps.append((curr, nxt, direction, edge))
            dfs(nxt, visited, steps)
            steps.pop()
            visited.remove(nxt)

    if graph.get_node(start_node_id) and graph.get_node(end_node_id):
        dfs(start_node_id, {start_node_id}, [])

    ranked: list[dict[str, Any]] = []
    for path in found:
        weakest_score = 99
        weakest_step: dict[str, Any] | None = None
        step_dicts: list[dict[str, Any]] = []
        for frm, to, direction, edge in path:
            score, label = _edge_strength(edge)
            frm_node = graph.get_node(frm)
            to_node = graph.get_node(to)
            step_info = {
                "edge_id": edge.edge_id,
                "from_id": frm,
                "from_label": frm_node.label if frm_node else frm,
                "to_id": to,
                "to_label": to_node.label if to_node else to,
                "direction": direction,
                "state": edge.state.value,
                "public_label": label,
                "connection_what": edge.connection_what,
                "connection_when": edge.connection_when,
                "source_record_url": edge.source_record_url,
                "conclusion_scope": edge.conclusion_scope,
            }
            step_dicts.append(step_info)
            if score < weakest_score:
                weakest_score = score
                weakest_step = step_info

        ranked.append(
            {
                "hop_count": len(step_dicts),
                "weakest_strength_rank": weakest_score,
                "weakest_link_label": weakest_step["public_label"] if weakest_step else "Unknown",
                "weakest_step": weakest_step,
                "steps": step_dicts,
            }
        )

    # Prefer evidence-supported paths (highest weakest_strength_rank) over shorter weak paths!
    ranked.sort(key=lambda p: (-p["weakest_strength_rank"], p["hop_count"]))
    return ranked[:max_paths]


def compute_centrality_and_communities(
    graph: KnowledgeGraph,
    *,
    view: GraphView = GraphView.RECORD,
    include_possible: bool = True,
) -> dict[str, Any]:
    """Compute degree centrality, Brandes betweenness centrality, and community clusters."""
    allowed = {RelationshipState.CONFIRMED}
    if include_possible:
        allowed.add(RelationshipState.POSSIBLE)
    nodes = graph.nodes(view=view)
    edges = graph.edges(view=view, states=allowed)
    node_ids = [n.node_id for n in nodes]
    adj: dict[str, set[str]] = {nid: set() for nid in node_ids}
    for e in edges:
        if e.source_id in adj and e.target_id in adj:
            adj[e.source_id].add(e.target_id)
            adj[e.target_id].add(e.source_id)

    n_count = len(node_ids)
    degree = {nid: len(adj[nid]) for nid in node_ids}

    # Exact Brandes betweenness centrality on unweighted undirected graph
    betweenness: dict[str, float] = {nid: 0.0 for nid in node_ids}
    for s in node_ids:
        stack: list[str] = []
        pred: dict[str, list[str]] = {w: [] for w in node_ids}
        sigma: dict[str, int] = {w: 0 for w in node_ids}
        sigma[s] = 1
        dist: dict[str, int] = {w: -1 for w in node_ids}
        dist[s] = 0
        q: deque[str] = deque([s])
        while q:
            v = q.popleft()
            stack.append(v)
            for w in sorted(adj[v]):
                if dist[w] < 0:
                    q.append(w)
                    dist[w] = dist[v] + 1
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta: dict[str, float] = {w: 0.0 for w in node_ids}
        while stack:
            w = stack.pop()
            for v in pred[w]:
                if sigma[w]:
                    delta[v] += (sigma[v] / sigma[w]) * (1.0 + delta[w])
            if w != s:
                betweenness[w] += delta[w]
    norm = max(1.0, (n_count - 1) * (n_count - 2))
    betweenness_norm = {k: round(v / norm, 4) for k, v in betweenness.items()}

    # Deterministic connected-component + label-propagation community detection
    labels = {nid: nid for nid in node_ids}
    for _ in range(10):
        changed = False
        for nid in node_ids:
            if not adj[nid]:
                continue
            counts: dict[str, int] = defaultdict(int)
            for nb in adj[nid]:
                counts[labels[nb]] += 1
            best_label = min(counts.keys(), key=lambda lbl: (-counts[lbl], lbl))
            if labels[nid] != best_label:
                labels[nid] = best_label
                changed = True
        if not changed:
            break

    groups: dict[str, list[str]] = defaultdict(list)
    for nid, lbl in labels.items():
        groups[lbl].append(nid)

    communities: list[dict[str, Any]] = []
    for idx, (_, members) in enumerate(sorted(groups.items(), key=lambda x: (-len(x[1]), x[0])), start=1):
        mset = set(members)
        internal_edges = sum(1 for e in edges if e.source_id in mset and e.target_id in mset)
        max_possible = (len(members) * (len(members) - 1)) / 2
        cohesion = round(min(1.0, internal_edges / max_possible), 3) if max_possible > 0 else 0.0
        communities.append(
            {
                "community_id": f"comm-{idx}",
                "size": len(members),
                "cohesion": cohesion,
                "members": [
                    {"node_id": m, "label": graph.get_node(m).label if graph.get_node(m) else m}
                    for m in sorted(members)
                ],
            }
        )

    top_central = sorted(
        [
            {
                "node_id": nid,
                "label": graph.get_node(nid).label if graph.get_node(nid) else nid,
                "node_type": graph.get_node(nid).node_type if graph.get_node(nid) else "unknown",
                "degree": degree[nid],
                "betweenness": betweenness_norm[nid],
            }
            for nid in node_ids
        ],
        key=lambda x: (-x["betweenness"], -x["degree"], x["node_id"]),
    )

    return {
        "view": view.value,
        "node_count": n_count,
        "edge_count": len(edges),
        "top_central_nodes": top_central[:15],
        "communities": communities,
    }


def compare_entities(
    graph: KnowledgeGraph,
    node_a_id: str,
    node_b_id: str,
    *,
    view: GraphView = GraphView.RECORD,
) -> dict[str, Any]:
    """Side-by-side network comparison of two entities."""
    edges = graph.edges(view=view)
    nb_a: set[str] = set()
    nb_b: set[str] = set()
    for e in edges:
        if e.source_id == node_a_id:
            nb_a.add(e.target_id)
        elif e.target_id == node_a_id:
            nb_a.add(e.source_id)
        if e.source_id == node_b_id:
            nb_b.add(e.target_id)
        elif e.target_id == node_b_id:
            nb_b.add(e.source_id)

    shared = sorted(nb_a & nb_b)
    only_a = sorted(nb_a - nb_b - {node_b_id})
    only_b = sorted(nb_b - nb_a - {node_a_id})
    paths = find_evidence_paths(graph, node_a_id, node_b_id, view=view, max_depth=4, max_paths=3)

    def _lbl(nid: str) -> dict[str, str]:
        n = graph.get_node(nid)
        return {"node_id": nid, "label": n.label if n else nid, "node_type": n.node_type if n else "unknown"}

    return {
        "entity_a": _lbl(node_a_id),
        "entity_b": _lbl(node_b_id),
        "shared_neighbors": [_lbl(x) for x in shared],
        "only_a_neighbors": [_lbl(x) for x in only_a],
        "only_b_neighbors": [_lbl(x) for x in only_b],
        "connecting_paths": paths,
    }


def query_graph_natural_language(graph: KnowledgeGraph, query: str) -> dict[str, Any]:
    """Natural-language graph exploration over nodes, paths, excluded decisions, and centrality."""
    q = query.strip()
    ql = q.lower()
    nodes = graph.nodes(view=GraphView.RECORD)

    # Match any mentioned nodes by label or ID substring
    matched_nodes = [
        n for n in nodes
        if any(tok in n.label.lower() or tok in n.node_id.lower() for tok in ql.replace("?", "").split() if len(tok) >= 4)
    ]

    if "excluded" in ql or "set aside" in ql or "disproved" in ql:
        excl = graph.edges(view=GraphView.RECORD, states={RelationshipState.EXCLUDED})
        return {
            "intent": "excluded_links",
            "query": q,
            "summary": f"Found {len(excl)} investigated and set-aside relationship(s).",
            "edges": [e.to_dict() for e in excl],
        }

    if "central" in ql or "communit" in ql or "cluster" in ql or "hub" in ql:
        analytics = compute_centrality_and_communities(graph, view=GraphView.RECORD)
        return {
            "intent": "network_analytics",
            "query": q,
            "summary": f"Computed centrality & {len(analytics['communities'])} community cluster(s).",
            "analytics": analytics,
        }

    if ("connect" in ql or "path" in ql or "between" in ql) and len(matched_nodes) >= 2:
        paths = find_evidence_paths(graph, matched_nodes[0].node_id, matched_nodes[-1].node_id, view=GraphView.RECORD)
        return {
            "intent": "path_search",
            "query": q,
            "from": matched_nodes[0].to_dict(),
            "to": matched_nodes[-1].to_dict(),
            "summary": f"Found {len(paths)} evidence-ranked path(s) between {matched_nodes[0].label} and {matched_nodes[-1].label}.",
            "paths": paths,
        }

    if matched_nodes:
        expanded = expand_neighborhood(graph, matched_nodes[0].node_id, depth=2, view=GraphView.RECORD)
        return {
            "intent": "neighborhood_expand",
            "query": q,
            "matched_nodes": [n.to_dict() for n in matched_nodes[:5]],
            "summary": f"Expanded 2-hop neighborhood around {matched_nodes[0].label} ({expanded['edge_count']} edges).",
            "neighborhood": expanded,
        }

    return {
        "intent": "overview",
        "query": q,
        "summary": f"No direct entity match for `{q}`; returning full record graph summary.",
        "graph": graph.to_dict(view=GraphView.RECORD),
    }


def mask_graph_for_demo(graph_dict: dict[str, Any]) -> dict[str, Any]:
    """Deterministically redact entity/person names across graph JSON for screenshots & recordings."""
    masked = json.loads(json.dumps(graph_dict))
    name_map: dict[str, str] = {}
    counters: dict[str, int] = defaultdict(int)

    redact_types = {"organization", "member", "pac", "lobbyist", "bank", "irs_990", "epa_echo", "osha_inspections"}
    for n in masked.get("nodes", []):
        ntype = str(n.get("node_type") or "")
        if ntype in redact_types:
            orig = str(n.get("label") or "")
            if orig not in name_map:
                counters[ntype] += 1
                prefix = {
                    "organization": "Organization",
                    "member": "Lawmaker",
                    "pac": "Committee",
                    "lobbyist": "Lobbyist",
                    "bank": "Bank",
                    "irs_990": "Nonprofit",
                    "epa_echo": "Facility",
                    "osha_inspections": "Workplace",
                }.get(ntype, "Entity")
                name_map[orig] = f"{prefix} {counters[ntype]} [Demo Masked]"
            n["label"] = name_map[orig]

    # Replace mapped names across node metadata and edge text so Demo Mode never leaks a name
    def _mask_val(val: Any) -> Any:
        if isinstance(val, str):
            out = val
            for orig, repl in name_map.items():
                if orig and orig in out:
                    out = out.replace(orig, repl)
            return out
        if isinstance(val, dict):
            return {k: _mask_val(v) for k, v in val.items()}
        if isinstance(val, list):
            return [_mask_val(v) for v in val]
        return val

    for n in masked.get("nodes", []):
        if "metadata" in n:
            n["metadata"] = _mask_val(n["metadata"])
    for e in masked.get("edges", []):
        for field_name in ("connection_what", "conclusion_scope", "dispute_note"):
            if e.get(field_name):
                e[field_name] = _mask_val(e[field_name])
    if "analytics" in masked:
        masked["analytics"] = _mask_val(masked["analytics"])
    masked["demo_mode_masked"] = True
    return masked
