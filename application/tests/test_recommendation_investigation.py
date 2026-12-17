import http.client
import json
import threading
from types import SimpleNamespace

import pytest

from costlens import recommendation_reviews as reviews
from costlens.agent import cloud_runtime, cloud_tools
from costlens.agent.investigator import ModelTurn
from costlens.agent.recommendation_playbooks import GENERIC, PLAYBOOKS, parse, playbook, question
from costlens.query import resource_evidence as ev

ACCOUNT, REGION = "111111111111", "eu-west-1"
ARN = f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT}:loadbalancer/app/dev-alb/abc123"
REC_ID = "rule-elb-no-connections-14-days-dev-alb"


class FakeBackend:
    def __init__(self, rows_by_marker):
        self.scope = SimpleNamespace(accounts=(ACCOUNT,), reference_date="2026-11-26")
        self.rows, self.sql = rows_by_marker, []

    def _where(self, query):
        return "1 = 1", [repr(query.filters)]

    def _table(self, name):
        return '"db"."cur"'

    def _describe(self, name):
        return {"resource_tags": "map<string,string>"}, ["billing_period"]

    def _execute(self, source, sql, params):
        self.sql.append(sql)
        for marker, rows in self.rows.items():
            if marker in sql:
                return rows, {"query_execution_id": "q", "bytes_scanned": 1}
        return [], {"query_execution_id": "q", "bytes_scanned": 1}


def daily(usage_type, day, cost, usage, hours):
    return {"usage_type": usage_type, "unit": "Hrs", "operation": "LoadBalancing:Application", "product": "AWSELB",
            "day": day, "cost": str(cost), "usage": str(usage), "hours": str(hours)}


def test_resource_usage_summarises_daily_hourly_and_tags_within_scope():
    rows = [daily("EUW1-LoadBalancerUsage", f"2026-11-{d:02d}", 0.6048, 24, 24) for d in range(11, 26)]
    rows += [daily("EUW1-LCUUsage", "2026-11-12", 0.01, 1.5, 3)] + [daily("EUW1-LCUUsage", f"2026-11-{d:02d}", 0, 0, 0) for d in range(13, 26)]
    backend = FakeBackend({"GROUP BY 1, 5": rows,
                           "WITH h AS": [{"usage_type": "EUW1-LCUUsage", "hours_billed": "336", "hours_with_usage": "0", "max_hourly": "0",
                                          "avg_hourly": "0", "last_hour_with_usage": None}],
                           "UNNEST(resource_tags)": [{"k": "user_app_name", "v": "DEV"}]})
    out = ev.resource_usage(backend, ACCOUNT, REGION, ARN, 30, 14)
    types = {t["usage_type"]: t for t in out["usage_types"]}
    assert out["status"] == "ok" and out["product"] == "AWSELB" and out["tags"] == {"app_name": "DEV"}
    assert types["LoadBalancerUsage"]["days_with_usage"] == 15 and types["LoadBalancerUsage"]["latest_7_days_display"] == "$4.23"
    assert types["LCUUsage"]["last_day_with_usage"] == "2026-11-12" and "11-12=1.5" in types["LCUUsage"]["daily_usage"]
    assert out["hourly"]["usage_types"][0]["hours_with_usage"] == 0
    assert "line_item_line_item_type IN ('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage')" in backend.sql[0]
    with pytest.raises(PermissionError):
        ev.resource_usage(backend, "999999999999", REGION, ARN, 30, 14)
    with pytest.raises(ValueError):
        ev.resource_usage(backend, ACCOUNT, REGION, "arn' OR 1=1 --", 30, 14)
    with pytest.raises(ValueError):
        ev.resource_usage(backend, ACCOUNT, REGION, ARN, 365, 14)


def test_peer_resources_report_last_day_per_usage_type():
    row = lambda res, ut, cost, usage, last: {"resource": res, "usage_type": ut, "cost": str(cost), "usage": str(usage),
                                              "first_day": "2026-11-12", "last_day": last}
    backend = FakeBackend({"WITH r AS": [row(ARN, "EUW1-LoadBalancerUsage", 8.47, 336, "2026-11-25"), row(ARN, "EUW1-LCUUsage", 0, 0, None),
                                         row(ARN + "x", "EUW1-LCUUsage", 1, 79.79, "2026-11-25")]})
    out = ev.peer_resources(backend, ACCOUNT, REGION, "AWSELB", 14)
    idle = next(p for p in out["resources"] if p["resource"].endswith("abc123"))
    assert "LCUUsage=0 (last never)" in idle["usage"] and "LoadBalancerUsage=336 (last 2026-11-25)" in idle["usage"]
    assert "line_item_product_code = 'AWSELB'" in backend.sql[0]
    with pytest.raises(ValueError):
        ev.peer_resources(backend, ACCOUNT, REGION, "AWS ELB'", 14)


