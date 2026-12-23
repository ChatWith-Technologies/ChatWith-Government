"""Test the local company history in two separate local cases."""

import os
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_company_activity import combined

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    combined(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        # The workspace is visible before its document list arrives.
        def slow_documents(route):
            if route.request.post_data_json.get("action") == "documents":
                time.sleep(0.35)
            route.continue_()

        page.wait_for_load_state("networkidle")
        page.route("**/api/local/cases", slow_documents)
        page.reload()
        page.click("#caseActivity")
        page.unroute("**/api/local/cases", slow_documents)
        expect(page.locator(".activityItem")).to_have_count(8)
        page.locator("#activitySources .insider").press("Enter")
        expect(page.locator(".activityItem")).to_have_count(4)
        page.locator(".activityItem.ptr").get_by_role(
            "button", name="Same member"
        ).click()
        expect(page.locator(".activityItem")).to_have_count(2)
        expect(page.locator("#activityFocus")).to_contain_text("Sample member")
        page.uncheck("#activityLeads")
        expect(page.locator(".activityItem")).to_have_count(1)
        page.check("#activityLeads")
        page.locator(".activityItem.ptr").get_by_role(
            "button", name="30 days either side"
        ).click()
        expect(page.locator(".activityItem")).to_have_count(8)
        expect(page.locator("#activityFrom")).to_have_value("2025-12-07")
        expect(page.locator("#activityTo")).to_have_value("2026-02-05")
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator(".activityItem.ptr summary").press("Enter")
        expect(page.locator(".activityItem.ptr")).to_contain_text("Spouse")
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        page.locator(".activityItem.ptr").get_by_role(
            "button", name="Pin record"
        ).click()
        page.locator(".activityItem.ptr").get_by_role("button", name="View pin").click()
        page.wait_for_selector("#events .receiptList")
        page.locator("#events button").first.click()
        expect(page.locator("#citations select option")).to_have_count(1)
        expect(page.locator("#citations select")).to_have_value("context")
        page.fill("#findingTitle", "Review the original")
        page.select_option("#findingStatus", "draft")
        page.click("#saveFinding")
        expect(page.locator(".finding")).to_have_count(1)
        page.click("#caseActivity")
        page.click("#activityReset")
        page.select_option("#activityCompany", "sec:123")
        expect(page.locator(".activityItem")).to_have_count(5)
        page.click("#activityAdd")
        page.select_option("#source", "recipient")
        page.fill("#term", "Example")
        page.locator("#hits .line").first.click()
        expect(page.locator(".activityItem")).to_have_count(8)
        page.click("#newCase")
        page.fill("#caseName", "Another")
        page.click("#confirmName")
        expect(page.locator("#title")).to_have_text("Another")
        page.click("#caseActivity")
        expect(page.locator("#activityCount")).to_contain_text("Save a company")
        expect(page.locator("#activityRows")).to_be_empty()
        expect(page.locator("#activityScope div")).to_be_empty()
    assert not errors, errors
    browser.close()
print(
    "Five activity sources, same member, date window, comparison, citations and phone checks passed."
)
