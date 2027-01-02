"""Google Cloud rules from Google's documentation (30 December 2026) and the general bill checks that read the billing export alone."""
import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from costlens.query import gcp_optimize as go
from costlens.query import gcp_safety
from tests.test_gcp_rules import COLUMNS, PROJECT
from tests.test_gcp_workspace import backend

DOCS = json.loads((Path(__file__).parent / "fixtures" / "rules" / "gcp.json").read_text())
NEW = [d for d in DOCS if d.get("added") == "2026-12-30"]
START = date(2026, 11, 21)  # a Saturday: the 30 days hold 10 weekend days and 20 working days
DAYS = [(START + timedelta(days=i)).isoformat() for i in range(30)]
TODAY = date(2026, 12, 21)
RUN = f"//run.googleapis.com/projects/{PROJECT}/locations/us-central1/services/"


def line(day, service, sku, cost, rid="", name="", unit="count", labels="{}"):
    return {**dict.fromkeys(COLUMNS, "0"), "day": day, "billing_period": day[:7], "project_id": PROJECT, "project_name": "My Shop", "location": "us-central1",
            "service": service, "sku": sku, "resource_id": rid, "resource_name": name, "cost": str(cost), "currency": "INR", "unit": unit, "labels": labels,
            "pricing_model": "OnDemand"}


def every_day(service, sku, working, weekend, **more):
    return [line(d, service, sku, weekend if date.fromisoformat(d).weekday() >= 5 else working, **more) for d in DAYS]


def lake(lines, project_name=None):
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    from tests.test_azure_whatif import bind
    b = backend()
    if project_name:
        b.scope = replace(b.scope, account_names={**b.scope.account_names, PROJECT: project_name})
    database, table = b._parts("gcp")
    db = duckdb.connect()
    db.execute(f'CREATE SCHEMA "{database}"')
    db.execute(f'CREATE TABLE "{database}"."{table}" (' + ", ".join(f"{c} VARCHAR" for c in COLUMNS) + ")")
    db.executemany(f'INSERT INTO "{database}"."{table}" VALUES (' + ", ".join("?" for _ in COLUMNS) + ")", [[r[c] for c in COLUMNS] for r in lines])
    asked = []

    def execute(source, sql, params):
        asked.append(sql)
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{k: None if v is None else str(v) for k, v in zip(names, row)} for row in found.fetchall()], {}
    b._execute, b.asked = execute, asked
    return b


def found(lines, **how):
    b = lake(lines, **how)
    report = go.Report(b, {"read_at": "2026-12-21T06:00:00Z", "project": PROJECT, "recommendations": [], "errors": []}, today=TODAY).build()
    assert report["state"] == "ok"
    return {(r["rule_id"], r["resource_id"]): r for r in report["recommendations"]}, report


def test_every_new_rule_cites_google_and_is_a_bill_check_or_advice():
    assert len(NEW) == 89 and len({d["id"] for d in DOCS}) == len(DOCS)
    for d in NEW:
        assert d["sources"] and all(u.startswith(("https://docs.cloud.google.com/", "https://cloud.google.com/")) for u in d["sources"]), d["id"]
        assert d["criteria"] and d["title"] and d["action"] and d["resource"] and d["enabled"] is True, d["id"]
        check = go.sku_check(d.get("bill_check"))
        if d["id"] in go.TOKEN_RULES.values():  # checked on the AI token lines (ai_token_checks.py)
            assert d["quality"] == "measured" and go.checked(d) and check is None, d["id"]
            continue
        assert (d["quality"] == "bill_check") == (check is not None) == go.checked(d), d["id"]  # an advice rule makes no finding
    assert sum(1 for d in NEW if d.get("bill_check")) == 58
    assert all(go.checked(d) for d in DOCS if d["id"] in go.MEASURED) and len(go.MEASURED) == 22


