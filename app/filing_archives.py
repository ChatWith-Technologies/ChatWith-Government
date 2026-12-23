"""Local retained SEC transaction footnotes and federal award comparisons."""

import hashlib
import io
import json
import re
import zipfile

from app.company_history import source_url
from app.filing_sources import differences, excerpt, one, receipt


def rows(z, table, acc):
    with io.TextIOWrapper(z.open(table + ".tsv"), encoding="utf-8-sig") as stream:
        columns = next(stream).rstrip("\r\n").split("\t")
        if columns[0] != "ACCESSION_NUMBER" or len(set(columns)) != len(columns):
            raise ValueError("Unexpected columns")
        for line in stream:
            if line.startswith(acc + "\t"):
                yield dict(zip(columns, line.rstrip("\r\n").split("\t"), strict=True))


def sec(cache, db, d, emit, gap):
    filename = d["Quarterly extract"].rsplit("/", 1)[-1]
    if (
        not re.fullmatch(r"[0-9]{4}q[1-4]_form345\.zip", filename)
        or d["SEC table"] != "NONDERIV_TRANS"
    ):
        raise ValueError("Unrecognized SEC archive")
    acc = d["Accession"]
    with (cache / "insider" / filename).open("rb") as raw:
        if hashlib.file_digest(raw, "sha256").hexdigest() != d["Archive SHA-256"]:
            raise ValueError("Archive changed")
        raw.seek(0)
        with zipfile.ZipFile(raw) as z:
            form = one(rows(z, "SUBMISSION", acc))
            if (
                form["ISSUERCIK"].lstrip("0") != d["Issuer CIK"]
                or form["DOCUMENT_TYPE"] != d["Form"]
            ):
                raise ValueError("Wrong filing")
            trade = one(
                t
                for t in rows(z, "NONDERIV_TRANS", acc)
                if t["NONDERIV_TRANS_SK"] == d["Row"]
            )
            if (
                trade["TRANS_DATE"] != d["Reported trade date"]
                or trade["TRANS_CODE"] != d["Transaction code"]
            ):
                raise ValueError("Wrong row")
            wanted = {}
            for field, value in trade.items():
                if field.endswith("_FN"):
                    for key in value.split(","):
                        if key.strip():
                            wanted.setdefault(key.strip(), []).append(field)
            notes = {}
            if wanted:
                for n in rows(z, "FOOTNOTES", acc):
                    key = n["FOOTNOTE_ID"]
                    if key in notes:
                        raise ValueError("Ambiguous footnote")
                    notes[key] = n["FOOTNOTE_TXT"]
    quotes = []
    for key, fields in sorted(wanted.items()):
        if not notes.get(key):
            gap("Missing SEC footnote " + key)
        elif len(quotes) < 8:
            quotes.append(
                excerpt(
                    notes[key], "FOOTNOTES.tsv · " + key + " · " + ", ".join(fields)
                )
            )
        else:
            gap("More than eight linked footnotes. Read the complete filing.")
    if form.get("REMARKS"):
        quotes.append(excerpt(form["REMARKS"], "SUBMISSION.tsv · filing remarks"))
    if not quotes:
        gap(
            "No linked SEC footnote text or remarks found. Check the original filing and trading plan."
        )
    details = [
        filename + " · NONDERIV_TRANS.tsv · row " + d["Row"],
        "Archive SHA-256 " + d["Archive SHA-256"],
    ]
    if form.get("AFF10B5ONE"):
        details.append("Filing field AFF10B5ONE · " + form["AFF10B5ONE"])
    emit(
        receipt(
            "SEC Form " + d["Form"],
            acc,
            d["Filed"],
            details,
            "Remarks and plan indicators apply to the filing. Footnote links come from this transaction row.",
            quotes=quotes,
        )
    )
    # An original submission date and a matching series are useful comparisons,
    # never authorization to replace a transaction.
    issuer = d["Issuer CIK"]
    records = db.execute(
        """SELECT raw FROM event WHERE a=? AND kind='trade'
         AND (amend=1 OR json_extract(raw,'$[2]')=?) ORDER BY stamp,rowid""",
        ("sec:" + issuer, acc),
    )
    entries = [json.loads(r[0]) for r in records]
    base = one(
        r
        for r in entries
        if r[2] == acc
        and r[9] == d["SEC table"]
        and str(r[10]) == d["Row"]
        and r[-1] == filename[:6]
    )

    def owners(row):
        return sorted(owner[0] for owner in row[8])

    people = owners(base)
    matches = [
        r
        for r in entries
        if people
        and all(people)
        and owners(r) == people
        and r[3] == base[3] + "/A"
        and r[6] in (form["FILING_DATE"], d["Filed"])
        and r[6]
        and r[4] >= d["Filed"]
        and r[5] == base[5]
        and all(r[i] == base[i] for i in (9, 11, 12, 16, 17))
    ]
    if not matches:
        gap(
            "No comparable SEC amendment in the indexed rows. Changes to dates, owners or securities can prevent a match."
        )
        return
    meta = json.loads(db.execute("SELECT data FROM meta").fetchone()[0])
    for r in matches[:4]:
        changes = differences(
            base, r, {18: "Quantity", 19: "Price", 20: "Direction", 14: "Balance"}
        )
        emit(
            receipt(
                "Possible SEC amendment",
                r[2],
                r[4],
                [
                    "Original submission date " + r[6],
                    f"{r[9]} · row {r[10]} · {r[-1]}",
                    "Archive SHA-256 " + meta["insiders"][r[-1]][1],
                    *(changes or ["Selected transaction values agree."]),
                ],
                "Same issuer, owners, original date and transaction fields. Row identity is unconfirmed. Do not replace or sum these entries.",
                source_url(
                    f"https://www.sec.gov/Archives/edgar/data/{issuer}/{r[2].replace('-', '')}/{r[2]}-index.html"
                ),
                context=True,
            )
        )
    if len(matches) > 4:
        gap("More than four possible amended rows. Check the full SEC filing.")


def awards(db, d, emit, gap):
    family = "_Contracts_" in d["Archive member"]
    if not family and "_Assistance_" not in d["Archive member"]:
        raise ValueError("Missing family")
    matches = []
    for (raw,) in db.execute(
        """SELECT raw FROM event WHERE a=? AND kind='action'
           AND json_extract(raw,'$[6]')=? ORDER BY stamp,rowid""",
        ("recipient:" + d["Recipient UEI"], d["Award key"]),
    ):
        r = json.loads(raw)
        if ("_Contracts_" in r[3]) == family:
            matches.append(r)
    base = one(r for r in matches if r[5] == d["Action key"])
    meta = json.loads(db.execute("SELECT data FROM meta").fetchone()[0])

    def add(r, title, details):
        file = r[3].rsplit("_", 1)[0] + ".zip"
        emit(
            receipt(
                title,
                r[5],
                r[7],
                [
                    f"Award {r[6]} · modification {r[9]} · USD {r[8]}",
                    r[3] + " · line " + str(r[4]),
                    "Archive SHA-256 " + meta["archives"][file],
                    *details,
                ],
                "The actions are separate obligations. Check the signed terms and actual payment schedule.",
                source_url(r[11]),
                context=r is not base,
            )
        )

    add(base, "Current award record", [])
    idx = matches.index(base)
    if idx + 1 < len(matches):
        following = matches[idx + 1]
        add(
            following,
            "Next indexed award action",
            differences(
                base, following, {7: "Action date", 8: "Obligation", 9: "Modification"}
            ),
        )
    gap("Signed terms and payment schedules are outside the action archive.")
