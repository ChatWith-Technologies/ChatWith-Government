"""Readable grouped formatting for unsigned plain-decimal quantity strings.

Pure Python string operations only: no floats, no ``Decimal`` conversions,
so every digit of the input is preserved exactly.
"""

import re

# Unsigned plain decimal: digits with an optional single decimal point and an
# optional fractional part, or a bare fraction like ".5". Explicit [0-9] so
# unicode digits, signs, whitespace, commas, and exponents are all rejected.
_PLAIN_DECIMAL = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")


def quantity(raw):
    """Return a comma-grouped, readable string for unsigned decimal ``raw``.

    Accepts plain-decimal strings of digits with a single optional decimal
    point, e.g. ``"0"``, ``"1234"``, ``"42.007"``, ``".5"``.

    Formatting rules:
      - Thousands separators every three digits, counted from the right.
      - Trailing fractional zeros are stripped (``"1.500"`` -> ``"1.5"``,
        ``"1.000"`` -> ``"1"``).
      - Redundant leading zeros are dropped; at least one integer digit is
        always kept (``"007"`` -> ``"7"``, ``".5"`` -> ``"0.5"``).
      - No floats: precision is fully preserved, any number of fractional
        digits is round-tripped verbatim (minus trailing zeros).

    Returns ``""`` for anything else: missing values (``None``), non-strings,
    empty strings, negatives (``"-1"``, ``"-0"``), surrounding or embedded
    whitespace, exponent forms (``"1e5"``), more than one decimal point,
    bare ``"."`` or trailing ``"123."``, thousand separators, signs, or any
    non-ASCII digit.
    """
    if not isinstance(raw, str):
        return ""
    if not _PLAIN_DECIMAL.fullmatch(raw):
        return ""

    if "." in raw:
        int_part, frac_part = raw.split(".", 1)
    else:
        int_part, frac_part = raw, ""

    # Drop redundant leading zeros, keep at least one digit.
    int_part = int_part.lstrip("0") or "0"
    # Drop trailing fractional zeros; a fully-zero fraction disappears.
    frac_part = frac_part.rstrip("0")

    # Group the integer part in threes from the right.
    groups = []
    while len(int_part) > 3:
        groups.append(int_part[-3:])
        int_part = int_part[:-3]
    groups.append(int_part)
    grouped = ",".join(reversed(groups))

    if frac_part:
        return grouped + "." + frac_part
    return grouped
