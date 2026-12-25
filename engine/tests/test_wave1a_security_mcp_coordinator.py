"""Wave 1A-2 Regression Suite:
- Localhost CSRF & DNS-rebinding security (app/server.py, app/ui_template.py)
- MCP Stdio 2024-11-05 & JSON-RPC 2.0 compliance + fictional evidence honesty (scripts/mcp_stdio_server.py)
- Explicit offline LLM default & zero silent cloud exfiltration + BYOD remote guard (research/llm.py)
- Coordinator execution_mode, realistic cost estimates, DAG chaining, dynamic search keywords, editorial_brief (research/engine.py)
- LLMUnavailableError -> HTTP 503 handling (app/server.py)
- BYOD exact Decimal string amounts, missing-amount preservation, reference/txn columns (research/byod.py)
- Persistent investigation cardholder/personal field scrubbing & local/shareable separation (research/persistent.py)
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.server import CSRF_HEADER, create_server, get_csrf_token
from app.ui_template import render_app_html
from engine.runtime.runner import sha256_bytes
from evidence.replay import _canonical_json, verify_replay_bundle
from investigations.runner import InvestigationResult, InvestigationRunner
from research.byod import PrivateBYODWorkspace
from research.engine import AutonomousInvestigationEngine
from research.llm import (
    AnthropicClient,
    LLMConfig,
    LLMUnavailableError,
    LocalOpenAIClient,
    OfflineDeterministicBackend,
    PrivateBYODRemoteBlockedError,
    create_llm_backend,
    describe_backend,
)
from research.persistent import PersistentInvestigationStore
from scripts import mcp_stdio_server
from scripts.mcp_stdio_server import FICTIONAL_WARNING, handle_rpc


class _RecordingBackend:
    """In-memory mock backend capturing prompts and returning role-distinct outputs."""

    def __init__(self, mode: str, model_prefix: str = "mock") -> None:
        self.mode = mode
        self.model_prefix = model_prefix
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def complete(
        self,
        *,
        role: str,
        model_tier: str,
        system_prompt: str,
        user_prompt: str,
        contains_private_byod: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            self.calls.append(
                {
                    "role": role,
                    "model_tier": model_tier,
                    "system_prompt": system_prompt,
                    "user_prompt": user_prompt,
                    "contains_private_byod": contains_private_byod,
                }
            )
        if role == "editor":
            content = "SYNTHESIZED_EDITOR_BRIEF: Public records show verified findings with explicit limitations."
        else:
            content = f"UPSTREAM_MARKER_{role.upper()}: analyzed {role}"
        return {
            "mode": self.mode,
            "role": role,
            "model": f"{self.model_prefix}-{model_tier}",
            "content": content,
        }


class _FailingBackend:
    mode = "local_openai_compatible"

    def complete(self, **kwargs: Any) -> dict[str, Any]:
        raise LLMUnavailableError("Simulated local Ollama connection refused")


class SecurityAndWebUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.server, self.state = create_server(
            host="127.0.0.1",
            port=0,
            data_dir=Path(self._td.name) / "appdata",
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.token = get_csrf_token(self.server)
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)

    def _raw_http(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        host_header: str | None = None,
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            req_headers = dict(headers or {})
            if host_header is not None:
                req_headers["Host"] = host_header
            conn.putrequest(method, path, skip_host=(host_header is not None))
            if host_header is not None:
                conn.putheader("Host", host_header)
            for k, v in req_headers.items():
                if k.lower() == "host":
                    continue
                conn.putheader(k, v)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(message_body=body)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"_raw": raw}
            return resp.status, parsed, resp_headers
        finally:
            conn.close()

    def test_csrf_token_injection_and_ui_upgrades(self) -> None:
        self.assertEqual(len(self.token), 64)
        status, data, headers = self._raw_http("GET", "/")
        self.assertEqual(status, 200)
        html = data["_raw"]
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertIn(f'<meta name="cw-csrf" content="{self.token}">', html)
        self.assertIn("window.__CW_CSRF__", html)
        self.assertIn("X-ChatWith-CSRF", html)
        self.assertIn('href="/llms.txt"', html)
        self.assertIn('id="llm-provider-badge"', html)
        self.assertIn("Offline deterministic", html)
        self.assertIn('id="byod-file-input" type="file" accept=".csv,.tsv,.json,.txt"', html)
        self.assertIn('id="byod-approval-limit"', html)
        self.assertIn('id="byod-fiscal-end-month"', html)
        self.assertIn('id="byod-layout"', html)
        self.assertIn('id="byod-load-denver-btn"', html)
        self.assertIn("Load real Denver open P-card sample", html)
        self.assertIn(".catch(function(err)", html)

    def test_csrf_rejected_without_token_on_all_local_post_routes(self) -> None:
        routes = [
            ("/api/local/ask", {"question": "Test"}),
            ("/api/local/byod/upload", {"filename": "a.csv", "content": "vendor,date,amount\n"}),
            ("/api/local/byod/delete", {"doc_id": "doc-000000000000"}),
            ("/api/local/sources/refresh", {}),
            ("/api/local/sources/index", {}),
            ("/api/local/watches/rerun", {}),
            ("/api/local/prr/create", {"agency_name": "City"}),
            ("/api/local/graph/challenge", {"edge_id": "none"}),
            ("/api/local/graph/nl", {"query": "test"}),
        ]
        for path, payload in routes:
            with self.subTest(path=path):
                status, data, _ = self._raw_http(
                    "POST",
                    path,
                    headers={"Content-Type": "application/json", "Origin": self.base},
                    body=json.dumps(payload).encode("utf-8"),
                )
                self.assertEqual(status, 403, f"Expected 403 without CSRF on {path}, got {status}: {data}")
                self.assertEqual(data.get("code"), "invalid_csrf")

        # Wrong CSRF token also rejected
        status_bad, data_bad, _ = self._raw_http(
            "POST",
            "/api/local/ask",
            headers={"Content-Type": "application/json", "Origin": self.base, CSRF_HEADER: "0" * 64},
            body=b'{"question":"test"}',
        )
        self.assertEqual(status_bad, 403)
        self.assertEqual(data_bad.get("code"), "invalid_csrf")

        # Slowloris partial-body POST (declares Content-Length: 65536, sends 0 body bytes) returns 403 immediately without blocking
        import socket as _socket
        import time as _time

        t0 = _time.monotonic()
        with _socket.create_connection(("127.0.0.1", self.port), timeout=2) as sock:
            sock.sendall(
                (
                    f"POST /api/local/ask HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.port}\r\n"
                    f"Origin: {self.base}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: 65536\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii")
            )
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
            resp_bytes = b"".join(chunks)
        elapsed = _time.monotonic() - t0
        self.assertIn(b"403", resp_bytes)
        self.assertIn(b"invalid_csrf", resp_bytes)
        self.assertLess(elapsed, 1.5)

        # Missing Origin header is strictly rejected with 403 invalid_origin
        status_no_origin, data_no_origin, _ = self._raw_http(
            "POST",
            "/api/local/ask",
            headers={"Content-Type": "application/json", CSRF_HEADER: self.token},
            body=b'{"question":"test"}',
        )
        self.assertEqual(status_no_origin, 403)
        self.assertEqual(data_no_origin.get("code"), "invalid_origin")

    def test_dns_rebinding_host_rejection_on_get_and_post(self) -> None:
        for bad_host in ("evil.com", "evil.com:8765", "localhost.evil.com", "127.0.0.1.evil.com"):
            with self.subTest(bad_host=bad_host):
                st_get, body_get, _ = self._raw_http("GET", "/", host_header=bad_host)
                self.assertEqual(st_get, 403)
                self.assertEqual(body_get.get("code"), "invalid_host")

                st_post, body_post, _ = self._raw_http(
                    "POST",
                    "/api/local/ask",
                    host_header=bad_host,
                    headers={"Content-Type": "application/json", CSRF_HEADER: self.token},
                    body=b'{"question":"test"}',
                )
                self.assertEqual(st_post, 403)
                self.assertEqual(body_post.get("code"), "invalid_host")

    def test_origin_and_content_type_and_refresh_defense_in_depth(self) -> None:
        # Cross-origin, null, and mismatched-loopback-host Origin (localhost != 127.0.0.1) blocked -> 403
        for bad_origin in (
            "http://evil.com",
            "https://127.0.0.1:8765",
            "null",
            "http://127.0.0.1:1",
            f"http://localhost:{self.port}",
        ):
            with self.subTest(bad_origin=bad_origin):
                st, data, _ = self._raw_http(
                    "POST",
                    "/api/local/ask",
                    headers={
                        "Content-Type": "application/json",
                        "Origin": bad_origin,
                        CSRF_HEADER: self.token,
                    },
                    body=b'{"question":"test"}',
                )
                self.assertEqual(st, 403)
                self.assertEqual(data.get("code"), "invalid_origin")

        # Exact same-origin loopback Origin passes -> 200
        st_ok, _, _ = self._raw_http(
            "POST",
            "/api/local/graph/nl",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Origin": self.base,
                CSRF_HEADER: self.token,
            },
            body=b'{"query":"Show excluded links"}',
        )
        self.assertEqual(st_ok, 200)

        # text/plain and missing Content-Type blocked -> 415 (blocks no-cors form CSRF)
        for bad_ct in ("text/plain", "text/plain; charset=utf-8", "application/x-www-form-urlencoded"):
            with self.subTest(bad_ct=bad_ct):
                st_ct, data_ct, _ = self._raw_http(
                    "POST",
                    "/api/local/ask",
                    headers={"Content-Type": bad_ct, "Origin": self.base, CSRF_HEADER: self.token},
                    body=b'{"question":"test"}',
                )
                self.assertEqual(st_ct, 415)
                self.assertEqual(data_ct.get("code"), "unsupported_media_type")

        # Defense in depth: /api/local/sources/refresh STILL requires X-Local-Action: refresh
        st_ref, data_ref, _ = self._raw_http(
            "POST",
            "/api/local/sources/refresh",
            headers={"Content-Type": "application/json", "Origin": self.base, CSRF_HEADER: self.token},
            body=b"{}",
        )
        self.assertEqual(st_ref, 403)
        self.assertEqual(data_ref.get("code"), "missing_local_action")

    def test_status_endpoints_version_and_llm_unavailable_returns_503(self) -> None:
        st_h, health, _ = self._raw_http("GET", "/api/v1/health")
        self.assertEqual(st_h, 200)
        self.assertEqual(health["version"], "0.4.0")

        for ep in ("/api/v1/status", "/api/local/status"):
            st, body, _ = self._raw_http("GET", ep)
            self.assertEqual(st, 200)
            self.assertEqual(body["version"], "0.4.0")
            self.assertEqual(body["provider_mode"], "offline_deterministic")
            self.assertFalse(body["is_remote"])
            self.assertFalse(body["data_leaves_machine"])
            self.assertIn("model_name", body)

        # Direct engine call catches LLMUnavailableError cleanly without uncaught propagation
        direct_engine = AutonomousInvestigationEngine(backend=_FailingBackend())
        direct_report = direct_engine.investigate("Which EPA facilities had inspections?")
        self.assertEqual(direct_report.session_status, "llm_unavailable")
        self.assertIn("Ollama", direct_report.llm_error or "")
        self.assertIn("unavailable", direct_report.editorial_brief.lower())

        # LLMUnavailableError returns clean HTTP 503 JSON instead of unhandled 500
        self.state.engine.backend = _FailingBackend()
        st_503, body_503, _ = self._raw_http(
            "POST",
            "/api/local/ask",
            headers={"Content-Type": "application/json", "Origin": self.base, CSRF_HEADER: self.token},
            body=json.dumps({"question": "Which EPA facilities had inspections?"}).encode("utf-8"),
        )
        self.assertEqual(st_503, 503)
        self.assertEqual(body_503["code"], "llm_unavailable")
        self.assertIn("hint", body_503)
        self.assertIn("Ollama", body_503["error"])

    def test_byod_upload_options_and_denver_sample_endpoint(self) -> None:
        csv_body = (
            "vendor,date,amount,card_id,reference_number\n"
            "Civic Supplies LLC,2026-03-01,600.00,CARD-1,REF-1\n"
            "Civic Supplies LLC,2026-03-01,600.00,CARD-1,REF-2\n"
            "Civic Supplies LLC,2026-03-02,,CARD-1,REF-3\n"
        )
        st, out, _ = self._raw_http(
            "POST",
            "/api/local/byod/upload",
            headers={"Content-Type": "application/json", "Origin": self.base, CSRF_HEADER: self.token},
            body=json.dumps(
                {
                    "filename": "denver_test.csv",
                    "content": csv_body,
                    "approval_limit_usd": "1000.00",
                    "fiscal_end_month": 12,
                    "layout": "denver",
                }
            ).encode("utf-8"),
        )
        self.assertEqual(st, 200)
        metrics = out["spending_screen"]["findings"][0]["metrics"]
        self.assertEqual(metrics["excluded_missing_amount"], 1)
        self.assertEqual(metrics["rows_screened"], 2)
        self.assertGreaterEqual(metrics["leads_count"], 1)

        # Denver sample endpoint gracefully handles missing file (404) and existing file (200)
        missing_path = Path(self._td.name) / "does_not_exist.csv"
        with patch("app.server.DENVER_PCARD_SAMPLE_PATH", missing_path):
            st_404, body_404, _ = self._raw_http("GET", "/api/local/samples/denver-pcard")
            self.assertEqual(st_404, 404)
            self.assertFalse(body_404["available"])
            self.assertEqual(body_404["code"], "sample_not_found")

        fake_sample = Path(self._td.name) / "real_denver_pcard_sample.csv"
        fake_sample.write_text("vendor,date,amount\nSample Vendor,2026-01-02,125.00\n", encoding="utf-8")
        with patch("app.server.DENVER_PCARD_SAMPLE_PATH", fake_sample):
            st_200, body_200, _ = self._raw_http("GET", "/api/local/samples/denver-pcard")
            self.assertEqual(st_200, 200)
            self.assertTrue(body_200["available"])
            self.assertEqual(body_200["layout"], "denver")
            self.assertEqual(body_200["approval_limit_usd"], "50000")
            self.assertIn("Sample Vendor", body_200["content"])

        # layout="standard" also works cleanly via /api/local/byod/upload
        st_std, out_std, _ = self._raw_http(
            "POST",
            "/api/local/byod/upload",
            headers={"Content-Type": "application/json", "Origin": self.base, CSRF_HEADER: self.token},
            body=json.dumps(
                {
                    "filename": "std_test.csv",
                    "content": "vendor,date,amount\nAcme LLC,2026-02-01,300.00\nAcme LLC,2026-02-01,300.00\n",
                    "layout": "standard",
                }
            ).encode("utf-8"),
        )
        self.assertEqual(st_std, 200)
        self.assertEqual(out_std["spending_screen"]["findings"][0]["metrics"]["leads_count"], 1)

        # End-to-end real Denver sample load + BYOD upload with layout="denver" when file exists
        st_real, real_sample, _ = self._raw_http("GET", "/api/local/samples/denver-pcard")
        if st_real == 200:
            self.assertTrue(real_sample["available"])
            st_up, up_out, _ = self._raw_http(
                "POST",
                "/api/local/byod/upload",
                headers={"Content-Type": "application/json", "Origin": self.base, CSRF_HEADER: self.token},
                body=json.dumps(
                    {
                        "filename": real_sample["filename"],
                        "content": real_sample["content"],
                        "layout": real_sample["layout"],
                        "approval_limit_usd": real_sample["approval_limit_usd"],
                        "fiscal_end_month": real_sample["fiscal_end_month"],
                    }
                ).encode("utf-8"),
            )
            self.assertEqual(st_up, 200)
            self.assertGreater(up_out["spending_screen"]["findings"][0]["metrics"]["rows_screened"], 0)


class McpStdioComplianceTests(unittest.TestCase):
    def test_notifications_emit_zero_bytes_and_ping_and_version(self) -> None:
        init = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init is not None
        self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(init["result"]["serverInfo"]["version"], "0.4.0")
        self.assertIn("screen_spending", mcp_stdio_server.__doc__ or "")

        # Notification without "id" returns None
        self.assertIsNone(handle_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        # ping returns empty object
        pong = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(pong, {"jsonrpc": "2.0", "id": 2, "result": {}})

        # End-to-end stdio loop: notification produces ZERO bytes, malformed JSON -> -32700 without crash,
        # subsequent ping still succeeds!
        stdin_lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                "{not valid json",
                json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}),
            ]
        ) + "\n"
        out_buf = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(stdin_lines)), redirect_stdout(out_buf):
            rc = mcp_stdio_server.main()
        self.assertEqual(rc, 0)
        lines = [ln for ln in out_buf.getvalue().splitlines() if ln.strip()]
        # Only 2 responses: Parse Error for malformed JSON + pong for id=99; ZERO bytes for notification!
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        second = json.loads(lines[1])
        self.assertEqual(first["error"]["code"], -32700)
        self.assertIsNone(first["id"])
        self.assertEqual(second, {"jsonrpc": "2.0", "id": 99, "result": {}})

        # Verify pure notification-only subprocess emits literally 0 bytes to stdout
        proc = subprocess.run(
            [sys.executable, "-B", str(Path(mcp_stdio_server.__file__).resolve())],
            input=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")

    def test_tool_exception_returns_internal_error_without_crashing(self) -> None:
        with patch("scripts.mcp_stdio_server.InvestigationRunner.list_methods", side_effect=RuntimeError("boom")):
            resp = handle_rpc(
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "list_methods", "arguments": {}}}
            )
        assert resp is not None
        self.assertEqual(resp["id"], 7)
        self.assertEqual(resp["error"]["code"], -32603)
        self.assertIn("boom", resp["error"]["message"])

    def test_screen_spending_schema_and_fictional_evidence_honesty(self) -> None:
        tools_resp = handle_rpc({"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
        assert tools_resp is not None
        screen_tool = next(t for t in tools_resp["result"]["tools"] if t["name"] == "screen_spending")
        props = screen_tool["inputSchema"]["properties"]
        item_props = props["purchases"]["items"]["properties"]
        for col in ("vendor", "date", "amount_usd", "card_id", "transaction_ref", "reference_number", "txn_number"):
            self.assertIn(col, item_props)
        for top in ("blob_sha256", "layout", "accounting_mode", "approval_limit_usd", "fiscal_end_month"):
            self.assertIn(top, props)
        self.assertEqual(props["layout"]["enum"], ["standard", "austin", "denver"])
        self.assertEqual(props["accounting_mode"]["enum"], ["none", "repeated_amount", "sum_lines"])

        # run_flagship_investigation with allow_demo=True: explicit fictional warning & NEVER supported_finding
        flagship_resp = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "run_flagship_investigation", "arguments": {}},
            },
            allow_demo=True,
        )
        assert flagship_resp is not None
        flagship_out = json.loads(flagship_resp["result"]["content"][0]["text"])
        self.assertEqual(flagship_out["data_origin"], "fictional_example")
        self.assertEqual(flagship_out["fictional_warning"], FICTIONAL_WARNING)
        for finding in flagship_out["findings"]:
            self.assertNotEqual(finding.get("level"), "supported_finding")
            self.assertNotEqual(finding.get("tier"), "supported_finding")
            self.assertEqual(finding.get("tier"), "demonstration_only")
            self.assertEqual(finding.get("data_origin"), "fictional_example")

        # query_graph with allow_demo=True: explicit fictional warning
        graph_resp = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "query_graph", "arguments": {"query": "Show excluded links"}},
            },
            allow_demo=True,
        )
        assert graph_resp is not None
        graph_out = json.loads(graph_resp["result"]["content"][0]["text"])
        self.assertEqual(graph_out["data_origin"], "fictional_example")
        self.assertEqual(graph_out["fictional_warning"], FICTIONAL_WARNING)

        # screen_spending with layout="standard" succeeds cleanly
        std_resp = handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "screen_spending",
                    "arguments": {
                        "layout": "standard",
                        "purchases": [
                            {"vendor": "Acme LLC", "date": "2026-01-10", "amount_usd": "300.00"},
                            {"vendor": "Acme LLC", "date": "2026-01-10", "amount_usd": "300.00"},
                        ],
                    },
                },
            }
        )
        assert std_resp is not None
        self.assertIn("result", std_resp)
        std_out = json.loads(std_resp["result"]["content"][0]["text"])
        self.assertEqual(std_out["findings"][0]["metrics"]["leads_count"], 1)


class ExplicitOfflineLlmAndCoordinatorTests(unittest.TestCase):
    def _clean_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "CHATWITH_LLM_PROVIDER",
                "CHATWITH_LLM_BASE_URL",
                "CHATWITH_LLM_API_KEY",
                "CHATWITH_LLM_SMALL_MODEL",
                "CHATWITH_LLM_FLAGSHIP_MODEL",
                "CHATWITH_ALLOW_REMOTE_LLM",
                "CHATWITH_ALLOW_REMOTE_BYOD",
                "OPENAI_API_KEY",
                "OPENAI_BASE_URL",
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_BASE_URL",
            )
        }
        if extra:
            env.update(extra)
        return env

    def test_api_keys_in_env_never_silently_switch_away_from_offline(self) -> None:
        # Having OPENAI_API_KEY alone stays offline
        with patch.dict(os.environ, self._clean_env({"OPENAI_API_KEY": "test-openai-key"}), clear=True):
            cfg = LLMConfig.from_env()
            self.assertEqual(cfg.provider, "offline")
            self.assertIsInstance(create_llm_backend(), OfflineDeterministicBackend)

        # Having ANTHROPIC_API_KEY alone stays offline
        with patch.dict(os.environ, self._clean_env({"ANTHROPIC_API_KEY": "test-anthropic-key"}), clear=True):
            cfg = LLMConfig.from_env()
            self.assertEqual(cfg.provider, "offline")
            self.assertIsInstance(create_llm_backend(), OfflineDeterministicBackend)

        # Explicit CHATWITH_LLM_BASE_URL activates local client
        with patch.dict(
            os.environ,
            self._clean_env({"CHATWITH_LLM_BASE_URL": "http://127.0.0.1:11434/v1"}),
            clear=True,
        ):
            backend = create_llm_backend()
            self.assertIsInstance(backend, LocalOpenAIClient)
            self.assertEqual(backend.mode, "local_openai_compatible")
            meta = describe_backend(backend)
            self.assertFalse(meta["is_remote"])
            self.assertFalse(meta["data_leaves_machine"])

        # Explicit CHATWITH_LLM_PROVIDER=openai or CHATWITH_ALLOW_REMOTE_LLM=1 activates remote OpenAI
        with patch.dict(
            os.environ,
            self._clean_env({"CHATWITH_LLM_PROVIDER": "openai", "OPENAI_API_KEY": "test-openai-key"}),
            clear=True,
        ):
            backend = create_llm_backend()
            self.assertIsInstance(backend, LocalOpenAIClient)
            self.assertEqual(backend.mode, "openai_compatible")
            meta = describe_backend(backend)
            self.assertTrue(meta["is_remote"])
            self.assertTrue(meta["data_leaves_machine"])
            self.assertEqual(meta["provider_mode"], "remote_openai")

        with patch.dict(
            os.environ,
            self._clean_env({"CHATWITH_ALLOW_REMOTE_LLM": "1", "ANTHROPIC_API_KEY": "test-anthropic-key"}),
            clear=True,
        ):
            backend = create_llm_backend()
            self.assertIsInstance(backend, AnthropicClient)
            meta = describe_backend(backend)
            self.assertTrue(meta["is_remote"])
            self.assertTrue(meta["data_leaves_machine"])
            self.assertEqual(meta["provider_mode"], "remote_anthropic")

            # UI badge clearly warns before submission when remote provider is active
            html = render_app_html({"nodes": [], "edges": []}, {"llm_status": meta}, csrf_token="tok")
            self.assertIn("badge-remote", html)
            self.assertIn("Data leaves this machine", html)

    def test_private_byod_blocked_from_remote_llm_unless_explicitly_opted_in(self) -> None:
        remote_backend = LocalOpenAIClient(
            LLMConfig(provider="openai", base_url="http://127.0.0.1:9", api_key="test-openai-key")
        )
        with tempfile.TemporaryDirectory() as td:
            ws = PrivateBYODWorkspace(Path(td) / "ws", workspace_id="priv-test")
            sample = Path(td) / "memo.txt"
            sample.write_text("Confidential municipal memo mentioning Acme LLC.", encoding="utf-8")
            doc = ws.ingest_file(sample)

            with patch.dict(os.environ, self._clean_env(), clear=True):
                with self.assertRaises(PrivateBYODRemoteBlockedError):
                    ws.prepare_llm_excerpts([doc.doc_id], backend=remote_backend)

                engine = AutonomousInvestigationEngine(backend=remote_backend)
                priv_report = engine.investigate("Summarize private memo", contains_private_byod=True)
                self.assertEqual(priv_report.backend_mode, "offline_deterministic")
                self.assertTrue(all(t.execution_mode in ("offline_deterministic", "deterministic_tool") for t in priv_report.plan))

            # Local loopback backend is allowed without remote BYOD opt-in
            local_backend = LocalOpenAIClient(
                LLMConfig(provider="local", base_url="http://127.0.0.1:11434/v1")
            )
            excerpts = ws.prepare_llm_excerpts([doc.doc_id], backend=local_backend)
            self.assertEqual(len(excerpts), 1)

            # Explicit CHATWITH_ALLOW_REMOTE_BYOD=1 unlocks remote excerpts
            with patch.dict(os.environ, self._clean_env({"CHATWITH_ALLOW_REMOTE_BYOD": "1"}), clear=True):
                excerpts_remote = ws.prepare_llm_excerpts([doc.doc_id], backend=remote_backend)
                self.assertEqual(len(excerpts_remote), 1)

    def test_coordinator_modes_costs_dag_chaining_dynamic_search_and_editorial_brief(self) -> None:
        # 1. Remote OpenAI backend: distinct execution_mode, non-zero cost, DAG chaining, dynamic query, editorial_brief
        openai_mock = _RecordingBackend(mode="openai_compatible", model_prefix="gpt-4o")
        engine_oai = AutonomousInvestigationEngine(backend=openai_mock, max_workers=4)
        report_oai = engine_oai.investigate("Which OSHA inspections found workplace safety hazards?")

        self.assertTrue(all(t.execution_mode == "remote_openai" for t in report_oai.plan))
        self.assertTrue(all(t.estimated_cost_usd > 0.0 for t in report_oai.plan))
        self.assertGreater(report_oai.estimated_cost_usd, 0.0)

        # Editorial brief uses t8-edit synthesized output instead of hardcoded 2-sentence template
        self.assertEqual(
            report_oai.editorial_brief,
            "SYNTHESIZED_EDITOR_BRIEF: Public records show verified findings with explicit limitations.",
        )

        # Dynamic search keyword derived from question (NOT hardcoded "bill" or "contract")
        t2_task = next(t for t in report_oai.plan if t.task_id == "t2-leg")
        t3_task = next(t for t in report_oai.plan if t.task_id == "t3-fin")
        self.assertIn("osha", t2_task.output_summary.lower())
        self.assertIn("osha", t3_task.output_summary.lower())
        self.assertNotIn("query='bill'", t2_task.output_summary.lower())
        self.assertNotIn("query='contract'", t3_task.output_summary.lower())

        # DAG chaining: downstream roles receive upstream dependency outputs in user_prompt
        by_role = {c["role"]: c["user_prompt"] for c in openai_mock.calls}
        for upstream in (
            "UPSTREAM_MARKER_LEGISLATIVE_RESEARCHER",
            "UPSTREAM_MARKER_FINANCIAL_RESEARCHER",
            "UPSTREAM_MARKER_CORPORATE_RESEARCHER",
            "UPSTREAM_MARKER_TIMELINE_RESEARCHER",
        ):
            self.assertIn(upstream, by_role["independent_reviewer"])
            self.assertIn(upstream, by_role["fact_checker"])
        self.assertIn("UPSTREAM_MARKER_INDEPENDENT_REVIEWER", by_role["editor"])
        self.assertIn("UPSTREAM_MARKER_FACT_CHECKER", by_role["editor"])

        # 2. Remote Anthropic backend: distinct execution_mode & non-zero cost
        ant_mock = _RecordingBackend(mode="anthropic_compatible", model_prefix="claude")
        report_ant = AutonomousInvestigationEngine(backend=ant_mock).investigate("Check FDA drug recalls")
        self.assertTrue(all(t.execution_mode == "remote_anthropic" for t in report_ant.plan))
        self.assertGreater(report_ant.estimated_cost_usd, 0.0)

        # 3. Local LLM backend: execution_mode="local_llm" & $0.00 cost
        loc_mock = _RecordingBackend(mode="local_openai_compatible", model_prefix="qwen-local")
        report_loc = AutonomousInvestigationEngine(backend=loc_mock).investigate("Check EPA compliance")
        self.assertTrue(all(t.execution_mode == "local_llm" for t in report_loc.plan))
        self.assertEqual(report_loc.estimated_cost_usd, 0.0)


class ByodDecimalAndPersistentPrivacyTests(unittest.TestCase):
    def test_byod_preserves_exact_decimal_strings_missing_amounts_and_ref_columns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            csv_path = root / "pcard_decimal.csv"
            # Includes exact high-precision Decimal string (would corrupt under float64),
            # two blank/missing amount rows, reference_number/txn_number/transaction_ref columns,
            # and a cardholder PII column that must NEVER appear in the screening output.
            csv_path.write_text(
                "vendor,date,amount,card_id,reference_number,txn_number,transaction_ref,cardholder,ch_signoff_fullname\n"
                "Precision Vendor LLC,2026-04-10,9007199254740993.01,C-01,REF-100,TXN-100,TREF-100,Jane Secret,Bob Approver\n"
                "Precision Vendor LLC,2026-04-10,9007199254740993.01,C-01,REF-101,TXN-101,TREF-101,Jane Secret,Bob Approver\n"
                "Precision Vendor LLC,2026-04-11,,C-01,REF-102,TXN-102,TREF-102,Jane Secret,Bob Approver\n"
                "Precision Vendor LLC,2026-04-12,N/A,C-01,REF-103,TXN-103,TREF-103,Jane Secret,Bob Approver\n",
                encoding="utf-8",
            )
            ws = PrivateBYODWorkspace(root / "ws", workspace_id="decimal-test")
            doc = ws.ingest_file(csv_path)
            screen = ws.screen_spending_rows(
                doc.doc_id,
                approval_limit_usd="50000.00",
                fiscal_end_month=12,
                layout="denver",
                accounting_mode="none",
            )

            purchases_passed = screen["replay_bundle"]["inputs"]["purchases"]
            self.assertEqual(len(purchases_passed), 4)
            # Raw string preserved without float rounding!
            self.assertIsInstance(purchases_passed[0]["amount_usd"], str)
            self.assertEqual(purchases_passed[0]["amount_usd"], "9007199254740993.01")
            # Missing-amount rows kept in list and counted accurately
            self.assertEqual(purchases_passed[2]["amount_usd"], "")
            self.assertEqual(purchases_passed[3]["amount_usd"], "N/A")
            # Reference / txn columns preserved
            self.assertEqual(purchases_passed[0]["reference_number"], "REF-100")
            self.assertEqual(purchases_passed[0]["txn_number"], "TXN-100")
            self.assertEqual(purchases_passed[0]["transaction_ref"], "TREF-100")
            # Layout / accounting_mode / fiscal_end_month wired through
            self.assertEqual(screen["replay_bundle"]["inputs"]["layout"], "denver")
            self.assertEqual(screen["replay_bundle"]["inputs"]["accounting_mode"], "none")
            self.assertEqual(screen["replay_bundle"]["inputs"]["fiscal_end_month"], 12)

            metrics = screen["findings"][0]["metrics"]
            self.assertEqual(metrics["rows_input"], 4)
            self.assertEqual(metrics["rows_screened"], 2)
            self.assertEqual(metrics["excluded_missing_amount"], 2)
            self.assertEqual(metrics["leads_count"], 1)

            # Zero cardholder PII anywhere in screening output or replay bundle
            serialized = json.dumps(screen)
            self.assertNotIn("Jane Secret", serialized)
            self.assertNotIn("Bob Approver", serialized)

    def test_persistent_store_scrubs_personal_fields_from_shareable_exports(self) -> None:
        runner = InvestigationRunner()
        res = runner.run(
            "repeat_purchases",
            {
                "purchases": [
                    {
                        "vendor": "Civic Supplies LLC",
                        "date": "2026-03-01",
                        "amount_usd": "425.25",
                        "card_id": "C-10",
                    },
                    {
                        "vendor": "Civic Supplies LLC",
                        "date": "2026-03-01",
                        "amount_usd": "425.25",
                        "card_id": "C-10",
                    },
                ]
            },
            investigation_id="pcard-privacy-test",
        )
        # Construct a valid replay bundle that STILL contains un-scrubbed personal/cardholder fields
        # (simulating a legacy or direct bundle) so PersistentInvestigationStore's own scrubbing is verified!
        unscrubbed_body = {k: v for k, v in res.replay_bundle.items() if k != "bundle_sha256"}
        unscrubbed_body["inputs"] = {
            "purchases": [
                {
                    "vendor": "Civic Supplies LLC",
                    "date": "2026-03-01",
                    "amount_usd": "425.25",
                    "card_id": "C-10",
                    "cardholder": "Alice Cardholder",
                    "card_nickname": "ALICE PCARD",
                    "employee_name": "Alice Employee",
                    "ch_signoff_fullname": "Charles Signoff",
                    "staff_name": "Sam Staff",
                    "approver_name": "Pat Approver",
                    "email": "alice.cardholder@city.example.gov",
                    "phone": "303-555-0199",
                    "home_address": "742 Evergreen Terrace",
                },
                {
                    "vendor": "Civic Supplies LLC",
                    "date": "2026-03-01",
                    "amount_usd": "425.25",
                    "card_id": "C-10",
                },
            ]
        }
        unscrubbed_bundle = {
            **unscrubbed_body,
            "bundle_sha256": sha256_bytes(_canonical_json(unscrubbed_body)),
        }
        res_with_pii = InvestigationResult(
            investigation_id=res.investigation_id,
            method_id=res.method_id,
            question=res.question,
            findings=res.findings,
            evaluations=res.evaluations,
            graph=res.graph,
            coverage_gaps=res.coverage_gaps,
            unresolved_questions=res.unresolved_questions,
            followup_requests=res.followup_requests,
            replay_bundle=unscrubbed_bundle,
        )

        with tempfile.TemporaryDirectory() as td:
            store = PersistentInvestigationStore(Path(td) / "store")
            saved = store.save(res_with_pii)
            self.assertTrue(saved["private_fields_separated"])
            self.assertEqual(
                set(saved["scrubbed_personal_fields"]),
                {
                    "cardholder",
                    "card_nickname",
                    "employee_name",
                    "ch_signoff_fullname",
                    "staff_name",
                    "approver_name",
                    "email",
                    "phone",
                    "home_address",
                },
            )

            # Shareable bundle on disk AND via export_shareable() must have ZERO PII and valid SHA-256
            exported = store.export_shareable("pcard-privacy-test")
            ok, errs = verify_replay_bundle(exported)
            self.assertTrue(ok, errs)
            exported_text = json.dumps(exported)
            state_text = (Path(td) / "store" / "pcard-privacy-test" / "state.json").read_text(encoding="utf-8")
            rev_text = (Path(td) / "store" / "pcard-privacy-test" / "rev_0001.json").read_text(encoding="utf-8")
            for secret_val in (
                "Alice Cardholder",
                "ALICE PCARD",
                "Alice Employee",
                "Charles Signoff",
                "Sam Staff",
                "Pat Approver",
                "alice.cardholder@city.example.gov",
                "303-555-0199",
                "742 Evergreen Terrace",
            ):
                self.assertNotIn(secret_val, exported_text)
                self.assertNotIn(secret_val, state_text)
                self.assertNotIn(secret_val, rev_text)

            # Local private sidecar is stored strictly separately
            priv = store.load_local_private("pcard-privacy-test")
            self.assertIsNotNone(priv)
            assert priv is not None
            self.assertFalse(priv["shareable"])
            self.assertTrue(priv["local_private_only"])
            self.assertEqual(len(priv["extracted_fields"]), 9)


if __name__ == "__main__":
    unittest.main()
