"""Private Form 3/4/5 receipts. Preserve reported values and all joint filers."""

from app.history_amount import dollars
from app.share_quantity import quantity

# Standard SEC Form 3/4/5 transaction codes.
# Preserve the raw code. P/S alone do not establish the trading venue.
CODES = {
    "P": "Purchase",
    "S": "Sale",
    "A": "Award or other acquisition",
    "D": "Disposition to issuer",
    "F": "Exercise price or tax payment",
    "I": "Discretionary transaction",
    "M": "Exercise or conversion",
    "C": "Conversion",
    "E": "Short position expired",
    "H": "Long position expired or canceled",
    "O": "Option exercise",
    "X": "Option exercise",
    "G": "Gift",
    "L": "Small acquisition",
    "W": "Inheritance or transfer by will",
    "Z": "Voting trust transfer",
    "J": "Other transaction",
    "K": "Equity swap or similar instrument",
    "U": "Tender",
    "V": "Voluntary report",
}


def receipt(r, meta, add):
    (
        kind,
        issuer,
        acc,
        form,
        filed,
        period,
        original,
        ticker,
        owners,
        table,
        key,
        asset,
        mode,
        nature,
        after,
        value,
        printed_day,
        code,
        shares,
        price,
        side,
        terms,
        quarter,
    ) = r
    trade = kind == "trade"
    derivative = table.startswith("DERIV")
    security = asset or "Security unspecified"
    unit = "units" if derivative else "shares"
    owner_names = [o[1] or "CIK " + o[0] for o in owners]
    owner = " / ".join(owner_names) or "Reporting owner unknown"
    heading = owner_names[0] if owner_names else owner
    if len(owners) > 1:
        heading += f" and {len(owners) - 1} other filers"
    direction = {"A": "acquired", "D": "disposed"}.get(side, "reported")
    ownership = {"D": "Direct", "I": "Indirect"}.get(mode, "Ownership type unknown")
    balance = quantity(after)
    price_text = dollars(price)
    if trade:
        description = CODES.get(code, "Reported transaction")
        title = f"{description} \u00b7 {security}"
        action = f"{quantity(shares) or 'Unknown quantity'} {unit} {direction}"
        if price_text:
            action += f" at {price_text} per unit"
        when = "Transaction"
    else:
        title = f"Reported holding \u00b7 {security}"
        action = "Position reported for this period"
        when = "Report period"
    title = f"{heading} \u00b7 {title}"
    position = balance + " " + unit if balance else "Quantity unknown"
    instrument = "Derivative" if derivative else "Non-derivative"
    limit = "The filing can include footnotes and corrections. Review amendments separately. A reported balance does not establish current ownership."
    if len(owners) > 1:
        limit += " Joint filing. This row is shown once. Check the filing to identify each person's interest."
    if derivative:
        limit += " Derivative units are separate from underlying shares."
    if form.endswith("/A"):
        limit += " This is an amendment. Do not count it as an additional trade."
    address, digest, _ = meta["insiders"][quarter]
    add(
        ("Accession", acc),
        ("Form", form),
        ("Filed", filed),
        ("Period of report", period),
        ("Original submission date", original),
        ("Issuer CIK", issuer),
        ("Ticker as filed", ticker),
        ("Instrument", instrument),
        ("Security", asset),
        ("Ownership", ownership),
        ("Nature of ownership", nature),
    )
    for cik, name, role, job in owners:
        add(
            ("Reporting owner", name),
            ("Owner CIK", cik),
            ("Relationship", role),
            ("Title", job),
        )
    if trade:
        add(
            ("Reported trade date", printed_day),
            ("Transaction code", code),
            ("Direction", side),
            ("Quantity", quantity(shares) or shares),
            ("Price per unit", price_text or price or "Not reported"),
        )
    add(
        (
            "Balance after transaction" if trade else "Reported balance",
            balance or after or "Not reported",
        ),
        ("Holding value", dollars(value) or value),
    )
    if terms:
        add(
            ("Underlying security", terms[0]),
            ("Exercise or conversion price", dollars(terms[1]) or terms[1]),
            ("Expiration", terms[2]),
            ("Underlying shares", quantity(terms[3]) or terms[3]),
        )
    add(
        ("SEC table", table),
        ("Row", key),
        ("Quarterly extract", address),
        ("Archive SHA-256", digest),
    )
    url = f"https://www.sec.gov/Archives/edgar/data/{issuer}/{acc.replace('-', '')}/{acc}-index.html"
    fields = {
        "instrument": instrument,
        "action": action,
        "position": position,
        "ownershipType": ownership,
        "filed": filed,
        "form": form,
        "seriesName": f"{owner} \u00b7 {security} \u00b7 {ownership}"
        + (f" \u00b7 {nature}" if nature else ""),
    }
    if terms and quantity(terms[3]):
        fields["underlying"] = (
            quantity(terms[3])
            + " underlying shares"
            + (" of " + terms[0] if terms[0] else "")
        )
    return title, when, limit, url, fields
