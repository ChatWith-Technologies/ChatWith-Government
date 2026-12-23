"""Private working decisions. Never modify the source index or its path finder."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from graph.explorer import _source, metadata, neighbors
from investigations.bill_graph import _form

KINDS = {"recipient", "lobbying", "sam", "registrant", "sec", "lei"}
STATES = ("pending", "approved", "rejected")
DB = "company-reviews.sqlite"


class StaleDecision(ValueError):
    pass


def _key(a, b):
    return hashlib.sha256(json.dumps(sorted([a,b])).encode()).hexdigest()


def _graph(path):
    digest = metadata(path).get("sha256")
    if not digest:
        raise ValueError("Build a dated connection index before preparing reviews.")
    return digest


def _candidate(row):
    (tag,uei,name,client,company,year,edition,file_date,awards,amount,award,agency,
     action,url,firm,uid,filing_year,period,bill) = row
    filing = _form(uid,"filing")
    if (tag!="candidate" or not filing or not url.startswith("https://www.usaspending.gov/award/")
            or not re.fullmatch("[A-Z0-9]{12}",uei) or not re.fullmatch("[0-9]+:[0-9]+",client)
            or not re.fullmatch("[a-f0-9]{64}",edition) or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?",amount)):
        raise ValueError("Incomplete candidate evidence")
    a,b = "recipient:"+uei,"lobbying:"+client
    evidence = dict(year=year,edition=edition,fileDate=datetime.strptime(file_date,"%Y%m%d").date().isoformat(),
                    awards=awards,amount=amount,award=award,agency=agency,action=action,
                    url=_source(url),firm=firm,filing=filing,period=f"{filing_year} {period.replace('_',' ')}",bill=bill)
    return (_key(a,b),a,b,name,company,json.dumps(evidence))


def prepare(folder):
    """Create once in a fresh folder. Never overwrite decisions on a refresh."""
    folder = Path(folder)
    graph = folder/"connections.sqlite"
    digest = _graph(graph)
    raw = (folder/"company-candidates.jsonl").read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8-sig").splitlines()]
    if len(rows)<2 or rows[0][0]!="snapshot" or rows[-1]!=["end"]:
        raise ValueError("Incomplete comparison export")
    checked = datetime.fromisoformat(rows[0][1]).isoformat()
    pairs = [_candidate(r) for r in rows[1:-1]]
    with closing(sqlite3.connect(graph.resolve().as_uri()+"?mode=ro",uri=True)) as src:
        names = dict(src.execute("SELECT id,label FROM node WHERE kind IN ('recipient','lobbying')"))
        for _,a,b,left,right,_ in pairs:
            # The graph keeps the first observed spelling. A selected fiscal year or
            # filing can print a different name for the exact same source ID.
            if a not in names or b not in names:
                raise ValueError("An endpoint is absent. Refresh both exports together.")
            if not all(isinstance(n,str) and n.strip() for n in (left,right)):
                raise ValueError("Missing printed source name.")
    with closing(sqlite3.connect(folder/DB)) as db:
        # All schema creation and inserts roll back together, even on duplicate pairs.
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE snapshot(graph TEXT, export TEXT, checked TEXT);
        CREATE TABLE item(id TEXT PRIMARY KEY,a TEXT NOT NULL,b TEXT NOT NULL,
          lhs TEXT NOT NULL,rhs TEXT NOT NULL,evidence TEXT,
          status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
          version INTEGER NOT NULL DEFAULT 0,CHECK(a<>b));
        CREATE INDEX left_record ON item(a);
        CREATE INDEX right_record ON item(b);
        CREATE TABLE event(item TEXT NOT NULL,version INTEGER NOT NULL,
          status TEXT NOT NULL,note TEXT NOT NULL,stamp TEXT NOT NULL,PRIMARY KEY(item,version));
        """)
        db.execute("INSERT INTO snapshot VALUES(?,?,?)",(digest,hashlib.sha256(raw).hexdigest(),checked))
        db.executemany("INSERT INTO item(id,a,b,lhs,rhs,evidence) VALUES(?,?,?,?,?,?)",pairs)
        db.commit()
    return len(pairs)


def _field(body,k,n=120):
    value = body.get(k,"")
    if not isinstance(value,str) or len(value)>n or "\0" in value:
        raise ValueError("Invalid review field")
    return value.strip()


