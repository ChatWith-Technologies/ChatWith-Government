"""Morning briefing browser smoke test with synthetic evidence."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_morning import scenario

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    api, one, two = scenario(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.click("#morningOpen")
        box = page.locator("#morning")
        cards = box.locator(".morningItem")
        expect(cards).to_have_count(6)
        expect(box.locator(".morningCounts strong")).to_have_text(
            ["6", "2", "2", "2", "2"]
        )
        box.get_by_role("button", name="Unusual activity").press("Enter")
        expect(cards).to_have_count(2)
        cards.filter(has_text="Contract review").get_by_role("button").click()
        expect(page.locator("#title")).to_have_text("Contract review")
        expect(page.locator("#briefBody .leadProof[open]")).to_contain_text("$120")
        page.click("#briefCheck")
        expect(page.locator("#morningBack")).to_be_visible()
        page.click("#morningBack")
        expect(cards).to_have_count(2)
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        box.get_by_role("button", name="All changes").click()
        expect(cards).to_have_count(6)
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        api.respond({"case": two, "action": "prepareBriefing"})
        cards.filter(has_text="Contract review").get_by_role("button").click()
        expect(page.locator("#error")).to_contain_text("briefing changed")
        expect(page.locator("#briefBody .leadProof")).to_have_count(0)
        page.click("#morningBack")
        expect(cards).to_have_count(6)
        expect(box).to_be_visible()
        page.wait_for_url("**/cases#morning")
        page.reload()
        expect(cards).to_have_count(6)
    browser.close()
    assert not errors, errors
    print(
        "Morning briefing filters, exact case evidence, stale guard, phone and keyboard passed."
    )
