"""Review lead evidence and save an open question on the private board."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_case_leads import leads_fixture

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    leads_fixture(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.click("#caseLeads")
        cards = page.locator(".leadCard")
        expect(cards).to_have_count(4)
        page.select_option("#leadRule", "campaign")
        expect(cards).to_have_count(1)
        cards.locator(".leadProof>summary").press("Enter")
        expect(cards.locator(".leadEvent")).to_have_count(3)
        vote = cards.locator(".leadEvent").last
        vote.locator("summary").press("Enter")
        expect(vote).to_contain_text("Nay")
        expect(vote.locator("a")).to_have_attribute(
            "href", "https://clerk.house.gov/evs/test"
        )
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        cards.locator("textarea").fill("Read the amendment")
        cards.get_by_role("button", name="Dismiss").click()
        expect(cards).to_have_count(0)
        page.reload()
        page.click("#caseLeads")
        page.get_by_role("button", name="Dismissed 1").click()
        expect(cards.locator(".leadNote")).to_contain_text("Read the amendment")
        cards.locator(".leadProof>summary").click()
        cards.get_by_role("button", name="Reopen").click()
        page.get_by_role("button", name="New 4").click()
        expect(cards).to_have_count(4)
        page.select_option("#leadRule", "campaign")
        expect(cards).to_have_count(1)
        cards.locator(".leadProof>summary").click()
        cards.get_by_role("button", name="Save as board question").click()
        page.locator("#leadStatus button").click()
        expect(page.locator(".finding")).to_contain_text("Open question")
        expect(page.locator(".finding details")).to_have_count(3)
        page.click("#newCase")
        page.fill("#caseName", "Separate")
        page.click("#confirmName")
        expect(page.locator("#title")).to_have_text("Separate")
        page.click("#caseLeads")
        expect(cards).to_have_count(0)
        expect(page.locator("#leadStatus")).to_contain_text("Save a company")
        expect(page.locator("#leadStates")).to_be_empty()
    browser.close()
    assert not errors, errors
    print(
        "Private lead review, citations, restart, case isolation and phone checks passed."
    )
