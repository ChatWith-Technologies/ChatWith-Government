"""Private daily briefing browser smoke test with synthetic evidence."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from engine.tests.test_case_leads import leads_fixture
from engine.tests.test_lead_watches import change, new_roll

with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder = Path(tmp)
    leads_fixture(folder)
    errors = []
    browser = pw.chromium.launch(
        headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
    )
    with local(folder, browser, errors) as page:
        page.click("#caseBriefing")
        body = page.locator("#briefBody")
        expect(body).to_contain_text("Starting point saved")
        new_roll(folder)
        change(
            folder,
            "history",
            "UPDATE event SET raw=json_set(raw,'$[8]','120.00') WHERE kind='action' AND amend=1",
        )
        page.click("#briefCheck")
        expect(body.locator(".leadCard")).to_have_count(5)
        expect(body.locator(".briefStats strong")).to_have_text(["2", "1", "2"])
        pair = body.locator(".leadCard").filter(has_text="Record changed")
        expect(pair).to_contain_text("Before")
        expect(pair).to_contain_text("$120")
        pair.get_by_text("Previous evidence", exact=False).first.press("Enter")
        pair.locator(".leadProof").last.locator(".sourceDetail summary").last.press(
            "Enter"
        )
        expect(pair.locator(".leadProof").last.locator("a").last).to_be_visible()
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        page.reload()
        page.click("#caseBriefing")
        expect(body.locator(".leadCard")).to_have_count(5)
        expect(body.get_by_text("No longer matched", exact=True).last).to_be_visible()
        page.click("#caseLeads")
        expect(page.locator("#leadList .leadCard")).to_have_count(4)
    browser.close()
    assert not errors, errors
    print(
        "Local daily briefing, prior evidence, day totals, phone, keyboard and restart passed."
    )
