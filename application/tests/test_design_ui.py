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
    assert page.locator(".nav-item.active").count() == 1
    page.locator('.nav-item[data-view="dashboards"]').click()
    page.wait_for_timeout(100)
    assert page.locator('.nav-item[aria-current="page"]').all_inner_texts()[0].startswith("Saved dashboards")



def test_an_answer_shows_no_agent_panel_and_bold_figures_stay_text(page):
    page.evaluate("""() => { const host = document.createElement('div'); host.id = 'answer'; document.querySelector('#thread').appendChild(host);
        window.CostLensInvestigate.render(host, {message: 'Save **$10.00** <img src=x>', tokens: 5, input_tokens: 5, evidence_queries: [], status: 'ok',
            trace: [{event: 'handoff', agent: 'optimize', status: 'ok'}, {tool: 'list_opportunities', agent: 'optimize', status: 'ok', input: ''}],
            coordinator: {planned: ['optimize'], available: ['visualize', 'optimize', 'operate']}, agents: [{agent: 'optimize', status: 'ok'}]}); }""")
    text = page.locator("#answer").inner_text()
    assert "Routed to" not in text and "Coordinator" not in text and "skipped" not in text
    assert page.locator("#answer .inv-answer strong").inner_text() == "$10.00" and "<img src=x>" in text and "**" not in text
    assert page.locator("#answer img").count() == 0
