"""The owner's answer page in a real browser: its buttons post the answer (seen live on 29 December 2026: the page's
Content-Security-Policy blocked every form, so clicks did nothing), and it names who asked by email, not by an internal id."""
import urllib.request

from costlens import mail_ses
from tests.test_decisions import EC2
from tests.test_server import call, server  # noqa: F401 - fixture
from tests.test_ui import browser, pytestmark  # noqa: F401


def ask(server_port, monkeypatch, owner="o@example.com"):  # noqa: F811
    monkeypatch.setenv("COSTLENS_MAIL_FROM", "costlens@example.com")
    links = []
    monkeypatch.setattr(mail_ses, "send", lambda to, subject, text, ses=None: links.append(
        text.split("\n")[text.split("\n").index("Answer here, with one click and an optional reason:") + 1]) or None)
    body = {"recommendation_id": EC2["id"], "service": "ec2", "recommendation": EC2, "choice": "stop", "owner": owner, "ask_owner": True}
    assert call(server_port, "POST", "/api/decisions", body)[1]["status"] == "waiting_owner"
    return links[-1].replace("http://localhost", f"http://127.0.0.1:{server_port}") if links[-1].startswith("http://localhost") else links[-1]


def test_the_owner_page_buttons_work_in_a_browser(server, browser, monkeypatch):  # noqa: F811
    link = ask(server, monkeypatch)
    path = "/owner/answer?t=" + link.split("t=")[1]
    base = f"http://127.0.0.1:{server}"
    policy = urllib.request.urlopen(base + path).headers["Content-Security-Policy"]
    assert "form-action 'self'" in policy and "form-action 'none'" in urllib.request.urlopen(base + "/").headers["Content-Security-Policy"]
    page = browser.new_page()
    blocked = []
    page.on("console", lambda m: "Content Security Policy" in m.text and blocked.append(m.text))
    page.goto(base + path)
    assert "Asked by" in page.inner_text("body")
    page.get_by_role("button", name="Yes, go ahead").click()
    page.get_by_text("The change can go ahead").wait_for()
    assert not blocked and call(server, "GET", "/api/decisions")[1]["decisions"][0]["status"] == "approved"
