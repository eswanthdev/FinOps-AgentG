from botocore.exceptions import ClientError

from costlens.agent import authored_rules, governance_inventory, policy_language
from costlens.store import connect
from costlens.workflow.access import AccessContext

ACCOUNT = "123456789012"
OTHER = "210987654321"
REGION = "eu-west-1"


class Client:
    def __init__(self, denied=False):
        self.denied = denied
        self.calls = []

    def describe_volumes(self, **kwargs):
        self.calls.append(("volumes", kwargs))
        if self.denied:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "DescribeVolumes")
        if not kwargs:
            return {"Volumes": [{"VolumeId": "vol-a", "VolumeType": "gp2", "State": "available", "Attachments": []}],
                    "NextToken": "next"}
        assert kwargs == {"NextToken": "next"}
        return {"Volumes": [{"VolumeId": "vol-b", "VolumeType": "gp3", "State": "in-use",
                             "Attachments": [{"State": "attached", "InstanceId": "i-1"}]}]}

    def describe_load_balancers(self, **kwargs):
        self.calls.append(("lbs", kwargs))
        if not kwargs:
            return {"LoadBalancers": [{"LoadBalancerArn": "lb-a", "Type": "application"}], "NextMarker": "next"}
        assert kwargs == {"Marker": "next"}
        return {"LoadBalancers": [{"LoadBalancerArn": "lb-b", "Type": "network"}]}

    def describe_target_groups(self, **kwargs):
        self.calls.append(("target_groups", kwargs))
        if kwargs["LoadBalancerArn"] == "lb-a":
            return {"TargetGroups": []}
        if "Marker" not in kwargs:
            return {"TargetGroups": [{"TargetGroupArn": "tg-1"}], "NextMarker": "next"}
        return {"TargetGroups": [{"TargetGroupArn": "tg-2"}]}


class Collector:
    accounts = frozenset([ACCOUNT, OTHER])
    regions = frozenset([REGION])

    def __init__(self, client):
        self._client = client
        self.scope_calls = []

    def client(self, service, account, region):
        self.scope_calls.append((service, account, region))
        return self._client


def saved(conn, service, field, value):
    spec = {"service": service, "any_of": [[{"field": field, "op": "eq", "value": value}]]}
    authored_rules.save(conn, service + " policy", policy_language.key_for(spec))


def test_live_policies_list_all_paginated_matching_resources_and_filter_scope():
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    saved(conn, "elb", "attached_target_group_count", "0")
    client = Client()
    collector = Collector(client)
    report = {"registered_accounts": [ACCOUNT], "service_checks": [],
              "volume_checks": {"volumes": [{"volume_id": "stale", "account": ACCOUNT, "region": REGION, "volume_type": "gp2"}]}}
    context = AccessContext("user", accounts=(ACCOUNT,))
    governance_inventory.augment(conn, report, context, lambda: collector)
    results = {r["instruction"]: r for r in authored_rules.results(conn, report)}
    assert results["ebs policy"]["failed"] == [f"vol-a ({ACCOUNT}, {REGION})"]
    assert results["ebs policy"]["checked"] == 2 and not results["ebs policy"]["truncated"]
    assert results["elb policy"]["failed"] == [f"lb-a ({ACCOUNT}, {REGION})"]
    assert results["elb policy"]["checked"] == 2
    assert all(call[1] == ACCOUNT for call in collector.scope_calls)
    assert ("lbs", {"Marker": "next"}) in client.calls
    assert ("target_groups", {"LoadBalancerArn": "lb-b", "Marker": "next"}) in client.calls


def test_inaccessible_scopes_and_unsupported_services_never_pass():
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    saved(conn, "glue", "public", "true")
    collector = Collector(Client(denied=True))
    report = {"registered_accounts": [ACCOUNT, "999999999999"], "service_checks": []}
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: collector)
    results = {r["instruction"]: r for r in authored_rules.results(conn, report)}
    assert results["ebs policy"]["status"] == "awaiting_evidence"
    assert results["ebs policy"]["truncated"]
    assert "ClientError" in results["ebs policy"]["limitation"]
    assert "not registered" in results["ebs policy"]["limitation"]
    assert results["glue policy"]["status"] == "awaiting_evidence"
    assert "cannot read glue resources yet" in results["glue policy"]["limitation"]  # a kind CostLens cannot read never passes


