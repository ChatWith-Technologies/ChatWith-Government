"""Offline UI check. Requires Python Playwright with Chromium installed."""
import os
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.server import create_server
from graph.explorer import build_index


def check(page, origin):
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("request", lambda r: None if r.url.startswith(origin + "/") else problems.append("external request"))
    page.goto(origin + "/explore")
    page.locator("#query").fill("Example Client")
    page.locator("#query").press("Enter")
    page.locator("#matches button").first.click()
    page.locator("#branches").click()
    opened = page.locator(".opened")
    expect(opened).to_have_count(2)
    page.locator(".limbs .limbs .split").first.press("Enter")
    expect(opened).to_have_count(3)
    page.locator(".limbs .limbs .limbs .record").first.click()
    expect(page.locator("#claim")).to_contain_text("Committee 0")
    expect(page.locator("#original")).to_have_attribute("href", "https://www.congress.gov/seat")
    page.keyboard.press("Escape")
    expect(page.locator(".record:focus")).to_have_count(1)
    page.locator(".moreKids").first.click()
    expect(page.locator(".limbs .limbs .record")).to_have_count(10)
    page.locator("#next").click()
    expect(page.locator("#count")).to_contain_text("9")
    page.locator("#within").fill("missing")
    expect(page.locator("#count")).to_contain_text("No connections")
    expect(opened).to_have_count(3)
    page.locator(".split[aria-expanded=true]").first.click()
    expect(opened).to_have_count(1)
    page.locator("#map").click()
    page.locator("#branches").click()
    expect(opened).to_have_count(1)
    page.set_viewport_size({"width":375,"height":812})
    page.locator(".limbs .limbs .record").first.click()
    expect(page.locator("#claim")).to_be_visible()
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    page.locator("#close").click()
    page.locator("#collapse").click()
    expect(opened).to_have_count(0)
    assert not problems, problems


def main():
    nodes = [("lobbying:0","lobbying","Example Client")]
    edges = []

    def link(a,b,rel):
        edges.append((a,b,rel,"2026-01-01","https://www.congress.gov/"+rel))

    # Synthetic topology only. No local data or agency access.
    for i in range(10):
        pac = f"pac:{i}"
        nodes.append((pac,"pac",f"Group {i}"))
        link("lobbying:0",pac,"link")
        for j in range(7):
            member = f"member:{i}-{j}"
            nodes.append((member,"member",f"Member {i}-{j}"))
            link(pac,member,"gift")
        committee = f"committee:{i}"
        nodes.append((committee,"committee",f"Committee {i}"))
        link(f"member:{i}-0",committee,"seat")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        build_index(Path(tmp)/"connections.sqlite",nodes,edges)
        server,_ = create_server(host="127.0.0.1",port=0,data_dir=Path(tmp))
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            browser = pw.chromium.launch(headless=True, executable_path=os.getenv("CHROMIUM_PATH"))
            check(browser.new_page(),f"http://127.0.0.1:{server.server_port}")
            browser.close()
        finally:
            server.shutdown()
            server.server_close()
    print("Offline branch navigation passed.")


if __name__ == "__main__":
    main()
