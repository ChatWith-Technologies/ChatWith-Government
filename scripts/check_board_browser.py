"""Test the local case timeline, findings and citation controls after restart."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from app.case_files import CaseFiles
from engine.tests.test_company_reviews import B, fixture

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    fixture(folder)
    api = CaseFiles(folder)
    cid = api.respond({"action": "create", "name": "Example investigation"})["id"]
    api.respond({"action": "save", "case": cid, "kind": "company", "id": B})
    api.respond(
        {
            "action": "save",
            "case": cid,
            "kind": "pin",
            "id": "member:one",
            "peer": "pac:C123",
            "relation": "gift",
        }
    )
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.getenv("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.wait_for_load_state("networkidle")
        page.set_input_files(
            "#files",
            {
                "name": "Letter.txt",
                "mimeType": "text/plain",
                "buffer": b"Example correspondence.",
            },
        )
        expect(page.locator("#docs")).to_contain_text("Letter.txt")
        page.press("#caseTimeline", "Enter")
        expect(page.locator(".event")).to_have_count(2)
        expect(page.locator(".eventTime").first).to_contain_text("2025-03-04")
        expect(page.locator(".eventTime").last).to_contain_text("Review")
        page.select_option("#order", "new")
        expect(page.locator(".eventTime").first).to_contain_text("2026-01-02")
        page.locator("#events summary").first.click()
        expect(
            page.locator("#events .event").first.locator("a").first
        ).to_have_attribute("href", "https://www.fec.gov/committee/")
        page.get_by_text("Pin record", exact=True).click()
        expect(page.locator("#eventCount")).to_contain_text("Record pinned")
        page.locator("#events button").first.click()
        page.fill("#findingTitle", "Check the committee filing")
        page.fill("#findingDate", "2025 first quarter")
        page.fill("#findingNotes", "Compare the names. <b>Draft</b>")
        page.select_option("#findingStatus", "checked")
        source = page.locator("#citations section").filter(has_text="Letter.txt")
        source.locator("input[type=checkbox]").check()
        source.locator("select").select_option("challenges")
        source.locator("input:not([type=checkbox])").fill("Page 2, paragraph 3")
        page.click("#saveFinding")
        expect(page.locator(".finding")).to_have_count(1)
        expect(page.locator(".finding summary")).to_have_count(2)
        expect(page.locator(".finding b")).to_have_count(0)
        expect(page.locator(".finding")).to_contain_text("Checked by me")
        page.click("#newFinding")
        page.fill("#findingTitle", "When was the letter sent?")
        page.select_option("#findingStatus", "question")
        page.click("#saveFinding")
        expect(page.locator(".finding")).to_have_count(2)
        page.click("#caseTimeline")
        page.fill("#fromDay", "2025-03-15")
        page.fill("#toDay", "2025-03-16")
        expect(page.locator(".event")).to_have_count(1)
        expect(page.locator(".eventTime")).to_contain_text("2025 first quarter")
        page.click("#resetEvents")
        expect(page.locator(".eventTime").last).to_contain_text("Date unknown")
        page.select_option("#eventType", "pinned")
        expect(page.locator(".event")).to_have_count(2)
        page.fill("#eventSearch", "Example PAC")
        page.get_by_role(
            "button", name="Check the committee filing", exact=True
        ).click()
        expect(page.locator(".finding")).to_have_count(1)
    with local(folder, browser, errors) as page:
        page.set_viewport_size({"width": 375, "height": 812})
        page.click("#caseBoard")
        expect(page.locator(".finding")).to_have_count(2)
        page.fill("#findText", "paragraph 3")
        expect(page.locator(".finding")).to_have_count(1)
        citation = page.locator(".finding details").filter(has_text="Letter.txt")
        citation.locator("summary").click()
        expect(citation).to_contain_text("Page 2, paragraph 3")
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        citation.get_by_text("Read text").click()
        expect(page.locator("#preview")).to_contain_text("correspondence")
        page.press("#preview", "Escape")
        page.get_by_text("Edit finding", exact=True).click()
        page.fill("#findingTitle", "Rechecked the filing")
        page.click("#saveFinding")
        expect(page.locator("#findings")).to_contain_text("Rechecked")
        page.click("#caseTimeline")
        expect(page.locator(".event")).to_have_count(4)
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        page.click("#caseOverview")
        page.locator("#docs .remove").click()
        page.click("#remove")
        expect(page.locator("#confirm [role=alert]")).to_contain_text("cited")
        page.press("#confirm", "Escape")
        page.click("#newCase")
        page.fill("#caseName", "Separate")
        page.click("#confirmName")
        expect(page.locator("#title")).to_have_text("Separate")
        page.click("#caseBoard")
        expect(page.locator("#boardCount")).to_contain_text("0 of 0")
        expect(page.locator(".finding")).to_have_count(0)
    assert not errors, errors
    browser.close()
print("Offline case timeline, citations, date ranges, edits, restart and phone passed.")