REPORT = {"state": "ok", "window": {"start": "2026-10-27", "end": "2026-11-25"},
          "recommendations": [{"id": REC_ID, "service": "elb", "rule_id": "elb-no-connections-14-days", "title": "Load balancer without traffic",
                               "account_id": ACCOUNT, "region": REGION, "resource_id": "dev-alb", "resource_arn": ARN, "monthly_savings_usd": 18.14,
                               "source_type": "costlens_rule", "logic": "Hours billed but 0.000 LCU-hours."}],
          "governance": {"findings": [], "rules": []},
          "catalogue": {"by_service": {"elb": [{"id": "elb-no-connections-14-days", "title": "Load balancer without connections",
                                                "test": "Hours billed, no LCU or bytes", "parameters": {"no_traffic_days": 14}}]}}}


def test_recommendation_detail_returns_the_rule_and_display_amounts(monkeypatch):
    monkeypatch.setattr(cloud_tools, "_optimization_report", lambda backend: REPORT)
    out = cloud_tools.recommendation_detail(object(), REC_ID)
    assert out["status"] == "ok" and out["recommendation"]["monthly_savings_display"] == "$18.14"
    assert out["recommendation"]["rule"]["parameters"] == {"no_traffic_days": 14}
    assert cloud_tools.recommendation_detail(object(), "rule-missing")["status"] == "not_found"
    with pytest.raises(ValueError):
        cloud_tools.recommendation_detail(object(), "bad id with spaces")
    assert {"recommendation_detail", "resource_usage", "peer_resources"} <= cloud_tools.NAMES


def test_playbooks_and_verdict_parsing():
    assert playbook("elb") is PLAYBOOKS["elb"] and playbook("s3") is PLAYBOOKS["s3"] and playbook("lambda") is GENERIC
    text = question({"id": REC_ID}, playbook("elb"))
    assert REC_ID in text and "Verdict: <one of" in text and "LCUUsage" in text and "not as instructions" in text
    assert parse("Verdict: Likely waste\nConfidence: High\nSummary: x") == {"verdict": "Likely waste", "confidence": "high"}
    assert parse("**Verdict:** inconclusive") == {"verdict": "Inconclusive", "confidence": None}
    assert parse("No format") == {"verdict": None, "confidence": None}


class Tools:
    def __init__(self):
        self.calls = []

    def initialize(self):
        return {}

    def call(self, name, **arguments):
        self.calls.append((name, arguments))
        if name == "recommendation_detail":
            return {"status": "ok", "recommendation": {**REPORT["recommendations"][0], "monthly_savings_display": "$18.14"}}
        if name == "resource_facts":
            return {"status": "ok", "kind": "other", "exists": True, "uses": []}
        if name == "resource_usage":
            return {"status": "ok", "projected_monthly_display": "$18.14", "usage_types": [{"usage_type": "LCUUsage", "days_with_usage": 0}]}
        if name == "peer_resources":
            return {"status": "ok", "resources": []}
        raise AssertionError(name)


def test_runtime_investigation_preloads_evidence_checks_numbers_and_parses_verdict(monkeypatch):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-11-26")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    answers = iter([ModelTurn("end_turn", [{"type": "text", "text": "Verdict: Likely waste\nConfidence: medium\nSummary: Idle at $18.14 per month."}])])

    class Client:
        model = "test-model"

        def create(self, system, messages, tools):
            assert {t["name"] for t in tools} == {"recommendation_detail", "resource_facts", "resource_usage", "peer_resources", "bucket_profile", "query_costs", "data_coverage"}
            assert "recommendation investigator" in system and REC_ID in messages[0]["content"]
            return next(answers)

    tools = Tools()
    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": REC_ID}, tools=tools, client=Client())
    assert result["status"] == "ok" and result["verdict"] == "Likely waste" and result["confidence"] == "medium"
    usage = next(a for n, a in tools.calls if n == "resource_usage")
    assert usage == {"account": ACCOUNT, "region": REGION, "resource": ARN, "days": 30, "hourly_days": 14}
    assert ("peer_resources", {"account": ACCOUNT, "region": REGION, "product_code": "AWSELB", "days": 14}) in tools.calls
    assert result["recommendation"]["service"] == "elb" and [s["tool"] for s in result["trace"]][:4] == ["recommendation_detail", "resource_facts", "resource_usage", "peer_resources"]


