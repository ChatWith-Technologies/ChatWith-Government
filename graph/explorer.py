"""Local record search. The browser never needs an agency or database connection."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from investigations.bill_graph import LD203, _form

HOSTS = {"www.congress.gov", "lda.gov", "www.fec.gov", "docquery.fec.gov", "www.sec.gov"}
COMMITTEE_LIST = "https://github.com/unitedstates/congress-legislators/blob/main/committee-membership-current.yaml"
HOSTS.update({"clerk.house.gov", "www.senate.gov", "www.govinfo.gov", "www.usaspending.gov", "efdsearch.senate.gov",
              "disclosures-clerk.house.gov", "goldencopy.gleif.org"})
COMPANY_LINKS = {"sam","self_filed","sec_lei","official_pair"}
RELATIONS = COMPANY_LINKS | {"award_parent","seat", "contract", "grant", "assistance", "agency", "disclosure", "trip",
             "parent", "ultimate", "mention", "sponsor", "gift", "lobbyist", "link", "sec3", "sec4", "sec5"}
PAGE = 8


def _source(url):
    if url == COMMITTEE_LIST or re.fullmatch(r"https://sam\.gov/entity/[A-Z0-9]{12}/coreData",url):
        return url
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc not in HOSTS or "\\" in url or any(c.isspace() for c in url):
        raise ValueError("Unexpected source location")
    return url


def build_index(path, nodes, edges, *, info=None, proofs=None):
    """Build separately and publish only the complete index, never the working file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        scratch = Path(tmp) / "index.db"
        with closing(sqlite3.connect(scratch)) as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE meta(data TEXT);
                CREATE TABLE node(id TEXT PRIMARY KEY,kind TEXT NOT NULL,label TEXT NOT NULL,degree INTEGER DEFAULT 0);
                CREATE VIRTUAL TABLE words USING fts5(label, id, tokenize="unicode61 remove_diacritics 2");
                CREATE TABLE edge(a TEXT REFERENCES node(id),b TEXT REFERENCES node(id),rel TEXT,stamp TEXT,url TEXT,proof TEXT,
                                  PRIMARY KEY(a,b,rel),CHECK(a<>b)) WITHOUT ROWID;
            """)
            db.executemany("INSERT INTO node(id,kind,label) VALUES(?,?,?)", nodes)
            db.execute("INSERT INTO words(rowid,label,id) SELECT rowid,label,id FROM node")
            proof = proofs or {}
            db.executemany("INSERT INTO edge VALUES(?,?,?,?,?,?)",
                           ((a,b,r,d,_source(u),proof.get((a,b,r))) for a,b,r,d,u in edges))
            db.executescript("""
                CREATE INDEX incoming ON edge(b,a);
                UPDATE node SET degree=(SELECT count(*) FROM edge WHERE a=node.id)
                                     + (SELECT count(*) FROM edge WHERE b=node.id);
                CREATE VIEW directions AS
                SELECT a AS root,b AS other,rel,stamp,url,proof,1 AS outgoing FROM edge
                UNION ALL SELECT b,a,rel,stamp,url,proof,0 FROM edge;
            """)
            counts = dict(db.execute("SELECT kind,count(*) FROM node GROUP BY kind"))
            db.execute("INSERT INTO meta VALUES(?)", (json.dumps({**(info or {}), "counts": counts,
                        "links": db.execute("SELECT count(*) FROM edge").fetchone()[0]}),))
            db.commit()
        scratch.replace(path)


def import_snapshot(path, source):
    nodes, edges, proofs = {}, {}, {}
    identities = {}
    missing = 0
    def add(kind, key, label):
        uid = f"{kind}:{key}"
        if not key or not label or not label.strip():
            raise ValueError("Missing source identity")
        nodes.setdefault(uid, (uid,kind," ".join(label.split())))
        return uid

    def connect(a,b,rel,stamp,url,proof=None):
        nonlocal missing
        if not stamp or not url or a not in nodes or b not in nodes:
            missing += 1
            return
        if rel in COMPANY_LINKS:
            datetime.strptime(stamp,"%Y-%m-%d")
            for src,dst in ((a,b),(b,a)):
                key = (src,nodes[dst][1])
                if identities.setdefault(key,dst) != dst:
                    raise ValueError("Conflicting company identifiers")
        if proof:
            proofs.setdefault((a,b,rel),proof)
        edges.setdefault((a,b,rel), (a,b,rel,stamp,url))

    digest = hashlib.sha256()
    complete = False
    with Path(source).open("rb") as rows:
        first = next(rows, b"")
        digest.update(first)
        tag, checked = json.loads(first)
        if tag != "snapshot":
            raise ValueError("Missing snapshot date")
        datetime.fromisoformat(checked)
        for raw in rows:
            digest.update(raw)
            if complete:
                raise ValueError("Unexpected records after end")
            tag, *row = json.loads(raw)
            if tag == "end":
                complete = True
            elif tag == "member":
                key,name,state,chamber = row
                add("member", key, f"{name} · {state} {'Senate' if chamber == 'sen' else 'House'}")
            elif tag == "sponsor":
                key,title,date,url,name,bio = row
                bill = add("bill",key,key.upper()+" · "+(title or "Title unavailable"))
                connect(add("member",bio,name),bill,tag,date,url)
            elif tag == "mention":
                client,name,bill,uid,year,period = row
                connect(add("lobbying",client,name),"bill:"+bill,tag,
                        f"{year} {period.replace('_',' ')}",_form(uid,"filing"))
            elif tag == "lobbyist":
                client,key,name,uid,year,period = row
                connect(add("lobbyist",key,name),"lobbying:"+client,tag,
                        f"{year} {period.replace('_',' ')}",_form(uid,"filing"))
            elif tag == "link":
                client,pac,review,uid,date = row
                if review in LD203:
                    url = _form(uid,"contribution")
                elif review == "B_FEC_F1_SELF_FILED_STATE":
                    url = f"https://www.fec.gov/data/committee/{pac}/"
                else:
                    url = None
                if url and "lobbying:"+client in nodes:
                    connect("lobbying:"+client,add("pac",pac,pac),tag,date,url)
                else:
                    missing += 1
            elif tag == "gift":
                pac,name,bio,person,date,image = row
                if not str(image).isdigit():
                    missing += 1
                    continue
                key = add("pac",pac,name or pac)
                if nodes[key][2] == pac and name:
                    nodes[key] = (key,"pac",name)
                connect(key,add("member",bio,person),tag,date,f"https://docquery.fec.gov/cgi-bin/fecimg/?{image}")
            elif tag == "ticker":
                cik,name,ticker = row
                add("sec",cik,f"{name} · {ticker}")
            elif tag == "sec":
                cik,name,peer,other,date,form,accession = row
                if form not in ("3","4","5") or not re.fullmatch(r"\d{10}-\d\d-\d{6}",accession):
                    raise ValueError("Invalid SEC filing")
                connect(add("sec",cik,name),add("sec",peer,other),"sec"+form,date,
                        f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}.txt")
            elif tag == "seat":
                bio,name,key,committee,observed = row
                connect(add("member",bio,name),add("committee",key,committee),tag,observed,
                        COMMITTEE_LIST)
            elif tag == "award":
                year,uei,name,key,number,category,subtype,agency,date,url = row
                if not re.fullmatch("[A-Z0-9]{12}",uei) or category not in {"contract","assistance"}:
                    raise ValueError("Invalid award")
                grants = {"GRANT","PROJECT GRANT (B)","FORMULA GRANT (A)","BLOCK GRANT (A)"}
                rel = "grant" if category == "assistance" and subtype in grants else category
                # Group by printed agency label only. Keep award years and registrations separate.
                award_id = hashlib.sha256(f"{year}:{uei}:{key}".encode()).hexdigest()
                award = add("award",award_id,f"{number} \u00b7 {rel.title()} FY{year}")
                connect(add("recipient",uei,name),award,rel,date,url)
                if agency and agency.strip():
                    aid = hashlib.sha256(agency.encode()).hexdigest()
                    connect(add("agency",aid,agency),award,"agency",date,url)
            elif tag == "disclosure":
                bio,name,filing,line,ticker,action,date,filed,url = row
                verb = {"sale_partial":"partial sale","sale_full":"full sale",
                        "purchase":"purchase","exchange":"exchange"}[action]
                trade = add("trade",f"{filing}:{line}",f"{ticker} \u00b7 {verb}, filed {filed}, line {line}")
                connect(add("member",bio,name),trade,tag,date,url)
            elif tag == "trip":
                bio,name,filing,sponsor,date,url = row
                connect(add("member",bio,name),add("travel",filing,f"{sponsor} \u00b7 {date}"),tag,date,url)
            elif tag == "sam":
                uei,name,stamp,record = row
                if not re.fullmatch("[A-Z0-9]{12}",uei) or not record.isdigit():
                    raise ValueError("Invalid SAM record")
                connect("recipient:"+uei,add("sam",uei,name),tag,stamp,
                        f"https://sam.gov/entity/{uei}/coreData",f"SAM.gov bulk record {record}")
            elif tag == "award_parent":
                uei,parent,name,date,url = row
                if not re.fullmatch("[A-Z0-9]{12}",parent) or uei==parent:
                    raise ValueError("Invalid award parent")
                connect("recipient:"+uei,add("recipient",parent,name),tag,date,url)
            elif tag == "self_filed":
                client,registrant,name,reviewed,uid = row
                if (not re.fullmatch("[0-9]+:[0-9]+",client)
                        or client.split(":")[0] != registrant):
                    raise ValueError("Different registrant")
                connect("lobbying:"+client,add("registrant",registrant,name),tag,reviewed,
                        _form(uid,"filing"),"Reviewed self-filing with the same registrant ID")
            elif tag == "sec_lei":
                cik,issuer,lei,name,filed,key,observed,locator,sha = row
                if (not re.fullmatch("[1-9][0-9]{0,9}",cik)
                        or not re.fullmatch("[A-Z0-9]{18}[0-9]{2}",lei)
                        or int("".join(str(int(c,36)) for c in lei)) % 97 != 1
                        or not re.fullmatch("[0-9]{10}-[0-9]{2}-[0-9]{6}",key)
                        or not re.fullmatch(r"lei2\.zip:line:[0-9]+",locator)
                        or not re.fullmatch("[a-f0-9]{64}",sha)):
                    raise ValueError("Invalid SEC or GLEIF reference")
                datetime.strptime(observed,"%Y-%m-%d")
                url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{key.replace('-','')}/{key}-index.html"
                connect(add("sec",cik,issuer),add("lei",lei,name),tag,filed,url,
                        f"N-CEN registrant {issuer} | GLEIF {name} | checked {observed} | {locator} | SEC ZIP SHA-256 {sha}")
            elif tag == "official_pair":
                left,x,right,y,reviewed,url,key = row
                kinds = {"lda_client":"lobbying","uei":"recipient","lei":"lei","sec_cik":"sec"}
                if left == right or left not in kinds or right not in kinds or not key:
                    raise ValueError("Invalid reviewed pair")
                connect(kinds[left]+":"+x,kinds[right]+":"+y,tag,reviewed,url,"Reviewed pair "+key)
            elif tag == "parent_lead":
                child,name,parent,other,role,url,filename,line = row
                rel = {"IS_DIRECTLY_CONSOLIDATED_BY":"parent",
                       "IS_ULTIMATELY_CONSOLIDATED_BY":"ultimate"}[role]
                edition = datetime.strptime(filename[:8],"%Y%m%d").date().isoformat()
                if not str(line).isdigit() or not url.endswith("/"+filename+".zip"):
                    raise ValueError("Invalid GLEIF reference")
                connect(add("lei",child,name),add("lei",parent,other),rel,edition,f"{url}#row={line}")
            else:
                raise ValueError("Unknown record type")
    if not complete or not edges:
        raise ValueError("Incomplete source file")
    build_index(path,nodes.values(),edges.values(),proofs=proofs,info={"checked":checked,"sha256":digest.hexdigest(),
                                                         "omitted":missing})


def _open(path):
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def metadata(path):
    with _open(path) as db:
        return json.loads(db.execute("SELECT data FROM meta").fetchone()[0])


def search(path, query, kind="", offset=0):
    if not isinstance(query,str) or not 1 <= len(query.strip()) <= 120:
        raise ValueError("Enter a name or record ID.")
    # SEC files display ten digits, but the existing index stores integer CIKs.
    padded = re.fullmatch(r"(?:CIK[ :]+)?0+([1-9][0-9]{0,8})",query.strip(),re.I)
    if padded and kind in ("","sec","company") and len(query.strip().split()[-1].split(":")[-1]) == 10:
        query = "sec:"+padded[1]
    tokens = re.findall(r"[^\W_]+",query)
    if not tokens or len(tokens)>16:
        raise ValueError("Enter up to 16 words.")
    # Quote each token, ignoring query-language punctuation and preserving Unicode names.
    expr = " AND ".join(f'"{t}"*' for t in tokens)
    with _open(path) as db:
        return [dict(r) for r in db.execute("""
          SELECT n.* FROM words JOIN node n ON n.rowid=words.rowid
          WHERE words MATCH :expr AND (:kind='' OR n.kind=:kind OR
            (:kind='company' AND n.kind IN ('recipient','lobbying','sec','lei','sam','registrant')))
          ORDER BY n.id=:q COLLATE NOCASE DESC,
            substr(n.id,instr(n.id,':')+1)=:q COLLATE NOCASE DESC,
            n.label=:q COLLATE NOCASE DESC,
            instr(lower(n.label),lower(:q)||' · ')=1 DESC,
            instr(lower(n.label),lower(:q))=1 DESC,
            n.kind<>'bill' DESC, n.degree>0 DESC,
            (n.kind='sec' AND instr(n.label,' · ')>0) DESC,
            n.degree DESC,rank,n.id LIMIT 21 OFFSET :offset
        """,{"expr":expr,"kind":kind,"q":query.strip(),"offset":offset})]


def _edge(row):
    return {"proof":row["proof"] if "proof" in row.keys() else None,
            "peer":{k:row[k] for k in ("id","kind","label","degree")},
            "relation":row["rel"],"date":row["stamp"],"url":_source(row["url"]),
            "outgoing":bool(row["outgoing"])}


def neighbors(path, node_id, relation="", offset=0, contains=""):
    with _open(path) as db:
        center = db.execute("SELECT * FROM node WHERE id=?",(node_id,)).fetchone()
        if not center:
            raise ValueError("This record is absent from the local copy.")
        params = (node_id,contains.lower())
        clause = """ FROM directions d JOIN node n ON n.id=d.other
                    WHERE d.root=? AND instr(lower(n.label||' '||n.id),?)>0"""
        groups = dict(db.execute("SELECT rel,count(*)"+clause+" GROUP BY rel",params))
        rows = db.execute("SELECT d.*,n.*"+clause+""" AND (?='' OR rel=?)
          ORDER BY row_number() OVER (PARTITION BY rel ORDER BY n.degree DESC,n.label,n.id),
          rel,n.id LIMIT ? OFFSET ?""",(*params,relation,relation,PAGE,offset))
        # Always return direct identity evidence, independent of graph paging.
        company = db.execute("""SELECT d.*,n.* FROM directions d JOIN node n ON n.id=d.other
            WHERE d.root=? AND rel IN ('sam','self_filed','sec_lei','official_pair')
            ORDER BY rel,n.id""",(node_id,))
        return {"identifiers":[_edge(r) for r in company],
                "center":dict(center),"groups":groups,"edges":[_edge(r) for r in rows],
                "total":groups.get(relation,0) if relation else sum(groups.values()),"offset":offset}


def respond(path, body):
    def field(key, limit=120):
        value = body.get(key,"")
        if not isinstance(value,str) or len(value)>limit:
            raise ValueError("Invalid search field.")
        return value.strip()
    offset = body.get("offset",0)
    if type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Invalid page.")
    if field("action")=="search":
        results = search(path,field("query"),field("kind"),offset)
        return {"matches":results[:20],"more":len(results)>20}
    if field("action")=="neighbors":
        return neighbors(path,field("id"),field("relation"),offset,field("contains"))
    if field("action")=="path":
        return trace(path,field("id"),field("target"))
    if field("action")=="info":
        return metadata(path)
    raise ValueError("Select a record or search by name.")

def trace(path, start, end):
    """One shortest undirected route, at most three links. Report each source direction."""
    if start == end:
        raise ValueError("Choose two different records.")
    with _open(path) as db:
        ends = {n["id"]:dict(n) for n in db.execute("SELECT * FROM node WHERE id IN (?,?)",(start,end))}
        if len(ends)!=2:
            raise ValueError("A selected record is missing.")
        def adjacent(key):
            return {r[0] for r in db.execute("SELECT other FROM directions WHERE root=? AND rel NOT IN ('parent','ultimate')",(key,))}
        left, right = adjacent(start),adjacent(end)
        route = []
        if end in left:
            route = [start,end]
        elif left & right:
            route = [start,min(left & right),end]
        else:
            # Expand the smaller side only. Avoid enumerating every path in the graph.
            backwards = len(left)>len(right)
            front,goal = (right,left) if backwards else (left,right)
            for u in sorted(front):
                overlap = adjacent(u) & goal
                if overlap:
                    route = [start,u,min(overlap),end] if not backwards else [start,min(overlap),u,end]
                    break
        steps = []
        for a,b in zip(route,route[1:]):
            row = db.execute("""SELECT d.*,n.* FROM directions d JOIN node n ON n.id=d.other
                                WHERE d.root=? AND d.other=? AND d.rel NOT IN ('parent','ultimate') ORDER BY d.rel LIMIT 1""",(a,b)).fetchone()
            steps.append(_edge(row))
        return {"start":ends[start],"end":ends[end],"steps":steps}
