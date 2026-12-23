"""Test the local company history in two separate local cases."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_company_history import example

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    example(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.get_by_role("button", name="History", exact=True).click()
        expect(page.locator("#historyCompany")).to_have_value("sec:123")
        expect(page.locator("#historyCount")).to_contain_text("42 entries")
        page.click("#historyNext")
        expect(page.locator(".historyItem")).to_have_count(2)
        expect(page.locator("#historyNext")).to_be_disabled()
        page.uncheck("#historyLinked")
        expect(page.locator("#historyCount")).to_contain_text("41 entries")
        page.select_option("#historyMode", "amended")
        expect(page.locator(".historyItem")).to_have_count(1)
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator(".historyItem summary").press("Enter")
        expect(page.locator(".historyItem")).to_contain_text("0000000123-25-000000")
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        page.get_by_role("button", name="Pin record").press("Enter")
        page.get_by_role("button", name="View pin").click()
        page.wait_for_selector("#events .receiptList")
        page.locator("#events button").first.click()
        page.fill("#findingTitle", "A filing")
        page.click("#saveFinding")
        page.locator(".finding summary").first.click()
        expect(page.locator(".finding")).to_contain_text("0000000123-25-000000")
        page.click("#caseOverview")
        page.click("#newCase")
        page.fill("#caseName", "Other")
        page.click("#confirmName")
        expect(page.locator("#title")).to_have_text("Other")
        page.click("#caseHistory")
        expect(page.locator("#historyCount")).to_contain_text("Save a company")
        expect(page.locator("#historyCompany option")).to_have_count(1)
        expect(page.locator(".historyItem")).to_have_count(0)
    assert not errors, errors
    browser.close()
print(
    "Offline company history, paging, citations, keyboard, phone and case isolation passed."
)
