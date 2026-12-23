"""Gate 2 must catch each leak shape below. Samples are assembled at run time so this file
does not itself contain anything the scanners flag."""

import base64
import unittest

from scripts.check_public_gates import ROOT, gate2_secret_scan, load_leak_rules, scan_text

J = "".join
B64 = lambda s: base64.b64decode(s).decode("ascii")
FILLER = "Q7x" * 15  # 45 key-alphabet characters

LEAKS = {
    "anthropic key": J(["sk-", "ant-api03-", FILLER]),
    "openai project key": J(["sk-", "proj-", FILLER]),
    "github fine-grained token": J(["github_", "pat_", FILLER]),
    "stripe live key": J(["sk_", "live_", FILLER]),
    "slack bot token": J(["xo", "xb-", "1234-", FILLER]),
    "google api key": J(["AI", "za", FILLER[:35]]),
    "jwt": J(["ey", "J", FILLER, ".ey", "J", FILLER, ".", FILLER]),
    "postgres url with password": J(["postgresql://", "svc:", "hunter2hunter2", "@db.example.org/x"]),
    "10/8 address": J(["10.", "20.30.40"]),
    "172.16/12 address": J(["172.", "20.1.2"]),
    "tailscale ipv4": J(["100.", "101.2.3"]),
    "tailscale ipv6": J(["fd7a:", "115c:", "a1e0:", ":1"]),
    "tailnet name": J(["host.", "tail1234", ".ts.", "net"]),
    "private task path": J(["see .", "tasks/", "active/x.md"]),
    "owner approval": J(["owner-", "2026-11-11:x"]),
    "internal ticket": J(["S", "O-", "023"]),
    "private web app path": J(["src/", "lib/auth.ts"]),
    "private analysis path": J(["src/", "analysis/lobbying.ts"]),
    "private insight-agent path": J(["src/", "insight-agent/reviewer.ts"]),
    "private cross-source path": J(["src/", "congress-cross-source/run.ts"]),
    "private clients path": J(["src/", "clients/sec.ts"]),
    "private db loaders path": J(["scripts/", "db/loaders"]),
    "private infra repo 1": B64("Y2hhdHdpdGgtYnJpZGdl"),
    "private infra repo 2": B64("Y2hhdHdpdGgtaW5nZXN0aW9u"),
    "private infra host 1": B64("Y3diLWZ3"),
    "private infra host 2": B64("bmVvNGotcHJpbWFyeQ=="),
    "chatwith api key": J(["cwb_", "live_", FILLER[:16]]),
    "ssh root target": J(["root", "@db.internal"]),
}

CLEAN = [
    "postgresql://postgres:local_dev_only_password@127.0.0.1:54329/cwv2",
    "Version 1.10.2, bill 119-hr-3633, framework for agencies",
    "https://www.govinfo.gov/bulkdata/BILLSTATUS/119/hr",
]


class LeakRuleTests(unittest.TestCase):
    def setUp(self):
        self.rules, self.allow = load_leak_rules()

    def test_every_leak_shape_is_caught(self):
        for name, text in LEAKS.items():
            with self.subTest(name):
                self.assertTrue(scan_text("sample", text, self.rules, self.allow), name)

    def test_ordinary_text_passes(self):
        for text in CLEAN:
            with self.subTest(text):
                self.assertEqual(scan_text("sample", text, self.rules, self.allow), [])

    def test_gate2_scans_scanner_and_tests_with_zero_self_exclusions(self):
        # Verify scanner itself and test files pass Gate 2 with zero self-exclusion bypasses.
        for rel in ("scripts/check_public_gates.py", "engine/tests/test_local_setup.py", "engine/tests/test_leak_rules.py"):
            content = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(scan_text(rel, content, self.rules, self.allow), [], rel)
        self.assertEqual(gate2_secret_scan(ROOT), [])


if __name__ == "__main__":
    unittest.main()
