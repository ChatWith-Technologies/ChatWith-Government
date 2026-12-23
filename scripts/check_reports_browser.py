"""Private guided investigation browser smoke test with synthetic evidence."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_lead_watches import new_roll

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    leads_fixture(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.wait_for_load_state("networkidle")
        page.click("#caseLeads")
        lead = (
            page.locator("#leadList .leadCard")
            .filter(has_text="Additional award funding")
            .first
        )
        lead.get_by_text("Investigate", exact=True).click()
        dialog = page.locator("#guide")
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("E01")
        dialog.get_by_text("Check explanations", exact=True).click()
        first = dialog.locator(".guideCheck").first
        first.get_by_text("E01", exact=True).click()
        expect(dialog.locator("li details").first).to_have_attribute("open", "")
        page.get_by_text("2 Checks", exact=True).click()
        first.locator("select").first.select_option("inconclusive")
        dialog.get_by_text("Prepare report").click()
        expect(dialog.get_by_role("alert")).to_contain_text("Add an evidence note")
        first.locator("select").last.select_option("0")
        first.locator("textarea").fill("Verify terms <test>")
        dialog.get_by_text("Prepare report").click()
        expect(dialog.locator("pre")).to_contain_text("Verify terms <test>")
        dialog.get_by_text("Mark reviewed").click()
        expect(page.locator("#guideState")).to_contain_text("Reviewed by you")
        with page.expect_download() as file:
            dialog.get_by_text("Download report").click()
        report = Path(file.value.path()).read_text(encoding="utf8")
        assert "SOURCE RECORDS" in report and "Verify terms <test>" in report
        file.value.delete()
        page.keyboard.press("Escape")
        page.reload()
        page.set_viewport_size({"width": 375, "height": 812})
        page.click("#caseReports")
        page.locator("#reportList button").first.click()
        expect(dialog.locator("pre")).to_contain_text("Reviewed by you")
        for label in ("3 Report", "1 Records", "2 Checks"):
            dialog.get_by_text(label, exact=True).click()
            assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+1"), label
        first.locator("textarea").fill("Follow up")
        dialog.get_by_text("Save draft").click()
        expect(page.locator("#guideState")).to_contain_text("Private draft")
        dialog.get_by_text("Close", exact=True).click()
        expect(page.locator("#reportList")).to_contain_text("Draft")
        page.click("#caseBriefing")
        expect(page.locator("#briefBody")).to_contain_text("Starting point saved")
        new_roll(folder)
        page.click("#briefCheck")
        page.locator("#briefBody .investigate").first.click()
        expect(dialog).to_contain_text("Briefing from")
        dialog.get_by_text("3 Report", exact=True).click()
        expect(dialog.locator("pre")).to_contain_text("SOURCE RECORDS")
        assert not errors, errors
    browser.close()
print("Guided investigation, private download and mobile review passed.")
