"""Loopback browser fixture shared by private investigation tests."""

import threading
from contextlib import contextmanager

from app.server import create_server


@contextmanager
def local(folder, browser, errors):
    server, _ = create_server(host="127.0.0.1", port=0, data_dir=folder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    page = browser.new_page(viewport={"width": 1320, "height": 900})
    page.set_default_timeout(4500)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "request",
        lambda r: None if r.url.startswith(base + "/") else errors.append("external"),
    )
    page.on("dialog", lambda d: (errors.append(d.type), d.accept()))
    try:
        page.goto(base + "/cases")
        yield page
    finally:
        page.close()
        server.shutdown()
        server.server_close()
