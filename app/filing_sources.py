"""Resolve fixed report receipts against retained public filings, never a name search."""

import hashlib
import json

from investigations.bill_graph import _form


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def excerpt(text, location):
    """Literal, bounded code point range for SEC and congressional fields."""
    piece = text[:1200]
    units = piece.split()
    if len(units) > 200:
        import re

        piece = piece[: list(re.finditer(r"\S+", piece))[200].start()]
    return {
        "text": piece,
        "location": location,
        "start": 0,
        "end": len(piece),
        "length": len(text),
        "field": digest(text),
        "digest": digest(piece),
    }


def differences(before, after, fields):
    return [
        f"{label} · {before[i] if before[i] not in (None, '') else 'unreported'} → {after[i] if after[i] not in (None, '') else 'unreported'}"
        for i, label in fields.items()
        if before[i] != after[i]
    ]


def one(rows):
    values = list(rows)
    if len(values) != 1:
        raise ValueError("Missing or ambiguous source")
    return values[0]


def receipt(title, locator, day, details, limit, url="", quotes=None, context=False):
    return {
        "title": title,
        "locator": locator,
        "date": day or "Date unavailable",
        "details": details,
        "limit": limit,
        "url": url or "",
        "quotes": quotes or [],
        "context": context,
    }


def quarterly(code):
    # Keep terminations and registration amendments out of quarterly pairs.
    for q in "1234":
        if code in ("Q" + q, "Q" + q + "Y"):
            return q, False
        if code in (q + "A", q + "AY"):
            return q, True
    return "", False


def lobbying(db, d, bill, emit, gap):
    row = one(
        db.execute(
            "SELECT * FROM lda WHERE filing=? AND digest=? AND client=?",
            (d["Filing"], d["Record SHA-256"], d["Client ID"]),
        )
    )
    base = json.loads(row["raw"])

    def include(item, original):
        raw = json.loads(item["raw"])
        if tuple(raw[1:8]) != tuple(
            item[k]
            for k in ("filing", "digest", "client", "year", "period", "code", "posted")
        ):
            raise ValueError("Inconsistent source metadata")
        quotes = []
        for q in json.loads(item["quotes"]):
            if q["bill"] != bill:
                continue
            q["location"] = f"/lobbying_activities/{q['index']}/description"
            if digest(q["text"]) != q["digest"] or q["end"] - q["start"] != len(
                q["text"]
            ):
                raise ValueError("Invalid passage")
            quotes.append(q)
        if not quotes:
            gap(
                f"Read the original lobbying activities for {raw[1]}. No verified passage for {bill} was available in this extract."
            )
        if len(quotes) > 5:
            gap(
                "Showing the first five matching activities. Review the rest in the original."
            )
        details = [
            f"Client {raw[3]} · {raw[4]} {raw[5]} · {raw[6]}",
            f"Source capture {raw[10]} · page {raw[11]} · row {raw[12]}",
            f"Record SHA-256 {raw[2]}",
        ]
        if original:
            title = "Lobbying filing"
        else:
            title = (
                "Possible related lobbying amendment"
                if quarterly(raw[6])[1]
                else "Possible original lobbying report"
            )
            details.append("Values read from the saved filing to this comparison.")
            details += differences(
                base, raw, {6: "Report type", 7: "Posted", 8: "Income", 9: "Expenses"}
            )
            details.append(
                "Activity fields changed."
                if raw[13] != base[13]
                else "Selected activity fields match."
            )
        limit = "A bill reference cannot establish a position or contact."
        if not original:
            limit = (
                "Same client, registrant, year and quarter. The source has no explicit replacement link. Compare with the saved filing only. "
                + limit
            )
        emit(
            receipt(
                title,
                raw[1],
                raw[7],
                details,
                limit,
                _form(raw[1], "filing"),
                quotes[:5],
                not original,
            )
        )

    include(row, True)
    if not all(base[i] for i in (3, 4, 5, 6)):
        return
    related = db.execute(
        """SELECT * FROM lda WHERE client=? AND year=? AND period=? AND filing<>?
          ORDER BY posted,filing,digest""",
        (base[3], base[4], base[5], base[1]),
    )
    found = 0
    for item in related:
        quarter, is_amend = quarterly(base[6])
        other_quarter, other_amend = quarterly(item["code"])
        if not quarter or quarter != other_quarter or not (is_amend or other_amend):
            continue
        if found == 5:
            gap("More than five related filings. Review the full period.")
            break
        include(item, False)
        found += 1
    if not found:
        gap(
            "No related lobbying amendment pair in this retained period. Check the full filing history."
        )


