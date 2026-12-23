"""Canonical formatting of 119th Congress bill identifiers.

Accepts canonical lowercase IDs such as ``119-hr-1``, ``119-s-32``,
``119-hres-4`` and formats them as ``H.R. 1``, ``S. 32``, ``H.Res. 4``.
"""

import re

# Canonical form: <session>-<type>-<number>
# - session: 119
# - type: one of the canonical lowercase bill types
# - number: positive integer, ASCII digits, no leading zeros, at most 6 digits
_ID_RE = re.compile(
    r"^119-(hres|hjres|hconres|sres|sjres|sconres|hr|s)-[1-9][0-9]{0,5}$"
)

_TYPE_LABELS = {
    "hr": "H.R.",
    "hres": "H.Res.",
    "hjres": "H.J.Res.",
    "hconres": "H.Con.Res.",
    "s": "S.",
    "sres": "S.Res.",
    "sjres": "S.J.Res.",
    "sconres": "S.Con.Res.",
}


def bill_label(value):
    """Reject anything other than a canonical 119th Congress identifier."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError("Invalid bill identifier.")
    _, kind, number = value.split("-")
    return f"{_TYPE_LABELS[kind]} {number}"
