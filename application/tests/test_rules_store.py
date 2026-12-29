"""The Optimize rules live in one table (owner's decision, 29 December 2026): pk = cloud, sk = rule id, earlier versions as <id>#v<n>.
Only the CostLens team edits them; every edit is a new version, conditional on the one the editor saw."""
import json

import pytest

from costlens import rules_store
from costlens.query import azure_optimize, gcp_optimize, kubernetes_rules, optimization_rules


class FakeTable:
    """The DynamoDB calls rules_store makes, with the conditions it relies on."""

    def __init__(self):
        self.items = {}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, ExclusiveStartKey=None, IndexName=None):
        if IndexName == "by-service":
            want = ExpressionAttributeValues[":s"]["S"]
            return {"Items": [i for _, i in sorted(self.items.items()) if i.get("svc", {}).get("S") == want]}
        pk = ExpressionAttributeValues[":p"]["S"]
        prefix = ExpressionAttributeValues.get(":s", {}).get("S", "")
        return {"Items": [i for (p, s), i in sorted(self.items.items()) if p == pk and s.startswith(prefix)]}

    def get_item(self, TableName, Key, ConsistentRead=False):
        found = self.items.get((Key["pk"]["S"], Key["sk"]["S"]))
        return {"Item": found} if found else {}

    def put_item(self, TableName, Item, ConditionExpression=None):
        key = (Item["pk"]["S"], Item["sk"]["S"])
        if ConditionExpression == "attribute_not_exists(sk)" and key in self.items:
            raise RuntimeError("ConditionalCheckFailed")
        self.items[key] = Item

    def transact_write_items(self, TransactItems):
        for t in TransactItems:  # all conditions first, as DynamoDB does
            item, key = t["Put"]["Item"], (t["Put"]["Item"]["pk"]["S"], t["Put"]["Item"]["sk"]["S"])
            if t["Put"]["ConditionExpression"] == "attribute_not_exists(sk)" and key in self.items:
                raise RuntimeError("TransactionCanceled")
            if t["Put"]["ConditionExpression"] == "version = :v" and self.items[key]["version"] != t["Put"]["ExpressionAttributeValues"][":v"]:
                raise RuntimeError("TransactionCanceled")
        for t in TransactItems:
            item = t["Put"]["Item"]
            self.items[(item["pk"]["S"], item["sk"]["S"])] = item


@pytest.fixture
def table(monkeypatch):
    db = FakeTable()
    monkeypatch.setenv("COSTLENS_RULES_STORE", "costlens-rules")
    monkeypatch.delenv("COSTLENS_STATE_URI", raising=False)
    monkeypatch.setattr(rules_store, "_client", lambda: db)
    rules_store.forget()
    yield db
    monkeypatch.delenv("COSTLENS_RULES_STORE")
    rules_store.forget()


def fixtures(cloud):
    from pathlib import Path
    return json.loads((Path(__file__).with_name("fixtures") / "rules" / f"{cloud}.json").read_text())


def test_no_rule_list_ships_with_the_code():
    from pathlib import Path
    root = Path(rules_store.__file__).parent
    assert not list(root.rglob("*catalogue*.json")) and not list(root.rglob("optimization_definitions.json"))
    assert not hasattr(azure_optimize, "OLD_SNAPSHOT_DAYS") and not hasattr(gcp_optimize, "MEASURED_DAYS")
    assert not hasattr(kubernetes_rules, "MIN_HOURS") and isinstance(azure_optimize.RULES, rules_store.Texts)


def test_seed_adds_only_what_is_missing_and_never_touches_an_edited_rule(table):
    docs = fixtures("azure")
    assert rules_store.seed("azure", docs, db=table) == {"cloud": "azure", "added": len(docs), "already_there": 0}
    edited = rules_store.write("azure", "az-snapshot-old", {"parameters": {"old_snapshot_days": 180}}, "team@costlens", "Longer for audits", 1, db=table)
    assert edited["version"] == 2 and edited["parameters"]["old_snapshot_days"] == 180
    again = rules_store.seed("azure", docs, db=table)
    assert again["added"] == 0 and rules_store.param("azure", "az-snapshot-old", "old_snapshot_days") == 180
    assert azure_optimize.RULES["az-snapshot-old"][0] == "Disk snapshot older than 180 days"


