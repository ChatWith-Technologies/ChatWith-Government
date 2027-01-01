"""Stream CMS Open Payments General Payments CSV into privacy-minimized records.

The input schema is documented in the January 2026 CMS data dictionary,
Appendix B (General Payments Detail, PY 2016 onwards). No database, network,
or third-party packages are needed. Recipient names, individual identifiers,
addresses, and free-text fields are never emitted.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TypedDict

SOURCE_URL = "https://openpaymentsdata.cms.gov/datasets/download"
DATA_DICTIONARY_URL = (
    "https://www.cms.gov/files/document/"
    "open-payments-data-dictionary-methodology-january-2026.pdf"
)
CONCLUSION_SCOPE = (
    "Reported payment or transfer of value only; the record does not establish "
    "influence, wrongdoing, causation, or the recipient's motive. CMS may amend "
    "or remove published records. The reported recipient category does not establish "
    "direct receipt of payment; publication_date is the reported scheduled publication "
    "date, not evidence of actual publication or retrieval."
)

_AMOUNT_HEADERS = ("Total_Amount_of_Payment_USDollars", "Total_Amount_of_Payment_US Dollars")
_PAYER_ID = "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID"
_PAYMENT_COUNT = "Number_of_Payments_Included_in_Total_Amount"
_REQUIRED = ("Record_ID", "Program_Year", "Date_of_Payment", _PAYER_ID, _PAYMENT_COUNT,
             "Covered_Recipient_Type")
_IDENTIFIER = re.compile(r"[0-9]{1,38}")
_AMOUNT = re.compile(r"[+-]?[0-9]{1,28}(?:\.[0-9]{1,2})?")
_COUNT = re.compile(r"[0-9]{1,10}")
_YEAR = re.compile(r"[0-9]{4}")
_DATE = re.compile(r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}")
_RECIPIENT_TYPES = {
    "physician": "physician",
    "covered recipient physician": "physician",
    "teaching hospital": "teaching_hospital",
    "covered recipient teaching hospital": "teaching_hospital",
    "non-physician practitioner": "non_physician_practitioner",
    "covered recipient non-physician practitioner": "non_physician_practitioner",
}


class GeneralPayment(TypedDict):
    """JSON-ready record; amounts are exact decimal strings, not floats."""

    record_id: str
    payer_organization_id: str | None
    recipient_type: str | None
    amount_usd: str | None
    payment_date: str | None
    payment_date_type: str | None
    payment_count: int | None
    program_year: int | None
    publication_date: str | None
    dispute_status: str | None
    source_url: str
    conclusion_scope: str


def _error(line: int, field: str, reason: str) -> ValueError:
    # Never interpolate CSV cell contents or unknown header names into errors.
    return ValueError(f"CSV line {line}: {field}: {reason}")


def _identifier(value: str, line: int, field: str) -> str | None:
    if not value:
        return None
    if not _IDENTIFIER.fullmatch(value):
        raise _error(line, field, "expected a numeric CMS identifier")
    return value


def _amount(value: str, line: int) -> str | None:
    if not value:
        return None
    # CMS numeric(30,2): reject malformed or over-precision values instead of
    # inventing amounts or rounding silently. Decimal preserves exact cents.
    if not _AMOUNT.fullmatch(value):
        raise _error(line, "amount", "expected a decimal USD amount with at most two fractional digits")
    return format(Decimal(value), ".2f")


def _date(value: str, line: int, field: str) -> str | None:
    if not value:
        return None
    if not _DATE.fullmatch(value):
        raise _error(line, field, "expected a valid MM/DD/YYYY date")
    try:
        return datetime.strptime(value, "%m/%d/%Y").date().isoformat()
    except ValueError:
        raise _error(line, field, "expected a valid MM/DD/YYYY date") from None


def _count(value: str, line: int) -> int | None:
    if not value:
        return None
    if not _COUNT.fullmatch(value):
        raise _error(line, "payment count", "expected a nonnegative integer")
    return int(value)


def _year(value: str, line: int) -> int | None:
    if not value:
        return None
    if not _YEAR.fullmatch(value) or not 2013 <= int(value) <= 9999:
        raise _error(line, "program year", "expected a four-digit Open Payments program year")
    return int(value)


def _category(value: str, line: int, field: str, choices: dict[str, str]) -> str | None:
    if not value:
        return None
    result = choices.get(value.casefold())
    if result is None:
        raise _error(line, field, "unrecognized CMS category")
    return result


def _strip_initial_bom(lines: Iterable[str]) -> Iterator[str]:
    """Remove a stream-start BOM before CSV quote handling."""
    for index, line in enumerate(lines):
        yield line.removeprefix("\ufeff") if index == 0 else line


def iter_general_payments(lines: Iterable[str]) -> Iterator[GeneralPayment]:
    """Yield one normalized record at a time from a text CSV stream.

    Headers may be reordered and prefixed by a UTF-8 BOM. Extra CMS columns
    are ignored, never copied. Blank numeric/date fields remain None. Invalid
    nonblank values or malformed rows fail closed with a row-numbered error.
    Open file streams with newline="" to support quoted multiline cells.
    """
    reader = csv.reader(_strip_initial_bom(lines), strict=True)
    try:
        headers = next(reader, None)
        if not headers:
            raise _error(1, "header", "missing General Payments CSV header")
        headers = [header.strip() for header in headers]
        if any(not header for header in headers) or len(set(headers)) != len(headers):
            raise _error(reader.line_num, "header", "empty or duplicate column name")
        if any(name not in headers for name in _REQUIRED):
            raise _error(reader.line_num, "header", "missing required General Payments columns")
        amount_headers = [name for name in _AMOUNT_HEADERS if name in headers]
        if len(amount_headers) != 1:
            raise _error(reader.line_num, "header", "expected exactly one CMS payment amount column")
        if "ClinicalTrials_Gov_Identifier" in headers or "Total_Amount_of_Investment_USDollars" in headers:
            raise _error(reader.line_num, "header", "research and ownership payment files are not General Payments")
        positions = {name: index for index, name in enumerate(headers)}

        for row in reader:
            line = reader.line_num
            if not row:
                continue
            if len(row) != len(headers):
                raise _error(line, "row", "column count does not match the header")

            def cell(name: str) -> str:
                index = positions.get(name)
                return row[index].strip() if index is not None else ""

            record_id = _identifier(cell("Record_ID"), line, "record ID")
            if record_id is None:
                raise _error(line, "record ID", "required identifier is missing")
            payment_date = _date(cell("Date_of_Payment"), line, "payment date")
            yield {
                "record_id": record_id,
                "payer_organization_id": _identifier(cell(_PAYER_ID), line, "payer organization ID"),
                "recipient_type": _category(cell("Covered_Recipient_Type"), line, "recipient type", _RECIPIENT_TYPES),
                "amount_usd": _amount(cell(amount_headers[0]), line),
                "payment_date": payment_date,
                "payment_date_type": "payment_or_first_aggregated_payment" if payment_date else None,
                "payment_count": _count(cell(_PAYMENT_COUNT), line),
                "program_year": _year(cell("Program_Year"), line),
                "publication_date": _date(cell("Payment_Publication_Date"), line, "publication date"),
                "dispute_status": _category(cell("Dispute_Status_for_Publication"), line, "dispute status", {"yes": "yes", "no": "no"}),
                "source_url": SOURCE_URL,
                "conclusion_scope": CONCLUSION_SCOPE,
            }
    except csv.Error:
        raise _error(reader.line_num, "row", "malformed CSV") from None


def iter_general_payments_file(path: str | Path) -> Iterator[GeneralPayment]:
    """Stream a local UTF-8 General Payments CSV file without loading it all."""
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        yield from iter_general_payments(stream)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Normalize a local CMS General Payments CSV to JSON Lines")
    parser.add_argument("csv_file", type=Path, help="Extracted CMS General Payments CSV (UTF-8)")
    args = parser.parse_args(argv)
    try:
        for record in iter_general_payments_file(args.csv_file):
            print(json.dumps(record, ensure_ascii=False))
    except (OSError, UnicodeError):
        print("Cannot read the input CSV as UTF-8.", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