def test_only_safe_patterns_become_a_bill_check():
    ok = go.sku_check({"type": "present", "sku_like": ["cloud storage | %early delete%"], "savings": "cost", "by": "project"})
    assert ok == {"type": "present", "resources": ["%"], "skus": ["cloud storage | %early delete%"], "factor_pct": None, "by_project": True, "savings": "cost"}
    for bad in ({"type": "present"}, {"type": "gone", "sku_like": ["x"]}, {"type": "present", "sku_like": ["x' OR 1=1 --"]}, {"type": "present", "sku_like": ["A"]},
                {"type": "present", "sku_like": []}, {"type": "present", "sku_like": ["%"]}, "present", None):
        assert go.sku_check(bad) is None
    assert go.sku_check({"type": "present", "sku_like": "a", "savings": "factor"})["savings"] == "none"  # a share needs its percentage
    assert {d["id"] for d in NEW if d.get("note")} >= {"gcp-run-idle-min-instances-nonprod", "gcp-redis-standard-tier-nonprod"}  # corrected from Google's SKU list
    for d in NEW:  # savings are claimed on charges no second rule claims: each resource counts once, and project findings name different SKUs
        check = go.sku_check(d.get("bill_check"))
        if check and check["by_project"]:
            assert check["savings"] == "none", d["id"]
    matches = go.sku_matcher(go.sku_check({"type": "present", "sku_like": ["networking | %cloud nat gateway uptime%"]}))
    assert matches("Networking", "Networking Cloud NAT gateway uptime") and not matches("Compute Engine", "Networking Cloud NAT gateway uptime")


def test_non_production_is_the_lines_own_label_or_the_projects_name():
    idle = "Services Min Instance CPU (Request-based billing)"  # Google's name for an idle minimum instance
    lines = [line(DAYS[3], "Cloud Run", idle, 40, RUN + "api-dev", "api-dev", "second", '{"env": "dev"}'),
             line(DAYS[4], "Cloud Run", idle, 50, RUN + "api", "api", "second", '{"env": "prod"}'),
             line(DAYS[5], "Cloud Run", idle, 60, RUN + "jobs", "jobs", "second")]
    recs, _ = found(lines)
    assert set(recs) == {("gcp-run-idle-min-instances-nonprod", "api-dev")}  # the others are production, or say nothing
    rec = recs[("gcp-run-idle-min-instances-nonprod", "api-dev")]
    assert rec["monthly_savings_usd"] == 40.0 and rec["counted"] and "Labelled as non-production." in rec["logic"] and idle in rec["logic"]
    assert rec["resource_key"] == "services|api-dev" and rec["bill_check"] == "non_prod_present" and rec["id"].startswith("gcprule-")
    recs, _ = found(lines, project_name="Shop sandbox")
    assert set(recs) == {("gcp-run-idle-min-instances-nonprod", "api-dev"), ("gcp-run-idle-min-instances-nonprod", "jobs")}  # a production label still wins
    assert "In a project named as non-production (Shop sandbox)." in recs[("gcp-run-idle-min-instances-nonprod", "jobs")]["logic"]
    from costlens.query import environment_facts
    try:  # what Memory states about the project wins over its name; the line's own label still wins over both
        environment_facts.put("gcp", {"environment": {PROJECT: "production"}})
        assert set(found(lines, project_name="Shop sandbox")[0]) == {("gcp-run-idle-min-instances-nonprod", "api-dev")}
        environment_facts.put("gcp", {"environment": {PROJECT: "development"}})
        recs, _ = found(lines)
        assert set(recs) == {("gcp-run-idle-min-instances-nonprod", "api-dev"), ("gcp-run-idle-min-instances-nonprod", "jobs")}
        assert "In a project marked as non-production in Memory (My Shop)." in recs[("gcp-run-idle-min-instances-nonprod", "jobs")]["logic"]
    finally:
        environment_facts.put("gcp", {})


