"""Only compare distinct canonical calendar dates across fixed 7/30/90-day windows."""

from datetime import date


def elapsed(first, last, window):
    if type(window) is not int or window not in (7, 30, 90):
        return None
    if not isinstance(first, str) or not isinstance(last, str):
        return None
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last)
    except ValueError:
        return None
    if start.isoformat() != first or end.isoformat() != last:
        return None
    delta = (end - start).days
    return delta if 0 < delta <= window else None
