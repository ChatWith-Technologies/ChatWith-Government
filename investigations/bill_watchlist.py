"""Sync public bill dossiers or replay saved API responses without network access."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from evidence.models import detect_fictional_inputs, resolve_data_origin
from investigations.bill_graph import BILL
from investigations.real_workflows import load_fixture_json
from sources.live_api import DEFAULT_LIVE_API_BASE, LiveCongressApiClient, is_valid_evidence_url

DIFF_FIELDS = ("title", "latest_action", "latest_action_date", "lookup_status", "official_citations")
CSV_FIELDS = (
    "bill_id", "short_name", "lookup_status", "title", "latest_action", "latest_action_date",
    "official_citations", "retrieved_at", "coverage_gap", "changed_fields",
    "data_origin", "record_sha256", "source_version", "claim_type",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _bill_id(value: Any) -> str:
    bill_id = (_text(value) or "").lower().removeprefix("bill:")
    if not BILL.fullmatch(bill_id):
        raise ValueError("Expected a bill ID such as 119-hr-1 or bill:119-s-1")
    return bill_id


def _load_object(path: Path) -> dict[str, Any]:
    bundle = load_fixture_json(path)
    if not isinstance(bundle, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return bundle


def _entries(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    rows = bundle.get("bills")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a bills list of objects")
    return rows


def load_watchlist(path: Path | None, bill_ids: list[str]) -> dict[str, Any]:
    bundle = _load_object(path) if path else {"bills": []}
    _check_input(bundle)
    bills = {}
    for entry in _entries(bundle):
        bill_id = _bill_id(entry.get("bill_id"))
        bills.setdefault(bill_id, _text(entry.get("short_name")))
    for value in bill_ids:
        bills.setdefault(_bill_id(value), None)
    if not bills:
        raise ValueError("Supply a non-empty --watchlist or at least one --bill")
    return {"name": _text(bundle.get("name")), "description": _text(bundle.get("description")), "bills": bills}


def _check_input(bundle: dict[str, Any]) -> None:
    if (
        detect_fictional_inputs(bundle)[0]
        or bundle.get("data_origin") in ("demo", "synthetic")
        or bundle.get("fictional_warning")
    ):
        raise ValueError("Fictional inputs cannot be used for a public-record watchlist")


def _fixture_entities(bundle: dict[str, Any]) -> dict[str, Any]:
    if "entity" in bundle:
        return {_bill_id(bundle.get("bill_id")): bundle["entity"]}
    entities = bundle.get("entities", bundle)
    if not isinstance(entities, dict):
        raise ValueError("Expected an entities object keyed by bill ID")
    return {_bill_id(key): value for key, value in entities.items()}


def _citations(*layers: dict[str, Any]) -> list[str]:
    urls = set()
    for layer in layers:
        citations = layer.get("citations", [])
        if not isinstance(citations, list):
            continue
        for citation in citations:
            url = _text(citation.get("url") if isinstance(citation, dict) else citation)
            if url and is_valid_evidence_url(url) and urlsplit(url).hostname.endswith(".gov"):
                urls.add(url)
    return sorted(urls)


def _project(row: dict[str, Any], response: Any) -> None:
    """Only populate evidence fields after checking the returned identity."""
    if not isinstance(response, dict):
        return
    if response.get("status") == "not_found" or response.get("http_status") == 404:
        row.update(lookup_status="not_found", coverage_gap="The API did not return this bill (not found).")
        return
    if response.get("status", "ok") != "ok":
        return
    _check_input(response)
    envelope = response.get("data", response)
    if not isinstance(envelope, dict):
        return
    entity = envelope.get("data", envelope)
    if not isinstance(entity, dict):
        return
    record = entity.get("record", entity)
    if not isinstance(record, dict):
        return
    ids = [entity.get("entity_id"), entity.get("id"), record.get("bill_id")]
    if not any(ids) or any(_bill_id(value) != row["bill_id"] for value in ids if value is not None):
        return
    action_date = _text(record.get("latest_action_date"))
    if action_date:
        try:
            datetime.fromisoformat(action_date)
        except ValueError:
            action_date = None
    citations = _citations(response, envelope, entity, record)
    encoded = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    row.update(
        lookup_status="found", claim_type="record",
        retrieved_at=_text(response.get("retrieved_at")) or _text(envelope.get("retrieved_at")) or row["retrieved_at"],
        record_sha256=hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        source_version=_text(response.get("version")) or _text(envelope.get("version")),
        title=_text(record.get("title")),
        latest_action=_text(record.get("latest_action_text")) or _text(record.get("latest_action")),
        latest_action_date=action_date,
        official_citations=citations,
        coverage_gap=None if citations else "No official citation returned.",
    )


def diff_bills(bills: list[dict[str, Any]], previous: dict[str, Any]) -> dict[str, Any]:
    old = {_bill_id(row.get("bill_id")): row for row in _entries(previous)}
    current = {row["bill_id"]: row for row in bills}
    added = [key for key in current if key not in old]
    removed = [key for key in old if key not in current]
    changed = []
    for key, row in current.items():
        if key not in old:
            continue
        changes = [
            {"field": field, "before": old[key].get(field), "after": row.get(field)}
            for field in DIFF_FIELDS if old[key].get(field) != row.get(field)
        ]
        if changes:
            changed.append({"bill_id": key, "changes": changes})
    return {
        "added_bills": added,
        "removed_bills": removed,
        "changed_bills": changed,
        "unchanged_count": len(current) - len(added) - len(changed),
        "has_changes": bool(added or removed or changed),
    }


def sync_watchlist(
    watchlist: dict[str, Any],
    *,
    fixture_bundle: dict[str, Any] | None = None,
    previous: dict[str, Any] | None = None,
    api_client: LiveCongressApiClient | None = None,
) -> dict[str, Any]:
    if previous is not None:
        _check_input(previous)
    client = None
    if fixture_bundle is None:
        client = api_client or LiveCongressApiClient(base_url=DEFAULT_LIVE_API_BASE)
        origin = "live_government"
    else:
        _check_input(fixture_bundle)
        entities = _fixture_entities(fixture_bundle)
        default = "official_record" if fixture_bundle.get("data_origin") == "real_public_records" else "private_byod"
        origin = resolve_data_origin(fixture_bundle, default=default)

    bills = []
    for bill_id, short_name in watchlist["bills"].items():
        row = {
            "bill_id": bill_id, "watchlist_name": watchlist["name"], "short_name": short_name,
            "lookup_status": "error", "coverage_gap": "Bill lookup failed or returned an invalid record.",
            "data_origin": origin,
            "claim_type": None, "retrieved_at": None, "record_sha256": None, "source_version": None,
            "title": None, "latest_action": None, "latest_action_date": None, "official_citations": [],
        }
        try:
            if client is not None:
                response = client.get_entity(f"bill:{bill_id}")
                row["retrieved_at"] = _utc_now()
                _project(row, response)
            elif bill_id in entities:
                _project(row, entities[bill_id])
            else:
                row.update(lookup_status="offline_missing", coverage_gap="Bill absent from offline fixture.")
        except (OSError, ValueError):
            # Keep the gap without publishing transport details.
            pass
        bills.append(row)

    return {
        "schema_version": 1,
        "data_origin": origin,
        "generated_at": _utc_now(),
        "source_api_base": client.base_url if client else None,
        "watchlist": {"name": watchlist["name"], "description": watchlist["description"]},
        "summary": {"total": len(bills), "by_status": dict(Counter(row["lookup_status"] for row in bills))},
        "bills": bills,
        "diff": diff_bills(bills, previous) if previous is not None else None,
        "methodology_note": (
            "Record inspection only. SHA-256 covers the API record as sorted compact UTF-8 JSON. "
            "Source version identifies the API. Missing records are coverage gaps. "
            "Null fields are unknown. Changes may reflect API coverage or corrections."
        ),
    }


def write_csv(snapshot: dict[str, Any], path: Path) -> None:
    changes = {
        item["bill_id"]: ";".join(change["field"] for change in item["changes"])
        for item in (snapshot["diff"] or {}).get("changed_bills", [])
    }
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in snapshot["bills"]:
            writer.writerow({
                **row, "official_citations": ";".join(row["official_citations"]),
                "changed_fields": changes.get(row["bill_id"], ""),
            })


def add_watchlist_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--watchlist", type=Path, help="JSON watchlist with a bills list")
    parser.add_argument("--bill", action="append", default=[], help="Additional bill ID (repeatable)")
    parser.add_argument("--offline-fixture", type=Path, help="Read saved entities without HTTP requests")
    parser.add_argument("--previous", type=Path, help="Prior JSON snapshot to compare")
    parser.add_argument("--json-out", type=Path, help="Write snapshot here instead of stdout")
    parser.add_argument("--csv-out", type=Path, help="Write one CSV row per requested bill")


def run_watchlist_cli(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        if args.json_out and args.csv_out and args.json_out.resolve() == args.csv_out.resolve():
            raise ValueError("JSON and CSV require different output paths")
        snapshot = sync_watchlist(
            load_watchlist(args.watchlist, args.bill),
            fixture_bundle=_load_object(args.offline_fixture) if args.offline_fixture else None,
            previous=_load_object(args.previous) if args.previous else None,
        )
        output = json.dumps(snapshot, indent=2, ensure_ascii=False)
        if args.json_out:
            args.json_out.write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
        if args.csv_out:
            write_csv(snapshot, args.csv_out)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0
