"""Private automated evidence browser smoke test with synthetic evidence."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from app.case_brief import compare_cases
from engine.tests.test_report_collection import amend, example

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    api, cid = example(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.wait_for_load_state("networkidle")
        page.click("#caseLeads")
        page.locator("#leadList .leadCard").filter(
            has_text="Lobbying report before a vote"
        ).first.get_by_text("Investigate", exact=True).click()
        dialog = page.locator("#guide")
        panel = dialog.locator(".collected")
        expect(panel).to_contain_text("1 record")
        panel.locator("summary").first.click()
        expect(panel.locator("blockquote")).to_contain_text("Public works")
        dialog.get_by_text("2 Checks", exact=True).click()
        check = dialog.locator(".guideCheck").first
        check.get_by_text("S01", exact=True).click()
        expect(panel.locator("blockquote")).to_be_visible()
        dialog.get_by_text("2 Checks", exact=True).click()
        check.locator("select").first.select_option("inconclusive")
        choices = check.locator("select").last
        choices.select_option(label="S01 · Lobbying filing")
        check.locator("textarea").fill("Verify the filing")
        dialog.get_by_text("Prepare report").click()
        expect(dialog.locator("pre")).to_contain_text("Verify the filing")
        dialog.get_by_text("Mark reviewed").click()
        expect(page.locator("#guideState")).to_contain_text("Reviewed by you")
        page.keyboard.press("Escape")
        amend(folder)
        assert compare_cases(api) == 0
        page.set_viewport_size({"width": 375, "height": 812})
        page.click("#morningOpen")
        page.locator(".reportUpdates button").first.click()
        expect(page.locator("#reportList")).to_contain_text("Evidence updated")
        page.locator("#reportList button").first.click()
        expect(panel).to_contain_text("Evidence changed")
        panel.get_by_text("Check again", exact=True).click()
        expect(page.locator("#guideState")).to_contain_text("No evidence changes")
        panel.get_by_text("S02 · Possible related lobbying amendment").click()
        expect(panel).to_contain_text("300 → 450")
        assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+1")
        dialog.get_by_text("3 Report", exact=True).click()
        with page.expect_download() as file:
            dialog.get_by_text("Download report").click()
        text = Path(file.value.path()).read_text(encoding="utf8")
        assert (
            "ADDITIONAL EVIDENCE" in text
            and "corrected summary" in text
            and "Verify the filing" in text
        )
        file.value.delete()
        assert not errors, errors
    browser.close()
print(
    "Offline evidence collection, daily comparison, citations, mobile and export passed."
)