def test_missing_field_is_unknown_not_compliant():
    conn = connect(":memory:")
    saved(conn, "ebs", "encrypted", "true")
    report = {"registered_accounts": [ACCOUNT], "service_checks": []}
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: Collector(Client()))
    result = authored_rules.results(conn, report)[0]
    assert result["unknown"] == 2 and not result["failed"]
    assert result["status"] == "awaiting_evidence"


def test_missing_collector_and_team_access_fail_closed():
    for context in (AccessContext("admin", unrestricted=True), AccessContext("user", accounts=(ACCOUNT,), teams=("team",))):
        conn = connect(":memory:")
        saved(conn, "ebs", "volume_type", "gp2")
        report = {"registered_accounts": [ACCOUNT], "service_checks": []}
        def unavailable():
            raise ValueError("configuration absent")
        governance_inventory.augment(conn, report, context, unavailable)
        result = authored_rules.results(conn, report)[0]
        assert result["status"] == "awaiting_evidence" and result["truncated"]
        assert "not configured" in result["limitation"]


def cur(*volumes, truncated=False):
    return {"source": "CUR storage usage", "as_of": "2026-11-25", "truncated": truncated, "total_observed": len(volumes),
            "limitation": "Billing observations are not a complete or current volume inventory.",
            "volumes": [dict(volume_id=v, account=a, region=r, volume_type=t, observed_at="2026-11-25",
                             gp2_rule="Non-compliant" if t == "gp2" else "Pass", attachment_rule="Unknown")
                        for v, a, r, t in volumes]}


def test_without_live_access_cur_evidence_lists_gp2_volumes():
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    saved(conn, "elb", "attached_target_group_count", "0")
    report = {"registered_accounts": [ACCOUNT, OTHER], "service_checks": [],
              "volume_checks": cur(("vol-old", ACCOUNT, REGION, "gp2"), ("vol-new", OTHER, "eu-central-1", "gp3"),
                                   ("vol-x", "999999999999", REGION, "gp2"))}
    def unavailable():
        raise ValueError("configuration absent")
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), unavailable)
    results = {r["instruction"]: r for r in authored_rules.results(conn, report)}
    ebs = results["ebs policy"]
    assert ebs["failed"] == [f"vol-old ({ACCOUNT}, {REGION})"] and ebs["checked"] == 2
    assert ebs["status"] == "evaluated" and ebs["truncated"]
    assert ebs["source"] == "CUR storage usage" and ebs["as_of"] == "2026-11-25"
    assert "CUR billing evidence" in ebs["limitation"] and "not configured" not in ebs["limitation"]
    assert [v["volume_id"] for v in report["volume_checks"]["volumes"]] == ["vol-old", "vol-new"]
    elb = results["elb policy"]
    assert elb["status"] == "awaiting_evidence" and "DescribeTargetGroups" in elb["limitation"]
    assert elb["source"] is None and elb["as_of"] is None


def test_live_inventory_takes_precedence_over_cur_per_account_and_region():
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    report = {"registered_accounts": [ACCOUNT, OTHER], "service_checks": [],
              "volume_checks": cur(("vol-a", ACCOUNT, REGION, "gp3"), ("vol-stale", ACCOUNT, REGION, "gp2"),
                                   ("vol-other", OTHER, REGION, "gp2"), ("vol-far", ACCOUNT, "ap-south-1", "gp2"))}
    class LiveOnlyCollector(Collector):
        accounts = frozenset([ACCOUNT])
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: LiveOnlyCollector(Client()))
    result = authored_rules.results(conn, report)[0]
    assert sorted(result["failed"]) == sorted([f"vol-a ({ACCOUNT}, {REGION})", f"vol-other ({OTHER}, {REGION})",
                                               f"vol-far ({ACCOUNT}, ap-south-1)"])
    assert result["checked"] == 4
    assert result["source"] == "AWS live configuration + CUR storage usage"
    assert "Live AWS inventory covered 1" in result["limitation"]
    sources = {v["volume_id"]: v["source"] for v in report["volume_checks"]["volumes"]}
    assert sources["vol-a"] == "AWS live configuration" and sources["vol-other"] == "CUR storage usage"


