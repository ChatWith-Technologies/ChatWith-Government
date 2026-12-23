"""End-to-end integration tests for the Local Interactive Web App, Read-Only API, and MCP Stdio Server."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from app.server import create_server
from scripts.mcp_stdio_server import handle_rpc


class LocalAppApiAndMcpTests(unittest.TestCase):
    def test_http_app_read_only_api_and_interactive_local_flows(self):
        with tempfile.TemporaryDirectory() as td:
            server, _ = create_server(host="127.0.0.1", port=0, data_dir=Path(td) / "appdata", allow_demo=True)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. HTML workspace loads cleanly
                with urllib.request.urlopen(base + "/", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn("ChatWith Government", html)
                    self.assertIn("Compare Groups", html)
                    self.assertIn("3D Orbit", html)

                # 2. Read-only API endpoints
                health = json.loads(urllib.request.urlopen(base + "/api/v1/health", timeout=5).read().decode("utf-8"))
                self.assertEqual(health["methods"], 14)
                self.assertGreaterEqual(health["sources"], 25)

                cmp_data = json.loads(urllib.request.urlopen(base + "/api/v1/compare-groups?tab=all", timeout=5).read().decode("utf-8"))
                self.assertEqual(cmp_data["count"], 3)

                graph_demo = json.loads(urllib.request.urlopen(base + "/api/v1/graph?view=record&demo_mode=true", timeout=5).read().decode("utf-8"))
                self.assertTrue(graph_demo["demo_mode_masked"])
                self.assertNotIn("Cascade Aerospace Systems Inc.", json.dumps(graph_demo))

                # 3. Interactive POST: Ask, NL Graph, BYOD upload + delete, Watch rerun, PRR create
                def _post(path: str, payload: dict) -> dict:
                    req = urllib.request.Request(
                        base + path,
                        data=json.dumps(payload).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": base,
                            "X-ChatWith-CSRF": server.csrf_token,
                        },
                        method="POST",
                    )
                    return json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))

                ask_out = _post("/api/local/ask", {"question": "Who lobbied on H.R. 1968 and how did lawmakers vote?"})
                self.assertEqual(ask_out["session_status"], "completed")
                self.assertEqual(ask_out["selected_method_id"], "bill_lobbying_pac")

                nl_out = _post("/api/local/graph/nl", {"query": "Show excluded links"})
                self.assertEqual(nl_out["intent"], "excluded_links")

                byod_out = _post(
                    "/api/local/byod/upload",
                    {
                        "filename": "pcard.csv",
                        "content": "vendor,date,amount\nNorthstar Consulting LLC,2026-01-15,500.00\nNorthstar Consulting LLC,2026-01-15,500.00\n",
                    },
                )
                self.assertTrue(byod_out["isolated_private_workspace"])
                self.assertEqual(byod_out["spending_screen"]["findings"][0]["metrics"]["leads_count"], 1)
                del_out = _post("/api/local/byod/delete", {"doc_id": byod_out["document"]["doc_id"]})
                self.assertTrue(del_out["deleted"])

                rerun_out = _post("/api/local/watches/rerun", {})
                self.assertEqual(rerun_out["revision"], 2)
                self.assertTrue(rerun_out["diff"]["conclusion_changed"])

                prr_out = _post("/api/local/prr/create", {"agency_name": "City of Pittsburgh", "jurisdiction_rule_key": "pa_rtkl"})
                self.assertEqual(prr_out["status"], "draft")
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=3)

    def test_mcp_stdio_server_tools_and_fail_closed_entity_resolution(self):
        init = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "chatwith-government-mcp")

        tools = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in tools["result"]["tools"]}
        self.assertTrue({"list_methods", "search_sources", "query_graph", "resolve_entities", "verify_replay_bundle"}.issubset(names))

        res = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "resolve_entities",
                    "arguments": {"name_a": "Northstar Consulting LLC", "name_b": "Northstar Technology Inc."},
                },
            }
        )
        parsed = json.loads(res["result"]["content"][0]["text"])
        self.assertFalse(parsed["matched"])
        self.assertEqual(parsed["basis"], "distinct_core_tokens")

        # screen_spending MCP tool: missing amount != 0, scrubs cardholder_name, returns SHA-256 receipt
        spend = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "screen_spending",
                    "arguments": {
                        "approval_limit_usd": "1000.00",
                        "purchases": [
                            {"vendor": "Civic Supplies LLC", "date": "2026-03-01", "amount_usd": "425.25", "card_id": "C1", "cardholder_name": "Jane Doe"},
                            {"vendor": "Civic Supplies LLC", "date": "2026-03-01", "amount_usd": "425.25", "card_id": "C1", "cardholder_name": "Jane Doe"},
                            {"vendor": "Civic Supplies LLC", "date": "2026-03-02", "amount_usd": "", "card_id": "C1"},
                        ],
                    },
                },
            }
        )
        spend_out = json.loads(spend["result"]["content"][0]["text"])
        metrics = spend_out["findings"][0]["metrics"]
        self.assertEqual(metrics["playbook"], "pcard-usd/2")
        self.assertEqual(metrics["rows_screened"], 2)
        self.assertEqual(metrics["excluded_missing_amount"], 1)
        self.assertEqual(metrics["scrubbed_person_columns"], ["cardholder_name"])
        self.assertEqual(metrics["leads_count"], 1)
        self.assertNotIn("Jane Doe", json.dumps(spend_out))
        self.assertIsNone(metrics["input_sha256"])
        self.assertEqual(len(metrics["rows_payload_sha256"]), 64)

    def test_llms_txt_and_llm_provider_backends(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from research.llm import AnthropicClient, LLMConfig, LocalOpenAIClient, OfflineDeterministicBackend, create_llm_backend

        # Verify /llms.txt and /api/v1/openapi.json on live local app server
        with tempfile.TemporaryDirectory() as td:
            server, _ = create_server(host="127.0.0.1", port=0, data_dir=Path(td) / "appdata", allow_demo=True)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                llms_txt = urllib.request.urlopen(base + "/llms.txt", timeout=5).read().decode("utf-8")
                self.assertIn("/api/v1/openapi.json", llms_txt)
                self.assertIn("screen_spending", llms_txt)
                spec = json.loads(urllib.request.urlopen(base + "/api/v1/openapi.json", timeout=5).read().decode("utf-8"))
                self.assertEqual(spec["openapi"], "3.1.0")
                self.assertIn("/llms.txt", spec["paths"])
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=3)

        # Verify AnthropicClient and LocalOpenAIClient against loopback mock servers
        class MockLLM(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path.endswith("/messages"):
                    self.assertEqual(self.headers.get("x-api-key"), "test-ant-key")
                    payload = {"content": [{"type": "text", "text": f"anthropic:{body['model']}"}]}
                else:
                    payload = {"choices": [{"message": {"content": f"openai:{body['model']}"}}]}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def assertEqual(self, a, b):
                if a != b:
                    raise AssertionError(f"{a!r} != {b!r}")

        mock = HTTPServer(("127.0.0.1", 0), MockLLM)
        mport = mock.server_address[1]
        mt = threading.Thread(target=mock.serve_forever, daemon=True)
        mt.start()
        try:
            ant = create_llm_backend(
                LLMConfig(provider="anthropic", base_url=f"http://127.0.0.1:{mport}", small_model="claude-test", api_key="test-ant-key")
            )
            self.assertIsInstance(ant, AnthropicClient)
            r_ant = ant.complete(role="analyst", model_tier="small", system_prompt="sys", user_prompt="hi")
            self.assertEqual(r_ant["mode"], "anthropic_compatible")
            self.assertEqual(r_ant["content"], "anthropic:claude-test")

            loc = create_llm_backend(
                LLMConfig(provider="local", base_url=f"http://127.0.0.1:{mport}", small_model="qwen-local")
            )
            self.assertIsInstance(loc, LocalOpenAIClient)
            r_loc = loc.complete(role="analyst", model_tier="small", system_prompt="sys", user_prompt="hi")
            self.assertEqual(r_loc["mode"], "local_openai_compatible")
            self.assertEqual(r_loc["content"], "openai:qwen-local")

            off = create_llm_backend(LLMConfig(provider="offline"))
            self.assertIsInstance(off, OfflineDeterministicBackend)
        finally:
            mock.shutdown()
            mock.server_close()
            mt.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
