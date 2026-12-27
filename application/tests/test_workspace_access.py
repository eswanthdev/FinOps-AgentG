"""Access by workspace: a person opens only the workspaces given to them, and the whole of each."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from costlens import server as server_module
from costlens.server import serve
from costlens.store import connect
from costlens.workflow import access, workspace_access as wa
from costlens.workflow.access import AccessContext


def ask(base, path, cloud="aws", body=None):
    request = urllib.request.Request(base + path, headers={"X-CostLens-Cloud": cloud, "Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_which_workspace_a_request_belongs_to():
    assert wa.needed("/api/home", "aws") == () and wa.needed("/api/status", "gcp") == () and wa.needed("/api/users/workspaces", "aws") == ()
    assert wa.needed("/api/optimize", "aws") == ("aws",) and wa.needed("/api/ask", "azure") == ("azure",) and wa.needed("/api/workflow/cases", "gcp") == ("gcp",)
    assert wa.needed("/api/k8s/overview", "aws") == ("kubernetes", "aws") and wa.needed("/api/kubernetes/changes", "gcp") == ("kubernetes", "gcp")
    assert wa.needed("/api/ai-providers/people", "aws") == ("ai",) and wa.needed("/api/ai-costs", "azure") == ("ai", "azure")
    assert wa.needed("/api/saas/upload", "aws") == ("saas",)
    assert wa.needed("/api/decisions", "aws") == ("aws",) and wa.needed("/api/decisions", "aws", "POST") == ("kubernetes", "aws")


def test_no_entry_is_every_workspace_and_an_administrator_always_has_all(tmp_path):
    conn = connect(str(tmp_path / "w.sqlite"))
    someone, boss = AccessContext("u1", role="operator", unrestricted=True), AccessContext("a1", role="administrator", unrestricted=True)
    assert wa.allowed(conn, someone) == wa.WORKSPACES
    assert wa.save(conn, "u1", ["kubernetes"], "a1") == ("kubernetes",) and wa.allowed(conn, someone) == ("kubernetes",)
    wa.save(conn, "a1", ["saas"], "x")
    assert wa.allowed(conn, boss) == wa.WORKSPACES  # the people who manage access are never shut out
    assert wa.save(conn, "u1", ["saas", "aws"], "a1") == ("aws", "saas") and wa.stored(conn)["u1"] == ("aws", "saas")
    wa.save(conn, "u1", list(wa.WORKSPACES), "a1")
    assert "u1" not in wa.stored(conn)  # all of them is no entry, so a workspace added later is included
    for bad in ([], ["aws", "moon"], "aws", None):
        with pytest.raises(ValueError):
            wa.save(conn, "u1", bad, "a1")
    wa.check(conn, someone, "/api/optimize", "aws")
    wa.save(conn, "u1", ["kubernetes"], "a1")
    with pytest.raises(PermissionError, match="AWS workspace"):
        wa.check(conn, someone, "/api/optimize", "aws")
    assert wa.check(conn, someone, "/api/kubernetes", "aws") == ("kubernetes",)


def test_the_server_refuses_other_workspaces_on_every_route(tmp_path, monkeypatch):
    db = str(tmp_path / "s.sqlite")
    who = {"context": AccessContext("u1", role="operator", unrestricted=True)}
    monkeypatch.setenv("COSTLENS_WORKFLOW_ENABLED", "true")
    monkeypatch.setattr(access, "resolve", lambda headers: who["context"])
    server_module._HOME.clear()
    httpd = serve(db, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert len(ask(base, "/api/home")[1]["workspaces"]) == 6 and ask(base, "/api/saas")[0] == 200
        conn = connect(db)
        wa.save(conn, "u1", ["kubernetes"], "a1")
        conn.close()
        assert [d["workspace"] for d in ask(base, "/api/home")[1]["workspaces"]] == ["kubernetes"]
        assert ask(base, "/api/home?workspace=kubernetes")[0] == 200 and ask(base, "/api/home?workspace=aws")[0] == 403
        # Kubernetes, whole: its overview, and each cloud's clusters
        assert ask(base, "/api/k8s/overview")[0] == 200 and ask(base, "/api/kubernetes?days=30")[0] == 200
        # nothing of AWS, AI providers or SaaS, read or write
        for path in ("/api/optimize?view=overview", "/api/dashboards", "/api/decisions", "/api/conversations", "/api/saas", "/api/ai-providers", "/api/ai-costs?days=30"):
            code, said = ask(base, path)
            assert code == 403 and "do not have access" in said["error"], path
        assert ask(base, "/api/query", body={})[0] == 403 and ask(base, "/api/saas/refresh", body={})[0] == 403
        assert ask(base, "/api/decisions/options", body={"recommendation_id": "aws-rec-1", "service": "ec2"})[0] == 403  # only Kubernetes cards
        status = ask(base, "/api/status")
        assert status == (200, {"state": "no_access", "sign_out": False, "workspaces": ["kubernetes"]})
        # an administrator is never limited, whatever is stored
        who["context"] = AccessContext("u1", role="administrator", unrestricted=True)
        assert len(ask(base, "/api/home")[1]["workspaces"]) == 6 and ask(base, "/api/saas")[0] == 200
    finally:
        httpd.shutdown()


from tests.test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - shared fixtures
from tests.test_ui import chrome  # noqa: E402


@pytest.mark.skipif(not chrome, reason="needs a browser")
def test_an_administrator_ticks_the_workspaces_on_the_people_page(page):  # noqa: F811
    people = {"available": True, "roles": ["viewer", "operator", "approver", "administrator"], "can_grant_administrator": True,
              "workspaces": [{"id": w, "name": wa.NAMES[w]} for w in wa.WORKSPACES],
              "users": [{"id": "a1", "email": "owner@x.com", "role": "administrator", "enabled": True, "waiting": False, "created": "", "you": True, "workspaces": list(wa.WORKSPACES)},
                        {"id": "o1", "email": "kube@x.com", "role": "operator", "enabled": True, "waiting": False, "created": "", "you": False, "workspaces": ["kubernetes"]},
                        {"id": "v1", "email": "all@x.com", "role": "viewer", "enabled": True, "waiting": False, "created": "", "you": False, "workspaces": list(wa.WORKSPACES)}]}
    sent = []

    def answer(route):
        if route.request.method == "POST":
            sent.append((route.request.url.split("/api/")[1], route.request.post_data_json))
            body = sent[-1][1]
            if sent[-1][0] == "users/workspaces":
                people["users"][1]["workspaces"] = body["workspaces"]
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": "o1", "email": "kube@x.com", "workspaces": body["workspaces"]}))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": "n1", "email": body["email"], "role": body["role"], "workspaces": body["workspaces"]}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(people))
    page.route("**/api/users**", answer)
    page.evaluate("document.getElementById('usersNav').hidden = false")
    page.locator("#usersNav").click()
    rows = page.locator(".people-list tbody tr")
    rows.first.wait_for()
    assert "All workspaces" in rows.nth(0).inner_text() and rows.nth(0).locator("details").count() == 0  # an administrator: always all, nothing to tick
    assert rows.nth(1).locator("summary").inner_text() == "Kubernetes" and rows.nth(2).locator("summary").inner_text() == "All workspaces"
    rows.nth(1).locator("summary").click()
    rows.nth(1).get_by_label("AWS").check()
    rows.nth(1).get_by_role("button", name="Save workspaces").click()
    page.get_by_text("kube@x.com can now open: AWS, Kubernetes.").wait_for()
    assert sent[-1] == ("users/workspaces", {"id": "o1", "workspaces": ["aws", "kubernetes"]})
    page.locator(".people-add").get_by_label("Azure").uncheck()
    page.locator("#peopleEmail").fill("new@x.com")
    page.get_by_role("button", name="Add person").click()
    page.get_by_text("new@x.com was added as viewer").wait_for()
    assert sent[-1][1]["workspaces"] == ["aws", "gcp", "kubernetes", "ai", "saas"] and not page.errors
    import os
    if os.environ.get("SHOT"):
        page.locator(".people-list tbody tr").nth(1).locator("summary").click(); page.wait_for_timeout(200)
        page.screenshot(path="/tmp/people_l.png")
        page.set_viewport_size({"width": 390, "height": 844}); page.wait_for_timeout(200); page.screenshot(path="/tmp/people_m.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
