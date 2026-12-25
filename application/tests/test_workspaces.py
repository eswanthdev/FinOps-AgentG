"""The first page: one door per workspace, each in its own bill's currency; the Kubernetes workspace lists every cluster in every cloud."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from costlens import clouds
from costlens.server import serve


def get(url, cloud="aws"):
    request = urllib.request.Request(url, headers={"X-CostLens-Cloud": cloud})
    with urllib.request.urlopen(request) as r:
        return json.loads(r.read())


def test_the_first_page_names_each_workspace_and_only_the_local_bill_is_connected(tmp_path):
    httpd = serve(str(tmp_path / "home.sqlite"), "127.0.0.1", 0)
    import threading
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        doors = {d["workspace"]: d for d in get(base + "/api/home")["workspaces"]}
        assert list(doors) == ["aws", "azure", "gcp", "kubernetes", "ai"]
        assert doors["azure"]["state"] == "not_connected" and doors["gcp"]["state"] == "not_connected"
        assert doors["kubernetes"]["state"] == "not_connected" and doors["kubernetes"]["clusters"] == 0
        assert "month_to_date" not in doors["aws"]  # the quick answer has no figures
        k8s = get(base + "/api/k8s/overview")
        assert k8s["clusters"] == [] and k8s["totals"]["clusters"] == 0
        try:
            get(base + "/api/home?workspace=nowhere")
            raise AssertionError("a made-up workspace is refused")
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        httpd.shutdown()


def test_a_request_can_be_about_another_cloud_for_a_while():
    assert clouds.current() == "aws"
    with clouds.using("gcp"):
        assert clouds.current() == "gcp"
    assert clouds.current() == "aws"
