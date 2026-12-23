"""Phase 1 Flagship Investigation Method: Who tried to shape this bill, who gave campaign money, and how did lawmakers vote?

Plain-language definitions surfaced directly in output:
  - A political action committee, or PAC, raises and spends money to influence elections.
  - A lobbyist talks to officials about laws or policy. The group they represent is the lobbying client.
  - A bill appearing on a lobbying report does not establish support or opposition.
  - A campaign donation does not explain a lawmaker's vote.

Hard correctness fixes enforced (with dedicated regression tests):
  1. An explicit ExclusionRule is NEVER silently overridden by an input flag (e.g. fec_statement_of_organization_confirmed).
     If a Form 1 record claims a link while an exclusion exists, the link remains `excluded` (Set aside),
     the disagreement and review history are preserved visibly, and zero dollars are attributed.
  2. Every text summary, graph edge, export, and downstream total reflects the actual state
     (Verified / Possible / Set aside). Only Verified links attribute dollar totals.
     No unsupported generalizations about where PAC money came from are emitted.
  3. Missing `valid_from` or `valid_to` are NEVER fabricated (never defaulted to 2024-01-01).
     Unknown dates stay None / "Date not reported"; open-ended active records and events outside
     a valid date window are checked and disclosed explicitly.
  4. All monetary arithmetic uses exact `decimal.Decimal` (zero float rounding). Unknown amounts
     stay None / "Not reported", never $0. Superseded/amended transaction IDs are never double-counted.
  5. Stale, contradictory, unreadable, or unavailable evidence stays visible beside usable records
     instead of hiding the rest of the investigation.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from evidence.entity_resolution import EntityRecord, EntityResolver, ExclusionRule
from evidence.models import (
    ClaimKind,
    ConfidenceTier,
    DataOrigin,
    EvidenceAvailability,
    EvidenceLevel,
    FICTIONAL_WARNING,
    Finding,
    PrimaryReceipt,
    RelationshipState,
    detect_fictional_inputs,
    format_money_decimal,
    parse_money_decimal,
    resolve_data_origin,
    weakest_confidence,
)
from graph.builder import KnowledgeGraph
from graph.models import GraphEdge, GraphNode, GraphView
from investigations.runner import InvestigationMethod


PLAIN_LANGUAGE_GLOSSARY = {
    "pac": "A political action committee (PAC) raises and spends money to influence elections.",
    "lobbying_client": "A lobbyist talks to officials about laws or policy. The group they represent is the lobbying client.",
    "bill_reference": "A bill appearing on a lobbying report establishes only that it was listed; it does not prove support or opposition.",
    "donation_and_vote": "A campaign donation does not explain or establish why a lawmaker cast a vote.",
}


def _opt_date(val: Any) -> str | None:
    s = str(val or "").strip()
    return s if s else None


def _date_in_window(event_date: str | None, valid_from: str | None, valid_to: str | None) -> tuple[bool, str]:
    """Check whether event_date falls within [valid_from, valid_to] while preserving unknown dates."""
    if not event_date:
        return False, "event_date_unknown"
    if valid_from and event_date < valid_from:
        return False, f"event_before_valid_from ({event_date} < {valid_from})"
    if valid_to and event_date > valid_to:
        return False, f"event_after_valid_to ({event_date} > {valid_to})"
    if not valid_from and not valid_to:
        return True, "valid_period_unspecified"
    if valid_from and not valid_to:
        return True, f"open_ended_since_{valid_from}"
    return True, f"within_{valid_from or 'unknown'}_to_{valid_to or 'open'}"


def _make_receipt(item: dict[str, Any], default_scope: str) -> PrimaryReceipt:
    return PrimaryReceipt(
        source_id=str(item.get("source_id") or "primary_record"),
        label=str(item.get("label") or "Primary government record"),
        url=str(item.get("url") or ""),
        date=str(item.get("date") or "unknown"),
        date_type=str(item.get("date_type") or "filing_date"),
        scope=str(item.get("scope") or default_scope),
        blob_sha256=str(item.get("blob_sha256") or ""),
        locator=str(item.get("locator") or "record"),
        excerpt=str(item.get("excerpt") or ""),
        archive_url=item.get("archive_url"),
        availability=str(item.get("availability") or EvidenceAvailability.VERIFIED.value),
        version=item.get("version"),
    )


def execute(inputs: dict[str, Any], graph: KnowledgeGraph) -> dict[str, Any]:
    is_fictional, _ = detect_fictional_inputs(inputs)
    data_origin = resolve_data_origin(inputs)
    fictional_warning = FICTIONAL_WARNING if is_fictional else None
    graph.set_data_origin(data_origin, fictional_warning=fictional_warning)

    bill = inputs["bill"]
    bill_id = str(bill["bill_id"])
    bill_title = str(bill["title"])
    vote_date = _opt_date(bill.get("vote_date"))
    introduced_date = _opt_date(bill.get("introduced_date"))
    enacted_date = _opt_date(bill.get("enacted_date"))
    bill_url = str(bill["source_url"])
    bill_sha = str(bill["blob_sha256"])
    include_possible_paths = bool(inputs.get("include_possible_paths", True))

    lobbying_filings: list[dict[str, Any]] = list(inputs.get("lobbying_filings", []))
    pac_links: list[dict[str, Any]] = list(inputs.get("pac_links", []))
    contributions: list[dict[str, Any]] = list(inputs.get("contributions", []))
    votes: list[dict[str, Any]] = list(inputs.get("votes", []))
    excluded_links: list[dict[str, Any]] = list(inputs.get("excluded_links", []))
    comparable_non_lobbyists: list[dict[str, Any]] = list(inputs.get("comparable_non_lobbyists", []))
    source_statuses: dict[str, str] = dict(inputs.get("source_statuses") or {})

    exclusions = [
        ExclusionRule(
            entity_a_id=str(ex["entity_a_id"]),
            entity_b_id=str(ex["entity_b_id"]),
            reason=str(ex["reason"]),
            source_url=str(ex["source_url"]),
            reviewed_on=str(ex["reviewed_on"]),
            entity_a_name=ex.get("entity_a_name"),
            entity_b_name=ex.get("entity_b_name"),
        )
        for ex in excluded_links
    ]
    resolver = EntityResolver(exclusions=exclusions)

    bill_node_id = f"bill:{bill_id}"
    graph.add_node(
        GraphNode(
            node_id=bill_node_id,
            label=f"{bill_id}: {bill_title}",
            node_type="bill",
            view=GraphView.RECORD,
            valid_from=introduced_date,
            valid_to=enacted_date or vote_date,
            source_url=bill_url,
            metadata={"bill_id": bill_id, "vote_date": vote_date, "congress": bill.get("congress")},
        )
    )

    votes_by_member: dict[str, dict[str, Any]] = {}
    for v in votes:
        mid = str(v["member_id"])
        votes_by_member[mid] = v
        graph.add_node(
            GraphNode(
                node_id=f"member:{mid}",
                label=f"{v['member_name']} ({v.get('party', '?')}-{v.get('state', '?')})",
                node_type="member",
                view=GraphView.RECORD,
                valid_from=vote_date,
                valid_to=vote_date,
                source_url=str(v["source_url"]),
                metadata={"member_id": mid, "vote": v["vote"], "chamber": v.get("chamber")},
            )
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"vote:{mid}->{bill_id}",
                source_id=f"member:{mid}",
                target_id=bill_node_id,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Recorded roll-call vote: {v['vote']}",
                connection_when=f"Roll-call vote on {vote_date}" if vote_date else "Roll-call vote date not reported",
                source_record_url=str(v["source_url"]),
                conclusion_scope="Establishes the lawmaker's recorded vote on this bill; does not establish motive.",
                valid_from=vote_date,
                valid_to=vote_date,
                receipt_sha256=v.get("blob_sha256") or None,
                polarity="supports" if str(v["vote"]).lower() in ("yea", "aye", "yes") else "contradicts",
            )
        )

    org_entities: dict[str, EntityRecord] = {}
    receipts: list[PrimaryReceipt] = [
        PrimaryReceipt(
            source_id=f"bill:{bill_id}",
            label=f"Official bill record ({bill_id})",
            url=bill_url,
            date=vote_date or "unknown",
            date_type="roll_call_vote_date",
            scope=f"Congress {bill.get('congress', 'unspecified')} roll-call vote",
            blob_sha256=bill_sha,
            locator=str(bill.get("locator") or bill_id),
            excerpt=str(bill.get("excerpt") or ""),
            availability=str(bill.get("availability") or EvidenceAvailability.VERIFIED.value),
        )
    ]

    for idx, filing in enumerate(lobbying_filings):
        org_id = str(filing["organization_id"])
        org_name = str(filing["organization_name"])
        p_start = _opt_date(filing.get("period_start"))
        p_end = _opt_date(filing.get("period_end"))
        reported_exp = parse_money_decimal(filing.get("reported_expenses_usd"), field_name="reported_expenses_usd")

        org_entities[org_id] = EntityRecord(
            entity_id=org_id,
            name=org_name,
            entity_kind="organization",
            identifiers=dict(filing.get("identifiers") or {}),
            state=filing.get("state"),
            source_url=str(filing["source_url"]),
            receipt_sha256=str(filing["blob_sha256"]),
        )
        org_node_id = f"org:{org_id}"
        graph.add_node(
            GraphNode(
                node_id=org_node_id,
                label=org_name,
                node_type="organization",
                view=GraphView.RECORD,
                valid_from=p_start,
                valid_to=p_end,
                source_url=str(filing["source_url"]),
                metadata={
                    "filing_id": filing["filing_id"],
                    "filing_period": filing["filing_period"],
                    "reported_expenses_usd": str(reported_exp) if reported_exp is not None else "Not reported",
                },
            )
        )
        when_txt = (
            f"{p_start} to {p_end}"
            if p_start and p_end
            else (f"Starting {p_start} (end date not reported)" if p_start else "Filing period dates not reported")
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"lobby:{org_id}->{bill_id}:{idx}",
                source_id=org_node_id,
                target_id=bill_node_id,
                view=GraphView.RECORD,
                state=RelationshipState.CONFIRMED,
                connection_what=f"Reported lobbying filing listing {bill_id} ({filing['filing_period']})",
                connection_when=when_txt,
                source_record_url=str(filing["source_url"]),
                conclusion_scope=(
                    "Establishes only that the lobbying filing named this bill during the reporting period; "
                    "does not establish support, opposition, or authorship of any provision."
                ),
                valid_from=p_start,
                valid_to=p_end,
                receipt_sha256=str(filing["blob_sha256"]),
                polarity="supports",
            )
        )
        receipts.append(
            _make_receipt(
                {
                    "source_id": f"lda:{filing['filing_id']}",
                    "label": f"LDA filing {filing['filing_id']} ({org_name}, {filing['filing_period']})",
                    "url": filing["source_url"],
                    "date": _opt_date(filing.get("filing_date")) or "unknown",
                    "date_type": "lda_filing_date",
                    "scope": f"LDA {filing['filing_period']} ({when_txt})",
                    "blob_sha256": filing["blob_sha256"],
                    "locator": f"filing/{filing['filing_id']}",
                    "excerpt": str(filing.get("excerpt") or ""),
                    "availability": str(filing.get("availability") or EvidenceAvailability.VERIFIED.value),
                },
                default_scope=str(filing["filing_period"]),
            )
        )

    # Link organizations -> PACs with strict exclusion precedence, real state wording, and NO fabricated dates!
    pac_link_records: list[dict[str, Any]] = []
    verified_pac_ids: set[str] = set()
    possible_pac_ids: set[str] = set()
    excluded_pac_ids: set[str] = set()
    pac_valid_windows: dict[str, tuple[str | None, str | None]] = {}
    disagreements: list[str] = []

    for link in pac_links:
        org_id = str(link["organization_id"])
        pac_id = str(link["pac_id"])
        pac_name = str(link["pac_name"])
        v_from = _opt_date(link.get("valid_from"))
        v_to = _opt_date(link.get("valid_to"))
        pac_valid_windows[pac_id] = (v_from, v_to)

        pac_node_id = f"pac:{pac_id}"
        graph.add_node(
            GraphNode(
                node_id=pac_node_id,
                label=f"{pac_name} ({pac_id})",
                node_type="pac",
                view=GraphView.RECORD,
                valid_from=v_from,
                valid_to=v_to,
                source_url=str(link["source_url"]),
                metadata={
                    "pac_id": pac_id,
                    "connected_organization": link.get("connected_organization"),
                    "valid_from": v_from or "Date not reported",
                    "valid_to": v_to or "Open-ended / not reported",
                },
            )
        )

        org_rec = org_entities.get(org_id)
        sponsor_id = str(link.get("sponsor_entity_id") or f"sponsor:{pac_id}")
        pac_sponsor = EntityRecord(
            entity_id=sponsor_id,
            name=str(link.get("connected_organization") or pac_name),
            entity_kind="organization",
            identifiers=dict(link.get("sponsor_identifiers") or {}),
            state=link.get("state"),
        )

        # FIX #1: Explicit exclusion ALWAYS takes precedence; input flags NEVER silently reverse an exclusion.
        direct_excl = resolver.find_exclusion(org_id, pac_id) or resolver.find_exclusion(org_id, sponsor_id)
        form1_verified_record = (
            bool(link.get("fec_statement_of_organization_confirmed"))
            and bool(str(link.get("source_url") or "").startswith("https://"))
            and bool(str(link.get("blob_sha256") or "").strip())
            and bool(str(link.get("connected_organization") or "").strip())
        )
        form1_matches_identity = False
        if org_rec is not None and form1_verified_record:
            # Verify the Form 1 connected org actually matches the org via resolver (not a distinct firm!)
            id_check = resolver.compare(org_rec, pac_sponsor)
            form1_matches_identity = id_check.state in (RelationshipState.CONFIRMED, RelationshipState.POSSIBLE)

        if direct_excl is not None:
            edge_state = RelationshipState.EXCLUDED
            basis_note = f"Set aside on {direct_excl.reviewed_on}: {direct_excl.reason}"
            if form1_verified_record:
                msg = (
                    f"Disagreement preserved for {org_id} <-> {pac_id}: input cited FEC Form 1, "
                    f"but explicit exclusion ({direct_excl.reviewed_on}) remains in effect ({direct_excl.reason})."
                )
                disagreements.append(msg)
                basis_note = msg
            excluded_pac_ids.add(pac_id)
            scope_text = (
                "Set aside (excluded): research recorded a decision that this committee is not linked to "
                "the lobbying client; zero dollars are attributed through this link."
            )
        elif org_rec is not None:
            match = resolver.compare(org_rec, pac_sponsor)
            if match.state is RelationshipState.EXCLUDED:
                edge_state = RelationshipState.EXCLUDED
                basis_note = match.reason
                excluded_pac_ids.add(pac_id)
                scope_text = (
                    "Set aside (excluded): conflicting identifiers or exclusion rule; "
                    "zero dollars are attributed through this link."
                )
            elif match.state is RelationshipState.CONFIRMED or (form1_verified_record and form1_matches_identity):
                # Also check if bill vote_date falls outside the link's recorded valid period
                in_win, win_note = _date_in_window(vote_date, v_from, v_to)
                if vote_date and not in_win:
                    edge_state = RelationshipState.POSSIBLE
                    basis_note = f"FEC Form 1 link recorded, but vote date is outside link window ({win_note})."
                    possible_pac_ids.add(pac_id)
                    disagreements.append(
                        f"Date scope mismatch for {org_id} <-> {pac_id}: {win_note}; downgraded from Verified to Possible."
                    )
                    scope_text = (
                        "Possible (out-of-window): link dates do not cover the bill vote date; "
                        "excluded from Verified dollar totals until dates are verified."
                    )
                else:
                    edge_state = RelationshipState.CONFIRMED
                    basis_note = (
                        "Verified via matching FEC Form 1 connected-organization record and date scope."
                        if form1_verified_record
                        else match.reason
                    )
                    verified_pac_ids.add(pac_id)
                    scope_text = (
                        "Verified: primary FEC filing connects this PAC to the lobbying client within the applicable "
                        "date scope. Eligible for verified donation totals."
                    )
            else:
                edge_state = RelationshipState.POSSIBLE
                basis_note = match.reason
                possible_pac_ids.add(pac_id)
                scope_text = (
                    "Possible: name or partial clues suggest a connection that has not been independently verified; "
                    "not counted in Verified dollar totals."
                )
        else:
            edge_state = RelationshipState.POSSIBLE
            basis_note = "Lobbying organization record not found in current bill snapshot."
            possible_pac_ids.add(pac_id)
            scope_text = "Possible: unverified organization link; excluded from Verified dollar totals."

        if v_from and v_to:
            link_when = f"Valid {v_from} to {v_to}"
        elif v_from:
            link_when = f"Valid from {v_from} (open-ended / no end date reported)"
        elif v_to:
            link_when = f"Valid through {v_to} (start date not reported)"
        else:
            link_when = "Validity dates not reported in source snapshot"

        if f"org:{org_id}" in {n.node_id for n in graph.nodes()}:
            if edge_state is not RelationshipState.POSSIBLE or include_possible_paths:
                graph.add_edge(
                    GraphEdge(
                        edge_id=f"org-pac:{org_id}->{pac_id}",
                        source_id=f"org:{org_id}",
                        target_id=pac_node_id,
                        view=GraphView.RECORD,
                        state=edge_state,
                        connection_what=f"[{edge_state.public_label}] Organization-to-PAC comparison ({basis_note})",
                        connection_when=link_when,
                        source_record_url=str(link["source_url"]),
                        conclusion_scope=scope_text,
                        valid_from=v_from,
                        valid_to=v_to,
                        receipt_sha256=str(link["blob_sha256"]),
                        polarity="supports"
                        if edge_state is RelationshipState.CONFIRMED
                        else ("contradicts" if edge_state is RelationshipState.EXCLUDED else "contextual"),
                    )
                )

        pac_link_records.append(
            {
                "organization_id": org_id,
                "pac_id": pac_id,
                "pac_name": pac_name,
                "state": edge_state.value,
                "public_label": edge_state.public_label,
                "basis": basis_note,
                "valid_from": v_from,
                "valid_to": v_to,
                "source_url": str(link["source_url"]),
            }
        )
        receipts.append(
            _make_receipt(
                {
                    "source_id": f"fec-form1:{pac_id}",
                    "label": f"FEC Form 1 Statement of Organization ({pac_id})",
                    "url": link["source_url"],
                    "date": _opt_date(link.get("filed_date")) or "unknown",
                    "date_type": "fec_form1_date",
                    "scope": f"FEC committee registration {pac_id} ({link_when})",
                    "blob_sha256": link["blob_sha256"],
                    "locator": f"committee/{pac_id}",
                    "availability": str(link.get("availability") or EvidenceAvailability.VERIFIED.value),
                },
                default_scope=f"FEC {pac_id}",
            )
        )

    # Record explicit investigated-and-excluded links visibly as decisions (never positive links!)
    existing_node_ids = {n.node_id for n in graph.nodes()}
    for ex_idx, ex in enumerate(excluded_links):
        a_id = str(ex["entity_a_id"])
        b_id = str(ex["entity_b_id"])
        if f"org-pac:{a_id}->{b_id}" in {e.edge_id for e in graph.edges()}:
            continue
        a_node = f"org:{a_id}" if f"org:{a_id}" in existing_node_ids else (f"pac:{a_id}" if f"pac:{a_id}" in existing_node_ids else f"entity:{a_id}")
        b_node = f"org:{b_id}" if f"org:{b_id}" in existing_node_ids else (f"pac:{b_id}" if f"pac:{b_id}" in existing_node_ids else f"entity:{b_id}")
        if a_node not in existing_node_ids:
            graph.add_node(GraphNode(a_node, str(ex.get("entity_a_name") or a_id), "organization", GraphView.RECORD, source_url=str(ex["source_url"])))
            existing_node_ids.add(a_node)
        if b_node not in existing_node_ids:
            graph.add_node(GraphNode(b_node, str(ex.get("entity_b_name") or b_id), "organization", GraphView.RECORD, source_url=str(ex["source_url"])))
            existing_node_ids.add(b_node)
        rev_on = _opt_date(ex.get("reviewed_on"))
        graph.add_edge(
            GraphEdge(
                edge_id=f"excluded:{ex_idx}:{a_id}--{b_id}",
                source_id=a_node,
                target_id=b_node,
                view=GraphView.RECORD,
                state=RelationshipState.EXCLUDED,
                connection_what=f"[Set aside] Investigated and excluded: {ex['reason']}",
                connection_when=f"Reviewed on {rev_on}" if rev_on else "Review date not reported",
                source_record_url=str(ex["source_url"]),
                conclusion_scope="Disproved match retained visibly so future investigations do not conflate distinct entities.",
                valid_from=rev_on,
                valid_to=rev_on,
                receipt_sha256=ex.get("blob_sha256") or None,
                polarity="contradicts",
            )
        )

    # Analyze PAC contributions using exact Decimal math & strict amendment/duplicate reconciliation!
    # ONLY Verified PAC links contribute to verified dollar totals!
    superseded_ids = {str(c["supersedes_transaction_id"]) for c in contributions if c.get("supersedes_transaction_id")}
    seen_tx_ids: set[str] = set()
    verified_before = Decimal("0.00")
    verified_after = Decimal("0.00")
    verified_same_day = Decimal("0.00")
    verified_aggregate = Decimal("0.00")
    verified_itemized_count = 0
    verified_aggregate_count = 0
    unverified_possible_count = 0
    excluded_pac_tx_skipped = 0
    unknown_amount_count = 0
    out_of_window_tx_count = 0

    yea_recipient_members: set[str] = set()
    nay_recipient_members: set[str] = set()
    conflicting_records: list[str] = list(disagreements)

    for c_idx, c in enumerate(contributions):
        tx_id = str(c.get("transaction_id") or f"tx-{c_idx}")
        if tx_id in superseded_ids or tx_id in seen_tx_ids:
            continue
        seen_tx_ids.add(tx_id)

        pac_id = str(c["pac_id"])
        member_id = str(c["member_id"])
        amt = parse_money_decimal(c.get("amount_usd"), field_name=f"contribution[{tx_id}].amount_usd")
        granularity = str(c.get("date_granularity") or "itemized").lower()

        is_verified_pac = pac_id in verified_pac_ids
        is_excluded_pac = pac_id in excluded_pac_ids

        if is_excluded_pac:
            excluded_pac_tx_skipped += 1
            continue

        member_vote = votes_by_member.get(member_id)
        vote_val = str(member_vote["vote"]).lower() if member_vote else "not_recorded"
        if is_verified_pac:
            if vote_val in ("yea", "aye", "yes"):
                yea_recipient_members.add(member_id)
            elif vote_val in ("nay", "no"):
                nay_recipient_members.add(member_id)
                conflicting_records.append(
                    f"{member_vote['member_name']} received a disbursement from verified-linked PAC {pac_id} "
                    f"and voted {member_vote['vote']} on {bill_id}."
                )

        if granularity == "aggregate_window":
            v_from = _opt_date(c.get("window_start"))
            v_to = _opt_date(c.get("window_end"))
            when_str = (
                f"Aggregate window {v_from or 'unknown'} to {v_to or 'unknown'} (no itemized transaction date)"
            )
            scope_note = (
                "Aggregate reporting-window total only; cannot establish whether disbursement occurred "
                "before or after the roll-call vote without itemized transaction dates and amendments."
            )
            if is_verified_pac:
                verified_aggregate_count += 1
                if amt is None:
                    unknown_amount_count += 1
                else:
                    verified_aggregate += amt
            else:
                unverified_possible_count += 1
        else:
            tx_date = _opt_date(c.get("transaction_date"))
            v_from = tx_date
            v_to = tx_date
            pac_win = pac_valid_windows.get(pac_id, (None, None))
            in_pac_win, win_reason = _date_in_window(tx_date, pac_win[0], pac_win[1])
            if tx_date and not in_pac_win:
                out_of_window_tx_count += 1
                conflicting_records.append(
                    f"Transaction {tx_id} ({pac_id}) dated {tx_date} falls outside the recorded PAC link period ({win_reason})."
                )
            if is_verified_pac:
                verified_itemized_count += 1
                if amt is None:
                    unknown_amount_count += 1
                    rel_timing = "amount not reported"
                elif not tx_date or not vote_date:
                    rel_timing = "date comparison unavailable"
                elif tx_date < vote_date:
                    verified_before += amt
                    rel_timing = "before vote"
                elif tx_date > vote_date:
                    verified_after += amt
                    rel_timing = "after vote"
                else:
                    verified_same_day += amt
                    rel_timing = "on vote date (kept separate)"
            else:
                unverified_possible_count += 1
                rel_timing = "unverified PAC link (not included in verified dollar totals)"
            when_str = (
                f"Itemized transaction on {tx_date} ({rel_timing})"
                if tx_date
                else f"Transaction date not reported ({rel_timing})"
            )
            scope_note = (
                "Verified-PAC disbursement to lawmaker campaign; timing does not explain a vote."
                if is_verified_pac
                else "Possible-PAC disbursement shown for inspection only; excluded from Verified dollar totals."
            )

        if f"pac:{pac_id}" in existing_node_ids and f"member:{member_id}" in existing_node_ids:
            if is_verified_pac or include_possible_paths:
                amt_label = format_money_decimal(amt, missing_label="Amount not reported")
                edge_state = (
                    RelationshipState.CONFIRMED
                    if (is_verified_pac and granularity == "itemized")
                    else RelationshipState.POSSIBLE
                )
                graph.add_edge(
                    GraphEdge(
                        edge_id=f"contrib:{c_idx}:{pac_id}->{member_id}",
                        source_id=f"pac:{pac_id}",
                        target_id=f"member:{member_id}",
                        view=GraphView.RECORD,
                        state=edge_state,
                        connection_what=f"[{edge_state.public_label}] PAC disbursement ({amt_label}, {granularity})",
                        connection_when=when_str,
                        source_record_url=str(c["source_url"]),
                        conclusion_scope=scope_note,
                        valid_from=v_from,
                        valid_to=v_to,
                        receipt_sha256=str(c["blob_sha256"]),
                        polarity="contradicts" if vote_val in ("nay", "no") else "supports",
                    )
                )

        receipts.append(
            _make_receipt(
                {
                    "source_id": f"fec-disb:{tx_id}",
                    "label": f"FEC PAC disbursement {tx_id} ({pac_id} -> {member_id})",
                    "url": c["source_url"],
                    "date": _opt_date(c.get("transaction_date") or c.get("window_end")) or "unknown",
                    "date_type": "fec_transaction_date" if granularity == "itemized" else "fec_aggregate_window_end",
                    "scope": str(c.get("scope") or f"FEC Schedule B ({granularity})"),
                    "blob_sha256": c["blob_sha256"],
                    "locator": f"disbursement/{tx_id}",
                    "availability": str(c.get("availability") or EvidenceAvailability.VERIFIED.value),
                },
                default_scope="FEC Schedule B",
            )
        )

    # Exact before/after split only when itemized dates exist without unsplit aggregate ambiguity
    can_split_before_after = bool(vote_date) and verified_itemized_count > 0 and verified_aggregate_count == 0
    before_out = str(verified_before) if can_split_before_after else None
    after_out = str(verified_after) if can_split_before_after else None
    same_day_out = str(verified_same_day) if verified_itemized_count > 0 else None
    verified_cycle_total = verified_before + verified_after + verified_same_day + verified_aggregate
    verified_cycle_out = str(verified_cycle_total) if (verified_itemized_count + verified_aggregate_count) > 0 else None

    limitations = [
        PLAIN_LANGUAGE_GLOSSARY["bill_reference"],
        PLAIN_LANGUAGE_GLOSSARY["donation_and_vote"],
        "Only Verified organization-to-PAC links attribute dollar totals; Possible and Set aside links never enter verified sums.",
    ]
    unresolved_questions = [
        "Did any lobbying filing or FEC Schedule B disbursement undergo later amendments altering reported bills, dates, or amounts?",
        "Which committee markup amendments or floor managers originated the relevant provisions?",
    ]
    if verified_aggregate_count > 0:
        limitations.append(
            f"{verified_aggregate_count} contribution record(s) provide only an aggregate date window; exact before-and-after "
            "vote totals are withheld until itemized transaction dates and amendments are verified."
        )
        unresolved_questions.append(
            "Obtain itemized FEC Schedule B transaction dates and amended reports for the aggregate-window PAC disbursements."
        )
    if unknown_amount_count > 0:
        limitations.append(f"{unknown_amount_count} transaction(s) had unknown/unreported dollar amounts (kept distinct from $0).")
    if out_of_window_tx_count > 0:
        limitations.append(f"{out_of_window_tx_count} transaction(s) fell outside the PAC link's recorded validity dates.")

    alternatives = [
        "Political action committees routinely contribute across committee members of both parties independent of any single bill.",
        "Lawmakers vote based on district interests, committee work, party platform, and constituent input independent of campaign donations.",
    ]
    if comparable_non_lobbyists:
        names = ", ".join(str(x["name"]) for x in comparable_non_lobbyists)
        alternatives.append(
            f"Comparable organizations that did not report lobbying on {bill_id} ({names}) also operate active political committees."
        )

    # Weakest-link confidence propagation
    chain_tiers = [ConfidenceTier.STRONG]
    if verified_aggregate_count > 0 or possible_pac_ids or disagreements or unknown_amount_count > 0:
        chain_tiers.append(ConfidenceTier.SUGGESTIVE)
    if not verified_pac_ids:
        chain_tiers.append(ConfidenceTier.EXPLORATORY)
    overall_conf = weakest_confidence(chain_tiers)

    summary_parts = [
        f"{len(lobbying_filings)} lobbying client(s) listed {bill_id} (vote date: {vote_date or 'not reported'}).",
        f"Organization-to-PAC comparisons: {len(verified_pac_ids)} Verified, {len(possible_pac_ids)} Possible, {len(excluded_pac_ids)} Set aside.",
        (
            f"Verified-link cycle disbursements: {format_money_decimal(verified_cycle_total)} "
            f"({verified_itemized_count} itemized, {verified_aggregate_count} aggregate-window)."
            if verified_cycle_out is not None
            else "Verified-link cycle disbursements: Not reported / none verified in snapshot."
        ),
        f"Recipients of Verified-link PAC disbursements included {len(yea_recipient_members)} Yea voter(s) and {len(nay_recipient_members)} Nay voter(s).",
    ]
    if unverified_possible_count > 0:
        summary_parts.append(
            f"{unverified_possible_count} Possible-link disbursement(s) are shown for inspection only and excluded from Verified totals."
        )

    finding = Finding(
        finding_id=f"finding:{bill_id}:lobbying-pac-timeline",
        title=f"Who lobbied, who gave campaign money, and how lawmakers voted on {bill_id}",
        summary=" ".join(summary_parts),
        level=EvidenceLevel.RESEARCH_LEAD if is_fictional else EvidenceLevel.SUPPORTED_FINDING,
        claim_kind=ClaimKind.RECORD,
        confidence=overall_conf,
        confidence_reason=(
            "Chain confidence follows the weakest link: bill and roll-call records are primary filings, "
            "while aggregate date windows, possible links, or disagreements limit attribution."
        ),
        receipts=receipts,
        limitations=limitations,
        alternative_explanations=alternatives,
        contradictions=conflicting_records,
        unresolved_questions=unresolved_questions,
        what_would_change=[
            "An FEC amendment moving a transaction date across the vote date or revising an amount.",
            "Primary FEC Form 1 / LD-203 evidence resolving a Possible link or reviewing a Set aside decision.",
        ],
        source_statuses=source_statuses,
        data_origin=data_origin,
        demonstration_only=is_fictional,
        fictional_warning=fictional_warning,
        metrics={
            "data_origin": data_origin,
            "demonstration_only": is_fictional,
            "fictional_warning": fictional_warning,
            "glossary": PLAIN_LANGUAGE_GLOSSARY,
            "lobbying_organizations_count": len(org_entities),
            "pac_links_verified_count": len(verified_pac_ids),
            "pac_links_possible_count": len(possible_pac_ids),
            "pac_links_set_aside_count": len(excluded_pac_ids),
            "pac_links": pac_link_records,
            "verified_cycle_total_usd": {
                "value": verified_cycle_out,
                "missing": verified_cycle_out is None,
                "note": "Exact Decimal sum across Verified PAC links only (deduped by transaction_id; amended rows superseded).",
            },
            "itemized_before_vote_usd": {
                "value": before_out,
                "missing": before_out is None,
                "note": "Withheld whenever aggregate-window records span the vote or dates are missing."
                if before_out is None
                else "Exact itemized Verified-link disbursements dated strictly before vote_date.",
            },
            "itemized_after_vote_usd": {
                "value": after_out,
                "missing": after_out is None,
                "note": "Withheld whenever aggregate-window records span the vote or dates are missing."
                if after_out is None
                else "Exact itemized Verified-link disbursements dated strictly after vote_date.",
            },
            "itemized_same_day_usd": {
                "value": same_day_out,
                "missing": same_day_out is None,
                "note": "Vote-day disbursements kept separate unless exact intra-day order is established.",
            },
            "aggregate_window_unsplit_usd": {
                "value": str(verified_aggregate) if verified_aggregate_count > 0 else None,
                "missing": verified_aggregate_count == 0,
            },
            "superseded_amendments_excluded": len(superseded_ids),
            "excluded_pac_transactions_skipped": excluded_pac_tx_skipped,
            "possible_pac_transactions_unattributed": unverified_possible_count,
            "unknown_amount_transactions": unknown_amount_count,
            "yea_recipient_members": sorted(yea_recipient_members),
            "nay_recipient_members": sorted(nay_recipient_members),
            "excluded_entity_links_count": len(excluded_links),
        },
    )

    # View 3 (Investigation relationships): conclusion <-> supporting records, contradictions/disagreements, unresolved questions
    f_node_id = f"finding:{finding.finding_id}"
    graph.add_node(
        GraphNode(
            node_id=f_node_id,
            label=finding.title,
            node_type="finding",
            view=GraphView.INVESTIGATION,
            valid_from=vote_date,
            valid_to=vote_date,
            source_url=bill_url,
            metadata={
                "level": finding.level.value,
                "tier": finding.tier,
                "confidence": finding.confidence.value,
                "summary": finding.summary,
                "data_origin": data_origin,
                "demonstration_only": is_fictional,
                "fictional_warning": fictional_warning,
            },
        )
    )
    for r in receipts[:10]:
        ev_node_id = f"ev:{r.source_id}"
        ev_date = None if r.date == "unknown" else r.date
        graph.add_node(
            GraphNode(
                node_id=ev_node_id,
                label=r.label,
                node_type="evidence_record",
                view=GraphView.INVESTIGATION,
                valid_from=ev_date,
                valid_to=ev_date,
                source_url=r.url,
                metadata={"blob_sha256": r.blob_sha256, "passage_id": r.passage_id, "availability": r.availability},
            )
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"inv-sup:{r.source_id}",
                source_id=ev_node_id,
                target_id=f_node_id,
                view=GraphView.INVESTIGATION,
                state=RelationshipState.CONFIRMED if r.availability == EvidenceAvailability.VERIFIED.value else RelationshipState.POSSIBLE,
                connection_what=f"Primary record ({r.date_type}, status={r.availability})",
                connection_when=r.date,
                source_record_url=r.url,
                conclusion_scope=f"Primary evidence scoped to {r.scope} (passage {r.passage_id}).",
                valid_from=ev_date,
                valid_to=ev_date,
                receipt_sha256=r.blob_sha256,
                polarity="supports",
            )
        )

    for idx, contra in enumerate(conflicting_records):
        c_node_id = f"contra:{idx}"
        graph.add_node(
            GraphNode(c_node_id, contra, "contradiction", GraphView.INVESTIGATION, vote_date, vote_date, bill_url)
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"inv-contra:{idx}",
                source_id=c_node_id,
                target_id=f_node_id,
                view=GraphView.INVESTIGATION,
                state=RelationshipState.CONFIRMED,
                connection_what="Conflicting evidence or preserved review disagreement",
                connection_when=vote_date or "Date not reported",
                source_record_url=bill_url,
                conclusion_scope="Visible counterevidence kept alongside the primary summary so readers can weigh both sides.",
                valid_from=vote_date,
                valid_to=vote_date,
                receipt_sha256=bill_sha,
                polarity="contradicts",
            )
        )

    for idx, uq in enumerate(unresolved_questions):
        q_node_id = f"question:{idx}"
        graph.add_node(
            GraphNode(q_node_id, uq, "question", GraphView.INVESTIGATION, vote_date, vote_date, bill_url)
        )
        graph.add_edge(
            GraphEdge(
                edge_id=f"inv-q:{idx}",
                source_id=q_node_id,
                target_id=f_node_id,
                view=GraphView.INVESTIGATION,
                state=RelationshipState.POSSIBLE,
                connection_what="Unresolved evidentiary question",
                connection_when=vote_date or "Date not reported",
                source_record_url=bill_url,
                conclusion_scope="Open gap that must be resolved before drawing stronger conclusions.",
                valid_from=vote_date,
                valid_to=vote_date,
                receipt_sha256=bill_sha,
                polarity="unresolved",
            )
        )

    return {
        "findings": [finding],
        "unresolved_questions": unresolved_questions,
        "followup_requests": [
            f"Check FEC amended Schedule B filings for committees linked to {bill_id}.",
            f"Compare voting patterns on {bill_id} among lawmakers who received no disbursements from lobbying-linked PACs.",
        ],
    }


METHOD = InvestigationMethod(
    method_id="bill_lobbying_pac",
    name="Who Lobbied, Who Gave Campaign Money, and How Lawmakers Voted",
    category="follow_the_money",
    summary=(
        "Traces lobbying clients that listed a bill, shows Verified / Possible / Set aside PAC links "
        "without reversing exclusions or multiplying dollars, compares dated disbursements using exact Decimal math, "
        "and surfaces conflicting votes and open questions."
    ),
    required_sources=("cbo", "senate_lda", "fec"),
    execute=execute,
    example_question="Who tried to shape this bill, who gave campaign money, and how did lawmakers vote?",
    limitations=(
        "A bill on a lobbying report does not prove support or opposition; a campaign donation does not explain a vote; "
        "aggregate reporting windows cannot produce before/after vote splits.",
    ),
)
