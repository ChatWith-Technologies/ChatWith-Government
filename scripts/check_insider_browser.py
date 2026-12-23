"""Test the local company history in two separate local cases."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_insider_history import sample

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    sample(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.click("#caseHistory")
        page.select_option("#historySource", "trade")
        expect(page.locator(".historyItem")).to_have_count(3)
        page.select_option("#historyMode", "derivatives")
        expect(page.locator(".historyItem")).to_have_count(1)
        expect(page.locator(".positionStrip")).to_contain_text("120 underlying shares")
        page.select_option("#historyMode", "amended")
        expect(page.locator(".historyItem")).to_have_count(1)
        page.get_by_role("button", name="Follow holding").press("Enter")
        expect(page.locator("#holdingTrack")).to_contain_text("Sample Reporter")
        expect(page.locator(".historyItem")).to_have_count(3)
        expect(page.locator(".historyItem").first).to_contain_text("2,000 shares")
        expect(page.locator(".historyItem").last).to_contain_text("Amended report")
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator(".historyItem summary").last.click()
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        page.click("#leaveTrack")
        expect(page.locator(".historyItem")).to_have_count(1)
        expect(page.locator("#historyMode")).to_have_value("amended")
        page.get_by_role("button", name="Pin record").click()
        page.get_by_role("button", name="View pin").click()
        expect(page.locator("#events")).to_contain_text("11.125 shares")
        page.click("#caseOverview")
        page.click("#newCase")
        page.fill("#caseName", "Other")
        page.click("#confirmName")
        expect(page.locator("#title")).to_have_text("Other")
        expect(page.locator("#holdingTrack h4")).to_be_empty()
    assert not errors, errors
    browser.close()
print(
    "Position history, amendments, source details, return, pin and phone checks passed."
)
