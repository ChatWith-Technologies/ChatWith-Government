"""Playwright Chromium smoke test for the zero-SQLite Live Public API workstation."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.server import create_server
from engine.tests.test_oss_unified_workstation import _make_mock_live_api


def main() -> int:
    mock_srv, mock_t, mock_base, _ = _make_mock_live_api()
    errors: list[str] = []
    with tempfile.TemporaryDirectory() as td, sync_playwright() as pw:
        srv, _ = create_server(
            host="127.0.0.1",
            port=0,
            data_dir=Path(td) / "empty_workspace",
            allow_demo=False,
            api_base_url=mock_base,
            api_key="",
            _allow_loopback_for_tests=True,
            _allow_insecure_http_auth_for_tests=True,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        browser = pw.chromium.launch(
            headless=True,
            executable_path=os.getenv("CHROMIUM_PATH"),
        )
        try:
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on(
                "console",
                lambda m: errors.append(f"console.{m.type}: {m.text}")
                if m.type == "error"
                else None,
            )

            # 1. / home workbench: zero fictional demo banners + 4-action Commons drawer works
            page.goto(base + "/")
            body_text = page.locator("body").inner_text()
            assert "Cascade" not in body_text and "Northstar" not in body_text
            expect(page.locator("#api-tier-pill")).to_contain_text("Free tier")
            page.click('[data-panel="watches"]')
            page.fill("#commons-source-url", "https://data.colorado.gov/d/66zf-qjdd")
            page.fill("#commons-source-name", "Denver Open P-Card Portal")
            page.fill("#commons-agency", "City and County of Denver")
            page.fill(
                "#commons-summary",
                "Public-domain municipal purchasing card transactions dataset.",
            )
            page.click("#commons-submit-btn")
            expect(page.locator("#commons-status")).to_contain_text(
                "automatically_checked"
            )
            expect(page.locator("#commons-queue-list")).to_contain_text(
                "automatically_checked"
            )

            # 2. /explore: zero connections.sqlite -> live search -> depth=2 upgrade banner -> connect key -> depth=2 succeeds
            page.goto(base + "/explore")
            expect(page.locator("#size")).to_contain_text("Free tier (1-hop)")
            page.fill("#query", "119-hr-1968")
            page.click("#lookup button.primary")
            page.locator("#matches button").first.click()
            expect(page.locator("#name")).to_contain_text("119-HR-1968")

            # Free tier requesting depth=2 displays calm upgrade banner
            page.select_option("#depth", "2")
            expect(page.locator("#upgradeBanner")).to_be_visible()
            expect(page.locator("#upgradeText")).to_contain_text(
                "chatwithcongress.com/developers"
            )

            # Connect synthetic key locally via dialog; raw key never appears in DOM
            syn_key = "cwb_" + "live_" + "pwCheck9988"
            page.click("#openApiKey")
            page.fill("#apiKeyInput", syn_key)
            page.click('#apiKeyForm button[type="submit"]')
            expect(page.locator("#apiTierBtn")).to_contain_text("API key configured")
            assert syn_key not in page.content()

            # Depth=2 returns hop-2 neighbor THE BOEING COMPANY PAC with explicit intermediate BOEING COMPANY
            page.select_option("#depth", "2")
            expect(page.locator("#plot")).to_contain_text("THE BOEING COMPANY PAC")
            expect(page.locator("#plot")).to_contain_text("via BOEING COMPANY")
            # Click hop-2 PAC node -> Evidence drawer shows 2-hop path & Pin path -> save to case!
            page.locator("#plot button.node").filter(has_text="THE BOEING COMPANY PAC").click()
            expect(page.locator("#evidence")).to_be_visible()
            expect(page.locator("#claim")).to_contain_text("BOEING COMPANY")
            expect(page.locator("#limit")).to_contain_text("Not a direct link")
            expect(page.locator("#pin")).to_have_text("Pin path")
            page.click("#pin")
            page.fill("#caseSave input:visible", "Live Path Case")
            page.click("#caseSave .primary")
            expect(page.locator("#caseSave")).to_be_hidden()

            # 3. /companies: live lookup with zero company-reviews.sqlite
            page.goto(base + "/companies")
            expect(page.locator("#liveLookup")).to_be_visible()
            page.fill("#liveQuery", "Boeing")
            page.click("#liveSearchBtn")
            expect(page.locator("#liveResults")).to_contain_text("BOEING COMPANY")

            # 4. /cases: zero connections.sqlite -> verify saved 2-hop path preserves BOEING COMPANY -> board context-only citation -> upload doc -> mobile
            page.goto(base + "/cases")
            expect(page.locator("#recordStatus")).to_contain_text("Live public API")
            expect(page.locator("#title")).to_have_text("Live Path Case")
            conns_text = page.locator("#connections").inner_text()
            assert "BOEING COMPANY" in conns_text
            assert "Not a direct link" in conns_text
            assert "119-HR-1968 · THE BOEING COMPANY PAC" not in conns_text

            # Verify Evidence Board shows saved 2-hop path citation locked strictly to "context" role!
            page.click("#caseBoard")
            page.click("#newFinding")
            path_row = page.locator("#citations section").filter(has_text="2-hop path (context only)")
            expect(path_row).to_have_count(1)
            path_row.locator('input[type="checkbox"]').check()
            role_options = path_row.locator("select option").evaluate_all("els => els.map(e => e.value)")
            assert role_options == ["context"], f"Expected context-only role for path, got {role_options}"
            page.fill("#findingTitle", "Path context check")
            page.select_option("#findingStatus", "draft")
            page.click("#saveFinding")
            expect(page.locator("#compose")).to_be_hidden()
            expect(page.locator("#findings")).to_contain_text("Path context check")
            expect(page.locator("#findings")).to_contain_text("2-hop path (context only)")

            # Return to overview for local document upload + mobile layout check
            page.click("#caseOverview")
            expect(page.locator("#overview")).to_be_visible()
            expect(page.locator("#files")).to_be_enabled()
            page.set_input_files(
                "#files",
                [
                    {
                        "name": "notes.txt",
                        "mimeType": "text/plain",
                        "buffer": b"Local private notes",
                    }
                ],
            )
            expect(page.locator("#docs .fileRow")).to_have_count(1)
            page.set_viewport_size({"width": 375, "height": 812})
            assert page.evaluate("document.body.scrollWidth <= innerWidth")
        finally:
            browser.close()
            srv.shutdown()
            srv.server_close()
            t.join(timeout=3)
            mock_srv.shutdown()
            mock_srv.server_close()
            mock_t.join(timeout=3)
    assert not errors, errors
    print(
        "Live zero-SQLite workstation, API tier upgrade banner, Commons drawer, and mobile layout passed."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
