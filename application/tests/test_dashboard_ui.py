from .test_ui import app_url, browser, page, pytestmark  # noqa: F401 - shared fixtures


def test_missing_data_is_explained_without_a_chart(page):  # noqa: F811
    page.fill("#question", "Carbon emissions per region")
    page.click("#sendBtn")
    page.wait_for_selector("[data-plan='unavailable']")
    assert page.locator(".dash").count() == 0
    assert not page.errors


def test_roles_change_the_suggested_questions(page):  # noqa: F811
    page.get_by_role("button", name="Engineering", exact=True).click()
    assert page.locator("#starterSuggestions button").first.inner_text().endswith("Open the Engineering dashboard")
    assert page.locator("#starterSuggestions button").nth(1).inner_text().startswith("EC2 cost")
    assert page.get_by_role("button", name="Engineering", exact=True).get_attribute("aria-pressed") == "true"
    assert not page.errors