def test_every_edit_is_a_version_with_history_and_a_stale_edit_is_refused(table):
    rules_store.seed("gcp", fixtures("gcp"), db=table)
    rules_store.write("gcp", "gcp-ip-unused", {"enabled": False}, "a@costlens", "Not wanted for now", 1, db=table)
    with pytest.raises(Exception):
        rules_store.write("gcp", "gcp-ip-unused", {"enabled": True}, "b@costlens", "Back on", 1, db=table)  # b read version 1
    rules_store.write("gcp", "gcp-ip-unused", {"enabled": True}, "b@costlens", "Back on", 2, db=table)
    past = rules_store.history("gcp", "gcp-ip-unused", db=table)
    assert [p["version"] for p in past] == [2, 1] and past[0]["enabled"] is False and past[0]["edited_by"] == "a@costlens"
    assert rules_store.by_id("gcp")["gcp-ip-unused"]["version"] == 3


def test_a_switched_off_rule_is_not_checked_and_only_its_own_thresholds_change(table):
    rules_store.seed("gcp", fixtures("gcp"), db=table)
    assert "gcp-ip-unused" in gcp_optimize.RULES
    rules_store.write("gcp", "gcp-ip-unused", {"enabled": False}, "a@costlens", "Off", 1, db=table)
    assert "gcp-ip-unused" not in gcp_optimize.RULES and gcp_optimize.RULES.get("gcp-ip-unused") is None
    with pytest.raises(ValueError, match="own thresholds"):
        rules_store.write("gcp", "gcp-snapshot-old", {"parameters": {"new_knob": 1}}, "a@costlens", "x", 1, db=table)
    with pytest.raises(ValueError, match="stay a int"):
        rules_store.write("gcp", "gcp-snapshot-old", {"parameters": {"old_snapshot_days": "ninety"}}, "a@costlens", "x", 1, db=table)
    with pytest.raises(ValueError, match="cannot be changed"):
        rules_store.write("gcp", "gcp-snapshot-old", {"id": "other"}, "a@costlens", "x", 1, db=table)
    with pytest.raises(ValueError, match="Say why"):
        rules_store.write("gcp", "gcp-snapshot-old", {"enabled": False}, "a@costlens", "", 1, db=table)


def test_kubernetes_thresholds_come_from_the_table(table):
    rules_store.seed("k8s", fixtures("k8s"), db=table)
    assert kubernetes_rules._s("min_hours") == 24 and str(kubernetes_rules._s("cpu_headroom")) == "1.25"
    rules_store.write("k8s", "_settings", {"parameters": {"min_hours": 48}}, "a@costlens", "Two days", 1, db=table)
    assert kubernetes_rules._s("min_hours") == 48
    assert kubernetes_rules._learn("k8s-spot", "gcp").startswith("https://cloud.google.com/")


def test_an_aws_rule_edit_reaches_the_checks(table):
    docs = fixtures("aws")
    rules_store.seed("aws", docs, db=table)
    rule = next(d for d in docs if d.get("definition", {}).get("cur_check") and d["id"] in optimization_rules.CHECKS
                and optimization_rules.CHECKS[d["id"]].get("cur_check"))
    rules = optimization_rules.Rules.bundled()
    assert rules.source["type"] == "dynamodb" and rule["id"] in rules.by_id
    rules_store.write("aws", rule["id"], {"enabled": False}, "a@costlens", "Off", 1, db=table)
    assert optimization_rules.Rules.bundled().by_id[rule["id"]]["enabled"] is False


