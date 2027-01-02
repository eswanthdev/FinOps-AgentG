"""Written policies on live resources: any plain fact AWS returns can be checked, and a missing fact never passes."""
import json
from datetime import datetime, timedelta, timezone

from costlens import store
from costlens.agent import authored_rules, governance_inventory, policy_facts, policy_language

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
ONE = "111111111111"
SERVERS = [{"Instances": [
    {"InstanceId": "i-old", "InstanceType": "t3.small", "State": {"Name": "stopped"}, "StateTransitionReason": "User initiated (2026-11-20 12:00:00 GMT)", "LaunchTime": datetime(2026, 10, 1, tzinfo=timezone.utc),
     "Tags": [{"Key": "Owner Team", "Value": "shop"}], "Placement": {"AvailabilityZone": "us-east-1a"}, "SecurityGroups": [{"GroupId": "sg-1"}, {"GroupId": "sg-2"}]},
    {"InstanceId": "i-new", "InstanceType": "t3.small", "State": {"Name": "stopped"}, "StateTransitionReason": "User initiated (2026-12-09 12:00:00 GMT)", "LaunchTime": datetime(2026, 12, 1, tzinfo=timezone.utc)},
    {"InstanceId": "i-run", "InstanceType": "m5.large", "State": {"Name": "running"}, "StateTransitionReason": "", "LaunchTime": datetime(2026, 12, 1, tzinfo=timezone.utc)}]}]


class Aws:
    def __init__(self, denied=()):
        self.denied = set(denied)

    def describe_instances(self, **kw):
        return {"Reservations": SERVERS}

    def describe_regions(self, **kw):
        return {"Regions": [{"RegionName": "us-east-1"}]}

    def describe_addresses(self, **kw):
        return {"Addresses": [{"AllocationId": "eipalloc-1", "PublicIp": "1.2.3.4", "AssociationId": "a-1"}, {"AllocationId": "eipalloc-2", "PublicIp": "1.2.3.5"}]}

    def list_functions(self, **kw):
        return {"Functions": [{"FunctionName": "web", "Runtime": "python3.9", "MemorySize": 1024, "Architectures": ["arm64"], "LastModified": "2026-12-09T12:00:00.000+0000"}]} if "Marker" in kw else {
            "Functions": [{"FunctionName": "etl", "Runtime": "python3.12", "MemorySize": 128, "LastModified": "2026-12-18T12:00:00.000+0000"}], "NextMarker": "more"}

    def list_buckets(self, **kw):
        return {"Buckets": [{"Name": "logs", "CreationDate": datetime(2026, 1, 1, tzinfo=timezone.utc)}, {"Name": "site", "CreationDate": datetime(2026, 6, 1, tzinfo=timezone.utc)}]}

    def get_bucket_versioning(self, Bucket):
        if "versioning" in self.denied:
            raise PermissionError("no")
        return {"Status": "Enabled"} if Bucket == "logs" else {}

    def get_bucket_lifecycle_configuration(self, Bucket):
        if Bucket == "site":
            error = type("ClientError", (Exception,), {})("none")
            error.response = {"Error": {"Code": "NoSuchLifecycleConfiguration"}}
            raise error
        return {"Rules": [{"ID": "a"}]}


def test_every_plain_fact_of_a_resource_can_be_checked():
    found, errors = policy_facts.rows(Aws(), "ec2", ONE, "us-east-1", NOW)
    old = found[0]
    assert errors == [] and (old["service"], old["account"], old["region"], old["resource_id"]) == ("ec2", ONE, "us-east-1", "i-old")
    assert (old["state"], old["stopped_days"], old["instance_type"], old["launch_time_age_days"], old["tag_owner_team"], old["placement_availability_zone"], old["security_groups_count"]) == (
        "stopped", 29.0, "t3.small", 79.5, "shop", "us-east-1a", 2)
    assert (old["instance_family"], old["instance_size"], found[2]["instance_family"]) == ("t3", "small", "m5")
    assert found[1]["stopped_days"] == 10.0 and "stopped_days" not in found[2]  # a running server has not been stopped for any time
    assert [(r["resource_id"], r["associated"]) for r in policy_facts.rows(Aws(), "public_ip", ONE, "us-east-1", NOW)[0]] == [("eipalloc-1", True), ("eipalloc-2", False)]
    functions = policy_facts.rows(Aws(), "lambda", ONE, "us-east-1", NOW)[0]
    assert [(f["resource_id"], f["runtime"], f["memory_size"], f["architecture"], f["last_modified_age_days"]) for f in functions] == [("etl", "python3.12", 128, "x86_64", 1.0), ("web", "python3.9", 1024, "arm64", 10.0)]
    buckets, errors = policy_facts.rows(Aws(), "s3", ONE, "us-east-1", NOW)
    assert errors == [] and [(b["resource_id"], b["region"], b["versioning"], b["lifecycle_rule_count"]) for b in buckets] == [("logs", "global", "Enabled", 1), ("site", "global", "Off", 0)]
    denied, errors = policy_facts.rows(Aws({"versioning"}), "s3", ONE, "us-east-1", NOW)
    assert "versioning" not in denied[0] and len(errors) == 1 and "could not be read" in errors[0]  # what cannot be read is left out, and said
    assert "stopped_days" in policy_facts.guide() and "noncurrent_version_storage_percent" in policy_facts.guide()


