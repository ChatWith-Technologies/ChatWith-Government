"""Check local bill, member, calendar and vote paths."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_congress_activity import BILL, BIO, congress

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    congress(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.click("#caseActivity")
        expect(page.locator(".activityItem")).to_have_count(12)
        page.locator(".activityItem.lda select").select_option(BILL)
        expect(page.locator(".activityItem")).to_have_count(5)
        expect(page.locator(".activityItem.hearings")).to_contain_text("Canceled")
        page.select_option("#activityPerson", BIO)
        expect(page.locator(".activityItem")).to_have_count(1)
        expect(page.locator(".activityItem.votes")).to_contain_text("Nay")
        page.set_viewport_size({"width": 375, "height": 812})
        page.get_by_role("button", name="Clear bill").press("Enter")
        expect(page.locator(".activityItem.committees")).to_contain_text(
            "Roster observed"
        )
        page.select_option("#activityOnly", "hearings")
        expect(page.locator(".activityItem")).to_have_count(2)
        first = page.locator(".activityItem").first
        first.locator("summary").press("Enter")
        expect(first).to_contain_text("Date issued")
        expect(first).to_contain_text("2026-01-14")
        expect(first.locator("a")).to_have_attribute(
            "href", "https://www.govinfo.gov/test"
        )
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        first.get_by_role("button", name="Pin record").click()
        first.get_by_role("button", name="View pin").click()
        page.wait_for_selector("#events .receiptList")
        expect(page.locator("#events")).to_contain_text("Published hearing")
    browser.close()
    assert not errors, errors
    print("Private congressional timeline passed on desktop and phone.")
