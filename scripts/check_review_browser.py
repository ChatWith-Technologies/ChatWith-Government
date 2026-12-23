"""Test local review workflow with a temporary synthetic graph and ledger."""
import os
import sys
import tempfile
import threading
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from app.server import create_server
from engine.tests.test_company_reviews import fixture


def run(browser,base):
    page=browser.new_page(viewport={"width":1320,"height":900})
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.on("request",lambda r:None if r.url.startswith(base+"/") else errors.append("external"))
    page.goto(base+"/companies")
    expect(page.locator("#pending b")).to_have_text("2")
    expect(page.locator("#compare")).to_contain_text("Political contributions")
    page.locator("#note").fill("Local <b>test</b>")
    page.locator("#yes").press("Enter")
    expect(page.locator("#approved b")).to_have_text("1")
    page.reload()
    page.locator("#approved").click()
    expect(page.locator("#status")).to_have_text("approved")
    page.locator("#log summary").click()
    expect(page.locator("#log ol")).to_contain_text("Local <b>test</b>")
    expect(page.locator("#log ol b")).to_have_count(0)
    with page.expect_popup() as popup:
        page.locator(".sources a").nth(1).click()
    graph=popup.value
    expect(graph.locator("#working button")).to_contain_text("Approved locally")
    graph.locator("#working button").click()
    expect(graph.locator("#type")).to_have_text("Lobbying client")
    graph.close()
    page.set_viewport_size({"width":375,"height":812})
    page.locator("#reopen").click()
    expect(page.locator("#pending b")).to_have_text("2")
    page.locator("#no").click()
    expect(page.locator("#rejected b")).to_have_text("1")
    page.locator("#rejected").click()
    expect(page.locator("#status")).to_have_text("rejected")
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    page.locator("#new").click()
    page.locator("#kind0").select_option("sec")
    for i,q in enumerate(("Example SEC","Example Company")):
        box=page.locator("#pickers section").nth(i)
        box.locator("input").fill(q)
        box.locator("button").first.click()
    page.locator("#add").click()
    expect(page.locator("#basis")).to_have_text("Manual comparison")
    expect(page.locator("#pending b")).to_have_text("2")
    assert not errors,errors


with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    folder=Path(tmp)
    fixture(folder)
    server,_=create_server(host="127.0.0.1",port=0,data_dir=folder)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        browser=pw.chromium.launch(headless=True,executable_path=os.getenv("CHROMIUM_PATH"))
        run(browser,f"http://127.0.0.1:{server.server_port}")
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print("Offline company review passed.")