def test_the_last_copy_is_used_when_the_table_cannot_be_read(table, monkeypatch):
    rules_store.seed("azure", fixtures("azure"), db=table)
    monkeypatch.setattr(rules_store, "_client", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    rules_store.forget()
    monkeypatch.setattr(rules_store, "_last_snapshot", lambda cloud: fixtures(cloud))
    assert len(rules_store.documents("azure")) == len(fixtures("azure")) and rules_store.source("azure")["type"] == "last copy"
    monkeypatch.setattr(rules_store, "_last_snapshot", lambda cloud: None)
    rules_store.forget()
    with pytest.raises(rules_store.RulesUnavailable):
        rules_store.documents("azure")


def test_only_the_costlens_team_may_edit(monkeypatch):
    monkeypatch.setenv("COSTLENS_RULE_EDITORS", "Team@CostLens.example, two@costlens.example")
    assert rules_store.may_edit("team@costlens.example") and rules_store.may_edit(" TWO@costlens.example ")
    assert not rules_store.may_edit("admin@customer.example") and not rules_store.may_edit(None)
    monkeypatch.setenv("COSTLENS_RULE_EDITORS", "")
    assert not rules_store.may_edit("team@costlens.example")


def test_the_routes_let_everyone_read_and_only_the_team_edit(tmp_path, monkeypatch):
    """Customers and their administrators read the rules; a change from anyone outside COSTLENS_RULE_EDITORS is refused."""
    import threading
    import urllib.request
    from costlens.server import serve
    monkeypatch.delenv("COSTLENS_RULE_EDITORS", raising=False)
    httpd = serve(str(tmp_path / "s.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        got = json.loads(urllib.request.urlopen(base + "/api/rules").read())
        assert got["cloud"] == "aws" and len(got["rules"]) > 600 and got["can_edit"] is False
        assert any(r.get("checked") for r in got["rules"]) and any(r.get("checked") is False for r in got["rules"])
        assert got["services"][0] == {"service": "rds", "rules": 81, "on": got["services"][0]["on"]} and len(got["services"]) == len({rules_store.service_of("aws", d) for d in rules_store.documents("aws")})
        rds = json.loads(urllib.request.urlopen(base + "/api/rules?service=rds").read())
        assert rds["service"] == "rds" and len(rds["rules"]) == 81
        with pytest.raises(urllib.error.HTTPError) as bad:
            urllib.request.urlopen(base + "/api/rules?service=rds%27%20or")
        assert bad.value.code == 400
        k8s = json.loads(urllib.request.urlopen(base + "/api/kubernetes/rules").read())
        assert k8s["cloud"] == "k8s" and {r["id"] for r in k8s["rules"]} >= {"_settings", "k8s-rightsize"}
        ask = urllib.request.Request(base + "/api/rules/edit", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"id": "k8s-spot", "set": "k8s", "changes": {"enabled": False}, "note": "x", "version": 1}).encode())
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(ask)
        assert refused.value.code == 403 and "CostLens team" in json.loads(refused.value.read())["error"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_one_services_rules_are_one_query_on_the_service_index(table):
    """Only the current version of a rule is in the index; a new version keeps it there under the same service."""
    rules_store.seed("aws", fixtures("aws"), db=table)
    rules_store.seed("azure", fixtures("azure"), db=table)
    rds = rules_store.of_service("aws", "rds", db=table)
    assert len(rds) == 81 and all(r["id"].startswith(("rds-", "aurora")) or "rds" in r["id"] for r in rds)
    moved = {r["id"] for r in rules_store.of_service("aws", "ec2-other", db=table)}
    assert "ebs-gp2-to-gp3" in moved  # the code moved EBS rules under EC2-Other; the index follows the code
    vms = rules_store.of_service("azure", "virtual-machine", db=table)
    assert {r["id"] for r in vms} >= {"az-vm-stopped", "az-vm-underused"}
    rules_store.write("azure", "az-vm-stopped", {"enabled": False}, "a@costlens", "Off", 1, db=table)
    again = rules_store.of_service("azure", "virtual-machine", db=table)
    assert len(again) == len(vms) and next(r for r in again if r["id"] == "az-vm-stopped")["version"] == 2
    listed = {s["service"]: s for s in rules_store.services("azure")}
    assert listed["virtual-machine"]["rules"] == len(vms) and listed["virtual-machine"]["on"] == len(vms) - 1 and "settings" not in listed


def test_the_folder_gives_the_same_services_without_a_table():
    rules_store.forget()
    assert {r["id"] for r in rules_store.of_service("gcp", "cloud-sql-instance")} >= {"gcp-sql-idle", "gcp-sql-stopped"}