def test_restricted_access_never_falls_back_to_unscoped_cur():
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    for context in (AccessContext("user", accounts=(OTHER,)), AccessContext("user", accounts=(ACCOUNT,), teams=("t",))):
        report = {"registered_accounts": [ACCOUNT, OTHER], "service_checks": [],
                  "volume_checks": cur(("vol-a", ACCOUNT, REGION, "gp2"), ("vol-b", OTHER, REGION, "gp2"))}
        def unavailable():
            raise ValueError("configuration absent")
        governance_inventory.augment(conn, report, context, unavailable)
        failed = authored_rules.results(conn, report)[0]["failed"]
        assert failed == ([f"vol-b ({OTHER}, {REGION})"] if not context.teams else [])


def test_successful_empty_scope_is_distinct_from_missing_evidence():
    class EmptyClient(Client):
        def describe_volumes(self, **kwargs):
            return {"Volumes": []}
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    report = {"registered_accounts": [ACCOUNT], "service_checks": []}
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: Collector(EmptyClient()))
    result = authored_rules.results(conn, report)[0]
    assert result["checked"] == 0 and result["status"] == "evaluated" and not result["truncated"]


def test_accounts_regions_and_partial_failures_keep_observed_matches():
    class PartitionCollector(Collector):
        regions = frozenset([REGION, "eu-central-1"])
        def client(self, service, account, region):
            self.scope_calls.append((service, account, region))
            return Client(denied=account == OTHER and region == REGION)
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    collector = PartitionCollector(Client())
    report = {"registered_accounts": [ACCOUNT, OTHER], "service_checks": []}
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: collector)
    result = authored_rules.results(conn, report)[0]
    assert len(collector.scope_calls) == 4
    assert len(result["failed"]) == 3 and result["checked"] == 6
    assert result["truncated"] and OTHER in result["limitation"] and REGION in result["limitation"]


def test_partial_target_groups_and_transitional_attachments_are_unknown():
    class PartialClient(Client):
        def describe_target_groups(self, **kwargs):
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "DescribeTargetGroups")
        def describe_volumes(self, **kwargs):
            return {"Volumes": [{"VolumeId": "vol-transition", "VolumeType": "gp2", "State": "in-use",
                                 "Attachments": [{"State": "attaching", "InstanceId": "i-1"}]}]}
    conn = connect(":memory:")
    saved(conn, "ebs", "attached", "false")
    saved(conn, "elb", "attached_target_group_count", "0")
    report = {"registered_accounts": [ACCOUNT]}
    governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: Collector(PartialClient()))
    results = {r["instruction"]: r for r in authored_rules.results(conn, report)}
    assert results["ebs policy"]["unknown"] == 1 and not results["ebs policy"]["failed"]
    assert results["elb policy"]["unknown"] == 2 and results["elb policy"]["truncated"]
    assert "Target groups unavailable" in results["elb policy"]["limitation"]


def test_page_and_resource_limits_do_not_claim_complete(monkeypatch):
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    for limit, value in (("MAX_PAGES", 1), ("MAX_RESOURCES", 1)):
        with monkeypatch.context() as patch:
            patch.setattr(governance_inventory, limit, value)
            report = {"registered_accounts": [ACCOUNT]}
            governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True), lambda: Collector(Client()))
            result = authored_rules.results(conn, report)[0]
            assert result["truncated"] and result["failed"] == [f"vol-a ({ACCOUNT}, {REGION})"]
            assert "Inventory incomplete" in result["limitation"]


def test_invalid_configuration_remains_unknown(monkeypatch):
    conn = connect(":memory:")
    saved(conn, "ebs", "volume_type", "gp2")
    for config in ('[]', '{"accounts":"123456789012","regions":["eu-west-1"]}', '{"accounts":["123456789012"],"regions":[]}'):
        monkeypatch.setenv("COSTLENS_COLLECTOR_CONFIG", config)
        report = {"registered_accounts": [ACCOUNT]}
        governance_inventory.augment(conn, report, AccessContext("admin", unrestricted=True))
        result = authored_rules.results(conn, report)[0]
        assert result["status"] == "awaiting_evidence" and result["truncated"]