def _list(db,body):
    status = _field(body,"status") or "pending"
    offset = body.get("offset",0)
    if status not in STATES or type(offset)!=int or not 0<=offset<=1000000:
        raise ValueError("Invalid queue selection")
    record = _field(body,"record")
    q = _field(body,"query").lower()
    where = """ FROM item WHERE (?='' OR a=? OR b=?)
        AND instr(lower(lhs||' '||rhs||' '||a||' '||b||' '||coalesce(json_extract(evidence,'$.firm'),'')),?)>0"""
    args = (record,record,record,q)
    counts = dict(db.execute("SELECT status,count(*)"+where+" GROUP BY status",args))
    items = db.execute("""SELECT id,a,b,lhs,rhs,status,version,json_extract(evidence,'$.firm') firm"""
                       +where+" AND status=? ORDER BY lhs COLLATE NOCASE,rhs,firm,a,b LIMIT 20 OFFSET ?",
                       (*args,status,offset))
    return {"counts":{s:counts.get(s,0) for s in STATES},"items":[dict(i) for i in items]}


def _side(db,graph,key,record,printed):
    side = neighbors(graph,record)
    if side["center"]["label"]!=" ".join(printed.split()):
        side["graphLabel"] = side["center"]["label"]
        side["center"]["label"] = printed
    side["other"] = dict(db.execute("""SELECT status,count(*) FROM item
        WHERE (a=? OR b=?) AND id<>? GROUP BY status""",(record,record,key)))
    # Show the committee and its filing separately. Do not attribute its gifts
    # to the client (or to an unverified recipient on the other side).
    if side["groups"].get("link"):
        side["committees"] = []
        for link in neighbors(graph, record, "link")["edges"]:
            gifts = neighbors(graph,link["peer"]["id"],"gift")
            side["committees"].append({"link":link,"gifts":gifts["edges"][:3],"total":gifts["total"]})
    return side


def _case(db,graph,key):
    row = db.execute("SELECT * FROM item WHERE id=?",(key,)).fetchone()
    if row is None:
        raise ValueError("This comparison is unavailable.")
    history = db.execute("SELECT version,status,note,stamp FROM event WHERE item=? ORDER BY version DESC",(key,))
    return {"id":key,"status":row["status"],"version":row["version"],
            "left":_side(db,graph,key,row["a"],row["lhs"]),"right":_side(db,graph,key,row["b"],row["rhs"]),
            "evidence":json.loads(row["evidence"]) if row["evidence"] else None,
            "history":[dict(r) for r in history]}


def _add(db,graph,body):
    a,b = _field(body,"a"),_field(body,"b")
    left,right = neighbors(graph,a),neighbors(graph,b)
    k,j = left["center"]["kind"],right["center"]["kind"]
    if k not in KINDS or j not in KINDS or k==j:
        raise ValueError("Select company records from two different sources.")
    if any(e["peer"]["id"]==b for e in left["identifiers"]):
        raise ValueError("These records already have a direct ID match. Check it on the map.")
    key = _key(a,b)
    db.execute("""INSERT INTO item(id,a,b,lhs,rhs) VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
               (key,a,b,left["center"]["label"],right["center"]["label"]))
    return key


def _decide(db,key,body):
    status = _field(body,"status")
    note = _field(body,"note",1500)
    version = body.get("version")
    if status not in STATES or type(version)!=int or not 0<=version<1000000:
        raise ValueError("Invalid decision.")
    change = db.execute("""UPDATE item SET status=?,version=version+1 WHERE id=? AND version=?
        AND ((status='pending' AND ?<>'pending') OR (status<>'pending' AND ?='pending'))""",
        (status,key,version,status,status))
    if change.rowcount!=1:
        raise StaleDecision("This match changed. Reload it to see the latest decision.")
    db.execute("INSERT INTO event VALUES(?,?,?,?,?)",
               (key,version+1,status,note,datetime.now(timezone.utc).isoformat()))


def respond(folder,body):
    folder = Path(folder)
    graph = folder/"connections.sqlite"
    action = _field(body,"action")
    key = _field(body,"id")
    if not (folder/DB).is_file():
        raise ValueError("No review queue in this folder. Open the private company workspace.")
    with closing(sqlite3.connect((folder/DB).resolve().as_uri()+"?mode=rw",uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if action in ("add","decide") else "BEGIN")
        digest,export,checked = db.execute("SELECT * FROM snapshot").fetchone()
        if digest!=_graph(graph):
            raise ValueError("These reviews belong to another snapshot. Open the matching folder.")
        if action=="list":
            return _list(db,body)
        if action=="related":
            rows = db.execute("""SELECT id,CASE WHEN a=? THEN rhs ELSE lhs END AS label,
                CASE WHEN a=? THEN b ELSE a END AS peer FROM item
                WHERE (a=? OR b=?) AND status='approved' ORDER BY label,id""",(key,)*4)
            return {"matches":[dict(r) for r in rows]}
        if action in ("case","add","decide"):
            if action=="add":
                key = _add(db,graph,body)
            elif action=="decide":
                if _field(body,"snapshot") != export:
                    raise StaleDecision("The evidence changed. Reload before deciding.")
                _decide(db,key,body)
            result = _case(db,graph,key)
            db.commit()
            return {**result,"snapshot":export,"checked":checked}
        raise ValueError("Unknown review action.")
