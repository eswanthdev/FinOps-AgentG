"""Actions in the Azure workspace: watch-only rules over the hourly Azure facts file, kept apart from the AWS rules. All data is made up."""
from datetime import datetime, timedelta, timezone

import pytest

from costlens import store
from costlens.workflow import automations as auto

SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
NOW = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)


def res(kind, name, facts, location="centralindia"):
    return {"id": f"/subscriptions/{SUB}/resourcegroups/app/providers/x/{name}", "type": "x", "kind": kind, "name": name, "subscription": SUB,
            "location": location, "facts": {"tags_read": True, **facts}}


DOC = {"complete": True, "errors": [], "resources": [
    res("disk", "old-disk", {"attached": False, "unattached_days": 20, "disk_size_gb": 128, "sku_name": "Premium_LRS"}),
    res("disk", "new-disk", {"attached": False, "unattached_days": 2, "disk_size_gb": 32, "sku_name": "StandardSSD_LRS"}),
    res("disk", "kept-disk", {"attached": False, "unattached_days": 40, "tag_costlens_keep": "yes"}),
    res("disk", "os-disk", {"attached": True, "unattached_days": 0}),
    res("disk", "west-disk", {"attached": False, "unattached_days": 30}, location="westeurope"),
    res("public_ip", "lonely-ip", {"associated": False, "ip_address": "20.1.2.3", "sku_name": "Standard"}),
    res("public_ip", "used-ip", {"associated": True}),
    res("app_service_plan", "voiceagentnew", {"apps": 1, "apps_running": 0, "sku_name": "P0v3"}),
    res("app_service_plan", "busy-plan", {"apps": 2, "apps_running": 1, "sku_name": "B1"}),
]}


def survey(kinds):
    return auto.azure_inventory(DOC, None, kinds)


def costs(resources):
    known = {"old-disk": 900, "lonely-ip": 300, "voiceagentnew": 3520}
    return {"costs": [{"nanos": known[r["id"].rsplit("/", 1)[-1]] * 10**9, "groups": {}} if r["id"].rsplit("/", 1)[-1] in known else None for r in resources],
            "left_out": 0}


def test_the_azure_catalogue_is_its_own_and_a_rule_is_checked_in_azure_words():
    assert [c["kind"] for c in auto.catalog("azure")] == ["azure_unattached_disk", "azure_unused_ip", "azure_empty_plan"]
    assert "azure_unattached_disk" not in [c["kind"] for c in auto.catalog()] and "cloud" not in auto.catalog("azure")[0]
    spec = auto.clean({"kind": "azure_unattached_disk", "name": "Disks", "accounts": [SUB], "regions": ["centralindia"]}, "azure")
    assert spec["cloud"] == "azure" and spec["wait_days"] == 7 and spec["snapshot_days"] == 30
    with pytest.raises(ValueError, match="catalogue"):
        auto.clean({"kind": "unattached_volume", "name": "x"}, "azure")  # an AWS rule is not offered in Azure
    with pytest.raises(ValueError, match="catalogue"):
        auto.clean({"kind": "azure_unused_ip", "name": "x"})  # nor an Azure rule in AWS
    with pytest.raises(ValueError, match="Subscriptions"):
        auto.clean({"kind": "azure_unused_ip", "name": "x", "accounts": ["123456789012"]}, "azure")
    with pytest.raises(ValueError, match="centralindia"):
        auto.clean({"kind": "azure_unused_ip", "name": "x", "regions": ["us-east-1"]}, "azure")
    with pytest.raises(ValueError, match="Nothing in Azure is changed"):
        auto.clean({"kind": "azure_unused_ip", "name": "x", "mode": "act"}, "azure")


