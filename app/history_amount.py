"""Exact USD formatting for plain signed decimal strings.

Pure function ``dollars(raw) -> str``. String-only formatting: no rounding,
no float conversion, no exponents, no inference. Missing, blank, or
malformed input returns "" and never implies zero.
"""

import re

__all__ = ["dollars"]

# ASCII digits only; optional sign; optional fraction after a decimal point.
# "5.", ".5", "1e5", "1,000", "$5", "1 000" and unicode digits do not match.
_PLAIN_DECIMAL = re.compile(r"^([+-]?)([0-9]+)(?:\.([0-9]+))?$")


def dollars(raw) -> str:
    """Return exact USD text for a plain signed decimal string.

    Rules:
      * "-" before "$" for negative values; "$0.00" for zero rather than "-$0.00".
      * Thousands separators on the integer part: "1234567" -> "$1,234,567.00".
      * At least 2 decimal places; extra nonzero precision is retained exactly.
      * Only trailing zeros beyond 2 places are dropped ("12.300" -> "$12.30");
        no other rounding or normalization of digits ever occurs.

    Returns "" for non-string (None, numbers, bool), blank, or malformed input.

    Examples:
        dollars("1234.5")   -> "$1,234.50"
        dollars("-98765.4") -> "-$98,765.40"
        dollars("0")        -> "$0.00"
        dollars("1.23456")  -> "$1.23456"
        dollars("nope")     -> ""
    """
    if not isinstance(raw, str):
        return ""

    match = _PLAIN_DECIMAL.match(raw.strip())
    if match is None:
        return ""

    sign, whole, frac = match.groups()
    frac = frac or ""

    # Normalize leading zeros of the integer part, keeping at least one digit.
    whole = whole.lstrip("0") or "0"

    # Drop trailing zeros of the fraction, but always keep >= 2 decimal places.
    frac = frac.rstrip("0").ljust(2, "0")

    significant = any(digit != "0" for digit in whole + frac)

    # Insert thousands separators from the right, purely textually.
    parts = []
    end = len(whole)
    while end > 3:
        parts.insert(0, whole[end - 3 : end])
        end -= 3
    parts.insert(0, whole[:end])
    grouped = ",".join(parts)

    prefix = "-" if (sign == "-" and significant) else ""
    return f"{prefix}${grouped}.{frac}"
