import os
import shutil
import threading

import pytest

from costlens.server import serve

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect
chrome = os.environ.get("COSTLENS_CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
pytestmark = pytest.mark.skipif(not chrome, reason="no Chrome/Chromium binary found")


@pytest.fixture()
def app_url(tmp_path):
    httpd = serve(str(tmp_path / "ui.sqlite"), "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


@pytest.fixture()
def browser():
    with playwright.sync_playwright() as instance:
        browser_instance = instance.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        yield browser_instance
        browser_instance.close()


@pytest.fixture()
def page(browser, app_url):
    page_instance = browser.new_page(viewport={"width": 1300, "height": 900})
    page_instance.errors = []
    page_instance.on("pageerror", lambda error: page_instance.errors.append(str(error)))
    page_instance.on("console", lambda message: page_instance.errors.append(message.text) if message.type == "error" else None)
    page_instance.goto(app_url)
    page_instance.wait_for_selector(".data-card .dc-head")
    return page_instance