def test_each_rule_finds_what_it_watches_with_the_wait_azure_gives_and_the_bills_money(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    disks = auto.save(conn, "amy", {"kind": "azure_unattached_disk", "name": "Disks", "regions": ["centralindia"]}, NOW.isoformat(), "azure")
    ips = auto.save(conn, "amy", {"kind": "azure_unused_ip", "name": "Addresses"}, NOW.isoformat(), "azure")
    plans = auto.save(conn, "amy", {"kind": "azure_empty_plan", "name": "Plans"}, NOW.isoformat(), "azure")
    assert auto.check_all(conn, survey, costs, NOW, cloud="azure") == {"rules": 3, "would_act": 1}  # the old disk; the rest wait
    found = {r["name"]: auto.latest(conn, r["id"]) for r in auto.stored(conn, "azure")}
    d = found["Disks"]
    assert [(i["name"], i["days"], i["what"], i.get("cost_cents")) for i in d["would_act"]] == [("old-disk", 20, "128 GiB Premium_LRS", 90000)]  # 20 days, from Azure
    assert [(i["name"], i["days"]) for i in d["waiting"]] == [("new-disk", 2)] and d["kept"] == 1 and d["saving_cents"] == 90000  # west-disk is outside the location
    assert [(i["name"], i["what"]) for i in found["Addresses"]["waiting"]] == [("lonely-ip", "20.1.2.3")]  # seen for the first time today: it waits 7 days
    p = found["Plans"]
    assert [(i["name"], i["what"]) for i in p["waiting"]] == [("voiceagentnew", "P0v3 · 1 stopped app")] and p["would_act"] == []
    # a week later the address and the plan have waited long enough; nothing in Azure was ever changed
    later = NOW + timedelta(days=8)
    auto.check_all(conn, survey, costs, later, cloud="azure")
    assert auto.latest(conn, plans["id"])["saving_cents"] == 352000 and [i["name"] for i in auto.latest(conn, ips["id"])["would_act"]] == ["lonely-ip"]
    assert auto.latest(conn, disks["id"])["would_act"][0]["days"] == 20  # the facts above still say 20; the real file is rewritten every hour


def test_aws_and_azure_rules_never_meet(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    aws = auto.save(conn, "amy", {"kind": "unused_address", "name": "AWS addresses"}, NOW.isoformat())
    azure = auto.save(conn, "amy", {"kind": "azure_unused_ip", "name": "Azure addresses"}, NOW.isoformat(), "azure")
    assert [r["name"] for r in auto.stored(conn)] == ["AWS addresses"] and [r["name"] for r in auto.stored(conn, "azure")] == ["Azure addresses"]
    with pytest.raises(ValueError, match="no longer exists"):
        auto.remove(conn, aws["id"], "amy", "now", "azure")
    with pytest.raises(ValueError, match="no longer exists"):
        auto.save(conn, "amy", {"id": azure["id"], "kind": "unused_address", "name": "x"}, "now")
    seen = []
    auto.check_all(conn, lambda kinds: seen.append(set(kinds)) or {}, None, NOW)  # the AWS check reads AWS kinds only
    assert all(not k.startswith("azure_") for k in seen[0])


def test_the_facts_file_not_read_yet_is_said():
    found = auto.azure_inventory(None, "The Azure resources have not been read yet.", {"azure_disk", "ebs"})
    assert set(found) == {"azure_disk"} and found["azure_disk"]["errors"] == ["The Azure resources have not been read yet."]


from .test_server import call, server  # noqa: E402,F401 - fixtures

H = {"X-CostLens-Cloud": "azure"}


def test_the_routes_keep_azure_rules_in_the_azure_workspace(server, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from costlens import cloud_app
    from costlens.agent import azure_policy
    from costlens.query import azure_policy_costs
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "azure_backend", lambda: SimpleNamespace(scope=SimpleNamespace(reference_date="2026-12-22"), currency="INR"))
    monkeypatch.setattr(azure_policy, "load", lambda s3=None: (DOC, None))
    monkeypatch.setattr(azure_policy_costs, "costs", lambda backend, resources, start, end, definition=None: costs(resources))
    page = call(server, "GET", "/api/automations", None, H)[1]
    assert page["cloud"] == "azure" and [c["kind"] for c in page["catalog"]] == ["azure_unattached_disk", "azure_unused_ip", "azure_empty_plan"] and page["rules"] == []
    preview = call(server, "POST", "/api/automations/preview", {"kind": "azure_unattached_disk", "name": "Disks"}, H)[1]
    assert preview["would_act_count"] == 2 and preview["saving_cents"] == 90000  # old-disk priced; west-disk not on the bill
    saved = call(server, "POST", "/api/automations", {"kind": "azure_empty_plan", "name": "Plans"}, H)[1]
    assert saved["note"] == ""
    rules = call(server, "GET", "/api/automations", None, H)[1]["rules"]
    assert [r["name"] for r in rules] == ["Plans"] and rules[0]["latest"]["waiting_count"] == 1
    assert call(server, "GET", "/api/automations")[1]["rules"] == []  # not in the AWS workspace
    assert call(server, "POST", "/api/automations", {"kind": "unattached_volume", "name": "x"}, H)[0] == 400
    assert call(server, "POST", "/api/automations/delete", {"id": rules[0]["id"]})[0] == 400  # AWS cannot remove an Azure rule
    assert call(server, "POST", "/api/automations/delete", {"id": rules[0]["id"]}, H)[1] == {"removed": True}
