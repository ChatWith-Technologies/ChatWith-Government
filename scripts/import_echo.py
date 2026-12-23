#!/usr/bin/env python3
"""Load a pinned, reduced EPA ECHO area extract into the local official records index."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.runtime.runner import utc_now_iso
from sources.connectors import ConnectorResult
from sources.indexer import LocalSourceIndex

SOURCE = "https://echo.epa.gov/files/echodownloads/echo_exporter.zip"
MEMBER = "ECHO_EXPORTER.csv"
REPORT = "https://echo.epa.gov/detailed-facility-report?fid="
SCOPE = ("Facility listings only. Missing ZIPs and unmatched IDs limit coverage. "
         "An inspection is not a finding of a violation or proof of compliance.")


def _object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return values


def _shape(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise ValueError("Unexpected or missing fields in EPA extract")


def _match(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def read_extract(path: Path, sha256: str) -> ConnectorResult:
    """Check the exact bytes before parsing. This digest is separate from the ZIP archive digest."""
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if not _match("[a-fA-F0-9]{64}", sha256) or digest != sha256.lower():
        raise ValueError("Extract SHA-256 mismatch")
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    _shape(doc, "source sha256 member zip state archive_member_timestamp counts scope records")
    if doc["source"] != SOURCE or doc["member"] != MEMBER or doc["scope"] != SCOPE:
        raise ValueError("Unexpected EPA archive, member or scope")
    state, zipcode, stamp = doc["state"], doc["zip"], doc["archive_member_timestamp"]
    if not _match("[A-Z]{2}", state) or not _match("[0-9]{5}", zipcode):
        raise ValueError("Invalid state or ZIP")
    if not _match("[a-f0-9]{64}", doc["sha256"]):
        raise ValueError("Invalid archive digest")
    if not isinstance(stamp, str) or datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S").isoformat() != stamp:
        raise ValueError("Invalid archive member timestamp")
    counts, records = doc["counts"], doc["records"]
    _shape(counts, "scanned selected invalid_id repeated unknown_zip other_or_missing_state facilities")
    if (any(type(n) is not int or n < 0 for n in counts.values())
            or not isinstance(records, list) or not records or len(records) != counts["facilities"]
            or counts["selected"] + counts["unknown_zip"] > counts["scanned"]
            or counts["selected"] != sum(counts[k] for k in ("facilities", "repeated", "invalid_id", "other_or_missing_state"))):
        raise ValueError("Empty or inconsistent EPA coverage")
    if counts["invalid_id"]:
        raise ValueError("An invalid registry ID makes this area extract incomplete")
    keys, locators = set(), set()
    rows = []
    for record in records:
        _shape(record, "fields csv_records")
        fields, numbers = record["fields"], record["csv_records"]
        _shape(fields, "registry_id facility city state last_inspection report")
        key = fields["registry_id"]
        if (not _match("[0-9]{12}", key) or key in keys or fields["state"] != state
                or fields["report"] != REPORT + key):
            raise ValueError("Duplicate or invalid facility, state or report link")
        keys.add(key)
        for name in ("facility", "city"):
            value = fields[name]
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("Invalid facility or city")
        inspected = fields["last_inspection"]
        if inspected is not None and (not isinstance(inspected, str) or date.fromisoformat(inspected).isoformat() != inspected):
            raise ValueError("Invalid inspection date")
        if not isinstance(numbers, list) or not numbers:
            raise ValueError("Missing CSV record number")
        for n in numbers:
            if type(n) is not int or n < 2 or n > counts["scanned"] + 1 or n in locators:
                raise ValueError("Invalid or repeated CSV record number")
            locators.add(n)
        rows.append({
            **fields, "record_id": f"{state}:{zipcode}:{key}", "zip": zipcode,
            "archive_member_timestamp": stamp, "archive_sha256": doc["sha256"],
            "archive_member": MEMBER, "csv_records": numbers, "extract_sha256": digest,
            "scope": SCOPE,
        })
    if len(locators) != len(records) + counts["repeated"]:
        raise ValueError("CSV record count mismatch")
    return ConnectorResult(
        source_id="epa_echo", fetch_mode="retained_extract", is_fictional_sample=False,
        source_url=SOURCE, retrieved_at=utc_now_iso(), records=rows, blob_sha256=digest,
        notes=["Local read time only. Coverage is limited to one state and ZIP."],
    )


class _AreaIndex(LocalSourceIndex):
    """Keep the edition check, area replacement, search entries and coverage in one transaction."""

    _active = None

    @contextmanager
    def _connect(self):
        if self._active is not None:
            yield self._active
        else:
            with super()._connect() as db:
                yield db

    def replace_area(self, result):
        first = result.records[0]
        area = f"{first['state']}:{first['zip']}"
        stamp = first["archive_member_timestamp"]
        with super()._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT record_id, payload_json, fetch_mode, is_fictional FROM indexed_record "
                "WHERE source_id = 'epa_echo' AND record_id LIKE ?", (area + ":%",)
            ).fetchall()
            current = {r["record_id"] for r in result.records}
            withdrawn = []
            for row in prior:
                old = json.loads(row["payload_json"])
                previous = old.get("archive_member_timestamp")
                if row["fetch_mode"] != "retained_extract" or row["is_fictional"] or not previous:
                    raise ValueError("Incompatible records in official EPA index")
                if stamp < previous or (stamp == previous and result.blob_sha256 != old.get("extract_sha256")):
                    raise ValueError("Older or conflicting area edition")
                if row["record_id"] not in current:
                    withdrawn.append(row)
            # Absence in a later area snapshot does not establish that the facility closed.
            if withdrawn:
                db.execute("CREATE TABLE IF NOT EXISTS echo_area_history ("
                           "record_id TEXT, prior_payload_json TEXT, removed_by_extract_sha256 TEXT, "
                           "PRIMARY KEY(record_id, removed_by_extract_sha256))")
                for row in withdrawn:
                    db.execute("INSERT INTO echo_area_history VALUES (?, ?, ?)",
                               (row["record_id"], row["payload_json"], result.blob_sha256))
                    db.execute("DELETE FROM indexed_record_fts WHERE source_id='epa_echo' AND record_id=?",
                               (row["record_id"],))
                    db.execute("DELETE FROM indexed_record WHERE source_id='epa_echo' AND record_id=?",
                               (row["record_id"],))
            self._active = db
            try:
                summary = self.index_connector_result(result)
            finally:
                self._active = None
            return {**summary, "area": area, "facilities": len(current), "withdrawn": len(withdrawn),
                    "archive_member_timestamp": stamp, "extract_sha256": result.blob_sha256}


def import_echo(path: Path, sha256: str, data_dir: Path) -> dict:
    if any(str(p).startswith(("\\\\", "//")) for p in (path, data_dir)):
        raise ValueError("Use local paths")
    result = read_extract(path, sha256)
    return _AreaIndex(data_dir / "official_v2.sqlite").replace_area(result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extract", type=Path)
    parser.add_argument("--sha256", required=True, help="Expected SHA-256 of the exact extract file")
    parser.add_argument("--data-dir", type=Path, required=True, help="Local workspace directory")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(import_echo(args.extract, args.sha256, args.data_dir), sort_keys=True))
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