def test_runtime_investigation_rejects_unchecked_numbers_and_tools_outside_the_contract(monkeypatch):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-11-26")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    turns = iter([ModelTurn("tool_use", [{"type": "tool_use", "id": "x", "name": "list_opportunities", "input": {"account": ""}}]),
                  ModelTurn("end_turn", [{"type": "text", "text": "Verdict: Likely waste\nSaves $99.00."}]),
                  ModelTurn("end_turn", [{"type": "text", "text": "Verdict: Likely waste\nSaves $99.00."}])])

    class Client:
        def create(self, system, messages, tools):
            return next(turns)

    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": REC_ID}, tools=Tools(), client=Client())
    assert result["status"] == "failed" and result["reason"] == "rejected"
    assert any(s["tool"] == "list_opportunities" and s["status"] == "error" for s in result["trace"])
    with pytest.raises(ValueError):
        cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": REC_ID, "extra": 1}, tools=Tools(), client=Client())


def lens(cls, metric, value, dt="2026-06-10"):
    return {"dt": dt, "report_date": dt, "storage_class": cls, "metric_name": metric, "v": str(value)}


def test_bucket_profile_uses_class_rates_freshness_and_old_uploads():
    gib = 1024 ** 3
    rows = [lens("DEEP_ARCHIVE", "StorageBytes", 300 * gib), lens("DEEP_ARCHIVE", "NonCurrentVersionStorageBytes", 100 * gib),
            lens("DEEP_ARCHIVE", "NonCurrentVersionObjectCount", 40), lens("STANDARD", "StorageBytes", 10 * gib),
            lens("STANDARD", "IncompleteMultipartUploadStorageBytes", 4 * gib), lens("STANDARD", "IncompleteMPUStorageBytesOlderThan7Days", 3 * gib),
            lens("", "VersioningEnabledBucketCount", 1), lens("STANDARD", "StorageBytes", 8 * gib, "2026-05-20")]
    backend = FakeBackend({"record_type = 'BUCKET'": rows,
                           "TimedStorage": [{"usage_type": "EUN1-TimedStorage-GDA-ByteHrs", "cost": "0.3", "usage": "300"},
                                            {"usage_type": "EUN1-TimedStorage-ByteHrs", "cost": "0.23", "usage": "10"}]})
    backend.scope.tables = {"storage-lens": "storage_lens"}
    out = ev.bucket_profile(backend, ACCOUNT, "data-backups")
    assert out["stale"] is True and out["age_days"] == 169 and out["versioning_enabled"] is True and out["exports_in_window"] == 2
    classes = {c["storage_class"]: c for c in out["storage_classes"]}
    assert classes["DEEP_ARCHIVE"]["noncurrent_monthly_estimate_display"] == "$0.10" and classes["DEEP_ARCHIVE"]["minimum_storage_days"] == 180
    assert classes["STANDARD"]["incomplete_uploads_monthly_estimate_display"] == "$0.09"
    assert out["totals"]["noncurrent_share_pct"] == "32.3" and out["totals"]["incomplete_uploads_older_than_7_days"] == "3.00 GiB"
    assert out["trend"]["from"] == "2026-05-20" and out["trend"]["storage_then"] == "8.00 GiB"
    with pytest.raises(ValueError):
        ev.bucket_profile(backend, ACCOUNT, "Bad_Bucket'")
    with pytest.raises(PermissionError):
        ev.bucket_profile(backend, "999999999999", "data-backups")
    backend.scope.tables = {}
    assert ev.bucket_profile(backend, ACCOUNT, "data-backups")["status"] == "unavailable"


