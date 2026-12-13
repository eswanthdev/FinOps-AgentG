import http.client
import json
import threading

import pytest

from costlens.server import serve


@pytest.fixture()
def server(tmp_path):
    httpd = serve(str(tmp_path / "test.sqlite"), "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def call(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    request_headers = {"Host": f"127.0.0.1:{port}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        request_headers["Content-Type"] = "application/json"
    request_headers.update(headers or {})
    connection.request(method, path, body=data, headers=request_headers)
    response = connection.getresponse()
    raw = response.read()
    output = json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw
    connection.close()
    return response.status, output, response


def test_saving_gp2_rule_immediately_returns_live_resources(server, monkeypatch):
    from costlens import server as app_server
    from costlens.workflow import collectors

    account = "123456789012"
    monkeypatch.setenv("COSTLENS_COLLECTOR_CONFIG", json.dumps({
        "accounts": [account], "regions": ["eu-west-1"]}))
    monkeypatch.setattr(app_server.cloud_app, "enabled", lambda: False)
    monkeypatch.setattr(app_server.govern, "summary", lambda conn: {"registered_accounts": [account]})

    class Client:
        def describe_volumes(self, **kwargs):
            return {"Volumes": [{"VolumeId": "vol-live", "VolumeType": "gp2", "State": "available", "Attachments": []}]}

    monkeypatch.setattr(collectors, "configured", lambda: collectors.Collectors(
        lambda service, account_id, region: Client(), [account], ["eu-west-1"]))
    status, payload, _ = call(server, "POST", "/api/govern/rules",
                              {"instruction": "mark all the gp2 volumes as non complaint"})
    assert status == 200
    assert payload["authored_rules"][0]["failed"] == [f"vol-live ({account}, eu-west-1)"]
    status, payload, _ = call(server, "GET", "/api/govern")
    assert status == 200
    assert payload["authored_rules"][0]["failed"] == [f"vol-live ({account}, eu-west-1)"]
