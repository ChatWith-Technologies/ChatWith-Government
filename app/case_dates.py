"""Strict conversion of supported date strings to calendar periods."""

import calendar
import re
from datetime import date

_DATE_PATTERN = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_YEAR_PATTERN = re.compile(r"([0-9]{4})")
_QUARTER_PATTERN = re.compile(r"([0-9]{4}) (first|second|third|fourth) quarter")
_QUARTER_START_MONTH = {
    "first": 1,
    "second": 4,
    "third": 7,
    "fourth": 10,
}


def _unknown():
    return {"start": "", "end": "", "precision": "unknown"}


def period(value):
    """Return the calendar period represented by a strictly formatted string."""
    if not isinstance(value, str):
        return _unknown()

    match = _DATE_PATTERN.fullmatch(value)
    if match:
        try:
            exact_date = date(*(int(part) for part in match.groups()))
        except ValueError:
            return _unknown()
        formatted = exact_date.isoformat()
        return {"start": formatted, "end": formatted, "precision": "day"}

    match = _QUARTER_PATTERN.fullmatch(value)
    if match:
        year = int(match.group(1))
        if not 1 <= year <= 9999:
            return _unknown()
        start_month = _QUARTER_START_MONTH[match.group(2)]
        end_month = start_month + 2
        try:
            start = date(year, start_month, 1)
            end = date(year, end_month, calendar.monthrange(year, end_month)[1])
        except ValueError:
            return _unknown()
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "precision": "quarter",
        }

    match = _YEAR_PATTERN.fullmatch(value)
    if match:
        year = int(match.group(1))
        if not 1 <= year <= 9999:
            return _unknown()
        return {
            "start": date(year, 1, 1).isoformat(),
            "end": date(year, 12, 31).isoformat(),
            "precision": "year",
        }

    return _unknown()
