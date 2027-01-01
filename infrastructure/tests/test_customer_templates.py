"""A customer's account read from the CostLens account: what the two sides may do."""
import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
CUSTOMER = (INFRA / "customer" / "customer-account.yaml").read_text(encoding="utf-8")
OURS = (INFRA / "customer" / "costlens-customer-lake.yaml").read_text(encoding="utf-8")
APP = (INFRA / "us-east-1" / "costlens-app.yaml").read_text(encoding="utf-8")


def test_customer_templates_name_no_account_or_person():
    for text in (CUSTOMER, OURS):
        assert not re.search(r"\b\d{12}\b", text) and not re.search(r"[\w.]+@(?!\[)[a-z0-9-]+\.com", text)


def test_the_read_role_opens_only_with_the_external_id_for_named_roles():
    role = CUSTOMER.split("  ReadRole:")[1].split("Outputs:")[0]
    assert '"sts:ExternalId": !Ref ExternalId' in role and "role/${CostLensRolePrefix}-*" in role
    assert "AdministratorAccess" not in CUSTOMER and "PowerUserAccess" not in CUSTOMER
    allowed = role.split("read-billing-figures")[1].split("never-read-contents")[0]
    assert not re.search(r":(Create|Delete|Put|Update|Modify|Purchase|Terminate|Stop|Run)[A-Za-z*]*\"", allowed), "billing access is read-only"
    assert "savingsplans:CreateSavingsPlan" in role.split("Effect: Deny")[1], "buying is denied outright"


def test_each_customer_bucket_lets_only_the_costlens_roles_read():
    for bucket in ("CurBucket", "CohBucket", "ComputeOptimizerBucket", "StorageLensBucket"):
        policy = re.split(r"\n  [A-Z]", CUSTOMER.split(f"      Bucket: !Ref {bucket}\n")[1])[0]
        reads = policy.split("Sid: CostLensReads")[1].split("- Sid:")[0]
        assert 'Action: ["s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"]' in reads and "role/${CostLensRolePrefix}-*" in reads
        assert "HttpsOnly" in policy
    assert CUSTOMER.count("BlockPublicPolicy: true") == 4 and CUSTOMER.count("DeletionPolicy: Retain") == 4


def test_the_setup_skips_what_is_on_and_never_fails_the_stack():
    setup = CUSTOMER.split("  Setup:")[1].split("  AutomationRole:")[0]
    steps = setup.split("def handler")[1].split('Kind") == "organization"')[1].split("return answer(event, \"Management")[1]
    assert steps.count('status="FAILED"') == 1 and "bill_failed" in steps and "cfnresponse" not in setup, "of the set-up steps only the bill export may fail the stack"
    for words in ("already on", "already there", "NOT DONE, tried again every hour", "bcm-data-exports.amazonaws.com", "delete_export"):
        assert words in setup, words
    assert "HubExport" not in CUSTOMER and "CohExport:" not in CUSTOMER and "AWS::BCMDataExports::Export" not in CUSTOMER, "CloudFormation offers that type in only a few Regions"
    assert "bcm-data-exports:${AWS::Region}" not in CUSTOMER, "Data Exports is always us-east-1"
    assert "SetupResult" in CUSTOMER and "rate(1 hour)" in CUSTOMER
    role = CUSTOMER.split("  AutomationRole:")[1].split("  SetupCheck:")[0]
    assert not re.search(r"(Delete|Terminate|Stop|Purchase|Create|Update)", role), "the schedules only read, export and start the setup check"
    assert CUSTOMER.count("aws-sdk:computeoptimizer:export") == 8


