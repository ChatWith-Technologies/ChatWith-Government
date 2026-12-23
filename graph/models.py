"""Typed 3-view temporal knowledge graph models with stable edge IDs and documented-vs-join distinction.

Every edge MUST answer four questions:
  1. What connects these two things? (`connection_what`)
  2. When did the connection exist? (`connection_when`, `valid_from`, `valid_to` — NEVER fabricated!)
  3. Which original record establishes it? (`source_record_url`, `receipt_sha256`, `passage_id`)
  4. What can we conclude from it? (`conclusion_scope`)

Relationship states:
  - confirmed (Verified): Primary source establishes the relationship.
  - possible (Possible): Suggestive clue requiring independent verification.
  - excluded (Set aside): Research established the apparent link is disproved.
And `disputed: bool` flags an active challenge or review disagreement without erasing history.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from evidence.models import RelationshipState

HTTPS_URL_RE = re.compile(r"^https://\S+$")


class GraphView(str, Enum):
    SOURCE = "source"
    RECORD = "record"
    INVESTIGATION = "investigation"


@dataclass
class GraphNode:
    node_id: str
    label: str
    node_type: str
    view: GraphView
    valid_from: str | None = None
    valid_to: str | None = None
    source_url: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    data_origin: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "node_id": self.node_id,
            "id": self.node_id,
            "label": self.label,
            "node_type": self.node_type,
            "view": self.view.value,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "source_url": self.source_url,
            "metadata": dict(self.metadata),
        }
        if self.data_origin is not None:
            out["data_origin"] = self.data_origin
        return out


@dataclass
class GraphEdge:
    edge_id: str
    source_id: str
    target_id: str
    view: GraphView
    state: RelationshipState
    connection_what: str
    connection_when: str
    source_record_url: str
    conclusion_scope: str
    valid_from: str | None = None
    valid_to: str | None = None
    receipt_sha256: str | None = None
    polarity: str = "supports"  # supports | contradicts | unresolved | contextual
    edge_kind: str = "documented_relationship"  # documented_relationship | possible_source_join | private_document_link
    disputed: bool = False
    dispute_note: str | None = None
    passage_id: str | None = None
    role_label: str | None = None
    data_origin: str | None = None

    def validate(self) -> list[str]:
        errs: list[str] = []
        if not self.edge_id.strip():
            errs.append("edge missing stable edge_id")
        if not self.connection_what.strip():
            errs.append(f"edge `{self.edge_id}` missing answer #1 (connection_what)")
        if not self.connection_when.strip():
            errs.append(f"edge `{self.edge_id}` missing answer #2 (connection_when)")
        if not HTTPS_URL_RE.fullmatch(self.source_record_url.strip()):
            errs.append(f"edge `{self.edge_id}` missing valid https:// answer #3 (source_record_url)")
        if not self.conclusion_scope.strip():
            errs.append(f"edge `{self.edge_id}` missing answer #4 (conclusion_scope)")
        return errs

    def is_active_on(self, as_of_date: str | None) -> bool:
        """Temporal filter using ISO YYYY-MM-DD (or YYYY) comparison; preserves unknown dates cleanly."""
        if not as_of_date:
            return True
        target = as_of_date.strip()
        if not self.valid_from and not self.valid_to:
            # Unknown dates remain visible when filtering with a clear note rather than falsely dropped
            return True
        if len(target) == 4:
            year_start = f"{target}-01-01"
            year_end = f"{target}-12-31"
            if self.valid_from and self.valid_from > year_end:
                return False
            if self.valid_to and self.valid_to < year_start:
                return False
            return True
        if self.valid_from and self.valid_from > target:
            return False
        if self.valid_to and self.valid_to < target:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["id"] = self.edge_id
        data["view"] = self.view.value
        data["state"] = self.state.value
        data["public_label"] = "Disputed" if self.disputed else self.state.public_label
        return data
