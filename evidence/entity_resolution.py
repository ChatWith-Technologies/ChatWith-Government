"""Explainable, reversible fail-closed entity resolution (civicgraph-mcp + ChatWith).

Key capabilities:
  1. Never merges distinct legal entities on partial name overlap
     ("Northstar Consulting LLC" != "Northstar Technology Inc.").
  2. Reversible non-destructive node-map matching with explainable feature breakdown
     (authoritative ID match, normalized core name, corroborating state/employer/ZIP,
     and explicit penalties for conflicts).
  3. Three public bands: Verified (`confirmed`), Possible (`possible`), Set aside (`excluded`),
     preserving explicit exclusions with review history (never silently reversed).
  4. Precision / recall evaluation harness on an independent labeled benchmark.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from evidence.models import RelationshipState

LEGAL_SUFFIXES = frozenset(
    {
        "inc",
        "incorporated",
        "llc",
        "l.l.c",
        "llp",
        "lp",
        "corp",
        "corporation",
        "co",
        "company",
        "ltd",
        "limited",
        "pc",
        "pllc",
        "plc",
        "na",
        "n.a",
        "the",
    }
)

AUTHORITATIVE_ID_TYPES = frozenset(
    {
        "ein",
        "uei",
        "fec_committee_id",
        "fec_candidate_id",
        "bioguide_id",
        "epa_registry_id",
        "osha_activity_nr",
        "bill_id",
        "award_id",
        "cik",
        "fdic_cert",
    }
)

NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
SPACE_RE = re.compile(r"\s+")


def normalize_entity_name(name: str) -> str:
    cleaned = NON_ALNUM_RE.sub(" ", str(name or "").lower())
    return SPACE_RE.sub(" ", cleaned).strip()


def core_entity_tokens(name: str) -> tuple[str, ...]:
    tokens = [t for t in normalize_entity_name(name).split(" ") if t]
    while tokens and tokens[0] == "the":
        tokens.pop(0)
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return tuple(tokens)


@dataclass(frozen=True)
class EntityRecord:
    entity_id: str
    name: str
    entity_kind: str = "organization"
    identifiers: dict[str, str] = field(default_factory=dict)
    state: str | None = None
    zip_code: str | None = None
    employer: str | None = None
    source_url: str | None = None
    receipt_sha256: str | None = None


@dataclass(frozen=True)
class ExclusionRule:
    """Recorded disproved relationship between two entities; preserved as an explicit decision."""

    entity_a_id: str
    entity_b_id: str
    reason: str
    source_url: str
    reviewed_on: str
    entity_a_name: str | None = None
    entity_b_name: str | None = None

    def matches_pair(self, id_a: str, id_b: str) -> bool:
        return {self.entity_a_id, self.entity_b_id} == {id_a, id_b}


@dataclass(frozen=True)
class EntityMatch:
    entity_a_id: str
    entity_b_id: str
    matched: bool
    state: RelationshipState | None
    confidence: float
    basis: str
    reason: str
    matched_identifier: str | None = None
    feature_signals: dict[str, Any] = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)
    reversible: bool = True

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["state"] = self.state.value if self.state else None
        data["public_label"] = self.state.public_label if self.state else "Not linked"
        return data


class EntityResolver:
    """Deterministic, explainable, reversible matcher with persistent exclusion memory."""

    def __init__(self, exclusions: list[ExclusionRule] | None = None) -> None:
        self._exclusions: list[ExclusionRule] = list(exclusions or [])
        self._node_map: dict[str, str] = {}  # non-destructive alias -> canonical map
        self._decision_history: list[dict[str, Any]] = []

    def add_exclusion(self, rule: ExclusionRule) -> None:
        self._exclusions.append(rule)
        self._decision_history.append(
            {
                "action": "exclusion_added",
                "entity_a_id": rule.entity_a_id,
                "entity_b_id": rule.entity_b_id,
                "reviewed_on": rule.reviewed_on,
                "reason": rule.reason,
            }
        )

    def find_exclusion(self, id_a: str, id_b: str) -> ExclusionRule | None:
        for rule in self._exclusions:
            if rule.matches_pair(id_a, id_b):
                return rule
        return None

    def exclusions(self) -> list[ExclusionRule]:
        return list(self._exclusions)

    def link_reversible(self, alias_id: str, canonical_id: str, *, reason: str) -> None:
        """Non-destructive node map linking alias_id -> canonical_id."""
        self._node_map[alias_id] = canonical_id
        self._decision_history.append({"action": "linked", "alias_id": alias_id, "canonical_id": canonical_id, "reason": reason})

    def unlink_reversible(self, alias_id: str, *, reason: str) -> bool:
        """Reverse a prior link without erasing audit history."""
        prev = self._node_map.pop(alias_id, None)
        if prev is not None:
            self._decision_history.append({"action": "unlinked", "alias_id": alias_id, "previous_canonical": prev, "reason": reason})
            return True
        return False

    def canonical_id(self, entity_id: str) -> str:
        return self._node_map.get(entity_id, entity_id)

    def decision_history(self) -> list[dict[str, Any]]:
        return list(self._decision_history)

    def compare(self, a: EntityRecord, b: EntityRecord) -> EntityMatch:
        if a.entity_id == b.entity_id:
            return EntityMatch(
                entity_a_id=a.entity_id,
                entity_b_id=b.entity_id,
                matched=True,
                state=RelationshipState.CONFIRMED,
                confidence=1.0,
                basis="same_entity_id",
                reason="Identical canonical entity identifier.",
                feature_signals={"same_entity_id": True},
            )

        # 1. Previously investigated and excluded pairs ALWAYS stay excluded unless explicitly appealed with history.
        excl = self.find_exclusion(a.entity_id, b.entity_id)
        if excl is not None:
            return EntityMatch(
                entity_a_id=a.entity_id,
                entity_b_id=b.entity_id,
                matched=False,
                state=RelationshipState.EXCLUDED,
                confidence=0.0,
                basis="recorded_exclusion",
                reason=f"Investigated and set aside ({excl.reviewed_on}): {excl.reason}",
                feature_signals={"recorded_exclusion": True, "reviewed_on": excl.reviewed_on},
                conflicts=[excl.reason],
            )

        if a.entity_kind != b.entity_kind:
            return EntityMatch(
                entity_a_id=a.entity_id,
                entity_b_id=b.entity_id,
                matched=False,
                state=None,
                confidence=0.0,
                basis="kind_mismatch",
                reason=f"Different entity kinds ({a.entity_kind} vs {b.entity_kind}).",
                conflicts=[f"entity_kind:{a.entity_kind}!={b.entity_kind}"],
            )

        # 2. Authoritative identifier match -> CONFIRMED (fail closed on conflicting shared ID types).
        shared_auth_keys = (set(a.identifiers) & set(b.identifiers)) & AUTHORITATIVE_ID_TYPES
        for id_key in sorted(shared_auth_keys):
            val_a = str(a.identifiers[id_key] or "").strip().upper()
            val_b = str(b.identifiers[id_key] or "").strip().upper()
            if not val_a or not val_b:
                continue
            if val_a == val_b:
                return EntityMatch(
                    entity_a_id=a.entity_id,
                    entity_b_id=b.entity_id,
                    matched=True,
                    state=RelationshipState.CONFIRMED,
                    confidence=1.0,
                    basis="authoritative_id",
                    reason=f"Exact authoritative identifier match on {id_key}={val_a}.",
                    matched_identifier=f"{id_key}:{val_a}",
                    feature_signals={"authoritative_id": f"{id_key}:{val_a}"},
                )
            return EntityMatch(
                entity_a_id=a.entity_id,
                entity_b_id=b.entity_id,
                matched=False,
                state=RelationshipState.EXCLUDED,
                confidence=0.0,
                basis="conflicting_authoritative_id",
                reason=f"Conflicting authoritative {id_key} values ({val_a} vs {val_b}).",
                conflicts=[f"conflicting_{id_key}:{val_a}!={val_b}"],
            )

        # 3. Strict core-token comparison with civicgraph-mcp corroboration features & conflict penalties.
        tokens_a = core_entity_tokens(a.name)
        tokens_b = core_entity_tokens(b.name)
        if not tokens_a or not tokens_b:
            return EntityMatch(
                entity_a_id=a.entity_id,
                entity_b_id=b.entity_id,
                matched=False,
                state=None,
                confidence=0.0,
                basis="empty_name",
                reason="Cannot compare blank or legal-suffix-only entity name.",
            )

        if tokens_a == tokens_b:
            signals: dict[str, Any] = {"exact_core_name": " ".join(tokens_a)}
            conflicts: list[str] = []
            corroborations = 0

            if a.state and b.state:
                if a.state.strip().upper() == b.state.strip().upper():
                    signals["same_state"] = a.state.strip().upper()
                    corroborations += 1
                else:
                    conflicts.append(f"state_differs:{a.state.strip().upper()}!={b.state.strip().upper()}")

            if a.zip_code and b.zip_code:
                if a.zip_code.strip()[:5] == b.zip_code.strip()[:5]:
                    signals["same_zip5"] = a.zip_code.strip()[:5]
                    corroborations += 1
                else:
                    conflicts.append(f"zip_differs:{a.zip_code.strip()[:5]}!={b.zip_code.strip()[:5]}")

            if a.employer and b.employer:
                if core_entity_tokens(a.employer) == core_entity_tokens(b.employer):
                    signals["same_employer"] = a.employer
                    corroborations += 1
                else:
                    conflicts.append(f"employer_differs:{a.employer}!={b.employer}")

            # Name match alone NEVER auto-promotes to CONFIRMED without an authoritative ID.
            score = round(max(0.25, min(0.85, 0.60 + 0.10 * corroborations - 0.15 * len(conflicts))), 2)
            if conflicts:
                return EntityMatch(
                    entity_a_id=a.entity_id,
                    entity_b_id=b.entity_id,
                    matched=False,
                    state=RelationshipState.POSSIBLE,
                    confidence=score,
                    basis="name_match_with_conflicts",
                    reason=(
                        f"Normalized core name matches ({' '.join(tokens_a)}), but conflicting attributes "
                        f"exist ({', '.join(conflicts)}); remains Possible only."
                    ),
                    feature_signals=signals,
                    conflicts=conflicts,
                )
            return EntityMatch(
                entity_a_id=a.entity_id,
                entity_b_id=b.entity_id,
                matched=True,
                state=RelationshipState.POSSIBLE,
                confidence=score,
                basis="normalized_core_name",
                reason=(
                    f"Exact normalized core name match ({' '.join(tokens_a)}) with {corroborations} corroborating "
                    "signal(s) and no authoritative ID; remains Possible until independently verified."
                ),
                feature_signals=signals,
            )

        # 4. Distinct core tokens -> NEVER merge (e.g. "northstar consulting" != "northstar technology").
        shared = sorted(set(tokens_a) & set(tokens_b))
        only_a = sorted(set(tokens_a) - set(tokens_b))
        only_b = sorted(set(tokens_b) - set(tokens_a))
        return EntityMatch(
            entity_a_id=a.entity_id,
            entity_b_id=b.entity_id,
            matched=False,
            state=None,
            confidence=0.0,
            basis="distinct_core_tokens",
            reason=(
                f"Distinct legal entities kept separate (shared={shared}, "
                f"only_a={only_a}, only_b={only_b})."
            ),
            feature_signals={"shared_tokens": shared},
            conflicts=[f"differing_core_tokens:{only_a}_vs_{only_b}"],
        )

    def resolve_against_catalog(
        self,
        candidate: EntityRecord,
        catalog: list[EntityRecord],
    ) -> list[EntityMatch]:
        out: list[EntityMatch] = []
        for target in catalog:
            m = self.compare(candidate, target)
            if m.matched or m.state in (RelationshipState.POSSIBLE, RelationshipState.EXCLUDED):
                out.append(m)
        out.sort(key=lambda item: (item.state != RelationshipState.CONFIRMED, -item.confidence, item.entity_b_id))
        return out


def evaluate_entity_resolution(
    resolver: EntityResolver,
    labeled_pairs: list[tuple[EntityRecord, EntityRecord, str]],
) -> dict[str, Any]:
    """Compute confirmed precision, recall, abstention rate, and error breakdown on a labeled benchmark.

    Expected labels: 'confirmed' | 'possible' | 'not_linked'
    """
    tp = fp = fn = tn = abstained = 0
    errors: list[dict[str, Any]] = []
    for a, b, expected in labeled_pairs:
        res = resolver.compare(a, b)
        pred = res.state.value if res.state else "not_linked"
        if expected == "confirmed":
            if pred == "confirmed":
                tp += 1
            elif pred == "possible":
                abstained += 1
                fn += 1
            else:
                fn += 1
                errors.append({"a": a.name, "b": b.name, "expected": expected, "predicted": pred, "basis": res.basis})
        elif expected == "not_linked":
            if pred == "confirmed":
                fp += 1
                errors.append({"a": a.name, "b": b.name, "expected": expected, "predicted": pred, "basis": res.basis})
            elif pred == "possible":
                abstained += 1
            else:
                tn += 1
        elif expected == "possible":
            if pred == "possible":
                abstained += 1
            elif pred == "confirmed":
                fp += 1
                errors.append({"a": a.name, "b": b.name, "expected": expected, "predicted": pred, "basis": res.basis})

    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else None
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None
    return {
        "total_pairs": len(labeled_pairs),
        "confirmed_tp": tp,
        "confirmed_fp": fp,
        "confirmed_fn": fn,
        "true_negatives": tn,
        "abstained_to_possible": abstained,
        "confirmed_precision": precision,
        "confirmed_recall": recall,
        "errors": errors,
    }