def test_running_through_weekends_claims_only_the_weekend_cost():
    job = f"//dataflow.googleapis.com/projects/{PROJECT}/locations/us-central1/jobs/"
    lines = (every_day("Cloud Dataflow", "vCPU Time Streaming Iowa", 10, 10, rid=job + "etl", name="etl", unit="hour")
             + every_day("Cloud Dataflow", "vCPU Time Streaming Iowa", 10, 2, rid=job + "weekdays", name="weekdays", unit="hour"))
    recs, _ = found(lines, project_name="Data lab")
    assert set(recs) == {("gcp-dataflow-streaming-nonprod-weekends", "etl")}  # the other is already scaled down at weekends
    rec = recs[("gcp-dataflow-streaming-nonprod-weekends", "etl")]
    assert rec["current_monthly_cost_usd"] == 300.0 and rec["monthly_savings_usd"] == 100.0  # 10 weekend days of 10
    assert "Billed by the hour on 30 of 30 days" in rec["logic"] and "Nights are not visible" in rec["savings_note"]
    assert not found(lines[:4], project_name="Data lab")[0]  # four days of bill: too few working days to compare the weekend with
    fee = every_day("Compute Engine", "Licensing Fee for Google Cloud Dataproc (CPU cost)", 3, 3, rid="//compute.googleapis.com/projects/1/zones/z/instances/9", name="etl-w-0", unit="hour")
    recs, _ = found(fee, project_name="Data lab")  # Google bills the Dataproc fee under Compute Engine, on each node: one finding for the project
    assert set(recs) == {("gcp-dataproc-nonprod-weekends", "Data lab")} and recs[("gcp-dataproc-nonprod-weekends", "Data lab")]["monthly_savings_usd"] is None


def test_a_project_finding_gathers_its_resources_and_a_share_is_the_sources():
    key = f"//cloudkms.googleapis.com/projects/{PROJECT}/locations/global/keyRings/r/cryptoKeys/"
    redis = f"//redis.googleapis.com/projects/{PROJECT}/locations/us-central1/instances/cache-dev"
    lines = [line(DAYS[2], "Cloud Key Management Service (KMS)", "Active software symmetric key versions", 30, key + "a", "a"),
             line(DAYS[2], "Cloud Key Management Service (KMS)", "Active software symmetric key versions", 20, key + "b", "b"),
             line(DAYS[2], "Cloud Memorystore for Redis", "Redis Capacity Standard M2 Iowa", 90, redis, "cache-dev", "gibibyte hour", '{"environment": "test"}'),
             line(DAYS[2], "Kubernetes Engine", "GKE extended period cluster management fee", 0.4, "", "")]  # under one unit of currency: not worth a line
    recs, report = found(lines)
    assert set(recs) == {("gcp-kms-active-key-versions", "My Shop"), ("gcp-redis-standard-tier-nonprod", "cache-dev")}
    keys = recs[("gcp-kms-active-key-versions", "My Shop")]
    assert keys["current_monthly_cost_usd"] == 50.0 and keys["monthly_savings_usd"] is None and keys["resource_arn"].endswith(f"projects/{PROJECT}#gcp-kms-active-key-versions")
    cache = recs[("gcp-redis-standard-tier-nonprod", "cache-dev")]
    assert cache["monthly_savings_usd"] == 45.0 and "50% of the charge" in cache["savings_note"] and cache["service"] == "cloud_memorystore_for_redis"
    can = go.MEASURED | set(go.TOKEN_RULES.values()) | set(go.sku_checks_on())
    assert len(report["checks"]) == len(can) == 83 and set(report["catalogue"]["implemented"]) == can and report["catalogue"]["rules"] == 113
    assert "58 more checks read the billing export alone" in report["method"]["Bill checks"]
    verdicts = gcp_safety.checks(list(recs.values()), None, TODAY)
    assert {v["verdict"] for v in verdicts.values()} == {"care"} and "Ask the owner" in verdicts[keys["id"]]["headline"]