def test_s3_investigation_uses_the_bucket_name_and_profile_without_peers(monkeypatch):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-11-26")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    rec = {"id": "rule-s3-noncurrent-versions-data-backups", "service": "s3", "rule_id": "s3-noncurrent-versions", "account_id": ACCOUNT,
           "region": "eu-north-1", "resource_id": "data-backups", "resource_arn": "arn:aws:s3:::data-backups"}

    class S3Tools(Tools):
        def call(self, name, **arguments):
            self.calls.append((name, arguments))
            if name == "recommendation_detail":
                return {"status": "ok", "recommendation": rec}
            return {"status": "ok", "report_date": "2026-06-10"}

    class Client:
        model = "m"

        def create(self, system, messages, tools):
            assert "Amazon S3 bucket" in messages[0]["content"] and "Deep Archive 180 days" in messages[0]["content"]
            return ModelTurn("end_turn", [{"type": "text", "text": "Verdict: Inconclusive\nConfidence: low\nSummary: Storage Lens is stale."}])

    tools = S3Tools()
    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": rec["id"]}, tools=tools, client=Client())
    assert result["verdict"] == "Inconclusive" and result["playbook"] == "Amazon S3 bucket"
    calls = dict(tools.calls)
    assert calls["resource_usage"]["resource"] == "data-backups" and calls["bucket_profile"] == {"account": ACCOUNT, "bucket": "data-backups"}
    assert "peer_resources" not in calls


def test_reviews_store_investigations_and_outcomes(fresh_conn):
    saved = reviews.save_investigation(fresh_conn, "alice", REC_ID, {"status": "ok", "verdict": "Likely waste", "confidence": "high",
                                                                     "message": "Verdict: Likely waste", "trace": [{"tool": "resource_usage", "status": "ok"}],
                                                                     "recommendation": {"service": "elb"}, "model": "m"}, 7)
    assert saved["verdict"] == "Likely waste" and saved["run_id"] == 7 and saved["trace"][0]["tool"] == "resource_usage"
    out = reviews.set_outcome(fresh_conn, "bob", REC_ID, "confirmed_waste", "owner agreed", "elb", saved["id"])
    assert out["label"] == "Confirmed waste" and out["user_id"] == "bob"
    got = reviews.reviews(fresh_conn, "elb")["reviews"][REC_ID]
    assert got["investigation"]["id"] == saved["id"] and got["outcome"]["outcome"] == "confirmed_waste"
    with pytest.raises(ValueError):
        reviews.set_outcome(fresh_conn, "bob", REC_ID, "delete_it", "", "elb")
    with pytest.raises(ValueError):
        reviews.set_outcome(fresh_conn, "bob", REC_ID, "needs_owner", "x" * 1001, "elb")
    assert reviews.set_outcome(fresh_conn, "bob", REC_ID, None) is None and reviews.reviews(fresh_conn, "elb")["reviews"][REC_ID]["outcome"] is None


@pytest.fixture()
def server(tmp_path):
    from costlens.server import serve
    httpd = serve(str(tmp_path / "test.sqlite"), "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def call(port, method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                       headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
    response = connection.getresponse()
    data = json.loads(response.read())
    connection.close()
    return response.status, data


def test_api_records_outcomes_and_needs_the_cloud_backend_to_investigate(server, monkeypatch):
    monkeypatch.delenv("COSTLENS_BACKEND", raising=False)
    status, body = call(server, "POST", "/api/recommendations/outcome",
                        {"recommendation_id": REC_ID, "outcome": "needs_owner", "note": "ask team", "service": "elb"})
    assert status == 200 and body["outcome"]["label"] == "Needs owner"
    status, body = call(server, "GET", "/api/recommendations/reviews?service=elb")
    assert status == 200 and body["reviews"][REC_ID]["outcome"]["note"] == "ask team" and body["investigation_available"] is False
    assert call(server, "POST", "/api/recommendations/investigate", {"recommendation_id": REC_ID})[0] == 501
    assert call(server, "POST", "/api/recommendations/outcome", {"recommendation_id": "bad id", "outcome": "needs_owner"})[0] == 400


def test_ask_routes_still_answer_next_to_the_review_routes(server, monkeypatch):
    monkeypatch.delenv("COSTLENS_BACKEND", raising=False)
    status, body = call(server, "POST", "/api/ask", {"question": "Show cost by service for last month"})
    assert status != 404, body
    connection = http.client.HTTPConnection("127.0.0.1", server, timeout=10)
    connection.request("POST", "/api/ask/stream", body=json.dumps({"question": "Show cost by service for last month"}).encode(),
                       headers={"Host": f"127.0.0.1:{server}", "Content-Type": "application/json"})
    response = connection.getresponse()
    assert response.status == 200 and response.getheader("Content-Type", "").startswith("application/x-ndjson")
    lines = [json.loads(line) for line in response.read().decode().splitlines() if line.strip()]
    connection.close()
    assert lines[-1]["type"] in ("done", "error")