def stock(db, d, bill, emit, gap):
    def lookup(key):
        return json.loads(one(db.execute("SELECT raw FROM ptr WHERE id=?", (key,)))[0])

    base = lookup(d["Transaction key"])
    if (
        not base[3]
        or base[2] != d["Filing"]
        or base[3] != d["Document SHA-256"]
        or str(base[4]) != d["Line"]
    ):
        raise ValueError("Different disclosure")

    def include(r, changes):
        quotes = [
            excerpt(r[i], f"Line {r[4]} · {label}")
            for i, label in (
                (9, "Reported asset"),
                (10, "Description"),
                (11, "Comment"),
            )
            if r[i] and r[i].strip()
        ]
        emit(
            receipt(
                "Congressional disclosure"
                if r is base
                else "Linked disclosure comparison",
                r[2] + " · " + r[1],
                r[12],
                [
                    f"Transaction date {r[5]} · line {r[4]}",
                    f"Document SHA-256 {r[3]}",
                    *changes,
                ],
                "The ticker remains unconfirmed. Check the owner and source document.",
                quotes=quotes,
                context=True,
            )
        )

    include(base, [])
    if not base[10] and not base[11]:
        gap(
            "No description or comment beyond the reported asset. Check the original disclosure."
        )
    links = list(
        db.execute(
            "SELECT * FROM link WHERE original=? OR amended=? ORDER BY original,amended",
            (base[1], base[1]),
        )
    )
    if not links:
        gap("No accepted amendment link for this disclosure in the retained set.")
    for original, amended, status in links:
        if status != "accepted":
            gap(
                "A proposed trade amendment link needs review. It was excluded from comparisons."
            )
            continue
        old, new = lookup(original), lookup(amended)
        if not old[3] or not new[3]:
            raise ValueError("Missing source digest")
        include(
            new if base[1] == original else old,
            [
                "Accepted link · original to amendment",
                *differences(
                    old,
                    new,
                    {
                        5: "Trade date",
                        6: "Owner",
                        7: "Transaction",
                        8: "Amount",
                        9: "Asset",
                        14: "Ticker",
                    },
                ),
            ],
        )


def contributions(db, d, bill, emit, gap):
    base = json.loads(
        one(
            db.execute(
                "SELECT raw FROM gift WHERE cycle=? AND id=? AND file=? AND pac=? AND receiver=?",
                (
                    d["Cycle"],
                    d["Row"],
                    d["Filing"],
                    d["Giving committee"],
                    d["Recipient committee"],
                ),
            )
        )[0]
    )

    def include(r, changes):
        emit(
            receipt(
                "PAC contribution" if r is base else "Linked contribution comparison",
                f"FEC cycle {r[1]} · file {r[3]} · row {r[2]}",
                r[7],
                [
                    f"{r[4]} to {r[5]} · transaction {r[6]} · USD {r[8]}",
                    f"Report {r[9]} · amendment code {r[10]} · image {r[13] or 'unavailable'}",
                    *changes,
                ],
                ("Superseded contribution. " if r[11] else "")
                + "Compare reported versions separately. Do not add them together.",
                context=bool(r[11]) or r is not base,
            )
        )

    include(base, [])
    if not base[6] or not base[3]:
        gap("Missing FEC transaction or filing number. Check the image.")
        return
    rows = [
        json.loads(r[0])
        for r in db.execute(
            """SELECT raw FROM gift WHERE cycle=? AND pac=? AND receiver=? AND tx=? ORDER BY id""",
            (base[1], base[4], base[5], base[6]),
        )
    ]
    found = False
    for other in rows:
        if other[2] == base[2]:
            continue
        old, new = (
            (base, other)
            if base[12] and str(base[12]) == str(other[3])
            else (other, base)
        )
        if not old[11] or not old[12] or str(old[12]) != str(new[3]):
            continue
        if any(sum(1 for r in rows if r[3] == file) != 1 for file in (old[3], new[3])):
            gap("Several rows share the filing and transaction key. Compare manually.")
            continue
        found = True
        include(
            other,
            [
                f"Source supersession · {old[3]} → {new[3]}",
                *differences(
                    old,
                    new,
                    {7: "Gift date", 8: "USD", 9: "Report type", 10: "Amendment code"},
                ),
            ],
        )
    if not found:
        gap(
            "No uniquely linked replacement pair in retained FEC direct gifts. Check the filing image."
        )
