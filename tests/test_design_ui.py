"""Navigation works with the keyboard, and the closed drawer on a phone is out of reach."""
import pytest

from .test_ui import app_url, browser, page, pytestmark  # noqa: F401 - shared fixtures


@pytest.mark.parametrize("width", [390, 820])
def test_mobile_navigation_is_keyboard_accessible_and_hidden_when_closed(page, width):  # noqa: F811
    page.set_viewport_size({"width": width, "height": 844})
    sidebar, menu = page.locator("#sidebar"), page.locator("#menuBtn")
    page.wait_for_timeout(100)
    assert sidebar.evaluate("e => e.inert")
    menu.click()
    page.wait_for_timeout(300)
    assert menu.get_attribute("aria-expanded") == "true" and not sidebar.evaluate("e => e.inert")
    page.locator("#newChat").focus()
    page.keyboard.press("Shift+Tab")
    assert sidebar.evaluate("e => e.contains(document.activeElement)")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    assert menu.evaluate("e => e === document.activeElement") and menu.get_attribute("aria-expanded") == "false"
    assert not page.errors


def test_every_module_has_an_icon_and_the_current_one_is_marked(page):  # noqa: F811
    assert page.locator(".nav-item").count() == page.locator(".nav-item .nav-icon").count()
    page.locator('.nav-item[data-view="dashboards"]').click()
    page.wait_for_timeout(100)
    assert page.locator('.nav-item[aria-current="page"]').all_inner_texts()[0].startswith("Saved dashboards")