def _setup(monkeypatch, broken=(), on=False, children=False, payer="111111111111"):
    """Run the setup code from the template against stand-ins for AWS."""
    import json
    import sys
    import textwrap
    import types
    calls, sent = [], []

    class Client:
        def __init__(self, name): self.name = name
        def __getattr__(self, op):
            def run(**kw):
                calls.append(op)
                if op in broken: raise RuntimeError("AccessDenied " + op)
                if op == "create_service_linked_role" and on: raise RuntimeError("Service role name has been taken in this account")
                if op == "get_enrollment_status": return {"status": "Active" if on else "Inactive"}
                if op == "get_preferences" and not on and "update_hub" not in calls: raise RuntimeError("not enrolled")
                if op == "update_enrollment_status" and self.name == "cost-optimization-hub": calls.append("update_hub")
                if op == "update_enrollment_status": calls.append(("members", kw.get("includeMemberAccounts")))
                if op == "describe_organization": return {"Organization": {"MasterAccountId": payer, "FeatureSet": "ALL", "Arn": "arn:aws:organizations::1:organization/o-x"}}
                if op == "describe_organizations_access": return {"Status": "DISABLED"}
                if op == "list_roots": return {"Roots": [{"Id": "r-ab12"}]}
                return {}
            return run
        def get_paginator(self, name):
            if name == "list_aws_service_access_for_organization":
                return types.SimpleNamespace(paginate=lambda: [{"EnabledServicePrincipals": []}])
            return types.SimpleNamespace(paginate=lambda: [{"Exports": [{"ExportName": n, "ExportArn": "arn"} for n in ("p-coh", "p-cur")] if on else []}])
    code = CUSTOMER.split("        ZipFile: |\n")[1].split("  TurnOn:")[0]
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name, **kw: Client(name)))
    for k, v in {"EXPORT": "p-coh", "BUCKET": "b", "CUR_EXPORT": "p-cur", "CUR_BUCKET": "c", "REGION": "ap-south-1",
                 "CHILDREN": "Yes" if children else "No", "ACCOUNT": "111111111111"}.items(): monkeypatch.setenv(k, v)
    space = {}
    exec(compile(textwrap.dedent(code), "setup", "exec"), space)
    monkeypatch.setattr(space["time"], "sleep", lambda _: None)
    monkeypatch.setattr(space["urllib"].request, "urlopen", lambda req, timeout: sent.append(json.loads(req.data)) or types.SimpleNamespace(read=lambda: b""))
    event = {"RequestType": "Create", "ResponseURL": "https://example.com", "StackId": "s", "RequestId": "r", "LogicalResourceId": "TurnOn"}
    return space["handler"], event, calls, sent


def test_setup_turns_on_what_is_off(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch)
    handler(event, None)
    assert sent[0]["Status"] == "SUCCESS" and sent[0]["Data"]["Summary"] == "Data Exports role: created; Bill export: created; Compute Optimizer: turned on; Cost Optimization Hub: turned on; Hub export: created"


def test_setup_changes_nothing_when_everything_is_on(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, on=True)
    handler(event, None)
    assert sent[0]["Data"]["Summary"].count("already") == 5 and "update_enrollment_status" not in calls and "create_export" not in calls


def test_setup_reports_what_it_could_not_do_and_still_succeeds(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, broken=("update_enrollment_status", "create_service_linked_role"))
    handler(event, None)
    assert sent[0]["Status"] == "SUCCESS" and sent[0]["Data"]["Summary"].count("NOT DONE") == 3
    handler({"RequestType": "Check"}, None)  # the hourly check has nobody to answer
    assert len(sent) == 1


def test_in_a_payer_account_the_services_cover_every_child_account(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, children=True)
    handler(event, None)
    assert sent[0]["Status"] == "SUCCESS" and sent[0]["Data"]["Summary"].count("turned on for all accounts") == 2
    assert calls.count(("members", True)) == 2 and "enable_aws_service_access" in calls


def test_child_accounts_need_the_management_account(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, children=True)
    handler({**event, "LogicalResourceId": "Organization", "ResourceProperties": {"Kind": "organization"}}, None)
    assert sent[-1]["Status"] == "SUCCESS" and sent[-1]["Data"]["RootId"] == "r-ab12" and "activate_organizations_access" in calls
    assert sent[-1]["Data"]["OrgArn"].endswith("o-x") and "AwsOrg: !If [Children, {Arn: !GetAtt Organization.OrgArn}" in CUSTOMER, "Storage Lens covers every account"
    handler({**event, "RequestType": "Delete", "ResourceProperties": {"Kind": "organization"}}, None)
    assert sent[-1]["Status"] == "SUCCESS" and "delete_export" not in calls, "removing the check never removes the exports"
    handler, event, calls, sent = _setup(monkeypatch, children=True, payer="222222222222")
    handler({**event, "ResourceProperties": {"Kind": "organization"}}, None)
    assert sent[-1]["Status"] == "FAILED" and "management (payer) account" in sent[-1]["Reason"]


def test_the_child_account_role_is_read_only_like_the_payer_one():
    child = CUSTOMER.split("  ChildRoles:")[1].split("Outputs:")[0]
    assert "PermissionModel: SERVICE_MANAGED" in child and "AutoDeployment: {Enabled: true" in child and "Condition: Children" in child
    assert '"sts:ExternalId": !Ref ExternalId' in child and "role/${CostLensRolePrefix}-*" in child and "ExternalId: {Type: String, NoEcho: true}" in child
    allowed = child.split("read-figures")[1].split("never-read-contents")[0]
    assert not re.search(r":(Create|Delete|Put|Update|Modify|Purchase|Terminate|Stop|Run)[A-Za-z*]*\"", allowed)
    denied = child.split("never-read-contents")[1]
    payer_denied = CUSTOMER.split("  ReadRole:")[1].split("never-read-contents")[1].split("Outputs:")[0].split("  Organization:")[0]
    assert re.findall(r'Action: \[.*\]', denied) == re.findall(r'Action: \[.*\]', payer_denied), "both roles refuse the same contents"
    assert CUSTOMER.count('"IncludeMemberAccounts": ${Members}') == 8


