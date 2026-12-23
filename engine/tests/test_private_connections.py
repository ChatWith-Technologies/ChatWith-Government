"""Only synthetic public-role records. No agency access is needed to run these tests."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.server import create_server
from graph.explorer import import_snapshot, metadata, neighbors, respond, search, trace

UID="ec456789-1234-4321-8142-0123456789ab"


class PrivateExplorerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/"connections.sqlite"
        self.raw = self.root/"sample.jsonl"
        self.rows = [
            ["snapshot","2026-12-21T01:00:00"],
            ["member","A000001","A. Member","IL","rep"],
            ["sponsor","119-hr-1","Short bill","2025-01-10","https://www.congress.gov/bill/119th-congress/house-bill/1","A. Member","A000001"],
            ["mention","12:34","Sample Client","119-hr-1",UID,2025,"first_quarter"],
            ["lobbyist","12:34","98","Renée Smith",UID,2025,"first_quarter"],
            ["link","12:34","C00001234","C_NAME_ONLY",UID,"2026-01-02"],
            ["link","12:34","C00001235","A_LD203_PACNAME",UID,"2026-01-03"],
            ["gift","C00001235","Committee ABC","B000002","B. Member","2025-10-01","11111111"],
            ["ticker",4,"Sample", "EXM"],
            ["sec",4,"Sample",5,"Filers Inc","2025-01-01","4","0000000001-25-000002"],
            ["end"],
        ]
        self.build()

    def build(self):
        self.raw.write_text("".join(json.dumps(row)+"\n" for row in self.rows),encoding="utf8")
        import_snapshot(self.path, self.raw)

    def test_extended_snapshot_keeps_source_identities(self):
        source = "https://www.usaspending.gov/award/X/"
        award = ["award",2026,"000000000001","Sample Client","X","X1","assistance",
                 "PROJECT GRANT (B)","Agency","2026-01-01",source]
        self.rows[-1:-1] = [
            award, [*award[:1],2027,*award[2:7],"COOPERATIVE AGREEMENT",*award[8:]],
            ["seat","A000001","A. Member","SS01","Industry","2026-02-01"],
            ["disclosure","A000001","A. Member","house:2",1,"EXM","purchase",
             "2025-02-01","2025-02-12","https://disclosures-clerk.house.gov/1.pdf"],
            ["trip","A000001","A. Member","trip1","Sample Client","2025-03-01",
             "https://disclosures-clerk.house.gov/2.pdf"],
            ["parent_lead","A","Sample Client","B","Sample",
             "IS_DIRECTLY_CONSOLIDATED_BY","https://goldencopy.gleif.org/20260710.csv.zip",
             "20260710.csv",42],
        ]
        self.build()
        recipient = "recipient:000000000001"
        self.assertEqual(neighbors(self.path,recipient)["groups"],{"grant":1,"assistance":1})
        agency = search(self.path,"Agency","agency")[0]
        self.assertEqual(agency["degree"],2)
        self.assertEqual(len(trace(self.path,recipient,agency["id"])["steps"]),2)
        self.assertEqual(neighbors(self.path,"committee:SS01")["edges"][0]["date"],"2026-02-01")
        trade = search(self.path,"EXM","trade")[0]
        self.assertEqual(neighbors(self.path,trade["id"])["edges"][0]["peer"]["id"],"member:A000001")
        self.assertFalse(trace(self.path,trade["id"],"sec:4")["steps"])
        self.assertFalse(trace(self.path,"travel:trip1",recipient)["steps"])
        self.assertFalse(trace(self.path,"lei:A","lei:B")["steps"])
        lead = neighbors(self.path,"lei:B")["edges"][0]
        self.assertEqual(lead["date"],"2026-07-10")
        self.assertTrue(lead["url"].endswith("#row=42"))
        self.assertFalse(lead["outgoing"])

    def test_only_the_committee_list_is_allowed_on_github(self):
        self.rows[2][4] = "https://github.com/example/unrelated"
        with self.assertRaisesRegex(ValueError, "Unexpected source location"):
            self.build()

    def test_typed_identifiers_and_held_edges(self):
        lei = "984500CC699D4Q2C7E66"
        self.rows[-1:-1] = [
            ["sec_lei","2085091","Example",lei,"Example Corp","2026-01-15",
             "0000000001-26-000001","2026-12-01","lei2.zip:line:27","a"*64],
            ["parent_lead",lei,"Example","XYZ","Parent","IS_DIRECTLY_CONSOLIDATED_BY",
             "https://goldencopy.gleif.org/20260710.csv.zip","20260710.csv",3],
            ["self_filed","12:34","12","Sample Client","2026-02-01",UID],
            ["award",2026,"C114HTL5ADV7","Sample Client","X","X","contract","contract",
             "Agency","2026-01-06","https://www.usaspending.gov/award/X/"],
            ["sam","C114HTL5ADV7","Sample Client","2026-07-06","123"],
            ["award_parent","C114HTL5ADV7","FYHNA5WC8XD7","Parent","2026-01-06",
             "https://www.usaspending.gov/award/X/"],
        ]
        self.build()
        cik = search(self.path,"0002085091")[0]["id"]
        self.assertEqual(cik,"sec:2085091")
        self.assertEqual(trace(self.path,cik,"lei:"+lei)["steps"][0]["relation"],"sec_lei")
        self.assertFalse(trace(self.path,cik,"lei:XYZ")["steps"])
        proof = neighbors(self.path,"lei:"+lei,"parent")["identifiers"]
        self.assertEqual([e["peer"]["id"] for e in proof],[cik])
        self.assertIn("line:27",proof[0]["proof"])
        recipient = "recipient:C114HTL5ADV7"
        self.assertEqual([e["relation"] for e in neighbors(self.path,recipient)["identifiers"]],["sam"])
        self.assertFalse(trace(self.path,recipient,"lobbying:12:34")["steps"])
        self.assertEqual(neighbors(self.path,"lobbying:12:34")["identifiers"][0]["peer"]["id"],"registrant:12")
        first = metadata(self.path)
        self.rows.insert(-1,["self_filed","12:34","99","Sample Client","2026-02-01",UID])
        with self.assertRaisesRegex(ValueError,"Different registrant"):
            self.build()
        self.assertEqual(metadata(self.path),first)

    def test_search_identity(self):
        self.assertEqual(search(self.path,"renee sm")[0]["id"],"lobbyist:98")
        self.assertEqual(search(self.path,"EXM")[0]["id"],"sec:4")
        self.assertEqual(search(self.path,"119-hr-1")[0]["id"],"bill:119-hr-1")
        self.assertEqual(search(self.path,"Sample","lobbying")[0]["id"],"lobbying:12:34")
        self.assertEqual(search(self.path,"C00001234"),[])
        self.assertEqual(metadata(self.path)["omitted"],1)

    def test_path_has_direction_and_limits(self):
        direct = trace(self.path,"sec:5","sec:4")["steps"]
        self.assertEqual(len(direct),1)
        self.assertEqual(direct[0]["relation"],"sec4")
        self.assertFalse(direct[0]["outgoing"])
        steps = trace(self.path,"lobbyist:98","member:B000002")["steps"]
        self.assertEqual([e["relation"] for e in steps],["lobbyist","link","gift"])
        self.assertIn("/contribution/",steps[1]["url"])
        self.assertTrue(steps[-1]["url"].endswith("?11111111"))
        self.assertEqual(len(trace(self.path,"member:A000001","lobbying:12:34")["steps"]),2)
        self.assertFalse(trace(self.path,"member:A000001","member:B000002")["steps"])
        self.assertFalse(trace(self.path,"member:A000001","sec:4")["steps"])
        with self.assertRaises(ValueError):
            trace(self.path,"sec:4","sec:4")

    def test_filters_paging_and_bad_input(self):
        result=neighbors(self.path,"lobbying:12:34","mention")
        self.assertEqual(result["total"],1)
        self.assertEqual(result["groups"]["link"],1)
        self.assertFalse(neighbors(self.path,"lobbying:12:34",offset=8)["edges"])
        for payload in [{"action":"search","query":"*!"},{"action":"search","offset":-1},{"action":"neighbors","id":"none"}]:
            with self.assertRaises(ValueError):
                respond(self.path,payload)

    def test_invalid_input_cannot_replace_good_index(self):
        before=metadata(self.path)
        self.rows[2][4]="https://example.invalid/record"
        with self.assertRaises(ValueError):
            self.build()
        self.rows.pop()
        with self.assertRaises(ValueError):
            self.build()
        self.assertEqual(before,metadata(self.path))

    def test_form_one_and_absent_filing(self):
        self.rows[6][3:5]=["B_FEC_F1_SELF_FILED_STATE",None]
        self.rows[3][4]=None
        self.build()
        r=neighbors(self.path,"lobbying:12:34")
        self.assertNotIn("mention",r["groups"])
        self.assertIn("https://www.fec.gov/data/committee/C00001235/",[e["url"] for e in r["edges"]])

    def test_browser_endpoint_requires_local_request(self):
        server,_=create_server(host="127.0.0.1",port=0,data_dir=self.root)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base=f"http://127.0.0.1:{server.server_port}"
        with urlopen(base+"/explore",timeout=5) as res:
            self.assertIn("connect-src 'self'",res.headers["Content-Security-Policy"])
            self.assertIn(server.csrf_token,res.read().decode())
        headers={"Origin":base,"Content-Type":"application/json"}
        def post():
            return urlopen(Request(base+"/api/local/explore",data=b'{"action":"search","query":"Sample"}',headers=headers),timeout=5)
        with self.assertRaises(HTTPError) as denied:
            post()
        denied.exception.close()
        self.assertEqual(denied.exception.code,403)
        headers["X-ChatWith-CSRF"]=server.csrf_token
        with post() as response:
            self.assertEqual(len(json.load(response)["matches"]),2)
        self.path.unlink()
        with self.assertRaises(HTTPError) as missing:
            post()
        missing.exception.close()
        self.assertEqual(missing.exception.code,503)
