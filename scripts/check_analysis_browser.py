"""Full review with the installed offline reader and fictional evidence."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from case_browser_support import local

from app.evidence_passages import compare
from engine.tests.test_report_collection import example


def offline_scopes(directory):
    examples = [
        (
            "The invoice for project 123 was $300.",
            "The invoice for project 456 was $800.",
            False,
        ),
        (
            "The amount for project 123 was $300.",
            "The amount for project 123 was $800.",
            True,
        ),
        (
            "Revenue rose 10% in Q1.",
            "Revenue rose 10% in ad-supported segments in Q1.",
            False,
        ),
        ("The fee in 2025 was $200.", "The fee in 2026 was $300.", False),
        ("The project ended May 1.", "The project ended July 1.", True),
    ]
    for first, second, expected in examples:
        docs = [
            {"text": value, "source": str(i), "anchors": ["case"]}
            for i, value in enumerate((first, second))
        ]
        conflicts, _ = compare(directory / "evidence-reader", docs, {}, [])
        assert bool(conflicts) == expected, (first, second)
    print("Local reader agreement, conflict and scope checks passed.")


def check(directory, screens):
    offline_scopes(directory)
    with tempfile.TemporaryDirectory(dir=directory) as tmp, sync_playwright() as pw:
        root = Path(tmp)
        example(root)
        reader_src = directory / "evidence-reader"
        if reader_src.is_dir() and not (root / "evidence-reader").exists():
            os.symlink(reader_src, root / "evidence-reader", target_is_directory=True)
        errors = []
        browser = pw.chromium.launch(
            headless=True, executable_path=os.environ.get("CHROMIUM_PATH")
        )
        with local(root, browser, errors) as page:
            page.set_default_timeout(12000)
            page.wait_for_load_state("networkidle")
            page.click("#caseLeads")
            page.locator("#leadList .leadCard").filter(
                has_text="Lobbying report before a vote"
            ).first.get_by_text("Investigate", exact=True).click()
            dialog = page.locator("#guide")
            panel = dialog.locator(".analysis")
            expect(panel).to_be_visible()
            expect(panel).to_contain_text("A bill mention leaves the position open")
            dialog.get_by_text("Review this check", exact=True).click()
            expect(dialog.locator(".guideCheck[open] summary").first).to_be_focused()
            dialog.get_by_text("1 Records", exact=True).click()
            with page.expect_file_chooser() as pick:
                panel.get_by_text("Add files", exact=True).click()
            pick.value.set_files(
                [
                    {
                        "name": name + ".txt",
                        "mimeType": "text/plain",
                        "buffer": ("Example Company " + word + " H.R. 1.").encode(),
                    }
                    for name, word in (
                        ("Statement", "supported"),
                        ("Minutes", "opposed"),
                    )
                ]
            )
            expect(panel).to_contain_text("Two passages may disagree", timeout=12000)
            dialog.get_by_text("Compare passages", exact=True).click()
            pairs = panel.locator(".comparePassages")
            expect(pairs.locator("blockquote")).to_have_count(2)
            expect(pairs).to_contain_text("supported")
            expect(pairs).to_contain_text("opposed")
            if screens:
                page.screenshot(path=str(directory / "desk18.png"))
            page.set_viewport_size({"width": 375, "height": 812})
            assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+1")
            panel.locator(".firstCheck").scroll_into_view_if_needed()
            if screens:
                page.screenshot(path=str(directory / "phone18.png"))
            panel.locator(".explanationTests summary").click()
            expect(panel.locator(".testClaim").first).to_contain_text(
                "Possible support"
            )
            expect(panel.locator(".testClaim").last).to_contain_text("Possible support")
            pairs.get_by_text("Cite in my review", exact=True).first.click()
            group = dialog.locator(".guideCheck").first
            assert group.locator("input").input_value().startswith("Extracted text")
            group.locator("select").first.select_option("inconclusive")
            group.locator("textarea").fill("Check if the position changed.")
            dialog.get_by_text("Prepare report", exact=True).click()
            preview = dialog.locator("pre")
            expect(preview).to_contain_text("Possible disagreement")
            expect(preview).to_contain_text("Check if the position changed.")
            dialog.get_by_text("Mark reviewed").click()
            expect(preview).to_contain_text("Reviewed by you")
            with page.expect_download() as file:
                dialog.get_by_text("Download report").click()
            text = Path(file.value.path()).read_text(encoding="utf8")
            assert (
                "Statement.txt" in text
                and "Minutes.txt" in text
                and "Extracted text" in text
            )
            file.value.delete()
            page.keyboard.press("Escape")
            page.reload()
            page.click("#caseReports")
            page.locator("#reportList button").first.click()
            expect(dialog.locator("pre")).to_contain_text("Reviewed by you")
            page.keyboard.press("Escape")
            page.click("#caseOverview")
            page.click("#analyzeFiles")
            expect(panel).to_contain_text("Two passages may disagree")
            dialog.get_by_text("Compare passages", exact=True).click()
            expect(panel.locator(".pairs blockquote")).to_have_count(2)
            dialog.get_by_text("3 Report", exact=True).click()
            expect(preview).to_contain_text("Document review")
            assert "SOURCE RECORDS" not in preview.inner_text()
            assert not errors, errors
        browser.close()
    print(
        "Offline document conflict, hypotheses, cite, export, phone, and reopening passed."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--screens", action="store_true")
    args = parser.parse_args()
    check(args.directory.resolve(), args.screens)
