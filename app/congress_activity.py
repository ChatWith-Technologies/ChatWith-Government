"""Scope congressional context to local case evidence, including on pin requests."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, replace

from app.bill_label import bill_label
from graph import explorer
from investigations.bill_graph import _form

BASE = 1_000_000_000
GROUPS = {
    "legislation": ("bill", "step"),
    "committees": ("seat",),
    "hearings": ("meeting", "print"),
    "votes": ("vote",),
}


@dataclass(frozen=True)
class Route:
    uid: str
    reason: str
    proof: tuple
    bill: str = ""
    bio: str = ""
    name: str = ""
    lead: bool = False
    position: str = ""
    native: str = ""


class Congress:
    def __init__(self, db, index, activity, ids, body):
        self.db = db
        self.paths = {}
        self.filings = defaultdict(list)
        self.bills = {}
        self.people = {}
        self.checked = ""
        self.focus = body.get("bill", "")
        member = body.get("member", "")
        if self.focus != "":
            bill_label(self.focus)
        if not index.is_file():
            if self.focus:
                raise ValueError("Congressional index unavailable.")
            return
        db.execute("ATTACH DATABASE ? AS law", (index.resolve().as_uri() + "?mode=ro",))
        meta = json.loads(db.execute("SELECT data FROM law.meta").fetchone()[0])
        if meta["activity"] != hashlib.sha256(activity.encode()).hexdigest():
            raise ValueError("Open the congressional index for this activity snapshot.")
        self.checked = meta["checked"]
        # Exact client, filing UUID and retained content. A registrant alone cannot qualify.
        for uid in sorted(ids):
            if not uid.startswith("lobbying:"):
                continue
            for num, form, digest, bill in db.execute(
                """SELECT h.rowid,m.filing,m.digest,m.bill
                 FROM main.event h JOIN law.mention m ON m.uid=h.a
                   AND m.filing=json_extract(h.raw,'$[4]') AND m.digest=json_extract(h.raw,'$[11]')
                 WHERE h.a=? AND h.kind='lda' AND EXISTS(SELECT 1 FROM law.measure z WHERE z.bill=m.bill) ORDER BY h.stamp DESC,h.rowid,m.bill""",
                (uid,),
            ):
                self.filings[num].append(bill)
                self.bills.setdefault(
                    bill,
                    Route(
                        uid,
                        "Lobbying filing mentions " + bill_label(bill),
                        (
                            ("Filing", form),
                            ("Client", uid),
                            ("Filing SHA-256", digest),
                            ("Filing link", _form(form, "filing")),
                        ),
                        bill,
                    ),
                )
        for bill, path in self.bills.items():
            include = not member and (not self.focus or self.focus == bill)
            for num, kind, raw in db.execute(
                """SELECT id,kind,raw FROM law.measure JOIN law.event USING(id)
                WHERE bill=? ORDER BY id""",
                (bill,),
            ):
                if kind == "bill":
                    b = json.loads(raw)
                    if b[6]:
                        sponsor = replace(
                            path,
                            bio=b[6],
                            name=b[7] or b[6],
                            reason=path.reason + " / sponsor",
                            proof=path.proof
                            + (("Sponsor on", bill), ("Bill XML SHA-256", b[5])),
                        )
                        self.people.setdefault(b[6], sponsor)
                        if include:
                            self.paths[num] = sponsor
                if include:
                    self.paths.setdefault(num, path)
        self.members(ids, member, body.get("leads", True) is True)
        # Only the derived IDs can enter the SQL union. No case material is written to a source.
        db.execute("CREATE TEMP TABLE scoped(id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO scoped VALUES(?)", ((n,) for n in self.paths))
        db.execute("CREATE TEMP TABLE reports(id INTEGER PRIMARY KEY)")
        if self.focus:
            db.executemany(
                "INSERT INTO reports VALUES(?)",
                ((n,) for n, refs in self.filings.items() if self.focus in refs),
            )

    def members(self, ids, member, leads):
        # One checkable path per event. Prefer a committee contribution or
        # sponsorship to a tentative issuer match, independent of page order.
        for uid in sorted(ids):
            if not (uid.startswith("pac:") or (leads and uid.startswith("sec:"))):
                continue
            for (raw,) in self.db.execute(
                "SELECT raw FROM activity.event WHERE a=? ORDER BY stamp DESC,rowid",
                (uid,),
            ):
                r = json.loads(raw)
                lead = r[0] == "ptr"
                bio, name = r[8:10] if lead else r[10:12]
                if not bio or bio in self.people:
                    continue
                if lead:
                    proof = (
                        ("Filing", r[5]),
                        ("Stock line", r[4]),
                        ("Ticker", r[13]),
                        ("Filing SHA-256", r[16]),
                    )
                else:
                    proof = (
                        ("PAC", r[1]),
                        ("Receiving committee", r[7]),
                        ("Cycle", r[4]),
                        ("Contribution row", r[5]),
                        ("Match basis", r[12]),
                    )
                self.people[bio] = Route(
                    uid,
                    "Ticker lead / filer" if lead else "Contribution / campaign link",
                    proof,
                    bio=bio,
                    name=name or bio,
                    lead=lead,
                )
        if self.focus:
            if member in self.people and self.focus in self.bills:
                person = self.people[member]
                filing = self.bills[self.focus]
                for num, pos, native in self.db.execute(
                    """SELECT p.id,p.position,p.native FROM law.person p
                       JOIN law.measure b USING(id) WHERE bio=? AND bill=?""",
                    (member, self.focus),
                ):
                    self.paths[num] = replace(
                        person,
                        position=pos or "",
                        native=native or "",
                        proof=person.proof
                        + (
                            ("Selected measure", self.focus),
                            ("Bill linked through", filing.uid),
                        )
                        + filing.proof,
                    )
            return
        for bio, path in self.people.items():
            if member and bio != member:
                continue
            sql = (
                """SELECT id,kind,raw,position,native FROM law.person JOIN law.event USING(id)
                WHERE bio=?"""
                + ("" if member else " AND kind='seat'")
                + " ORDER BY id"
            )
            for num, kind, raw, pos, native in self.db.execute(sql, (bio,)):
                self.paths[num] = replace(path, position=pos or "", native=native or "")
                if kind == "seat" and member:
                    seat = json.loads(raw)
                    route = replace(
                        path,
                        reason=path.reason + " / current roster",
                        proof=path.proof
                        + (
                            ("Roster code", seat[1]),
                            ("Roster observed", seat[2]),
                            ("Committee", seat[3]),
                        ),
                    )
                    for (hearing,) in self.db.execute(
                        "SELECT id FROM law.hearing WHERE code=?", (seat[1],)
                    ):
                        self.paths.setdefault(hearing, route)

    def receipt(self, ref, ids, route=None):
        num = -ref - BASE
        if num not in self.paths:
            raise ValueError("Record outside this case.")
        path = route or self.paths[num]
        stamp, raw = self.db.execute(
            "SELECT stamp,raw FROM law.event WHERE id=?", (num,)
        ).fetchone()
        r = json.loads(raw)
        kind = r[0]
        details = list(path.proof)

        def add(*pairs):
            details.extend((k, str(v)) for k, v in pairs if v is not None and v != "")

        add(
            ("Member", path.name),
            ("Bioguide ID", path.bio),
            ("Congress", 119),
            ("Source date", r[2]),
        )
        role = path.reason
        if path.bio:
            role += " / " + path.name
        summary = ""
        link = ""
        if kind in ("bill", "step"):
            link = r[1]
            b = (
                r
                if kind == "bill"
                else json.loads(
                    self.db.execute(
                        """SELECT raw FROM law.measure JOIN law.event USING(id)
                WHERE bill=? AND kind='bill'""",
                        (link,),
                    ).fetchone()[0]
                )
            )
            source, when = (
                ("Legislation", "Introduced")
                if kind == "bill"
                else ("Bill action", "Action date")
            )
            url = b[4]
            title = bill_label(link) + " / " + (r[3] or "Title unavailable")
            add(
                ("Bill", link),
                ("Title", b[3]),
                ("Sponsor", b[7]),
                ("Sponsor ID", b[6]),
                ("XML SHA-256", b[5]),
            )
            if kind == "step":
                add(
                    ("Action number", r[4]),
                    ("Action type", r[5]),
                    ("Source", r[6]),
                    ("Location", r[7]),
                )
            else:
                summary = "Sponsor / " + (b[7] or "Unlisted")
            limit = "A bill reference does not show the client's position or the effect of lobbying."
        elif kind == "seat":
            source, when = "Committee assignment", "Roster observed"
            title = r[5] + " / " + r[3]
            summary = r[6] or "Listed member"
            url = explorer.COMMITTEE_LIST
            add(("Committee code", r[1]), ("Reported role", r[6]))
            limit = "The date shows when the roster was checked. The start date and earlier membership are unknown."
        elif kind == "vote":
            (
                _,
                edition,
                _,
                link,
                chamber,
                session,
                roll,
                question,
                result,
                url,
                digest,
                text,
            ) = r
            source, when = chamber.title() + " roll call", "Vote date"
            title = (
                (bill_label(link) + " / " if link else "")
                + (question or text or "Roll call")
                + " / "
                + (result or "Result unavailable")
            )
            summary = (
                path.name + " / " + path.position if path.position else "Chamber result"
            ) + f" / Session {session}, roll {roll}"
            add(
                ("Question", text),
                ("Bill", link),
                ("Session", session),
                ("Roll", roll),
                ("Position", path.position),
                ("Source member ID", path.native),
                ("Edition", edition),
                ("XML SHA-256", digest),
            )
            limit = "Read the exact question. A procedural or amendment vote does not show a vote on final passage."
        elif kind == "meeting":
            (
                _,
                event,
                _,
                title,
                chamber,
                source,
                status,
                bills,
                codes,
                names,
                checked,
                digest,
            ) = r
            when = "Calendar date"
            summary = (
                (status or "Status unknown") + " / " + ", ".join(dict.fromkeys(names))
            )
            if path.bill in (bills or []):
                link = path.bill
            url = (
                f"https://www.congress.gov/event/119th-congress/{chamber}-event/{event}"
                if chamber in ("house", "senate")
                else ""
            )
            add(
                ("Event", event),
                ("Chamber", chamber),
                ("Status", status),
                ("Bills listed", ", ".join(bills or [])),
                ("Committee codes", ", ".join(codes or [])),
                ("Observed", checked),
                ("SHA-256", digest),
            )
            limit = (
                "The calendar does not confirm the event took place or who attended."
            )
        else:
            _, package, _, title, url, days, names, codes, digest = r
            source, when = "Hearing transcript", "Date issued"
            summary = "Hearing dates / " + (", ".join(days or []) or "Unknown")
            add(
                ("Package", package),
                ("Committee names", ", ".join(names or [])),
                ("Committee codes", ", ".join(codes or [])),
                ("SHA-256", digest),
            )
            limit = "The issue date is separate from the hearing dates. A committee match does not confirm attendance."
        if path.bio:
            add(("Member link", role))
            role = "Member context via " + role
            limit += " Member context alone does not connect this event to the company."
        if path.lead:
            limit += " The issuer is a ticker lead only."
        if not stamp:
            limit = "Check the date against the source. " + limit
        identifiers = [path.uid]
        if self.focus and path.bio and self.bills[self.focus].uid != path.uid:
            identifiers.append(self.bills[self.focus].uid)
            add(("Measure linked through", ids[identifiers[1]]))
        add(("Record detail", summary))
        key = hashlib.sha256(
            json.dumps([r, stamp, details, role, summary, identifiers]).encode()
        ).hexdigest()
        add(("Source checked", self.checked[:10]))
        return {
            "id": ref,
            "key": key,
            "kind": kind,
            "source": source,
            "date": stamp,
            "dateLabel": when,
            "title": title or "Untitled event",
            "summary": summary,
            "role": role,
            "company": ids[path.uid],
            "identifiers": identifiers,
            "amount": "",
            "detail": details,
            "limit": limit,
            "url": explorer._source(url) if url else "",
            "amendment": False,
            "superseded": False,
            "member": path.bio,
            "memberName": path.name,
            "bill": link if link in self.bills else "",
            "contextOnly": path.lead,
        }
