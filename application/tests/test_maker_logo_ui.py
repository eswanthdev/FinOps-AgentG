"""The Gradient M logo at the foot of the sidebar: one version for light, one for dark, never both."""
import os

from tests.test_ui import app_url, browser, chrome, page, playwright  # noqa: F401 - fixtures


def visible_logos(page):
    return page.evaluate("""() => [...document.querySelectorAll('.maker-logo')]
        .filter(img => img.offsetParent !== null && img.complete && img.naturalWidth > 0)
        .map(img => img.getAttribute('src'))""")


def test_logo_shows_once_in_each_theme(page, app_url):  # noqa: F811
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.emulate_media(color_scheme="light")
    assert visible_logos(page) == ["/static/gradientm.png"]
    assert page.locator(".maker").inner_text().strip() == "Built by"
    page.emulate_media(color_scheme="dark")
    assert visible_logos(page) == ["/static/gradientm-dark.png"]
    box = page.locator(".maker").bounding_box()
    side = page.locator("#sidebar").bounding_box()
    assert box["x"] + box["width"] <= side["x"] + side["width"]  # stays inside the sidebar
    if os.environ.get("SHOTS"):
        for name, width in (("wide", 1440), ("phone", 390)):
            page.set_viewport_size({"width": width, "height": 900})
            if width < 900:
                page.locator("#menuBtn").click()
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                page.wait_for_timeout(500)
                page.screenshot(path=f"{os.environ['SHOTS']}/maker-{name}-{scheme}.png")