def saved(conn, text, service, *groups):
    key = policy_language.key_for({"service": service, "any_of": [list(g) for g in groups]})
    authored_rules.save(conn, text, key)


def test_the_owners_three_examples_give_compliant_and_non_compliant_resources(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    saved(conn, "stopped for more than 20 days", "ec2", [{"field": "state", "op": "eq", "value": "stopped"}, {"field": "stopped_days", "op": "gt", "value": "20"}])
    saved(conn, "old versions above 75%", "s3", [{"field": "noncurrent_version_storage_percent", "op": "gt", "value": "75"}])
    saved(conn, "old python", "lambda", [{"field": "runtime", "op": "eq", "value": "python3.9"}])
    saved(conn, "a fact nobody has", "ec2", [{"field": "favourite_colour", "op": "eq", "value": "blue"}])
    report = {"registered_accounts": [ONE], "bucket_storage": [{"account_id": ONE, "bucket_name": "logs", "storage_bytes": str(10 * 1024 ** 3), "noncurrent_bytes": str(9 * 1024 ** 3)},
                                                              {"account_id": ONE, "bucket_name": "site", "storage_bytes": str(4 * 1024 ** 3), "noncurrent_bytes": "0"}]}
    collector = type("Collector", (), {"accounts": frozenset([ONE]), "regions": frozenset(["us-east-1"])})()
    governance_inventory.augment(conn, report, None, lambda: collector, lambda api, account, region: Aws())
    found = {r["instruction"]: r for r in authored_rules.results(conn, report)}
    stopped = found["stopped for more than 20 days"]
    assert (stopped["status"], stopped["checked"], stopped["failed"], stopped["passed"], stopped["unknown"]) == ("evaluated", 3, [f"i-old ({ONE}, us-east-1)"], 2, 0)
    assert "Checked in " + ONE + "/us-east-1" in stopped["limitation"] and "cannot be decided" not in stopped["limitation"] and stopped["compliant"] == [f"i-new ({ONE}, us-east-1)", f"i-run ({ONE}, us-east-1)"]
    old = found["old versions above 75%"]
    assert (old["status"], old["checked"], old["failed"], old["passed"]) == ("evaluated", 2, [f"logs ({ONE}, global)"], 1) and "all Regions" in old["limitation"]
    assert found["old python"]["failed"] == [f"web ({ONE}, us-east-1)"] and found["old python"]["passed"] == 1
    nobody = found["a fact nobody has"]
    assert (nobody["status"], nobody["failed"], nobody["passed"], nobody["unknown"]) == ("awaiting_evidence", [], 0, 3) and "No resource has the fact favourite_colour" in nobody["limitation"]
    without = {"registered_accounts": [ONE]}  # no Storage Lens figures: the share of old versions is unknown, never compliant
    governance_inventory.augment(conn, without, None, lambda: collector, lambda api, account, region: Aws())
    blind = {r["instruction"]: r for r in authored_rules.results(conn, without)}["old versions above 75%"]
    assert (blind["status"], blind["passed"], blind["unknown"]) == ("awaiting_evidence", 0, 2) and "Storage Lens figures are not connected" in blind["limitation"]
    no_role = {"registered_accounts": [ONE]}
    governance_inventory.augment(conn, no_role, None, lambda: collector, None)
    assert {r["instruction"]: r for r in authored_rules.results(conn, no_role)}["old python"]["status"] == "awaiting_evidence"


def test_a_policy_written_as_text_is_still_read_and_checked():
    text = 'Here is the policy: {"service":"s3","any_of":[[{"field":"noncurrent_version_storage_percent","op":"gt","value":"75"}]]}'
    client = type("Client", (), {"create": lambda self, prompt, messages, tools: type("Turn", (), {"content": [{"type": "text", "text": text}]})()})()
    assert policy_language.translate("old versions above 75%", client)["service"] == "s3"
    bad = type("Client", (), {"create": lambda self, prompt, messages, tools: type("Turn", (), {"content": [{"type": "text", "text": '{"service":"s3","any_of":[[{"field":"DROP TABLE","op":"gt","value":"1"}]]}'}]})()})()
    try:
        policy_language.translate("x", bad)
        raise AssertionError("an invalid field must be refused")
    except ValueError:
        pass
    seen = []
    type("C", (), {})
    spy = type("Client", (), {"create": lambda self, prompt, messages, tools: seen.append(prompt) or type("Turn", (), {"content": [{"type": "text", "text": "Which service do you mean?"}]})()})()
    try:
        policy_language.translate("make it better", spy)
    except ValueError as exc:
        assert "Which service" in str(exc)
    assert "stopped_days" in seen[0] and "call define_policy" in seen[0]


def test_a_policy_can_be_removed(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    saved(conn, "old python", "lambda", [{"field": "runtime", "op": "eq", "value": "python3.9"}])
    key = conn.execute("SELECT rule_key FROM gov_authored_rules").fetchone()["rule_key"]
    assert authored_rules.remove(conn, key) and not authored_rules.remove(conn, key) and authored_rules.results(conn, {}) == []


class Place:
    """One account and Region of a pretend organisation: what lives there, and what CloudWatch says about it."""
    REGIONS = ["ap-south-1", "eu-west-1", "us-east-1"]
    seen, windows = [], set()

    def __init__(self, api, account, region):
        self.api, self.account, self.region = api, account, region
        Place.seen.append((api, account, region))

    def describe_regions(self, **kw):
        return {"Regions": [{"RegionName": r} for r in self.REGIONS]}

    def describe_instances(self, **kw):
        if self.region == "eu-west-1":
            raise PermissionError("this Region is closed")
        old = datetime(2026, 10, 1, tzinfo=timezone.utc)
        return {"Reservations": [{"Instances": {
            "us-east-1": [{"InstanceId": "i-busy", "InstanceType": "m5.large", "State": {"Name": "running"}, "LaunchTime": old, "Tags": [{"Key": "Name", "Value": "Shop-API"}]},
                          {"InstanceId": "i-idle", "InstanceType": "m5.large", "State": {"Name": "running"}, "LaunchTime": old, "Tags": [{"Key": "Name", "Value": "dev-box"}]},
                          {"InstanceId": "i-young", "InstanceType": "m5.large", "State": {"Name": "running"}, "LaunchTime": datetime.now(timezone.utc) - timedelta(days=3)},
                          {"InstanceId": "i-off", "InstanceType": "m5.large", "State": {"Name": "stopped"}, "LaunchTime": old}],
            "ap-south-1": [{"InstanceId": "i-far", "InstanceType": "t3.micro", "State": {"Name": "running"}, "LaunchTime": old, "Tags": [{"Key": "Name", "Value": "DEV-far"}]}]}[self.region]}]}

    def describe_volumes(self, **kw):
        return {"Volumes": [{"VolumeId": "vol-" + self.region, "VolumeType": "gp2" if self.region == "ap-south-1" else "gp3", "State": "available", "Attachments": [],
                             "Encrypted": self.region == "us-east-1", "Size": 100, "CreateTime": datetime(2026, 1, 1, tzinfo=timezone.utc)}]}

    def list_functions(self, **kw):
        return {"Functions": [{"FunctionName": "nightly", "Runtime": "python3.12", "MemorySize": 128, "LastModified": "2026-01-01T00:00:00.000+0000"}] if self.region == "us-east-1" else []}

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, **kw):
        length = (EndTime - StartTime).days
        days = [StartTime + (EndTime - StartTime) * n / length for n in range(length)]
        figures = {"i-busy": [60.0] * 30, "i-idle": [2.0] * 22 + [90.0] + [1.0] * 7, "i-young": [1.0] * 30, "i-far": [3.0] * 30}  # one figure per day, the newest last
        out = []
        for q in MetricDataQueries:
            metric, name = q["MetricStat"]["Metric"], q["MetricStat"]["Metric"]["Dimensions"][0]["Value"]
            Place.windows.add((metric["Namespace"], q["MetricStat"]["Period"], length))
            values = figures.get(name, [])[-length:]
            out.append({"Id": q["Id"], "StatusCode": "Complete", "Timestamps": days[length - len(values):], "Values": values})
        return {"MetricDataResults": out}


def test_every_enabled_region_is_read_and_usage_is_known_only_where_it_was_measured(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    saved(conn, "idle for a week", "ec2", [{"field": "cpu_max_percent_7d", "op": "lt", "value": "5"}])
    saved(conn, "quiet for a month", "ec2", [{"field": "cpu_average_percent_30d", "op": "lt", "value": "10"}])
    saved(conn, "never ran in 30 days", "lambda", [{"field": "invocations_30d", "op": "eq", "value": "0"}])
    saved(conn, "dev servers", "ec2", [{"field": "tag_name", "op": "starts_with", "value": "dev"}])
    saved(conn, "disks not encrypted", "ebs", [{"field": "encrypted", "op": "eq", "value": "false"}])
    saved(conn, "disks nobody used", "ebs", [{"field": "read_operations_14d", "op": "eq", "value": "0"}, {"field": "write_operations_14d", "op": "eq", "value": "0"}])
    Place.seen.clear()
    report = {"registered_accounts": [ONE]}
    governance_inventory.augment(conn, report, None, lambda: None, lambda api, account, region: Place(api, account, region))
    found = {r["instruction"]: r for r in authored_rules.results(conn, report)}
    week, month = found["idle for a week"], found["quiet for a month"]
    # i-idle had one busy day 8 days ago, outside the last 7 days; i-young is 3 days old and i-off was never measured: both are not known
    assert week["failed"] == [f"i-far ({ONE}, ap-south-1)", f"i-idle ({ONE}, us-east-1)"] and week["compliant"] == [f"i-busy ({ONE}, us-east-1)"] and week["unknown"] == 2
    assert month["failed"] == [f"i-far ({ONE}, ap-south-1)", f"i-idle ({ONE}, us-east-1)"] and month["unknown"] == 2  # (22*2 + 90 + 7) / 30 = 4.7
    assert "Checked in 2 Regions of account " + ONE in week["limitation"] and ONE + "/eu-west-1 could not be read (PermissionError)" in week["limitation"] and week["truncated"]
    assert found["never ran in 30 days"]["failed"] == [f"nightly ({ONE}, us-east-1)"]  # a count with no measurement is zero
    assert found["dev servers"]["failed"] == [f"i-far ({ONE}, ap-south-1)", f"i-idle ({ONE}, us-east-1)"] and found["dev servers"]["passed"] == 1 and found["dev servers"]["unknown"] == 2
    assert found["disks not encrypted"]["failed"] == [f"vol-ap-south-1 ({ONE}, ap-south-1)", f"vol-eu-west-1 ({ONE}, eu-west-1)"] and found["disks not encrypted"]["passed"] == 1
    assert len(found["disks nobody used"]["failed"]) == 3 and "Checked in 3 Regions" in found["disks nobody used"]["limitation"]
    assert {("ec2", ONE, r) for r in Place.REGIONS} <= set(Place.seen) and ("cloudwatch", ONE, "eu-west-1") in Place.seen
    # one read of 30 days serves the 7-day and the 30-day policy about servers
    assert Place.windows == {("AWS/EC2", 86400, 30), ("AWS/Lambda", 86400, 30), ("AWS/EBS", 86400, 14)}


def test_the_operator_can_name_the_regions_and_usage_facts_are_told_to_the_model(monkeypatch, tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    saved(conn, "old python", "lambda", [{"field": "runtime", "op": "eq", "value": "python3.9"}])
    monkeypatch.setenv("COSTLENS_LIVE_REGIONS", "us-east-1, not a region")
    Place.seen.clear()
    report = {"registered_accounts": [ONE]}
    governance_inventory.augment(conn, report, None, lambda: None, lambda api, account, region: Place(api, account, region))
    assert Place.seen == [("lambda", ONE, "us-east-1")]  # no call for the list of Regions, and no CloudWatch call when no policy asks for usage
    assert "Checked in " + ONE + "/us-east-1." in authored_rules.results(conn, report)[0]["limitation"]
    guide = policy_language._guide()
    assert "cpu_max_percent_14d" in guide and "starts_with" in guide and "use 14 days" in guide
    row = {"name": "Shop-API", "size": 3}
    assert policy_language.compare(row, {"field": "name", "op": "contains", "value": "api"}) is True
    assert policy_language.compare(row, {"field": "name", "op": "not_contains", "value": "api"}) is False
    assert policy_language.compare(row, {"field": "name", "op": "ends_with", "value": "shop"}) is False
    assert policy_language.compare(row, {"field": "size", "op": "contains", "value": "3"}) is None  # text comparisons are for text only
    assert policy_language.compare(row, {"field": "missing", "op": "contains", "value": "x"}) is None
