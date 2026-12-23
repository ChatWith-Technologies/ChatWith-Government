"""Local watch creation, refreshed records and history comparisons."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_lead_watches import MEMBER, add_history, new_roll

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    leads_fixture(folder)
    add_history(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.click("#caseLeads")
        cards = page.locator(".leadCard")
        expect(cards).to_have_count(4)
        page.select_option("#leadPriority", "unusual")
        expect(cards).to_have_count(1)
        cards.locator(".leadHistory summary").press("Enter")
        expect(cards.locator(".leadHistory")).to_contain_text("Twice the median")
        expect(cards.locator("meter")).to_have_count(3)
        page.locator("#leadWatches>summary").press("Enter")
        page.select_option("#watchTarget", MEMBER)
        page.click("#watchAdd")
        expect(page.locator("#watchBadge")).to_contain_text("0 unseen")
        expect(page.locator(".watchRow")).to_contain_text("All 2 matches")
        new_roll(folder)
        page.reload()
        expect(page.locator("#caseAlerts")).to_contain_text("1 alert")
        page.click("#caseLeads")
        expect(page.locator("#watchBadge")).to_contain_text("1 unseen")
        page.select_option("#leadWindow", "7")
        expect(page.locator("#leadWindow")).to_be_enabled()
        page.check("#leadApproved")
        expect(page.locator("#leadApproved")).to_be_enabled()
        page.uncheck("#leadTicker")
        expect(page.locator("#leadTicker")).to_be_enabled()
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator("#leadWatches>summary").click()
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        page.locator(".watchRow").get_by_role("button", name="1 unseen").click()
        expect(cards).to_have_count(1)
        expect(cards).to_contain_text("2026-01-12")
        expect(page.locator("#leadWindow")).to_be_disabled()
        cards.get_by_role("button", name="Mark seen").click()
        expect(page.locator("#leadStatus")).to_contain_text("No unseen")
        expect(page.locator("#leadApproved")).not_to_be_checked()
        expect(page.locator("#leadTicker")).to_be_checked()
        page.get_by_role("button", name="Leave watch").click()
        expect(page.locator("#leadWindow")).to_be_enabled()
        expect(page.locator("#leadWindow")).to_have_value("7")
        expect(page.locator("#leadApproved")).to_be_checked()
        expect(page.locator("#leadTicker")).not_to_be_checked()
        page.reload()
        page.click("#caseLeads")
        expect(page.locator("#watchBadge")).to_contain_text("0 unseen")
        page.locator("#leadWatches>summary").click()
        page.get_by_role("button", name="Stop watching").click()
        page.get_by_role("button", name="Confirm stop").click()
        expect(page.locator("#watchBadge")).to_contain_text("Start a watch")
        expect(cards).to_have_count(4)
    browser.close()
    assert not errors, errors
    print(
        "Watch baseline, backfill alert, read state, history, phone, restart and removal passed."
    )