def test_our_side_never_writes_to_the_customer():
    role = OURS.split("  RefreshRole:")[1].split("  RefreshLogs:")[0]
    for line in role.splitlines():
        if "${CustomerPrefix}" in line:
            assert re.search(r'Action: "s3:(ListBucket|GetObject)"', line), line
    assert "compute-optimizer:" not in role and "export_" not in OURS


def test_the_site_template_is_unchanged_without_a_customer():
    assert 'CustomerAccountId: {Type: String, Default: ""' in APP and 'SecondFactor: {Type: String, Default: "OFF"' in APP
    assert APP.count("!If [HasCustomer, {Effect: Allow") == 2 and APP.count("COSTLENS_CUSTOMER_ACCOUNT: !Ref CustomerAccountId") == 3  # the web, jobs and chat functions
    assert 'Resource: !Sub "arn:aws:iam::${CustomerAccountId}:role/${CustomerLakePrefix}-reader"' in APP and 'RoleName: !Sub "${Prefix}-reader"' in CUSTOMER


def test_the_image_build_refuses_a_commit_that_lacks_what_is_live():
    text = (INFRA / "us-east-1" / "costlens-build.yaml").read_text(encoding="utf-8")
    spec = text[text.index("BuildSpec:"):]
    assert spec.index("git checkout") < spec.index('git merge-base --is-ancestor "$LIVE" "$COMMIT"') < spec.index("docker build")  # refused before anything is built
    assert "exit 1" in spec and '"$REPLACES" != "$LIVE"' in spec
    assert 'Action: "cloudformation:DescribeStacks", Resource: !Sub "arn:${AWS::Partition}:cloudformation:${AWS::Region}:${AWS::AccountId}:stack/${SiteStack}/*"' in text


CONFIG_MAP = (INFRA / "customer" / "config-map.yaml").read_text(encoding="utf-8")


def test_the_config_map_records_paid_types_only_and_adds_only_a_query_right():
    assert not re.search(r"\b\d{12}\b", CONFIG_MAP)
    read = CONFIG_MAP.split("  ReadRecorded:")[1].split("Outputs:")[0]
    assert 'Action: "config:SelectResourceConfig"' in read and read.count("Action:") == 1, "the CostLens role gains one query right and nothing else"
    paid = CONFIG_MAP.split('PAID = """')[1].split('"""')[0]
    assert "IAM::" not in paid and "KMS::" not in paid and "EC2::Instance" in paid and "RDS::DBInstance" in paid
    assert "INCLUSION_BY_RESOURCE_TYPES" in CONFIG_MAP and '"recordingFrequency": "CONTINUOUS"' in CONFIG_MAP, "daily recording costs four times as much per item"
    assert "Default: COUNT" in CONFIG_MAP and "DependsOn: [SnapshotBucketPolicy, StopCheck]" in CONFIG_MAP, "the stop exists before anything records"
    assert "configuration-recorder/${Prefix}-map/*" in CONFIG_MAP and "BlockPublicPolicy: true" in CONFIG_MAP and "HttpsOnly" in CONFIG_MAP


def _map(monkeypatch, recorders=None, buckets=3):
    """Run the Config map code from the template against stand-ins for AWS. recorders: {region: [status]}."""
    import json
    import sys
    import textwrap
    import types
    recorders, calls, sent = recorders if recorders is not None else {}, [], []

    class Client:
        def __init__(self, name, region): self.name, self.region = name, region
        def __getattr__(self, op):
            def run(**kw):
                here = recorders.setdefault(self.region, [])
                if op == "describe_regions": return {"Regions": [{"RegionName": r} for r in ("us-east-1", "us-east-2", "eu-west-1")]}
                if op == "describe_configuration_recorders": return {"ConfigurationRecorders": here}
                if op == "describe_configuration_recorder_status": return {"ConfigurationRecordersStatus": here}
                if op == "describe_delivery_channels": return {"DeliveryChannels": []}
                calls.append((op, self.region, kw))
                return {}
            return run
        def get_paginator(self, op):
            def paginate(**kw):
                if op == "list_buckets": return [{"Buckets": [{}] * (buckets if self.region != "eu-west-1" else 0)}]
                if op == "list_clusters": return []
                return [{"ResourceDescriptions": [{}] * (2 if kw["TypeName"] == "AWS::EC2::Instance" and self.region == "us-east-1" else 0)}]
            return types.SimpleNamespace(paginate=paginate)
    code = CONFIG_MAP.split("        ZipFile: |\n")[1].split("  RunMap:")[0]
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name, region_name, config: Client(name, region_name)))
    monkeypatch.setitem(sys.modules, "botocore", types.ModuleType("botocore"))
    monkeypatch.setitem(sys.modules, "botocore.config", types.SimpleNamespace(Config=lambda **kw: None))
    for k, v in {"NAME": "cl-x-map", "ROLE": "role", "BUCKET": "b"}.items(): monkeypatch.setenv(k, v)
    space = {}
    exec(compile(textwrap.dedent(code), "map", "exec"), space)
    monkeypatch.setattr(space["urllib"].request, "urlopen", lambda req, timeout: sent.append(json.loads(req.data)) or types.SimpleNamespace(read=lambda: b""))

    def go(**props):
        space["handler"]({"RequestType": "Create", "ResponseURL": "https://example.com", "StackId": "s", "RequestId": "r", "LogicalResourceId": "RunMap", "ResourceProperties": props}, None)
        assert sent[-1]["Status"] == "SUCCESS"
        return sent[-1]["Data"]
    return go, calls, space


