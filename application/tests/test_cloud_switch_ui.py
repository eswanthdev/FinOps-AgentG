"""The AWS / Azure switch: Azure is its own workspace, and no AWS page shows while it is chosen."""
import os

from tests.test_ui import app_url, browser, chrome, page, playwright  # noqa: F401 - fixtures


def test_azure_is_a_separate_workspace_and_the_choice_is_kept(page, app_url):  # noqa: F811
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    switch = page.locator("#cloudSwitch")
    assert switch.get_by_role("button", name="AWS").get_attribute("aria-pressed") == "true"
    switch.get_by_role("button", name="Azure").click()
    page.locator("#azurePage", has_text="Not connected yet").wait_for()
    assert page.locator("#view-chat").is_hidden() and page.locator(".aws-nav").is_hidden() and page.locator("#dataCard").is_hidden()
    assert page.locator("#topbarKicker").inner_text() == "Azure" and page.locator("#azureNav").is_visible()
    page.evaluate("window.CostLens.showView('optimize')")  # an AWS page cannot open in the Azure workspace
    assert page.locator("#view-optimize").is_hidden() and page.locator("#view-azure").is_visible()
    page.reload()
    page.locator("#azurePage", has_text="Not connected yet").wait_for()
    for name, width in (("wide", 1440), ("phone", 390)):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(600)
        assert page.evaluate("document.querySelector('.topbar').scrollWidth <= document.querySelector('.topbar').clientWidth + 1")
        if os.environ.get("SHOTS"):
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                page.wait_for_timeout(600)
                page.screenshot(path=f"{os.environ['SHOTS']}/cloud-{name}-{scheme}.png")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="Back to AWS").click()
    page.locator("#view-chat").wait_for()
    assert page.locator(".aws-nav").is_visible() and page.locator("#azureNav").is_hidden()
    assert switch.get_by_role("button", name="AWS").get_attribute("aria-pressed") == "true"
