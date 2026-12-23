"""
kg_forensic_detectors.py

Deterministic Knowledge Graph container and forensic lead detectors.

Zero external dependencies — Python 3.11+ stdlib only.
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_CORPORATE_SUFFIXES_RE = re.compile(
    r"\b("
    r"LLC|L\.L\.C\.|"
    r"Inc|Inc\.|Incorporated|"
    r"Corp|Corp\.|Corporation|"
    r"Ltd|Ltd\.|Limited|"
    r"LP|L\.P\.|"
    r"LLP|L\.L\.P\.|"
    r"PC|P\.C\.|"
    r"PA|P\.A\.|"
    r"Co|Co\."
    r")\b",
    re.IGNORECASE,
)

_PUNCTUATION_RE = re.compile(r"[^\w\s]", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def canonical_entity_key(text: str) -> str:
    """Strip corporate suffixes, punctuation; collapse whitespace; uppercase."""
    if not text:
        return ""
    result = _CORPORATE_SUFFIXES_RE.sub("", text)
    result = _PUNCTUATION_RE.sub(" ", result)
    result = _WHITESPACE_RE.sub(" ", result).strip()
    return result.upper()


_COMMERCIAL_AGENT_BLOCKLIST: frozenset[str] = frozenset(
    canonical_entity_key(name)
    for name in (
        "CT Corporation",
        "CT Corporation System",
        "C T Corporation",
        "C T Corporation System",
        "Corporation Service Company",
        "CSC",
        "CSC Lawyers Incorporating Service",
        "Registered Agents Inc",
        "Northwest Registered Agent",
        "LegalZoom",
        "Incfile",
        "Incorp Services",
        "Cogency Global",
        "Capitol Services",
        "Corporate Creations",
        "National Registered Agents",
        "United States Corporation Agents",
        "Harvard Business Services",
        "Parasec",
        "Wolters Kluwer",
        "BizFilings",
        "ZenBusiness",
        "Tailor Brands",
        "Vcorp",
        "Paracorp",
        "Resident Agents Inc",
        "Rocket Lawyer",
        "Swyft Filings",
    )
)


def is_commercial_registered_agent(name: str, attrs: dict | None = None) -> bool:
    """Return True if the given name or attributes indicate a commercial registered agent."""
    if attrs:
        if attrs.get("is_commercial_agent") is True or attrs.get("isCommercialAgent") is True:
            return True
    key = canonical_entity_key(name)
    if key in _COMMERCIAL_AGENT_BLOCKLIST:
        return True
    return any(key.startswith(prefix + " ") for prefix in _COMMERCIAL_AGENT_BLOCKLIST if len(prefix) >= 3)


def _prov_urls(provenance: list[dict[str, Any]] | None) -> list[str]:
    if not provenance:
        return []
    out: list[str] = []
    for p in provenance:
        if not isinstance(p, dict):
            continue
        url = p.get("source_url") or p.get("url")
        if isinstance(url, str) and url.strip():
            out.append(url.strip())
    return out


def _get_attr(attrs: dict | None, snake: str, camel: str | None = None, default: Any = None) -> Any:
    """Retrieve an attribute supporting both snake_case and camelCase keys."""
    if attrs is None:
        return default
    val = attrs.get(snake)
    if val is not None:
        return val
    if camel:
        val = attrs.get(camel)
        if val is not None:
            return val
    return default


def _parse_date(value: Any) -> date | None:
    """Parse a date from various formats; returns None if unparseable."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        try:
            return date.fromtimestamp(value / 1000 if value > 1e12 else value)
        except (OSError, ValueError, OverflowError):
            return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d-%m-%Y", "%Y%m%d"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            return None
    return None


