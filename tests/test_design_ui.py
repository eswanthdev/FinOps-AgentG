"""Responsive shell accessibility with one lightweight local server and browser."""
import threading
from urllib.parse import urlsplit

import pytest

from costlens.server import serve
from costlens.store import connect
from tests.test_ui import CHROME, expect, pw, pytestmark


@pytest.fixture(scope="module")
def design_browser(tmp_path_factory):
    # Navigation needs the schema, not repeated billing delivery ingestion.
    db = tmp_path_factory.mktemp("design-shell") / "shell.sqlite"
    connect(db).close()
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("COSTLENS_BACKEND", "local")
        environment.setenv("COSTLENS_MODEL_PROVIDER", "")
        environment.setenv("COSTLENS_WORKFLOW_ENABLED", "true")
        environment.setenv("AWS_EC2_METADATA_DISABLED", "true")
        server = serve(str(db), "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with pw.sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                yield browser, f"http://127.0.0.1:{server.server_address[1]}"
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


@pytest.fixture()
def design_page(design_browser):
    browser, base = design_browser
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    context.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).hostname == "127.0.0.1" else route.abort())
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.wait_for_selector(".data-card .dc-head")
    try:
        yield page
        assert not errors
    finally:
        context.close()


@pytest.mark.parametrize("width", [390, 820])
def test_mobile_navigation_is_keyboard_accessible_and_hidden_when_closed(design_page, width):
    page = design_page
    page.set_viewport_size({"width": width, "height": 844})
    sidebar, menu = page.locator("#sidebar"), page.locator("#menuBtn")
    expect(sidebar).to_have_attribute("inert", "")
    expect(sidebar).not_to_be_in_viewport()
    menu.click()
    expect(menu).to_have_attribute("aria-expanded", "true")
    expect(page.locator('.nav-item[data-view="chat"]')).to_be_focused()
    page.locator("#newChat").focus()
    page.keyboard.press("Shift+Tab")
    assert sidebar.evaluate("e => e.contains(document.activeElement)")
    page.keyboard.press("Tab")
    expect(page.locator("#newChat")).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_be_focused()
    expect(menu).to_have_attribute("aria-expanded", "false")
    expect(sidebar).to_have_attribute("inert", "")
    menu.click()
    page.get_by_role("button", name="Architecture", exact=True).click()
    expect(page.get_by_role("heading", name="Architecture library", exact=True)).to_be_visible()
    expect(page.locator("#architectureNav")).to_have_attribute("aria-current", "page")
    expect(page.locator("#mainContent")).to_be_focused()
    expect(sidebar).not_to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_desktop_skip_link_and_current_navigation(design_page):
    page = design_page
    expect(page.locator("#sidebar")).to_be_in_viewport()
    expect(page.locator("#menuBtn")).to_be_hidden()
    page.locator(".skip-link").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#mainContent")).to_be_focused()
    page.get_by_role("button", name="Architecture", exact=True).click()
    expect(page.locator("#architectureNav")).to_have_attribute("aria-current", "page")
    expect(page.locator('.nav-item[aria-current="page"]')).to_have_count(1)
    page.get_by_role("tab", name="Company & products", exact=True).focus()
    page.keyboard.press("End")
    expect(page.get_by_role("tab", name="Discovered resources", exact=True)).to_be_focused()
    expect(page.get_by_role("heading", name="No resources in this view", exact=True)).to_be_visible()
