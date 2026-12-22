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
    assert "FAILED" not in setup and '"Status": "SUCCESS"' in setup and "cfnresponse" not in setup
    for words in ("already on", "already there", "NOT DONE, tried again every hour", "bcm-data-exports.amazonaws.com", "delete_export"):
        assert words in setup, words
    assert "HubExport" not in CUSTOMER and "CohExport:" not in CUSTOMER, "the hub export is optional, so CloudFormation must not own it"
    assert "SetupResult" in CUSTOMER and "rate(1 hour)" in CUSTOMER
    role = CUSTOMER.split("  AutomationRole:")[1].split("  SetupCheck:")[0]
    assert not re.search(r"(Delete|Terminate|Stop|Purchase|Create|Update)", role), "the schedules only read, export and start the setup check"
    assert CUSTOMER.count("aws-sdk:computeoptimizer:export") == 8


def _setup(monkeypatch, broken=(), on=False):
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
                return {}
            return run
        def get_paginator(self, _):
            return types.SimpleNamespace(paginate=lambda: [{"Exports": [{"ExportName": "p-coh", "ExportArn": "arn"}] if on else []}])
    code = CUSTOMER.split("        ZipFile: |\n")[1].split("  TurnOn:")[0]
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name, **kw: Client(name)))
    monkeypatch.setenv("EXPORT", "p-coh"); monkeypatch.setenv("BUCKET", "b")
    space = {}
    exec(compile(textwrap.dedent(code), "setup", "exec"), space)
    monkeypatch.setattr(space["time"], "sleep", lambda _: None)
    monkeypatch.setattr(space["urllib"].request, "urlopen", lambda req, timeout: sent.append(json.loads(req.data)) or types.SimpleNamespace(read=lambda: b""))
    event = {"RequestType": "Create", "ResponseURL": "https://example.com", "StackId": "s", "RequestId": "r", "LogicalResourceId": "TurnOn"}
    return space["handler"], event, calls, sent


def test_setup_turns_on_what_is_off(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch)
    handler(event, None)
    assert sent[0]["Status"] == "SUCCESS" and sent[0]["Data"]["Summary"] == "Data Exports role: created; Compute Optimizer: turned on; Cost Optimization Hub: turned on; Hub export: created"


def test_setup_changes_nothing_when_everything_is_on(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, on=True)
    handler(event, None)
    assert sent[0]["Data"]["Summary"].count("already") == 4 and "update_enrollment_status" not in calls and "create_export" not in calls


def test_setup_reports_what_it_could_not_do_and_still_succeeds(monkeypatch):
    handler, event, calls, sent = _setup(monkeypatch, broken=("update_enrollment_status", "create_export", "create_service_linked_role"))
    handler(event, None)
    assert sent[0]["Status"] == "SUCCESS" and sent[0]["Data"]["Summary"].count("NOT DONE") == 4
    handler({"RequestType": "Check"}, None)  # the hourly check has nobody to answer
    assert len(sent) == 1


def test_our_side_never_writes_to_the_customer():
    role = OURS.split("  RefreshRole:")[1].split("  RefreshLogs:")[0]
    for line in role.splitlines():
        if "${CustomerPrefix}" in line:
            assert re.search(r'Action: "s3:(ListBucket|GetObject)"', line), line
    assert "compute-optimizer:" not in role and "export_" not in OURS


def test_the_site_template_is_unchanged_without_a_customer():
    assert 'CustomerAccountId: {Type: String, Default: ""' in APP and 'SecondFactor: {Type: String, Default: "OFF"' in APP
    assert APP.count("!If [HasCustomer, {Effect: Allow") == 2 and APP.count("COSTLENS_CUSTOMER_ACCOUNT: !Ref CustomerAccountId") == 2
    assert 'Resource: !Sub "arn:aws:iam::${CustomerAccountId}:role/${CustomerLakePrefix}-reader"' in APP and 'RoleName: !Sub "${Prefix}-reader"' in CUSTOMER


def test_the_image_build_refuses_a_commit_that_lacks_what_is_live():
    text = (INFRA / "us-east-1" / "costlens-build.yaml").read_text(encoding="utf-8")
    spec = text[text.index("BuildSpec:"):]
    assert spec.index("git checkout") < spec.index('git merge-base --is-ancestor "$LIVE" "$COMMIT"') < spec.index("docker build")  # refused before anything is built
    assert "exit 1" in spec and '"$REPLACES" != "$LIVE"' in spec
    assert 'Action: "cloudformation:DescribeStacks", Resource: !Sub "arn:${AWS::Partition}:cloudformation:${AWS::Region}:${AWS::AccountId}:stack/${SiteStack}/*"' in text


CONFIG_MAP = (INFRA / "customer" / "config-map.yaml").read_text(encoding="utf-8")


def test_the_config_map_records_once_stops_by_itself_and_adds_only_a_query_right():
    assert not re.search(r"\b\d{12}\b", CONFIG_MAP)
    assert "AWS::Lambda::" not in CONFIG_MAP, "no function runs in the customer's account"
    stop = CONFIG_MAP.split("  StopRecording:")[1].split("\n  ReadRecorded:")[0]
    assert 'at(${StopAt})' in stop and "aws-sdk:config:stopConfigurationRecorder" in stop and '"ConfigurationRecorderName": "costlens-map"' in stop
    assert 'Action: "config:StopConfigurationRecorder"' in CONFIG_MAP and "configuration-recorder/costlens-map/*" in CONFIG_MAP
    read = CONFIG_MAP.split("  ReadRecorded:")[1].split("Outputs:")[0]
    assert 'Action: "config:SelectResourceConfig"' in read and read.count("Action:") == 1, "the CostLens role gains one query right and nothing else"
    assert "RecordingFrequency: CONTINUOUS" in CONFIG_MAP, "daily recording costs four times as much per item"
    assert "IncludeGlobalResourceTypes: !If [Global, true, false]" in CONFIG_MAP and "Default: CostLensReadOnly" in CONFIG_MAP
    assert "BlockPublicPolicy: true" in CONFIG_MAP and "HttpsOnly" in CONFIG_MAP and "AWS:SourceAccount" in CONFIG_MAP