def _deduplicate_urls(urls: list[str | None]) -> list[str]:
    """Deduplicate and filter out None/empty URLs preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            result.append(u)
    return result


# ---------------------------------------------------------------------------
# Data classes for nodes and edges
# ---------------------------------------------------------------------------


@dataclass
class KGNode:
    id: str
    node_type: str
    label: str
    canonical_key: str
    attributes: dict[str, Any] = field(default_factory=dict)
    provenance: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class KGEdge:
    id: str
    edge_type: str
    from_id: str
    to_id: str
    attributes: dict[str, Any] = field(default_factory=dict)
    provenance: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# InvestigationKnowledgeGraph
# ---------------------------------------------------------------------------


class InvestigationKnowledgeGraph:
    """
    Deterministic in-memory knowledge graph container.

    Stores nodes and edges with full provenance tracking.
    All queries are deterministic (sorted by id).
    """

    def __init__(self) -> None:
        self._nodes: dict[str, KGNode] = {}
        self._edges: dict[str, KGEdge] = {}

    # -- Mutation -----------------------------------------------------------

    def add_node(
        self,
        *,
        id: str,
        node_type: str,
        label: str,
        canonical_key: str | None = None,
        attributes: dict[str, Any] | None = None,
        provenance: list[dict[str, Any]] | None = None,
    ) -> KGNode:
        """Add or update a node. Returns the stored node."""
        ck = canonical_key if canonical_key is not None else canonical_entity_key(label)
        node = KGNode(
            id=id,
            node_type=node_type,
            label=label,
            canonical_key=ck,
            attributes=attributes or {},
            provenance=provenance or [],
        )
        self._nodes[id] = node
        return node

    def add_edge(
        self,
        *,
        id: str,
        edge_type: str,
        from_id: str,
        to_id: str,
        attributes: dict[str, Any] | None = None,
        provenance: list[dict[str, Any]] | None = None,
    ) -> KGEdge:
        """Add or update an edge. Returns the stored edge."""
        edge = KGEdge(
            id=id,
            edge_type=edge_type,
            from_id=from_id,
            to_id=to_id,
            attributes=attributes or {},
            provenance=provenance or [],
        )
        self._edges[id] = edge
        return edge

    def merge_batch(self, batch: dict[str, Any]) -> None:
        """
        Merge a batch dictionary that may contain 'nodes' and/or 'edges' lists.
        Each item must have at minimum an 'id' field.
        """
        def _norm_prov(raw: Any) -> list[dict[str, Any]]:
            if isinstance(raw, list):
                return [p for p in raw if isinstance(p, dict)]
            if isinstance(raw, dict):
                return [raw]
            return []

        for n in batch.get("nodes", []):
            raw_type = n.get("node_type", n.get("nodeType", n.get("type", "UNKNOWN")))
            self.add_node(
                id=n["id"],
                node_type=str(raw_type).upper(),
                label=n.get("label", n.get("name", "")) or "",
                canonical_key=n.get("canonical_key", n.get("canonicalKey")),
                attributes=n.get("attributes", n.get("properties", {})) or {},
                provenance=_norm_prov(n.get("provenance")),
            )
        for e in batch.get("edges", []):
            raw_etype = e.get("edge_type", e.get("edgeType", e.get("type", "UNKNOWN")))
            self.add_edge(
                id=e["id"],
                edge_type=str(raw_etype).upper(),
                from_id=e.get("from_id", e.get("fromId", e.get("source", ""))),
                to_id=e.get("to_id", e.get("toId", e.get("target", ""))),
                attributes=e.get("attributes", e.get("properties", {})) or {},
                provenance=_norm_prov(e.get("provenance")),
            )

    # -- Queries ------------------------------------------------------------

    def get_all_nodes(self) -> list[KGNode]:
        """Return all nodes sorted by id."""
        return sorted(self._nodes.values(), key=lambda n: n.id)

    def get_all_edges(self) -> list[KGEdge]:
        """Return all edges sorted by id."""
        return sorted(self._edges.values(), key=lambda e: e.id)

    def get_incident_edges(self, node_id: str) -> list[KGEdge]:
        """Return all edges incident to the given node, sorted by id."""
        return sorted(
            (e for e in self._edges.values() if e.from_id == node_id or e.to_id == node_id),
            key=lambda e: e.id,
        )

    def get_neighborhood(
        self,
        seed_id: str,
        max_hops: int = 1,
        max_nodes: int = 250,
    ) -> dict[str, Any]:
        """
        Deterministic BFS neighborhood exploration.

        Returns dict with keys: seed_id, max_hops, max_nodes, truncated, nodes, edges.
        Depth is clamped to 1..3.
        """
        depth = max(1, min(max_hops, 3))
        visited_nodes: set[str] = set()
        visited_edges: set[str] = set()
        frontier: deque[tuple[str, int]] = deque()
        frontier.append((seed_id, 0))
        visited_nodes.add(seed_id)
        truncated = False

        while frontier:
            current_id, current_depth = frontier.popleft()
            if current_depth >= depth:
                continue
            incident = self.get_incident_edges(current_id)
            for edge in incident:
                if edge.id in visited_edges:
                    continue
                neighbor_id = edge.to_id if edge.from_id == current_id else edge.from_id
                if neighbor_id in visited_nodes:
                    continue
                if len(visited_nodes) >= max_nodes:
                    truncated = True
                    break
                visited_nodes.add(neighbor_id)
                visited_edges.add(edge.id)
                frontier.append((neighbor_id, current_depth + 1))
            if truncated:
                break

        nodes_out = [self._nodes[nid] for nid in sorted(visited_nodes) if nid in self._nodes]
        edges_out = [self._edges[eid] for eid in sorted(visited_edges) if eid in self._edges]

        return {
            "seed_id": seed_id,
            "max_hops": depth,
            "max_nodes": max_nodes,
            "truncated": truncated,
            "nodes": nodes_out,
            "edges": edges_out,
        }

    def stats(self) -> dict[str, Any]:
        """Return deterministic counts of nodes and edges by type."""
        node_types: dict[str, int] = defaultdict(int)
        for n in self._nodes.values():
            node_types[n.node_type] += 1
        edge_types: dict[str, int] = defaultdict(int)
        for e in self._edges.values():
            edge_types[e.edge_type] += 1
        return {
            "node_count": len(self._nodes),
            "edge_count": len(self._edges),
            "node_types": dict(sorted(node_types.items())),
            "edge_types": dict(sorted(edge_types.items())),
        }

    # =====================================================================
    # DETECTOR 1: find_officer_overlaps
    # =====================================================================

    def find_officer_overlaps(self) -> list[dict[str, Any]]:
        """
        Detect persons linked via OFFICER_OF (where is_officer/is_director_or_trustee
        is not explicitly False on both) or non-commercial REGISTERED_AGENT_FOR to >= 2
        distinct ORGANIZATION/BUSINESS_REGISTRATION nodes.
        """
        person_org_map: dict[str, set[str]] = defaultdict(set)
        person_evidence: dict[str, list[str]] = defaultdict(list)

        for edge in self._edges.values():
            if edge.edge_type == "OFFICER_OF":
                # Check if the officer flags are both explicitly False
                is_officer = _get_attr(edge.attributes, "is_officer", "isOfficer")
                is_director = _get_attr(edge.attributes, "is_director_or_trustee", "isDirectorOrTrustee")
                if is_officer is False and is_director is False:
                    continue
                # Person is from_id, org is to_id (or vice versa)
                from_node = self._nodes.get(edge.from_id)
                to_node = self._nodes.get(edge.to_id)
                if from_node and from_node.node_type == "PERSON":
                    org_node = to_node
                    person_node = from_node
                elif to_node and to_node.node_type == "PERSON":
                    org_node = from_node
                    person_node = to_node
                else:
                    continue
                if org_node and org_node.node_type in ("ORGANIZATION", "BUSINESS_REGISTRATION"):
                    person_org_map[person_node.id].add(org_node.id)
                    person_evidence[person_node.id].extend(_prov_urls(edge.provenance))

            elif edge.edge_type == "REGISTERED_AGENT_FOR":
                from_node = self._nodes.get(edge.from_id)
                to_node = self._nodes.get(edge.to_id)
                # The agent could be either side
                agent_node = None
                reg_node = None
                if from_node and from_node.node_type == "PERSON":
                    agent_node = from_node
                    reg_node = to_node
                elif to_node and to_node.node_type == "PERSON":
                    agent_node = to_node
                    reg_node = from_node
                else:
                    continue
                if not agent_node or not reg_node:
                    continue
                if reg_node.node_type not in ("ORGANIZATION", "BUSINESS_REGISTRATION"):
                    continue
                # Exclude commercial registered agents
                if is_commercial_registered_agent(agent_node.label, agent_node.attributes):
                    continue
                person_org_map[agent_node.id].add(reg_node.id)
                person_evidence[agent_node.id].extend(_prov_urls(edge.provenance))

        results: list[dict[str, Any]] = []
        for person_id, org_ids in person_org_map.items():
            if len(org_ids) < 2:
                continue
            person_node = self._nodes.get(person_id)
            if not person_node:
                continue
            entity_count = len(org_ids)
            evidence_urls = _deduplicate_urls(person_evidence.get(person_id, []))
            summary = (
                f"Public records show {person_node.label} is listed as an officer or "
                f"registered agent for {entity_count} distinct organizations."
            )
            results.append({
                "observation_only": True,
                "detector": "find_officer_overlaps",
                "person_id": person_id,
                "person_label": person_node.label,
                "entity_count": entity_count,
                "organization_ids": sorted(org_ids),
                "summary": summary,
                "evidence_urls": evidence_urls,
            })

        results.sort(key=lambda r: (-r["entity_count"], r["person_id"]))
        return results

    # =====================================================================
    # DETECTOR 2: find_formation_lag_leads
    # =====================================================================

    def find_formation_lag_leads(self, max_days: int = 120) -> list[dict[str, Any]]:
        """
        Join payment/award edges to organizations with confirmed business registrations,
        using earliest known formation date. Flags entities paid before formation or
        within max_days of formation.
        """
        # Build map of organization -> confirmed business registration with formation date
        org_formation_dates: dict[str, tuple[str, date, list[str]]] = {}  # org_id -> (reg_id, earliest_date, urls)

        # Also accept confirmed formation dates directly on ORGANIZATION nodes
        for node in self._nodes.values():
            if node.node_type != "ORGANIZATION":
                continue
            identity_status = _get_attr(node.attributes, "identity_status", "identityStatus")
            if identity_status in ("candidate", "whole_word", "candidate_name"):
                continue
            formation_date = self._extract_earliest_formation_date(node.attributes)
            if formation_date is None:
                continue
            prov_urls = _prov_urls(node.provenance)
            existing = org_formation_dates.get(node.id)
            if existing is None or formation_date < existing[1]:
                org_formation_dates[node.id] = (node.id, formation_date, prov_urls)
            elif existing and prov_urls:
                org_formation_dates[node.id] = (existing[0], existing[1], existing[2] + prov_urls)

        for edge in self._edges.values():
            if edge.edge_type not in ("REGISTERED_AGENT_FOR", "REGISTERED_AS"):
                continue
            # Look for edges connecting org to business_registration
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)

            # Find the business registration node
            reg_node = None
            org_node = None
            if from_node and from_node.node_type == "BUSINESS_REGISTRATION":
                reg_node = from_node
                org_node = to_node
            elif to_node and to_node.node_type == "BUSINESS_REGISTRATION":
                reg_node = to_node
                org_node = from_node
            else:
                continue

            if not reg_node or not org_node:
                continue
            if org_node.node_type not in ("ORGANIZATION", "BUSINESS_REGISTRATION"):
                continue

            # Exclude unconfirmed identities
            identity_status = _get_attr(reg_node.attributes, "identity_status", "identityStatus")
            if identity_status in ("candidate", "whole_word", "candidate_name"):
                continue

            # Get earliest formation date from registration attributes
            formation_date = self._extract_earliest_formation_date(reg_node.attributes)
            if formation_date is None:
                continue

            prov_urls = _prov_urls(edge.provenance) or _prov_urls(reg_node.provenance)

            existing = org_formation_dates.get(org_node.id)
            if existing is None or formation_date < existing[1]:
                org_formation_dates[org_node.id] = (reg_node.id, formation_date, prov_urls)
            elif existing and prov_urls:
                # Accumulate URLs for existing entry
                org_formation_dates[org_node.id] = (existing[0], existing[1], existing[2] + prov_urls)

        # Now find payment edges
        results: list[dict[str, Any]] = []
        for edge in self._edges.values():
            if edge.edge_type not in ("PAID_BY_PCARD", "AWARDED_CONTRACT"):
                continue

            # Get actual first_payment_date or payment_date (NOT award_date/start_date)
            payment_date_raw = (
                _get_attr(edge.attributes, "first_payment_date", "firstPaymentDate")
                or _get_attr(edge.attributes, "payment_date", "paymentDate")
            )
            payment_date = _parse_date(payment_date_raw)
            if payment_date is None:
                continue

            # Find the organization node
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)
            org_node = None
            if from_node and from_node.node_type == "ORGANIZATION":
                org_node = from_node
            elif to_node and to_node.node_type == "ORGANIZATION":
                org_node = to_node
            else:
                continue

            if not org_node:
                continue

            formation_info = org_formation_dates.get(org_node.id)
            if formation_info is None:
                continue

            _, formation_date, formation_urls = formation_info
            days_diff = (payment_date - formation_date).days

            flag: str | None = None
            if days_diff < 0:
                flag = "paid_before_formation"
            elif 0 <= days_diff <= max_days:
                flag = "new_entity_quick_money"
            else:
                continue

            evidence_urls = _deduplicate_urls(formation_urls + _prov_urls(edge.provenance))

            summary = (
                f"Public records show {org_node.label} received its first payment "
                f"{abs(days_diff)} days {'before' if days_diff < 0 else 'after'} "
                f"its confirmed formation date ({formation_date.isoformat()}). "
                f"The payment date was {payment_date.isoformat()}."
            )

            results.append({
                "observation_only": True,
                "detector": "find_formation_lag_leads",
                "organization_id": org_node.id,
                "organization_label": org_node.label,
                "registration_id": formation_info[0],
                "formation_date": formation_date.isoformat(),
                "first_payment_date": payment_date.isoformat(),
                "days_from_formation_to_first_payment": days_diff,
                "flag": flag,
                "summary": summary,
                "evidence_urls": evidence_urls,
            })

        results.sort(key=lambda r: (r["days_from_formation_to_first_payment"], r["organization_id"]))
        return results

    @staticmethod
    def _extract_earliest_formation_date(attrs: dict[str, Any]) -> date | None:
        """Extract the earliest confirmed formation date from registration attributes."""
        date_keys_snake_camel = [
            ("formation_date", "formationDate"),
            ("effective_formation_date", "effectiveFormationDate"),
            ("sos_charter_date", "sosCharterDate"),
            ("filing_date", "filingDate"),
            ("file_date", "fileDate"),
        ]
        dates: list[date] = []
        for snake, camel in date_keys_snake_camel:
            raw = _get_attr(attrs, snake, camel)
            parsed = _parse_date(raw)
            if parsed is not None:
                dates.append(parsed)
        if not dates:
            return None
        return min(dates)

    # =====================================================================
    # DETECTOR 3: find_shared_non_commercial_agents
    # =====================================================================

    def find_shared_non_commercial_agents(self) -> list[dict[str, Any]]:
        """
        Find non-commercial registered agents shared by >= 2 distinct
        BUSINESS_REGISTRATION nodes.
        """
        agent_reg_map: dict[str, set[str]] = defaultdict(set)
        agent_evidence: dict[str, list[str]] = defaultdict(list)

        for edge in self._edges.values():
            if edge.edge_type not in ("REGISTERED_AGENT_FOR", "REGISTERED_AGENT_OF"):
                continue
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)

            agent_node = None
            reg_node = None
            if from_node and from_node.node_type in ("PERSON", "REGISTERED_AGENT"):
                agent_node = from_node
                reg_node = to_node
            elif to_node and to_node.node_type in ("PERSON", "REGISTERED_AGENT"):
                agent_node = to_node
                reg_node = from_node
            else:
                continue

            if not agent_node or not reg_node:
                continue
            if reg_node.node_type not in ("BUSINESS_REGISTRATION", "ORGANIZATION"):
                continue
            if is_commercial_registered_agent(agent_node.label, agent_node.attributes):
                continue

            agent_reg_map[agent_node.id].add(reg_node.id)
            agent_evidence[agent_node.id].extend(_prov_urls(edge.provenance))

        results: list[dict[str, Any]] = []
        for agent_id, reg_ids in agent_reg_map.items():
            if len(reg_ids) < 2:
                continue
            agent_node = self._nodes.get(agent_id)
            if not agent_node:
                continue
            registration_count = len(reg_ids)
            evidence_urls = _deduplicate_urls(agent_evidence.get(agent_id, []))
            summary = (
                f"Public records show {agent_node.label} serves as a non-commercial "
                f"registered agent for {registration_count} distinct business registrations."
            )
            results.append({
                "observation_only": True,
                "detector": "find_shared_non_commercial_agents",
                "agent_id": agent_id,
                "agent_label": agent_node.label,
                "registration_count": registration_count,
                "registration_ids": sorted(reg_ids),
                "summary": summary,
                "evidence_urls": evidence_urls,
            })

        results.sort(key=lambda r: (-r["registration_count"], r["agent_id"]))
        return results

    # =====================================================================
    # DETECTOR 4: find_schedule_l_self_dealing
    # =====================================================================

    def find_schedule_l_self_dealing(self, only_with_public_funding: bool = False) -> list[dict[str, Any]]:
        """
        Inspect SCHEDULE_L_TXN edges, annotate public funding status, extract relevant fields.
        """
        # Pre-compute which organizations have public funding
        org_has_public_funding: dict[str, list[str]] = defaultdict(list)
        for edge in self._edges.values():
            if edge.edge_type in ("PAID_BY_PCARD", "AWARDED_CONTRACT"):
                from_node = self._nodes.get(edge.from_id)
                to_node = self._nodes.get(edge.to_id)
                org_node = None
                if from_node and from_node.node_type == "ORGANIZATION":
                    org_node = from_node
                elif to_node and to_node.node_type == "ORGANIZATION":
                    org_node = to_node
                if org_node:
                    org_has_public_funding[org_node.id].append(edge.id)

        results: list[dict[str, Any]] = []
        for edge in self._edges.values():
            if edge.edge_type != "SCHEDULE_L_TXN":
                continue

            # Determine the reporting organization
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)
            org_node = None
            if from_node and from_node.node_type == "ORGANIZATION":
                org_node = from_node
            elif to_node and to_node.node_type == "ORGANIZATION":
                org_node = to_node

            has_public_funding = False
            public_funding_edge_ids: list[str] = []
            if org_node:
                pf_ids = org_has_public_funding.get(org_node.id, [])
                if pf_ids:
                    has_public_funding = True
                    public_funding_edge_ids = pf_ids

            if only_with_public_funding and not has_public_funding:
                continue

            schedule_l_part = (
                _get_attr(edge.attributes, "schedule_l_part", "scheduleLPart")
                or _get_attr(edge.attributes, "part")
            )
            relationship = _get_attr(edge.attributes, "relationship")
            amount_usd = _get_attr(edge.attributes, "amount_usd", "amountUsd")
            original_principal_usd = _get_attr(edge.attributes, "original_principal_usd", "originalPrincipalUsd")
            balance_due_usd = _get_attr(edge.attributes, "balance_due_usd", "balanceDueUsd")
            in_default = _get_attr(edge.attributes, "in_default", "inDefault")
            approved_by_board = _get_attr(edge.attributes, "approved_by_board", "approvedByBoard")
            description = (
                _get_attr(edge.attributes, "description")
                or _get_attr(edge.attributes, "loan_purpose", "loanPurpose")
                or _get_attr(edge.attributes, "purpose")
            )

            evidence_urls = _deduplicate_urls(_prov_urls(edge.provenance))
            effective_amount = (
                amount_usd
                if amount_usd is not None
                else (balance_due_usd if balance_due_usd is not None else original_principal_usd)
            )

            summary_parts = ["Public records show a Schedule L interested-party transaction"]
            if schedule_l_part:
                summary_parts.append(f"({schedule_l_part})")
            if relationship:
                summary_parts.append(f"involving a {relationship} relationship")
            if effective_amount is not None:
                summary_parts.append(f"with a reported amount of ${effective_amount:,.2f}")
            summary = " ".join(summary_parts) + "."

            results.append({
                "observation_only": True,
                "detector": "find_schedule_l_self_dealing",
                "schedule_l_edge_id": edge.id,
                "organization_id": org_node.id if org_node else None,
                "organization_label": org_node.label if org_node else None,
                "has_public_funding": has_public_funding,
                "schedule_l_part": schedule_l_part,
                "relationship": relationship,
                "amount_usd": effective_amount,
                "in_default": in_default,
                "approved_by_board": approved_by_board,
                "description": description,
                "public_funding_edge_ids": public_funding_edge_ids,
                "summary": summary,
                "evidence_urls": evidence_urls,
            })

        results.sort(
            key=lambda r: (
                not r["has_public_funding"],
                -(r["amount_usd"] if r["amount_usd"] is not None else -1),
                r["schedule_l_edge_id"],
            )
        )
        return results

    # =====================================================================
    # DETECTOR 5: find_pcard_legistar_waiver_overlaps
    # =====================================================================

    def find_pcard_legistar_waiver_overlaps(self) -> list[dict[str, Any]]:
        """
        Find ORGANIZATION nodes connected to BOTH PAID_BY_PCARD AND confirmed
        WAIVED_IN_MATTER edges. Ordinary CONTRACT_MATTER edges never trigger.
        """
        org_pcard_edges: dict[str, list[KGEdge]] = defaultdict(list)
        org_waiver_edges: dict[str, list[KGEdge]] = defaultdict(list)

        for edge in self._edges.values():
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)
            org_node = None
            if from_node and from_node.node_type == "ORGANIZATION":
                org_node = from_node
            elif to_node and to_node.node_type == "ORGANIZATION":
                org_node = to_node
            else:
                continue

            if not org_node:
                continue

            if edge.edge_type == "PAID_BY_PCARD":
                org_pcard_edges[org_node.id].append(edge)

            elif edge.edge_type == "WAIVED_IN_MATTER":
                # Must be a confirmed waiver
                has_waiver = _get_attr(
                    edge.attributes,
                    "has_sole_source_or_competitive_waiver",
                    "hasSoleSourceOrCompetitiveWaiver",
                )
                if has_waiver is not False:
                    org_waiver_edges[org_node.id].append(edge)

        results: list[dict[str, Any]] = []
        all_org_ids = set(org_pcard_edges.keys()) & set(org_waiver_edges.keys())

        for org_id in all_org_ids:
            org_node = self._nodes.get(org_id)
            if not org_node:
                continue

            pcard_edges = org_pcard_edges[org_id]
            waiver_edges = org_waiver_edges[org_id]

            evidence_urls: list[str] = []
            for e in pcard_edges + waiver_edges:
                evidence_urls.extend(_prov_urls(e.provenance))

            evidence_urls = _deduplicate_urls(evidence_urls)

            summary = (
                f"Public records show {org_node.label} has received P-Card payments "
                f"and is associated with {len(waiver_edges)} confirmed sole-source or "
                f"competitive waiver matter(s)."
            )

            results.append({
                "observation_only": True,
                "detector": "find_pcard_legistar_waiver_overlaps",
                "organization_id": org_id,
                "organization_label": org_node.label,
                "pcard_edge_count": len(pcard_edges),
                "waiver_matter_count": len(waiver_edges),
                "waiver_matters": [e.id for e in waiver_edges],
                "summary": summary,
                "evidence_urls": evidence_urls,
            })

        results.sort(key=lambda r: (-r["waiver_matter_count"], r["organization_id"]))
        return results

    # =====================================================================
    # DETECTOR 6: find_donor_award_overlaps
    # =====================================================================

    def find_donor_award_overlaps(self) -> list[dict[str, Any]]:
        """
        Find ORGANIZATION nodes connected to BOTH contribution links (CONTRIBUTES_TO,
        OFFICER_OF as listed_officer, EMPLOYED_BY as self_reported_employee) AND
        government awards/payments/waivers.
        """
        # Track contribution links per organization
        org_contribution_links: dict[str, list[dict[str, Any]]] = defaultdict(list)
        org_award_edges: dict[str, list[KGEdge]] = defaultdict(list)

        # Index person -> organization affiliations (officer vs self-reported employee)
        person_officer_orgs: dict[str, set[str]] = defaultdict(set)
        person_employee_orgs: dict[str, set[str]] = defaultdict(set)
        for edge in self._edges.values():
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)
            if edge.edge_type == "OFFICER_OF":
                is_officer = _get_attr(edge.attributes, "is_officer", "isOfficer")
                is_director = _get_attr(edge.attributes, "is_director_or_trustee", "isDirectorOrTrustee")
                if is_officer is False and is_director is False:
                    continue
                if from_node and from_node.node_type == "PERSON" and to_node and to_node.node_type == "ORGANIZATION":
                    person_officer_orgs[from_node.id].add(to_node.id)
                elif to_node and to_node.node_type == "PERSON" and from_node and from_node.node_type == "ORGANIZATION":
                    person_officer_orgs[to_node.id].add(from_node.id)
            elif edge.edge_type == "EMPLOYED_BY":
                if from_node and from_node.node_type == "PERSON" and to_node and to_node.node_type == "ORGANIZATION":
                    person_employee_orgs[from_node.id].add(to_node.id)
                elif to_node and to_node.node_type == "PERSON" and from_node and from_node.node_type == "ORGANIZATION":
                    person_employee_orgs[to_node.id].add(from_node.id)

        # First pass: identify contributions (CONTRIBUTES_TO / CONTRIBUTED_TO)
        for edge in self._edges.values():
            from_node = self._nodes.get(edge.from_id)
            to_node = self._nodes.get(edge.to_id)

            if edge.edge_type in ("CONTRIBUTES_TO", "CONTRIBUTED_TO"):
                if from_node and from_node.node_type == "ORGANIZATION":
                    org_contribution_links[from_node.id].append({
                        "edge_id": edge.id,
                        "donor_id": from_node.id,
                        "donor_label": from_node.label,
                        "attribution_type": "direct_organization",
                    })
                elif from_node and from_node.node_type == "PERSON":
                    for oid in sorted(person_officer_orgs.get(from_node.id, ())):
                        org_contribution_links[oid].append({
                            "edge_id": edge.id,
                            "donor_id": from_node.id,
                            "donor_label": from_node.label,
                            "attribution_type": "listed_officer",
                        })
                    for oid in sorted(person_employee_orgs.get(from_node.id, ())):
                        if oid not in person_officer_orgs.get(from_node.id, ()):
                            org_contribution_links[oid].append({
                                "edge_id": edge.id,
                                "donor_id": from_node.id,
                                "donor_label": from_node.label,
                                "attribution_type": "self_reported_employee",
                            })
                elif to_node and to_node.node_type == "ORGANIZATION":
                    donor_label = from_node.label if from_node else edge.from_id
                    org_contribution_links[to_node.id].append({
                        "edge_id": edge.id,
                        "donor_id": edge.from_id,
                        "donor_label": donor_label,
                        "attribution_type": "direct_organization",
                    })

        # Second pass: identify award/payment/waiver edges
        for edge in self._edges.values():
            if edge.edge_type in ("AWARDED_CONTRACT", "PAID_BY_PCARD"):
                from_node = self._nodes.get(edge.from_id)
                to_node = self._nodes.get(edge.to_id)
                org_node = None
                if from_node and from_node.node_type == "ORGANIZATION":
                    org_node = from_node
                elif to_node and to_node.node_type == "ORGANIZATION":
                    org_node = to_node
                if org_node:
                    org_award_edges[org_node.id].append(edge)

            elif edge.edge_type == "WAIVED_IN_MATTER":
                has_waiver = _get_attr(
                    edge.attributes,
                    "has_sole_source_or_competitive_waiver",
                    "hasSoleSourceOrCompetitiveWaiver",
                )
                if has_waiver is not False:
                    from_node = self._nodes.get(edge.from_id)
                    to_node = self._nodes.get(edge.to_id)
                    org_node = None
                    if from_node and from_node.node_type == "ORGANIZATION":
                        org_node = from_node
                    elif to_node and to_node.node_type == "ORGANIZATION":
                        org_node = to_node
                    if org_node:
                        org_award_edges[org_node.id].append(edge)

        # Find overlaps
        results: list[dict[str, Any]] = []
        candidate_org_ids = set(org_contribution_links.keys()) & set(org_award_edges.keys())

        for org_id in candidate_org_ids:
            org_node = self._nodes.get(org_id)
            if not org_node:
                continue

            contribution_links = org_contribution_links[org_id]
            award_edges = org_award_edges[org_id]

            # Count by attribution type
            direct_count = sum(1 for c in contribution_links if c["attribution_type"] == "direct_organization")
            officer_count = sum(1 for c in contribution_links if c["attribution_type"] == "listed_officer")
            employee_count = sum(1 for c in contribution_links if c["attribution_type"] == "self_reported_employee")

            evidence_urls: list[str] = []
            for e in award_edges:
                evidence_urls.extend(_prov_urls(e.provenance))
            for c in contribution_links:
                contrib_edge = self._edges.get(c["edge_id"])
                if contrib_edge:
                    evidence_urls.extend(_prov_urls(contrib_edge.provenance))

            evidence_urls = _deduplicate_urls(evidence_urls)

            total_links = len(contribution_links)
            summary = (
                f"Public records show {org_node.label} has {total_links} recorded contribution link(s) "
                f"({direct_count} direct, {officer_count} via listed officers, "
                f"{employee_count} via self-reported employees) and "
                f"{len(award_edges)} government award/payment/waiver association(s). "
                f"This overlap is recorded for observation only and does not establish impropriety."
            )

            results.append({
                "observation_only": True,
                "detector": "find_donor_award_overlaps",
                "organization_id": org_id,
                "organization_label": org_node.label,
                "contribution_link_count": total_links,
                "direct_contribution_count": direct_count,
                "listed_officer_contribution_count": officer_count,
                "self_reported_employee_contribution_count": employee_count,
                "award_edge_count": len(award_edges),
                "contribution_links": contribution_links,
                "summary": summary,
                "evidence_urls": evidence_urls,
            })

        results.sort(key=lambda r: (-r["contribution_link_count"], r["organization_id"]))
        return results

    # =====================================================================
    # Convenience: run_all_detectors
    # =====================================================================

    def run_all_detectors(
        self,
        formation_lag_max_days: int = 120,
        only_publicly_funded_schedule_l: bool = False,
    ) -> dict[str, Any]:
        """
        Run all 6 forensic detectors and return results with deterministic counts.
        """
        officer_overlaps = self.find_officer_overlaps()
        formation_lag_leads = self.find_formation_lag_leads(max_days=formation_lag_max_days)
        shared_agents = self.find_shared_non_commercial_agents()
        schedule_l_deals = self.find_schedule_l_self_dealing(only_with_public_funding=only_publicly_funded_schedule_l)
        pcard_waiver_overlaps = self.find_pcard_legistar_waiver_overlaps()
        donor_award_overlaps = self.find_donor_award_overlaps()

        return {
            "officer_overlaps": officer_overlaps,
            "formation_lag_leads": formation_lag_leads,
            "shared_non_commercial_agents": shared_agents,
            "schedule_l_self_dealing": schedule_l_deals,
            "pcard_legistar_waiver_overlaps": pcard_waiver_overlaps,
            "donor_award_overlaps": donor_award_overlaps,
            "counts": {
                "officer_overlaps": len(officer_overlaps),
                "formation_lag_leads": len(formation_lag_leads),
                "shared_non_commercial_agents": len(shared_agents),
                "schedule_l_self_dealing": len(schedule_l_deals),
                "pcard_legistar_waiver_overlaps": len(pcard_waiver_overlaps),
                "donor_award_overlaps": len(donor_award_overlaps),
                "total_leads": (
                    len(officer_overlaps)
                    + len(formation_lag_leads)
                    + len(shared_agents)
                    + len(schedule_l_deals)
                    + len(pcard_waiver_overlaps)
                    + len(donor_award_overlaps)
                ),
            },
        }

    def to_forensic_signals(
        self,
        formation_lag_max_days: int = 120,
        only_publicly_funded_schedule_l: bool = False,
    ) -> list[dict[str, Any]]:
        """Project all 6 detector outputs into flat standardized forensic signal rows."""
        out = self.run_all_detectors(
            formation_lag_max_days=formation_lag_max_days,
            only_publicly_funded_schedule_l=only_publicly_funded_schedule_l,
        )
        caveat = (
            "Structural overlap derived strictly from cited public records for documentary review; "
            "it does not establish wrongdoing, coordination, or legal impropriety."
        )
        signals: list[dict[str, Any]] = []

        for item in out["officer_overlaps"]:
            prov = [{"source_url": u} for u in item["evidence_urls"]] or [{"source_note": "graph_record"}]
            signals.append({
                "id": f"officer_overlap:{item['person_id']}",
                "detector": "officer_overlap",
                "severity": "review" if item["entity_count"] >= 3 else "info",
                "title": f"Shared officer or director: {item['person_label']} ({item['entity_count']} organizations)",
                "summary": item["summary"],
                "caveat": caveat,
                "entities": [item["person_id"], *item["organization_ids"]],
                "metrics": {"entity_count": item["entity_count"]},
                "provenance": prov,
            })

        for item in out["formation_lag_leads"]:
            prov = [{"source_url": u} for u in item["evidence_urls"]] or [{"source_note": "graph_record"}]
            sev = "elevated" if item["flag"] == "paid_before_formation" else "review"
            signals.append({
                "id": f"formation_lag:{item['organization_id']}:{item['first_payment_date']}",
                "detector": "formation_lag",
                "severity": sev,
                "title": f"Formation-to-payment interval: {item['organization_label']} ({item['days_from_formation_to_first_payment']}d)",
                "summary": item["summary"],
                "caveat": caveat,
                "entities": [item["organization_id"], item["registration_id"]],
                "metrics": {
                    "days_from_formation_to_first_payment": item["days_from_formation_to_first_payment"],
                    "flag": item["flag"],
                },
                "provenance": prov,
            })

        for item in out["shared_non_commercial_agents"]:
            prov = [{"source_url": u} for u in item["evidence_urls"]] or [{"source_note": "graph_record"}]
            signals.append({
                "id": f"shared_non_commercial_agent:{item['agent_id']}",
                "detector": "shared_non_commercial_agent",
                "severity": "review" if item["registration_count"] >= 3 else "info",
                "title": f"Shared non-commercial agent: {item['agent_label']} ({item['registration_count']} entities)",
                "summary": item["summary"],
                "caveat": caveat,
                "entities": [item["agent_id"], *item["registration_ids"]],
                "metrics": {"registration_count": item["registration_count"]},
                "provenance": prov,
            })

        for item in out["schedule_l_self_dealing"]:
            prov = [{"source_url": u} for u in item["evidence_urls"]] or [{"source_note": "graph_record"}]
            elevated = item.get("in_default") is True or item.get("approved_by_board") is False
            sev = "elevated" if elevated else ("review" if item["has_public_funding"] else "info")
            entities = [e for e in (item["organization_id"], item["schedule_l_edge_id"]) if e]
            signals.append({
                "id": f"schedule_l_interested_party:{item['schedule_l_edge_id']}",
                "detector": "schedule_l_interested_party",
                "severity": sev,
                "title": f"IRS Form 990 Schedule L disclosure: {item['organization_label'] or 'Organization'}",
                "summary": item["summary"],
                "caveat": caveat,
                "entities": entities,
                "metrics": {
                    "amount_usd": item["amount_usd"],
                    "has_public_funding": item["has_public_funding"],
                    "in_default": item.get("in_default"),
                    "approved_by_board": item.get("approved_by_board"),
                    "schedule_l_part": item["schedule_l_part"],
                },
                "provenance": prov,
            })

        for item in out["pcard_legistar_waiver_overlaps"]:
            prov = [{"source_url": u} for u in item["evidence_urls"]] or [{"source_note": "graph_record"}]
            signals.append({
                "id": f"pcard_legistar_waiver_overlap:{item['organization_id']}",
                "detector": "pcard_legistar_waiver_overlap",
                "severity": "review",
                "title": f"P-card and procurement waiver overlap: {item['organization_label']}",
                "summary": item["summary"],
                "caveat": caveat,
                "entities": [item["organization_id"], *item["waiver_matters"]],
                "metrics": {
                    "pcard_edge_count": item["pcard_edge_count"],
                    "waiver_matter_count": item["waiver_matter_count"],
                },
                "provenance": prov,
            })

        for item in out["donor_award_overlaps"]:
            prov = [{"source_url": u} for u in item["evidence_urls"]] or [{"source_note": "graph_record"}]
            signals.append({
                "id": f"donor_award_overlap:{item['organization_id']}",
                "detector": "donor_award_overlap",
                "severity": "review",
                "title": f"Contribution and public award overlap: {item['organization_label']}",
                "summary": item["summary"],
                "caveat": caveat,
                "entities": [item["organization_id"], *[c["donor_id"] for c in item["contribution_links"]]],
                "metrics": {
                    "contribution_link_count": item["contribution_link_count"],
                    "direct_contribution_count": item["direct_contribution_count"],
                    "listed_officer_contribution_count": item["listed_officer_contribution_count"],
                    "self_reported_employee_contribution_count": item["self_reported_employee_contribution_count"],
                    "award_edge_count": item["award_edge_count"],
                },
                "provenance": prov,
            })

        signals.sort(key=lambda s: s["id"])
        return signals
