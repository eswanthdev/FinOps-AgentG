"""Optimize leaves out recommendations for deleted resources, and only those that AWS clearly says are gone."""
from types import SimpleNamespace

from costlens.agent import cloud_tools
from costlens.query import alive
from tests.test_dependencies import Refused
from tests.test_optimize_v2 import report

A, R = "111111111111", "eu-central-1"
KEY, LB = f"arn:aws:kms:{R}:{A}:key/k1", f"arn:aws:elasticloadbalancing:{R}:{A}:loadbalancer/app/x/1"


def rec(rid, arn=None, service="ec2", **more):
    return {"id": rid, "service": service, "kind": "resource", "account_id": A, "region": R, "resource_id": rid, "resource_arn": arn, "source_type": "costlens_rule", "monthly_savings_usd": 1.0, "counted": True, **more}


class Aws:
    """Only what is listed exists."""
    def __init__(self, **there):
        self.there, self.calls = there, []

    def __call__(self, service, account, region):
        def operation(name):
            def call(**arguments):
                self.calls.append((name, arguments))
                found = self.there.get(name, {})
                if isinstance(found, Exception):
                    raise found
                return found
            return call
        return type("Client", (), {"__getattr__": lambda _, name: operation(name)})()


def test_deleted_resources_are_found_by_kind():
    aws = Aws(describe_instances={"Reservations": [{"Instances": [{"InstanceId": "i-0a", "State": {"Name": "stopped"}}, {"InstanceId": "i-0b", "State": {"Name": "terminated"}}]}]},
              list_buckets={"Buckets": [{"Name": "kept"}]}, describe_key={"KeyMetadata": {"KeyState": "PendingDeletion"}}, describe_load_balancers=Refused("LoadBalancerNotFound"))
    rows = [rec("i-0a"), rec("i-0b"), rec("i-0c", f"arn:aws:ec2:{R}:{A}:instance/i-0c"), rec("vol-0d", service="ec2_other"), rec("kept", "arn:aws:s3:::kept", "s3"), rec("old", "arn:aws:s3:::old", "s3"), rec("k1", KEY, "kms"), rec("x", LB, "elb"), rec("thing", service="glue")]
    missing, unread = alive.gone(aws, rows)
    assert [r["id"] for r in rows if alive.target(r) in missing] == ["i-0b", "i-0c", "vol-0d", "old", "k1", "x"] and unread == 0


def test_a_refusal_never_hides_anything():
    rows = [rec("i-0a"), rec("i-0b"), rec("k1", KEY, "kms"), rec("b", "arn:aws:s3:::bucket", "s3")]
    missing, unread = alive.gone(Aws(describe_instances=Refused("UnauthorizedOperation"), describe_key=Refused("AccessDeniedException"), list_buckets=Refused("AccessDenied")), rows)
    assert missing == set() and unread == 4


def test_a_finding_about_a_region_goes_when_nothing_of_its_kind_is_left():
    ip = rec(f"{A}:{R}:ec2-public-ipv4-high-cost", service="ec2_other", component="Public IPv4")
    transfer = rec("EUC1-DataTransfer | RunInstances", service="ec2_other", component="Data transfer")
    assert alive.target(transfer) is None
    charge = rec("EUC1-PublicIPv4:InUseAddress | RunInstances", service="ec2_other", component="EC2-Other overall")
    assert alive.target(charge) == alive.target(ip)
    assert alive.gone(Aws(), [ip])[0] == {alive.target(ip)}
    assert alive.gone(Aws(describe_network_interfaces={"NetworkInterfaces": [{"Association": {"PublicIp": "203.0.113.1"}}]}), [ip])[0] == set()


def test_counts_and_savings_follow_and_costs_stay():
    old = {"state": "ok", "recommendations": [rec("i-0a"), rec("i-0b"), rec("vol-0c", service="ebs")], "notes": ["n"], "tabs": [{"key": "ec2", "label": "EC2", "recommendation_count": 2}, {"key": "ebs", "label": "EBS", "recommendation_count": 1}],
           "services": [{"key": "ec2", "monthly_cost_usd": 10.0, "recommendation_count": 2, "potential_monthly_savings_usd": 2.0}, {"key": "ebs", "monthly_cost_usd": None, "recommendation_count": 1, "potential_monthly_savings_usd": 1.0}],
           "totals": {"potential_monthly_savings_usd": 3.0, "recommendation_count": 3, "monthly_cost_usd": 10.0}, "governance": {"findings": [rec("i-0b", kind="governance")], "rules": []}}
    new = alive.prune(old, {alive.target(rec("i-0b")), alive.target(rec("vol-0c"))})
    assert new["totals"]["potential_monthly_savings_usd"] == 1.0 and new["totals"]["recommendation_count"] == 1 and new["totals"]["monthly_cost_usd"] == 10.0
    assert [s["key"] for s in new["services"]] == ["ec2"] and new["tabs"] == [{"key": "ec2", "label": "EC2", "recommendation_count": 1}] and new["governance"]["findings"] == []
    assert new["notes"][0].startswith("2 recommendations are not shown") and len(old["recommendations"]) == 3


def test_the_optimize_view_and_the_agent_lists_use_it(monkeypatch):
    full = report()
    first = next(r for r in full["recommendations"] if r["kind"] == "resource")
    first.update(account_id=A, region=R, resource_id="i-0abc", resource_arn=None)
    backend = SimpleNamespace(scope=SimpleNamespace(accounts=(first["account_id"],), workspace_id="w"), opportunities=lambda account="": {"status": "ok", "note": "Latest.", "opportunities": [first]})
    monkeypatch.setattr(cloud_tools, "_optimization_report", lambda b: full)
    monkeypatch.setattr(cloud_tools, "_read_clients", lambda: Aws())
    monkeypatch.setattr(cloud_tools, "_GONE", {})
    monkeypatch.setattr(alive, "gone", lambda clients, rows: ({alive.target(first)}, 0))
    shown = cloud_tools.dispatch(backend, "dashboard_optimization", {})["summary"]
    assert shown["totals"]["recommendation_count"] == len(full["recommendations"]) - 1 and first["id"] not in [r["id"] for r in shown["top_recommendations"]]
    listed = cloud_tools.dispatch(backend, "list_opportunities", {"account": ""})
    assert listed["opportunities"] == [] and "no longer exist" in listed["note"]