def test_a_bill_check_that_fails_leaves_a_note_and_the_rest_of_the_report():
    b = lake([line(DAYS[2], "Cloud Storage", "Nearline Storage Early Delete", 12, "//storage.googleapis.com/projects/_/buckets/tmp", "tmp")])
    run = b._execute

    def broken(source, sql, params):
        if "UNNEST(ARRAY[" in sql:
            raise RuntimeError("query failed")
        return run(source, sql, params)
    b._execute = broken
    report = go.Report(b, None, today=TODAY).build()
    assert report["state"] == "ok" and not report["recommendations"]
    assert "The bill checks could not be run this time, so their findings are missing." in report["notes"]
    b._execute = run
    report = go.Report(b, None, today=TODAY).build()
    assert [(r["rule_id"], r["resource_id"]) for r in report["recommendations"]] == [("gcp-bucket-early-delete", "tmp")]
    sql = next(s for s in b.asked if "UNNEST(ARRAY[" in s)
    assert "json_extract_scalar(labels, '$.env')" in sql and "row_number() OVER (PARTITION BY rule ORDER BY total DESC)" in sql and f"rn <= {go.PER_RULE}" in sql


def test_googles_sku_names_are_compared_with_each_checks_words(monkeypatch):
    from io import BytesIO

    from costlens.ingest import gcp_prices as gp

    class S3:
        def __init__(self, held=None):
            self.held = held

        def get_object(self, **kw):
            if self.held is None or kw["Key"] != gp.KEY:
                raise KeyError("not there yet")
            return {"Body": BytesIO(json.dumps(self.held).encode())}

        def put_object(self, **kw):
            assert kw["Key"] == gp.KEY and kw["ServerSideEncryption"] == "AES256"  # the prices file: the one file the jobs role may write here
            self.held = json.loads(kw["Body"])

    def sku(text, unit="h"):
        return {"description": text, "pricingInfo": [{"pricingExpression": {"usageUnit": unit}}]}

    class Google:
        def __init__(self):
            self.asked = []

        def get(self, url, **params):
            self.asked.append(url)
            if url == gp.SERVICES:
                return {"services": [{"displayName": "Networking", "serviceId": "E505-1604-58F8"}, {"displayName": "Cloud Run", "serviceId": "152E-C115-5142"},
                                     {"displayName": "Someone's Marketplace Product", "serviceId": "AAAA-BBBB-CCCC"}, {"displayName": "Cloud Pub/Sub", "serviceId": "A1E8-BE35-7EBC"}]}
            if url.endswith("/E505-1604-58F8/skus"):
                return {"skus": [sku("Networking Cloud NAT gateway uptime"), sku("Networking Cloud Armor Policy Charge"), sku("Networking Traffic Egress in Virginia", "GiBy")]}
            if url.endswith("/152E-C115-5142/skus"):
                return {"skus": [sku("Services Min Instance CPU (Request-based billing) in Americas", "s"), sku("Services CPU (Instance-based billing) in Americas", "s")]}
            return {"skus": [sku("Subscriptions retained acknowledged messages storage", "GiBy.mo")]}

    monkeypatch.setenv("COSTLENS_GCP", json.dumps({"project": "my-shop-123", "dataset": "billing", "bucket": "costlens-lake-test"}))
    monkeypatch.setenv("COSTLENS_ACCOUNT", "111122223333")
    checks = {"gcp-nat-gateway-nonprod": ["networking | %cloud nat gateway uptime%"], "gcp-armor-policies-and-rules": ["%| %cloud armor%polic%"],
              "gcp-run-idle-min-instances-nonprod": ["cloud run | %idle%min%instance%"], "gcp-pubsub-retained-storage": ["%pub%sub | %retained%"]}
    s3, google = S3({"version": gp.VERSION, "read_at": "1970-01-01T00:20:00Z", "regions": {"us-east4": {}}}), Google()
    done = gp.sku_names(s3=s3, google=google, now=lambda: 2_000, checks=checks)
    assert done == {"services": 3, "skus": 6, "rules": 4, "unmatched": 1, "not_read": 0}  # the marketplace product is not a service any check names
    assert s3.held["regions"] == {"us-east4": {}} and s3.held["version"] == gp.VERSION  # the prices in the same file are left as they were
    doc = s3.held["sku_names"]
    assert doc["unmatched"] == ["gcp-run-idle-min-instances-nonprod"]  # Google calls it otherwise: the closest names are kept to correct the words by
    assert doc["rules"]["gcp-run-idle-min-instances-nonprod"]["cloud run | %idle%min%instance%"] == {
        "matched": 0, "examples": [], "near": ["Services Min Instance CPU (Request-based billing) [s]", "Services CPU (Instance-based billing) [s]"]}
    assert doc["services"]["Cloud Run"] == {"skus": 2, "names": ["Services CPU (Instance-based billing) [s]", "Services Min Instance CPU (Request-based billing) [s]"]}
    assert doc["rules"]["gcp-armor-policies-and-rules"]["%| %cloud armor%polic%"] == {"matched": 1, "examples": ["Networking Cloud Armor Policy Charge"]}
    assert doc["rules"]["gcp-pubsub-retained-storage"]["%pub%sub | %retained%"]["matched"] == 1 and "Networking Traffic Egress [GiBy]" in doc["services"]["Networking"]["names"]
    assert not any("AAAA-BBBB-CCCC" in url for url in google.asked)
    assert gp.sku_names(s3=s3, google=google, now=lambda: 2_000, checks=checks) == {"skipped": "read less than a day ago"}
    assert "skipped" not in gp.sku_names(s3=s3, google=google, now=lambda: 2_000, checks={**checks, "new": ["cloud run | %cpu%"]})  # new words are looked up at once
    clock, later = iter([0, 0, 500, 500, 500, 500]), S3()  # the catalogue answers slowly: the first service is read, the others are named
    left = gp.sku_names(s3=later, google=google, now=lambda: next(clock), checks=checks)
    assert left == {"services": 1, "skus": 1, "rules": 4, "unmatched": 3, "not_read": 2} and later.held["sku_names"]["not_read"] == ["Cloud Run", "Networking"]
    again = gp.sku_names(s3=later, google=google, now=lambda: 600, checks=checks)  # the next run reads only what was left and keeps the rest
    assert again == {"services": 3, "skus": 5, "rules": 4, "unmatched": 1, "not_read": 0} and later.held["sku_names"]["rules"] == doc["rules"]

    class Prices(Google):  # the daily price read rewrites the file and carries the SKU names over
        def get(self, url, **params):
            return {"skus": []}
    gp.run(s3=s3, google=Prices(), now=lambda: 200_000)
    assert s3.held["read_at"] == "1970-01-03T07:33:20Z" and s3.held["sku_names"]["asked"] == sorted({p for v in checks.values() for p in v} | {"cloud run | %cpu%"})


def test_gemini_token_lines_are_checked_for_caching_batch_and_a_pro_model_giving_short_answers():
    lines = (every_day("Vertex AI", "Gemini 2.5 Pro Text Input - Predictions", 400, 400, unit="count")
             + every_day("Vertex AI", "Gemini 2.5 Pro Text Output - Predictions", 40, 40, unit="count")
             + every_day("Vertex AI", "Gemini 2.5 Flash Text Input - Predictions", 300, 30, unit="count")
             + every_day("Vertex AI", "Gemini 2.5 Flash Cached Text Input - Predictions", 100, 10, unit="count"))
    for r in lines:  # tokens: the cost as a count, enough for each model
        r["usage_amount"] = r["quantity"] = str(int(float(r["cost"])) * 1_000_000)
    recs, report = found(lines)
    ours = {(r["rule_id"], r["current"]) for r in report["recommendations"] if r["rule_id"] in go.TOKEN_RULES.values()}
    assert ours == {("gcp-gemini-caching", "Gemini 2.5 Pro"), ("gcp-gemini-batch-for-offline-work", "Gemini 2.5 Pro"), ("gcp-gemini-premium-short", "Gemini 2.5 Pro")}
    assert not any("token lines could not be run" in n for n in report["notes"])
