"""A cloud's AI bill and AI recommendations are pages of the AI providers workspace (owner's decision, 2 January 2027)."""


def open_ai_cloud(page, cloud="aws", part="visualize"):
    """From a cloud's workspace to that cloud's page of the AI providers workspace. Returns what the page drew."""
    page.evaluate("([c, p]) => window.CostLensWorkspaces.openAi(c, p)", [cloud, part])
    page.locator(f'#k8sNav [data-ai="{cloud}"].active').wait_for()
    return page.locator("#aiWorkspacePage .ai-cloud-body")
