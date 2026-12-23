"""Test local case files with a temporary synthetic graph and ledger."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from case_browser_support import local

from engine.tests.test_company_reviews import fixture


def save_to_case(page, action):
    page.click(action)
    expect(page.locator("#caseSave select")).to_have_value(case_id)
    page.click("#caseSave .primary")
    expect(page.locator("#caseSave")).to_be_hidden()
    expect(page.locator("#caseToast")).to_contain_text("Test case")


with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    fixture(folder)
    browser = pw.chromium.launch(
        headless=True, executable_path=os.getenv("CHROMIUM_PATH")
    )
    errors = []
    with local(folder, browser, errors) as page:
        page.click("#begin")
        page.fill("#caseName", "Test case")
        page.press("#caseName", "Enter")
        expect(page.locator("#title")).to_have_text("Test case")
        case_id = page.locator("#mapLink").get_attribute("href").split("=")[1]
        page.fill("#notes", "Check the <filing> next.")
        page.click("#saveNotes")
        expect(page.locator("#noteState")).to_contain_text("Saved")
        page.set_input_files(
            "#files",
            [
                {
                    "name": "memo.txt",
                    "mimeType": "text/plain",
                    "buffer": b"Public zebra record",
                },
                {
                    "name": "costs.csv",
                    "mimeType": "text/csv",
                    "buffer": b"cost,office\n5,Example\n",
                },
            ],
        )
        expect(page.locator("#docs .fileRow")).to_have_count(2)
        page.fill("#filterDocs", "zebra")
        expect(page.locator("#docs .fileRow")).to_have_count(1)
        page.click("#addCompany")
        page.fill("#term", "Example")
        expect(page.locator("#hits .line")).to_have_count(5)
        page.select_option("#source", "lobbying")
        page.fill("#term", "Example Company")
        page.locator("#hits button").filter(has_text="11:12").click()
        expect(page.locator("#searchDialog")).to_be_hidden()
        page.fill("#notes", "Check the <filing> next. Then check the date.")
        expect(page.locator("#noteState")).to_have_text("Unsaved changes")
        page.click("#company a")
        page.click("#branches")
        page.locator("#plot .record").filter(has_text="Sample").click()
        save_to_case(page, "#pin")
        page.click("#close")
        save_to_case(page, "#saveView")
        page.click("#caseHome")
        page.click("#reviewLink")
        expect(page.locator("#compare")).to_contain_text("Example")
        save_to_case(page, "#savePair")
        page.click("#caseHome")
        expect(page.locator("#connections .fileRow")).to_have_count(3)
    with local(folder, browser, errors) as page:
        expect(page.locator("#notes")).to_have_value(
            "Check the <filing> next. Then check the date."
        )
        expect(page.locator("#company")).to_contain_text("11:12")
        expect(page.locator("#connections")).to_contain_text("2025-03-04")
        expect(page.locator("#docs .fileRow")).to_have_count(2)
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        memo = page.locator("#docs .fileRow").filter(has_text="memo.txt")
        memo.get_by_text("Read text").click()
        expect(page.locator("#preview pre")).to_contain_text("zebra")
        page.press("#preview", "Escape")
        with page.expect_download() as saved:
            memo.get_by_text("Download").click()
        assert saved.value.path().read_bytes() == b"Public zebra record"
        page.click("#resume a")
        expect(page.locator("#branches")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#plot")).to_contain_text("Sample")
        page.click("#caseHome")
        page.get_by_role("link", name="Evidence", exact=True).click()
        expect(page.locator("#original")).to_have_attribute(
            "href", "https://docquery.fec.gov/gift/"
        )
        page.click("#caseHome")
        page.get_by_text("Review", exact=True).click()
        expect(page.locator("#compare")).to_contain_text("Example")
        page.click("#caseHome")
        page.click("#newCase")
        page.fill("#caseName", "Separate")
        page.click("#confirmName")
        expect(page.locator("#title")).to_have_text("Separate")
        expect(page.locator("#docs .fileRow")).to_have_count(0)
        expect(page.locator("#notes")).to_have_value("")
        page.locator("#list button").filter(has_text="Test case").click()
        expect(page.locator("#docs .fileRow")).to_have_count(2)
        page.locator("#docs .remove").first.click()
        page.click("#remove")
        expect(page.locator("#docs .fileRow")).to_have_count(1)
    browser.close()
    assert not errors, errors
print("Private case restart, graph, reviews, documents and phone layout passed.")
