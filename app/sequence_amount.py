"""Validate positive source amounts without floating point conversion."""

import re
from decimal import Decimal


def positive_amount(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value) is not None
        and Decimal(value) > 0
    )