def test_counting_records_nothing_and_names_the_regions(monkeypatch):
    go, calls, _ = _map(monkeypatch)
    said = go(Action="COUNT", Regions="")
    assert said["Count"].startswith("8 paid resources, about $0.02") and said["RegionsFound"] == "us-east-1,us-east-2" and calls == []


def test_recording_starts_only_in_named_regions_without_iam(monkeypatch):
    go, calls, _ = _map(monkeypatch)
    said = go(Action="RECORD", Regions="us-east-2", MaxCost="100")
    assert [c[0] for c in calls] == ["put_configuration_recorder", "put_delivery_channel", "start_configuration_recorder"] and {c[1] for c in calls} == {"us-east-2"}
    group = calls[0][2]["ConfigurationRecorder"]["recordingGroup"]
    assert not group["allSupported"] and not any("IAM" in t or "NetworkInterface" in t for t in group["resourceTypes"]) and "stops by itself" in said["Recording"]
    go(Action="RECORD", Regions="us-east-2", MaxCost="100", FreeConnectors="true")
    assert "AWS::EC2::NetworkInterface" in [c for c in calls if c[0] == "put_configuration_recorder"][-1][2]["ConfigurationRecorder"]["recordingGroup"]["resourceTypes"]


def test_recording_is_refused_without_regions_over_the_cost_limit_or_where_config_exists(monkeypatch):
    go, calls, _ = _map(monkeypatch, {"us-east-1": [{"name": "default", "recording": True}]}, buckets=50000)
    assert "name the Regions" in go(Action="RECORD", Regions="", MaxCost="100")["Recording"]
    assert "more than MaxCost" in go(Action="RECORD", Regions="us-east-2", MaxCost="100")["Recording"]
    assert "left as it is" in go(Action="RECORD", Regions="us-east-1", MaxCost="1000")["Recording"] and calls == []


def test_only_our_recorder_is_stopped_and_only_after_two_hours(monkeypatch):
    from datetime import datetime, timedelta, timezone
    ago = lambda h: datetime.now(timezone.utc) - timedelta(hours=h)
    _, calls, space = _map(monkeypatch, {"us-east-1": [{"name": "cl-x-map", "recording": True, "lastStartTime": ago(3)}], "us-east-2": [{"name": "cl-x-map", "recording": True, "lastStartTime": ago(1)}],
                                         "eu-west-1": [{"name": "default", "recording": True, "lastStartTime": ago(900)}]})
    space["handler"]({"RequestType": "Check"}, None)
    assert [(c[0], c[1]) for c in calls] == [("stop_configuration_recorder", "us-east-1")]



def test_only_a_missing_bill_export_fails_the_stack(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, broken=("create_export",))
    handler(event, None)
    assert sent[0]["Status"] == "FAILED" and sent[0]["Reason"].startswith("The bill export could not be created")


def test_exports_are_made_in_us_east_1_and_delivered_to_the_stack_region(monkeypatch):
    import types, sys
    made = []
    handler, event, calls, sent = _setup(monkeypatch)
    real = sys.modules["boto3"].client
    def client(name, **kw):
        c = real(name, **kw)
        if name == "bcm-data-exports":
            made.append(kw.get("region_name"))
            c.create_export = lambda Export: made.append(Export["DestinationConfigurations"]["S3Destination"]["S3Region"]) or {}
        return c
    monkeypatch.setattr(sys.modules["boto3"], "client", client)
    handler(event, None)
    assert set(made) == {"us-east-1", "ap-south-1"} and made.count("ap-south-1") == 2
