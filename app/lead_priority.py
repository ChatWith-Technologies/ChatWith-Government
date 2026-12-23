"""Compare each lead with earlier source activity for one exact identifier.

Detects quarterly volume spikes using exact integer arithmetic over at most
twelve calendar quarters including the current one. Prior quarters without
records have unknown coverage and are not zeroes.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from functools import lru_cache

from app.case_sequences import rows
from app.history_amount import dollars

LABELS = {
    "action": "positive award actions",
    "contribution": "positive PAC contributions",
    "ptr": "stock disclosures with this proposed issuer",
    "lda": "posted lobbying filings",
}


def quarter(day):
    d = date.fromisoformat(day)
    return d.year * 4 + (d.month - 1) // 3


def quarter_name(q):
    return f"{q // 4} Q{q % 4 + 1}"


def source(event):
    r = event.row
    kind = r[0]
    if kind == "action":
        return "recipient:" + r[1], (r[6], r[5]), r[8]
    if kind == "contribution":
        return "pac:" + r[1], (r[4], r[5]), r[3]
    if kind == "ptr":
        return "sec:" + str(r[1]), r[4], None
    return "lobbying:" + r[1], r[4], None


def cents(raw):
    # Only positive amounts validated by case_sequences.rows reach here.
    whole, _, fraction = raw.partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def money(value):
    return dollars(f"{value // 100}.{value % 100:02d}")


def spike(count, prior):
    """Inclusive 2x quarterly volume test without floating-point rounding."""
    return len(prior) >= 2 and sum(prior) > 0 and count * len(prior) >= 2 * sum(prior)


class History:
    def __init__(self, db, cutoff):
        self.db = db
        self.cutoff = cutoff
        # Only retain information for this local case query.
        self.buckets = lru_cache(maxsize=32)(self._buckets)
        self.baseline = lru_cache(maxsize=64)(self._baseline)

    def _buckets(self, uid, kind):
        buckets = defaultdict(list)
        seen = set()
        for e in rows(self.db, uid, kind, self.cutoff):
            _, key, amount = source(e)
            if not key or key in seen or (kind == "action" and not all(key)):
                continue
            seen.add(key)
            buckets[quarter(e.day)].append((e.day, cents(amount) if amount else None))
        return buckets

    def _baseline(self, uid, kind, current):
        buckets = self.buckets(uid, kind)
        periods = {
            quarter_name(q): len(buckets[q])
            for q in range(current - 11, current)
            if q in buckets
        }
        amounts = sorted(
            amount
            for q in range(current - 11, current)
            for _, amount in buckets.get(q, ())
            if amount is not None
        )
        days = [day for day, _ in buckets.get(current, ())]
        return periods, amounts, days

    def assess(self, match):
        # Match dates and event kinds are taken from the original receipts.
        kind = {
            "campaign": "contribution",
            "measure": "lda",
            "stockvote": "ptr",
            "comparison": "action",
            "ownership": "ptr",
            "award": "action",
        }[match.rule]
        event = next(e for e in reversed(match.events) if e.row[0] == kind)
        uid, _, amount = source(event)
        current = quarter(event.day)
        periods, amounts, days = self.baseline(uid, kind, current)
        count = bisect_right(days, event.day)
        enough = len(periods) >= 2
        surge = count >= 3 and spike(count, list(periods.values()))
        larger = False
        amount_info = None
        if amount and enough and len(amounts) >= 10:
            n = len(amounts)
            # The sum of the middle two entries is twice the median, also
            # when that median would have a fractional cent.
            twice_median = amounts[(n - 1) // 2] + amounts[n // 2]
            lower = bisect_left(amounts, cents(amount))
            larger = cents(amount) >= twice_median and lower * 10 >= 9 * n
            amount_info = {
                "value": dollars(amount),
                "threshold": money(twice_median),
                "lower": lower,
                "samples": n,
            }
        return {
            "signals": int(surge) + int(larger),
            "surge": surge,
            "larger": larger,
            "basis": LABELS[kind],
            "id": uid,
            "through": event.day,
            "quarter": quarter_name(current),
            "count": count,
            "periods": periods,
            "enough": enough,
            "amount": amount_info,
            "average": round(sum(periods.values()) / len(periods), 2)
            if enough
            else None,
        }
