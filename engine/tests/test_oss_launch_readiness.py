"""Regression tests for ChatWith Government cold-start launch-readiness fixes."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.case_files import CaseFiles
from app.server import _extract_ask_bill_id, create_server, get_csrf_token
from app.ui_template import render_app_html
from app.workspace_state import LocalAppState
from engine.tests.test_oss_unified_workstation import _make_mock_live_api
from graph.live_adapter import GRAPHABLE_KINDS, LiveExplorerAdapter
from investigations.real_workflows import run_bill_to_lobbying_investigation
from research.engine import AutonomousInvestigationEngine
from research.llm import LLMConfig, LocalOpenAIClient
from sources.live_api import LiveCongressApiClient, canonicalize_entity_id, canonicalize_entity_kind

OFFICIAL_APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def _start_irs_mock_server() -> tuple[ThreadingHTTPServer, str, list[str], dict[str, str]]:
    """Real loopback HTTP server returning raw upstream irs990_ein: payloads, reciprocal/multiple grants, and mixed-state bill edges."""
    requests_seen: list[str] = []
    mutable_state: dict[str, str] = {
        "grant_a_to_b_1_state": "verified",
        "grant_a_to_b_1_claim": "BAYLOR UNIVERSITY reported $209,156 grant to COLORADO STATE UNIVERSITY",
        "grant_a_to_b_1_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
    }

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: object) -> None:
            return

        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            requests_seen.append(self.path)

            if parsed.path == "/api/v1/search":
                q_val = (qs.get("q") or [""])[0]
                if "zeroresultquery" in q_val.lower():
                    self._send(200, {"data": {"results": []}})
                    return
                if "missingresultsquery" in q_val.lower():
                    self._send(200, {"data": {}})
                    return
                if "nullresultsquery" in q_val.lower():
                    self._send(200, {"data": {"results": None}})
                    return
                if "idonlyquery" in q_val.lower():
                    self._send(200, {"data": {"results": [{"id": "ein:741159753", "label": "BAYLOR UNIVERSITY"}]}})
                    return
                self._send(
                    200,
                    {
                        "data": {
                            "results": [
                                {
                                    "entity_id": "irs990_ein:741159753",
                                    "kind": "irs990_ein",
                                    "label": "BAYLOR UNIVERSITY",
                                    "subtitle": "IRS Exempt Organization · EIN 741159753",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                }
                            ]
                        }
                    },
                )
                return

            if parsed.path == "/api/v1/entities/ein:741159753":
                self._send(
                    200,
                    {
                        "data": {
                            "entity_id": "irs990_ein:741159753",
                            "kind": "irs_org",
                            "label": "BAYLOR UNIVERSITY",
                            "record": {"legal_name": "BAYLOR UNIVERSITY"},
                            "released_panels": ["irs_bmf"],
                            "held_panels": [],
                        }
                    },
                )
                return

            if parsed.path == "/api/v1/entities/ein:846000551":
                self._send(
                    200,
                    {
                        "data": {
                            "entity_id": "irs990_ein:846000551",
                            "kind": "irs_org",
                            "label": "COLORADO STATE UNIVERSITY",
                            "record": {"legal_name": "COLORADO STATE UNIVERSITY"},
                            "released_panels": ["irs_bmf"],
                            "held_panels": [],
                        }
                    },
                )
                return

            if parsed.path == "/api/v1/entities/ein:999888777":
                self._send(
                    200,
                    {
                        "data": {
                            "entity_id": "irs990_ein:999888777",
                            "kind": "irs_org",
                            "label": "MOUNTAIN WATER RESEARCH LAB",
                            "record": {"legal_name": "MOUNTAIN WATER RESEARCH LAB"},
                            "released_panels": ["irs_bmf"],
                            "held_panels": [],
                        }
                    },
                )
                return

            if parsed.path in (
                "/api/v1/entities/bill:119-hr-1968",
                "/api/v1/entities/bill:119-hr-9001",
                "/api/v1/entities/bill:119-hr-9002",
                "/api/v1/entities/bill:119-hr-9003",
                "/api/v1/entities/bill:119-hr-9004",
                "/api/v1/entities/bill:119-hr-9005",
                "/api/v1/entities/bill:119-hr-9007",
                "/api/v1/entities/bill:119-hr-9008",
                "/api/v1/entities/bill:119-hr-9009",
                "/api/v1/entities/bill:119-hr-9010",
            ):
                bid_part = parsed.path.rsplit("/", 1)[-1]
                self._send(
                    200,
                    {
                        "data": {
                            "entity_id": bid_part,
                            "kind": "bill",
                            "label": f"{bid_part.upper()}: Test Bill",
                            "record": {"counts": {"lobbying_clients": 2, "linked_lobbying_pacs": 1}},
                            "released_panels": ["facts", "lobbying"],
                            "held_panels": [],
                        }
                    },
                )
                return

            if parsed.path == "/api/v1/graph/neighborhood":
                eid = (qs.get("id") or [""])[0]
                if eid == "ein:741159753":
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {
                                    "id": "irs990_ein:741159753",
                                    "kind": "irs_org",
                                    "label": "BAYLOR UNIVERSITY",
                                },
                                "nodes": [
                                    {"id": "irs990_ein:741159753", "kind": "irs_org", "label": "BAYLOR UNIVERSITY"},
                                    {"id": "irs990_ein:846000551", "kind": "irs_org", "label": "COLORADO STATE UNIVERSITY"},
                                    {"id": "irs990_party_mention:acme-vendor", "kind": "irs990_party_mention", "label": "ACME CAMPUS SERVICES"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "grant-a-to-b-1",
                                        "source": "irs990_ein:741159753",
                                        "target": "irs990_ein:846000551",
                                        "type": "GRANTED_TO",
                                        "hop": 1,
                                        "state": mutable_state["grant_a_to_b_1_state"],
                                        "connection_what": mutable_state["grant_a_to_b_1_claim"],
                                        "connection_when": "2025-04-08",
                                        "source_url": mutable_state["grant_a_to_b_1_url"],
                                        "conclusion_scope": "Documents IRS Form 990 Schedule I grant disclosure only.",
                                    },
                                    {
                                        "edge_id": "grant-a-to-b-2",
                                        "source": "irs990_ein:741159753",
                                        "target": "irs990_ein:846000551",
                                        "type": "GRANTED_TO",
                                        "hop": 1,
                                        "state": "verified",
                                        "connection_what": "BAYLOR UNIVERSITY reported $45,000 second grant to COLORADO STATE UNIVERSITY",
                                        "connection_when": "2025-06-15",
                                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "conclusion_scope": "Documents IRS Form 990 Schedule I grant disclosure only.",
                                    },
                                    {
                                        "edge_id": "grant-b-to-a-1",
                                        "source": "irs990_ein:846000551",
                                        "target": "irs990_ein:741159753",
                                        "type": "GRANTED_TO",
                                        "hop": 1,
                                        "state": "verified",
                                        "connection_what": "COLORADO STATE UNIVERSITY reported $75,000 reciprocal grant to BAYLOR UNIVERSITY",
                                        "connection_when": "2025-07-01",
                                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "conclusion_scope": "Documents IRS Form 990 Schedule I grant disclosure only.",
                                    },
                                    {
                                        "edge_id": "schedl-1",
                                        "source": "irs990_ein:741159753",
                                        "target": "irs990_party_mention:acme-vendor",
                                        "type": "SCHEDULE_L_TXN",
                                        "hop": 1,
                                        "state": "verified",
                                        "connection_what": "Schedule L business transaction reported with ACME CAMPUS SERVICES",
                                        "connection_when": "2025-04-08",
                                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "conclusion_scope": "Documents IRS Form 990 Schedule L disclosure only.",
                                    },
                                ],
                                "stats": {"truncated": False, "depth_completed": 1},
                            }
                        },
                    )
                    return
                if eid == "ein:846000551":
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {
                                    "id": "irs990_ein:846000551",
                                    "kind": "irs_org",
                                    "label": "COLORADO STATE UNIVERSITY",
                                },
                                "nodes": [
                                    {"id": "irs990_ein:846000551", "kind": "irs_org", "label": "COLORADO STATE UNIVERSITY"},
                                    {"id": "irs990_ein:999888777", "kind": "irs_org", "label": "MOUNTAIN WATER RESEARCH LAB"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "grant-hop2-1",
                                        "source": "irs990_ein:846000551",
                                        "target": "irs990_ein:999888777",
                                        "type": "GRANTED_TO",
                                        "hop": 1,
                                        "state": "verified",
                                        "connection_what": "COLORADO STATE UNIVERSITY reported grant to MOUNTAIN WATER RESEARCH LAB",
                                        "connection_when": "2025-05-01",
                                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "conclusion_scope": "Documents IRS Form 990 Schedule I grant disclosure only.",
                                    }
                                ],
                                "stats": {"truncated": False, "depth_completed": 1},
                            }
                        },
                    )
                    return
                if eid == "ein:999888777":
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {"id": "irs990_ein:999888777", "kind": "irs_org", "label": "MOUNTAIN WATER RESEARCH LAB"},
                                "nodes": [
                                    {"id": "irs990_ein:999888777", "kind": "irs_org", "label": "MOUNTAIN WATER RESEARCH LAB"},
                                    {"id": "irs990_ein:111222333", "kind": "irs_org", "label": "ALPINE BASIN CONSERVANCY"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "grant-hop3-1",
                                        "source": "irs990_ein:999888777",
                                        "target": "irs990_ein:111222333",
                                        "type": "GRANTED_TO",
                                        "hop": 1,
                                        "state": "verified",
                                        "connection_what": "MOUNTAIN WATER RESEARCH LAB reported grant to ALPINE BASIN CONSERVANCY",
                                        "connection_when": "2025-08-01",
                                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "conclusion_scope": "Documents IRS Form 990 Schedule I grant disclosure only.",
                                    }
                                ],
                                "stats": {"truncated": False, "depth_completed": 1},
                            }
                        },
                    )
                    return
                if eid == "bill:119-hr-9001":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Missing edges"}}})
                    return
                if eid == "bill:119-hr-9002":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Null edges"}, "edges": None}})
                    return
                if eid == "bill:119-hr-9003":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Invalid edges"}, "edges": "unknown"}})
                    return
                if eid == "bill:119-hr-9004":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Empty edges"}, "nodes": [], "edges": []}})
                    return
                if eid == "bill:119-hr-9005":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Malformed edge entries"}, "nodes": [], "edges": ["not-a-dict", {"bad": 1}]}})
                    return
                if eid == "bill:119-hr-9007":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Null nodes"}, "nodes": None, "edges": []}})
                    return
                if eid == "bill:119-hr-9008":
                    self._send(200, {"data": {"center": {"id": eid, "kind": "bill", "label": "Non-string edge endpoints"}, "nodes": [], "edges": [{"source": ["a"], "target": {"id": "b"}, "type": "LOBBIED_ON"}]}})
                    return
                if eid == "bill:119-hr-9009":
                    # Wrong-bill attribution test: center claims bill:119-hr-9009, but edge points to bill:119-hr-2
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": "Bill 9009"},
                                "nodes": [],
                                "edges": [
                                    {
                                        "edge_id": "wrong-bill-edge",
                                        "source": "lobbying:1:1",
                                        "target": "bill:119-hr-2",
                                        "type": "LOBBIED_ON",
                                        "hop": 1,
                                        "state": "verified",
                                        "connection_what": "Unrelated filing citing bill:119-hr-2",
                                        "connection_when": "2025-03-01",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Belongs to another bill.",
                                    }
                                ],
                            }
                        },
                    )
                    return
                if eid == "bill:119-hr-9010":
                    # Excluded/rejected/disproved consistency test + excluded path test
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": "Bill 9010"},
                                "nodes": [
                                    {"id": eid, "kind": "bill", "label": "Bill 9010"},
                                    {"id": "lobbying:7:7", "kind": "lobbying", "label": "DISPROVED CLIENT"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "e-excl-1",
                                        "source": "lobbying:7:7",
                                        "target": eid,
                                        "type": "LOBBIED_ON",
                                        "hop": 1,
                                        "state": "excluded",
                                        "connection_what": "Excluded link",
                                        "connection_when": "2025-03-01",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Excluded.",
                                    },
                                    {
                                        "edge_id": "e-rej-2",
                                        "source": "lobbying:7:7",
                                        "target": eid,
                                        "type": "LOBBIED_ON",
                                        "hop": 1,
                                        "state": "rejected",
                                        "connection_what": "Rejected link",
                                        "connection_when": "2025-03-02",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Rejected.",
                                    },
                                    {
                                        "edge_id": "e-disp-3",
                                        "source": "lobbying:7:7",
                                        "target": eid,
                                        "type": "LOBBIED_ON",
                                        "hop": 1,
                                        "state": "disproved",
                                        "connection_what": "Disproved link",
                                        "connection_when": "2025-03-03",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Disproved.",
                                    },
                                ],
                            }
                        },
                    )
                    return
                if eid == "lobbying:7:7":
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {"id": eid, "kind": "lobbying", "label": "DISPROVED CLIENT"},
                                "nodes": [
                                    {"id": eid, "kind": "lobbying", "label": "DISPROVED CLIENT"},
                                    {"id": "bill:119-hr-9010", "kind": "bill", "label": "Bill 9010"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "e-excl-1",
                                        "source": eid,
                                        "target": "bill:119-hr-9010",
                                        "type": "LOBBIED_ON",
                                        "hop": 1,
                                        "state": "excluded",
                                        "connection_what": "Excluded link",
                                        "connection_when": "2025-03-01",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Excluded.",
                                    }
                                ],
                            }
                        },
                    )
                    return
                if eid == "bill:119-hr-9006":
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": "Multi-hop excluded hop1"},
                                "nodes": [
                                    {"id": eid, "kind": "bill", "label": "Bill 9006"},
                                    {"id": "lobbying:9:9", "kind": "lobbying", "label": "INTERMEDIATE CLIENT"},
                                    {"id": "pac:C00009999", "kind": "pac", "label": "LINKED PAC"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "hop1-excluded",
                                        "source": "lobbying:9:9",
                                        "target": eid,
                                        "type": "LOBBIED_ON",
                                        "hop": 1,
                                        "state": "excluded",
                                        "connection_what": "Excluded first hop",
                                        "connection_when": "2025-03-01",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Excluded.",
                                    },
                                    {
                                        "edge_id": "hop2-verified",
                                        "source": "lobbying:9:9",
                                        "target": "pac:C00009999",
                                        "type": "RELATED_ORG",
                                        "hop": 2,
                                        "state": "verified",
                                        "connection_what": "Verified second hop",
                                        "connection_when": "2025-03-02",
                                        "source_url": "https://www.fec.gov/data/committee/C00009999/",
                                        "conclusion_scope": "Verified hop 2.",
                                    },
                                ],
                                "stats": {"truncated": False, "depth_completed": 2},
                            }
                        },
                    )
                    return
                if eid == "bill:119-hr-1968":
                    self._send(
                        200,
                        {
                            "data": {
                                "center": {"id": "bill:119-hr-1968", "kind": "bill", "label": "119-HR-1968"},
                                "nodes": [
                                    {"id": "bill:119-hr-1968", "kind": "bill", "label": "119-HR-1968"},
                                    {"id": "lobbying:1:1", "kind": "lobbying", "label": "VERIFIED CLIENT"},
                                    {"id": "lobbying:2:2", "kind": "lobbying", "label": "POSSIBLE CLIENT"},
                                    {"id": "lobbying:3:3", "kind": "lobbying", "label": "EXCLUDED CLIENT"},
                                ],
                                "edges": [
                                    {
                                        "edge_id": "e-excl",
                                        "source": "lobbying:3:3",
                                        "target": "bill:119-hr-1968",
                                        "type": "LOBBIED_ON",
                                        "state": "excluded",
                                        "connection_what": "EXCLUDED CLIENT disproved link",
                                        "connection_when": "2025-03-10",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Excluded after review.",
                                    },
                                    {
                                        "edge_id": "e-poss",
                                        "source": "lobbying:2:2",
                                        "target": "bill:119-hr-1968",
                                        "type": "LOBBIED_ON",
                                        "state": "possible",
                                        "connection_what": "POSSIBLE CLIENT unverified name match",
                                        "connection_when": "2025-03-11",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Possible match only; not verified.",
                                    },
                                    {
                                        "edge_id": "e-ver",
                                        "source": "lobbying:1:1",
                                        "target": "bill:119-hr-1968",
                                        "type": "LOBBIED_ON",
                                        "state": "verified",
                                        "connection_what": "VERIFIED CLIENT filed LD-2 citing 119-HR-1968",
                                        "connection_when": "2025-03-12",
                                        "source_url": "https://lda.senate.gov/system/public/",
                                        "conclusion_scope": "Filing record only; does not establish influence.",
                                    },
                                ],
                                "stats": {"truncated": False, "depth_completed": 1},
                            }
                        },
                    )
                    return

            self._send(404, {"error": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", requests_seen, mutable_state


class LaunchReadinessTests(unittest.TestCase):
    def test_real_client_ein_normalization_multihop_path_and_reciprocal_grants(self) -> None:
        self.assertIn("ein", GRAPHABLE_KINDS)
        self.assertEqual(canonicalize_entity_id("irs990_ein:741159753"), "ein:741159753")
        self.assertEqual(canonicalize_entity_kind("irs990_party_mention"), "party")
        self.assertNotEqual(canonicalize_entity_kind("irs990_party_mention"), "lobbying")

        mock_srv, mock_base, reqs_seen, mutable_state = _start_irs_mock_server()
        try:
            client = LiveCongressApiClient(
                base_url=mock_base,
                api_key="test-multihop",
                offline=False,
                allow_loopback=True,
                allow_insecure_http_auth=True,
            )
            # 1. Direct LiveCongressApiClient methods normalize responses without mock overrides
            s_resp = client.search("Baylor")
            self.assertEqual(s_resp["data"]["data"]["results"][0]["entity_id"], "ein:741159753")
            self.assertEqual(s_resp["data"]["data"]["results"][0]["kind"], "ein")

            e_resp = client.get_entity("irs990_ein:741159753")
            self.assertEqual(e_resp["data"]["data"]["entity_id"], "ein:741159753")
            self.assertEqual(e_resp["data"]["data"]["kind"], "ein")

            g_resp = client.get_graph_neighborhood("irs990_ein:741159753", depth=1)
            g_inner = g_resp["data"]["data"]
            self.assertEqual(g_inner["center"]["id"], "ein:741159753")
            self.assertEqual(g_inner["center"]["kind"], "ein")
            self.assertTrue(all(not n["id"].startswith("irs990_ein:") for n in g_inner["nodes"]))
            party_node = next(n for n in g_inner["nodes"] if n["id"] == "irs990_party_mention:acme-vendor")
            self.assertEqual(party_node["kind"], "party")

            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                adapter = LiveExplorerAdapter(client, td_path)

                # 2. Adapter search + neighbors + multi-hop + path with irs990_ein: target
                sr = adapter.search("Baylor")
                self.assertEqual(sr["matches"][0]["id"], "ein:741159753")
                self.assertIsNotNone(adapter.get_cached_node("ein:741159753"))
                self.assertIsNotNone(adapter.get_cached_node("irs990_ein:741159753"))

                res = adapter.neighbors("irs990_ein:741159753", depth=1)
                self.assertEqual(res["center"]["id"], "ein:741159753")
                # All 3 distinct grants (two A->B + one reciprocal B->A) + 1 Schedule L preserved
                self.assertEqual(res["groups"], {"grant": 3, "schedule_l": 1})
                sched_l = next(e for e in res["edges"] if e["relation"] == "schedule_l")
                self.assertEqual(sched_l["peer"]["kind"], "party")

                # 3. Verify reciprocal, multiple, and ambiguous grants
                with self.assertRaises(ValueError):
                    adapter.verify_edge("ein:741159753", "ein:846000551", "grant")
                with self.assertRaises(ValueError):
                    adapter.verify_edge("ein:741159753", "ein:846000551", "grant", outgoing=True)

                v_ab1 = adapter.verify_edge("ein:741159753", "ein:846000551", "grant", outgoing=True, edge_id="grant-a-to-b-1")
                self.assertEqual(v_ab1["edge_id"], "grant-a-to-b-1")
                self.assertTrue(v_ab1["outgoing"])
                self.assertEqual(v_ab1["source_node"]["id"], "ein:741159753")
                self.assertEqual(v_ab1["target_node"]["id"], "ein:846000551")

                v_ab2 = adapter.verify_edge("ein:741159753", "ein:846000551", "grant", outgoing=True, edge_id="grant-a-to-b-2")
                self.assertEqual(v_ab2["edge_id"], "grant-a-to-b-2")
                self.assertIn("$45,000", v_ab2["claim"])

                v_ba1 = adapter.verify_edge("ein:741159753", "ein:846000551", "grant", outgoing=False, edge_id="grant-b-to-a-1")
                self.assertEqual(v_ba1["edge_id"], "grant-b-to-a-1")
                self.assertFalse(v_ba1["outgoing"])
                self.assertEqual(v_ba1["source_node"]["id"], "ein:846000551")
                self.assertEqual(v_ba1["target_node"]["id"], "ein:741159753")

                # 4. Saving reciprocal + multiple grants into CaseFiles preserves all 3, and pinning the same grant from opposite ends deduplicates to 1
                cases = CaseFiles(td_path, live_explorer=adapter)
                created = cases.respond({"action": "create", "name": "Grant Direction Audit"})
                cid = created["id"]
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "ein:741159753", "peer": "ein:846000551", "relation": "grant", "outgoing": True, "edge_id": "grant-a-to-b-1"})
                # Pinning the EXACT same grant (grant-a-to-b-1) from the recipient side must NOT duplicate!
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "ein:846000551", "peer": "ein:741159753", "relation": "grant", "outgoing": False, "edge_id": "grant-a-to-b-1"})
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "ein:741159753", "peer": "ein:846000551", "relation": "grant", "outgoing": True, "edge_id": "grant-a-to-b-2"})
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "ein:741159753", "peer": "ein:846000551", "relation": "grant", "outgoing": False, "edge_id": "grant-b-to-a-1"})
                opened = cases.respond({"action": "open", "case": cid})
                pins = [it for it in opened["entries"] if it["kind"] == "pin"]
                self.assertEqual(len(pins), 3)
                saved_by_eid = {p["data"]["edge"]["edge_id"]: p["data"] for p in pins}
                self.assertEqual(saved_by_eid["grant-a-to-b-1"]["source_node"]["id"], "ein:741159753")
                self.assertEqual(saved_by_eid["grant-b-to-a-1"]["source_node"]["id"], "ein:846000551")

                # 5. Depth-2 and Depth-3 multi-hop preserve ALL 3 original Baylor/CSU grants plus hop-2 & hop-3 edges
                for target_depth in (2, 3):
                    mh = client.get_graph_multi_hop("ein:741159753", depth=target_depth, limit=100)
                    mh_eids = {e.get("edge_id") for e in mh["data"]["data"]["edges"]}
                    self.assertTrue({"grant-a-to-b-1", "grant-a-to-b-2", "grant-b-to-a-1", "grant-hop2-1"}.issubset(mh_eids))
                    if target_depth == 3:
                        self.assertIn("grant-hop3-1", mh_eids)

                res2 = adapter.neighbors("ein:741159753", depth=2)
                self.assertEqual(res2["depth"], 2)
                self.assertIn("ein:999888777", {e["peer"]["id"] for e in res2["edges"]})

                # R8-P2-1: Explore depth=3 MUST return third-hop connection `grant-hop3-1` with explicit 3-hop chain!
                res3 = adapter.neighbors("ein:741159753", depth=3)
                self.assertEqual(res3["depth"], 3)
                res3_by_eid = {e.get("edge_id"): e for e in res3["edges"]}
                self.assertIn("grant-hop3-1", res3_by_eid)
                self.assertFalse(res3_by_eid["grant-hop3-1"]["is_direct"])
                self.assertEqual(res3_by_eid["grant-hop3-1"]["hop"], 3)
                self.assertEqual(len(res3_by_eid["grant-hop3-1"]["chain"]), 3)

                # 6. Excluded & possible connections cannot support checked findings in CaseFiles evidence board
                adapter.neighbors("bill:119-hr-1968", depth=1)
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "bill:119-hr-1968", "peer": "lobbying:3:3", "relation": "mention", "outgoing": False, "edge_id": "e-excl"})
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "bill:119-hr-1968", "peer": "lobbying:2:2", "relation": "mention", "outgoing": False, "edge_id": "e-poss"})
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "bill:119-hr-1968", "peer": "lobbying:1:1", "relation": "mention", "outgoing": False, "edge_id": "e-ver"})
                opened2 = cases.respond({"action": "open", "case": cid})
                pin_key_by_eid = {
                    it["data"]["edge"]["edge_id"]: it["key"]
                    for it in opened2["entries"]
                    if it["kind"] == "pin" and it["data"]["edge"].get("edge_id")
                }
                for disallowed_eid in ("e-excl", "e-poss"):
                    with self.assertRaises(ValueError):
                        cases.respond(
                            {
                                "action": "saveFinding",
                                "case": cid,
                                "title": "Should be rejected",
                                "status": "checked",
                                "sources": [{"kind": "pin", "id": pin_key_by_eid[disallowed_eid], "role": "supports"}],
                            }
                        )
                # Verified edge supporting a checked finding succeeds, even alongside an excluded edge cited as context/challenge
                saved_finding = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid,
                        "title": "Verified lobbying filing",
                        "status": "checked",
                        "sources": [
                            {"kind": "pin", "id": pin_key_by_eid["e-ver"], "role": "supports"},
                            {"kind": "pin", "id": pin_key_by_eid["e-excl"], "role": "challenges"},
                        ],
                    }
                )
                self.assertTrue(saved_finding.get("id"))

                # 7. Missing/null/invalid `edges` or `nodes: null` or non-string endpoints fail closed (missing != 0); explicit empty list succeeds
                for bad_bid in ("bill:119-hr-9001", "bill:119-hr-9002", "bill:119-hr-9003", "bill:119-hr-9005", "bill:119-hr-9007", "bill:119-hr-9008"):
                    bad_nbr = client.get_graph_neighborhood(bad_bid, depth=1)
                    self.assertEqual(bad_nbr["status"], "invalid_payload")
                    bad_inv = run_bill_to_lobbying_investigation(bad_bid, allow_live=True, allow_demo=False, api_client=client)
                    self.assertEqual(bad_inv["status"], "invalid_payload")
                    self.assertIsNone(bad_inv["counts"])
                ok_empty = client.get_graph_neighborhood("bill:119-hr-9004", depth=1)
                self.assertEqual(ok_empty["status"], "ok")
                self.assertEqual(ok_empty["data"]["data"]["edges"], [])

                # 7a. Wrong-bill attribution rejected & disproved/rejected/excluded unified as excluded
                wrong_bill_inv = run_bill_to_lobbying_investigation("bill:119-hr-9009", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(wrong_bill_inv["verified_edges"], [])
                self.assertEqual(wrong_bill_inv["counts"]["rejected_unrelated_edges"], 1)

                excl_inv = run_bill_to_lobbying_investigation("bill:119-hr-9010", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(len(excl_inv["excluded_edges"]), 3)
                self.assertEqual(excl_inv["uncertain_edges"], [])

                # Find-a-path carries combined evidence_state='excluded' when a step is excluded
                excl_path = adapter.path("bill:119-hr-9010", "lobbying:7:7")
                self.assertEqual(len(excl_path["steps"]), 1)
                self.assertEqual(excl_path["evidence_state"], "excluded")

                # 7b. Multi-hop path with excluded hop-1 and verified hop-2 MUST inherit 'excluded' (never 'verified')
                mh_excl = adapter.neighbors("bill:119-hr-9006", depth=2)
                hop2_edge = next(e for e in mh_excl["edges"] if e["peer"]["id"] == "pac:C00009999")
                self.assertFalse(hop2_edge["is_direct"])
                self.assertEqual(hop2_edge["evidence_state"], "excluded")

                # 7c. Changing claim/URL (even while still verified!) AND changing state to excluded MUST reconcile on re-save
                #     WITHOUT manual prior refresh (fresh fetch occurs), preserve previous_receipts, downgrade checked findings, and bump version
                grant_pin_key = next(
                    it["key"]
                    for it in opened["entries"]
                    if it["kind"] == "pin" and it["data"]["edge"].get("edge_id") == "grant-a-to-b-1"
                )
                checked_grant_finding = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid,
                        "title": "Baylor grant of $209,156 to CSU",
                        "status": "checked",
                        "sources": [{"kind": "pin", "id": grant_pin_key, "role": "supports"}],
                    }
                )
                # Mutate claim amount while remaining verified — re-save directly (no manual neighbors() call!)
                mutable_state["grant_a_to_b_1_claim"] = "BAYLOR UNIVERSITY reported $10 corrected grant to COLORADO STATE UNIVERSITY"
                fetches_before = len(reqs_seen)
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "ein:741159753", "peer": "ein:846000551", "relation": "grant", "outgoing": True, "edge_id": "grant-a-to-b-1"})
                self.assertGreater(len(reqs_seen), fetches_before, "re-save must fetch fresh live evidence")
                board_claim_chg = cases.respond({"action": "board", "case": cid})
                affected_claim = next(f for f in board_claim_chg["findings"] if f["id"] == checked_grant_finding["id"])
                self.assertEqual(affected_claim["status"], "draft")
                self.assertTrue(affected_claim.get("needs_review"))
                self.assertGreater(affected_claim["version"], checked_grant_finding["version"])

                # Re-check finding after review, then flip upstream state to excluded and re-save directly
                rechecked = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid,
                        "id": checked_grant_finding["id"],
                        "version": affected_claim["version"],
                        "title": "Baylor grant of $10 to CSU",
                        "status": "checked",
                        "sources": [{"kind": "pin", "id": grant_pin_key, "role": "supports"}],
                    }
                )
                mutable_state["grant_a_to_b_1_state"] = "excluded"
                cases.respond({"action": "save", "case": cid, "kind": "pin", "id": "ein:741159753", "peer": "ein:846000551", "relation": "grant", "outgoing": True, "edge_id": "grant-a-to-b-1"})
                reopened = cases.respond({"action": "open", "case": cid})
                updated_pin = next(it for it in reopened["entries"] if it["key"] == grant_pin_key)
                self.assertEqual(updated_pin["data"]["edge"]["evidence_state"], "excluded")
                self.assertGreaterEqual(len(updated_pin["data"].get("previous_receipts") or []), 2)
                board_after = cases.respond({"action": "board", "case": cid})
                affected = next(f for f in board_after["findings"] if f["id"] == checked_grant_finding["id"])
                self.assertEqual(affected["status"], "draft")
                self.assertTrue(affected.get("needs_review"))
                self.assertGreater(affected["version"], rechecked["version"])
                with self.assertRaises(ValueError):
                    cases.respond(
                        {
                            "action": "saveFinding",
                            "case": cid,
                            "title": "Attempt to cite now-excluded grant",
                            "status": "checked",
                            "sources": [{"kind": "pin", "id": grant_pin_key, "role": "supports"}],
                        }
                    )

                # 7c2. Legacy pin upgrade reconciliation:
                #      (a) missing-edge_id single-edge legacy token with matching direction upgrades in-place (grant-b-to-a-1 is the ONLY CSU->Baylor grant)
                #      (b) explicit-edge_id legacy token with matching direction upgrades in-place even when sibling edges exist
                from app import case_board as _cb

                leg_case = cases.respond({"action": "create", "name": "Legacy Upgrade Audit"})
                lcid = leg_case["id"]
                leg_tok_no_id = _cb.pin_token("ein:846000551", "ein:741159753", "grant")
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "legacy-missing-id-pin",
                            lcid,
                            "pin",
                            leg_tok_no_id,
                            json.dumps(
                                {
                                    "center": {"id": "ein:846000551", "kind": "ein", "label": "CSU"},
                                    "edge": {
                                        "peer": {"id": "ein:741159753", "kind": "ein", "label": "BAYLOR"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Old CSU grant amount before correction",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "date": "2025-07-01",
                                        "limit": "Documents IRS Form 990 Schedule I grant disclosure only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                leg_f_noid = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": lcid,
                        "title": "Finding citing legacy missing-ID pin",
                        "status": "checked",
                        "sources": [{"kind": "pin", "id": "legacy-missing-id-pin", "role": "supports"}],
                    }
                )
                cases.respond({"action": "save", "case": lcid, "kind": "pin", "id": "ein:846000551", "peer": "ein:741159753", "relation": "grant", "outgoing": True, "edge_id": "grant-b-to-a-1"})
                leg_opened_noid = cases.respond({"action": "open", "case": lcid})
                noid_pins = [it for it in leg_opened_noid["entries"] if it["kind"] == "pin"]
                self.assertEqual(len(noid_pins), 1)
                self.assertEqual(noid_pins[0]["key"], "legacy-missing-id-pin")
                self.assertEqual(noid_pins[0]["data"]["edge"]["edge_id"], "grant-b-to-a-1")
                self.assertTrue(noid_pins[0]["data"].get("previous_receipts"))
                noid_board = cases.respond({"action": "board", "case": lcid})
                noid_f = next(f for f in noid_board["findings"] if f["id"] == leg_f_noid["id"])
                self.assertEqual(noid_f["status"], "draft")
                self.assertTrue(noid_f.get("needs_review"))

                leg_case2 = cases.respond({"action": "create", "name": "Legacy Explicit ID Upgrade"})
                lcid2 = leg_case2["id"]
                leg_tok = _cb.pin_token("bill:119-hr-9010", "lobbying:7:7", "mention")
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "legacy-upgrade-pin-id",
                            lcid2,
                            "pin",
                            leg_tok,
                            json.dumps(
                                {
                                    "center": {"id": "bill:119-hr-9010", "kind": "bill", "label": "Bill 9010"},
                                    "edge": {
                                        "edge_id": "e-excl-1",
                                        "peer": {"id": "lobbying:7:7", "kind": "lobbying", "label": "Lobbying 7"},
                                        "outgoing": False,
                                        "relation": "mention",
                                        "evidence_state": "verified",
                                        "claim": "Old verified receipt before exclusion",
                                        "url": "https://lda.senate.gov/system/public/",
                                        "date": "2025-03-01",
                                        "limit": "Filing record only; does not establish influence.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    # Historical checked finding saved BEFORE e-excl-1 was excluded in live_conflict
                    fdb.execute(
                        "INSERT INTO finding VALUES(?,?,?,?,?)",
                        (
                            "legacy-finding-excl-id",
                            lcid2,
                            1,
                            "2026-12-20T00:00:00Z",
                            json.dumps(
                                {
                                    "title": "Finding citing legacy verified pin",
                                    "date": "2025-03-01",
                                    "status": "checked",
                                    "notes": "",
                                    "sources": [
                                        {
                                            "id": "legacy-upgrade-pin-id",
                                            "kind": "pin",
                                            "role": "supports",
                                            "locator": "",
                                        }
                                    ],
                                }
                            ),
                        ),
                    )
                    fdb.commit()
                leg_finding = {"id": "legacy-finding-excl-id"}
                # Re-save the now-excluded edge: must reconcile in-place (1 pin, same ID, upgraded token, downgraded finding!)
                cases.respond({"action": "save", "case": lcid2, "kind": "pin", "id": "bill:119-hr-9010", "peer": "lobbying:7:7", "relation": "mention", "outgoing": False, "edge_id": "e-excl-1"})
                leg_opened = cases.respond({"action": "open", "case": lcid2})
                leg_pins = [it for it in leg_opened["entries"] if it["kind"] == "pin"]
                self.assertEqual(len(leg_pins), 1)
                self.assertEqual(leg_pins[0]["key"], "legacy-upgrade-pin-id")
                self.assertEqual(leg_pins[0]["data"]["edge"]["evidence_state"], "excluded")
                self.assertTrue(leg_pins[0]["data"].get("previous_receipts"))
                leg_board = cases.respond({"action": "board", "case": lcid2})
                leg_f = next(f for f in leg_board["findings"] if f["id"] == leg_finding["id"])
                self.assertEqual(leg_f["status"], "draft")
                self.assertTrue(leg_f.get("needs_review"))

                # 7d. Legacy live_edge cache entry with pending_review is revalidated to 'possible' and rejected as support
                with closing(sqlite3.connect(adapter.cache_path)) as cdb:
                    cdb.execute(
                        "INSERT INTO live_edge(root, peer, relation, payload, checked_at) VALUES(?,?,?,?,?)",
                        (
                            "ein:741159753",
                            "ein:555444333",
                            "grant",
                            json.dumps(
                                {
                                    "edge_id": "legacy-pending-1",
                                    "peer": {"id": "ein:555444333", "kind": "ein", "label": "LEGACY ORG", "degree": 1},
                                    "source_node": {"id": "ein:741159753", "kind": "ein", "label": "BAYLOR UNIVERSITY", "degree": 1},
                                    "target_node": {"id": "ein:555444333", "kind": "ein", "label": "LEGACY ORG", "degree": 1},
                                    "relation": "grant",
                                    "date": "2025-01-01",
                                    "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "outgoing": True,
                                    "is_direct": True,
                                    "hop": 1,
                                    "claim": "Legacy cached pending review grant",
                                    "limit": "Pending review.",
                                    "evidence_state": "pending_review",
                                }
                            ),
                            "2026-12-25T18:00:00Z",
                        ),
                    )
                    cdb.commit()
                legacy_edge = adapter.get_cached_direct_edge("ein:741159753", "ein:555444333", "grant")
                self.assertIsNotNone(legacy_edge)
                self.assertEqual(legacy_edge["evidence_state"], "possible")
                # Also verify case_board rejects any already-saved pin carrying pending_review
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "legacy-pin-row",
                            cid,
                            "pin",
                            "ein:741159753->ein:555444333|grant|legacy-pending-1",
                            json.dumps({"center": {"id": "ein:741159753"}, "edge": {"evidence_state": "pending_review"}}),
                            "2026-12-25T18:00:00Z",
                        ),
                    )
                    fdb.commit()
                with self.assertRaises(ValueError):
                    cases.respond(
                        {
                            "action": "saveFinding",
                            "case": cid,
                            "title": "Legacy pending_review pin",
                            "status": "checked",
                            "sources": [{"kind": "pin", "id": "legacy-pin-row", "role": "supports"}],
                        }
                    )
                mutable_state["grant_a_to_b_1_state"] = "verified"
                mutable_state["grant_a_to_b_1_claim"] = "BAYLOR UNIVERSITY reported $209,156 grant to COLORADO STATE UNIVERSITY"

                # 8. Path lookup normalizes irs990_ein: target endpoint before comparison
                p_res = adapter.path("ein:741159753", "irs990_ein:846000551")
                self.assertEqual(len(p_res["steps"]), 1)
                self.assertEqual(p_res["end"]["id"], "ein:846000551")

                # 9. Starting points handles partial misses gracefully
                sp = adapter.starting_points()
                self.assertGreaterEqual(len(sp["matches"]), 1)
                self.assertIn("ein:741159753", [m["id"] for m in sp["matches"]])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_extract_ask_bill_id_respects_explicit_congress_and_rejects_ambiguous_short_refs(self) -> None:
        self.assertEqual(_extract_ask_bill_id("Show activity on 119-hr-1968"), "119-hr-1968")
        self.assertEqual(_extract_ask_bill_id("Which filings mention H.R. 1968 in the 118th Congress?"), "118-hr-1968")
        self.assertEqual(_extract_ask_bill_id("Who sponsored S. 3519 (119th)?"), "119-s-3519")
        self.assertIsNone(_extract_ask_bill_id("Which lobbying filings cite H.R. 1968?"))
        self.assertIsNone(_extract_ask_bill_id("Compare H.R. 1968 in the 118th Congress vs 119th Congress"))
        self.assertIsNone(_extract_ask_bill_id("Show Boeing lobbying records"))

    def test_local_only_and_offline_block_both_public_api_and_remote_ai(self) -> None:
        mock_srv, mock_base, mock_calls, _ = _start_irs_mock_server()
        remote_ai_calls: list[dict] = []
        custom_ai_calls: list[dict] = []

        class _TrackingRemoteBackend(LocalOpenAIClient):
            mode = "openai_compatible"

            def complete(self, **kwargs):
                remote_ai_calls.append(kwargs)
                return {"content": "REMOTE_CALLED", "model": "gpt-test"}

        class _TrackingCustomBackend:
            mode = "custom_provider"

            def complete(self, **kwargs):
                custom_ai_calls.append(kwargs)
                return {"content": "CUSTOM_CALLED", "model": "custom-1"}

        remote_backend = _TrackingRemoteBackend(
            LLMConfig(
                provider="openai",
                base_url="https://api.openai.com/v1",
                api_key="test-key",
                small_model="gpt-test-small",
                flagship_model="gpt-test-flagship",
            )
        )
        local_loopback_backend = _TrackingRemoteBackend(
            LLMConfig(
                provider="local",
                base_url="http://127.0.0.1:11434/v1",
                small_model="local-small",
                flagship_model="local-flagship",
            )
        )
        local_loopback_backend.mode = "local_openai_compatible"
        custom_backend = _TrackingCustomBackend()

        try:
            # 0. Direct AutonomousInvestigationEngine calls with privacy flags MUST make ZERO calls to remote,
            #    local OpenAI-compatible, unrecognized custom providers, AND independent critic backends.
            with patch.dict(os.environ, {"CHATWITH_ALLOW_REMOTE_BYOD": "1"}):
                for b_obj, counter in (
                    (remote_backend, remote_ai_calls),
                    (local_loopback_backend, remote_ai_calls),
                    (custom_backend, custom_ai_calls),
                ):
                    for flag_kw in ({"contains_private_byod": True}, {"local_only": True}):
                        critic_spy_calls = len(custom_ai_calls)
                        direct_eng = AutonomousInvestigationEngine(
                            backend=b_obj,  # type: ignore[arg-type]
                            critic_backend=custom_backend,  # type: ignore[arg-type]
                        )
                        before = len(counter)
                        direct_rep = direct_eng.investigate("Confidential memo on vendor X", **flag_kw)
                        self.assertEqual(len(counter), before)
                        self.assertEqual(len(custom_ai_calls), critic_spy_calls)
                        self.assertEqual(direct_rep.backend_mode, "offline_deterministic")
                        self.assertEqual(direct_rep.critic_review["critic_mode"], "deterministic_critic")
                        self.assertNotIn("REMOTE_CALLED", direct_rep.editorial_brief)
                        self.assertNotIn("CUSTOM_CALLED", direct_rep.editorial_brief)

            # A. Online server with remote AI + CHATWITH_ALLOW_REMOTE_BYOD=1:
            #    selecting Private/local-only MUST send ZERO calls to BOTH remote AI and public API.
            with patch.dict(os.environ, {"CHATWITH_ALLOW_REMOTE_BYOD": "1"}), tempfile.TemporaryDirectory() as td:
                srv, state = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=Path(td) / "ws",
                    allow_demo=False,
                    api_base_url=mock_base,
                    api_key="",
                    _allow_loopback_for_tests=True,
                    _allow_insecure_http_auth_for_tests=True,
                )
                state.engine.backend = remote_backend
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)
                    api_before = len(mock_calls)
                    ai_before = len(remote_ai_calls)
                    req = urllib.request.Request(
                        f"{base}/api/local/ask",
                        data=json.dumps(
                            {
                                "question": "Check confidential vendor SecretCo invoice 4412",
                                "contains_private_byod": True,
                                "local_only": True,
                            }
                        ).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-ChatWith-CSRF": csrf,
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        priv = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(mock_calls), api_before)
                    self.assertEqual(len(remote_ai_calls), ai_before)
                    self.assertEqual(priv["backend_mode"], "offline_deterministic")
                    self.assertIsNone(priv["live_evidence"])

                    # Non-private live Ask query with remote planner accurately describes remote planner (not offline)
                    # and reports 0-match live search honestly without saying 'No source records were searched.'
                    zero_req = urllib.request.Request(
                        f"{base}/api/local/ask",
                        data=json.dumps({"question": "zeroresultquery"}).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-ChatWith-CSRF": csrf,
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(zero_req, timeout=10) as resp:
                        zdata = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(zdata["live_evidence"]["mode"], "entity_search")
                    self.assertEqual(zdata["live_evidence"]["results"], [])
                    self.assertTrue(zdata["live_evidence"]["searched"])
                    self.assertIn("remote ai research planner", str(zdata.get("planner_note") or "").lower())
                    self.assertNotIn("offline catalog planner", str(zdata.get("planner_note") or "").lower())

                    # Missing/null search results return live_evidence=None (unavailable), never false 0 matches;
                    # valid id-only records still resolve cleanly.
                    for bad_q in ("missingresultsquery", "nullresultsquery"):
                        breq = urllib.request.Request(
                            f"{base}/api/local/ask",
                            data=json.dumps({"question": bad_q}).encode("utf-8"),
                            headers={
                                "Content-Type": "application/json",
                                "Origin": base,
                                "X-ChatWith-CSRF": csrf,
                            },
                            method="POST",
                        )
                        with urllib.request.urlopen(breq, timeout=10) as resp:
                            bdata = json.loads(resp.read().decode("utf-8"))
                        self.assertIsNone(bdata["live_evidence"])

                    idreq = urllib.request.Request(
                        f"{base}/api/local/ask",
                        data=json.dumps({"question": "idonlyquery"}).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-ChatWith-CSRF": csrf,
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(idreq, timeout=10) as resp:
                        idata = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(idata["live_evidence"]["mode"], "entity_search")
                    self.assertEqual(idata["live_evidence"]["results"][0]["entity_id"], "ein:741159753")
                finally:
                    srv.shutdown()
                    srv.server_close()

            # B. Offline mode enabled with remote AI configured: ordinary question sends ZERO calls to BOTH remote AI and public API.
            with tempfile.TemporaryDirectory() as td:
                srv, state = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=Path(td) / "ws",
                    allow_demo=False,
                    api_base_url=mock_base,
                    offline=True,
                    _allow_loopback_for_tests=True,
                    _allow_insecure_http_auth_for_tests=True,
                )
                state.engine.backend = remote_backend
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)
                    api_before = len(mock_calls)
                    ai_before = len(remote_ai_calls)
                    req = urllib.request.Request(
                        f"{base}/api/local/ask",
                        data=json.dumps({"question": "Which lobbying filings cite 119-hr-1968?"}).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-ChatWith-CSRF": csrf,
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        off = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(mock_calls), api_before)
                    self.assertEqual(len(remote_ai_calls), ai_before)
                    self.assertEqual(off["backend_mode"], "offline_deterministic")
                    self.assertIsNone(off["live_evidence"])
                finally:
                    srv.shutdown()
                    srv.server_close()
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_ask_separates_verified_uncertain_and_omits_excluded_plus_favicon_and_byod(self) -> None:
        mock_srv, mock_base, mock_calls, _ = _start_irs_mock_server()
        with tempfile.TemporaryDirectory() as td:
            srv, _ = create_server(
                host="127.0.0.1",
                port=0,
                data_dir=Path(td) / "ws",
                allow_demo=False,
                api_base_url=mock_base,
                api_key="",
                _allow_loopback_for_tests=True,
                _allow_insecure_http_auth_for_tests=True,
            )
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                with urllib.request.urlopen(f"{base}/favicon.ico", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("image/svg+xml", resp.headers.get("Content-Type", ""))
                    self.assertIn(b"<svg", resp.read())

                csrf = get_csrf_token(srv)

                def _post_ask(body: dict) -> dict:
                    req = urllib.request.Request(
                        f"{base}/api/local/ask",
                        data=json.dumps(body).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-ChatWith-CSRF": csrf,
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                # 1. Bare short bill citation returns clarification, zero wrong-Congress trace
                calls_before = len(mock_calls)
                amb = _post_ask({"question": "Which lobbying filings cite H.R. 1968?"})
                self.assertEqual(len(mock_calls), calls_before)
                self.assertEqual(amb["live_evidence"]["mode"], "bill_ambiguous")

                # 2. Canonical bill ID with include_possible_paths=True separates verified & uncertain, OMITS excluded, and avoids contradictory planner copy
                with_poss = _post_ask({"question": "Which lobbying filings cite 119-hr-1968?", "include_possible_paths": True})
                le = with_poss["live_evidence"]
                self.assertEqual(le["mode"], "bill_trace")
                self.assertEqual(len(le["verified_edges"]), 1)
                self.assertEqual(le["verified_edges"][0]["edge_id"], "e-ver")
                self.assertEqual(len(le["uncertain_edges"]), 1)
                self.assertEqual(le["uncertain_edges"][0]["edge_id"], "e-poss")
                self.assertEqual(le["excluded_edges_omitted"], 1)
                self.assertEqual([e["edge_id"] for e in le["edges"]], ["e-ver"])
                self.assertTrue(with_poss.get("planner_note"))
                self.assertFalse(str(with_poss.get("editorial_brief") or "").startswith("No source records were searched."))

                # 3. include_possible_paths=False suppresses uncertain_edges completely
                no_poss = _post_ask({"question": "Which lobbying filings cite 119-hr-1968?", "include_possible_paths": False})
                self.assertEqual(no_poss["live_evidence"]["uncertain_edges"], [])
                self.assertEqual(len(no_poss["live_evidence"]["verified_edges"]), 1)
                self.assertEqual(no_poss["live_evidence"]["excluded_edges_omitted"], 1)

                # 4. Plain-text BYOD upload returns spending_screen=None
                byod_req = urllib.request.Request(
                    f"{base}/api/local/byod/upload",
                    data=json.dumps({"filename": "notes.txt", "content": "Unstructured memo about local roads."}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Origin": base,
                        "X-ChatWith-CSRF": csrf,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(byod_req, timeout=10) as resp:
                    byod_data = json.loads(resp.read().decode("utf-8"))
                self.assertIsNone(byod_data.get("spending_screen"))
                self.assertTrue(byod_data.get("document", {}).get("sha256"))
            finally:
                srv.shutdown()
                srv.server_close()
                mock_srv.shutdown()
                mock_srv.server_close()

    def test_offline_and_pinned_archive_block_both_http_and_direct_source_refreshes_and_live_routes(self) -> None:
        mock_srv, mock_base, mock_calls, _ = _start_irs_mock_server()
        try:
            for mode_name, kwargs in (
                ("offline", {"offline": True}),
                ("local_archive_pinned", {"offline": False}),
            ):
                with self.subTest(mode=mode_name):
                    with tempfile.TemporaryDirectory() as td:
                        ws_dir = Path(td) / "ws"
                        ws_dir.mkdir(parents=True, exist_ok=True)
                        if mode_name == "local_archive_pinned":
                            (ws_dir / "connections.sqlite").write_bytes(b"")

                        # Direct LocalAppState call must block WITHOUT needing HTTP caller override
                        direct_state = LocalAppState(ws_dir, allow_demo=False, api_base_url=mock_base, offline=kwargs["offline"], _allow_loopback_for_tests=True)
                        self.assertTrue(direct_state.api_tier_status()["offline"])
                        if mode_name == "local_archive_pinned":
                            self.assertTrue(direct_state.api_tier_status()["local_archive_pinned"])
                        with patch("app.workspace_state.fetch_source", side_effect=AssertionError("direct outbound refresh attempted")) as direct_fetch:
                            direct_res = direct_state.refresh_official_records()
                            self.assertEqual(direct_fetch.call_count, 0)
                            self.assertEqual(direct_res.get("status"), "offline")
                            self.assertTrue(direct_res.get("offline"))

                        srv, _ = create_server(
                            host="127.0.0.1",
                            port=0,
                            data_dir=ws_dir,
                            allow_demo=False,
                            api_base_url=mock_base,
                            offline=kwargs["offline"],
                            _allow_loopback_for_tests=True,
                        )
                        t = threading.Thread(target=srv.serve_forever, daemon=True)
                        t.start()
                        base = f"http://127.0.0.1:{srv.server_address[1]}"
                        try:
                            csrf = get_csrf_token(srv)
                            with patch("app.workspace_state.fetch_source", side_effect=AssertionError("HTTP outbound refresh attempted")) as mock_fetch:
                                req = urllib.request.Request(
                                    f"{base}/api/local/sources/refresh",
                                    data=b"{}",
                                    headers={
                                        "Content-Type": "application/json",
                                        "Origin": base,
                                        "X-ChatWith-CSRF": csrf,
                                        "X-Local-Action": "refresh",
                                    },
                                    method="POST",
                                )
                                with urllib.request.urlopen(req, timeout=5) as resp:
                                    payload = json.loads(resp.read().decode("utf-8"))
                                self.assertEqual(mock_fetch.call_count, 0)
                                self.assertEqual(payload.get("status"), "offline")
                                self.assertTrue(payload.get("offline"))
                                self.assertTrue(all(d["blocked"] and d["received"] is None for d in payload["details"]))

                            # Explicit live API routes must ALSO block with HTTP 503 and ZERO outbound requests
                            calls_before = len(mock_calls)
                            for live_path in (
                                "/api/v1/live/search?q=Baylor",
                                "/api/v1/live/graph?id=ein:741159753",
                                "/api/v1/live/bill-investigation?bill_id=119-hr-1968",
                            ):
                                live_req = urllib.request.Request(
                                    f"{base}{live_path}",
                                    headers={"X-Local-Action": "live-lookup"},
                                    method="GET",
                                )
                                with self.assertRaises(urllib.error.HTTPError) as ctx:
                                    urllib.request.urlopen(live_req, timeout=5)
                                self.assertEqual(ctx.exception.code, 503)
                                body = json.loads(ctx.exception.read().decode("utf-8"))
                                ctx.exception.close()
                                self.assertEqual(body.get("status"), "offline")
                                self.assertTrue(body.get("offline"))
                            self.assertEqual(len(mock_calls), calls_before)
                        finally:
                            srv.shutdown()
                            srv.server_close()

            # Runtime archive pinning (adding connections.sqlite AFTER startup) immediately switches
            # live_api, /api/local/explore, and /api/local/companies offline with ZERO outbound calls.
            with tempfile.TemporaryDirectory() as td:
                ws_dir = Path(td) / "ws"
                ws_dir.mkdir(parents=True, exist_ok=True)
                srv, state = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=ws_dir,
                    allow_demo=False,
                    api_base_url=mock_base,
                    offline=False,
                    _allow_loopback_for_tests=True,
                )
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    self.assertFalse(state.live_api.offline)
                    # Add connections.sqlite dynamically after server startup
                    (ws_dir / "connections.sqlite").write_bytes(b"")
                    self.assertTrue(state.is_local_archive_pinned)
                    self.assertTrue(state.live_api.offline)
                    self.assertTrue(state.api_tier_status()["offline"])
                    csrf = get_csrf_token(srv)
                    calls_before = len(mock_calls)
                    for route, payload in (
                        ("/api/local/explore", {"action": "search", "query": "Baylor"}),
                        ("/api/local/companies", {"action": "search", "query": "Baylor"}),
                    ):
                        req = urllib.request.Request(
                            f"{base}{route}",
                            data=json.dumps(payload).encode("utf-8"),
                            headers={
                                "Content-Type": "application/json",
                                "Origin": base,
                                "X-ChatWith-CSRF": csrf,
                            },
                            method="POST",
                        )
                        try:
                            with urllib.request.urlopen(req, timeout=5) as resp:
                                resp.read()
                        except urllib.error.HTTPError as exc:
                            exc.close()
                    self.assertEqual(len(mock_calls), calls_before)
                finally:
                    srv.shutdown()
                    srv.server_close()

            # Mid-refresh archive activation stops remaining agency fetches immediately
            with tempfile.TemporaryDirectory() as td:
                ws_dir = Path(td) / "ws"
                ws_dir.mkdir(parents=True, exist_ok=True)
                mid_state = LocalAppState(ws_dir, allow_demo=False, offline=False)
                from sources.connectors import ConnectorResult

                fetched_keys: list[str] = []

                def _side_effect(key: str, *, allow_live: bool = False):
                    fetched_keys.append(key)
                    # Activate pinned archive during the first agency fetch
                    (ws_dir / "connections.sqlite").write_bytes(b"")
                    return ConnectorResult(key, "live_verified", False, "https://www.federalregister.gov/", "2026-12-25", [])

                with patch("app.workspace_state.fetch_source", side_effect=_side_effect):
                    mid_res = mid_state.refresh_official_records()
                self.assertEqual(len(fetched_keys), 1)
                self.assertEqual(mid_res.get("status"), "offline")
                self.assertTrue(mid_res.get("offline"))
                self.assertTrue(mid_res["details"][1]["blocked"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_ui_template_privacy_disclosure_and_byod_states(self) -> None:
        html_online = render_app_html({}, {"allow_demo": False, "api_tier": {"mode": "free", "offline": False}}, csrf_token="tok")
        self.assertIn("opt-private-byod", html_online)
        self.assertIn("local_only: isPrivate", html_online)
        self.assertIn("min-width:min(24rem,100%)", html_online)
        self.assertIn("chatwithcongress.com/api/v1", html_online)
        self.assertIn("Saved Locally — Spending Screen Unavailable", html_online)
        self.assertIn("Offline Spending Screen Complete — 0 Leads", html_online)
        self.assertIn("Verified public-record connections", html_online)
        self.assertIn("bill_ambiguous", html_online)
        self.assertIn("&quot;", html_online)

        html_offline = render_app_html({}, {"allow_demo": False, "api_tier": {"mode": "free", "offline": True}}, csrf_token="tok")
        self.assertIn("Offline mode (local only)", html_offline)
        self.assertIn("all queries stay on this machine", html_offline)

        html_pinned = render_app_html({}, {"allow_demo": False, "api_tier": {"mode": "free", "offline": True, "local_archive_pinned": True}}, csrf_token="tok")
        self.assertIn("Pinned local archive (offline)", html_pinned)
        self.assertIn("Pinned local archive active", html_pinned)

    def test_pcard_screen_summary_cli_output(self) -> None:
        p = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "investigate.py"),
                "pcard-screen",
                "--file",
                str(REPO_ROOT / "investigations" / "samples" / "real_denver_pcard_sample.csv"),
                "--layout",
                "denver",
                "--summary",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Local P-Card Audit Summary", p.stdout)
        self.assertIn("57251.76", p.stdout)
        self.assertIn("SP INCREDIBLE COOKIES", p.stdout)
        self.assertIn("Replay bundle SHA-256", p.stdout)
        self.assertLess(len(p.stdout), 4000)

    def test_license_matches_exact_official_apache_2_0_text(self) -> None:
        raw_bytes = (REPO_ROOT / "LICENSE").read_bytes()
        normalized = raw_bytes.replace(b"\r\n", b"\n")
        self.assertEqual(
            hashlib.sha256(normalized).hexdigest(),
            OFFICIAL_APACHE_2_0_SHA256,
            "LICENSE must match official verbatim Apache-2.0 text (https://www.apache.org/licenses/LICENSE-2.0.txt)",
        )
        text = normalized.decode("utf-8")
        self.assertIn("In no event and under no legal theory,", text)
        self.assertNotIn("under no event", text.lower())
        self.assertIn("APPENDIX: How to apply the Apache License to your work.", text)
        self.assertIn("http://www.apache.org/licenses/", text)


    def test_codex_r6_evidence_pin_bill_and_path_invariants(self) -> None:
        """Regression suite covering all 8 P1 and 5 P2 Round-6 invariants."""
        from app import case_board as _cb
        from graph.live_adapter import LiveEdgeNotConfirmedError

        state: dict[str, Any] = {
            "remove_grant_1": False,
            "gen_edges": [
                {
                    "source": "ein:111111111",
                    "target": "ein:222222222",
                    "type": "GRANTED_TO",
                    "state": "verified",
                    "connection_what": "ORG A reported $100,000 grant to ORG B",
                    "connection_when": "2025-02-01",
                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                    "conclusion_scope": "Schedule I grant disclosure only.",
                }
            ],
            "rev_edges": [
                {
                    "edge_id": "rev-1",
                    "source": "ein:333333333",
                    "target": "ein:444444444",
                    "type": "GRANTED_TO",
                    "state": "verified",
                    "connection_what": "ORG C reported $50,000 grant to ORG D",
                    "connection_when": "2025-03-01",
                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                    "conclusion_scope": "Schedule I grant disclosure only.",
                }
            ],
            "challenge_claim": "Original challenge claim",
            "calls": [],
        }

        class _R6MockHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: dict[str, Any], code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                state["calls"].append(self.path)

                if parsed.path == "/api/v1/search":
                    q = (qs.get("q") or [""])[0]
                    if "numericid" in q:
                        self._send({"data": {"results": [{"entity_id": 12345, "label": "Bad Int"}]}})
                        return
                    if "listid" in q:
                        self._send({"data": {"results": [{"entity_id": ["a"], "label": "Bad List"}]}})
                        return
                    if "dictid" in q:
                        self._send({"data": {"results": [{"id": {"k": "v"}, "label": "Bad Dict"}]}})
                        return
                    self._send({"data": {"results": []}})
                    return

                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    if eid == "bill:119-hr-7701":
                        # P1-5: Missing both entity_id and id!
                        self._send({"data": {"label": "Unidentified Bill"}})
                        return
                    if eid == "bill:119-hr-7702":
                        self._send({"data": {"entity_id": "bill:119-hr-7702", "kind": "bill", "label": "Hop2 Test Bill"}})
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": f"Entity {eid}"}})
                    return

                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]
                    # P1-1 + P2-1: Removable grant + mutable challenge grant
                    if eid in ("ein:100000001", "ein:100000002", "ein:100000003"):
                        edges = []
                        if not state["remove_grant_1"]:
                            edges.append(
                                {
                                    "edge_id": "rem-grant-1",
                                    "source": "ein:100000001",
                                    "target": "ein:100000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": "ORG1 granted $10k to ORG2",
                                    "connection_when": "2025-01-10",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "IRS 990 Schedule I only.",
                                }
                            )
                        edges.append(
                            {
                                "edge_id": "chal-grant-1",
                                "source": "ein:100000001",
                                "target": "ein:100000003",
                                "type": "GRANTED_TO",
                                "state": "verified",
                                "connection_what": state["challenge_claim"],
                                "connection_when": "2025-01-15",
                                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                "conclusion_scope": "IRS 990 Schedule I only.",
                            }
                        )
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:100000001", "kind": "ein", "label": "ORG1"},
                                        {"id": "ein:100000002", "kind": "ein", "label": "ORG2"},
                                        {"id": "ein:100000003", "kind": "ein", "label": "ORG3"},
                                    ],
                                    "edges": edges,
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # P1-2: Edges WITHOUT upstream edge_id (generated IDs)
                    if eid in ("ein:111111111", "ein:222222222"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:111111111", "kind": "ein", "label": "ORG A"},
                                        {"id": "ein:222222222", "kind": "ein", "label": "ORG B"},
                                    ],
                                    "edges": list(state["gen_edges"]),
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # P1-4: Direction-reversible legacy pin
                    if eid in ("ein:333333333", "ein:444444444"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:333333333", "kind": "ein", "label": "ORG C"},
                                        {"id": "ein:444444444", "kind": "ein", "label": "ORG D"},
                                    ],
                                    "edges": list(state["rev_edges"]),
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # P1-3: Ambiguous two-transaction same-direction legacy pin
                    if eid in ("ein:555555551", "ein:555555552"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:555555551", "kind": "ein", "label": "AMBIG A"},
                                        {"id": "ein:555555552", "kind": "ein", "label": "AMBIG B"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "amb-1",
                                            "source": "ein:555555551",
                                            "target": "ein:555555552",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Grant 1",
                                            "connection_when": "2025-01-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "IRS 990 Schedule I only.",
                                        },
                                        {
                                            "edge_id": "amb-2",
                                            "source": "ein:555555551",
                                            "target": "ein:555555552",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Grant 2",
                                            "connection_when": "2025-06-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "IRS 990 Schedule I only.",
                                        },
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # P1-7: Incomplete 'verified' evidence (empty claim/limit/placeholder date)
                    if eid in ("ein:666666661", "ein:666666662"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:666666661", "kind": "ein", "label": "INC A"},
                                        {"id": "ein:666666662", "kind": "ein", "label": "INC B"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "incomplete-ver-1",
                                            "source": "ein:666666661",
                                            "target": "ein:666666662",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "",
                                            "connection_when": "",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # P1-5: Missing center.id
                    if eid == "bill:119-hr-7701":
                        self._send(
                            {
                                "data": {
                                    "edges": [
                                        {
                                            "edge_id": "ghost-1",
                                            "source": "lobbying:1:1",
                                            "target": "bill:119-hr-7701",
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "connection_what": "Client mentioned bill",
                                            "connection_when": "2025-03-01",
                                            "source_url": "https://lda.senate.gov/system/public/",
                                            "conclusion_scope": "LDA filing only.",
                                        }
                                    ]
                                }
                            }
                        )
                        return

                    # P1-6: hop=2 edge that touches bill:119-hr-7702
                    if eid == "bill:119-hr-7702":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": "bill:119-hr-7702", "kind": "bill", "label": "Hop2 Test Bill"},
                                    "edges": [
                                        {
                                            "edge_id": "hop2-touches-bill",
                                            "source": "pac:C00111222",
                                            "target": "bill:119-hr-7702",
                                            "type": "LINKED_PAC",
                                            "state": "verified",
                                            "hop": 2,
                                            "connection_what": "Multi-hop PAC link marked hop=2",
                                            "connection_when": "2025-04-01",
                                            "source_url": "https://www.fec.gov/data/committee/C00111222/",
                                            "conclusion_scope": "Indirect hop=2 link only.",
                                        },
                                        {
                                            "edge_id": "direct-hop1",
                                            "source": "lobbying:9:9",
                                            "target": "bill:119-hr-7702",
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "hop": 1,
                                            "connection_what": "Direct LD-2 mention",
                                            "connection_when": "2025-04-02",
                                            "source_url": "https://lda.senate.gov/system/public/",
                                            "conclusion_scope": "Direct filing only.",
                                        },
                                    ],
                                }
                            }
                        )
                        return

                    # P2-4: Two equal-length 2-hop paths: mid 'ein:000000001' (excluded) vs 'ein:999999999' (verified)
                    if eid == "ein:700000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "START"},
                                    "nodes": [
                                        {"id": "ein:700000001", "kind": "ein", "label": "START"},
                                        {"id": "ein:000000001", "kind": "ein", "label": "ALPHA EXCLUDED MID"},
                                        {"id": "ein:999999999", "kind": "ein", "label": "ZETA VERIFIED MID"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "p-excl-1",
                                            "source": "ein:700000001",
                                            "target": "ein:000000001",
                                            "type": "GRANTED_TO",
                                            "state": "excluded",
                                            "connection_what": "Excluded hop",
                                            "connection_when": "2025-01-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Excluded.",
                                        },
                                        {
                                            "edge_id": "p-ver-1",
                                            "source": "ein:700000001",
                                            "target": "ein:999999999",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Verified hop 1",
                                            "connection_when": "2025-01-02",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Verified grant.",
                                        },
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:700000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "END"},
                                    "nodes": [
                                        {"id": "ein:700000002", "kind": "ein", "label": "END"},
                                        {"id": "ein:000000001", "kind": "ein", "label": "ALPHA EXCLUDED MID"},
                                        {"id": "ein:999999999", "kind": "ein", "label": "ZETA VERIFIED MID"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "p-excl-2",
                                            "source": "ein:000000001",
                                            "target": "ein:700000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Second hop via excluded alpha",
                                            "connection_when": "2025-01-03",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Verified grant.",
                                        },
                                        {
                                            "edge_id": "p-ver-2",
                                            "source": "ein:999999999",
                                            "target": "ein:700000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Verified hop 2",
                                            "connection_when": "2025-01-04",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Verified grant.",
                                        },
                                    ],
                                }
                            }
                        )
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R6MockHandler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    offline=False,
                    allow_loopback=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- P1-1 & P2-1: Removed upstream edge + changed challenge citation ---
                c1 = cases.respond({"action": "create", "name": "R6 Removal & Challenge"})
                cid1 = c1["id"]
                cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:100000001", "peer": "ein:100000002", "relation": "grant", "outgoing": True, "edge_id": "rem-grant-1"})
                cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:100000001", "peer": "ein:100000003", "relation": "grant", "outgoing": True, "edge_id": "chal-grant-1"})
                o1 = cases.respond({"action": "open", "case": cid1})
                pin_rem = next(it["key"] for it in o1["entries"] if it["data"]["edge"].get("edge_id") == "rem-grant-1")
                pin_chal = next(it["key"] for it in o1["entries"] if it["data"]["edge"].get("edge_id") == "chal-grant-1")

                f_rem = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid1,
                        "title": "Finding supported by rem-grant-1 and challenged by chal-grant-1",
                        "status": "checked",
                        "sources": [
                            {"kind": "pin", "id": pin_rem, "role": "supports"},
                            {"kind": "pin", "id": pin_chal, "role": "challenges"},
                        ],
                    }
                )
                # P2-1: Mutate ONLY the challenged citation -> checked finding MUST downgrade to draft + needs_review!
                state["challenge_claim"] = "Updated contradictory evidence claim"
                cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:100000001", "peer": "ein:100000003", "relation": "grant", "outgoing": True, "edge_id": "chal-grant-1"})
                b1_chal = cases.respond({"action": "board", "case": cid1})
                f_after_chal = next(f for f in b1_chal["findings"] if f["id"] == f_rem["id"])
                self.assertEqual(f_after_chal["status"], "draft")
                self.assertTrue(f_after_chal.get("needs_review"))

                # Re-check finding after reviewing updated challenge, then REMOVE rem-grant-1 upstream!
                f_rechecked = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid1,
                        "id": f_rem["id"],
                        "version": f_after_chal["version"],
                        "title": "Finding re-checked after challenge update",
                        "status": "checked",
                        "sources": [
                            {"kind": "pin", "id": pin_rem, "role": "supports"},
                            {"kind": "pin", "id": pin_chal, "role": "challenges"},
                        ],
                    }
                )
                state["remove_grant_1"] = True
                # Direct verify_edge(force_refresh=True) MUST NOT fall back to stale cache!
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    adapter.verify_edge("ein:100000001", "ein:100000002", "grant", outgoing=True, edge_id="rem-grant-1", force_refresh=True)
                # Re-saving the existing pin preserves historical receipt, marks unconfirmed + needs_review, downgrades finding!
                cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:100000001", "peer": "ein:100000002", "relation": "grant", "outgoing": True, "edge_id": "rem-grant-1"})
                o1_after = cases.respond({"action": "open", "case": cid1})
                rem_entry = next(it for it in o1_after["entries"] if it["key"] == pin_rem)
                self.assertTrue(rem_entry["data"].get("needs_review"))
                self.assertEqual(rem_entry["data"]["edge"]["evidence_state"], "unconfirmed")
                self.assertTrue(rem_entry["data"].get("previous_receipts"))
                b1_after = cases.respond({"action": "board", "case": cid1})
                f_after_rem = next(f for f in b1_after["findings"] if f["id"] == f_rem["id"])
                self.assertEqual(f_after_rem["status"], "draft")
                self.assertTrue(f_after_rem.get("needs_review"))
                self.assertGreater(f_after_rem["version"], f_rechecked["version"])
                # Cannot mark finding checked again using removed/unconfirmed pin
                with self.assertRaises(ValueError):
                    cases.respond(
                        {
                            "action": "saveFinding",
                            "case": cid1,
                            "id": f_rem["id"],
                            "version": f_after_rem["version"],
                            "title": "Attempt re-check removed pin",
                            "status": "checked",
                            "sources": [{"kind": "pin", "id": pin_rem, "role": "supports"}],
                        }
                    )

                # --- P1-2: Generated edge_id mutation reconciles IN-PLACE without duplicate pin ---
                c2 = cases.respond({"action": "create", "name": "R6 Generated ID"})
                cid2 = c2["id"]
                cases.respond({"action": "save", "case": cid2, "kind": "pin", "id": "ein:111111111", "peer": "ein:222222222", "relation": "grant", "outgoing": True})
                o2 = cases.respond({"action": "open", "case": cid2})
                gen_pins = [it for it in o2["entries"] if it["kind"] == "pin"]
                self.assertEqual(len(gen_pins), 1)
                gen_pin_id = gen_pins[0]["key"]
                f_gen = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid2,
                        "title": "Finding on generated-ID grant",
                        "status": "checked",
                        "sources": [{"kind": "pin", "id": gen_pin_id, "role": "supports"}],
                    }
                )
                # Mutate claim text on the single no-edge_id connection -> generated hash changes!
                state["gen_edges"][0]["connection_what"] = "ORG A reported $120,000 corrected grant to ORG B"
                cases.respond({"action": "save", "case": cid2, "kind": "pin", "id": "ein:111111111", "peer": "ein:222222222", "relation": "grant", "outgoing": True})
                o2_after = cases.respond({"action": "open", "case": cid2})
                gen_pins_after = [it for it in o2_after["entries"] if it["kind"] == "pin"]
                self.assertEqual(len(gen_pins_after), 1, "must reconcile in-place without creating a second pin")
                self.assertEqual(gen_pins_after[0]["key"], gen_pin_id)
                self.assertIn("$120,000", gen_pins_after[0]["data"]["edge"]["claim"])
                self.assertTrue(gen_pins_after[0]["data"].get("previous_receipts"))
                b2_after = cases.respond({"action": "board", "case": cid2})
                f_gen_after = next(f for f in b2_after["findings"] if f["id"] == f_gen["id"])
                self.assertEqual(f_gen_after["status"], "draft")
                self.assertTrue(f_gen_after.get("needs_review"))

                # Adding a SECOND distinct generated transaction while first remains alive keeps BOTH pins separate!
                state["gen_edges"].append(
                    {
                        "source": "ein:111111111",
                        "target": "ein:222222222",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "ORG A reported $55,000 second separate grant to ORG B",
                        "connection_when": "2025-07-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I grant disclosure only.",
                    }
                )
                nbr_two = adapter.neighbors("ein:111111111")
                second_gen_eid = next(e["edge_id"] for e in nbr_two["edges"] if "$55,000" in e["claim"])
                cases.respond({"action": "save", "case": cid2, "kind": "pin", "id": "ein:111111111", "peer": "ein:222222222", "relation": "grant", "outgoing": True, "edge_id": second_gen_eid})
                o2_two = cases.respond({"action": "open", "case": cid2})
                self.assertEqual(len([it for it in o2_two["entries"] if it["kind"] == "pin"]), 2)

                # --- P1-3: Ambiguous legacy pin without edge_id CANNOT be re-checked ---
                c3 = cases.respond({"action": "create", "name": "R6 Ambiguous Legacy"})
                cid3 = c3["id"]
                amb_tok = _cb.pin_token("ein:555555551", "ein:555555552", "grant")
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "amb-legacy-pin-id",
                            cid3,
                            "pin",
                            amb_tok,
                            json.dumps(
                                {
                                    "center": {"id": "ein:555555551", "kind": "ein", "label": "AMBIG A"},
                                    "edge": {
                                        "peer": {"id": "ein:555555552", "kind": "ein", "label": "AMBIG B"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Legacy single grant claim",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "date": "2025-01-01",
                                        "limit": "IRS 990 Schedule I only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                f_amb = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid3,
                        "title": "Finding on legacy pin before ambiguity",
                        "status": "checked",
                        "sources": [{"kind": "pin", "id": "amb-legacy-pin-id", "role": "supports"}],
                    }
                )
                cases.respond({"action": "save", "case": cid3, "kind": "pin", "id": "ein:555555551", "peer": "ein:555555552", "relation": "grant", "outgoing": True, "edge_id": "amb-1"})
                b3 = cases.respond({"action": "board", "case": cid3})
                f_amb_after = next(f for f in b3["findings"] if f["id"] == f_amb["id"])
                self.assertEqual(f_amb_after["status"], "draft")
                self.assertTrue(f_amb_after.get("needs_review"))
                with self.assertRaises(ValueError):
                    cases.respond(
                        {
                            "action": "saveFinding",
                            "case": cid3,
                            "id": f_amb["id"],
                            "version": f_amb_after["version"],
                            "title": "Cannot re-check unresolved ambiguous legacy pin",
                            "status": "checked",
                            "sources": [{"kind": "pin", "id": "amb-legacy-pin-id", "role": "supports"}],
                        }
                    )

                # --- P1-4: Legacy migration NEVER silently reverses a transaction ---
                c4 = cases.respond({"action": "create", "name": "R6 Reversed Legacy"})
                cid4 = c4["id"]
                rev_tok = _cb.pin_token("ein:333333333", "ein:444444444", "grant")
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "rev-legacy-pin-id",
                            cid4,
                            "pin",
                            rev_tok,
                            json.dumps(
                                {
                                    "center": {"id": "ein:333333333", "kind": "ein", "label": "ORG C"},
                                    "edge": {
                                        "peer": {"id": "ein:444444444", "kind": "ein", "label": "ORG D"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "ORG C granted $50,000 to ORG D",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "date": "2025-03-01",
                                        "limit": "IRS 990 Schedule I only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                f_rev = cases.respond(
                    {
                        "action": "saveFinding",
                        "case": cid4,
                        "title": "ORG C gave grant to ORG D",
                        "status": "checked",
                        "sources": [{"kind": "pin", "id": "rev-legacy-pin-id", "role": "supports"}],
                    }
                )
                # Flip upstream transaction direction to ORG D -> ORG C!
                state["rev_edges"] = [
                    {
                        "edge_id": "rev-flipped",
                        "source": "ein:444444444",
                        "target": "ein:333333333",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "ORG D granted $50,000 to ORG C",
                        "connection_when": "2025-03-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "IRS 990 Schedule I only.",
                    }
                ]
                cases.respond({"action": "save", "case": cid4, "kind": "pin", "id": "ein:333333333", "peer": "ein:444444444", "relation": "grant", "outgoing": False, "edge_id": "rev-flipped"})
                o4 = cases.respond({"action": "open", "case": cid4})
                old_rev_entry = next(it for it in o4["entries"] if it["key"] == "rev-legacy-pin-id")
                self.assertTrue(old_rev_entry["data"].get("needs_review"))
                self.assertEqual(old_rev_entry["data"]["edge"]["evidence_state"], "unconfirmed")
                b4 = cases.respond({"action": "board", "case": cid4})
                f_rev_after = next(f for f in b4["findings"] if f["id"] == f_rev["id"])
                self.assertEqual(f_rev_after["status"], "draft")
                self.assertTrue(f_rev_after.get("needs_review"))

                # --- P1-7: Incomplete 'verified' evidence cannot be verified or support a checked finding ---
                inc_nbr = adapter.neighbors("ein:666666661")
                self.assertEqual(inc_nbr["edges"][0]["evidence_state"], "possible")
                self.assertNotEqual(inc_nbr["edges"][0]["date"], "See source record")
                c5 = cases.respond({"action": "create", "name": "R6 Incomplete Proof"})
                cid5 = c5["id"]
                cases.respond({"action": "save", "case": cid5, "kind": "pin", "id": "ein:666666661", "peer": "ein:666666662", "relation": "grant", "outgoing": True, "edge_id": "incomplete-ver-1"})
                o5 = cases.respond({"action": "open", "case": cid5})
                inc_pin_id = o5["entries"][0]["key"]
                with self.assertRaises(ValueError):
                    cases.respond(
                        {
                            "action": "saveFinding",
                            "case": cid5,
                            "title": "Cannot cite incomplete evidence",
                            "status": "checked",
                            "sources": [{"kind": "pin", "id": inc_pin_id, "role": "supports"}],
                        }
                    )

                # --- P1-5: Missing bill entity_id & center.id are NOT silently filled in ---
                missing_id_inv = run_bill_to_lobbying_investigation("119-hr-7701", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(missing_id_inv["status"], "invalid_payload")
                self.assertIsNone(missing_id_inv["counts"])

                # --- P1-6: hop=2 edge touching bill stays ONLY in indirect_edges, NEVER verified_edges ---
                hop2_inv = run_bill_to_lobbying_investigation("119-hr-7702", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(hop2_inv["status"], "ok")
                self.assertEqual([e["edge_id"] for e in hop2_inv["verified_edges"]], ["direct-hop1"])
                self.assertEqual([e["edge_id"] for e in hop2_inv["indirect_edges"]], ["hop2-touches-bill"])

                # --- P1-8: allow_live=False makes ZERO requests even when passed an online client ---
                calls_before_offline = len(state["calls"])
                off_inv = run_bill_to_lobbying_investigation("119-hr-7702", allow_live=False, allow_demo=False, api_client=client)
                self.assertEqual(len(state["calls"]), calls_before_offline)
                self.assertEqual(off_inv["status"], "offline")
                self.assertEqual(off_inv["mode"], "offline")
                self.assertIsNone(off_inv["counts"])

                # --- P2-4: Path selection prefers fully verified route over alphabetically earlier excluded route ---
                best_path = adapter.path("ein:700000001", "ein:700000002")
                self.assertEqual(best_path["evidence_state"], "verified")
                self.assertEqual(best_path["steps"][0]["peer"]["id"], "ein:999999999")

                # --- P2-2 & P2-3: Malformed search IDs rejected & invalid bill refs do NOT fall through ---
                srv, _ = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=td_path / "ws_r6",
                    allow_demo=False,
                    api_base_url=mock_base,
                    _allow_loopback_for_tests=True,
                )
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)

                    def _ask(q: str) -> dict[str, Any]:
                        req = urllib.request.Request(
                            f"{base}/api/local/ask",
                            data=json.dumps({"question": q}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Origin": base, "X-ChatWith-CSRF": csrf},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    # P2-2: numeric/list/dict IDs in search results return live_evidence=None
                    for bad_q in ("numericid", "listid", "dictid"):
                        res_bad = _ask(bad_q)
                        self.assertIsNone(res_bad["live_evidence"])

                    # P2-3: invalid bill refs return mode='bill_invalid' with ZERO search calls
                    calls_before_inv = len(state["calls"])
                    for inv_bill in ("Check 131-hr-6", "Check 119-hr-0", "Check H.R. 0"):
                        res_inv = _ask(inv_bill)
                        self.assertEqual(res_inv["live_evidence"]["mode"], "bill_invalid")
                    self.assertEqual(len(state["calls"]), calls_before_inv)
                finally:
                    srv.shutdown()
                    srv.server_close()

            # --- P2-5: README distinguishes deterministic offline AI from default live public-record lookups ---
            readme_txt = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
            self.assertNotIn("100% offline with zero AI keys", readme_txt)
            self.assertIn("--offline", readme_txt)
            self.assertIn("OfflineDeterministicBackend", readme_txt)
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()


    def test_codex_r7_full_adversarial_invariants(self) -> None:
        """Exhaustive regression suite covering every R7 P1 & P2 finding and test gap."""
        from app import case_board as _cb
        from graph.live_adapter import LiveApiInvalidPayload, LiveEdgeNotConfirmedError
        from scripts.mcp_stdio_server import _query_graph_live
        from sources.live_api import has_complete_four_part_evidence, is_valid_evidence_date, is_valid_evidence_url

        # --- R7-P1-6: Shared 4-part evidence validator (each failure mode independently) ---
        self.assertTrue(is_valid_evidence_date("2025-03-10"))
        self.assertTrue(is_valid_evidence_date("Tax year 2023"))
        self.assertTrue(is_valid_evidence_date("2025–2026 LDA filings"))
        self.assertTrue(is_valid_evidence_date("2025-05-20 to 2026-07-15 (2026 cycle)"))
        self.assertFalse(is_valid_evidence_date("2025-02-30"))
        self.assertFalse(is_valid_evidence_date("2025-02-29"))
        self.assertFalse(is_valid_evidence_date("2025-13-01"))
        self.assertFalse(is_valid_evidence_date("undated"))
        self.assertFalse(is_valid_evidence_date("See source record"))
        self.assertFalse(is_valid_evidence_date("Reviewed LD-203 / FEC crosswalk"))
        self.assertTrue(is_valid_evidence_url("https://www.congress.gov/bill/119th-congress/house-bill/1968"))
        self.assertFalse(is_valid_evidence_url("https://"))
        self.assertFalse(is_valid_evidence_url("https://localhost/foo"))
        self.assertFalse(is_valid_evidence_url("http://www.congress.gov/"))
        self.assertFalse(has_complete_four_part_evidence("", "2025-03-10", "https://lda.gov/x", "Scope."))
        self.assertFalse(has_complete_four_part_evidence("Claim", "2025-02-30", "https://lda.gov/x", "Scope."))
        self.assertFalse(has_complete_four_part_evidence("Claim", "2025-03-10", "https://", "Scope."))
        self.assertFalse(has_complete_four_part_evidence("Claim", "2025-03-10", "https://lda.gov/x", ""))

        st: dict[str, Any] = {
            "r1_removed": False,
            "r1_truncated": True,
            "gen_truncated": False,
            "gen_edges": [
                {
                    "source": "ein:901000001",
                    "target": "ein:901000002",
                    "type": "GRANTED_TO",
                    "state": "verified",
                    "connection_what": "Initial generated grant $10k",
                    "connection_when": "2025-01-01",
                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                    "conclusion_scope": "Schedule I only.",
                }
            ],
            "explicit_prefix_edges": [
                {
                    "edge_id": "edge:upstream-1",
                    "source": "ein:902000001",
                    "target": "ein:902000002",
                    "type": "GRANTED_TO",
                    "state": "verified",
                    "connection_what": "Explicit upstream edge: ID #1",
                    "connection_when": "2025-02-01",
                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                    "conclusion_scope": "Schedule I only.",
                }
            ],
            "legacy_recip_edges": [
                {
                    "edge_id": "orig-leg-1",
                    "source": "ein:903000001",
                    "target": "ein:903000002",
                    "type": "GRANTED_TO",
                    "state": "verified",
                    "connection_what": "Original legacy grant",
                    "connection_when": "2025-03-01",
                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                    "conclusion_scope": "Schedule I only.",
                }
            ],
            "fin_total": "100",
            "fin_limit": "Initial limit text.",
            "calls": [],
        }

        class _R7Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: dict[str, Any], code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                st["calls"].append(self.path)

                if parsed.path == "/api/v1/search":
                    q = (qs.get("q") or [""])[0]
                    if "badint" in q:
                        self._send({"data": {"results": [{"entity_id": 123, "label": "Int"}]}})
                        return
                    self._send({"data": {"results": []}})
                    return

                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    if eid == "bill:119-hr-8801":
                        # R7-P1-5: null entity payload!
                        self._send({"data": None})
                        return
                    if eid == "bill:119-hr-8802":
                        # R7-P1-5: entity has ONLY 'id' pointing to ANOTHER bill
                        self._send({"data": {"id": "bill:119-hr-9999", "kind": "bill", "label": "Wrong Bill"}})
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": f"Ent {eid}"}})
                    return

                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]
                    # R7-P1-1: Removable grant with truncated flag + legacy cache test
                    if eid in ("ein:900000001", "ein:900000002"):
                        edges = []
                        if not st["r1_removed"]:
                            edges.append(
                                {
                                    "edge_id": "trunc-rem-1",
                                    "source": "ein:900000001",
                                    "target": "ein:900000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": "Truncated removable grant",
                                    "connection_when": "2025-01-05",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "IRS 990 only.",
                                }
                            )
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:900000001", "kind": "ein", "label": "R1 A"},
                                        {"id": "ein:900000002", "kind": "ein", "label": "R1 B"},
                                    ],
                                    "edges": edges,
                                    "stats": {"truncated": st["r1_truncated"]},
                                }
                            }
                        )
                        return

                    # R7-P1-3: Generated IDs (ambiguous + truncated)
                    if eid in ("ein:901000001", "ein:901000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:901000001", "kind": "ein", "label": "GEN A"},
                                        {"id": "ein:901000002", "kind": "ein", "label": "GEN B"},
                                    ],
                                    "edges": list(st["gen_edges"]),
                                    "stats": {"truncated": st["gen_truncated"]},
                                }
                            }
                        )
                        return

                    # R7-P1-3: Explicit upstream ID starting with 'edge:'
                    if eid in ("ein:902000001", "ein:902000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:902000001", "kind": "ein", "label": "EXP A"},
                                        {"id": "ein:902000002", "kind": "ein", "label": "EXP B"},
                                    ],
                                    "edges": list(st["explicit_prefix_edges"]),
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R7-P1-4: Legacy pin with surviving same-direction sibling + reciprocal save
                    if eid in ("ein:903000001", "ein:903000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:903000001", "kind": "ein", "label": "LEG A"},
                                        {"id": "ein:903000002", "kind": "ein", "label": "LEG B"},
                                    ],
                                    "edges": list(st["legacy_recip_edges"]),
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R7-P1-7 & R7-P2-3: Financial proof / limit mutation with same claim & edge_id
                    if eid in ("ein:904000001", "ein:904000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:904000001", "kind": "ein", "label": "FIN A"},
                                        {"id": "ein:904000002", "kind": "ein", "label": "FIN B"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "fin-edge-1",
                                            "source": "ein:904000001",
                                            "target": "ein:904000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "ORG reported Schedule I grant",
                                            "connection_when": "2025-04-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": st["fin_limit"],
                                            "attributes": {"total_usd": st["fin_total"], "filings": 1},
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R7-P1-2 & R7-P1-6: hop=2, is_direct=False, invalid date 2025-02-30, bare https://
                    if eid == "bill:119-hr-8803":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "bill", "label": "Indirect & Evidence Test Bill"},
                                    "nodes": [
                                        {"id": eid, "kind": "bill", "label": "Bill 8803"},
                                        {"id": "pac:C00001111", "kind": "pac", "label": "HOP2 PAC"},
                                        {"id": "pac:C00002222", "kind": "pac", "label": "INDIRECT PAC"},
                                        {"id": "lobbying:8:1", "kind": "lobbying", "label": "BAD DATE"},
                                        {"id": "lobbying:8:2", "kind": "lobbying", "label": "BAD URL"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "ind-hop2",
                                            "source": "pac:C00001111",
                                            "target": eid,
                                            "type": "LINKED_PAC",
                                            "state": "verified",
                                            "hop": 2,
                                            "connection_what": "Hop2 touching center",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.fec.gov/data/committee/C00001111/",
                                            "conclusion_scope": "Indirect only.",
                                        },
                                        {
                                            "edge_id": "ind-flag",
                                            "source": "pac:C00002222",
                                            "target": eid,
                                            "type": "LINKED_PAC",
                                            "state": "verified",
                                            "hop": 1,
                                            "is_direct": False,
                                            "connection_what": "Explicitly indirect hop=1",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.fec.gov/data/committee/C00002222/",
                                            "conclusion_scope": "Indirect only.",
                                        },
                                        {
                                            "edge_id": "bad-date-edge",
                                            "source": "lobbying:8:1",
                                            "target": eid,
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "connection_what": "Impossible date claim",
                                            "connection_when": "2025-02-30",
                                            "source_url": "https://lda.senate.gov/system/public/",
                                            "conclusion_scope": "Filing only.",
                                        },
                                        {
                                            "edge_id": "bad-url-edge",
                                            "source": "lobbying:8:2",
                                            "target": eid,
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "connection_what": "Bare scheme URL",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://",
                                            "conclusion_scope": "Filing only.",
                                        },
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R7-P1-5: Valid neighborhood for null-entity bill:119-hr-8801
                    if eid == "bill:119-hr-8801":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "bill", "label": "Bill 8801"},
                                    "edges": [
                                        {
                                            "edge_id": "ok-edge",
                                            "source": "lobbying:1:1",
                                            "target": eid,
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "connection_what": "Filing cited bill",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://lda.senate.gov/system/public/",
                                            "conclusion_scope": "Filing only.",
                                        }
                                    ],
                                }
                            }
                        )
                        return

                    # R7-P1-5: Wrong center.id returned for bill:119-hr-8804
                    if eid == "bill:119-hr-8804":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": "bill:119-hr-9999", "kind": "bill", "label": "WRONG CENTER"},
                                    "edges": [],
                                }
                            }
                        )
                        return

                    # R7-P1-5: Missing center independently (valid entity) for bill:119-hr-8805
                    if eid == "bill:119-hr-8805":
                        self._send({"data": {"edges": []}})
                        return

                    # 3-hop path preference: START(810) -> A_EXCL(811) -> A2(812) -> END(819) vs START(810) -> Z_VER(815) -> Z2(816) -> END(819)
                    three_hop_graph = {
                        "ein:810000000": [
                            ("ein:811000000", "excluded", "e3-a1"),
                            ("ein:815000000", "verified", "e3-z1"),
                        ],
                        "ein:811000000": [("ein:812000000", "verified", "e3-a2")],
                        "ein:815000000": [("ein:816000000", "verified", "e3-z2")],
                        "ein:819000000": [
                            ("ein:812000000", "verified", "e3-a3"),
                            ("ein:816000000", "verified", "e3-z3"),
                        ],
                    }
                    if eid in three_hop_graph:
                        edges = []
                        nodes = [{"id": eid, "kind": "ein", "label": eid}]
                        for peer_id, est, peid in three_hop_graph[eid]:
                            nodes.append({"id": peer_id, "kind": "ein", "label": peer_id})
                            edges.append(
                                {
                                    "edge_id": peid,
                                    "source": eid if eid != "ein:819000000" else peer_id,
                                    "target": peer_id if eid != "ein:819000000" else eid,
                                    "type": "GRANTED_TO",
                                    "state": est,
                                    "connection_what": f"Grant {peid}",
                                    "connection_when": "2025-05-01",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "IRS 990 only.",
                                }
                            )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "nodes": nodes, "edges": edges}})
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R7Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R7-P1-1: Offline save MUST NOT restore unconfirmed/needs_review pin (even after truncated removal!) ---
                c1 = cases.respond({"action": "create", "name": "R7 Offline Restore Guard"})
                cid1 = c1["id"]
                cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:900000001", "peer": "ein:900000002", "relation": "grant", "outgoing": True, "edge_id": "trunc-rem-1"})
                pin1 = cases.respond({"action": "open", "case": cid1})["entries"][0]["key"]
                f1 = cases.respond({"action": "saveFinding", "case": cid1, "title": "Check", "status": "checked", "sources": [{"kind": "pin", "id": pin1, "role": "supports"}]})
                # Seed a stale legacy `live_edge` row too
                with closing(sqlite3.connect(adapter.cache_path)) as cdb:
                    cdb.execute(
                        "INSERT OR REPLACE INTO live_edge(root, peer, relation, payload, checked_at) VALUES(?,?,?,?,?)",
                        (
                            "ein:900000001",
                            "ein:900000002",
                            "grant",
                            json.dumps(
                                {
                                    "edge_id": "trunc-rem-1",
                                    "peer": {"id": "ein:900000002", "kind": "ein", "label": "R1 B"},
                                    "source_node": {"id": "ein:900000001", "kind": "ein", "label": "R1 A"},
                                    "target_node": {"id": "ein:900000002", "kind": "ein", "label": "R1 B"},
                                    "relation": "grant",
                                    "date": "2025-01-05",
                                    "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "outgoing": True,
                                    "is_direct": True,
                                    "hop": 1,
                                    "claim": "Truncated removable grant",
                                    "limit": "IRS 990 only.",
                                    "evidence_state": "verified",
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    cdb.commit()
                st["r1_removed"] = True
                st["r1_truncated"] = True
                cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:900000001", "peer": "ein:900000002", "relation": "grant", "outgoing": True, "edge_id": "trunc-rem-1"})
                # Now switch offline and try to re-save -> MUST FAIL and NOT restore verified!
                client.offline = True
                try:
                    with self.assertRaises(ValueError):
                        cases.respond({"action": "save", "case": cid1, "kind": "pin", "id": "ein:900000001", "peer": "ein:900000002", "relation": "grant", "outgoing": True, "edge_id": "trunc-rem-1"})
                    o1_off = cases.respond({"action": "open", "case": cid1})
                    self.assertTrue(o1_off["entries"][0]["data"].get("needs_review"))
                    self.assertEqual(o1_off["entries"][0]["data"]["edge"]["evidence_state"], "unconfirmed")
                    self.assertIsNone(adapter.get_cached_direct_edge("ein:900000001", "ein:900000002", "grant"))
                finally:
                    client.offline = False

                # --- R7-P1-2 & R7-P1-6: Explore, Ask, and CaseFiles reject hop=2, is_direct=False, 2025-02-30, bare https:// ---
                nbr8803 = adapter.neighbors("bill:119-hr-8803")
                for e_ind in nbr8803["edges"]:
                    if e_ind["edge_id"] in ("ind-hop2", "ind-flag"):
                        self.assertFalse(e_ind["is_direct"])
                        self.assertGreaterEqual(e_ind["hop"], 2)
                    if e_ind["edge_id"] == "bad-date-edge":
                        self.assertEqual(e_ind["evidence_state"], "possible")
                # Bare https:// URL must be dropped completely by Explore
                self.assertFalse(any(e["edge_id"] == "bad-url-edge" for e in nbr8803["edges"]))
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    adapter.verify_edge("bill:119-hr-8803", "pac:C00001111", "link", outgoing=False, edge_id="ind-hop2", force_refresh=True)
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    adapter.verify_edge("bill:119-hr-8803", "pac:C00002222", "link", outgoing=False, edge_id="ind-flag", force_refresh=True)
                inv8803 = run_bill_to_lobbying_investigation("119-hr-8803", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv8803["verified_edges"], [])
                self.assertEqual({e["edge_id"] for e in inv8803["indirect_edges"]}, {"ind-hop2", "ind-flag"})
                self.assertEqual(inv8803["counts"]["rejected_incomplete_edges"], 2)

                # Direct CaseFiles citation of an indirect pin MUST be rejected!
                c_ind = cases.respond({"action": "create", "name": "R7 Indirect Pin Guard"})
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "ind-pin-id",
                            c_ind["id"],
                            "pin",
                            "pac:C00002222->bill:119-hr-8803|link|ind-flag",
                            json.dumps(
                                {
                                    "center": {"id": "bill:119-hr-8803", "kind": "bill", "label": "Bill 8803"},
                                    "edge": {
                                        "edge_id": "ind-flag",
                                        "relation": "link",
                                        "is_direct": False,
                                        "hop": 1,
                                        "evidence_state": "verified",
                                        "claim": "Indirect claim",
                                        "date": "2025-03-10",
                                        "url": "https://www.fec.gov/data/committee/C00002222/",
                                        "limit": "Indirect only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c_ind["id"], "title": "Indirect", "status": "checked", "sources": [{"kind": "pin", "id": "ind-pin-id", "role": "supports"}]})

                # --- R7-P1-3: (a) Ambiguous 1-vanished / 2-replacements NEVER clears old review on 2nd save ---
                c3 = cases.respond({"action": "create", "name": "R7 Ambiguous Gen"})
                cid3 = c3["id"]
                cases.respond({"action": "save", "case": cid3, "kind": "pin", "id": "ein:901000001", "peer": "ein:901000002", "relation": "grant", "outgoing": True})
                old_gen_key = cases.respond({"action": "open", "case": cid3})["entries"][0]["key"]
                f_gen = cases.respond({"action": "saveFinding", "case": cid3, "title": "Old gen", "status": "checked", "sources": [{"kind": "pin", "id": old_gen_key, "role": "supports"}]})
                st["gen_edges"] = [
                    {
                        "source": "ein:901000001",
                        "target": "ein:901000002",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Replacement A $20k",
                        "connection_when": "2025-02-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    },
                    {
                        "source": "ein:901000001",
                        "target": "ein:901000002",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Replacement B $30k",
                        "connection_when": "2025-03-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    },
                ]
                nbr_gen = adapter.neighbors("ein:901000001")
                eid_a = next(e["edge_id"] for e in nbr_gen["edges"] if "Replacement A" in e["claim"])
                eid_b = next(e["edge_id"] for e in nbr_gen["edges"] if "Replacement B" in e["claim"])
                cases.respond({"action": "save", "case": cid3, "kind": "pin", "id": "ein:901000001", "peer": "ein:901000002", "relation": "grant", "outgoing": True, "edge_id": eid_a})
                cases.respond({"action": "save", "case": cid3, "kind": "pin", "id": "ein:901000001", "peer": "ein:901000002", "relation": "grant", "outgoing": True, "edge_id": eid_b})
                o3 = cases.respond({"action": "open", "case": cid3})
                old_gen_after = next(it for it in o3["entries"] if it["key"] == old_gen_key)
                self.assertTrue(old_gen_after["data"].get("needs_review"))
                self.assertEqual(old_gen_after["data"]["edge"]["evidence_state"], "unconfirmed")
                self.assertEqual(len([it for it in o3["entries"] if it["kind"] == "pin"]), 3)

                # --- R7-P1-3: (b) Truncated response MUST NOT auto-reconcile generated pin ---
                c3t = cases.respond({"action": "create", "name": "R7 Truncated Gen"})
                cid3t = c3t["id"]
                st["gen_truncated"] = False
                st["gen_edges"] = [
                    {
                        "source": "ein:901000001",
                        "target": "ein:901000002",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Trunc Gen 1",
                        "connection_when": "2025-01-10",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    }
                ]
                cases.respond({"action": "save", "case": cid3t, "kind": "pin", "id": "ein:901000001", "peer": "ein:901000002", "relation": "grant", "outgoing": True})
                orig_t_key = cases.respond({"action": "open", "case": cid3t})["entries"][0]["key"]
                st["gen_truncated"] = True
                st["gen_edges"] = [
                    {
                        "source": "ein:901000001",
                        "target": "ein:901000002",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Trunc Gen 2",
                        "connection_when": "2025-04-10",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    }
                ]
                cases.respond({"action": "save", "case": cid3t, "kind": "pin", "id": "ein:901000001", "peer": "ein:901000002", "relation": "grant", "outgoing": True})
                o3t = cases.respond({"action": "open", "case": cid3t})
                # Must NOT overwrite orig_t_key while truncated!
                orig_t_entry = next(it for it in o3t["entries"] if it["key"] == orig_t_key)
                self.assertIn("Trunc Gen 1", orig_t_entry["data"]["edge"]["claim"])
                self.assertEqual(len([it for it in o3t["entries"] if it["kind"] == "pin"]), 2)

                # --- R7-P1-3: (c) Explicit upstream 'edge:' ID is NEVER treated as generated ---
                c3e = cases.respond({"action": "create", "name": "R7 Explicit edge: Prefix"})
                cid3e = c3e["id"]
                cases.respond({"action": "save", "case": cid3e, "kind": "pin", "id": "ein:902000001", "peer": "ein:902000002", "relation": "grant", "outgoing": True, "edge_id": "edge:upstream-1"})
                exp_pin_key = cases.respond({"action": "open", "case": cid3e})["entries"][0]["key"]
                st["explicit_prefix_edges"] = [
                    {
                        "edge_id": "edge:upstream-2",
                        "source": "ein:902000001",
                        "target": "ein:902000002",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Explicit upstream edge: ID #2",
                        "connection_when": "2025-06-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    }
                ]
                cases.respond({"action": "save", "case": cid3e, "kind": "pin", "id": "ein:902000001", "peer": "ein:902000002", "relation": "grant", "outgoing": True, "edge_id": "edge:upstream-2"})
                o3e = cases.respond({"action": "open", "case": cid3e})
                exp_pin_after = next(it for it in o3e["entries"] if it["key"] == exp_pin_key)
                self.assertEqual(exp_pin_after["data"]["edge"]["edge_id"], "edge:upstream-1")
                self.assertEqual(len([it for it in o3e["entries"] if it["kind"] == "pin"]), 2)

                # --- R7-P1-4: Reciprocal save detects vanished legacy edge_id even when a sibling survives ---
                c4 = cases.respond({"action": "create", "name": "R7 Legacy Sibling Vanished"})
                cid4 = c4["id"]
                ltok4 = _cb.pin_token("ein:903000001", "ein:903000002", "grant")
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "leg-vanished-with-sibling",
                            cid4,
                            "pin",
                            ltok4,
                            json.dumps(
                                {
                                    "center": {"id": "ein:903000001", "kind": "ein", "label": "LEG A"},
                                    "edge": {
                                        "edge_id": "orig-leg-1",
                                        "peer": {"id": "ein:903000002", "kind": "ein", "label": "LEG B"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Original legacy grant",
                                        "date": "2025-03-01",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "limit": "Schedule I only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                f4 = cases.respond({"action": "saveFinding", "case": cid4, "title": "Legacy checked", "status": "checked", "sources": [{"kind": "pin", "id": "leg-vanished-with-sibling", "role": "supports"}]})
                # Replace orig-leg-1 with a DIFFERENT same-direction sibling AND add reciprocal!
                st["legacy_recip_edges"] = [
                    {
                        "edge_id": "different-sibling-2",
                        "source": "ein:903000001",
                        "target": "ein:903000002",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Different same-dir sibling",
                        "connection_when": "2025-08-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    },
                    {
                        "edge_id": "recip-1",
                        "source": "ein:903000002",
                        "target": "ein:903000001",
                        "type": "GRANTED_TO",
                        "state": "verified",
                        "connection_what": "Reciprocal grant B->A",
                        "connection_when": "2025-09-01",
                        "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                        "conclusion_scope": "Schedule I only.",
                    },
                ]
                cases.respond({"action": "save", "case": cid4, "kind": "pin", "id": "ein:903000001", "peer": "ein:903000002", "relation": "grant", "outgoing": False, "edge_id": "recip-1"})
                o4 = cases.respond({"action": "open", "case": cid4})
                leg4_entry = next(it for it in o4["entries"] if it["key"] == "leg-vanished-with-sibling")
                self.assertTrue(leg4_entry["data"].get("needs_review"))
                self.assertEqual(leg4_entry["data"]["edge"]["evidence_state"], "unconfirmed")
                b4 = cases.respond({"action": "board", "case": cid4})
                f4_after = next(f for f in b4["findings"] if f["id"] == f4["id"])
                self.assertEqual(f4_after["status"], "draft")
                self.assertTrue(f4_after.get("needs_review"))

                # --- R7-P1-5: Null entity, missing center, wrong Explore center, mismatched get_dossier ---
                inv_null = run_bill_to_lobbying_investigation("119-hr-8801", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv_null["status"], "invalid_payload")
                self.assertIsNone(inv_null["counts"])
                inv_nocenter = run_bill_to_lobbying_investigation("119-hr-8805", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv_nocenter["status"], "invalid_payload")
                self.assertIsNone(inv_nocenter["counts"])
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.get_dossier("bill:119-hr-8802")
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.neighbors("bill:119-hr-8804")

                # --- R7-P1-7 & R7-P2-3: Financial proof & limit changes trigger review & preserve full receipt ---
                c7 = cases.respond({"action": "create", "name": "R7 Financial Proof Change"})
                cid7 = c7["id"]
                cases.respond({"action": "save", "case": cid7, "kind": "pin", "id": "ein:904000001", "peer": "ein:904000002", "relation": "grant", "outgoing": True, "edge_id": "fin-edge-1"})
                pin7 = cases.respond({"action": "open", "case": cid7})["entries"][0]["key"]
                f7 = cases.respond({"action": "saveFinding", "case": cid7, "title": "Financial $100", "status": "checked", "sources": [{"kind": "pin", "id": pin7, "role": "supports"}]})
                st["fin_total"] = "500"
                cases.respond({"action": "save", "case": cid7, "kind": "pin", "id": "ein:904000001", "peer": "ein:904000002", "relation": "grant", "outgoing": True, "edge_id": "fin-edge-1"})
                o7 = cases.respond({"action": "open", "case": cid7})
                self.assertIn("$500", o7["entries"][0]["data"]["edge"]["proof"])
                rec0 = o7["entries"][0]["data"]["previous_receipts"][0]
                self.assertIn("$100", rec0["proof"])
                self.assertEqual(rec0["limit"], "Initial limit text.")
                self.assertEqual((rec0.get("attributes") or {}).get("total_usd"), "100")
                b7 = cases.respond({"action": "board", "case": cid7})
                f7_after = next(f for f in b7["findings"] if f["id"] == f7["id"])
                self.assertEqual(f7_after["status"], "draft")
                self.assertTrue(f7_after.get("needs_review"))

                # --- 3-hop equal-length path preference (verified over alphabetically earlier excluded) ---
                p3 = adapter.path("ein:810000000", "ein:819000000")
                self.assertEqual(len(p3["steps"]), 3)
                self.assertEqual(p3["evidence_state"], "verified")
                self.assertEqual(p3["steps"][0]["peer"]["id"], "ein:815000000")

                # --- R7-P2-1: Raw search client & MCP reject numeric IDs (zero /api/v1/entities/123 calls) ---
                raw_s = client.search("badint")
                self.assertEqual(raw_s["status"], "unavailable")
                self.assertIsNone(raw_s["data"])

                class _FakeBadSearchClient:
                    def search(self, *a: Any, **kw: Any) -> dict[str, Any]:
                        return {"status": "ok", "checked_at": "2026-12-25T00:00:00Z", "data": {"results": [{"entity_id": 123, "label": "Num"}]}}

                    def get_entity(self, *a: Any, **kw: Any) -> dict[str, Any]:
                        raise AssertionError("MCP must NEVER call get_entity on a numeric search ID!")

                    def tier_info(self) -> dict[str, Any]:
                        return {"mode": "free"}

                mcp_out = _query_graph_live({"query": "badint"}, _FakeBadSearchClient(), td_path)
                self.assertEqual(mcp_out["status"], "no_match")

                # --- R7-P2-2: Additional invalid bill formats never fall through to search ---
                srv, _ = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=td_path / "ws_r7",
                    allow_demo=False,
                    api_base_url=mock_base,
                    _allow_loopback_for_tests=True,
                )
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)
                    calls_before = len(st["calls"])
                    for q_bad in ("Check 119-hr-1000000", "Check 119-hr--6", "Check H.R. 7 in the 131st Congress"):
                        req = urllib.request.Request(
                            f"{base}/api/local/ask",
                            data=json.dumps({"question": q_bad}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Origin": base, "X-ChatWith-CSRF": csrf},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(body["live_evidence"]["mode"], "bill_invalid", q_bad)
                    self.assertEqual(len(st["calls"]), calls_before)
                finally:
                    srv.shutdown()
                    srv.server_close()

            # --- R7-P2-4 & R7-P2-5: UI assets display unconfirmed/needs_review & README scopes Private checkbox accurately ---
            exp_js = (REPO_ROOT / "engine" / "reader" / "assets" / "explore.js").read_text(encoding="utf-8")
            brd_js = (REPO_ROOT / "engine" / "reader" / "assets" / "board.js").read_text(encoding="utf-8")
            self.assertIn('directState === "unconfirmed"', exp_js)
            self.assertIn("s.needs_review", exp_js)
            self.assertIn('evState === "unconfirmed"', brd_js)
            self.assertIn("source.event.needs_review", brd_js)
            readme_txt = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
            self.assertIn("individual Ask request", readme_txt)
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()


    def test_codex_r8_all_six_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 6 P1 and 5 P2 Round 8 findings."""
        from app import case_board as _cb
        from graph.live_adapter import LiveApiInvalidPayload
        from sources.live_api import has_complete_four_part_evidence, is_valid_evidence_date, is_valid_evidence_url

        # --- R8-P1-5: Impossible dates/timestamps rejected; FY2025 accepted ---
        for bad_date in (
            "2025-02-30",
            "2025-02-30T00:00:00Z",
            "02/30/2025",
            "February 30, 2025",
            "30 February 2025",
            "2025-03-01 to 2025-15",
            "2025-03-01T25:00:00Z",
        ):
            self.assertFalse(is_valid_evidence_date(bad_date), f"Must reject invalid date: {bad_date}")
            self.assertFalse(
                has_complete_four_part_evidence("Valid claim", bad_date, "https://www.irs.gov/x", "Valid limit"),
                f"4-part validator must reject {bad_date}",
            )
        for good_date in ("FY2025", "FY 2025", "2025-03-10", "2025-03-10T12:30:00Z", "02/28/2025", "February 28, 2025", "2025-2026 cycle"):
            self.assertTrue(is_valid_evidence_date(good_date), f"Must accept valid date/period: {good_date}")

        # --- R8-P2-4: Invalid source URLs rejected without raising ValueError ---
        for bad_url in (
            "https://www.irs.gov:abc/a",
            "https://www.irs.gov:70000/a",
            "https://a..b/x",
            "https://[",
            "https://",
            "https://badhost/x",
        ):
            self.assertFalse(is_valid_evidence_url(bad_url), f"Must return False cleanly for: {bad_url}")

        st: dict[str, Any] = {
            "p1_mark_indirect_truncated": False,
            "p1_replace_legacy_tx": False,
            "p3_remove_orig_keep_sibling": False,
            "p6_wrong_center": True,
            "calls": [],
        }

        class _R8Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: dict[str, Any], code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                st["calls"].append(self.path)

                if parsed.path == "/api/v1/search":
                    self._send({"data": {"results": []}})
                    return

                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    if eid == "bill:119-hr-9501":
                        # R8-P2-3: Entity payload carries its own fallback edges while neighborhood is null!
                        self._send(
                            {
                                "data": {
                                    "entity_id": eid,
                                    "kind": "bill",
                                    "label": "Bill 9501",
                                    "edges": [
                                        {
                                            "edge_id": "fallback-ent-edge",
                                            "source": "lobbying:5:5",
                                            "target": eid,
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "connection_what": "Fallback entity edge",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://lda.senate.gov/system/public/",
                                            "conclusion_scope": "Filing only.",
                                        }
                                    ],
                                }
                            }
                        )
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": f"Ent {eid}"}})
                    return

                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R8-P1-1: Direct edge later contradicted as indirect in truncated response; plus legacy replacement
                    if eid in ("ein:950000001", "ein:950000002"):
                        if st["p1_replace_legacy_tx"]:
                            edges = [
                                {
                                    "edge_id": "new-tx-2",
                                    "source": "ein:950000001",
                                    "target": "ein:950000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": "Replacement grant",
                                    "connection_when": "2025-06-01",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "Schedule I only.",
                                }
                            ]
                            trunc = False
                        elif st["p1_mark_indirect_truncated"]:
                            edges = [
                                {
                                    "edge_id": "contra-1",
                                    "source": "ein:950000001",
                                    "target": "ein:950000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "hop": 1,
                                    "is_direct": False,
                                    "connection_what": "Now marked indirect",
                                    "connection_when": "2025-01-10",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "Schedule I only.",
                                }
                            ]
                            trunc = True
                        else:
                            edges = [
                                {
                                    "edge_id": "contra-1",
                                    "source": "ein:950000001",
                                    "target": "ein:950000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": "Initially direct grant",
                                    "connection_when": "2025-01-10",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "Schedule I only.",
                                }
                            ]
                            trunc = False
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:950000001", "kind": "ein", "label": "C1 A"},
                                        {"id": "ein:950000002", "kind": "ein", "label": "C1 B"},
                                    ],
                                    "edges": edges,
                                    "stats": {"truncated": trunc},
                                }
                            }
                        )
                        return

                    # R8-P1-2: Conflicting endpoint responses for the same edge_id!
                    if eid == "ein:951000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "EP1"},
                                    "nodes": [
                                        {"id": "ein:951000001", "kind": "ein", "label": "EP1"},
                                        {"id": "ein:951000002", "kind": "ein", "label": "EP2"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "conflict-eid-1",
                                            "source": "ein:951000001",
                                            "target": "ein:951000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Grant claim",
                                            "connection_when": "2025-02-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return
                    if eid == "ein:951000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "EP2"},
                                    "nodes": [
                                        {"id": "ein:951000001", "kind": "ein", "label": "EP1"},
                                        {"id": "ein:951000002", "kind": "ein", "label": "EP2"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "conflict-eid-1",
                                            "source": "ein:951000001",
                                            "target": "ein:951000002",
                                            "type": "GRANTED_TO",
                                            "state": "excluded",
                                            "connection_what": "Grant claim",
                                            "connection_when": "2025-02-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R8-P1-3: Second reciprocal save checks legacy transaction
                    if eid in ("ein:952000001", "ein:952000002"):
                        edges = [
                            {
                                "edge_id": "recip-b-to-a",
                                "source": "ein:952000002",
                                "target": "ein:952000001",
                                "type": "GRANTED_TO",
                                "state": "verified",
                                "connection_what": "Reciprocal B->A",
                                "connection_when": "2025-04-01",
                                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                "conclusion_scope": "Schedule I only.",
                            }
                        ]
                        if not st["p3_remove_orig_keep_sibling"]:
                            edges.append(
                                {
                                    "edge_id": "orig-a-to-b",
                                    "source": "ein:952000001",
                                    "target": "ein:952000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": "Original A->B",
                                    "connection_when": "2025-03-01",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "Schedule I only.",
                                }
                            )
                        else:
                            edges.append(
                                {
                                    "edge_id": "other-a-to-b",
                                    "source": "ein:952000001",
                                    "target": "ein:952000002",
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": "Different A->B sibling",
                                    "connection_when": "2025-05-01",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "Schedule I only.",
                                }
                            )
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:952000001", "kind": "ein", "label": "P3 A"},
                                        {"id": "ein:952000002", "kind": "ein", "label": "P3 B"},
                                    ],
                                    "edges": edges,
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R8-P1-4: Truncated single generated grant vs legacy missing-ID pin
                    if eid in ("ein:953000001", "ein:953000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:953000001", "kind": "ein", "label": "P4 A"},
                                        {"id": "ein:953000002", "kind": "ein", "label": "P4 B"},
                                    ],
                                    "edges": [
                                        {
                                            "source": "ein:953000001",
                                            "target": "ein:953000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Different generated grant in truncated page",
                                            "connection_when": "2025-08-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": True},
                                }
                            }
                        )
                        return

                    # R8-P1-6: Multi-hop 2nd neighborhood wrong center OR truncated propagation
                    if eid == "ein:954000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "MH A"},
                                    "nodes": [
                                        {"id": "ein:954000001", "kind": "ein", "label": "MH A"},
                                        {"id": "ein:954000002", "kind": "ein", "label": "MH B"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "mh-ab",
                                            "source": "ein:954000001",
                                            "target": "ein:954000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Hop 1 A->B",
                                            "connection_when": "2025-01-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return
                    if eid == "ein:954000002":
                        self._send(
                            {
                                "data": {
                                    "center": {
                                        "id": "ein:999999998" if st["p6_wrong_center"] else eid,
                                        "kind": "ein",
                                        "label": "WRONG" if st["p6_wrong_center"] else "MH B",
                                    },
                                    "nodes": [
                                        {"id": "ein:954000002", "kind": "ein", "label": "MH B"},
                                        {"id": "ein:954000003", "kind": "ein", "label": "MH C"},
                                    ],
                                    "edges": [
                                        {
                                            "edge_id": "mh-bc",
                                            "source": "ein:954000002",
                                            "target": "ein:954000003",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Hop 2 B->C",
                                            "connection_when": "2025-02-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": True},
                                }
                            }
                        )
                        return

                    # R8-P2-3: Null neighborhood payload!
                    if eid == "bill:119-hr-9501":
                        self._send({"data": None})
                        return

                    # R8-P2-5: Two simultaneous no-edge_id grants differing ONLY in financial total ($100 vs $500)
                    if eid in ("ein:955000001", "ein:955000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [
                                        {"id": "ein:955000001", "kind": "ein", "label": "SIM A"},
                                        {"id": "ein:955000002", "kind": "ein", "label": "SIM B"},
                                    ],
                                    "edges": [
                                        {
                                            "source": "ein:955000001",
                                            "target": "ein:955000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Schedule I grant",
                                            "connection_when": "2025-03-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                            "attributes": {"total_usd": "100"},
                                        },
                                        {
                                            "source": "ein:955000001",
                                            "target": "ein:955000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Schedule I grant",
                                            "connection_when": "2025-03-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                            "attributes": {"total_usd": "500"},
                                        },
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R8Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R8-P1-1: Truncated indirect contradiction evicts direct cache -> offline save in 2nd case FAILS ---
                adapter.neighbors("ein:950000001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:950000001", "ein:950000002", "grant", edge_id="contra-1"))
                st["p1_mark_indirect_truncated"] = True
                nbr_ind = adapter.neighbors("ein:950000001")
                self.assertFalse(nbr_ind["edges"][0]["is_direct"])
                client.offline = True
                try:
                    c_other = cases.respond({"action": "create", "name": "R8 Second Case Offline"})
                    with self.assertRaises(ValueError):
                        cases.respond({"action": "save", "case": c_other["id"], "kind": "pin", "id": "ein:950000001", "peer": "ein:950000002", "relation": "grant", "outgoing": True, "edge_id": "contra-1"})
                finally:
                    client.offline = False

                # R8-P1-1 part 2: Legacy `live_edge` replacement transaction evicts obsolete legacy receipt in BOTH directions
                with closing(sqlite3.connect(adapter.cache_path)) as cdb:
                    old_payload = json.dumps(
                        {
                            "edge_id": "old-tx-1",
                            "peer": {"id": "ein:950000002", "kind": "ein", "label": "C1 B"},
                            "source_node": {"id": "ein:950000001", "kind": "ein", "label": "C1 A"},
                            "target_node": {"id": "ein:950000002", "kind": "ein", "label": "C1 B"},
                            "relation": "grant",
                            "date": "2025-01-01",
                            "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                            "outgoing": True,
                            "is_direct": True,
                            "hop": 1,
                            "claim": "Old tx",
                            "limit": "Schedule I only.",
                            "evidence_state": "verified",
                        }
                    )
                    cdb.execute("INSERT OR REPLACE INTO live_edge VALUES(?,?,?,?,?)", ("ein:950000001", "ein:950000002", "grant", old_payload, "2026-12-20T00:00:00Z"))
                    cdb.execute("INSERT OR REPLACE INTO live_edge VALUES(?,?,?,?,?)", ("ein:950000002", "ein:950000001", "grant", old_payload, "2026-12-20T00:00:00Z"))
                    cdb.commit()
                st["p1_replace_legacy_tx"] = True
                adapter.neighbors("ein:950000001")
                with closing(sqlite3.connect(adapter.cache_path)) as cdb:
                    rem_leg = cdb.execute("SELECT COUNT(*) FROM live_edge WHERE root IN ('ein:950000001','ein:950000002')").fetchone()[0]
                self.assertEqual(rem_leg, 0, "obsolete legacy live_edge receipt must be pruned in both directions")

                # --- R8-P1-2: Conflicting endpoint evidence CANNOT produce a verified pin or checked finding ---
                c_conf = cases.respond({"action": "create", "name": "R8 Conflict"})
                cases.respond({"action": "save", "case": c_conf["id"], "kind": "pin", "id": "ein:951000001", "peer": "ein:951000002", "relation": "grant", "outgoing": True, "edge_id": "conflict-eid-1"})
                o_conf = cases.respond({"action": "open", "case": c_conf["id"]})
                conf_entry = o_conf["entries"][0]
                self.assertTrue(conf_entry["data"].get("needs_review"))
                self.assertNotEqual(conf_entry["data"]["edge"]["evidence_state"], "verified")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:951000001", "ein:951000002", "grant", edge_id="conflict-eid-1"))
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c_conf["id"], "title": "Cannot check conflict", "status": "checked", "sources": [{"kind": "pin", "id": conf_entry["key"], "role": "supports"}]})

                # --- R8-P1-3: SECOND save of existing reciprocal pin STILL detects vanished legacy pin! ---
                c_rec = cases.respond({"action": "create", "name": "R8 Second Reciprocal"})
                cid_rec = c_rec["id"]
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "r8-leg-pin",
                            cid_rec,
                            "pin",
                            _cb.pin_token("ein:952000001", "ein:952000002", "grant"),
                            json.dumps(
                                {
                                    "center": {"id": "ein:952000001", "kind": "ein", "label": "P3 A"},
                                    "edge": {
                                        "edge_id": "orig-a-to-b",
                                        "peer": {"id": "ein:952000002", "kind": "ein", "label": "P3 B"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Original A->B",
                                        "date": "2025-03-01",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "limit": "Schedule I only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                f_rec = cases.respond({"action": "saveFinding", "case": cid_rec, "title": "Legacy A->B", "status": "checked", "sources": [{"kind": "pin", "id": "r8-leg-pin", "role": "supports"}]})
                # 1st reciprocal save while orig-a-to-b is still present -> legacy stays verified
                cases.respond({"action": "save", "case": cid_rec, "kind": "pin", "id": "ein:952000001", "peer": "ein:952000002", "relation": "grant", "outgoing": False, "edge_id": "recip-b-to-a"})
                # Now remove orig-a-to-b (keeping a different A->B sibling) and save reciprocal a SECOND time!
                st["p3_remove_orig_keep_sibling"] = True
                cases.respond({"action": "save", "case": cid_rec, "kind": "pin", "id": "ein:952000001", "peer": "ein:952000002", "relation": "grant", "outgoing": False, "edge_id": "recip-b-to-a"})
                o_rec = cases.respond({"action": "open", "case": cid_rec})
                leg_after_2nd = next(it for it in o_rec["entries"] if it["key"] == "r8-leg-pin")
                self.assertTrue(leg_after_2nd["data"].get("needs_review"))
                self.assertEqual(leg_after_2nd["data"]["edge"]["evidence_state"], "unconfirmed")
                b_rec = cases.respond({"action": "board", "case": cid_rec})
                f_rec_after = next(f for f in b_rec["findings"] if f["id"] == f_rec["id"])
                self.assertEqual(f_rec_after["status"], "draft")
                self.assertTrue(f_rec_after.get("needs_review"))

                # --- R8-P1-4: Truncated response NEVER overwrites legacy pin without edge_id ---
                c_tr = cases.respond({"action": "create", "name": "R8 Truncated Legacy"})
                cid_tr = c_tr["id"]
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "r8-trunc-leg",
                            cid_tr,
                            "pin",
                            _cb.pin_token("ein:953000001", "ein:953000002", "grant"),
                            json.dumps(
                                {
                                    "center": {"id": "ein:953000001", "kind": "ein", "label": "P4 A"},
                                    "edge": {
                                        "peer": {"id": "ein:953000002", "kind": "ein", "label": "P4 B"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Original legacy grant before truncation",
                                        "date": "2025-01-01",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "limit": "Schedule I only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                cases.respond({"action": "save", "case": cid_tr, "kind": "pin", "id": "ein:953000001", "peer": "ein:953000002", "relation": "grant", "outgoing": True})
                o_tr = cases.respond({"action": "open", "case": cid_tr})
                orig_tr = next(it for it in o_tr["entries"] if it["key"] == "r8-trunc-leg")
                self.assertIn("Original legacy grant", orig_tr["data"]["edge"]["claim"])
                self.assertTrue(orig_tr["data"].get("needs_review"))
                self.assertEqual(len([it for it in o_tr["entries"] if it["kind"] == "pin"]), 2)

                # --- R8-P1-6: Multi-hop validates every hop center AND propagates truncation ---
                st["p6_wrong_center"] = True
                mh_bad = client.get_graph_multi_hop("ein:954000001", depth=2)
                self.assertEqual(mh_bad["status"], "invalid_payload")
                self.assertIsNone(mh_bad["data"])
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.neighbors("ein:954000001", depth=2)

                st["p6_wrong_center"] = False
                mh_trunc = client.get_graph_multi_hop("ein:954000001", depth=2)
                self.assertEqual(mh_trunc["status"], "ok")
                self.assertTrue(mh_trunc["data"]["data"]["stats"]["truncated"])
                nbr_trunc = adapter.neighbors("ein:954000001", depth=2)
                self.assertTrue(nbr_trunc["truncated"])

                # --- R8-P2-3: Null neighborhood raises LiveApiInvalidPayload and NEVER falls back to entity edges ---
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.neighbors("bill:119-hr-9501")
                inv_null_nbr = run_bill_to_lobbying_investigation("119-hr-9501", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv_null_nbr["status"], "invalid_payload")
                self.assertIsNone(inv_null_nbr["counts"])
                self.assertEqual(inv_null_nbr["verified_edges"], [])

                # --- R8-P2-5: Simultaneous no-edge_id grants differing ONLY in total_usd ($100 vs $500) BOTH survive ---
                sim_nbr = adapter.neighbors("ein:955000001")
                self.assertEqual(len(sim_nbr["edges"]), 2)
                sim_totals = sorted(e["attributes"]["total_usd"] for e in sim_nbr["edges"])
                self.assertEqual(sim_totals, ["100", "500"])
                self.assertEqual(len({e["edge_id"] for e in sim_nbr["edges"]}), 2)

                # --- R8-P2-2: Whole-token bill parsing rejects 119-hr-6.5, 119-hr-6A, 119-hr- with ZERO search calls ---
                srv, _ = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=td_path / "ws_r8",
                    allow_demo=False,
                    api_base_url=mock_base,
                    _allow_loopback_for_tests=True,
                )
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)
                    calls_before = len(st["calls"])
                    for bad_q in ("Check 119-hr-6.5", "Check 119-hr-6A", "Check 119-hr-", "Check H.R. 6.5", "Check H.R. 6A"):
                        req = urllib.request.Request(
                            f"{base}/api/local/ask",
                            data=json.dumps({"question": bad_q}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Origin": base, "X-ChatWith-CSRF": csrf},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(body["live_evidence"]["mode"], "bill_invalid", bad_q)
                    self.assertEqual(len(st["calls"]), calls_before)
                finally:
                    srv.shutdown()
                    srv.server_close()
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()


    def test_codex_r9_all_six_p1_and_three_p2_invariants(self) -> None:
        """Exhaustive regression suite covering every single Round 9 P1 and P2 finding."""
        from app import case_board as _cb
        from graph.live_adapter import LiveEdgeNotConfirmedError
        from sources.live_api import has_complete_four_part_evidence, is_valid_evidence_date

        # --- R9-P1-6: Malformed timestamps & invalid TZ offsets rejected ---
        for bad_ts in (
            "2025-03-10T12:30:00+25:99",
            "2025-03-10T2:61:00Z",
            "2025-03-10Tbogus",
            "2025-03-10T12:30:00+15:00",
            "2025-03-10 25:99:00",
            "2025-03-10T",
        ):
            self.assertFalse(is_valid_evidence_date(bad_ts), f"Must reject invalid timestamp: {bad_ts}")
            self.assertFalse(
                has_complete_four_part_evidence("Valid claim", bad_ts, "https://www.irs.gov/x", "Valid limit"),
                f"4-part validator must reject {bad_ts}",
            )
        for ok_ts in ("2025-03-10T12:30:00Z", "2025-03-10T12:30:00-05:00", "2025-03-10T12:30:00+14:00", "2025-03-10 12:30:00"):
            self.assertTrue(is_valid_evidence_date(ok_ts), f"Must accept valid timestamp: {ok_ts}")

        st: dict[str, Any] = {
            "r1_nourl_indirect": False,
            "r4_dispute_legacy": False,
            "calls": [],
        }

        class _R9Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                st["calls"].append(self.path)

                if parsed.path == "/api/v1/search":
                    self._send({"data": {"results": []}})
                    return

                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    if eid == "bill:119-hr-9601":
                        self._send({"data": None})
                        return
                    if eid == "bill:119-hr-9602":
                        self._send({"data": []})
                        return
                    if eid == "bill:119-hr-9603":
                        self._send({"data": {}})
                        return
                    if eid == "bill:119-hr-9604":
                        # Entity has fallback edges while neighborhood returns invalid JSON!
                        self._send(
                            {
                                "data": {
                                    "entity_id": eid,
                                    "kind": "bill",
                                    "label": "Bill 9604",
                                    "edges": [
                                        {
                                            "edge_id": "ent-fallback",
                                            "source": "lobbying:4:4",
                                            "target": eid,
                                            "type": "NAMED_IN_LD2",
                                            "state": "verified",
                                            "connection_what": "Fallback edge",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://lda.senate.gov/system/public/",
                                            "conclusion_scope": "Filing only.",
                                        }
                                    ],
                                }
                            }
                        )
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": f"Ent {eid}"}})
                    return

                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R9-P2-1: Invalid JSON on neighborhood
                    if eid == "bill:119-hr-9604":
                        bad = b"{invalid json"
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(bad)))
                        self.end_headers()
                        self.wfile.write(bad)
                        return

                    # R9-P2-1: hop="unknown"
                    if eid == "ein:960000099":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "BAD HOP"},
                                    "edges": [
                                        {
                                            "edge_id": "bad-hop-1",
                                            "source": eid,
                                            "target": "ein:960000098",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "hop": "unknown",
                                            "connection_what": "Bad hop",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Scope.",
                                        }
                                    ],
                                }
                            }
                        )
                        return

                    # R9-P1-1a: Endpoint A says verified direct; Endpoint B says is_direct=False!
                    if eid == "ein:961000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "A"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "A"}, {"id": "ein:961000002", "kind": "ein", "label": "B"}],
                                    "edges": [
                                        {
                                            "edge_id": "cross-ind-1",
                                            "source": "ein:961000001",
                                            "target": "ein:961000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Direct grant claim",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return
                    if eid == "ein:961000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "B"},
                                    "nodes": [{"id": "ein:961000001", "kind": "ein", "label": "A"}, {"id": eid, "kind": "ein", "label": "B"}],
                                    "edges": [
                                        {
                                            "edge_id": "cross-ind-1",
                                            "source": "ein:961000001",
                                            "target": "ein:961000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "is_direct": False,
                                            "hop": 2,
                                            "connection_what": "Marked indirect on B",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R9-P1-1b: Truncated response marks grant indirect WITHOUT source_url!
                    if eid in ("ein:961500001", "ein:961500002"):
                        if not st["r1_nourl_indirect"]:
                            edge_obj = {
                                "edge_id": "nourl-ind-1",
                                "source": "ein:961500001",
                                "target": "ein:961500002",
                                "type": "GRANTED_TO",
                                "state": "verified",
                                "connection_what": "Direct initially",
                                "connection_when": "2025-03-10",
                                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                "conclusion_scope": "Schedule I only.",
                            }
                            trunc = False
                        else:
                            edge_obj = {
                                "edge_id": "nourl-ind-1",
                                "source": "ein:961500001",
                                "target": "ein:961500002",
                                "type": "GRANTED_TO",
                                "state": "verified",
                                "is_direct": False,
                                "connection_what": "Indirect without URL",
                                "connection_when": "2025-03-10",
                                "conclusion_scope": "Schedule I only.",
                            }
                            trunc = True
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [{"id": "ein:961500001", "kind": "ein", "label": "NA"}, {"id": "ein:961500002", "kind": "ein", "label": "NB"}],
                                    "edges": [edge_obj],
                                    "stats": {"truncated": trunc},
                                }
                            }
                        )
                        return

                    # R9-P1-2a: Conflicting conclusion_scope across endpoints
                    if eid == "ein:962000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "LA"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "LA"}, {"id": "ein:962000002", "kind": "ein", "label": "LB"}],
                                    "edges": [
                                        {
                                            "edge_id": "limit-conf-1",
                                            "source": "ein:962000001",
                                            "target": "ein:962000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Same grant claim",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Scope version A.",
                                        }
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:962000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "LB"},
                                    "nodes": [{"id": "ein:962000001", "kind": "ein", "label": "LA"}, {"id": eid, "kind": "ein", "label": "LB"}],
                                    "edges": [
                                        {
                                            "edge_id": "limit-conf-1",
                                            "source": "ein:962000001",
                                            "target": "ein:962000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Same grant claim",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Contradictory scope version B.",
                                        }
                                    ],
                                }
                            }
                        )
                        return

                    # R9-P1-2b: Same SINGLE endpoint returns verified AND excluded duplicate copies of same edge_id!
                    if eid in ("ein:962500001", "ein:962500002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [{"id": "ein:962500001", "kind": "ein", "label": "DA"}, {"id": "ein:962500002", "kind": "ein", "label": "DB"}],
                                    "edges": [
                                        {
                                            "edge_id": "dup-same-resp-1",
                                            "source": "ein:962500001",
                                            "target": "ein:962500002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Dup grant",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        },
                                        {
                                            "edge_id": "dup-same-resp-1",
                                            "source": "ein:962500001",
                                            "target": "ein:962500002",
                                            "type": "GRANTED_TO",
                                            "state": "excluded",
                                            "connection_what": "Dup grant",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        },
                                    ],
                                }
                            }
                        )
                        return

                    # R9-P1-3: Depth-2 multi-hop conflict + browsing Endpoint A alone must NEVER restore verified cache!
                    if eid == "ein:963000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "MHA"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "MHA"}, {"id": "ein:963000002", "kind": "ein", "label": "MHB"}],
                                    "edges": [
                                        {
                                            "edge_id": "mh-conf-1",
                                            "source": "ein:963000001",
                                            "target": "ein:963000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "MH grant",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:963000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "MHB"},
                                    "nodes": [{"id": "ein:963000001", "kind": "ein", "label": "MHA"}, {"id": eid, "kind": "ein", "label": "MHB"}],
                                    "edges": [
                                        {
                                            "edge_id": "mh-conf-1",
                                            "source": "ein:963000001",
                                            "target": "ein:963000002",
                                            "type": "GRANTED_TO",
                                            "state": "excluded",
                                            "connection_what": "MH grant",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                }
                            }
                        )
                        return

                    # R9-P1-4: Reciprocal save when original legacy ID still exists but becomes disputed/changed!
                    if eid == "ein:964000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "R4A"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "R4A"}, {"id": "ein:964000002", "kind": "ein", "label": "R4B"}],
                                    "edges": [
                                        {
                                            "edge_id": "r4-leg-1",
                                            "source": "ein:964000001",
                                            "target": "ein:964000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Original legacy grant",
                                            "connection_when": "2025-03-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                            "attributes": {"total_usd": "100"},
                                        },
                                        {
                                            "edge_id": "r4-recip-1",
                                            "source": "ein:964000002",
                                            "target": "ein:964000001",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Reciprocal grant",
                                            "connection_when": "2025-04-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        },
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:964000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "R4B"},
                                    "nodes": [{"id": "ein:964000001", "kind": "ein", "label": "R4A"}, {"id": eid, "kind": "ein", "label": "R4B"}],
                                    "edges": [
                                        {
                                            "edge_id": "r4-leg-1",
                                            "source": "ein:964000001",
                                            "target": "ein:964000002",
                                            "type": "GRANTED_TO",
                                            "state": "excluded" if st["r4_dispute_legacy"] else "verified",
                                            "connection_what": "Original legacy grant",
                                            "connection_when": "2025-03-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                            "attributes": {"total_usd": "500" if st["r4_dispute_legacy"] else "100"},
                                        },
                                        {
                                            "edge_id": "r4-recip-1",
                                            "source": "ein:964000002",
                                            "target": "ein:964000001",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Reciprocal grant",
                                            "connection_when": "2025-04-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        },
                                    ],
                                }
                            }
                        )
                        return

                    # R9-P1-5: Truncated cache used offline vs missing-ID legacy pin
                    if eid in ("ein:965000001", "ein:965000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [{"id": "ein:965000001", "kind": "ein", "label": "O5A"}, {"id": "ein:965000002", "kind": "ein", "label": "O5B"}],
                                    "edges": [
                                        {
                                            "edge_id": "trunc-cached-grant",
                                            "source": "ein:965000001",
                                            "target": "ein:965000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Different grant from truncated cache",
                                            "connection_when": "2025-05-01",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": True},
                                }
                            }
                        )
                        return

                    # R9-P2-3: 7 eligible neighbors with default max_frontier=6 -> MUST set truncated=True!
                    if eid == "ein:966000000":
                        nodes = [{"id": eid, "kind": "ein", "label": "HUB"}]
                        edges = []
                        for idx in range(1, 8):
                            nid = f"ein:96600000{idx}"
                            nodes.append({"id": nid, "kind": "ein", "label": f"N{idx}"})
                            edges.append(
                                {
                                    "edge_id": f"hub-e-{idx}",
                                    "source": eid,
                                    "target": nid,
                                    "type": "GRANTED_TO",
                                    "state": "verified",
                                    "connection_what": f"Grant {idx}",
                                    "connection_when": "2025-01-01",
                                    "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                    "conclusion_scope": "Schedule I only.",
                                }
                            )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "HUB"}, "nodes": nodes, "edges": edges, "stats": {"truncated": False}}})
                        return
                    if eid.startswith("ein:96600000"):
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "nodes": [{"id": eid, "kind": "ein", "label": eid}], "edges": [], "stats": {"truncated": False}}})
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R9Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R9-P1-1a: Cross-endpoint indirect contradiction blocks direct pin ---
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    adapter.verify_edge("ein:961000001", "ein:961000002", "grant", outgoing=True, edge_id="cross-ind-1", force_refresh=True)

                # --- R9-P1-1b: Truncated indirect contradiction WITHOUT source_url evicts cached direct pin ---
                adapter.neighbors("ein:961500001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:961500001", "ein:961500002", "grant", edge_id="nourl-ind-1"))
                st["r1_nourl_indirect"] = True
                adapter.neighbors("ein:961500001")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:961500001", "ein:961500002", "grant", edge_id="nourl-ind-1"))

                # --- R9-P1-2a: Conflicting conclusion_scope across endpoints blocks checked finding ---
                c_lim = cases.respond({"action": "create", "name": "R9 Limit Conflict"})
                cases.respond({"action": "save", "case": c_lim["id"], "kind": "pin", "id": "ein:962000001", "peer": "ein:962000002", "relation": "grant", "outgoing": True, "edge_id": "limit-conf-1"})
                o_lim = cases.respond({"action": "open", "case": c_lim["id"]})
                self.assertTrue(o_lim["entries"][0]["data"].get("needs_review"))
                self.assertEqual(o_lim["entries"][0]["data"]["edge"]["evidence_state"], "unconfirmed")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c_lim["id"], "title": "Bad limit conflict", "status": "checked", "sources": [{"kind": "pin", "id": o_lim["entries"][0]["key"], "role": "supports"}]})

                # --- R9-P1-2b: Duplicate verified + excluded within ONE response blocks checked finding ---
                c_dup = cases.respond({"action": "create", "name": "R9 Single-Resp Dup Conflict"})
                cases.respond({"action": "save", "case": c_dup["id"], "kind": "pin", "id": "ein:962500001", "peer": "ein:962500002", "relation": "grant", "outgoing": True, "edge_id": "dup-same-resp-1"})
                o_dup = cases.respond({"action": "open", "case": c_dup["id"]})
                self.assertTrue(o_dup["entries"][0]["data"].get("needs_review"))
                self.assertEqual(o_dup["entries"][0]["data"]["edge"]["evidence_state"], "excluded")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c_dup["id"], "title": "Bad dup", "status": "checked", "sources": [{"kind": "pin", "id": o_dup["entries"][0]["key"], "role": "supports"}]})

                # --- R9-P1-3: Multi-hop depth=2 reconciles conflict & browsing Endpoint A alone NEVER restores verified cache ---
                nbr_mh = adapter.neighbors("ein:963000001", depth=2)
                mh_edge = next(e for e in nbr_mh["edges"] if e["edge_id"] == "mh-conf-1")
                self.assertEqual(mh_edge["evidence_state"], "excluded")
                # Browse Endpoint A alone (which still claims verified): must NOT restore verified cache!
                nbr_single = adapter.neighbors("ein:963000001", depth=1)
                self.assertEqual(nbr_single["edges"][0]["evidence_state"], "excluded")
                client.offline = True
                try:
                    c_mh2 = cases.respond({"action": "create", "name": "R9 MH Offline Second Case"})
                    with self.assertRaises(ValueError):
                        cases.respond({"action": "save", "case": c_mh2["id"], "kind": "pin", "id": "ein:963000001", "peer": "ein:963000002", "relation": "grant", "outgoing": True, "edge_id": "mh-conf-1"})
                finally:
                    client.offline = False

                # --- R9-P1-4: Reciprocal save flags disputed existing legacy ID and downgrades checked finding ---
                c_r4 = cases.respond({"action": "create", "name": "R9 Legacy Disputed"})
                cid_r4 = c_r4["id"]
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "r9-leg-pin",
                            cid_r4,
                            "pin",
                            _cb.pin_token("ein:964000001", "ein:964000002", "grant"),
                            json.dumps(
                                {
                                    "center": {"id": "ein:964000001", "kind": "ein", "label": "R4A"},
                                    "edge": {
                                        "edge_id": "r4-leg-1",
                                        "peer": {"id": "ein:964000002", "kind": "ein", "label": "R4B"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Original legacy grant",
                                        "date": "2025-03-01",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "limit": "Schedule I only.",
                                        "proof": "Reported total: $100",
                                        "attributes": {"total_usd": "100"},
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                f_r4 = cases.respond({"action": "saveFinding", "case": cid_r4, "title": "Checked legacy", "status": "checked", "sources": [{"kind": "pin", "id": "r9-leg-pin", "role": "supports"}]})
                cases.respond({"action": "save", "case": cid_r4, "kind": "pin", "id": "ein:964000001", "peer": "ein:964000002", "relation": "grant", "outgoing": False, "edge_id": "r4-recip-1"})
                st["r4_dispute_legacy"] = True
                cases.respond({"action": "save", "case": cid_r4, "kind": "pin", "id": "ein:964000001", "peer": "ein:964000002", "relation": "grant", "outgoing": False, "edge_id": "r4-recip-1"})
                o_r4 = cases.respond({"action": "open", "case": cid_r4})
                leg_r4 = next(it for it in o_r4["entries"] if it["key"] == "r9-leg-pin")
                self.assertTrue(leg_r4["data"].get("needs_review"))
                self.assertEqual(leg_r4["data"]["edge"]["evidence_state"], "excluded")
                b_r4 = cases.respond({"action": "board", "case": cid_r4})
                f_r4_after = next(f for f in b_r4["findings"] if f["id"] == f_r4["id"])
                self.assertEqual(f_r4_after["status"], "draft")
                self.assertTrue(f_r4_after.get("needs_review"))

                # --- R9-P1-5: Offline save NEVER overwrites missing-ID legacy pin from truncated cache ---
                adapter.neighbors("ein:965000001")
                c_r5 = cases.respond({"action": "create", "name": "R9 Offline Legacy Guard"})
                cid_r5 = c_r5["id"]
                with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                    fdb.execute(
                        "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                        (
                            "r9-off-leg",
                            cid_r5,
                            "pin",
                            _cb.pin_token("ein:965000001", "ein:965000002", "grant"),
                            json.dumps(
                                {
                                    "center": {"id": "ein:965000001", "kind": "ein", "label": "O5A"},
                                    "edge": {
                                        "peer": {"id": "ein:965000002", "kind": "ein", "label": "O5B"},
                                        "outgoing": True,
                                        "relation": "grant",
                                        "evidence_state": "verified",
                                        "claim": "Historical legacy grant",
                                        "date": "2025-01-01",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "limit": "Schedule I only.",
                                    },
                                }
                            ),
                            "2026-12-20T00:00:00Z",
                        ),
                    )
                    fdb.commit()
                client.offline = True
                try:
                    cases.respond({"action": "save", "case": cid_r5, "kind": "pin", "id": "ein:965000001", "peer": "ein:965000002", "relation": "grant", "outgoing": True, "edge_id": "trunc-cached-grant"})
                    o_r5 = cases.respond({"action": "open", "case": cid_r5})
                    orig_r5 = next(it for it in o_r5["entries"] if it["key"] == "r9-off-leg")
                    self.assertEqual(orig_r5["data"]["edge"]["claim"], "Historical legacy grant")
                    self.assertTrue(orig_r5["data"].get("needs_review"))
                    self.assertEqual(len([it for it in o_r5["entries"] if it["kind"] == "pin"]), 2)
                finally:
                    client.offline = False

                # --- R9-P2-1: Malformed entity envelopes, bad JSON neighborhood, hop="unknown" -> invalid_payload ---
                for bad_ent in ("bill:119-hr-9601", "bill:119-hr-9602", "bill:119-hr-9603"):
                    er = client.get_entity(bad_ent)
                    self.assertEqual(er["status"], "invalid_payload", bad_ent)
                    self.assertIsNone(er["data"])
                inv_badjson = run_bill_to_lobbying_investigation("119-hr-9604", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv_badjson["status"], "invalid_payload")
                self.assertIsNone(inv_badjson["counts"])
                self.assertEqual(inv_badjson["verified_edges"], [])
                bad_hop_mh = client.get_graph_multi_hop("ein:960000099", depth=2)
                self.assertEqual(bad_hop_mh["status"], "invalid_payload")
                self.assertIsNone(bad_hop_mh["data"])

                # --- R9-P2-3: 7 eligible neighbors capped by max_frontier=6 -> truncated=True ---
                hub_mh = client.get_graph_multi_hop("ein:966000000", depth=2, max_frontier=6)
                self.assertEqual(hub_mh["status"], "ok")
                self.assertTrue(hub_mh["data"]["data"]["stats"]["truncated"])

                # --- R9-P2-2: Compact S.6A / S.6.5 and comma separators 119-hr-1,968 / H.R. 1,968 -> bill_invalid ---
                srv, _ = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=td_path / "ws_r9",
                    allow_demo=False,
                    api_base_url=mock_base,
                    _allow_loopback_for_tests=True,
                )
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)
                    calls_before = len(st["calls"])
                    for q_bad in ("Check S.6A", "Check S.6.5", "Check 119-hr-1,968", "Check H.R. 1,968 in the 119th Congress"):
                        req = urllib.request.Request(
                            f"{base}/api/local/ask",
                            data=json.dumps({"question": q_bad}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Origin": base, "X-ChatWith-CSRF": csrf},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(body["live_evidence"]["mode"], "bill_invalid", q_bad)
                    self.assertEqual(len(st["calls"]), calls_before)
                finally:
                    srv.shutdown()
                    srv.server_close()
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()


    def test_codex_r10_all_nine_p1_and_four_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 9 P1 and 4 P2 Round 10 findings."""
        from app import case_board as _cb
        from sources.live_api import is_valid_evidence_date

        # --- R10-P1-8: Malformed timestamps (lowercase t, 3-digit sec/min, trailing bogus) rejected ---
        for bad_ts in (
            "2025-03-10 12:30:999",
            "2025-03-10 25:999:00",
            "2025-03-10 12:30:00bogus",
            "2025-03-10t25:99:99Z",
            "2025-03-10bogus",
        ):
            self.assertFalse(is_valid_evidence_date(bad_ts), f"Must reject: {bad_ts}")
        self.assertTrue(is_valid_evidence_date("2025-03-10t12:30:00z"))

        st: dict[str, Any] = {
            "p1_b_mode": "excluded",  # excluded -> trunc_empty -> empty -> 404 -> agreed
            "p2_a_indirect_nourl": False,
            "p7_exclude_modern": False,
            "calls": [],
        }

        class _R10Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                st["calls"].append(self.path)

                if parsed.path == "/api/v1/search":
                    self._send({"data": {"results": []}})
                    return

                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    if eid == "bill:119-hr-9701":
                        # R10-P2-3: contradictory entity_id vs id
                        self._send({"data": {"entity_id": eid, "id": "bill:119-hr-9999", "kind": "bill", "label": "Contradictory"}})
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": f"Ent {eid}"}})
                    return

                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R10-P1-1 & R10-P2-4: Conflict lock cannot be cleared by truncated/empty/404; full agreement DOES clear & re-cache!
                    if eid == "ein:971000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "C1A"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "C1A"}, {"id": "ein:971000002", "kind": "ein", "label": "C1B"}],
                                    "edges": [
                                        {
                                            "edge_id": "p1-lock-1",
                                            "source": "ein:971000001",
                                            "target": "ein:971000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Grant lock test",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return
                    if eid == "ein:971000002":
                        mode_b = st["p1_b_mode"]
                        if mode_b == "404":
                            self._send({"error": "not found"}, 404)
                            return
                        if mode_b == "trunc_empty":
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C1B"}, "nodes": [{"id": eid, "kind": "ein", "label": "C1B"}], "edges": [], "stats": {"truncated": True}}})
                            return
                        if mode_b == "empty":
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C1B"}, "nodes": [{"id": eid, "kind": "ein", "label": "C1B"}], "edges": [], "stats": {"truncated": False}}})
                            return
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "C1B"},
                                    "nodes": [{"id": "ein:971000001", "kind": "ein", "label": "C1A"}, {"id": eid, "kind": "ein", "label": "C1B"}],
                                    "edges": [
                                        {
                                            "edge_id": "p1-lock-1",
                                            "source": "ein:971000001",
                                            "target": "ein:971000002",
                                            "type": "GRANTED_TO",
                                            "state": "excluded" if mode_b == "excluded" else "verified",
                                            "connection_what": "Grant lock test",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Schedule I only.",
                                        }
                                    ],
                                    "stats": {"truncated": False},
                                }
                            }
                        )
                        return

                    # R10-P1-2: Indirect no-URL truncated contradiction on A persists conflict even when B is later browsed!
                    if eid == "ein:972000001":
                        if st["p2_a_indirect_nourl"]:
                            self._send(
                                {
                                    "data": {
                                        "center": {"id": eid, "kind": "ein", "label": "I2A"},
                                        "edges": [
                                            {
                                                "edge_id": "ind-persist-1",
                                                "source": "ein:972000001",
                                                "target": "ein:972000002",
                                                "type": "GRANTED_TO",
                                                "state": "verified",
                                                "is_direct": False,
                                                "connection_what": "Indirect no URL",
                                                "connection_when": "2025-03-10",
                                                "conclusion_scope": "Scope.",
                                            }
                                        ],
                                        "stats": {"truncated": True},
                                    }
                                }
                            )
                            return
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "I2A"},
                                    "edges": [
                                        {
                                            "edge_id": "ind-persist-1",
                                            "source": "ein:972000001",
                                            "target": "ein:972000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Direct initially",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Scope.",
                                        }
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:972000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "I2B"},
                                    "edges": [
                                        {
                                            "edge_id": "ind-persist-1",
                                            "source": "ein:972000001",
                                            "target": "ein:972000002",
                                            "type": "GRANTED_TO",
                                            "state": "verified",
                                            "connection_what": "Direct initially",
                                            "connection_when": "2025-03-10",
                                            "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                            "conclusion_scope": "Scope.",
                                        }
                                    ],
                                }
                            }
                        )
                        return

                    # R10-P1-3: Missing-URL excluded copy, reversed copy, and different-relation excluded copy
                    if eid == "ein:973000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "E3A"},
                                    "edges": [
                                        {"edge_id": "c3-nourl", "source": "ein:973000001", "target": "ein:973000002", "type": "GRANTED_TO", "state": "verified", "connection_what": "G1", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "c3-rev", "source": "ein:973000001", "target": "ein:973000002", "type": "GRANTED_TO", "state": "verified", "connection_what": "G2", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "c3-rel", "source": "ein:973000001", "target": "ein:973000002", "type": "GRANTED_TO", "state": "verified", "connection_what": "G3", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:973000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "E3B"},
                                    "edges": [
                                        {"edge_id": "c3-nourl", "source": "ein:973000001", "target": "ein:973000002", "type": "GRANTED_TO", "state": "excluded", "connection_what": "G1", "connection_when": "2025-03-10", "conclusion_scope": "S."},
                                        {"edge_id": "c3-rev", "source": "ein:973000002", "target": "ein:973000001", "type": "GRANTED_TO", "state": "verified", "connection_what": "G2", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "c3-rel", "source": "ein:973000001", "target": "ein:973000002", "type": "SCHEDULE_L_TXN", "state": "excluded", "connection_what": "G3", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                    ],
                                }
                            }
                        )
                        return

                    # R10-P1-4: Multi-hop edge-limit excluded copy + hop=2 conflict + early depth_completed reconciliation
                    if eid == "ein:974000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "MH4A"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "MH4A"}, {"id": "ein:974000002", "kind": "ein", "label": "MH4B"}],
                                    "edges": [
                                        {"edge_id": "mh4-e1", "source": "ein:974000001", "target": "ein:974000002", "type": "GRANTED_TO", "state": "verified", "connection_what": "E1", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                    ],
                                }
                            }
                        )
                        return
                    if eid == "ein:974000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "MH4B"},
                                    "nodes": [{"id": eid, "kind": "ein", "label": "MH4B"}, {"id": "ein:974000003", "kind": "ein", "label": "MH4C"}],
                                    "edges": [
                                        {"edge_id": "mh4-extra", "source": "ein:974000002", "target": "ein:974000003", "type": "GRANTED_TO", "state": "verified", "connection_what": "Extra", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "mh4-e1", "source": "ein:974000001", "target": "ein:974000002", "type": "GRANTED_TO", "state": "excluded", "connection_what": "E1", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                    ],
                                }
                            }
                        )
                        return

                    # R10-P2-3: depth_completed="unknown"
                    if eid == "ein:974000099":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "BADSTAT"}, "edges": [], "stats": {"depth_completed": "unknown"}}})
                        return

                    # R10-P1-5: Path search B->A vs A->B with conflicting state
                    if eid == "ein:975000001":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "PA"},
                                    "edges": [{"edge_id": "path-conf-1", "source": "ein:975000001", "target": "ein:975000002", "type": "GRANTED_TO", "state": "verified", "connection_what": "P", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."}],
                                }
                            }
                        )
                        return
                    if eid == "ein:975000002":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": "PB"},
                                    "edges": [{"edge_id": "path-conf-1", "source": "ein:975000001", "target": "ein:975000002", "type": "GRANTED_TO", "state": "excluded", "connection_what": "P", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."}],
                                }
                            }
                        )
                        return

                    # R10-P1-6: Bill with duplicate verified+excluded copy AND needs_review=True edge
                    if eid == "bill:119-hr-9706":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "bill", "label": "Bill 9706"},
                                    "edges": [
                                        {"edge_id": "b6-dup", "source": "lobbying:6:1", "target": eid, "type": "NAMED_IN_LD2", "state": "verified", "connection_what": "Dup", "connection_when": "2025-03-10", "source_url": "https://lda.senate.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "b6-dup", "source": "lobbying:6:1", "target": eid, "type": "NAMED_IN_LD2", "state": "excluded", "connection_what": "Dup", "connection_when": "2025-03-10", "source_url": "https://lda.senate.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "b6-nr", "source": "lobbying:6:2", "target": eid, "type": "NAMED_IN_LD2", "state": "verified", "needs_review": True, "connection_what": "NeedsRev", "connection_when": "2025-03-10", "source_url": "https://lda.senate.gov/x", "conclusion_scope": "S."},
                                    ],
                                }
                            }
                        )
                        return

                    # R10-P1-7 & R10-P2-2: Modern pin A->B + reciprocal save from B's perspective preserves A->B center/peer!
                    if eid in ("ein:977000001", "ein:977000002"):
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "nodes": [{"id": "ein:977000001", "kind": "ein", "label": "M7A"}, {"id": "ein:977000002", "kind": "ein", "label": "M7B"}],
                                    "edges": [
                                        {"edge_id": "mod-ab", "source": "ein:977000001", "target": "ein:977000002", "type": "GRANTED_TO", "state": "excluded" if st["p7_exclude_modern"] else "verified", "connection_what": "Modern A->B", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                        {"edge_id": "mod-ba", "source": "ein:977000002", "target": "ein:977000001", "type": "GRANTED_TO", "state": "verified", "connection_what": "Recip B->A", "connection_when": "2025-04-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."},
                                    ],
                                }
                            }
                        )
                        return

                    # R10-P1-9: Explicit null hop / is_direct rejected
                    if eid == "ein:979000001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "NH"}, "edges": [{"edge_id": "null-hop", "source": eid, "target": "ein:979000002", "type": "GRANTED_TO", "state": "verified", "hop": None, "connection_what": "N", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."}]}})
                        return
                    if eid == "ein:979000002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "ND"}, "edges": [{"edge_id": "null-dir", "source": "ein:979000001", "target": eid, "type": "GRANTED_TO", "state": "verified", "is_direct": None, "connection_what": "N", "connection_when": "2025-03-10", "source_url": "https://www.irs.gov/x", "conclusion_scope": "S."}]}})
                        return

                    # R10-P2-1: Valid S. Res. 6 in 119th Congress
                    if eid == "bill:119-sres-6":
                        self._send(
                            {
                                "data": {
                                    "center": {"id": eid, "kind": "bill", "label": "119-SRES-6"},
                                    "edges": [
                                        {"edge_id": "sres-1", "source": "lobbying:1:1", "target": eid, "type": "NAMED_IN_LD2", "state": "verified", "connection_what": "Cited S. Res. 6", "connection_when": "2025-03-10", "source_url": "https://lda.senate.gov/x", "conclusion_scope": "S."}
                                    ],
                                }
                            }
                        )
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R10Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R10-P1-1 & R10-P2-4: Incomplete checks (trunc_empty, empty, 404) CANNOT clear conflict; full agreement clears & re-caches! ---
                c1 = cases.respond({"action": "create", "name": "R10 Lock"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:971000001", "peer": "ein:971000002", "relation": "grant", "outgoing": True, "edge_id": "p1-lock-1"})
                for bad_mode in ("trunc_empty", "empty", "404"):
                    st["p1_b_mode"] = bad_mode
                    e_locked = adapter.verify_edge("ein:971000001", "ein:971000002", "grant", outgoing=True, edge_id="p1-lock-1", force_refresh=True)
                    self.assertTrue(e_locked.get("needs_review"), f"Lock must persist under {bad_mode}")
                    self.assertEqual(e_locked["evidence_state"], "excluded", f"Lock state must persist under {bad_mode}")
                # Now BOTH endpoints agree cleanly -> clears lock AND restores offline cache!
                st["p1_b_mode"] = "agreed"
                e_resolved = adapter.verify_edge("ein:971000001", "ein:971000002", "grant", outgoing=True, edge_id="p1-lock-1", force_refresh=True)
                self.assertEqual(e_resolved["evidence_state"], "verified")
                self.assertFalse(e_resolved.get("needs_review", False))
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:971000001", "ein:971000002", "grant", outgoing=True, edge_id="p1-lock-1"))

                # --- R10-P1-2: Truncated indirect no-URL contradiction persists lock even after browsing B ---
                adapter.neighbors("ein:972000001")
                st["p2_a_indirect_nourl"] = True
                adapter.neighbors("ein:972000001")
                adapter.neighbors("ein:972000002")  # B still claims direct!
                self.assertIsNone(adapter.get_cached_direct_edge("ein:972000001", "ein:972000002", "grant", edge_id="ind-persist-1"))

                # --- R10-P1-3: Missing-URL excluded, reversed direction, and different-relation excluded ALL detected! ---
                c3 = cases.respond({"action": "create", "name": "R10 Cross Conflicts"})
                for eid3 in ("c3-nourl", "c3-rev", "c3-rel"):
                    cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:973000001", "peer": "ein:973000002", "relation": "grant", "outgoing": True, "edge_id": eid3})
                o3 = cases.respond({"action": "open", "case": c3["id"]})
                for ent3 in o3["entries"]:
                    self.assertTrue(ent3["data"].get("needs_review"), ent3["data"]["edge"]["edge_id"])
                    self.assertNotEqual(ent3["data"]["edge"]["evidence_state"], "verified")
                    with self.assertRaises(ValueError):
                        cases.respond({"action": "saveFinding", "case": c3["id"], "title": "Bad", "status": "checked", "sources": [{"kind": "pin", "id": ent3["key"], "role": "supports"}]})

                # --- R10-P1-4: Multi-hop checks excluded copy even after reaching edge limit=1! ---
                mh4 = client.get_graph_multi_hop("ein:974000001", depth=2, limit=1)
                self.assertEqual(mh4["status"], "ok")
                mh4_e1 = next(e for e in mh4["data"]["data"]["edges"] if e.get("edge_id") == "mh4-e1")
                self.assertEqual(mh4_e1["state"], "excluded")
                self.assertTrue(mh4_e1.get("needs_review"))

                # --- R10-P1-5: Both path(A, B) and path(B, A) report excluded and NEVER cache verified ---
                p_ab = adapter.path("ein:975000001", "ein:975000002")
                p_ba = adapter.path("ein:975000002", "ein:975000001")
                self.assertEqual(p_ab["evidence_state"], "excluded")
                self.assertEqual(p_ba["evidence_state"], "excluded")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:975000001", "ein:975000002", "grant", edge_id="path-conf-1"))

                # --- R10-P1-6: Bill workflow rejects duplicate excluded copy AND needs_review=True from verified_edges ---
                inv6 = run_bill_to_lobbying_investigation("119-hr-9706", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv6["verified_edges"], [])
                self.assertEqual([e["edge_id"] for e in inv6["excluded_edges"]], ["b6-dup"])
                self.assertEqual([e["edge_id"] for e in inv6["uncertain_edges"]], ["b6-nr"])

                # --- R10-P1-7 & R10-P2-2: Modern pin A->B reconciled by reciprocal B->A save from B's perspective without corrupting center/peer! ---
                c7 = cases.respond({"action": "create", "name": "R10 Modern Reciprocal"})
                cases.respond({"action": "save", "case": c7["id"], "kind": "pin", "id": "ein:977000001", "peer": "ein:977000002", "relation": "grant", "outgoing": True, "edge_id": "mod-ab"})
                pin_mod = cases.respond({"action": "open", "case": c7["id"]})["entries"][0]["key"]
                f_mod = cases.respond({"action": "saveFinding", "case": c7["id"], "title": "Modern checked", "status": "checked", "sources": [{"kind": "pin", "id": pin_mod, "role": "supports"}]})
                st["p7_exclude_modern"] = True
                # Save reciprocal from B's perspective (id=B, peer=A, outgoing=True)!
                cases.respond({"action": "save", "case": c7["id"], "kind": "pin", "id": "ein:977000002", "peer": "ein:977000001", "relation": "grant", "outgoing": True, "edge_id": "mod-ba"})
                o7 = cases.respond({"action": "open", "case": c7["id"]})
                mod_after = next(it for it in o7["entries"] if it["key"] == pin_mod)
                self.assertTrue(mod_after["data"].get("needs_review"))
                self.assertEqual(mod_after["data"]["edge"]["evidence_state"], "excluded")
                # R10-P2-2: Original perspective preserved (center=A, peer=B, outgoing=True — NEVER center==peer==A!)
                self.assertEqual(mod_after["data"]["center"]["id"], "ein:977000001")
                self.assertEqual(mod_after["data"]["edge"]["peer"]["id"], "ein:977000002")
                self.assertTrue(mod_after["data"]["edge"]["outgoing"])
                b7 = cases.respond({"action": "board", "case": c7["id"]})
                f_mod_after = next(f for f in b7["findings"] if f["id"] == f_mod["id"])
                self.assertEqual(f_mod_after["status"], "draft")
                self.assertTrue(f_mod_after.get("needs_review"))

                # --- R10-P1-9 & R10-P2-3: Explicit null hop/is_direct, contradictory entity IDs, depth_completed="unknown" -> invalid_payload ---
                self.assertEqual(client.get_graph_neighborhood("ein:979000001")["status"], "invalid_payload")
                self.assertEqual(client.get_graph_neighborhood("ein:979000002")["status"], "invalid_payload")
                self.assertEqual(client.get_entity("bill:119-hr-9701")["status"], "invalid_payload")
                self.assertEqual(client.get_graph_multi_hop("ein:974000099", depth=2)["status"], "invalid_payload")

                # --- R10-P2-1: Natural-language "What's" questions & spaced "S. Res. 6 of the 119th Congress" ---
                srv, _ = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=td_path / "ws_r10",
                    allow_demo=False,
                    api_base_url=mock_base,
                    _allow_loopback_for_tests=True,
                )
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    csrf = get_csrf_token(srv)

                    def _ask10(q: str) -> dict[str, Any]:
                        req = urllib.request.Request(
                            f"{base}/api/local/ask",
                            data=json.dumps({"question": q}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Origin": base, "X-ChatWith-CSRF": csrf},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    calls_before = len(st["calls"])
                    for q_inv in ("What's the status of S.6A?", "What's the status of H.R. 1,968 in the 119th Congress?"):
                        r_inv = _ask10(q_inv)
                        self.assertEqual(r_inv["live_evidence"]["mode"], "bill_invalid", q_inv)
                    self.assertEqual(len(st["calls"]), calls_before)

                    r_sres = _ask10("Check S. Res. 6 of the 119th Congress")
                    self.assertEqual(r_sres["live_evidence"]["mode"], "bill_trace")
                    self.assertEqual(r_sres["live_evidence"]["entity_id"], "bill:119-sres-6")
                finally:
                    srv.shutdown()
                    srv.server_close()
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r11_all_nine_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 9 P1 and 5 P2 Round 11 findings."""
        from app import case_board as _cb
        from graph.live_adapter import LiveApiInvalidPayload
        from sources.live_api import is_valid_evidence_date

        # --- R11-P1-8: Strict full-token whitelist date validation ---
        for bad_date in (
            "2025-03-100",
            "2025-03-10_25:99:99",
            "2025-03-10+garbage",
            "2025-03-10.999bogus",
            "2025-03-10-999",
            "2025-03-10 12:30:999",
            "2025-03-10Z",
            "January 300, 2025",
            "Q1-20250",
            "FY20250",
        ):
            self.assertFalse(is_valid_evidence_date(bad_date), f"Must reject malformed date: {bad_date!r}")
        for good_date in (
            "2025-03-10",
            "2025-03-10T12:30:00Z",
            "2025-03-10T12:30:00-05:00",
            "2025-03",
            "2025-Q1",
            "Q1 2025",
            "FY2025",
            "2024-2025",
            "March 10, 2025",
            "03/10/2025",
            "2025",
        ):
            self.assertTrue(is_valid_evidence_date(good_date), f"Must accept valid date: {good_date!r}")

        # --- R11-P2-4: Typographic apostrophe & compact S. Res.6 ---
        self.assertEqual(_extract_ask_bill_id("What\u2019s S. 6 in the 119th Congress?"), "119-s-6")
        self.assertEqual(_extract_ask_bill_id("Check S. Res.6 in the 119th Congress"), "119-sres-6")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p2_step": "initial",
            "p3_step": "initial",
            "p5_step": "initial",
            "p6_step": "conflict",
            "p7_step": "conflict",
            "p9_mode": "truncated",
        }

        class _R11Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R11-P1-1: disputed=True with state="verified"
                    if eid == "bill:119-hr-9801":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": "119-HR-9801"},
                                "edges": [_e("disp-bill-1", "lobbying:1:1", eid, type="NAMED_IN_LD2", disputed=True, source_url="https://lda.senate.gov/x")],
                            }
                        })
                        return
                    if eid in ("ein:981000001", "ein:981000002"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [_e("disp-grant-1", "ein:981000001", "ein:981000002", disputed=True)],
                            }
                        })
                        return

                    # R11-P1-2: Missing first tx + excluded second tx
                    if eid in ("ein:982000001", "ein:982000002"):
                        edges2 = (
                            [_e("p2-e1", "ein:982000001", "ein:982000002"), _e("p2-e2", "ein:982000001", "ein:982000002")]
                            if st["p2_step"] == "initial"
                            else [_e("p2-e2", "ein:982000001", "ein:982000002", state="excluded")]
                        )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": edges2}})
                        return

                    # R11-P1-3: Truncated response with explicit indirect contradiction + unknown omitted pin
                    if eid in ("ein:983000001", "ein:983000002"):
                        if st["p3_step"] == "initial":
                            self._send({
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "edges": [
                                        _e("p3-e1", "ein:983000001", "ein:983000002"),
                                        _e("p3-e2", "ein:983000001", "ein:983000002"),
                                        _e("p3-e3", "ein:983000001", "ein:983000002"),
                                    ],
                                    "stats": {"truncated": False},
                                }
                            })
                        else:
                            self._send({
                                "data": {
                                    "center": {"id": eid, "kind": "ein", "label": eid},
                                    "edges": [
                                        _e("p3-e1", "ein:983000001", "ein:983000002"),
                                        _e("p3-e2", "ein:983000001", "ein:983000002", is_direct=False),
                                    ],
                                    "stats": {"truncated": True},
                                }
                            })
                        return

                    # R11-P1-4: 3-hop path A -> B -> C -> D where B excludes A -> B
                    if eid == "ein:984000001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A4"}, "nodes": [{"id": eid, "kind": "ein", "label": "A4"}, {"id": "ein:984000002", "kind": "ein", "label": "B4"}], "edges": [_e("p4-ab", eid, "ein:984000002")]}})
                        return
                    if eid == "ein:984000002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B4"}, "nodes": [{"id": "ein:984000001", "kind": "ein", "label": "A4"}, {"id": eid, "kind": "ein", "label": "B4"}, {"id": "ein:984000003", "kind": "ein", "label": "C4"}], "edges": [_e("p4-ab", "ein:984000001", eid, state="excluded"), _e("p4-bc", eid, "ein:984000003")]}})
                        return
                    if eid == "ein:984000004":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "D4"}, "nodes": [{"id": "ein:984000003", "kind": "ein", "label": "C4"}, {"id": eid, "kind": "ein", "label": "D4"}], "edges": [_e("p4-cd", "ein:984000003", eid)]}})
                        return

                    # R11-P1-5: Standalone excluded without URL in truncated response
                    if eid == "ein:985000001":
                        if st["p5_step"] == "initial":
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A5"}, "edges": [_e("p5-drop", eid, "ein:985000002")]}})
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A5"}, "edges": [_e("p5-drop", eid, "ein:985000002", state="excluded", source_url=None)], "stats": {"truncated": True}}})
                        return
                    if eid == "ein:985000002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B5"}, "edges": [_e("p5-drop", "ein:985000001", eid)]}})
                        return

                    # R11-P1-6: Shared ID-less pair conflict cannot clear when only one tx agrees
                    if eid in ("ein:986000001", "ein:986000002"):
                        if st["p6_step"] == "conflict":
                            edges6 = [_e(None, "ein:986000001", "ein:986000002", is_direct=False, source_url=None)]
                        elif st["p6_step"] == "partial":
                            edges6 = (
                                [_e("p6-tx1", "ein:986000001", "ein:986000002"), _e("p6-tx2", "ein:986000001", "ein:986000002")]
                                if eid == "ein:986000001"
                                else [_e("p6-tx1", "ein:986000001", "ein:986000002")]
                            )
                        else:
                            edges6 = [_e("p6-tx1", "ein:986000001", "ein:986000002"), _e("p6-tx2", "ein:986000001", "ein:986000002")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": edges6, "stats": {"truncated": False}}})
                        return

                    # R11-P1-7: stats.truncated=None rejected & never clears lock
                    if eid in ("ein:987000001", "ein:987000002"):
                        if st["p7_step"] == "conflict":
                            e7 = _e("p7-drop", "ein:987000001", "ein:987000002", state="excluded" if eid == "ein:987000002" else "verified")
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [e7], "stats": {"truncated": False}}})
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("p7-drop", "ein:987000001", "ein:987000002")], "stats": {"truncated": None}}})
                        return

                    # R11-P1-8: Transaction with invalid date 2025-03-100
                    if eid in ("ein:988000001", "ein:988000002"):
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("p8-baddate", "ein:988000001", "ein:988000002", connection_when="2025-03-100")]}})
                        return

                    # R11-P1-9: Reciprocal save during truncated OR 404 refresh
                    if eid in ("ein:989000001", "ein:989000002"):
                        if st["p9_mode"] == "404" and eid == "ein:989000001":
                            self._send({"error": "not found"}, 404)
                            return
                        trunc9 = st["p9_mode"] == "truncated"
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [
                                    _e("p9-other", "ein:989000001", "ein:989000002", connection_what="Different"),
                                    _e("p9-recip", "ein:989000002", "ein:989000001", connection_what="Recip"),
                                ],
                                "stats": {"truncated": trunc9},
                            }
                        })
                        return

                    # R11-P2-1: Identical 2nd-hop duplicate without explicit hop
                    if eid == "ein:991000001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A21"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A21"}, {"id": "ein:991000002", "kind": "ein", "label": "B21"}, {"id": "ein:991000003", "kind": "ein", "label": "C21"}],
                                "edges": [_e("p21-ab", eid, "ein:991000002"), _e("p21-ac", eid, "ein:991000003")],
                            }
                        })
                        return
                    if eid in ("ein:991000002", "ein:991000003"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "nodes": [{"id": "ein:991000002", "kind": "ein", "label": "B21"}, {"id": "ein:991000003", "kind": "ein", "label": "C21"}],
                                "edges": [_e("p21-bc", "ein:991000002", "ein:991000003")],
                            }
                        })
                        return

                    # R11-P2-2: Sub-neighborhood returns depth_completed="unknown"
                    if eid == "ein:992000001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A22"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A22"}, {"id": "ein:992000002", "kind": "ein", "label": "B22"}],
                                "edges": [_e("p22-ab", eid, "ein:992000002")],
                            }
                        })
                        return
                    if eid == "ein:992000002":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B22"},
                                "edges": [_e("p22-bc", eid, "ein:992000003")],
                                "stats": {"depth_completed": "unknown"},
                            }
                        })
                        return

                    # R11-P2-5: Asymmetric missing-URL excluded copy in path(A,B) vs path(B,A)
                    if eid == "ein:995000001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A25"}, "edges": [_e("p25-conf", eid, "ein:995000002")]}})
                        return
                    if eid == "ein:995000002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B25"}, "edges": [_e("p25-conf", "ein:995000001", eid, state="excluded", source_url=None)]}})
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R11Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R11-P1-1: disputed=True rejected from verified in workflows, Ask, and checked findings ---
                inv1 = run_bill_to_lobbying_investigation("119-hr-9801", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv1["verified_edges"], [])
                self.assertEqual(len(inv1["uncertain_edges"]), 1)
                self.assertTrue(inv1["uncertain_edges"][0].get("disputed"))
                ask_srv, _ = create_server(
                    host="127.0.0.1",
                    port=0,
                    data_dir=td_path / "ws_r11_ask",
                    allow_demo=False,
                    api_base_url=mock_base,
                    _allow_loopback_for_tests=True,
                )
                threading.Thread(target=ask_srv.serve_forever, daemon=True).start()
                ask_base = f"http://127.0.0.1:{ask_srv.server_address[1]}"
                try:
                    ask_csrf = get_csrf_token(ask_srv)
                    ask_req = urllib.request.Request(
                        f"{ask_base}/api/local/ask",
                        data=json.dumps({"question": "Trace 119-hr-9801", "include_possible_paths": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json", "Origin": ask_base, "X-ChatWith-CSRF": ask_csrf},
                        method="POST",
                    )
                    with urllib.request.urlopen(ask_req, timeout=10) as resp:
                        ask_res = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(ask_res["live_evidence"]["verified_edges"], [])
                    self.assertEqual(len(ask_res["live_evidence"]["uncertain_edges"]), 1)
                    self.assertTrue(ask_res["live_evidence"]["uncertain_edges"][0].get("disputed"))
                finally:
                    ask_srv.shutdown()
                    ask_srv.server_close()
                c1 = cases.respond({"action": "create", "name": "R11 Disputed"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:981000001", "peer": "ein:981000002", "relation": "grant", "outgoing": True, "edge_id": "disp-grant-1"})
                o1 = cases.respond({"action": "open", "case": c1["id"]})
                self.assertEqual(o1["entries"][0]["data"]["edge"]["evidence_state"], "unconfirmed")
                self.assertTrue(o1["entries"][0]["data"].get("disputed"))
                self.assertTrue(o1["entries"][0]["data"].get("needs_review"))
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Bad", "status": "checked", "sources": [{"kind": "pin", "id": o1["entries"][0]["key"], "role": "supports"}]})

                # --- R11-P1-2: Missing first tx STILL reconciles sibling pin + downgrades its checked finding ---
                c2 = cases.respond({"action": "create", "name": "R11 Missing Sibling"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:982000001", "peer": "ein:982000002", "relation": "grant", "outgoing": True, "edge_id": "p2-e1"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:982000001", "peer": "ein:982000002", "relation": "grant", "outgoing": True, "edge_id": "p2-e2"})
                o2_init = cases.respond({"action": "open", "case": c2["id"]})
                pin_e2 = next(it["key"] for it in o2_init["entries"] if it["data"]["edge"]["edge_id"] == "p2-e2")
                f2 = cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Sibling finding", "status": "checked", "sources": [{"kind": "pin", "id": pin_e2, "role": "supports"}]})
                st["p2_step"] = "changed"
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:982000001", "peer": "ein:982000002", "relation": "grant", "outgoing": True, "edge_id": "p2-e1"})
                o2_after = cases.respond({"action": "open", "case": c2["id"]})
                by_eid2 = {it["data"]["edge"]["edge_id"]: it["data"] for it in o2_after["entries"]}
                self.assertEqual(by_eid2["p2-e1"]["edge"]["evidence_state"], "unconfirmed")
                self.assertEqual(by_eid2["p2-e2"]["edge"]["evidence_state"], "excluded")
                self.assertTrue(by_eid2["p2-e2"].get("needs_review"))
                b2 = cases.respond({"action": "board", "case": c2["id"]})
                f2_after = next(f for f in b2["findings"] if f["id"] == f2["id"])
                self.assertEqual(f2_after["status"], "draft")
                self.assertTrue(f2_after.get("needs_review"))

                # --- R11-P1-3: Truncated refresh flags explicitly contradicted sibling pin while preserving unknown omitted pin ---
                c3 = cases.respond({"action": "create", "name": "R11 Truncated Contra"})
                for eid3 in ("p3-e1", "p3-e2", "p3-e3"):
                    cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:983000001", "peer": "ein:983000002", "relation": "grant", "outgoing": True, "edge_id": eid3})
                o3_init = cases.respond({"action": "open", "case": c3["id"]})
                k3_e2 = next(it["key"] for it in o3_init["entries"] if it["data"]["edge"]["edge_id"] == "p3-e2")
                k3_e3 = next(it["key"] for it in o3_init["entries"] if it["data"]["edge"]["edge_id"] == "p3-e3")
                f3_e2 = cases.respond({"action": "saveFinding", "case": c3["id"], "title": "Contra", "status": "checked", "sources": [{"kind": "pin", "id": k3_e2, "role": "supports"}]})
                f3_e3 = cases.respond({"action": "saveFinding", "case": c3["id"], "title": "Unknown", "status": "checked", "sources": [{"kind": "pin", "id": k3_e3, "role": "supports"}]})
                st["p3_step"] = "truncated_contra"
                cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:983000001", "peer": "ein:983000002", "relation": "grant", "outgoing": True, "edge_id": "p3-e1"})
                o3_after = cases.respond({"action": "open", "case": c3["id"]})
                by_eid3 = {it["data"]["edge"]["edge_id"]: it["data"] for it in o3_after["entries"]}
                self.assertEqual(by_eid3["p3-e2"]["edge"]["evidence_state"], "unconfirmed")
                self.assertTrue(by_eid3["p3-e2"].get("needs_review"))
                self.assertEqual(by_eid3["p3-e3"]["edge"]["evidence_state"], "verified")
                self.assertFalse(by_eid3["p3-e3"].get("needs_review", False))
                b3 = cases.respond({"action": "board", "case": c3["id"]})
                self.assertEqual(next(f for f in b3["findings"] if f["id"] == f3_e2["id"])["status"], "draft")
                self.assertEqual(next(f for f in b3["findings"] if f["id"] == f3_e3["id"])["status"], "checked")

                # --- R11-P1-4: 3-hop path A -> B -> C -> D detects conflict established by B ---
                p4 = adapter.path("ein:984000001", "ein:984000004")
                self.assertEqual(len(p4["steps"]), 3)
                self.assertEqual(p4["steps"][0]["evidence_state"], "excluded")
                self.assertEqual(p4["evidence_state"], "excluded")

                # --- R11-P1-5: Standalone excluded without URL in truncated response evicts & locks cache ---
                adapter.neighbors("ein:985000001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:985000001", "ein:985000002", "grant", edge_id="p5-drop"))
                st["p5_step"] = "excl_nourl"
                adapter.neighbors("ein:985000001")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:985000001", "ein:985000002", "grant", edge_id="p5-drop"))
                self.assertEqual(adapter._get_conflict_info("ein:985000001", "ein:985000002", "grant", "p5-drop")[0], "excluded")  # type: ignore[index]
                nb5 = adapter.neighbors("ein:985000002")
                self.assertEqual(nb5["edges"][0]["evidence_state"], "excluded")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:985000001", "ein:985000002", "grant", edge_id="p5-drop"))

                # --- R11-P1-6: Shared pair conflict does NOT clear when only one of two transactions has agreement ---
                adapter.fetch_fresh_direct_edges("ein:986000001", "ein:986000002", "grant")
                self.assertIsNotNone(adapter._get_conflict_info("ein:986000001", "ein:986000002", "grant", ""))
                st["p6_step"] = "partial"
                f6_partial, _, _ = adapter.fetch_fresh_direct_edges("ein:986000001", "ein:986000002", "grant")
                self.assertTrue(all(x.get("needs_review") and x["evidence_state"] != "verified" for x in f6_partial))
                self.assertIsNotNone(adapter._get_conflict_info("ein:986000001", "ein:986000002", "grant", ""))
                st["p6_step"] = "agreed"
                f6_agreed, _, _ = adapter.fetch_fresh_direct_edges("ein:986000001", "ein:986000002", "grant")
                self.assertEqual(len(f6_agreed), 2)
                self.assertTrue(all(x["evidence_state"] == "verified" and not x.get("needs_review") for x in f6_agreed))
                self.assertIsNone(adapter._get_conflict_info("ein:986000001", "ein:986000002", "grant", ""))

                # --- R11-P1-7: stats.truncated=None rejected as invalid_payload and never clears lock ---
                adapter.fetch_fresh_direct_edges("ein:987000001", "ein:987000002", "grant")
                self.assertIsNotNone(adapter._get_conflict_info("ein:987000001", "ein:987000002", "grant", "p7-drop"))
                st["p7_step"] = "trunc_null"
                self.assertEqual(client.get_graph_neighborhood("ein:987000001")["status"], "invalid_payload")
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.fetch_fresh_direct_edges("ein:987000001", "ein:987000002", "grant")
                self.assertIsNotNone(adapter._get_conflict_info("ein:987000001", "ein:987000002", "grant", "p7-drop"))

                # --- R11-P1-8: Transaction dated 2025-03-100 downgraded & cannot support checked finding ---
                c8 = cases.respond({"action": "create", "name": "R11 Bad Date"})
                cases.respond({"action": "save", "case": c8["id"], "kind": "pin", "id": "ein:988000001", "peer": "ein:988000002", "relation": "grant", "outgoing": True, "edge_id": "p8-baddate"})
                o8 = cases.respond({"action": "open", "case": c8["id"]})
                self.assertEqual(o8["entries"][0]["data"]["edge"]["evidence_state"], "possible")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c8["id"], "title": "Bad date", "status": "checked", "sources": [{"kind": "pin", "id": o8["entries"][0]["key"], "role": "supports"}]})

                # --- R11-P1-9: Reciprocal save during truncated OR 404 preserves original missing-ID legacy pin ---
                for scen9 in ("truncated", "404"):
                    st["p9_mode"] = scen9
                    c9 = cases.respond({"action": "create", "name": f"R11 Legacy {scen9}"})
                    with closing(sqlite3.connect(td_path / "case-files.sqlite")) as fdb:
                        fdb.execute(
                            "INSERT INTO entry VALUES(?,?,?,?,?,?)",
                            (
                                f"leg-{scen9}",
                                c9["id"],
                                "pin",
                                _cb.pin_token("ein:989000001", "ein:989000002", "grant"),
                                json.dumps({
                                    "center": {"id": "ein:989000001", "kind": "ein", "label": "A9"},
                                    "edge": {
                                        "peer": {"id": "ein:989000002", "kind": "ein", "label": "B9"},
                                        "relation": "grant",
                                        "outgoing": True,
                                        "evidence_state": "verified",
                                        "date": "2025-03-10",
                                        "claim": "Original",
                                        "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                        "limit": "Schedule I only.",
                                    },
                                }),
                                "2026-12-20T00:00:00Z",
                            ),
                        )
                        fdb.commit()
                    o9 = cases.respond({"action": "save", "case": c9["id"], "kind": "pin", "id": "ein:989000002", "peer": "ein:989000001", "relation": "grant", "outgoing": True, "edge_id": "p9-recip"})
                    leg_after = next(e for e in o9["entries"] if e["key"] == f"leg-{scen9}")
                    self.assertEqual(leg_after["data"]["edge"]["claim"], "Original", scen9)
                    self.assertIsNone(leg_after["data"]["edge"].get("edge_id"), scen9)
                    self.assertTrue(leg_after["data"].get("needs_review"), scen9)

                # --- R11-P2-1: Identical 2nd-hop duplicates without explicit hop do NOT create artificial conflict ---
                mh21 = client.get_graph_multi_hop("ein:991000001", depth=2)
                self.assertEqual(mh21["status"], "ok")
                bc21 = next(e for e in mh21["data"]["data"]["edges"] if e.get("edge_id") == "p21-bc")
                self.assertEqual(bc21["state"], "verified")
                self.assertFalse(bc21.get("needs_review", False))

                # --- R11-P2-2: Sub-neighborhood depth_completed="unknown" rejected as invalid_payload ---
                mh22 = client.get_graph_multi_hop("ein:992000001", depth=2)
                self.assertEqual(mh22["status"], "invalid_payload")

                # --- R11-P2-3: Seeded cache entry with explicit hop=null and is_direct=null rejected offline ---
                with closing(sqlite3.connect(td_path / "live-cache.sqlite")) as cdb:
                    cdb.execute(
                        "INSERT INTO live_edge_v2 VALUES(?,?,?,?,?,?,?)",
                        (
                            "ein:993000001",
                            "ein:993000002",
                            "grant",
                            1,
                            "null-cached-1",
                            json.dumps({
                                "edge_id": "null-cached-1",
                                "peer": {"id": "ein:993000002", "kind": "ein", "label": "B23"},
                                "source_node": {"id": "ein:993000001", "kind": "ein", "label": "A23"},
                                "target_node": {"id": "ein:993000002", "kind": "ein", "label": "B23"},
                                "relation": "grant",
                                "date": "2025-03-10",
                                "url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                                "outgoing": True,
                                "is_direct": None,
                                "hop": None,
                                "claim": "Bad null cached",
                                "limit": "S.",
                                "evidence_state": "verified",
                            }),
                            "2026-12-25T18:00:00Z",
                        ),
                    )
                    cdb.commit()
                self.assertIsNone(adapter.get_cached_direct_edge("ein:993000001", "ein:993000002", "grant", outgoing=True, edge_id="null-cached-1"))
                client.offline = True
                try:
                    with self.assertRaises(ValueError):
                        adapter.verify_edge("ein:993000001", "ein:993000002", "grant", outgoing=True, edge_id="null-cached-1")
                finally:
                    client.offline = False

                # --- R11-P2-5: Symmetric path(A, B) and path(B, A) when one endpoint has missing-URL excluded copy ---
                p25_ab = adapter.path("ein:995000001", "ein:995000002")
                p25_ba = adapter.path("ein:995000002", "ein:995000001")
                self.assertEqual(len(p25_ab["steps"]), 1)
                self.assertEqual(len(p25_ba["steps"]), 1)
                self.assertEqual(p25_ab["evidence_state"], "excluded")
                self.assertEqual(p25_ba["evidence_state"], "excluded")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:995000001", "ein:995000002", "grant", edge_id="p25-conf"))
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r12_all_six_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 6 P1 and 5 P2 Round 12 findings."""
        from graph.live_adapter import LiveEdgeNotConfirmedError
        from sources.live_api import is_valid_evidence_date

        # --- R12-P1-6: Malformed written dates rejected while valid written dates & prose pass ---
        for bad_written in (
            "February 30 , 2025",
            "February 30th of 2025",
            "January 300 , 2025",
            "March 10, 2025-999",
            "February 30. 2025",
            "February 30 / 2025",
            "May 32, 2025",
            "2025 February 30",
        ):
            self.assertFalse(is_valid_evidence_date(bad_written), f"Must reject malformed written date: {bad_written!r}")
        for good_written in (
            "March 10, 2025",
            "10 March 2025",
            "March 2025",
            "Jan-Mar 2025",
            "2025-03-10 (may reflect filing date)",
        ):
            self.assertTrue(is_valid_evidence_date(good_written), f"Must accept valid date: {good_written!r}")

        # --- R12-P2-5: Quoted and possessive bill references ---
        self.assertEqual(_extract_ask_bill_id("What\u2019s S. 6 in the 119th Congress?"), "119-s-6")
        self.assertEqual(_extract_ask_bill_id("Check S. Res.6 in the 119th Congress"), "119-sres-6")
        self.assertEqual(_extract_ask_bill_id("What happened to 'S. 6' in the 119th Congress?"), "119-s-6")
        self.assertEqual(_extract_ask_bill_id("Check 119-hr-6\u2019s status"), "119-hr-6")
        self.assertEqual(_extract_ask_bill_id("Check 119-hr-6's status"), "119-hr-6")
        self.assertEqual(_extract_ask_bill_id("Check S. Res. 6\u2019s history in the 119th Congress"), "119-sres-6")
        self.assertEqual(_extract_ask_bill_id("Check S. Res. 6's history in the 119th Congress"), "119-sres-6")
        # Still reject genuinely invalid suffixes!
        self.assertIsNone(_extract_ask_bill_id("Check 119-hr-6s status"))
        self.assertIsNone(_extract_ask_bill_id("Check S. 6A's status in the 119th Congress"))

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_step": "initial",
            "p2_step": "initial",
            "p3_step": "initial",
            "p5_step": "conflict",
            "p23_step": "initial",
        }

        class _R12Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R12-P1-1: Existing pin A excluded while attempting to pin unpinned nonexistent B
                    if eid in ("ein:912100001", "ein:912100002"):
                        ed = (
                            [_e("r12-a", "ein:912100001", "ein:912100002")]
                            if st["p1_step"] == "initial"
                            else [_e("r12-a", "ein:912100001", "ein:912100002", state="excluded")]
                        )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed}})
                        return

                    # R12-P1-2: Reversed transaction ID during truncated sibling refresh
                    if eid in ("ein:912200001", "ein:912200002"):
                        if st["p2_step"] == "initial":
                            ed2 = [_e("r12-rev", "ein:912200001", "ein:912200002"), _e("r12-sib", "ein:912200001", "ein:912200002")]
                            tr2 = False
                        else:
                            ed2 = [_e("r12-rev", "ein:912200002", "ein:912200001"), _e("r12-sib", "ein:912200001", "ein:912200002")]
                            tr2 = True
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed2, "stats": {"truncated": tr2}}})
                        return

                    # R12-P1-3: Explicit state="unconfirmed" in truncated response invalidates verified cache immediately
                    if eid in ("ein:912300001", "ein:912300002"):
                        if st["p3_step"] == "initial":
                            ed3 = [_e("r12-u3", "ein:912300001", "ein:912300002")]
                            tr3 = False
                        else:
                            ed3 = [_e("r12-u3", "ein:912300001", "ein:912300002", state="unconfirmed")]
                            tr3 = True
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed3, "stats": {"truncated": tr3}}})
                        return

                    # R12-P1-4 (a): Verified tx + ID-less exclusion in SAME response must show excluded on FIRST lookup!
                    if eid == "ein:912400001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A4a"},
                                "edges": [
                                    _e("r12-4a", eid, "ein:912400002"),
                                    _e(None, eid, "ein:912400002", state="excluded", source_url=None),
                                ],
                            }
                        })
                        return

                    # R12-P1-4 (b): Depth-2 lookup from A when B->C already has persistent exclusion
                    if eid == "ein:912410001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A4b"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A4b"}, {"id": "ein:912410002", "kind": "ein", "label": "B4b"}],
                                "edges": [_e("r12-4b-ab", eid, "ein:912410002")],
                            }
                        })
                        return
                    if eid == "ein:912410002":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B4b"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "B4b"}, {"id": "ein:912410003", "kind": "ein", "label": "C4b"}],
                                "edges": [_e("r12-4b-bc", eid, "ein:912410003")],
                            }
                        })
                        return
                    if eid == "ein:912410003":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "C4b"},
                                "edges": [_e("r12-4b-bc", "ein:912410002", eid, state="excluded")],
                            }
                        })
                        return

                    # R12-P1-5: Shared pair conflict NOT cleared when Endpoint A has extra URL-less tx2
                    if eid in ("ein:912500001", "ein:912500002"):
                        if st["p5_step"] == "conflict":
                            ed5 = [_e(None, "ein:912500001", "ein:912500002", state="excluded", source_url=None)]
                        else:
                            ed5 = (
                                [_e("r12-5-1", "ein:912500001", "ein:912500002"), _e("r12-5-2", "ein:912500001", "ein:912500002", source_url=None)]
                                if eid == "ein:912500001"
                                else [_e("r12-5-1", "ein:912500001", "ein:912500002")]
                            )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed5, "stats": {"truncated": False}}})
                        return

                    # R12-P2-1: Disputed on A + excluded without URL on B -> BOTH path(A,B) and path(B,A) must return excluded!
                    if eid == "ein:912600001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A21"}, "edges": [_e("r12-p21", eid, "ein:912600002", disputed=True)]}})
                        return
                    if eid == "ein:912600002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B21"}, "edges": [_e("r12-p21", "ein:912600001", eid, state="excluded", source_url=None)]}})
                        return

                    # R12-P2-2: Two 3-hop paths (A->B1->C1->D and A->B2->C2->D); B2 excludes A->B1 (first candidate) -> must pick possible A->B2->C2->D!
                    if eid == "ein:912700001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A22"},
                                "nodes": [
                                    {"id": eid, "kind": "ein", "label": "A22"},
                                    {"id": "ein:912700002", "kind": "ein", "label": "B1"},
                                    {"id": "ein:912700003", "kind": "ein", "label": "B2"},
                                ],
                                "edges": [
                                    _e("r12-22-ab1", eid, "ein:912700002", state="possible"),
                                    _e("r12-22-ab2", eid, "ein:912700003", state="possible"),
                                ],
                            }
                        })
                        return
                    if eid == "ein:912700002":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B1"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "B1"}, {"id": "ein:912700004", "kind": "ein", "label": "C1"}],
                                "edges": [_e("r12-22-b1c1", eid, "ein:912700004", state="possible")],
                            }
                        })
                        return
                    if eid == "ein:912700003":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B2"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "B2"}, {"id": "ein:912700005", "kind": "ein", "label": "C2"}],
                                "edges": [
                                    _e("r12-22-ab1", "ein:912700001", "ein:912700002", state="excluded"),
                                    _e("r12-22-b2c2", eid, "ein:912700005", state="possible"),
                                ],
                            }
                        })
                        return
                    if eid == "ein:912700006":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "D22"},
                                "nodes": [
                                    {"id": eid, "kind": "ein", "label": "D22"},
                                    {"id": "ein:912700004", "kind": "ein", "label": "C1"},
                                    {"id": "ein:912700005", "kind": "ein", "label": "C2"},
                                ],
                                "edges": [
                                    _e("r12-22-c1d", "ein:912700004", eid, state="possible"),
                                    _e("r12-22-c2d", "ein:912700005", eid, state="possible"),
                                ],
                            }
                        })
                        return

                    # R12-P2-3: Saved 2-step path A->B->C where step 2 excludes step 1, plus re-save updates content!
                    if eid == "ein:912800001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A23"}, "edges": [_e("r12-23-ab", eid, "ein:912800002")]}})
                        return
                    if eid == "ein:912800002":
                        ab_st = "verified" if st["p23_step"] == "initial" else "excluded"
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B23"},
                                "edges": [_e("r12-23-ab", "ein:912800001", eid, state=ab_st), _e("r12-23-bc", eid, "ein:912800003")],
                            }
                        })
                        return
                    if eid == "ein:912800003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C23"}, "edges": [_e("r12-23-bc", "ein:912800002", eid)]}})
                        return

                    # R12-P2-4: depth_completed=999 exceeds requested depth=3 -> must reject as invalid_payload!
                    if eid == "ein:912900001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A24"},
                                "edges": [_e("r12-24-ab", eid, "ein:912900002")],
                                "stats": {"depth_completed": 999},
                            }
                        })
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R12Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R12-P1-1: Failed save of unpinned B STILL reconciles & persists excluded pin A + downgrades finding ---
                c1 = cases.respond({"action": "create", "name": "R12 P1-1"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:912100001", "peer": "ein:912100002", "relation": "grant", "outgoing": True, "edge_id": "r12-a"})
                pin_a1 = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                f1 = cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Cites A", "status": "checked", "sources": [{"kind": "pin", "id": pin_a1, "role": "supports"}]})
                st["p1_step"] = "excluded"
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:912100001", "peer": "ein:912100002", "relation": "grant", "outgoing": True, "edge_id": "r12-nonexistent-b"})
                o1 = cases.respond({"action": "open", "case": c1["id"]})
                self.assertEqual(o1["entries"][0]["data"]["edge"]["evidence_state"], "excluded")
                self.assertTrue(o1["entries"][0]["data"].get("needs_review"))
                b1 = cases.respond({"action": "board", "case": c1["id"]})
                self.assertEqual(next(f for f in b1["findings"] if f["id"] == f1["id"])["status"], "draft")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "New cites A", "status": "checked", "sources": [{"kind": "pin", "id": pin_a1, "role": "supports"}]})

                # --- R12-P1-2: Reversed edge_id during truncated sibling refresh flags pin, downgrades finding & evicts original cache ---
                c2 = cases.respond({"action": "create", "name": "R12 P1-2"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:912200001", "peer": "ein:912200002", "relation": "grant", "outgoing": True, "edge_id": "r12-rev"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:912200001", "peer": "ein:912200002", "relation": "grant", "outgoing": True, "edge_id": "r12-sib"})
                k2_rev = next(it["key"] for it in cases.respond({"action": "open", "case": c2["id"]})["entries"] if it["data"]["edge"]["edge_id"] == "r12-rev")
                f2 = cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Orig Dir", "status": "checked", "sources": [{"kind": "pin", "id": k2_rev, "role": "supports"}]})
                st["p2_step"] = "reversed_trunc"
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:912200001", "peer": "ein:912200002", "relation": "grant", "outgoing": True, "edge_id": "r12-sib"})
                rev_after = next(it["data"] for it in cases.respond({"action": "open", "case": c2["id"]})["entries"] if it["key"] == k2_rev)
                self.assertEqual(rev_after["edge"]["evidence_state"], "unconfirmed")
                self.assertTrue(rev_after.get("needs_review"))
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c2["id"]})["findings"] if f["id"] == f2["id"])["status"], "draft")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:912200001", "ein:912200002", "grant", outgoing=True, edge_id="r12-rev"))

                # --- R12-P1-3: Explicit state="unconfirmed" in truncated response immediately evicts verified cache ---
                adapter.neighbors("ein:912300001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:912300001", "ein:912300002", "grant", edge_id="r12-u3"))
                st["p3_step"] = "unconfirmed_trunc"
                adapter.neighbors("ein:912300001")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:912300001", "ein:912300002", "grant", edge_id="r12-u3"))
                client.offline = True
                try:
                    c3 = cases.respond({"action": "create", "name": "R12 Offline U3"})
                    with self.assertRaises(ValueError):
                        cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:912300001", "peer": "ein:912300002", "relation": "grant", "outgoing": True, "edge_id": "r12-u3"})
                finally:
                    client.offline = False

                # --- R12-P1-4 (a): Verified + ID-less exclusion in SAME response shows excluded on VERY FIRST lookup ---
                nb4a_first = adapter.neighbors("ein:912400001")
                self.assertEqual(nb4a_first["edges"][0]["evidence_state"], "excluded")
                self.assertTrue(nb4a_first["edges"][0].get("needs_review"))

                # --- R12-P1-4 (b): Depth-2 lookup from A applies pre-existing live_conflict on B->C ---
                adapter.neighbors("ein:912410003")  # locks B->C as excluded
                nb4b = adapter.neighbors("ein:912410001", depth=2)
                bc_edge = next(e for e in nb4b["edges"] if e.get("edge_id") == "r12-4b-bc")
                self.assertEqual(bc_edge["evidence_state"], "excluded")

                # --- R12-P1-5: Shared pair conflict NOT cleared when Endpoint A includes extra URL-less tx2 ---
                adapter.fetch_fresh_direct_edges("ein:912500001", "ein:912500002", "grant")
                self.assertIsNotNone(adapter._get_conflict_info("ein:912500001", "ein:912500002", "grant", ""))
                st["p5_step"] = "extra_nourl"
                f5, _, _ = adapter.fetch_fresh_direct_edges("ein:912500001", "ein:912500002", "grant")
                self.assertEqual(f5[0]["evidence_state"], "excluded")
                self.assertTrue(f5[0].get("needs_review"))
                self.assertIsNotNone(adapter._get_conflict_info("ein:912500001", "ein:912500002", "grant", ""))

                # --- R12-P2-1: Exclusion priority is order-independent across path(A,B) and path(B,A) ---
                self.assertEqual(adapter.path("ein:912600001", "ein:912600002")["evidence_state"], "excluded")
                self.assertEqual(adapter.path("ein:912600002", "ein:912600001")["evidence_state"], "excluded")

                # --- R12-P2-2: 3-hop path rescores earlier candidates after later neighbor excludes first candidate ---
                p22 = adapter.path("ein:912700001", "ein:912700006")
                self.assertEqual(p22["evidence_state"], "possible")
                self.assertEqual(p22["steps"][0]["edge_id"], "r12-22-ab2")

                # --- R12-P2-3: Saved 2-step path updates earlier step when later step excludes it AND updates on re-save ---
                c23 = cases.respond({"action": "create", "name": "R12 P2-3"})
                path_steps = [
                    {"from": "ein:912800001", "to": "ein:912800002", "relation": "grant", "outgoing": True, "edge_id": "r12-23-ab"},
                    {"from": "ein:912800002", "to": "ein:912800003", "relation": "grant", "outgoing": True, "edge_id": "r12-23-bc"},
                ]
                o23_init = cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": path_steps})
                self.assertEqual(o23_init["entries"][0]["data"]["evidence_state"], "verified")
                st["p23_step"] = "excluded"
                o23_resaved = cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": path_steps})
                self.assertEqual(o23_resaved["entries"][0]["data"]["steps"][0]["evidence_state"], "excluded")
                self.assertEqual(o23_resaved["entries"][0]["data"]["evidence_state"], "excluded")
                self.assertTrue(o23_resaved["entries"][0]["data"].get("evidence_changed"))

                # --- R12-P2-4: depth_completed=999 exceeds requested depth=3 -> rejected as invalid_payload ---
                mh24 = client.get_graph_multi_hop("ein:912900001", depth=3)
                self.assertEqual(mh24["status"], "invalid_payload")
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r13_all_seven_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 7 P1 and 5 P2 Round 13 findings."""
        from app.server import _build_live_ask_evidence
        from graph.live_adapter import LiveApiUnavailable, LiveEdgeAmbiguousError, LiveEdgeNotConfirmedError
        from sources.live_api import is_valid_evidence_date

        # --- R13-P1-7: Impossible written dates with punctuation/day fragments rejected ---
        for bad_d in (
            "31. February 2025",
            "30, February 2025",
            "31st. February 2025",
            "30 / February 2025",
            "30:: February 2025",
            "30th day of February 2025",
            "February 2025, 31",
            "2025 30.02.2025",
        ):
            self.assertFalse(is_valid_evidence_date(bad_d), f"Must reject impossible date: {bad_d!r}")
        for good_d in (
            "10. March 2025",
            "10 March 2025",
            "March 2025",
            "2024 - March 2025",
            "119th Congress, March 2025",
        ):
            self.assertTrue(is_valid_evidence_date(good_d), f"Must accept valid date: {good_d!r}")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_explore_excl": False,
            "p1_ambig_excl": False,
            "p2_rev_nourl": False,
            "p3_step": "initial",
            "p6_step": "conflict",
            "p21_step": "excluded",
            "p23_step": "initial",
            "p24_amount": 100000,
        }

        class _R13Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R13-P1-1 (a): Pin verified, then Explore sees exclusion -> case_board rejects new checked finding!
                    if eid in ("ein:913100001", "ein:913100002"):
                        ed = [_e("r13-1a", "ein:913100001", "ein:913100002", state="excluded" if st["p1_explore_excl"] else "verified")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed}})
                        return

                    # R13-P1-1 (b): Pin verified, then ambiguous multi-edge save encounters exclusion on pin 1
                    if eid in ("ein:913110001", "ein:913110002"):
                        if not st["p1_ambig_excl"]:
                            ed = [_e("r13-1b-1", "ein:913110001", "ein:913110002")]
                        else:
                            ed = [
                                _e("r13-1b-1", "ein:913110001", "ein:913110002", state="excluded"),
                                _e("r13-1b-2", "ein:913110001", "ein:913110002"),
                                _e("r13-1b-3", "ein:913110001", "ein:913110002"),
                            ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed}})
                        return

                    # R13-P1-2: Truncated reversal WITHOUT source_url + valid sibling
                    if eid in ("ein:913200001", "ein:913200002"):
                        if not st["p2_rev_nourl"]:
                            ed2 = [_e("r13-rev2", "ein:913200001", "ein:913200002"), _e("r13-sib2", "ein:913200001", "ein:913200002")]
                            tr2 = False
                        else:
                            ed2 = [_e("r13-rev2", "ein:913200002", "ein:913200001", source_url=""), _e("r13-sib2", "ein:913200001", "ein:913200002")]
                            tr2 = True
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed2, "stats": {"truncated": tr2}}})
                        return

                    # R13-P1-3: First endpoint returns unconfirmed without URL, second endpoint returns 503 unavailable!
                    if eid == "ein:913300001":
                        ed3 = [_e("r13-3", eid, "ein:913300002")] if st["p3_step"] == "initial" else [_e("r13-3", eid, "ein:913300002", state="unconfirmed", source_url="")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A3"}, "edges": ed3}})
                        return
                    if eid == "ein:913300002":
                        if st["p3_step"] == "initial":
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B3"}, "edges": [_e("r13-3", "ein:913300001", eid)]}})
                        else:
                            self._send({"error": "upstream unavailable"}, 503)
                        return

                    # R13-P1-4: 150 initial edges (at limit=150) + ID-less exclusion from sub-neighborhood
                    if eid == "ein:913400001":
                        many_edges = [_e("r13-4-target", eid, "ein:913400002")] + [
                            _e(f"r13-4-pad-{i}", eid, f"ein:91349{i:04d}") for i in range(1, 150)
                        ]
                        nodes4 = [{"id": eid, "kind": "ein", "label": "A4"}, {"id": "ein:913400002", "kind": "ein", "label": "B4"}]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A4"}, "nodes": nodes4, "edges": many_edges}})
                        return
                    if eid == "ein:913400002":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B4"},
                                "edges": [_e(None, "ein:913400001", eid, state="excluded", source_url="")],
                            }
                        })
                        return

                    # R13-P1-5: Ask and Explore agree on bill with verified tx + ID-less URL-less exclusion
                    if eid == "bill:119-hr-9835":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": "119-HR-9835"},
                                "edges": [
                                    _e("r13-5-lob", "lobbying:1:5", eid, type="NAMED_IN_LD2", source_url="https://lda.senate.gov/x"),
                                    _e(None, "lobbying:1:5", eid, type="LOBBIED_ON", state="excluded", source_url=""),
                                ],
                            }
                        })
                        return

                    # R13-P1-6: Shared exclusion NOT cleared when tx2 has impossible date or empty conclusion_scope;
                    # tx-specific exclusion NOT cleared when tx itself has empty conclusion_scope!
                    if eid in ("ein:913600001", "ein:913600002"):
                        if st["p6_step"] == "conflict":
                            ed6 = [_e(None, "ein:913600001", "ein:913600002", state="excluded", source_url="")]
                        elif st["p6_step"] == "bad_date":
                            ed6 = [
                                _e("r13-6-1", "ein:913600001", "ein:913600002"),
                                _e("r13-6-2", "ein:913600001", "ein:913600002", connection_when="31. February 2025"),
                            ]
                        elif st["p6_step"] == "empty_limit":
                            ed6 = [
                                _e("r13-6-1", "ein:913600001", "ein:913600002"),
                                _e("r13-6-2", "ein:913600001", "ein:913600002", conclusion_scope=""),
                            ]
                        else:
                            ed6 = [_e("r13-6-1", "ein:913600001", "ein:913600002")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed6, "stats": {"truncated": False}}})
                        return

                    # R13-P2-1: Pre-existing excluded lock NOT weakened by truncated unconfirmed response!
                    if eid in ("ein:913700001", "ein:913700002"):
                        if st["p21_step"] == "excluded":
                            ed21 = [_e("r13-21", "ein:913700001", "ein:913700002", state="excluded")]
                            tr21 = False
                        else:
                            ed21 = [_e("r13-21", "ein:913700001", "ein:913700002", state="unconfirmed")]
                            tr21 = True
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed21, "stats": {"truncated": tr21}}})
                        return

                    # R13-P2-2: Two parallel verified edges A->B (e1, e2); B excludes e1 -> 3-hop path MUST pick e2 (verified) on FIRST lookup!
                    if eid == "ein:913800001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A22"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A22"}, {"id": "ein:913800002", "kind": "ein", "label": "B22"}],
                                "edges": [_e("r13-22-ab1", eid, "ein:913800002"), _e("r13-22-ab2", eid, "ein:913800002")],
                            }
                        })
                        return
                    if eid == "ein:913800002":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B22"},
                                "nodes": [{"id": "ein:913800001", "kind": "ein", "label": "A22"}, {"id": eid, "kind": "ein", "label": "B22"}, {"id": "ein:913800003", "kind": "ein", "label": "C22"}],
                                "edges": [
                                    _e("r13-22-ab1", "ein:913800001", eid, state="excluded"),
                                    _e("r13-22-ab2", "ein:913800001", eid),
                                    _e("r13-22-bc", eid, "ein:913800003"),
                                ],
                            }
                        })
                        return
                    if eid == "ein:913800004":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "D22"},
                                "nodes": [{"id": "ein:913800003", "kind": "ein", "label": "C22"}, {"id": eid, "kind": "ein", "label": "D22"}],
                                "edges": [_e("r13-22-cd", "ein:913800003", eid)],
                            }
                        })
                        return

                    # R13-P2-3, P2-4 & P2-5: Saved 2-step path financial attribute change -> history, failed URL-less exclusion -> updates saved path + board!
                    if eid == "ein:913900001":
                        if st["p23_step"] == "excl_nourl":
                            ed23 = [_e("r13-23-ab", eid, "ein:913900002", state="excluded", source_url="")]
                        else:
                            ed23 = [_e("r13-23-ab", eid, "ein:913900002", attributes={"total_usd": st["p24_amount"]})]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A23"}, "edges": ed23}})
                        return
                    if eid == "ein:913900002":
                        if st["p23_step"] == "excl_nourl":
                            ed23 = [_e("r13-23-ab", "ein:913900001", eid, state="excluded", source_url=""), _e("r13-23-bc", eid, "ein:913900003")]
                        else:
                            ed23 = [_e("r13-23-ab", "ein:913900001", eid, attributes={"total_usd": st["p24_amount"]}), _e("r13-23-bc", eid, "ein:913900003")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B23"}, "edges": ed23}})
                        return
                    if eid == "ein:913900003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C23"}, "edges": [_e("r13-23-bc", "ein:913900002", eid)]}})
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R13Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R13-P1-1 (a): Explore exclusion blocks new checked finding citing already-saved pin ---
                c1a = cases.respond({"action": "create", "name": "R13 P1-1a"})
                cases.respond({"action": "save", "case": c1a["id"], "kind": "pin", "id": "ein:913100001", "peer": "ein:913100002", "relation": "grant", "outgoing": True, "edge_id": "r13-1a"})
                k1a = cases.respond({"action": "open", "case": c1a["id"]})["entries"][0]["key"]
                st["p1_explore_excl"] = True
                adapter.neighbors("ein:913100001")  # records exclusion in live_conflict
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1a["id"], "title": "Blocked by conflict", "status": "checked", "sources": [{"kind": "pin", "id": k1a, "role": "supports"}]})

                # --- R13-P1-1 (b): Ambiguous save STILL reconciles excluded existing pin & downgrades finding ---
                c1b = cases.respond({"action": "create", "name": "R13 P1-1b"})
                cases.respond({"action": "save", "case": c1b["id"], "kind": "pin", "id": "ein:913110001", "peer": "ein:913110002", "relation": "grant", "outgoing": True, "edge_id": "r13-1b-1"})
                k1b = cases.respond({"action": "open", "case": c1b["id"]})["entries"][0]["key"]
                f1b = cases.respond({"action": "saveFinding", "case": c1b["id"], "title": "Before ambig", "status": "checked", "sources": [{"kind": "pin", "id": k1b, "role": "supports"}]})
                st["p1_ambig_excl"] = True
                with self.assertRaises(LiveEdgeAmbiguousError):
                    cases.respond({"action": "save", "case": c1b["id"], "kind": "pin", "id": "ein:913110001", "peer": "ein:913110002", "relation": "grant", "outgoing": True})
                o1b = cases.respond({"action": "open", "case": c1b["id"]})
                self.assertEqual(o1b["entries"][0]["data"]["edge"]["evidence_state"], "excluded")
                self.assertTrue(o1b["entries"][0]["data"].get("needs_review"))
                b1b = cases.respond({"action": "board", "case": c1b["id"]})
                self.assertEqual(next(f for f in b1b["findings"] if f["id"] == f1b["id"])["status"], "draft")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1b["id"], "title": "After ambig", "status": "checked", "sources": [{"kind": "pin", "id": k1b, "role": "supports"}]})

                # --- R13-P1-2: Truncated reversal WITHOUT source_url flags pin, downgrades finding & evicts cache ---
                c2 = cases.respond({"action": "create", "name": "R13 P1-2"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:913200001", "peer": "ein:913200002", "relation": "grant", "outgoing": True, "edge_id": "r13-rev2"})
                k2 = cases.respond({"action": "open", "case": c2["id"]})["entries"][0]["key"]
                f2 = cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Rev no URL", "status": "checked", "sources": [{"kind": "pin", "id": k2, "role": "supports"}]})
                st["p2_rev_nourl"] = True
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:913200001", "peer": "ein:913200002", "relation": "grant", "outgoing": True, "edge_id": "r13-sib2"})
                o2_rev = next(it["data"] for it in cases.respond({"action": "open", "case": c2["id"]})["entries"] if it["key"] == k2)
                self.assertEqual(o2_rev["edge"]["evidence_state"], "unconfirmed")
                self.assertTrue(o2_rev.get("needs_review"))
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c2["id"]})["findings"] if f["id"] == f2["id"])["status"], "draft")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:913200001", "ein:913200002", "grant", outgoing=True, edge_id="r13-rev2"))
                client.offline = True
                try:
                    with self.assertRaises(ValueError):
                        adapter.verify_edge("ein:913200001", "ein:913200002", "grant", outgoing=True, edge_id="r13-rev2")
                finally:
                    client.offline = False

                # --- R13-P1-3: Second endpoint 503 does NOT suppress unconfirmed downgrade from first endpoint ---
                adapter.neighbors("ein:913300001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:913300001", "ein:913300002", "grant", edge_id="r13-3"))
                st["p3_step"] = "unconf_and_503"
                with self.assertRaises(LiveApiUnavailable):
                    adapter.fetch_fresh_direct_edges("ein:913300001", "ein:913300002", "grant")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:913300001", "ein:913300002", "grant", edge_id="r13-3"))
                self.assertEqual(adapter._get_conflict_info("ein:913300001", "ein:913300002", "grant", "r13-3")[0], "unconfirmed")  # type: ignore[index]

                # --- R13-P1-4: 150 initial edges (at limit=150) STILL applies ID-less exclusion from sub-neighborhood ---
                mh4 = client.get_graph_multi_hop("ein:913400001", depth=2, limit=150)
                self.assertEqual(mh4["status"], "ok")
                t4 = next(e for e in mh4["data"]["data"]["edges"] if e.get("edge_id") == "r13-4-target")
                self.assertEqual(t4["state"], "excluded")
                self.assertTrue(t4.get("needs_review"))

                # --- R13-P1-5: Ask and Explore AGREE on bill with verified tx + ID-less URL-less exclusion ---
                ask5 = _build_live_ask_evidence("Trace 119-hr-9835", client, include_possible_paths=True)
                self.assertEqual(ask5["verified_edges"], [])
                self.assertEqual(ask5["excluded_edges_omitted"], 1)
                exp5 = adapter.neighbors("bill:119-hr-9835")
                self.assertEqual(exp5["edges"][0]["evidence_state"], "excluded")

                # --- R13-P1-6: Incomplete 4-part evidence (bad date or empty conclusion_scope) CANNOT clear shared exclusion ---
                adapter.fetch_fresh_direct_edges("ein:913600001", "ein:913600002", "grant")
                self.assertIsNotNone(adapter._get_conflict_info("ein:913600001", "ein:913600002", "grant", ""))
                for bad_mode in ("bad_date", "empty_limit"):
                    st["p6_step"] = bad_mode
                    f6, _, _ = adapter.fetch_fresh_direct_edges("ein:913600001", "ein:913600002", "grant")
                    self.assertTrue(all(x["evidence_state"] == "excluded" for x in f6), bad_mode)
                    self.assertIsNotNone(adapter._get_conflict_info("ein:913600001", "ein:913600002", "grant", ""), bad_mode)

                # --- R13-P2-1: Direct refresh with truncated unconfirmed does NOT weaken existing excluded lock ---
                c21 = cases.respond({"action": "create", "name": "R13 P2-1"})
                cases.respond({"action": "save", "case": c21["id"], "kind": "pin", "id": "ein:913700001", "peer": "ein:913700002", "relation": "grant", "outgoing": True, "edge_id": "r13-21"})
                st["p21_step"] = "trunc_unconf"
                cases.respond({"action": "save", "case": c21["id"], "kind": "pin", "id": "ein:913700001", "peer": "ein:913700002", "relation": "grant", "outgoing": True, "edge_id": "r13-21"})
                o21 = cases.respond({"action": "open", "case": c21["id"]})
                self.assertEqual(o21["entries"][0]["data"]["edge"]["evidence_state"], "excluded")

                # --- R13-P2-2: 3-hop path preserves parallel alternative A->B edge on VERY FIRST lookup ---
                p22 = adapter.path("ein:913800001", "ein:913800004")
                self.assertEqual(p22["evidence_state"], "verified")
                self.assertEqual(p22["steps"][0]["edge_id"], "r13-22-ab2")

                # --- R13-P2-3, P2-4 & P2-5: Saved path financial change history, failed URL-less exclusion commit, and board visibility ---
                c23 = cases.respond({"action": "create", "name": "R13 P2-345"})
                p_steps = [
                    {"from": "ein:913900001", "to": "ein:913900002", "relation": "grant", "outgoing": True, "edge_id": "r13-23-ab"},
                    {"from": "ein:913900002", "to": "ein:913900003", "relation": "grant", "outgoing": True, "edge_id": "r13-23-bc"},
                ]
                o23_1 = cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p_steps})
                self.assertEqual(o23_1["entries"][0]["data"]["steps"][0]["attributes"]["total_usd"], 100000)
                self.assertIn("100000", str(o23_1["entries"][0]["data"]["steps"][0]["proof"]))
                # R13-P2-4: Financial amount change triggers evidence_changed & previous_steps!
                st["p24_amount"] = 250000
                o23_2 = cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p_steps})
                self.assertTrue(o23_2["entries"][0]["data"].get("evidence_changed"))
                self.assertEqual(len(o23_2["entries"][0]["data"].get("previous_steps") or []), 1)
                self.assertEqual(o23_2["entries"][0]["data"]["steps"][0]["attributes"]["total_usd"], 250000)
                # R13-P2-3: Step 1 excluded without URL -> raises LiveEdgeNotConfirmedError AND commits excluded state on saved path!
                st["p23_step"] = "excl_nourl"
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p_steps})
                o23_3 = cases.respond({"action": "open", "case": c23["id"]})
                self.assertEqual(o23_3["entries"][0]["data"]["evidence_state"], "excluded")
                self.assertEqual(o23_3["entries"][0]["data"]["steps"][0]["evidence_state"], "excluded")
                self.assertTrue(o23_3["entries"][0]["data"].get("needs_review"))
                # R13-P2-5: Case board includes aggregate evidence_state & needs_review for saved path!
                b23 = cases.respond({"action": "board", "case": c23["id"]})
                path_ev = next(ev for ev in b23["events"] if ev.get("kind") == "path")
                self.assertEqual(path_ev["evidence_state"], "excluded")
                self.assertTrue(path_ev["needs_review"])
                self.assertEqual(path_ev["path"]["evidence_state"], "excluded")
                self.assertTrue(path_ev["path"]["needs_review"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r14_all_eight_p1_and_four_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 8 P1 and 4 P2 Round 14 findings."""
        from app.server import _build_live_ask_evidence
        from graph.live_adapter import (
            LiveApiInvalidPayload,
            LiveApiUnavailable,
            LiveEdgeAmbiguousError,
            LiveEdgeNotConfirmedError,
        )
        from sources.live_api import is_valid_evidence_date

        # --- R14-P1-7: Trailing day fragments after month ranges & punctuation rejected ---
        for bad_d in (
            "January-February 2025, 31",
            "February 2025; 31",
            "February 2025 (31)",
            "February 2025,, 31st",
            "February 2025 (day 31)",
            "February 2025 3000",
        ):
            self.assertFalse(is_valid_evidence_date(bad_d), f"Must reject trailing day fragment: {bad_d!r}")
        for good_d in (
            "2024 - March 2025",
            "March 2025 - 2026",
            "March 2025 (Q1)",
            "Q1 2025 (Jan-Mar 2025)",
        ):
            self.assertTrue(is_valid_evidence_date(good_d), f"Must accept valid period: {good_d!r}")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_excl": False,
            "p3_mode": "initial",
            "p3r_mode": "initial",
            "p4_step": "initial",
            "p6_mode": "conflict",
            "p8_excl": True,
            "p22_step": "initial",
            "p24_bad_center": False,
        }

        class _R14Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R14-P1-1 & R14-P1-2: Exclusion discovered in Explore must block document reports AND downgrade existing findings/entries!
                    if eid in ("ein:914100001", "ein:914100002"):
                        ed = [_e("r14-1", "ein:914100001", "ein:914100002", state="excluded" if st["p1_excl"] else "verified")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed}})
                        return

                    # R14-P1-3 (a): $100 -> excluded -> refreshed in Case 2 at $200 -> Case 1 $100 pin must NOT support new checked finding!
                    if eid in ("ein:914300001", "ein:914300002"):
                        if st["p3_mode"] == "initial":
                            ed3 = [_e("r14-3a", "ein:914300001", "ein:914300002", attributes={"total_usd": 100})]
                        elif st["p3_mode"] == "excluded":
                            ed3 = [_e("r14-3a", "ein:914300001", "ein:914300002", state="excluded", attributes={"total_usd": 100})]
                        else:
                            ed3 = [_e("r14-3a", "ein:914300001", "ein:914300002", attributes={"total_usd": 200})]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed3}})
                        return

                    # R14-P1-3 (b): A->B saved -> reversed B->A refreshed -> obsolete A->B pin must NOT support new checked finding!
                    if eid in ("ein:914310001", "ein:914310002"):
                        ed3r = (
                            [_e("r14-3b", "ein:914310001", "ein:914310002")]
                            if st["p3r_mode"] == "initial"
                            else [_e("r14-3b", "ein:914310002", "ein:914310001")]
                        )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed3r}})
                        return

                    # R14-P1-4: ID-less hop=2 (no is_direct) on bill AND URL-less hop=2 on endpoint 1 + 503 on endpoint 2!
                    if eid == "bill:119-hr-9844":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": "119-HR-9844"},
                                "edges": [
                                    _e("r14-4-bill", "lobbying:1:44", eid, type="NAMED_IN_LD2", source_url="https://lda.senate.gov/x"),
                                    _e(None, "lobbying:1:44", eid, type="LOBBIED_ON", hop=2, source_url=""),
                                ],
                            }
                        })
                        return
                    if eid == "ein:914400001":
                        ed4 = (
                            [_e("r14-4", eid, "ein:914400002")]
                            if st["p4_step"] == "initial"
                            else [_e("r14-4", eid, "ein:914400002", hop=2, source_url="")]
                        )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A4"}, "edges": ed4}})
                        return
                    if eid == "ein:914400002":
                        if st["p4_step"] == "initial":
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B4"}, "edges": [_e("r14-4", "ein:914400001", eid)]}})
                        else:
                            self._send({"error": "unavailable"}, 503)
                        return

                    # R14-P1-5: 150 initial edges + separate excluded edge B->C in sub-neighborhood beyond limit!
                    if eid == "ein:914500001":
                        many5 = [_e("r14-5-ab", eid, "ein:914500002")] + [
                            _e(f"r14-5-pad-{i}", eid, f"ein:91459{i:04d}") for i in range(1, 150)
                        ]
                        nodes5 = [{"id": eid, "kind": "ein", "label": "A5"}, {"id": "ein:914500002", "kind": "ein", "label": "B5"}]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A5"}, "nodes": nodes5, "edges": many5}})
                        return
                    if eid == "ein:914500002":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "B5"},
                                "edges": [_e("r14-5-bc", eid, "ein:914500003", state="excluded")],
                            }
                        })
                        return
                    if eid == "ein:914500003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C5"}, "edges": [_e("r14-5-bc", "ein:914500002", eid)]}})
                        return

                    # R14-P1-6: Duplicate copies with "2025" (valid str) and 2025 (invalid int) -> BOTH orders retain exclusion!
                    if eid in ("ein:914600001", "ein:914600002"):
                        if st["p6_mode"] == "conflict":
                            ed6 = [_e("r14-6", "ein:914600001", "ein:914600002", state="excluded")]
                        elif st["p6_mode"] == "str_first":
                            ed6 = [
                                _e("r14-6", "ein:914600001", "ein:914600002", connection_when="2025"),
                                _e("r14-6", "ein:914600001", "ein:914600002", connection_when=2025),
                            ]
                        else:
                            ed6 = [
                                _e("r14-6", "ein:914600001", "ein:914600002", connection_when=2025),
                                _e("r14-6", "ein:914600001", "ein:914600002", connection_when="2025"),
                            ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed6, "stats": {"truncated": False}}})
                        return

                    # R14-P1-8: Ask respects persistent exclusion previously recorded by Explore!
                    if eid == "bill:119-hr-9848":
                        ed8 = [_e("r14-8-lob", "lobbying:1:48", eid, type="NAMED_IN_LD2", source_url="https://lda.senate.gov/x", state="excluded" if st["p8_excl"] else "verified")]
                        self._send({"data": {"center": {"id": eid, "kind": "bill", "label": "119-HR-9848"}, "edges": ed8}})
                        return

                    # R14-P2-1: Wrong-direction or ambiguous path re-save must NOT corrupt valid saved paths!
                    if eid in ("ein:914700001", "ein:914700002", "ein:914700003"):
                        all21 = [
                            _e("r14-21-ab1", "ein:914700001", "ein:914700002"),
                            _e("r14-21-ab2", "ein:914700001", "ein:914700002"),
                            _e("r14-21-bc", "ein:914700002", "ein:914700003"),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [x for x in all21 if eid in (x["source"], x["target"])]}})
                        return

                    # R14-P2-2: Later path step failure preserves earlier step's $100 -> $200 financial update!
                    if eid == "ein:914800001":
                        amt = 100 if st["p22_step"] == "initial" else 200
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A22"}, "edges": [_e("r14-22-ab", eid, "ein:914800002", attributes={"total_usd": amt})]}})
                        return
                    if eid == "ein:914800002":
                        amt = 100 if st["p22_step"] == "initial" else 200
                        bc = _e("r14-22-bc", eid, "ein:914800003") if st["p22_step"] == "initial" else _e("r14-22-bc", eid, "ein:914800003", state="excluded", source_url="")
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B22"}, "edges": [_e("r14-22-ab", "ein:914800001", eid, attributes={"total_usd": amt}), bc]}})
                        return
                    if eid == "ein:914800003":
                        bc = _e("r14-22-bc", "ein:914800002", eid) if st["p22_step"] == "initial" else _e("r14-22-bc", "ein:914800002", eid, state="excluded", source_url="")
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C22"}, "edges": [bc]}})
                        return

                    # R14-P2-3: Direct path compares BOTH endpoints' parallel edges (excluded on A, verified parallel on B)!
                    if eid == "ein:914900001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A23"}, "edges": [_e("r14-23-excl", eid, "ein:914900002", state="excluded")]}})
                        return
                    if eid == "ein:914900002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B23"}, "edges": [_e("r14-23-ok", "ein:914900001", eid)]}})
                        return

                    # R14-P2-4: Mismatched center response raises LiveApiInvalidPayload with ZERO conflict/cache side effects!
                    if eid in ("ein:914950001", "ein:914950002"):
                        if st["p24_bad_center"] and eid == "ein:914950001":
                            self._send({
                                "data": {
                                    "center": {"id": "ein:914959999", "kind": "ein", "label": "WRONG"},
                                    "edges": [_e("r14-24", "ein:914950001", "ein:914950002", state="excluded")],
                                }
                            })
                            return
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r14-24", "ein:914950001", "ein:914950002")]}})
                        return

                    self._send({"error": "not found"}, 404)
                    return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R14Handler)
        mock_base = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                client = LiveCongressApiClient(
                    base_url=mock_base,
                    api_key="test-multihop",
                    offline=False,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                )
                adapter = LiveExplorerAdapter(client, td_path)
                cases = CaseFiles(td_path, live_explorer=adapter)

                # --- R14-P1-1 & R14-P1-2: Explore exclusion blocks document reports AND syncs open/entry/board/findings ---
                c1 = cases.respond({"action": "create", "name": "R14 P1-12"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:914100001", "peer": "ein:914100002", "relation": "grant", "outgoing": True, "edge_id": "r14-1"})
                k1 = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                f1 = cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Existing checked", "status": "checked", "sources": [{"kind": "pin", "id": k1, "role": "supports"}]})
                cases.respond({"action": "upload", "case": c1["id"], "name": "memo.txt", "content": base64.b64encode(b"Supporting public grant memo for review.").decode("ascii")})
                rep1 = cases.respond({"action": "startDocumentReport", "case": c1["id"]})
                ck1 = rep1["packet"]["checks"][0]["id"]
                st["p1_excl"] = True
                adapter.neighbors("ein:914100001")  # Explore discovers exclusion
                # R14-P1-1: Document report MUST reject excluded pin as supporting evidence!
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveReport", "case": c1["id"], "id": rep1["id"], "version": rep1["version"], "answers": {ck1: {"outcome": "supports", "note": "Confirmed", "source": {"kind": "pin", "id": k1, "locator": "row 1"}}}})
                # R14-P1-2: Board pin, existing finding, AND reopened saved pin/entry ALL agree it is excluded/draft!
                b1 = cases.respond({"action": "board", "case": c1["id"]})
                self.assertEqual(next(f for f in b1["findings"] if f["id"] == f1["id"])["status"], "draft")
                ent1 = cases.respond({"action": "entry", "case": c1["id"], "entry": k1})
                self.assertEqual(ent1["edge"]["evidence_state"], "excluded")
                self.assertTrue(ent1.get("needs_review"))
                self.assertTrue(ent1.get("previous_receipts"))

                # --- R14-P1-3 (a): Cross-case refresh $100 -> $200 blocks obsolete $100 pin ---
                c3a = cases.respond({"action": "create", "name": "R14 P1-3a Case 1"})
                c3b = cases.respond({"action": "create", "name": "R14 P1-3a Case 2"})
                cases.respond({"action": "save", "case": c3a["id"], "kind": "pin", "id": "ein:914300001", "peer": "ein:914300002", "relation": "grant", "outgoing": True, "edge_id": "r14-3a"})
                k3a = cases.respond({"action": "open", "case": c3a["id"]})["entries"][0]["key"]
                st["p3_mode"] = "excluded"
                adapter.neighbors("ein:914300001")
                st["p3_mode"] = "200"
                cases.respond({"action": "save", "case": c3b["id"], "kind": "pin", "id": "ein:914300001", "peer": "ein:914300002", "relation": "grant", "outgoing": True, "edge_id": "r14-3a"})
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c3a["id"], "title": "Stale 100", "status": "checked", "sources": [{"kind": "pin", "id": k3a, "role": "supports"}]})

                # --- R14-P1-3 (b): Reversed refresh B->A blocks obsolete A->B pin ---
                c3r = cases.respond({"action": "create", "name": "R14 P1-3b"})
                cases.respond({"action": "save", "case": c3r["id"], "kind": "pin", "id": "ein:914310001", "peer": "ein:914310002", "relation": "grant", "outgoing": True, "edge_id": "r14-3b"})
                k3r = cases.respond({"action": "open", "case": c3r["id"]})["entries"][0]["key"]
                st["p3r_mode"] = "reversed"
                adapter.verify_edge("ein:914310002", "ein:914310001", "grant", outgoing=True, edge_id="r14-3b", force_refresh=True)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c3r["id"], "title": "Stale dir", "status": "checked", "sources": [{"kind": "pin", "id": k3r, "role": "supports"}]})

                # --- R14-P1-4: ID-less hop=2 blocks Ask verified AND URL-less hop=2 + 503 on 2nd endpoint evicts cache ---
                ask4 = _build_live_ask_evidence("Trace 119-hr-9844", client, include_possible_paths=False)
                self.assertEqual(ask4["verified_edges"], [])
                adapter.neighbors("ein:914400001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:914400001", "ein:914400002", "grant", edge_id="r14-4"))
                st["p4_step"] = "hop2_503"
                with self.assertRaises(LiveApiUnavailable):
                    adapter.fetch_fresh_direct_edges("ein:914400001", "ein:914400002", "grant")
                self.assertIsNone(adapter.get_cached_direct_edge("ein:914400001", "ein:914400002", "grant", edge_id="r14-4"))

                # --- R14-P1-5: Overflow exclusion beyond display limit=150 STILL locks existing pin ---
                c5 = cases.respond({"action": "create", "name": "R14 P1-5"})
                adapter.neighbors("ein:914500003")
                cases.respond({"action": "save", "case": c5["id"], "kind": "pin", "id": "ein:914500002", "peer": "ein:914500003", "relation": "grant", "outgoing": True, "edge_id": "r14-5-bc"})
                k5 = cases.respond({"action": "open", "case": c5["id"]})["entries"][0]["key"]
                adapter.neighbors("ein:914500001", depth=2)  # 150 edges + excluded B->C in overflow!
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c5["id"], "title": "Blocked by overflow excl", "status": "checked", "sources": [{"kind": "pin", "id": k5, "role": "supports"}]})

                # --- R14-P1-6: Duplicate "2025" vs 2025 retains exclusion in BOTH orders ---
                adapter.fetch_fresh_direct_edges("ein:914600001", "ein:914600002", "grant")
                for mode6 in ("str_first", "int_first"):
                    st["p6_mode"] = mode6
                    f6, _, _ = adapter.fetch_fresh_direct_edges("ein:914600001", "ein:914600002", "grant")
                    self.assertEqual(f6[0]["evidence_state"], "excluded", mode6)
                    self.assertIsNotNone(adapter._get_conflict_info("ein:914600001", "ein:914600002", "grant", "r14-6"), mode6)

                # --- R14-P1-8: Ask honors persistent exclusion recorded by Explore even when next response says verified ---
                adapter.neighbors("bill:119-hr-9848")  # locks excluded
                st["p8_excl"] = False
                ask8 = _build_live_ask_evidence("Trace 119-hr-9848", client, include_possible_paths=True)
                self.assertEqual(ask8["verified_edges"], [])
                self.assertEqual(ask8["excluded_edges_omitted"], 1)

                # --- R14-P2-1: Wrong-direction or ambiguous path re-save leaves valid saved paths verified ---
                c21 = cases.respond({"action": "create", "name": "R14 P2-1"})
                p21_1 = [
                    {"from": "ein:914700001", "to": "ein:914700002", "relation": "grant", "outgoing": True, "edge_id": "r14-21-ab1"},
                    {"from": "ein:914700002", "to": "ein:914700003", "relation": "grant", "outgoing": True, "edge_id": "r14-21-bc"},
                ]
                p21_2 = [
                    {"from": "ein:914700001", "to": "ein:914700002", "relation": "grant", "outgoing": True, "edge_id": "r14-21-ab2"},
                    {"from": "ein:914700002", "to": "ein:914700003", "relation": "grant", "outgoing": True, "edge_id": "r14-21-bc"},
                ]
                cases.respond({"action": "save", "case": c21["id"], "kind": "path", "steps": p21_1})
                # Wrong direction request must NOT corrupt p21_1!
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    cases.respond({"action": "save", "case": c21["id"], "kind": "path", "steps": [{**p21_1[0], "outgoing": False}, p21_1[1]]})
                self.assertEqual(cases.respond({"action": "open", "case": c21["id"]})["entries"][0]["data"]["evidence_state"], "verified")
                # Ambiguous request with two valid parallel saved paths must NOT corrupt either!
                cases.respond({"action": "save", "case": c21["id"], "kind": "path", "steps": p21_2})
                with self.assertRaises(LiveEdgeAmbiguousError):
                    cases.respond({"action": "save", "case": c21["id"], "kind": "path", "steps": [{"from": "ein:914700001", "to": "ein:914700002", "relation": "grant", "outgoing": True}, p21_1[1]]})
                o21_all = cases.respond({"action": "open", "case": c21["id"]})["entries"]
                self.assertTrue(all(it["data"]["evidence_state"] == "verified" for it in o21_all))

                # --- R14-P2-2: Later path step exclusion preserves earlier step's $100 -> $200 financial update! ---
                c22 = cases.respond({"action": "create", "name": "R14 P2-2"})
                p22 = [
                    {"from": "ein:914800001", "to": "ein:914800002", "relation": "grant", "outgoing": True, "edge_id": "r14-22-ab"},
                    {"from": "ein:914800002", "to": "ein:914800003", "relation": "grant", "outgoing": True, "edge_id": "r14-22-bc"},
                ]
                cases.respond({"action": "save", "case": c22["id"], "kind": "path", "steps": p22})
                st["p22_step"] = "200_and_excl"
                with self.assertRaises(LiveEdgeNotConfirmedError):
                    cases.respond({"action": "save", "case": c22["id"], "kind": "path", "steps": p22})
                o22 = cases.respond({"action": "open", "case": c22["id"]})["entries"][0]["data"]
                self.assertEqual(o22["steps"][0]["attributes"]["total_usd"], 200)
                self.assertEqual(o22["steps"][1]["evidence_state"], "excluded")
                self.assertEqual(o22["evidence_state"], "excluded")
                self.assertEqual(o22["previous_steps"][0]["steps"][0]["attributes"]["total_usd"], 100)

                # --- R14-P2-3: Direct path compares parallel transactions from BOTH endpoints ---
                p23 = adapter.path("ein:914900001", "ein:914900002")
                self.assertEqual(p23["evidence_state"], "verified")
                self.assertEqual(p23["steps"][0]["edge_id"], "r14-23-ok")

                # --- R14-P2-4: Mismatched center raises LiveApiInvalidPayload with ZERO conflict or cache corruption ---
                adapter.neighbors("ein:914950001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:914950001", "ein:914950002", "grant", edge_id="r14-24"))
                st["p24_bad_center"] = True
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.fetch_fresh_direct_edges("ein:914950001", "ein:914950002", "grant")
                self.assertIsNone(adapter._get_conflict_info("ein:914950001", "ein:914950002", "grant", "r14-24"))
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:914950001", "ein:914950002", "grant", edge_id="r14-24"))
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r15_all_eight_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 8 P1 and 5 P2 Round 15 findings."""
        from graph.company_reviews import StaleDecision
        from graph.live_adapter import (
            LiveApiInvalidPayload,
            LiveApiUnavailable,
        )
        from sources.live_api import is_valid_evidence_date

        # --- R15-P1-8: Punctuated day fragments after month-year rejected ---
        for bad_d in (
            "February 2025 (day: 31)",
            "February 2025 Day #31",
            "February 2025 (day-31)",
            "February 2025 (day31)",
            "February 2025 (day no. 31)",
            "February 2025 (day 2026)",
            "31st day: of February 2025",
        ):
            self.assertFalse(is_valid_evidence_date(bad_d), f"Must reject invalid written date: {bad_d!r}")
        for good_d in (
            "March 2025 - 2026",
            "2024 - March 2025",
            "March 2025 (Q1)",
            "Q1 2025 (Jan-Mar 2025)",
        ):
            self.assertTrue(is_valid_evidence_date(good_d), f"Must accept valid period: {good_d!r}")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_amt": 100,
            "p2_amt": 100,
            "p3_state": "verified",
            "p4a_step": "100",
            "p4b_step": "100",
            "p5_excl": False,
            "p6_rev": False,
            "p7_indirect": False,
            "p21_missing_center": False,
            "p22_excl": False,
            "p23_mode": "initial",
            "p25_excl": False,
        }

        class _R15Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = parsed.path.split("/api/v1/entities/", 1)[1]
                    eid = urllib.parse.unquote(eid)
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R15-P1-1: Reviewed report stays reviewed after $100 -> $200 pin refresh
                    if eid in ("ein:915100001", "ein:915100002"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [_e("r15-1", "ein:915100001", "ein:915100002", attributes={"total_usd": st["p1_amt"]})],
                            }
                        })
                        return

                    # R15-P1-2: Explicit upstream ID starting with 'edge:' (edge_id_generated=False)
                    if eid in ("ein:915200001", "ein:915200002"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [_e("edge:upstream-1", "ein:915200001", "ein:915200002", attributes={"total_usd": st["p2_amt"]})],
                            }
                        })
                        return

                    # R15-P1-3: Verified pin downgraded to candidate/possible with identical receipt fields
                    if eid in ("ein:915300001", "ein:915300002"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [_e("r15-3", "ein:915300001", "ein:915300002", state=st["p3_state"])],
                            }
                        })
                        return

                    # R15-P1-4 (a): $100 -> $200 -> disappears from complete response
                    if eid in ("ein:915400001", "ein:915400002"):
                        if st["p4a_step"] == "100":
                            e4a = [_e("r15-4a", "ein:915400001", "ein:915400002", attributes={"total_usd": 100})]
                        elif st["p4a_step"] == "200":
                            e4a = [_e("r15-4a", "ein:915400001", "ein:915400002", attributes={"total_usd": 200})]
                        else:
                            e4a = []
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": e4a,
                                "stats": {"truncated": False},
                            }
                        })
                        return

                    # R15-P1-4 (b): $100 -> $200 and loses primary source_url
                    if eid in ("ein:915410001", "ein:915410002"):
                        if st["p4b_step"] == "100":
                            e4b = [_e("r15-4b", "ein:915410001", "ein:915410002", attributes={"total_usd": 100})]
                        else:
                            e4b = [_e("r15-4b", "ein:915410001", "ein:915410002", attributes={"total_usd": 200}, source_url="")]
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": e4b,
                                "stats": {"truncated": False},
                            }
                        })
                        return

                    # R15-P1-5: Ask receives excluded lobbying connection -> locks shared live_conflict for CaseFiles
                    if eid in ("bill:119-hr-9855", "lobbying:1:55"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": eid.split(":")[0], "label": eid},
                                "edges": [
                                    _e(
                                        "r15-5-lob",
                                        "lobbying:1:55",
                                        "bill:119-hr-9855",
                                        type="LOBBIED_ON",
                                        state="excluded" if st["p5_excl"] else "verified",
                                        source_url="https://lda.senate.gov/filings/r15-5",
                                    )
                                ],
                            }
                        })
                        return

                    # R15-P1-6: 150 edges + reversed verified edge in expanded overflow neighborhood
                    if eid == "ein:915600001":
                        many6 = [_e("r15-6-ab", eid, "ein:915600002")] + [
                            _e(f"r15-6-pad-{i}", eid, f"ein:91569{i:04d}") for i in range(1, 150)
                        ]
                        nodes6 = [{"id": eid, "kind": "ein", "label": "A6"}, {"id": "ein:915600002", "kind": "ein", "label": "B6"}]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A6"}, "nodes": nodes6, "edges": many6}})
                        return
                    if eid == "ein:915600002":
                        ed6b = (
                            [_e("r15-6-bc", "ein:915600003", eid)]  # reversed!
                            if st["p6_rev"]
                            else [_e("r15-6-bc", eid, "ein:915600003")]
                        )
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B6"}, "edges": ed6b}})
                        return
                    if eid == "ein:915600003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C6"}, "edges": [_e("r15-6-bc", "ein:915600002", eid)]}})
                        return

                    # R15-P1-7 & R15-P2-4: Depth-2 exploration of A expanding B->C
                    #   - R15-P1-7: B returns upstream hop=2 with no source_url on B->C -> invalidates saved direct B->C
                    #   - R15-P2-4: B returns normal direct ID-less B->C -> client expansion hop=2 must NOT invalidate B->C!
                    if eid == "ein:915700001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A7"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A7"}, {"id": "ein:915700002", "kind": "ein", "label": "B7"}],
                                "edges": [_e("r15-7-ab", eid, "ein:915700002")],
                            }
                        })
                        return
                    if eid in ("ein:915700002", "ein:915700003"):
                        ed7 = [
                            _e(
                                "r15-7-bc",
                                "ein:915700002",
                                "ein:915700003",
                                hop=2,
                                source_url="",
                            )
                            if st["p7_indirect"]
                            else _e("r15-7-bc", "ein:915700002", "ein:915700003")
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed7}})
                        return
                    if eid == "ein:915740001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A24"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A24"}, {"id": "ein:915740002", "kind": "ein", "label": "B24"}],
                                "edges": [_e("r15-24-ab", eid, "ein:915740002")],
                            }
                        })
                        return
                    if eid in ("ein:915740002", "ein:915740003"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [_e(None, "ein:915740002", "ein:915740003", connection_what="ID-less valid grant B24->C24")],
                            }
                        })
                        return

                    # R15-P2-1: Intermediate 3-hop response missing center + excluded copy of valid cached edge
                    if eid == "ein:915810001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "S1"}, "edges": [_e("r15-21-ab", eid, "ein:915810002")]}})
                        return
                    if eid == "ein:915810002":
                        if st["p21_missing_center"]:
                            self._send({
                                "data": {
                                    "edges": [
                                        _e("r15-21-ab", "ein:915810001", eid, state="excluded"),
                                        _e("r15-21-bc", eid, "ein:915810003"),
                                    ]
                                }
                            })
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "S2"}, "edges": [_e("r15-21-ab", "ein:915810001", eid)]}})
                        return
                    if eid == "ein:915810004":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "S4"}, "edges": [_e("r15-21-cd", "ein:915810003", eid)]}})
                        return

                    # R15-P2-2: Saved path excluded via Explore -> board, entry, open ALL agree excluded
                    if eid in ("ein:915820001", "ein:915820002", "ein:915820003"):
                        ed22 = []
                        if eid in ("ein:915820001", "ein:915820002"):
                            ed22.append(_e("r15-22-ab", "ein:915820001", "ein:915820002"))
                        if eid in ("ein:915820002", "ein:915820003"):
                            ed22.append(_e("r15-22-bc", "ein:915820002", "ein:915820003", state="excluded" if st["p22_excl"] else "verified"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed22}})
                        return

                    # R15-P2-3: Step 0 updates $100->$200, Step 1 endpoint B excludes bc, endpoint C returns 503
                    if eid == "ein:915830001":
                        amt = 200 if st["p23_mode"] == "degraded" else 100
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "P1"}, "edges": [_e("r15-23-ab", eid, "ein:915830002", attributes={"total_usd": amt})]}})
                        return
                    if eid == "ein:915830002":
                        amt = 200 if st["p23_mode"] == "degraded" else 100
                        ed23b = [
                            _e("r15-23-ab", "ein:915830001", eid, attributes={"total_usd": amt}),
                            _e("r15-23-bc", eid, "ein:915830003", state="excluded" if st["p23_mode"] == "degraded" else "verified"),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "P2"}, "edges": ed23b}})
                        return
                    if eid == "ein:915830003":
                        if st["p23_mode"] == "degraded":
                            self._send({"error": "upstream unavailable"}, 503)
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "P3"}, "edges": [_e("r15-23-bc", "ein:915830002", eid)]}})
                        return

                    # R15-P2-5: Report citing excluded pin as `challenges` stays reviewed after re-review
                    if eid in ("ein:915850001", "ein:915850002"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": eid},
                                "edges": [_e("r15-25", "ein:915850001", "ein:915850002", state="excluded" if st["p25_excl"] else "verified")],
                            }
                        })
                        return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R15Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R15-P1-1: Reviewed report invalidated when cited $100 pin refreshes to $200 ---
                c1 = cases.respond({"action": "create", "name": "R15 P1-1"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:915100001", "peer": "ein:915100002", "relation": "grant", "outgoing": True, "edge_id": "r15-1"})
                p1_key = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                cases.respond({"action": "upload", "case": c1["id"], "name": "grant1.txt", "content": base64.b64encode(b"Grant $100 receipt").decode("ascii")})
                rep1 = cases.respond({"action": "startDocumentReport", "case": c1["id"]})
                chk1 = rep1["packet"]["checks"][0]["id"]
                rep1_saved = cases.respond({
                    "action": "saveReport",
                    "case": c1["id"],
                    "id": rep1["id"],
                    "version": rep1["version"],
                    "memo": "Initial $100 review",
                    "answers": {chk1: {"outcome": "supports", "note": "Matches $100", "source": {"kind": "pin", "id": p1_key, "locator": "Schedule I"}}},
                })
                rep1_rev = cases.respond({"action": "reviewReport", "case": c1["id"], "id": rep1["id"], "version": rep1_saved["version"]})
                self.assertTrue(rep1_rev["reviewed"])
                st["p1_amt"] = 200
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:915100001", "peer": "ein:915100002", "relation": "grant", "outgoing": True, "edge_id": "r15-1"})
                # Stale review attempt with old version MUST fail!
                with self.assertRaises(StaleDecision):
                    cases.respond({"action": "reviewReport", "case": c1["id"], "id": rep1["id"], "version": rep1_rev["version"]})
                rep1_reopened = cases.respond({"action": "report", "case": c1["id"], "id": rep1["id"]})
                self.assertFalse(rep1_reopened["reviewed"])
                self.assertGreater(rep1_reopened["version"], rep1_rev["version"])

                # --- R15-P1-2: Explicit upstream ID starting with 'edge:' detects $100 -> $200 drift ---
                c2 = cases.respond({"action": "create", "name": "R15 P1-2"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:915200001", "peer": "ein:915200002", "relation": "grant", "outgoing": True, "edge_id": "edge:upstream-1"})
                p2_entry = cases.respond({"action": "open", "case": c2["id"]})["entries"][0]
                self.assertFalse(p2_entry["data"]["edge"].get("edge_id_generated"))
                st["p2_amt"] = 200
                adapter.neighbors("ein:915200001")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Stale edge:upstream-1", "status": "checked", "sources": [{"kind": "pin", "id": p2_entry["key"], "role": "supports"}]})

                # --- R15-P1-3: Verified pin downgraded to candidate/possible cannot support checked finding ---
                c3 = cases.respond({"action": "create", "name": "R15 P1-3"})
                cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:915300001", "peer": "ein:915300002", "relation": "grant", "outgoing": True, "edge_id": "r15-3"})
                p3_key = cases.respond({"action": "open", "case": c3["id"]})["entries"][0]["key"]
                st["p3_state"] = "candidate"
                nb3 = adapter.neighbors("ein:915300001")
                self.assertEqual(nb3["edges"][0]["evidence_state"], "possible")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c3["id"], "title": "Downgraded candidate", "status": "checked", "sources": [{"kind": "pin", "id": p3_key, "role": "supports"}]})

                # --- R15-P1-4 (a): $100 -> $200 -> disappears from complete response locks original $100 pin ---
                c4a = cases.respond({"action": "create", "name": "R15 P1-4a"})
                cases.respond({"action": "save", "case": c4a["id"], "kind": "pin", "id": "ein:915400001", "peer": "ein:915400002", "relation": "grant", "outgoing": True, "edge_id": "r15-4a"})
                p4a_key = cases.respond({"action": "open", "case": c4a["id"]})["entries"][0]["key"]
                st["p4a_step"] = "200"
                adapter.neighbors("ein:915400001")
                st["p4a_step"] = "gone"
                adapter.neighbors("ein:915400001")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c4a["id"], "title": "Removed edge $100", "status": "checked", "sources": [{"kind": "pin", "id": p4a_key, "role": "supports"}]})

                # --- R15-P1-4 (b): $100 -> $200 and loses primary source_url locks original $100 pin ---
                c4b = cases.respond({"action": "create", "name": "R15 P1-4b"})
                cases.respond({"action": "save", "case": c4b["id"], "kind": "pin", "id": "ein:915410001", "peer": "ein:915410002", "relation": "grant", "outgoing": True, "edge_id": "r15-4b"})
                p4b_key = cases.respond({"action": "open", "case": c4b["id"]})["entries"][0]["key"]
                st["p4b_step"] = "nourl"
                adapter.neighbors("ein:915410001")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c4b["id"], "title": "URL-less edge $100", "status": "checked", "sources": [{"kind": "pin", "id": p4b_key, "role": "supports"}]})

                # --- R15-P1-5: Ask receives excluded lobbying edge -> locks shared live_conflict for CaseFiles ---
                c5 = cases.respond({"action": "create", "name": "R15 P1-5"})
                cases.respond({"action": "save", "case": c5["id"], "kind": "pin", "id": "lobbying:1:55", "peer": "bill:119-hr-9855", "relation": "mention", "outgoing": True, "edge_id": "r15-5-lob"})
                p5_key = cases.respond({"action": "open", "case": c5["id"]})["entries"][0]["key"]
                st["p5_excl"] = True
                inv5 = run_bill_to_lobbying_investigation("bill:119-hr-9855", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv5["verified_edges"], [])
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c5["id"], "title": "Ask excluded lobbying", "status": "checked", "sources": [{"kind": "pin", "id": p5_key, "role": "supports"}]})

                # --- R15-P1-6: Reversed verified edge in overflow beyond 150-edge cap locks saved pin ---
                c6 = cases.respond({"action": "create", "name": "R15 P1-6"})
                cases.respond({"action": "save", "case": c6["id"], "kind": "pin", "id": "ein:915600002", "peer": "ein:915600003", "relation": "grant", "outgoing": True, "edge_id": "r15-6-bc"})
                p6_key = cases.respond({"action": "open", "case": c6["id"]})["entries"][0]["key"]
                st["p6_rev"] = True
                adapter.neighbors("ein:915600001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c6["id"], "title": "Overflow reversed", "status": "checked", "sources": [{"kind": "pin", "id": p6_key, "role": "supports"}]})

                # --- R15-P1-7: Upstream hop=2 (no URL) on B->C during depth-2 explore of A invalidates B->C ---
                c7 = cases.respond({"action": "create", "name": "R15 P1-7"})
                cases.respond({"action": "save", "case": c7["id"], "kind": "pin", "id": "ein:915700002", "peer": "ein:915700003", "relation": "grant", "outgoing": True, "edge_id": "r15-7-bc"})
                p7_key = cases.respond({"action": "open", "case": c7["id"]})["entries"][0]["key"]
                st["p7_indirect"] = True
                adapter.neighbors("ein:915700001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c7["id"], "title": "Expanded indirect B->C", "status": "checked", "sources": [{"kind": "pin", "id": p7_key, "role": "supports"}]})

                # --- R15-P2-4: Valid ID-less B->C stays verified when exploring A at depth 2 ---
                c24 = cases.respond({"action": "create", "name": "R15 P2-4"})
                cases.respond({"action": "save", "case": c24["id"], "kind": "pin", "id": "ein:915740002", "peer": "ein:915740003", "relation": "grant", "outgoing": True})
                p24_key = cases.respond({"action": "open", "case": c24["id"]})["entries"][0]["key"]
                adapter.neighbors("ein:915740001", depth=2)
                o24 = cases.respond({"action": "open", "case": c24["id"]})["entries"][0]["data"]
                self.assertEqual(o24["edge"]["evidence_state"], "verified")
                self.assertFalse(o24.get("needs_review"))
                f24 = cases.respond({"action": "saveFinding", "case": c24["id"], "title": "ID-less B->C valid", "status": "checked", "sources": [{"kind": "pin", "id": p24_key, "role": "supports"}]})
                b24 = cases.respond({"action": "board", "case": c24["id"]})
                self.assertEqual(next(f for f in b24["findings"] if f["id"] == f24["id"])["status"], "checked")

                # --- R15-P2-1: Missing center in intermediate 3-hop path raises LiveApiInvalidPayload with ZERO corruption ---
                adapter.neighbors("ein:915810001")
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:915810001", "ein:915810002", "grant", edge_id="r15-21-ab"))
                st["p21_missing_center"] = True
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.path("ein:915810001", "ein:915810004")
                self.assertIsNone(adapter._get_conflict_info("ein:915810001", "ein:915810002", "grant", "r15-21-ab"))
                self.assertIsNotNone(adapter.get_cached_direct_edge("ein:915810001", "ein:915810002", "grant", edge_id="r15-21-ab"))

                # --- R15-P2-2: Saved path excluded via Explore returns excluded across board, entry, and open ---
                c22 = cases.respond({"action": "create", "name": "R15 P2-2"})
                p22_steps = [
                    {"from": "ein:915820001", "to": "ein:915820002", "relation": "grant", "outgoing": True, "edge_id": "r15-22-ab"},
                    {"from": "ein:915820002", "to": "ein:915820003", "relation": "grant", "outgoing": True, "edge_id": "r15-22-bc"},
                ]
                o22_init = cases.respond({"action": "save", "case": c22["id"], "kind": "path", "steps": p22_steps})
                p22_key = o22_init["entries"][0]["key"]
                st["p22_excl"] = True
                adapter.neighbors("ein:915820002")
                b22 = cases.respond({"action": "board", "case": c22["id"]})
                e22 = cases.respond({"action": "entry", "case": c22["id"], "entry": p22_key})
                o22 = cases.respond({"action": "open", "case": c22["id"]})
                self.assertEqual(b22["events"][0]["path"]["evidence_state"], "excluded")
                self.assertEqual(e22["evidence_state"], "excluded")
                self.assertEqual(o22["entries"][0]["data"]["evidence_state"], "excluded")
                self.assertTrue(len(o22["entries"][0]["data"].get("previous_steps") or []) >= 1)

                # --- R15-P2-3: 503 on last endpoint preserves earlier $100->$200 update & confirmed exclusion ---
                c23 = cases.respond({"action": "create", "name": "R15 P2-3"})
                p23_steps = [
                    {"from": "ein:915830001", "to": "ein:915830002", "relation": "grant", "outgoing": True, "edge_id": "r15-23-ab"},
                    {"from": "ein:915830002", "to": "ein:915830003", "relation": "grant", "outgoing": True, "edge_id": "r15-23-bc"},
                ]
                cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p23_steps})
                st["p23_mode"] = "degraded"
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p23_steps})
                o23 = cases.respond({"action": "open", "case": c23["id"]})["entries"][0]["data"]
                self.assertEqual(o23["steps"][0]["attributes"]["total_usd"], 200)
                self.assertEqual(o23["steps"][1]["evidence_state"], "excluded")
                self.assertEqual(o23["evidence_state"], "excluded")
                self.assertEqual(o23["previous_steps"][0]["steps"][0]["attributes"]["total_usd"], 100)

                # --- R15-P2-5: Reviewed `challenges` on excluded pin stays reviewed across subsequent opens ---
                c25 = cases.respond({"action": "create", "name": "R15 P2-5"})
                cases.respond({"action": "save", "case": c25["id"], "kind": "pin", "id": "ein:915850001", "peer": "ein:915850002", "relation": "grant", "outgoing": True, "edge_id": "r15-25"})
                p25_key = cases.respond({"action": "open", "case": c25["id"]})["entries"][0]["key"]
                cases.respond({"action": "upload", "case": c25["id"], "name": "ch25.txt", "content": base64.b64encode(b"Challenge doc").decode("ascii")})
                rep25 = cases.respond({"action": "startDocumentReport", "case": c25["id"]})
                chk25 = rep25["packet"]["checks"][0]["id"]
                rep25_s = cases.respond({
                    "action": "saveReport",
                    "case": c25["id"],
                    "id": rep25["id"],
                    "version": rep25["version"],
                    "memo": "Initial challenge",
                    "answers": {chk25: {"outcome": "challenges", "note": "Challenges claim", "source": {"kind": "pin", "id": p25_key, "locator": "Schedule I"}}},
                })
                rep25_r1 = cases.respond({"action": "reviewReport", "case": c25["id"], "id": rep25["id"], "version": rep25_s["version"]})
                self.assertTrue(rep25_r1["reviewed"])
                # Transition verified -> excluded MUST invalidate prior review!
                st["p25_excl"] = True
                adapter.neighbors("ein:915850001")
                rep25_open_after_excl = cases.respond({"action": "report", "case": c25["id"], "id": rep25["id"]})
                self.assertFalse(rep25_open_after_excl["reviewed"])
                # Now re-review the unchanged excluded evidence in the permitted `challenges` role -> MUST stay reviewed!
                rep25_r2 = cases.respond({"action": "reviewReport", "case": c25["id"], "id": rep25["id"], "version": rep25_open_after_excl["version"]})
                self.assertTrue(rep25_r2["reviewed"])
                rep25_reopen = cases.respond({"action": "report", "case": c25["id"], "id": rep25["id"]})
                self.assertTrue(rep25_reopen["reviewed"])
                rep25_list = cases.respond({"action": "reports", "case": c25["id"]})["items"]
                self.assertTrue(rep25_list[0]["reviewed"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r16_all_six_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 6 P1 and 5 P2 Round 16 findings."""
        import urllib.parse

        from graph.live_adapter import LiveApiUnavailable
        from sources.live_api import is_valid_evidence_date

        # --- R16-P1-6: Complete written date validation rejects unsupported day descriptions ---
        for bad_d in (
            "February 2025 (day number 31)",
            "February 2025 (day of month: 31)",
            "February 2025 (day is 31)",
            "February 2025 on day 31",
            "February 2025 - on the 31st",
            "February 2025 (day thirty-one)",
        ):
            self.assertFalse(is_valid_evidence_date(bad_d), f"Must reject invalid written date: {bad_d!r}")
        for good_d in (
            "2025-03-10",
            "Tax year 2023",
            "2025–2026 LDA filings",
            "March 2025 - 2026",
            "2024 - March 2025",
            "March 2025 (Q1)",
            "Q1 2025 (Jan-Mar 2025)",
            "119th Congress (2025-2026)",
            "Form 990 (2024)",
            "1st quarter 2025",
        ):
            self.assertTrue(is_valid_evidence_date(good_d), f"Must accept valid period: {good_d!r}")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_mode": "100",
            "p2a_expand": False,
            "p3_mode": "initial",
            "p4_removed": False,
            "p5_cand": False,
            "p22_amt": 100,
            "p23_degraded": False,
            "p24_excl": False,
            "p25_excl": False,
        }

        class _R16Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R16-P1-1: Visible client-expanded B->C updates $100->$200 or candidate during depth-2 explore of A
                    if eid == "ein:916100001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A1"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A1"}, {"id": "ein:916100002", "kind": "ein", "label": "B1"}],
                                "edges": [_e("r16-1-ab", eid, "ein:916100002")],
                            }
                        })
                        return
                    if eid in ("ein:916100002", "ein:916100003"):
                        if st["p1_mode"] == "100":
                            e1 = [_e("r16-1-bc", "ein:916100002", "ein:916100003", attributes={"total_usd": 100})]
                        elif st["p1_mode"] == "200":
                            e1 = [_e("r16-1-bc", "ein:916100002", "ein:916100003", attributes={"total_usd": 200})]
                        else:
                            e1 = [_e("r16-1-bc", "ein:916100002", "ein:916100003", state="candidate", attributes={"total_usd": 200})]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": e1}})
                        return

                    # R16-P1-2 (a): Expand A through B (no hop) & C (explicit hop=2) -> must mark B->C indirect/unconfirmed!
                    if eid == "ein:916200001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A2a"},
                                "nodes": [
                                    {"id": eid, "kind": "ein", "label": "A2a"},
                                    {"id": "ein:916200002", "kind": "ein", "label": "B2a"},
                                    {"id": "ein:916200003", "kind": "ein", "label": "C2a"},
                                ],
                                "edges": [
                                    _e("r16-2a-ab", eid, "ein:916200002"),
                                    _e("r16-2a-ac", eid, "ein:916200003"),
                                ],
                            }
                        })
                        return
                    if eid == "ein:916200002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B2a"}, "edges": [_e("r16-2a-bc", "ein:916200002", "ein:916200003")]}})
                        return
                    if eid == "ein:916200003":
                        ed2c = [_e("r16-2a-bc", "ein:916200002", "ein:916200003", hop=2)] if st["p2a_expand"] else [_e("r16-2a-bc", "ein:916200002", "ein:916200003")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C2a"}, "edges": ed2c}})
                        return

                    # R16-P1-2 (b): Expand A through B (ID-less no hop) & C (ID-less explicit hop=1) -> must stay verified!
                    if eid == "ein:916210001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A2b"},
                                "nodes": [
                                    {"id": eid, "kind": "ein", "label": "A2b"},
                                    {"id": "ein:916210002", "kind": "ein", "label": "B2b"},
                                    {"id": "ein:916210003", "kind": "ein", "label": "C2b"},
                                ],
                                "edges": [
                                    _e("r16-2b-ab", eid, "ein:916210002"),
                                    _e("r16-2b-ac", eid, "ein:916210003"),
                                ],
                            }
                        })
                        return
                    if eid == "ein:916210002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B2b"}, "edges": [_e(None, "ein:916210002", "ein:916210003", connection_what="ID-less direct B2b->C2b")]}})
                        return
                    if eid == "ein:916210003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C2b"}, "edges": [_e(None, "ein:916210002", "ein:916210003", hop=1, connection_what="ID-less direct B2b->C2b")]}})
                        return

                    # R16-P1-3: B returns candidate (or missing URL), C returns HTTP 503 -> B downgrade persists!
                    if eid == "ein:916300001":
                        if st["p3_mode"] == "initial":
                            ed3 = [_e("r16-3", eid, "ein:916300002")]
                        elif st["p3_mode"] == "candidate":
                            ed3 = [_e("r16-3", eid, "ein:916300002", state="candidate")]
                        else:
                            ed3 = [_e("r16-3", eid, "ein:916300002", source_url="")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B3"}, "edges": ed3}})
                        return
                    if eid == "ein:916300002":
                        if st["p3_mode"] == "initial":
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C3"}, "edges": [_e("r16-3", "ein:916300001", eid)]}})
                        else:
                            self._send({"error": "upstream 503"}, 503)
                        return

                    # R16-P1-4: Ask complete response with edges=[] invalidates removed lobbying connection
                    if eid in ("bill:119-hr-9864", "lobbying:1:64"):
                        e4 = [] if (eid == "bill:119-hr-9864" and st["p4_removed"]) else [
                            _e("r16-4-lob", "lobbying:1:64", "bill:119-hr-9864", type="LOBBIED_ON", source_url="https://lda.senate.gov/r16-4")
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": eid.split(":")[0], "label": eid}, "edges": e4, "stats": {"truncated": False}}})
                        return

                    # R16-P1-5 & R16-P2-1: Ask on unchanged $100 lobbying edge stays verified; candidate downgrade on ID-less invalidates!
                    if eid in ("bill:119-hr-9865", "lobbying:1:65"):
                        e5 = [
                            _e("r16-21-unchanged", "lobbying:1:65", "bill:119-hr-9865", type="LOBBIED_ON", source_url="https://lda.senate.gov/r16-21", attributes={"total_usd": 100}),
                            _e(None, "lobbying:1:65", "bill:119-hr-9865", type="LOBBIED_ON", state="candidate" if st["p5_cand"] else "verified", connection_what="ID-less lobbying R16-5", source_url="https://lda.senate.gov/r16-5"),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": eid.split(":")[0], "label": eid}, "edges": e5, "stats": {"truncated": False}}})
                        return

                    # R16-P2-1 (overflow): 150 edges + unchanged $100 edge in overflow must NOT invalidate valid finding!
                    if eid == "ein:916211001":
                        many21 = [_e("r16-21-ab", eid, "ein:916211002")] + [
                            _e(f"r16-21-pad-{i}", eid, f"ein:916219{i:03d}") for i in range(1, 150)
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A21"}, "nodes": [{"id": eid, "kind": "ein", "label": "A21"}, {"id": "ein:916211002", "kind": "ein", "label": "B21"}], "edges": many21}})
                        return
                    if eid in ("ein:916211002", "ein:916211003"):
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r16-21-bc", "ein:916211002", "ein:916211003", attributes={"total_usd": 100})]}})
                        return

                    # R16-P2-2: Saved path preserves edge_id_generated=False for explicit 'edge:upstream-1'
                    if eid in ("ein:916220001", "ein:916220002", "ein:916220003"):
                        ed22 = []
                        if eid in ("ein:916220001", "ein:916220002"):
                            ed22.append(_e("edge:upstream-1", "ein:916220001", "ein:916220002", attributes={"total_usd": st["p22_amt"]}))
                        if eid in ("ein:916220002", "ein:916220003"):
                            ed22.append(_e("r16-22-bc", "ein:916220002", "ein:916220003"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed22}})
                        return

                    # R16-P2-3: Step 0 becomes candidate (`possible`), endpoint C returns 503 -> path becomes `possible` everywhere!
                    if eid in ("ein:916230001", "ein:916230002"):
                        ed23 = [_e("r16-23-ab", "ein:916230001", "ein:916230002", state="candidate" if st["p23_degraded"] else "verified")]
                        if eid == "ein:916230002":
                            ed23.append(_e("r16-23-bc", "ein:916230002", "ein:916230003"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed23}})
                        return
                    if eid == "ein:916230003":
                        if st["p23_degraded"]:
                            self._send({"error": "upstream 503"}, 503)
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r16-23-bc", "ein:916230002", eid)]}})
                        return

                    # R16-P2-4: Context citation becoming excluded invalidates checked finding, re-checking stays checked!
                    if eid in ("ein:916240001", "ein:916240002", "ein:916240003"):
                        ed24 = []
                        if eid in ("ein:916240001", "ein:916240002"):
                            ed24.append(_e("r16-24-sup", "ein:916240001", "ein:916240002"))
                        if eid in ("ein:916240001", "ein:916240003"):
                            ed24.append(_e("r16-24-ctx", "ein:916240001", "ein:916240003", state="excluded" if st["p24_excl"] else "verified"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed24}})
                        return

                    # R16-P2-5: Saving unrelated company returns already-synced excluded state for existing pin!
                    if eid in ("ein:916250001", "ein:916250002"):
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r16-25", "ein:916250001", "ein:916250002", state="excluded" if st["p25_excl"] else "verified")]}})
                        return
                    if eid == "ein:916250099":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Unrelated Org"}, "edges": []}})
                        return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R16Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R16-P1-1: Visible client-expanded B->C updates ($100->$200 & candidate) invalidate stale pin ---
                c1 = cases.respond({"action": "create", "name": "R16 P1-1"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:916100002", "peer": "ein:916100003", "relation": "grant", "outgoing": True, "edge_id": "r16-1-bc"})
                p1_key = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                st["p1_mode"] = "200"
                adapter.neighbors("ein:916100001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Stale $100", "status": "checked", "sources": [{"kind": "pin", "id": p1_key, "role": "supports"}]})
                # Refresh to $200, then downgrade to candidate via depth-2 explore of A!
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:916100002", "peer": "ein:916100003", "relation": "grant", "outgoing": True, "edge_id": "r16-1-bc"})
                st["p1_mode"] = "candidate"
                adapter.neighbors("ein:916100001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Candidate after depth-2", "status": "checked", "sources": [{"kind": "pin", "id": p1_key, "role": "supports"}]})

                # --- R16-P1-2 (a): B omits hop + C sends explicit hop=2 -> invalidates direct B->C ---
                c2a = cases.respond({"action": "create", "name": "R16 P1-2a"})
                cases.respond({"action": "save", "case": c2a["id"], "kind": "pin", "id": "ein:916200002", "peer": "ein:916200003", "relation": "grant", "outgoing": True, "edge_id": "r16-2a-bc"})
                p2a_key = cases.respond({"action": "open", "case": c2a["id"]})["entries"][0]["key"]
                st["p2a_expand"] = True
                adapter.neighbors("ein:916200001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c2a["id"], "title": "Masked hop=2", "status": "checked", "sources": [{"kind": "pin", "id": p2a_key, "role": "supports"}]})

                # --- R16-P1-2 (b): B omits hop + C sends explicit hop=1 on ID-less B->C -> stays verified! ---
                c2b = cases.respond({"action": "create", "name": "R16 P1-2b"})
                cases.respond({"action": "save", "case": c2b["id"], "kind": "pin", "id": "ein:916210002", "peer": "ein:916210003", "relation": "grant", "outgoing": True})
                p2b_key = cases.respond({"action": "open", "case": c2b["id"]})["entries"][0]["key"]
                adapter.neighbors("ein:916210001", depth=2)
                f2b = cases.respond({"action": "saveFinding", "case": c2b["id"], "title": "Valid ID-less hop=1", "status": "checked", "sources": [{"kind": "pin", "id": p2b_key, "role": "supports"}]})
                b2b = cases.respond({"action": "board", "case": c2b["id"]})
                self.assertEqual(next(f for f in b2b["findings"] if f["id"] == f2b["id"])["status"], "checked")

                # --- R16-P1-3: B returns candidate/no-URL + C returns 503 -> B downgrade persists! ---
                c3 = cases.respond({"action": "create", "name": "R16 P1-3"})
                cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:916300001", "peer": "ein:916300002", "relation": "grant", "outgoing": True, "edge_id": "r16-3"})
                p3_key = cases.respond({"action": "open", "case": c3["id"]})["entries"][0]["key"]
                st["p3_mode"] = "candidate"
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:916300001", "peer": "ein:916300002", "relation": "grant", "outgoing": True, "edge_id": "r16-3"})
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c3["id"], "title": "Candidate before 503", "status": "checked", "sources": [{"kind": "pin", "id": p3_key, "role": "supports"}]})
                # Also verify missing URL before 503!
                st["p3_mode"] = "initial"
                cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:916300001", "peer": "ein:916300002", "relation": "grant", "outgoing": True, "edge_id": "r16-3"})
                st["p3_mode"] = "nourl"
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "ein:916300001", "peer": "ein:916300002", "relation": "grant", "outgoing": True, "edge_id": "r16-3"})
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c3["id"], "title": "Missing URL before 503", "status": "checked", "sources": [{"kind": "pin", "id": p3_key, "role": "supports"}]})

                # --- R16-P1-4: Ask complete empty response invalidates removed lobbying connection ---
                c4 = cases.respond({"action": "create", "name": "R16 P1-4"})
                cases.respond({"action": "save", "case": c4["id"], "kind": "pin", "id": "lobbying:1:64", "peer": "bill:119-hr-9864", "relation": "mention", "outgoing": True, "edge_id": "r16-4-lob"})
                p4_key = cases.respond({"action": "open", "case": c4["id"]})["entries"][0]["key"]
                st["p4_removed"] = True
                inv4 = run_bill_to_lobbying_investigation("bill:119-hr-9864", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv4["edges"], [])
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c4["id"], "title": "Removed via Ask", "status": "checked", "sources": [{"kind": "pin", "id": p4_key, "role": "supports"}]})

                # --- R16-P2-1 (Ask) & R16-P1-5 (ID-less candidate downgrade via Ask) ---
                c5 = cases.respond({"action": "create", "name": "R16 P1-5 & P2-1"})
                cases.respond({"action": "save", "case": c5["id"], "kind": "pin", "id": "lobbying:1:65", "peer": "bill:119-hr-9865", "relation": "mention", "outgoing": True, "edge_id": "r16-21-unchanged"})
                p21_key = cases.respond({"action": "open", "case": c5["id"]})["entries"][0]["key"]
                f21 = cases.respond({"action": "saveFinding", "case": c5["id"], "title": "Unchanged $100 finding", "status": "checked", "sources": [{"kind": "pin", "id": p21_key, "role": "supports"}]})
                # Save ID-less lobbying edge too!
                nb65 = adapter.neighbors("bill:119-hr-9865")
                idless_e = next(e for e in nb65["edges"] if e.get("edge_id_generated"))
                cases.respond({"action": "save", "case": c5["id"], "kind": "pin", "id": "lobbying:1:65", "peer": "bill:119-hr-9865", "relation": "mention", "outgoing": True, "edge_id": idless_e["edge_id"]})
                p5_idless_key = next(it["key"] for it in cases.respond({"action": "open", "case": c5["id"]})["entries"] if it["data"]["edge"]["edge_id"] == idless_e["edge_id"])
                # Run Ask with unchanged $100 edge -> f21 MUST stay checked!
                run_bill_to_lobbying_investigation("bill:119-hr-9865", allow_live=True, allow_demo=False, api_client=client)
                b21_after_ask = cases.respond({"action": "board", "case": c5["id"]})
                self.assertEqual(next(f for f in b21_after_ask["findings"] if f["id"] == f21["id"])["status"], "checked")
                # Now downgrade ID-less edge to candidate and run Ask -> ID-less pin MUST be blocked while unchanged $100 stays checked!
                st["p5_cand"] = True
                inv5 = run_bill_to_lobbying_investigation("bill:119-hr-9865", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(len(inv5["uncertain_edges"]), 1)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c5["id"], "title": "ID-less candidate via Ask", "status": "checked", "sources": [{"kind": "pin", "id": p5_idless_key, "role": "supports"}]})
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c5["id"]})["findings"] if f["id"] == f21["id"])["status"], "checked")

                # --- R16-P2-1 (overflow): Unchanged $100 edge beyond 150-edge limit stays checked! ---
                c21o = cases.respond({"action": "create", "name": "R16 P2-1 overflow"})
                cases.respond({"action": "save", "case": c21o["id"], "kind": "pin", "id": "ein:916211002", "peer": "ein:916211003", "relation": "grant", "outgoing": True, "edge_id": "r16-21-bc"})
                p21o_key = cases.respond({"action": "open", "case": c21o["id"]})["entries"][0]["key"]
                f21o = cases.respond({"action": "saveFinding", "case": c21o["id"], "title": "Unchanged overflow $100", "status": "checked", "sources": [{"kind": "pin", "id": p21o_key, "role": "supports"}]})
                adapter.neighbors("ein:916211001", depth=2)
                b21o = cases.respond({"action": "board", "case": c21o["id"]})
                self.assertEqual(next(f for f in b21o["findings"] if f["id"] == f21o["id"])["status"], "checked")

                # --- R16-P2-2: Saved path preserves edge_id_generated=False on 'edge:upstream-1' ---
                c22 = cases.respond({"action": "create", "name": "R16 P2-2"})
                p22_steps = [
                    {"from": "ein:916220001", "to": "ein:916220002", "relation": "grant", "outgoing": True, "edge_id": "edge:upstream-1"},
                    {"from": "ein:916220002", "to": "ein:916220003", "relation": "grant", "outgoing": True, "edge_id": "r16-22-bc"},
                ]
                o22_saved = cases.respond({"action": "save", "case": c22["id"], "kind": "path", "steps": p22_steps})
                self.assertIs(o22_saved["entries"][0]["data"]["steps"][0]["edge_id_generated"], False)
                st["p22_amt"] = 200
                adapter.neighbors("ein:916220001")
                o22_after = cases.respond({"action": "open", "case": c22["id"]})["entries"][0]["data"]
                self.assertEqual(o22_after["evidence_state"], "unconfirmed")

                # --- R16-P2-3: Partially refreshed path with step 0=`possible` and C=503 becomes `possible` everywhere! ---
                c23 = cases.respond({"action": "create", "name": "R16 P2-3"})
                p23_steps = [
                    {"from": "ein:916230001", "to": "ein:916230002", "relation": "grant", "outgoing": True, "edge_id": "r16-23-ab"},
                    {"from": "ein:916230002", "to": "ein:916230003", "relation": "grant", "outgoing": True, "edge_id": "r16-23-bc"},
                ]
                p23_key = cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p23_steps})["entries"][0]["key"]
                st["p23_degraded"] = True
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c23["id"], "kind": "path", "steps": p23_steps})
                o23 = cases.respond({"action": "open", "case": c23["id"]})["entries"][0]["data"]
                e23 = cases.respond({"action": "entry", "case": c23["id"], "entry": p23_key})
                b23 = cases.respond({"action": "board", "case": c23["id"]})
                self.assertEqual(o23["steps"][0]["evidence_state"], "possible")
                self.assertEqual(o23["evidence_state"], "possible")
                self.assertEqual(e23["evidence_state"], "possible")
                self.assertEqual(b23["events"][0]["evidence_state"], "possible")

                # --- R16-P2-4: Context citation becoming excluded invalidates checked finding; re-checking stays checked! ---
                c24 = cases.respond({"action": "create", "name": "R16 P2-4"})
                cases.respond({"action": "save", "case": c24["id"], "kind": "pin", "id": "ein:916240001", "peer": "ein:916240002", "relation": "grant", "outgoing": True, "edge_id": "r16-24-sup"})
                cases.respond({"action": "save", "case": c24["id"], "kind": "pin", "id": "ein:916240001", "peer": "ein:916240003", "relation": "grant", "outgoing": True, "edge_id": "r16-24-ctx"})
                e24_all = cases.respond({"action": "open", "case": c24["id"]})["entries"]
                sup_k = next(it["key"] for it in e24_all if it["data"]["edge"]["edge_id"] == "r16-24-sup")
                ctx_k = next(it["key"] for it in e24_all if it["data"]["edge"]["edge_id"] == "r16-24-ctx")
                f24 = cases.respond({
                    "action": "saveFinding",
                    "case": c24["id"],
                    "title": "Finding with context pin",
                    "status": "checked",
                    "sources": [
                        {"kind": "pin", "id": sup_k, "role": "supports"},
                        {"kind": "pin", "id": ctx_k, "role": "context"},
                    ],
                })
                st["p24_excl"] = True
                adapter.neighbors("ein:916240001")
                b24_after = cases.respond({"action": "board", "case": c24["id"]})
                f24_after = next(f for f in b24_after["findings"] if f["id"] == f24["id"])
                self.assertEqual(f24_after["status"], "draft")
                # Re-checking against the unchanged excluded context pin stays checked!
                cases.respond({
                    "action": "saveFinding",
                    "case": c24["id"],
                    "id": f24["id"],
                    "version": f24_after["version"],
                    "title": "Finding with context pin",
                    "status": "checked",
                    "sources": [
                        {"kind": "pin", "id": sup_k, "role": "supports"},
                        {"kind": "pin", "id": ctx_k, "role": "context"},
                    ],
                })
                b24_rechecked = cases.respond({"action": "board", "case": c24["id"]})
                self.assertEqual(next(f for f in b24_rechecked["findings"] if f["id"] == f24["id"])["status"], "checked")

                # --- R16-P2-5: Saving unrelated company returns already-synced excluded state for existing pin ---
                c25 = cases.respond({"action": "create", "name": "R16 P2-5"})
                cases.respond({"action": "save", "case": c25["id"], "kind": "pin", "id": "ein:916250001", "peer": "ein:916250002", "relation": "grant", "outgoing": True, "edge_id": "r16-25"})
                st["p25_excl"] = True
                adapter.neighbors("ein:916250001")
                save_unrelated = cases.respond({"action": "save", "case": c25["id"], "kind": "company", "id": "ein:916250099"})
                pin25_in_save = next(it for it in save_unrelated["entries"] if it["kind"] == "pin")
                self.assertEqual(pin25_in_save["data"]["edge"]["evidence_state"], "excluded")
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r17_all_six_p1_and_six_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 6 P1 and 6 P2 Round 17 findings."""
        import urllib.parse

        from graph.live_adapter import LiveApiInvalidPayload, LiveApiUnavailable
        from sources.live_api import is_valid_evidence_date

        # --- R17-P1-5: Written calendar-day words rejected; valid period vocab accepted ---
        for bad_d in (
            "February 2025 on the thirty-first",
            "February 2025 (day-thirty-one)",
            "February 2025 (on the thirty first)",
            "February 2025, twenty-ninth",
            "March 2025 (last day)",
        ):
            self.assertFalse(is_valid_evidence_date(bad_d), f"Must reject invalid written date: {bad_d!r}")
        for good_d in (
            "2025-03-10",
            "Tax year 2023",
            "2025–2026 LDA filings",
            "2025-05-20 to 2026-07-15 (2026 cycle)",
            "Schedule I (2024)",
            "Form 990 (2024)",
            "119th Congress (2025-2026)",
            "As of 2025-03-10",
            "March 2025 - 2026",
            "Q1 2025 (Jan-Mar 2025)",
        ):
            self.assertTrue(is_valid_evidence_date(good_d), f"Must accept valid period: {good_d!r}")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_removed": False,
            "p2_mode": "initial",
            "p3_mode": "initial",
            "p6_bad_entity": False,
            "p21_nbr_fail": False,
            "p22_full": False,
            "p23_mode": "100_ver",
            "p24_excl_ctx": False,
            "p25_step": "initial",
            "p26a_amt": 100,
            "p26b_mode": "initial",
        }

        class _R17Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    # R17-P1-6: Entity returns wrong identity while neighborhood has valid center & exclusion
                    if eid == "bill:119-hr-9876" and st["p6_bad_entity"]:
                        self._send({"data": {"entity_id": "bill:119-hr-0000", "kind": "bill", "label": "Wrong Bill"}})
                        return
                    # R17-P2-1: Entity has edges=[] when neighborhood fails 503
                    if eid == "bill:119-hr-9871" and st["p21_nbr_fail"]:
                        self._send({"data": {"entity_id": eid, "kind": "bill", "label": eid, "edges": []}})
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R17-P1-1: Explore depth-2 from A where B returns complete response missing B->C
                    if eid == "ein:917100001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A1"}, "nodes": [{"id": eid, "kind": "ein", "label": "A1"}, {"id": "ein:917100002", "kind": "ein", "label": "B1"}], "edges": [_e("r17-1-ab", eid, "ein:917100002")]}})
                        return
                    if eid == "ein:917100002":
                        ed1b = [_e("r17-1-ab", "ein:917100001", eid)]
                        if not st["p1_removed"]:
                            ed1b.append(_e("r17-1-bc", eid, "ein:917100003"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B1"}, "edges": ed1b, "stats": {"truncated": False}}})
                        return
                    if eid == "ein:917100003":
                        ed1c = [] if st["p1_removed"] else [_e("r17-1-bc", "ein:917100002", eid)]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C1"}, "edges": ed1c, "stats": {"truncated": False}}})
                        return

                    # R17-P1-2: B returns candidate downgrade, next expansion D returns invalid_payload
                    if eid == "ein:917200001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A2"},
                                "nodes": [
                                    {"id": eid, "kind": "ein", "label": "A2"},
                                    {"id": "ein:917200002", "kind": "ein", "label": "B2"},
                                    {"id": "ein:917200004", "kind": "ein", "label": "D2"},
                                ],
                                "edges": [
                                    _e("r17-2-ab", eid, "ein:917200002"),
                                    _e("r17-2-ad", eid, "ein:917200004"),
                                ],
                            }
                        })
                        return
                    if eid in ("ein:917200002", "ein:917200003"):
                        ed2 = [_e("r17-2-bc", "ein:917200002", "ein:917200003", state="candidate" if st["p2_mode"] == "degraded" else "verified")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed2}})
                        return
                    if eid == "ein:917200004":
                        self._send({"data": {"edges": []}})  # missing center -> invalid_payload!
                        return

                    # R17-P1-3: ID-less lobbying edge removed via Ask -> returns again -> Ask honors generated-ID conflict!
                    if eid in ("bill:119-hr-9873", "lobbying:1:73"):
                        if st["p3_mode"] == "empty" and eid == "bill:119-hr-9873":
                            ed3 = []
                        else:
                            ed3 = [_e(None, "lobbying:1:73", "bill:119-hr-9873", type="LOBBIED_ON", connection_what="ID-less lobby R17-3", source_url="https://lda.senate.gov/r17-3")]
                        self._send({"data": {"center": {"id": eid, "kind": eid.split(":")[0], "label": eid}, "edges": ed3, "stats": {"truncated": False}}})
                        return

                    # R17-P1-4: Two ID-less copies differing only by trailing whitespace on claim (verified vs candidate)
                    if eid == "bill:119-hr-9874":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "bill", "label": eid},
                                "edges": [
                                    _e(None, "lobbying:1:74", eid, type="LOBBIED_ON", state="verified", connection_what="Trimmed Claim", source_url="https://lda.senate.gov/r17-4"),
                                    _e(None, "lobbying:1:74", eid, type="LOBBIED_ON", state="candidate", connection_what="Trimmed Claim ", source_url="https://lda.senate.gov/r17-4"),
                                ],
                            }
                        })
                        return

                    # R17-P1-6: Entity invalid while neighborhood validly excludes lobbying connection
                    if eid in ("bill:119-hr-9876", "lobbying:1:76"):
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": eid.split(":")[0], "label": eid},
                                "edges": [_e("r17-6-lob", "lobbying:1:76", "bill:119-hr-9876", type="LOBBIED_ON", state="excluded" if st["p6_bad_entity"] else "verified", source_url="https://lda.senate.gov/r17-6")],
                            }
                        })
                        return

                    # R17-P2-1: Neighborhood fails 503 while entity has edges=[]
                    if eid in ("bill:119-hr-9871", "lobbying:1:71"):
                        if eid == "bill:119-hr-9871" and st["p21_nbr_fail"]:
                            self._send({"error": "upstream 503"}, 503)
                            return
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": eid.split(":")[0], "label": eid},
                                "edges": [_e("r17-21-lob", "lobbying:1:71", "bill:119-hr-9871", type="LOBBIED_ON", source_url="https://lda.senate.gov/r17-21")],
                                "stats": {"truncated": False},
                            }
                        })
                        return

                    # R17-P2-2: 150 edges without stats.truncated -> must be treated as truncated (NO false removal!)
                    if eid == "ein:917220001":
                        if st["p22_full"]:
                            ed22 = [_e(f"r17-22-pad-{i}", eid, f"ein:917229{i:03d}") for i in range(150)]
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Full150"}, "edges": ed22}})  # NO stats!
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Full150"}, "edges": [_e("r17-22-keep", eid, "ein:917220002")]}})
                        return
                    if eid == "ein:917220002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Keep2"}, "edges": [_e("r17-22-keep", "ein:917220001", eid)]}})
                        return

                    # R17-P2-3: Verified $100 -> candidate $200 (updates financial details!) -> back to verified $200 (cache returns to verified!)
                    if eid in ("ein:917230001", "ein:917230002"):
                        if st["p23_mode"] == "100_ver":
                            e23 = [_e("r17-23", "ein:917230001", "ein:917230002", state="verified", attributes={"total_usd": 100})]
                        elif st["p23_mode"] == "200_cand":
                            e23 = [_e("r17-23", "ein:917230001", "ein:917230002", state="candidate", attributes={"total_usd": 200})]
                        else:
                            e23 = [_e("r17-23", "ein:917230001", "ein:917230002", state="verified", attributes={"total_usd": 200})]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": e23}})
                        return

                    # R17-P2-4: Two transactions between same pair; context excluded -> re-checked -> refreshing support keeps finding checked!
                    if eid in ("ein:917240001", "ein:917240002"):
                        ed24 = [
                            _e("r17-24-sup", "ein:917240001", "ein:917240002"),
                            _e("r17-24-ctx", "ein:917240001", "ein:917240002", state="excluded" if st["p24_excl_ctx"] else "verified"),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed24}})
                        return

                    # R17-P2-5: Path with excluded step 0 + C=503 -> re-checked -> repeated failed refresh stays checked & no duplicate history!
                    if eid in ("ein:917250001", "ein:917250002"):
                        ed25 = [_e("r17-25-ab", "ein:917250001", "ein:917250002", state="excluded" if st["p25_step"] == "degraded" else "verified")]
                        if eid == "ein:917250001":
                            ed25.append(_e("r17-25-sup", "ein:917250001", "ein:917250009"))
                        if eid == "ein:917250002":
                            ed25.append(_e("r17-25-bc", "ein:917250002", "ein:917250003"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed25}})
                        return
                    if eid == "ein:917250009":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r17-25-sup", "ein:917250001", eid)]}})
                        return
                    if eid == "ein:917250003":
                        if st["p25_step"] == "degraded":
                            self._send({"error": "503"}, 503)
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r17-25-bc", "ein:917250002", eid)]}})
                        return

                    # R17-P2-6 (a): Sibling $100->$200 updated while refreshing sibling A -> explicit refresh of B clears needs_review!
                    if eid in ("ein:917260001", "ein:917260002"):
                        ed26a = [
                            _e("r17-26a-1", "ein:917260001", "ein:917260002"),
                            _e("r17-26a-2", "ein:917260001", "ein:917260002", attributes={"total_usd": st["p26a_amt"]}),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed26a}})
                        return

                    # R17-P2-6 (b): Excluded path step recovers -> partial refresh + full refresh clears stale exclusion warning!
                    if eid in ("ein:917261001", "ein:917261002"):
                        ed26b = [_e("r17-26b-ab", "ein:917261001", "ein:917261002", state="excluded" if st["p26b_mode"] == "excl_503" else "verified")]
                        if eid == "ein:917261002":
                            ed26b.append(_e("r17-26b-bc", "ein:917261002", "ein:917261003"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed26b}})
                        return
                    if eid == "ein:917261003":
                        if st["p26b_mode"] in ("excl_503", "recovered_503"):
                            self._send({"error": "503"}, 503)
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": [_e("r17-26b-bc", "ein:917261002", eid)]}})
                        return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R17Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R17-P1-1: Depth-2 expansion where B omits B->C invalidates saved B->C pin ---
                c1 = cases.respond({"action": "create", "name": "R17 P1-1"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:917100002", "peer": "ein:917100003", "relation": "grant", "outgoing": True, "edge_id": "r17-1-bc"})
                p1_key = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                st["p1_removed"] = True
                adapter.neighbors("ein:917100001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Removed in depth-2", "status": "checked", "sources": [{"kind": "pin", "id": p1_key, "role": "supports"}]})

                # --- R17-P1-2: Later invalid expansion preserves B's earlier candidate downgrade ---
                c2 = cases.respond({"action": "create", "name": "R17 P1-2"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:917200002", "peer": "ein:917200003", "relation": "grant", "outgoing": True, "edge_id": "r17-2-bc"})
                p2_key = cases.respond({"action": "open", "case": c2["id"]})["entries"][0]["key"]
                st["p2_mode"] = "degraded"
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.neighbors("ein:917200001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Downgraded before invalid", "status": "checked", "sources": [{"kind": "pin", "id": p2_key, "role": "supports"}]})

                # --- R17-P1-3: Ask honors generated-ID removal conflict when ID-less edge reappears ---
                c3 = cases.respond({"action": "create", "name": "R17 P1-3"})
                cases.respond({"action": "save", "case": c3["id"], "kind": "pin", "id": "lobbying:1:73", "peer": "bill:119-hr-9873", "relation": "mention", "outgoing": True})
                st["p3_mode"] = "empty"
                run_bill_to_lobbying_investigation("bill:119-hr-9873", allow_live=True, allow_demo=False, api_client=client)
                st["p3_mode"] = "returned"
                inv3 = run_bill_to_lobbying_investigation("bill:119-hr-9873", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv3["verified_edges"], [])
                self.assertEqual(len(inv3["uncertain_edges"]), 1)
                self.assertTrue(str(inv3["uncertain_edges"][0].get("edge_id") or "").startswith("edge:"))

                # --- R17-P1-4: ID-less copies differing only by trailing claim space reconcile as conflict in Ask ---
                inv4 = run_bill_to_lobbying_investigation("bill:119-hr-9874", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv4["verified_edges"], [])
                self.assertEqual(len(inv4["uncertain_edges"]), 1)

                # --- R17-P1-6: Invalid entity response still persists valid neighborhood exclusion ---
                c6 = cases.respond({"action": "create", "name": "R17 P1-6"})
                cases.respond({"action": "save", "case": c6["id"], "kind": "pin", "id": "lobbying:1:76", "peer": "bill:119-hr-9876", "relation": "mention", "outgoing": True, "edge_id": "r17-6-lob"})
                p6_key = cases.respond({"action": "open", "case": c6["id"]})["entries"][0]["key"]
                st["p6_bad_entity"] = True
                inv6 = run_bill_to_lobbying_investigation("bill:119-hr-9876", allow_live=True, allow_demo=False, api_client=client)
                self.assertEqual(inv6["status"], "invalid_payload")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c6["id"], "title": "Excluded despite bad entity", "status": "checked", "sources": [{"kind": "pin", "id": p6_key, "role": "supports"}]})

                # --- R17-P2-1: Failed neighborhood + entity edges=[] MUST NOT invalidate valid pin ---
                c21 = cases.respond({"action": "create", "name": "R17 P2-1"})
                cases.respond({"action": "save", "case": c21["id"], "kind": "pin", "id": "lobbying:1:71", "peer": "bill:119-hr-9871", "relation": "mention", "outgoing": True, "edge_id": "r17-21-lob"})
                p21_key = cases.respond({"action": "open", "case": c21["id"]})["entries"][0]["key"]
                st["p21_nbr_fail"] = True
                run_bill_to_lobbying_investigation("bill:119-hr-9871", allow_live=True, allow_demo=False, api_client=client)
                f21 = cases.respond({"action": "saveFinding", "case": c21["id"], "title": "Still valid after 503", "status": "checked", "sources": [{"kind": "pin", "id": p21_key, "role": "supports"}]})
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c21["id"]})["findings"] if f["id"] == f21["id"])["status"], "checked")

                # --- R17-P2-2: 150-edge response omitting stats.truncated treated as truncated (NO false removal!) ---
                c22 = cases.respond({"action": "create", "name": "R17 P2-2"})
                cases.respond({"action": "save", "case": c22["id"], "kind": "pin", "id": "ein:917220001", "peer": "ein:917220002", "relation": "grant", "outgoing": True, "edge_id": "r17-22-keep"})
                p22_key = cases.respond({"action": "open", "case": c22["id"]})["entries"][0]["key"]
                st["p22_full"] = True
                nb22 = adapter.neighbors("ein:917220001")
                self.assertTrue(nb22["truncated"])
                f22 = cases.respond({"action": "saveFinding", "case": c22["id"], "title": "Preserved on full 150", "status": "checked", "sources": [{"kind": "pin", "id": p22_key, "role": "supports"}]})
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c22["id"]})["findings"] if f["id"] == f22["id"])["status"], "checked")

                # --- R17-P2-3: Candidate downgrade updates financial details ($100->$200) AND returns to verified cleanly ---
                adapter.neighbors("ein:917230001")
                st["p23_mode"] = "200_cand"
                client.get_graph_neighborhood("ein:917230001", depth=1)
                cached_cand = adapter.get_cached_direct_edge("ein:917230001", "ein:917230002", "grant", edge_id="r17-23")
                self.assertIsNotNone(cached_cand)
                self.assertEqual(cached_cand["evidence_state"], "possible")
                self.assertEqual(cached_cand["attributes"]["total_usd"], 200)
                self.assertIn("$200", cached_cand["proof"])
                st["p23_mode"] = "200_ver"
                client.get_graph_neighborhood("ein:917230001", depth=1)
                cached_ver = adapter.get_cached_direct_edge("ein:917230001", "ein:917230002", "grant", edge_id="r17-23")
                self.assertEqual(cached_ver["evidence_state"], "verified")

                # --- R17-P2-4: Unchanged excluded context sibling does NOT repeatedly invalidate checked finding ---
                c24 = cases.respond({"action": "create", "name": "R17 P2-4"})
                cases.respond({"action": "save", "case": c24["id"], "kind": "pin", "id": "ein:917240001", "peer": "ein:917240002", "relation": "grant", "outgoing": True, "edge_id": "r17-24-sup"})
                cases.respond({"action": "save", "case": c24["id"], "kind": "pin", "id": "ein:917240001", "peer": "ein:917240002", "relation": "grant", "outgoing": True, "edge_id": "r17-24-ctx"})
                e24 = cases.respond({"action": "open", "case": c24["id"]})["entries"]
                sup24_k = next(it["key"] for it in e24 if it["data"]["edge"]["edge_id"] == "r17-24-sup")
                ctx24_k = next(it["key"] for it in e24 if it["data"]["edge"]["edge_id"] == "r17-24-ctx")
                f24 = cases.respond({"action": "saveFinding", "case": c24["id"], "title": "Sibling ctx", "status": "checked", "sources": [{"kind": "pin", "id": sup24_k, "role": "supports"}, {"kind": "pin", "id": ctx24_k, "role": "context"}]})
                st["p24_excl_ctx"] = True
                adapter.neighbors("ein:917240001")
                f24_draft = next(f for f in cases.respond({"action": "board", "case": c24["id"]})["findings"] if f["id"] == f24["id"])
                self.assertEqual(f24_draft["status"], "draft")
                # Re-check finding against the excluded context pin, then refresh supporting pin -> MUST stay checked!
                cases.respond({"action": "saveFinding", "case": c24["id"], "id": f24["id"], "version": f24_draft["version"], "title": "Sibling ctx", "status": "checked", "sources": [{"kind": "pin", "id": sup24_k, "role": "supports"}, {"kind": "pin", "id": ctx24_k, "role": "context"}]})
                cases.respond({"action": "save", "case": c24["id"], "kind": "pin", "id": "ein:917240001", "peer": "ein:917240002", "relation": "grant", "outgoing": True, "edge_id": "r17-24-sup"})
                f24_stable = next(f for f in cases.respond({"action": "board", "case": c24["id"]})["findings"] if f["id"] == f24["id"])
                self.assertEqual(f24_stable["status"], "checked")

                # --- R17-P2-5: Repeated failed path refresh does NOT duplicate history or bounce checked finding ---
                c25 = cases.respond({"action": "create", "name": "R17 P2-5"})
                cases.respond({"action": "save", "case": c25["id"], "kind": "pin", "id": "ein:917250001", "peer": "ein:917250009", "relation": "grant", "outgoing": True, "edge_id": "r17-25-sup"})
                sup25_k = cases.respond({"action": "open", "case": c25["id"]})["entries"][0]["key"]
                p25_steps = [
                    {"from": "ein:917250001", "to": "ein:917250002", "relation": "grant", "outgoing": True, "edge_id": "r17-25-ab"},
                    {"from": "ein:917250002", "to": "ein:917250003", "relation": "grant", "outgoing": True, "edge_id": "r17-25-bc"},
                ]
                o25_s = cases.respond({"action": "save", "case": c25["id"], "kind": "path", "steps": p25_steps})
                p25_k = next(it["key"] for it in o25_s["entries"] if it["kind"] == "path")
                f25 = cases.respond({"action": "saveFinding", "case": c25["id"], "title": "Path ctx", "status": "checked", "sources": [{"kind": "pin", "id": sup25_k, "role": "supports"}, {"kind": "pin", "id": p25_k, "role": "context"}]})
                st["p25_step"] = "degraded"
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c25["id"], "kind": "path", "steps": p25_steps})
                f25_d = next(f for f in cases.respond({"action": "board", "case": c25["id"]})["findings"] if f["id"] == f25["id"])
                self.assertEqual(f25_d["status"], "draft")
                hist_len_1 = len(cases.respond({"action": "entry", "case": c25["id"], "entry": p25_k})["previous_steps"])
                cases.respond({"action": "saveFinding", "case": c25["id"], "id": f25["id"], "version": f25_d["version"], "title": "Path ctx", "status": "checked", "sources": [{"kind": "pin", "id": sup25_k, "role": "supports"}, {"kind": "pin", "id": p25_k, "role": "context"}]})
                # Repeat exact same failed refresh twice -> history length unchanged AND finding STAYS checked!
                for _ in range(2):
                    with self.assertRaises(LiveApiUnavailable):
                        cases.respond({"action": "save", "case": c25["id"], "kind": "path", "steps": p25_steps})
                self.assertEqual(len(cases.respond({"action": "entry", "case": c25["id"], "entry": p25_k})["previous_steps"]), hist_len_1)
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c25["id"]})["findings"] if f["id"] == f25["id"])["status"], "checked")

                # --- R17-P2-6 (a): Explicit refresh of sibling pin clears needs_review & allows supporting finding ---
                c26a = cases.respond({"action": "create", "name": "R17 P2-6a"})
                cases.respond({"action": "save", "case": c26a["id"], "kind": "pin", "id": "ein:917260001", "peer": "ein:917260002", "relation": "grant", "outgoing": True, "edge_id": "r17-26a-1"})
                cases.respond({"action": "save", "case": c26a["id"], "kind": "pin", "id": "ein:917260001", "peer": "ein:917260002", "relation": "grant", "outgoing": True, "edge_id": "r17-26a-2"})
                p26a_2_k = next(it["key"] for it in cases.respond({"action": "open", "case": c26a["id"]})["entries"] if it["data"]["edge"]["edge_id"] == "r17-26a-2")
                st["p26a_amt"] = 200
                # Refreshing sibling 1 flags sibling 2 at $200 with needs_review=True
                cases.respond({"action": "save", "case": c26a["id"], "kind": "pin", "id": "ein:917260001", "peer": "ein:917260002", "relation": "grant", "outgoing": True, "edge_id": "r17-26a-1"})
                self.assertTrue(cases.respond({"action": "entry", "case": c26a["id"], "entry": p26a_2_k}).get("needs_review"))
                # Explicitly refreshing sibling 2 clears needs_review and allows supporting a checked finding!
                cases.respond({"action": "save", "case": c26a["id"], "kind": "pin", "id": "ein:917260001", "peer": "ein:917260002", "relation": "grant", "outgoing": True, "edge_id": "r17-26a-2"})
                ent26a_2 = cases.respond({"action": "entry", "case": c26a["id"], "entry": p26a_2_k})
                self.assertFalse(ent26a_2.get("needs_review"))
                self.assertFalse(bool(ent26a_2.get("review_reason")))
                f26a = cases.respond({"action": "saveFinding", "case": c26a["id"], "title": "Refreshed $200", "status": "checked", "sources": [{"kind": "pin", "id": p26a_2_k, "role": "supports"}]})
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c26a["id"]})["findings"] if f["id"] == f26a["id"])["status"], "checked")

                # --- R17-P2-6 (b): Recovered path clears stale exclusion warning after partial + full refresh ---
                c26b = cases.respond({"action": "create", "name": "R17 P2-6b"})
                p26b_steps = [
                    {"from": "ein:917261001", "to": "ein:917261002", "relation": "grant", "outgoing": True, "edge_id": "r17-26b-ab"},
                    {"from": "ein:917261002", "to": "ein:917261003", "relation": "grant", "outgoing": True, "edge_id": "r17-26b-bc"},
                ]
                cases.respond({"action": "save", "case": c26b["id"], "kind": "path", "steps": p26b_steps})
                st["p26b_mode"] = "excl_503"
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c26b["id"], "kind": "path", "steps": p26b_steps})
                self.assertEqual(cases.respond({"action": "open", "case": c26b["id"]})["entries"][0]["data"]["evidence_state"], "excluded")
                st["p26b_mode"] = "recovered_503"
                with self.assertRaises(LiveApiUnavailable):
                    cases.respond({"action": "save", "case": c26b["id"], "kind": "path", "steps": p26b_steps})
                st["p26b_mode"] = "full_ok"
                cases.respond({"action": "save", "case": c26b["id"], "kind": "path", "steps": p26b_steps})
                o26b = cases.respond({"action": "open", "case": c26b["id"]})["entries"][0]["data"]
                self.assertEqual(o26b["evidence_state"], "verified")
                self.assertFalse(o26b.get("needs_review"))
                self.assertFalse(bool(o26b.get("review_reason")))
                self.assertTrue(len(o26b.get("previous_steps") or []) >= 1)
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r18_all_two_p1_and_five_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 2 P1 and 5 P2 Round 18 findings."""
        import urllib.parse

        from graph.live_adapter import LiveApiInvalidPayload
        from sources.live_api import is_valid_evidence_date

        # --- R18-P2-5: ChatWithCongress retrieval-date format accepted while bad retrieval dates rejected ---
        for good_d in (
            "2026 FEC cycle",
            "2026 cycle (retrieved 2026-03-10)",
            "2026 cycle (retrieved 2026-03-10T16:00:00Z)",
        ):
            self.assertTrue(is_valid_evidence_date(good_d), f"Must accept ChatWithCongress date format: {good_d!r}")
        for bad_d in (
            "2026 cycle (retrieved 2026-02-30)",
            "February 2025 (retrieved day 31)",
            "February 2025 on the thirty-first",
        ):
            self.assertFalse(is_valid_evidence_date(bad_d), f"Must reject bad retrieval/calendar date: {bad_d!r}")

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_mode": "initial",
            "p2_step": "c_only",
            "p21_full": False,
            "p22_amt": 100,
            "p23_removed": False,
            "p24_step": "initial",
        }

        class _R18Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R18-P1-1: Expand A through B (candidate), C (verified), D (invalid) -> conflict MUST persist!
                    if eid == "ein:918100001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A1"},
                                "nodes": [
                                    {"id": eid, "kind": "ein", "label": "A1"},
                                    {"id": "ein:918100002", "kind": "ein", "label": "B1"},
                                    {"id": "ein:918100003", "kind": "ein", "label": "C1"},
                                    {"id": "ein:918100004", "kind": "ein", "label": "D1"},
                                ],
                                "edges": [
                                    _e("r18-1-ab", eid, "ein:918100002"),
                                    _e("r18-1-ac", eid, "ein:918100003"),
                                    _e("r18-1-ad", eid, "ein:918100004"),
                                ],
                            }
                        })
                        return
                    if eid == "ein:918100002":
                        ed1b = [_e("r18-1-bc", eid, "ein:918100003", state="candidate" if st["p1_mode"] == "disagree" else "verified")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B1"}, "edges": ed1b}})
                        return
                    if eid == "ein:918100003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C1"}, "edges": [_e("r18-1-bc", "ein:918100002", eid, state="verified")]}})
                        return
                    if eid == "ein:918100004":
                        self._send({"data": {"edges": []}})  # missing center -> invalid_payload!
                        return

                    # R18-P1-2: B->C initially only on C, then B reports B->C during expansion, then B omits B->C!
                    if eid == "ein:918200001":
                        self._send({
                            "data": {
                                "center": {"id": eid, "kind": "ein", "label": "A2"},
                                "nodes": [{"id": eid, "kind": "ein", "label": "A2"}, {"id": "ein:918200002", "kind": "ein", "label": "B2"}],
                                "edges": [_e("r18-2-ab", eid, "ein:918200002")],
                            }
                        })
                        return
                    if eid == "ein:918200002":
                        ed2b = [_e("r18-2-ab", "ein:918200001", eid)]
                        if st["p2_step"] == "b_sees":
                            ed2b.append(_e("r18-2-bc", eid, "ein:918200003"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B2"}, "edges": ed2b, "stats": {"truncated": False}}})
                        return
                    if eid == "ein:918200003":
                        ed2c = [] if st["p2_step"] == "b_omits" else [_e("r18-2-bc", "ein:918200002", eid)]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C2"}, "edges": ed2c, "stats": {"truncated": False}}})
                        return

                    # R18-P2-1: depth=2 where first response has 150 edges and omits stats.truncated -> truncated=True!
                    if eid == "ein:918210001":
                        if st["p21_full"]:
                            ed21 = [_e(f"r18-21-pad-{i}", eid, f"ein:918219{i:03d}") for i in range(150)]
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "F150"}, "edges": ed21}})
                        else:
                            self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "F150"}, "edges": [_e("r18-21-keep", eid, "ein:918210002")]}})
                        return
                    if eid == "ein:918210002":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Keep21"}, "edges": [_e("r18-21-keep", "ein:918210001", eid)]}})
                        return

                    # R18-P2-2: Sibling changes $100->$200, user re-checks finding with context sibling, refreshing support stays checked!
                    if eid in ("ein:918220001", "ein:918220002"):
                        ed22 = [
                            _e("r18-22-sup", "ein:918220001", "ein:918220002"),
                            _e("r18-22-ctx", "ein:918220001", "ein:918220002", attributes={"total_usd": st["p22_amt"]}),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed22}})
                        return

                    # R18-P2-3: Removed context pin refreshed twice does NOT duplicate history or invalidate re-checked finding!
                    if eid in ("ein:918230001", "ein:918230002"):
                        ed23 = [_e("r18-23-sup", "ein:918230001", "ein:918230002")]
                        if not st["p23_removed"]:
                            ed23.append(_e("r18-23-ctx", "ein:918230001", "ein:918230002"))
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed23, "stats": {"truncated": False}}})
                        return

                    # R18-P2-4: Candidate ID-less lobbying edge with empty conclusion_scope gets IDENTICAL ID in Explore and Ask!
                    if eid in ("bill:119-hr-9884", "lobbying:1:84"):
                        ed24 = [] if (st["p24_step"] == "empty" and eid == "bill:119-hr-9884") else [
                            _e(None, "lobbying:1:84", "bill:119-hr-9884", type="LOBBIED_ON", state="candidate", connection_what="Candidate no-scope R18", conclusion_scope="", source_url="https://lda.senate.gov/r18-24")
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": eid.split(":")[0], "label": eid}, "edges": ed24, "stats": {"truncated": False}}})
                        return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R18Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R18-P1-1: B (candidate) vs C (verified) followed by D (invalid) preserves conflict! ---
                c1 = cases.respond({"action": "create", "name": "R18 P1-1"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "ein:918100002", "peer": "ein:918100003", "relation": "grant", "outgoing": True, "edge_id": "r18-1-bc"})
                p1_k = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                st["p1_mode"] = "disagree"
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.neighbors("ein:918100001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Disputed B vs C", "status": "checked", "sources": [{"kind": "pin", "id": p1_k, "role": "supports"}]})

                # --- R18-P1-2: B confirms B->C during expansion, later omits B->C -> invalidates saved pin! ---
                c2 = cases.respond({"action": "create", "name": "R18 P1-2"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:918200002", "peer": "ein:918200003", "relation": "grant", "outgoing": True, "edge_id": "r18-2-bc"})
                p2_k = cases.respond({"action": "open", "case": c2["id"]})["entries"][0]["key"]
                st["p2_step"] = "b_sees"
                adapter.neighbors("ein:918200001", depth=2)
                st["p2_step"] = "b_omits"
                adapter.neighbors("ein:918200001", depth=2)
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Removed after B confirmed", "status": "checked", "sources": [{"kind": "pin", "id": p2_k, "role": "supports"}]})

                # --- R18-P2-1: depth=2 with 150-edge first response omitting stats.truncated preserves pin! ---
                c21 = cases.respond({"action": "create", "name": "R18 P2-1"})
                cases.respond({"action": "save", "case": c21["id"], "kind": "pin", "id": "ein:918210001", "peer": "ein:918210002", "relation": "grant", "outgoing": True, "edge_id": "r18-21-keep"})
                p21_k = cases.respond({"action": "open", "case": c21["id"]})["entries"][0]["key"]
                st["p21_full"] = True
                nb21 = adapter.neighbors("ein:918210001", depth=2)
                self.assertTrue(nb21["truncated"])
                f21 = cases.respond({"action": "saveFinding", "case": c21["id"], "title": "Preserved depth-2 150", "status": "checked", "sources": [{"kind": "pin", "id": p21_k, "role": "supports"}]})
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c21["id"]})["findings"] if f["id"] == f21["id"])["status"], "checked")

                # --- R18-P2-2: Pending-review sibling ($100->$200) does NOT duplicate history on unchanged refreshes ---
                c22 = cases.respond({"action": "create", "name": "R18 P2-2"})
                cases.respond({"action": "save", "case": c22["id"], "kind": "pin", "id": "ein:918220001", "peer": "ein:918220002", "relation": "grant", "outgoing": True, "edge_id": "r18-22-sup"})
                cases.respond({"action": "save", "case": c22["id"], "kind": "pin", "id": "ein:918220001", "peer": "ein:918220002", "relation": "grant", "outgoing": True, "edge_id": "r18-22-ctx"})
                e22 = cases.respond({"action": "open", "case": c22["id"]})["entries"]
                sup22_k = next(it["key"] for it in e22 if it["data"]["edge"]["edge_id"] == "r18-22-sup")
                ctx22_k = next(it["key"] for it in e22 if it["data"]["edge"]["edge_id"] == "r18-22-ctx")
                st["p22_amt"] = 200
                cases.respond({"action": "save", "case": c22["id"], "kind": "pin", "id": "ein:918220001", "peer": "ein:918220002", "relation": "grant", "outgoing": True, "edge_id": "r18-22-sup"})
                self.assertEqual(len(cases.respond({"action": "entry", "case": c22["id"], "entry": ctx22_k})["previous_receipts"]), 1)
                f22 = cases.respond({"action": "saveFinding", "case": c22["id"], "title": "Pending ctx sibling", "status": "checked", "sources": [{"kind": "pin", "id": sup22_k, "role": "supports"}, {"kind": "pin", "id": ctx22_k, "role": "context"}]})
                for _ in range(2):
                    cases.respond({"action": "save", "case": c22["id"], "kind": "pin", "id": "ein:918220001", "peer": "ein:918220002", "relation": "grant", "outgoing": True, "edge_id": "r18-22-sup"})
                self.assertEqual(len(cases.respond({"action": "entry", "case": c22["id"], "entry": ctx22_k})["previous_receipts"]), 1)
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c22["id"]})["findings"] if f["id"] == f22["id"])["status"], "checked")

                # --- R18-P2-3: Repeated refreshes of removed context pin do NOT duplicate history or bounce finding ---
                c23 = cases.respond({"action": "create", "name": "R18 P2-3"})
                cases.respond({"action": "save", "case": c23["id"], "kind": "pin", "id": "ein:918230001", "peer": "ein:918230002", "relation": "grant", "outgoing": True, "edge_id": "r18-23-sup"})
                cases.respond({"action": "save", "case": c23["id"], "kind": "pin", "id": "ein:918230001", "peer": "ein:918230002", "relation": "grant", "outgoing": True, "edge_id": "r18-23-ctx"})
                e23 = cases.respond({"action": "open", "case": c23["id"]})["entries"]
                sup23_k = next(it["key"] for it in e23 if it["data"]["edge"]["edge_id"] == "r18-23-sup")
                ctx23_k = next(it["key"] for it in e23 if it["data"]["edge"]["edge_id"] == "r18-23-ctx")
                f23 = cases.respond({"action": "saveFinding", "case": c23["id"], "title": "Removed ctx pin", "status": "checked", "sources": [{"kind": "pin", "id": sup23_k, "role": "supports"}, {"kind": "pin", "id": ctx23_k, "role": "context"}]})
                st["p23_removed"] = True
                adapter.neighbors("ein:918230001")
                f23_d = next(f for f in cases.respond({"action": "board", "case": c23["id"]})["findings"] if f["id"] == f23["id"])
                self.assertEqual(f23_d["status"], "draft")
                self.assertEqual(len(cases.respond({"action": "entry", "case": c23["id"], "entry": ctx23_k})["previous_receipts"]), 1)
                cases.respond({"action": "saveFinding", "case": c23["id"], "id": f23["id"], "version": f23_d["version"], "title": "Removed ctx pin", "status": "checked", "sources": [{"kind": "pin", "id": sup23_k, "role": "supports"}, {"kind": "pin", "id": ctx23_k, "role": "context"}]})
                for _ in range(2):
                    cases.respond({"action": "save", "case": c23["id"], "kind": "pin", "id": "ein:918230001", "peer": "ein:918230002", "relation": "grant", "outgoing": True, "edge_id": "r18-23-ctx"})
                self.assertEqual(len(cases.respond({"action": "entry", "case": c23["id"], "entry": ctx23_k})["previous_receipts"]), 1)
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c23["id"]})["findings"] if f["id"] == f23["id"])["status"], "checked")

                # --- R18-P2-4: Candidate ID-less edge with empty conclusion_scope gets IDENTICAL ID across Explore & Ask ---
                nb24 = adapter.neighbors("bill:119-hr-9884")
                explore_id = nb24["edges"][0]["edge_id"]
                inv24_1 = run_bill_to_lobbying_investigation("bill:119-hr-9884", allow_live=True, allow_demo=False, api_client=client)
                ask_id = inv24_1["uncertain_edges"][0]["edge_id"]
                self.assertEqual(ask_id, explore_id)
                st["p24_step"] = "empty"
                adapter.neighbors("bill:119-hr-9884")
                st["p24_step"] = "initial"
                inv24_2 = run_bill_to_lobbying_investigation("bill:119-hr-9884", allow_live=True, allow_demo=False, api_client=client)
                self.assertTrue(inv24_2["uncertain_edges"][0]["needs_review"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r19_all_three_p1_and_four_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 3 P1 and 4 P2 Round 19 findings."""
        import urllib.parse

        from app.server import _build_live_ask_evidence, _parse_ask_bill_reference
        from sources.live_api import is_valid_evidence_date

        # --- R19-P2-1: Incomplete retrieval timestamps rejected while valid ones accepted ---
        for bad_ts in (
            "2026 cycle (retrieved 2026-03-10T16:00:)",
            "2026 cycle (retrieved 2026-03-10T16:00:00+04:00:)",
            "2026 cycle (retrieved 2026-03-10T16:00:00+04:)",
            "2026-03-10T16:00:",
        ):
            self.assertFalse(is_valid_evidence_date(bad_ts), f"Must reject incomplete timestamp: {bad_ts!r}")
        for good_ts in (
            "2026 cycle (retrieved 2026-03-10)",
            "2026 cycle (retrieved 2026-03-10T16:00:00Z)",
            "2026 cycle (retrieved 2026-03-10T16:00:00+05:30)",
        ):
            self.assertTrue(is_valid_evidence_date(good_ts), f"Must accept valid timestamp: {good_ts!r}")

        # --- R19-P2-3: Multi-bill questions ask for clarification instead of silently picking first bill ---
        for multi_q, expected_ids in (
            ("Compare 118-hr-1 and 119-hr-1", ["118-hr-1", "119-hr-1"]),
            ("Compare H.R. 6 and S. 7 in the 119th Congress", ["119-hr-6", "119-s-7"]),
        ):
            bid_res, issue_res = _parse_ask_bill_reference(multi_q)
            self.assertIsNone(bid_res, f"Must not silently select single bill for: {multi_q!r}")
            self.assertIsNotNone(issue_res)
            self.assertEqual(issue_res["mode"], "bill_ambiguous")
            self.assertEqual(issue_res["suggested_ids"], expected_ids)
        # Repeating the exact same bill twice stays unambiguous!
        self.assertEqual(_parse_ask_bill_reference("Compare 119-hr-1968 filings with 119-hr-1968 sponsors")[0], "119-hr-1968")

        # --- R19-P2-4: UI templates disclose shown-vs-total counts and truncation warnings ---
        html_ui = render_app_html({}, {"allow_demo": False, "api_tier": {"mode": "free", "offline": False}}, csrf_token="tok")
        self.assertIn("showing \" + esc(verifiedList.length) + \" of \" + esc(verifiedTotal)", html_ui)
        self.assertIn("Coverage warning: Upstream public-record results were truncated", html_ui)
        explore_js = (REPO_ROOT / "engine" / "reader" / "assets" / "explore.js").read_text(encoding="utf-8")
        self.assertIn("upstream truncated", explore_js)

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "GRANTED_TO",
                "state": "verified",
                "connection_what": f"Grant {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
                "conclusion_scope": "Schedule I only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1_step": "old",
            "p2_mode": "initial",
            "p3_step": "present",
        }

        class _R19Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R19-P1-1: Case A saves e_old -> ID-less pair exclusion -> Case B saves replacement e_new -> Case A e_old stays excluded!
                    if eid in ("ein:919100001", "ein:919100002"):
                        if st["p1_step"] == "old":
                            ed1 = [_e("r19-old", "ein:919100001", "ein:919100002")]
                        elif st["p1_step"] == "pair_excl":
                            ed1 = [_e(None, "ein:919100001", "ein:919100002", state="excluded")]
                        else:
                            ed1 = [_e("r19-new", "ein:919100001", "ein:919100002", attributes={"total_usd": 500})]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": eid}, "edges": ed1}})
                        return

                    # R19-P1-2: 3-hop path(A, D) where intermediate B returns bc=candidate & intermediate C returns bc=verified!
                    if eid == "ein:919200001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "A"}, "edges": [_e("r19-ab", eid, "ein:919200002"), _e("r19-ac", eid, "ein:919200003")]}})
                        return
                    if eid == "ein:919200002":
                        if st["p2_mode"] == "initial":
                            ed2b = [_e("r19-bc", eid, "ein:919200003")]
                        else:
                            ed2b = [_e("r19-ab", "ein:919200001", eid), _e("r19-bc", eid, "ein:919200003", state="candidate"), _e("r19-bx", eid, "ein:919200005")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "B"}, "edges": ed2b}})
                        return
                    if eid == "ein:919200003":
                        if st["p2_mode"] == "initial":
                            ed2c = [_e("r19-bc", "ein:919200002", eid)]
                        else:
                            ed2c = [_e("r19-ac", "ein:919200001", eid), _e("r19-bc", "ein:919200002", eid, state="verified")]
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "C"}, "edges": ed2c}})
                        return
                    if eid == "ein:919200004":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "D"}, "edges": [_e("r19-xd", "ein:919200005", eid)]}})
                        return

                    # R19-P1-3: Ask-only 3 requests (present -> empty -> returns) invalidates returning explicit & generated IDs!
                    if eid == "bill:119-hr-9893":
                        ed3 = [] if st["p3_step"] == "empty" else [
                            _e("r19-ask-exp", "lobbying:1:93", eid, type="LOBBIED_ON", source_url="https://lda.senate.gov/r19-exp"),
                            _e(None, "lobbying:1:93", eid, type="LOBBIED_ON", connection_what="ID-less Ask R19", source_url="https://lda.senate.gov/r19-gen"),
                        ]
                        self._send({"data": {"center": {"id": eid, "kind": "bill", "label": eid}, "edges": ed3, "stats": {"truncated": False}}})
                        return

                    # R19-P2-2: Self-loop bill -> bill rejected in Ask!
                    if eid == "bill:119-hr-9892":
                        self._send({"data": {"center": {"id": eid, "kind": "bill", "label": eid}, "edges": [_e("r19-self", eid, eid, type="LOBBIED_ON", source_url="https://lda.senate.gov/self")]}})
                        return

                    # R19-P2-4: 15 verified edges -> Ask returns verified_total=15, verified_shown=12!
                    if eid == "bill:119-hr-9894":
                        ed94 = [_e(f"r19-many-{i}", f"lobbying:1:{i}", eid, type="LOBBIED_ON", source_url="https://lda.senate.gov/many") for i in range(15)]
                        self._send({"data": {"center": {"id": eid, "kind": "bill", "label": eid}, "edges": ed94, "stats": {"truncated": True}}})
                        return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R19Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R19-P1-1: Replacement transaction in Case B MUST NOT restore obsolete pin in Case A! ---
                ca = cases.respond({"action": "create", "name": "R19 Case A"})
                cb = cases.respond({"action": "create", "name": "R19 Case B"})
                cases.respond({"action": "save", "case": ca["id"], "kind": "pin", "id": "ein:919100001", "peer": "ein:919100002", "relation": "grant", "outgoing": True, "edge_id": "r19-old"})
                ka = cases.respond({"action": "open", "case": ca["id"]})["entries"][0]["key"]
                fa = cases.respond({"action": "saveFinding", "case": ca["id"], "title": "Old grant", "status": "checked", "sources": [{"kind": "pin", "id": ka, "role": "supports"}]})
                st["p1_step"] = "pair_excl"
                adapter.neighbors("ein:919100001")
                st["p1_step"] = "replacement"
                cases.respond({"action": "save", "case": cb["id"], "kind": "pin", "id": "ein:919100001", "peer": "ein:919100002", "relation": "grant", "outgoing": True, "edge_id": "r19-new"})
                oa = cases.respond({"action": "open", "case": ca["id"]})["entries"][0]["data"]
                self.assertEqual(oa["edge"]["evidence_state"], "excluded")
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": ca["id"]})["findings"] if f["id"] == fa["id"])["status"], "draft")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": ca["id"], "title": "Obsolete after replacement", "status": "checked", "sources": [{"kind": "pin", "id": ka, "role": "supports"}]})

                # --- R19-P1-2: 3-hop path search reconciles intermediate responses against each other! ---
                c2 = cases.respond({"action": "create", "name": "R19 P1-2"})
                cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "ein:919200002", "peer": "ein:919200003", "relation": "grant", "outgoing": True, "edge_id": "r19-bc"})
                k2 = cases.respond({"action": "open", "case": c2["id"]})["entries"][0]["key"]
                f2 = cases.respond({"action": "saveFinding", "case": c2["id"], "title": "B->C grant", "status": "checked", "sources": [{"kind": "pin", "id": k2, "role": "supports"}]})
                st["p2_mode"] = "disagree"
                adapter.path("ein:919200001", "ein:919200004")
                self.assertIsNotNone(adapter._get_conflict_info("ein:919200002", "ein:919200003", "grant", "r19-bc"))
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c2["id"]})["findings"] if f["id"] == f2["id"])["status"], "draft")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c2["id"], "title": "Disputed in 3-hop path", "status": "checked", "sources": [{"kind": "pin", "id": k2, "role": "supports"}]})

                # --- R19-P1-3: Ask-only removal invalidates returning explicit AND generated transactions! ---
                ask1 = _build_live_ask_evidence("119-hr-9893", client)
                self.assertEqual(ask1["counts"]["verified_edges"], 2)
                st["p3_step"] = "empty"
                ask2 = _build_live_ask_evidence("119-hr-9893", client)
                self.assertEqual(ask2["counts"]["verified_edges"], 0)
                st["p3_step"] = "present"
                ask3 = _build_live_ask_evidence("119-hr-9893", client)
                self.assertEqual(ask3["counts"]["verified_edges"], 0)
                self.assertEqual(ask3["counts"]["uncertain_edges"], 2)

                # --- R19-P2-2: Self-loop bill -> bill rejected in Ask! ---
                ask_self = _build_live_ask_evidence("119-hr-9892", client)
                self.assertEqual(ask_self["verified_edges"], [])
                self.assertEqual(ask_self["counts"]["verified_edges"], 0)

                # --- R19-P2-4: Ask discloses verified_total=15, verified_shown=12, truncated=True! ---
                ask_many = _build_live_ask_evidence("119-hr-9894", client)
                self.assertEqual(ask_many["verified_total"], 15)
                self.assertEqual(ask_many["verified_shown"], 12)
                self.assertEqual(len(ask_many["verified_edges"]), 12)
                self.assertTrue(ask_many["truncated"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r20_all_three_p1_and_two_p2_invariants(self) -> None:
        """Exhaustive regression suite covering all 3 P1 and 2 P2 Round 20 findings."""
        import urllib.parse

        from app.server import _build_live_ask_evidence, _parse_ask_bill_reference
        from graph.live_adapter import LiveEdgeNotConfirmedError

        # --- R20-P2-1: Compact Senate bill references (S7) recognized in multi-bill & single-bill questions ---
        for multi_q in (
            "Compare H.R. 6 and S7 in the 119th Congress",
            "Compare 119-hr-6 and S7",
            "Compare H.R. 6 and S.7 in the 119th Congress",
        ):
            bid_m, iss_m = _parse_ask_bill_reference(multi_q)
            self.assertIsNone(bid_m, f"Must ask clarification for: {multi_q!r}")
            self.assertIsNotNone(iss_m)
            self.assertEqual(iss_m["mode"], "bill_ambiguous")
        self.assertEqual(_parse_ask_bill_reference("Who lobbied on S7 in the 119th Congress?")[0], "119-s-7")

        # --- R20-P1-1: Canonical bill ID normalization preserves case-sensitive IDs ---
        self.assertEqual(canonicalize_entity_id("bill:119-HR-9893"), "bill:119-hr-9893")
        self.assertEqual(canonicalize_entity_id("BILL:119-HR-9893"), "bill:119-hr-9893")
        self.assertEqual(canonicalize_entity_id("member:C001053"), "member:C001053")

        # --- R20-P2-2: Explore UI displays actual max_hops_checked and truncation ---
        explore_js = (REPO_ROOT / "engine" / "reader" / "assets" / "explore.js").read_text(encoding="utf-8")
        self.assertIn("result.max_hops_checked", explore_js)
        self.assertIn("Upstream search results were truncated", explore_js)

        def _e(eid: str | None, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "source": src,
                "target": dst,
                "type": "LOBBIED_ON",
                "state": "verified",
                "connection_what": f"Lobbying {eid or 'noid'}",
                "connection_when": "2025-03-10",
                "source_url": "https://lda.senate.gov/filings/r20",
                "conclusion_scope": "LDA filing only.",
                "attributes": {"total_usd": 100},
            }
            if eid is not None:
                base["edge_id"] = eid
            base.update(kw)
            return base

        st: dict[str, Any] = {
            "p1a_excl": False,
            "p1b_step": "present",
            "p3_reversed": False,
        }

        class _R20Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]

                    # R20-P1-1 (a): Verified bill:119-hr-9901 excluded via uppercase bill:119-HR-9901 pair exclusion!
                    if eid in ("bill:119-hr-9901", "lobbying:1:901"):
                        ed1a = (
                            [_e(None, "lobbying:1:901", "bill:119-HR-9901", state="excluded")]
                            if st["p1a_excl"]
                            else [_e("r20-1a", "lobbying:1:901", "bill:119-hr-9901")]
                        )
                        self._send({"data": {"center": {"id": eid, "kind": eid.split(":")[0], "label": eid}, "edges": ed1a}})
                        return

                    # R20-P1-1 (b): Ask with uppercase bill:119-HR-9902 -> empty -> returns -> both explicit & generated invalidated!
                    if eid == "bill:119-hr-9902":
                        ed1b = [] if st["p1b_step"] == "empty" else [
                            _e("r20-1b-exp", "lobbying:1:902", "bill:119-HR-9902"),
                            _e(None, "lobbying:1:902", "bill:119-HR-9902", connection_what="ID-less uppercase HR"),
                        ]
                        self._send({"data": {"center": {"id": "bill:119-HR-9902", "kind": "bill", "label": "119-HR-9902"}, "edges": ed1b, "stats": {"truncated": False}}})
                        return

                    # R20-P1-2: Self-loop bill:119-hr-9903 -> bill:119-HR-9903 rejected across Explore, pin save, and Ask!
                    if eid == "bill:119-hr-9903":
                        self._send({"data": {"center": {"id": eid, "kind": "bill", "label": eid}, "edges": [_e("r20-self", "bill:119-hr-9903", "bill:119-HR-9903")]}})
                        return

                    # R20-P1-3: Ask observes lobby->bill, then truncated response reverses to bill->lobby -> locked!
                    if eid == "bill:119-hr-9904":
                        if st["p3_reversed"]:
                            ed3 = [_e("r20-rev", "bill:119-hr-9904", "lobbying:1:904")]
                            self._send({"data": {"center": {"id": eid, "kind": "bill", "label": eid}, "edges": ed3, "stats": {"truncated": True}}})
                        else:
                            ed3 = [_e("r20-rev", "lobbying:1:904", "bill:119-hr-9904")]
                            self._send({"data": {"center": {"id": eid, "kind": "bill", "label": eid}, "edges": ed3, "stats": {"truncated": False}}})
                        return

                    # R20-P2-2: Truncated free-tier path search reports max_hops_checked=2 and truncated=True!
                    if eid == "ein:920200001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "T1"}, "edges": [_e("r20-t1", eid, "ein:920200002", type="GRANTED_TO")], "stats": {"truncated": True}}})
                        return
                    if eid == "ein:920200009":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "T9"}, "edges": [], "stats": {"truncated": False}}})
                        return

                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R20Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R20-P1-1 (a): Uppercase bill:119-HR-9901 pair exclusion invalidates bill:119-hr-9901 pin ---
                c1 = cases.respond({"action": "create", "name": "R20 P1-1a"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "lobbying:1:901", "peer": "bill:119-hr-9901", "relation": "mention", "outgoing": True, "edge_id": "r20-1a"})
                k1 = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                st["p1a_excl"] = True
                adapter.neighbors("bill:119-hr-9901")
                with self.assertRaises(ValueError):
                    cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Uppercase excluded", "status": "checked", "sources": [{"kind": "pin", "id": k1, "role": "supports"}]})

                # --- R20-P1-1 (b): Uppercase HR in Ask -> empty -> returns -> both explicit & generated invalidated ---
                a1 = _build_live_ask_evidence("119-hr-9902", client)
                self.assertEqual(a1["counts"]["verified_edges"], 2)
                st["p1b_step"] = "empty"
                _build_live_ask_evidence("119-hr-9902", client)
                st["p1b_step"] = "present"
                a3 = _build_live_ask_evidence("119-hr-9902", client)
                self.assertEqual(a3["counts"]["verified_edges"], 0)
                self.assertEqual(a3["counts"]["uncertain_edges"], 2)

                # --- R20-P1-2: Self-loop bill:119-hr-9903 -> bill:119-HR-9903 rejected in Explore, CaseFiles, and Ask ---
                nb_self = adapter.neighbors("bill:119-hr-9903")
                self.assertEqual(nb_self["edges"], [])
                c2 = cases.respond({"action": "create", "name": "R20 P1-2"})
                with self.assertRaises((ValueError, LiveEdgeNotConfirmedError)):
                    cases.respond({"action": "save", "case": c2["id"], "kind": "pin", "id": "bill:119-hr-9903", "peer": "bill:119-HR-9903", "relation": "mention", "outgoing": True, "edge_id": "r20-self"})
                ask_self2 = _build_live_ask_evidence("119-hr-9903", client)
                self.assertEqual(ask_self2["verified_edges"], [])

                # --- R20-P1-3: Ask-only reversed transaction during truncated refresh locks conflict! ---
                ask_r1 = _build_live_ask_evidence("119-hr-9904", client)
                self.assertEqual(ask_r1["counts"]["verified_edges"], 1)
                st["p3_reversed"] = True
                ask_r2 = _build_live_ask_evidence("119-hr-9904", client)
                self.assertEqual(ask_r2["counts"]["verified_edges"], 0)
                self.assertIsNotNone(adapter._get_conflict_info("lobbying:1:904", "bill:119-hr-9904", "mention", "r20-rev"))

                # --- R20-P2-2: Free-tier truncated path search reports max_hops_checked=2 and truncated=True ---
                free_client = LiveCongressApiClient(base_url=base_url, allow_loopback=True, api_key="", data_dir=Path(tmp) / "free")
                (Path(tmp) / "free").mkdir(exist_ok=True)
                free_adapter = LiveExplorerAdapter(free_client, Path(tmp) / "free")
                p_trunc = free_adapter.path("ein:920200001", "ein:920200009")
                self.assertEqual(p_trunc["steps"], [])
                self.assertEqual(p_trunc["max_hops_checked"], 2)
                self.assertTrue(p_trunc["truncated"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_codex_r21_exact_native_id_validation_and_actual_path_depth(self) -> None:
        """Regression tests for R21-P1-1 (exact case-sensitive native ID validation) and R21-P2-1 (actual path hops checked)."""
        import urllib.parse

        from graph.live_adapter import LiveApiInvalidPayload

        def _e(eid: str, src: str, dst: str, **kw: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "edge_id": eid,
                "source": src,
                "target": dst,
                "type": "SPONSORED",
                "state": "verified",
                "connection_what": f"Sponsored {dst}",
                "connection_when": "2025-03-10",
                "source_url": "https://www.congress.gov/bill/119th-congress/house-bill/1968",
                "conclusion_scope": "GPO BILLSTATUS record only.",
            }
            base.update(kw)
            return base

        st: dict[str, Any] = {"wrong_member_case": False}

        class _R21Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, payload: Any, code: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path.startswith("/api/v1/entities/"):
                    eid = urllib.parse.unquote(parsed.path.split("/api/v1/entities/", 1)[1])
                    if eid == "member:C001053" and st["wrong_member_case"]:
                        self._send({"data": {"entity_id": "member:c001053", "kind": "member", "label": "Wrong case"}})
                        return
                    self._send({"data": {"entity_id": eid, "kind": eid.split(":")[0], "label": eid}})
                    return
                if parsed.path == "/api/v1/graph/neighborhood":
                    eid = (qs.get("id") or [""])[0]
                    # R21-P1-1: member:C001053 valid sponsorship, then wrong-case member:c001053 empty response!
                    if eid == "member:C001053":
                        if st["wrong_member_case"]:
                            self._send({"data": {"center": {"id": "member:c001053", "kind": "member", "label": "Wrong"}, "edges": [], "stats": {"truncated": False}}})
                        else:
                            self._send({"data": {"center": {"id": "member:C001053", "kind": "member", "label": "Rep. Cole"}, "edges": [_e("r21-spon", "member:C001053", "bill:119-hr-1968")], "stats": {"truncated": False}}})
                        return
                    if eid == "bill:119-hr-1968":
                        self._send({"data": {"center": {"id": "bill:119-hr-1968", "kind": "bill", "label": "119-HR-1968"}, "edges": [_e("r21-spon", "member:C001053", "bill:119-hr-1968")], "stats": {"truncated": False}}})
                        return
                    # R21-P2-1: Truncated 2-hop match with API key -> max_hops_checked MUST be 2 (not 3)!
                    if eid == "ein:921200001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "P1"}, "edges": [_e("r21-ab", eid, "ein:921200002", type="GRANTED_TO")], "stats": {"truncated": True}}})
                        return
                    if eid == "ein:921200003":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "P3"}, "edges": [_e("r21-bc", "ein:921200002", eid, type="GRANTED_TO")], "stats": {"truncated": False}}})
                        return
                    # R22-P2-1: 3-hop search where all intermediate requests fail -> max_hops_checked MUST stay 2!
                    if eid == "ein:922300001":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Q1"}, "edges": [_e("r22-ab", eid, "ein:922300002", type="GRANTED_TO")], "stats": {"truncated": False}}})
                        return
                    if eid == "ein:922300002":
                        self._send({"error": "upstream unavailable"}, 503)
                        return
                    if eid == "ein:922300004":
                        self._send({"data": {"center": {"id": eid, "kind": "ein", "label": "Q4"}, "edges": [_e("r22-cd", "ein:922300003", eid, type="GRANTED_TO")], "stats": {"truncated": False}}})
                        return
                self._send({"error": "not found"}, 404)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _R21Handler)
        mock_srv.daemon_threads = True
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{mock_srv.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                client = LiveCongressApiClient(
                    base_url=base_url,
                    allow_loopback=True,
                    allow_insecure_http_auth=True,
                    api_key="test-multihop",
                    data_dir=Path(tmp),
                )
                adapter = LiveExplorerAdapter(client, Path(tmp))
                cases = CaseFiles(Path(tmp), live_explorer=adapter)

                # --- R21-P1-1: Wrong-case member:c001053 response rejected with ZERO invalidation of member:C001053 ---
                c1 = cases.respond({"action": "create", "name": "R21 P1-1"})
                cases.respond({"action": "save", "case": c1["id"], "kind": "pin", "id": "member:C001053", "peer": "bill:119-hr-1968", "relation": "sponsor", "outgoing": True, "edge_id": "r21-spon"})
                k1 = cases.respond({"action": "open", "case": c1["id"]})["entries"][0]["key"]
                st["wrong_member_case"] = True
                self.assertEqual(client.get_entity("member:C001053")["status"], "invalid_payload")
                with self.assertRaises(LiveApiInvalidPayload):
                    adapter.neighbors("member:C001053")
                # Restore valid response -> sponsorship MUST STILL be verified with ZERO conflict lock!
                st["wrong_member_case"] = False
                self.assertIsNone(adapter._get_conflict_info("member:C001053", "bill:119-hr-1968", "sponsor", "r21-spon"))
                nb_ok = adapter.neighbors("member:C001053")
                self.assertEqual(nb_ok["edges"][0]["evidence_state"], "verified")
                f1 = cases.respond({"action": "saveFinding", "case": c1["id"], "title": "Valid Cole sponsor", "status": "checked", "sources": [{"kind": "pin", "id": k1, "role": "supports"}]})
                self.assertEqual(next(f for f in cases.respond({"action": "board", "case": c1["id"]})["findings"] if f["id"] == f1["id"])["status"], "checked")

                # --- R21-P2-1: Truncated 2-hop match with API key reports max_hops_checked=2, max_hops_configured=3 ---
                p2 = adapter.path("ein:921200001", "ein:921200003")
                self.assertEqual(len(p2["steps"]), 2)
                self.assertEqual(p2["max_hops_checked"], 2)
                self.assertEqual(p2["max_hops_configured"], 3)
                self.assertTrue(p2["truncated"])

                # --- R22-P2-1: Failed 3-hop intermediate request keeps max_hops_checked=2 with truncated=True ---
                p3_fail = adapter.path("ein:922300001", "ein:922300004")
                self.assertEqual(p3_fail["steps"], [])
                self.assertEqual(p3_fail["max_hops_checked"], 2)
                self.assertEqual(p3_fail["max_hops_configured"], 3)
                self.assertTrue(p3_fail["truncated"])
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()


if __name__ == "__main__":
    unittest.main()
