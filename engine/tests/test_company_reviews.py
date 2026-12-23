"""The human review ledger is local, source-specific and independent of paths."""
from contextlib import closing
import hashlib
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from graph.company_reviews import StaleDecision, prepare, respond
from graph.explorer import build_index, trace

A, B = "recipient:FYHNA5WC8XD7", "lobbying:11:12"


def fixture(root,variant=None):
    name = "Example Company"
    nodes = [(A,"recipient",name),(B,"lobbying",name),("lobbying:12:12","lobbying",name),
             ("sec:123","sec","Example SEC"),("lei:abc","lei","Example Legal"),
             ("pac:C123","pac","Example PAC"),("member:one","member","Sample")]
    edges = [(B,"pac:C123","link","2026-01-02","https://www.fec.gov/committee/"),
             ("pac:C123","member:one","gift","2025-03-04","https://docquery.fec.gov/gift/"),
             ("sec:123","lei:abc","sec_lei","2026-02-03","https://www.sec.gov/file")]
    build_index(root/"connections.sqlite",nodes,edges,info={"sha256":"b"*64,"checked":"2026-12-21T12:00:00","omitted":0})
    rows = [["snapshot","2026-12-21T12:00:00"]]
    for client in ("11:12","12:12"):
        rows.append(["candidate",A.split(":")[1],variant or name,client,name,2026,"a"*64,
                     "20261219",2,"125.43","ID1","Example agency","2026-03-01",
                     "https://www.usaspending.gov/award/ID1/","Example firm",
                     "df43feb5-5b87-40ad-ba35-628f383b54f4",2026,"first_quarter","119-hr-1"])
    rows.append(["end"])
    (root/"company-candidates.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
    prepare(root)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)
        self.key = self.call("list")["items"][0]["id"]
        self.case = self.call("case",id=self.key)

    def call(self,action,**values):
        return respond(self.root,{"action":action,**values})

    def decide(self,status,version=0):
        return self.call("decide",id=self.key,status=status,version=version,
                         note="Private <note>",snapshot=self.case["snapshot"])

    def test_separate_pairs_reversible_and_unmerged(self):
        graph = self.root/"connections.sqlite"
        digest = hashlib.sha256(graph.read_bytes()).hexdigest()
        self.assertEqual(self.call("list",record=A)["counts"]["pending"],2)
        self.assertEqual(self.case["right"]["committees"][0]["total"],1)
        self.decide("approved")
        self.assertEqual(self.call("related",id=A)["matches"][0]["peer"],B)
        self.assertEqual(self.call("related",id=B)["matches"][0]["peer"],A)
        self.assertFalse(trace(graph,A,B)["steps"])
        self.assertEqual(self.call("list",status="pending")["counts"]["pending"],1)
        with self.assertRaises(StaleDecision):
            self.decide("rejected",1)
        self.decide("pending",1)
        self.decide("rejected",2)
        self.assertFalse(self.call("related",id=A)["matches"])
        self.assertEqual(self.call("list",status="rejected",query="Example firm")["counts"]["rejected"],1)
        history = self.call("case",id=self.key)["history"]
        self.assertEqual([r["status"] for r in history],["rejected","pending","approved"])
        self.assertEqual(history[-1]["note"],"Private <note>")
        self.assertEqual(digest,hashlib.sha256(graph.read_bytes()).hexdigest())
        with self.assertRaises(sqlite3.OperationalError):
            prepare(self.root)
        self.assertEqual(self.call("case",id=self.key)["version"],3)

    def test_printed_name_can_differ_from_graph_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fixture(folder,variant="EXAMPLE COMPANY, Inc.")
            case = respond(folder,{"action":"case","id":self.key})
            self.assertEqual(case["left"]["center"]["label"],"EXAMPLE COMPANY, Inc.")
            self.assertEqual(case["left"]["graphLabel"],"Example Company")
            self.assertEqual(case["left"]["center"]["id"],A)

    def test_concurrent_write_is_not_silent(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(self.decide,s) for s in ("approved","rejected")]
        self.assertEqual(sum(isinstance(f.exception(),StaleDecision) for f in results),1)
        self.assertEqual(len(self.call("case",id=self.key)["history"]),1)

    def test_manual_and_stale_data(self):
        self.assertEqual(self.key,self.call("add",a=B,b=A)["id"])
        self.assertIsNone(self.call("add",a="sec:123",b=B)["evidence"])
        for a,b in [("sec:123","lei:abc"),("member:one",B),(B,B),("missing",B)]:
            with self.assertRaises(ValueError):
                self.call("add",a=a,b=b)
        with self.assertRaises(StaleDecision):
            self.call("decide",id=self.key,status="approved",version=0,snapshot="wrong")
        with self.assertRaises(ValueError):
            self.decide("merged")
        with closing(sqlite3.connect(self.root/"connections.sqlite")) as db, db:
            db.execute("UPDATE meta SET data=?", (json.dumps({"sha256":"changed"}),))
        with self.assertRaisesRegex(ValueError,"another snapshot"):
            self.decide("approved")
