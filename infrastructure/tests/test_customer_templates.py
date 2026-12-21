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


def test_the_setup_always_answers_and_the_schedules_call_aws_directly():
    assert "cfnresponse" not in CUSTOMER and "never leave CloudFormation waiting" in CUSTOMER, "the setup must answer CloudFormation itself"
    assert "bcm-data-exports.amazonaws.com" in CUSTOMER.split("  Setup:")[1], "Data Exports needs its service-linked role for the hub export"
    assert "DependsOn: [CohPolicy, TurnOn]" in CUSTOMER and "DependsOn: [CurPolicy, TurnOn]" in CUSTOMER
    for api in ("computeoptimizer:updateEnrollmentStatus", "costoptimizationhub:updateEnrollmentStatus", "computeoptimizer:exportEC2InstanceRecommendations",
                "computeoptimizer:exportEBSVolumeRecommendations", "computeoptimizer:exportIdleRecommendations"):
        assert f"aws-sdk:{api}" in CUSTOMER, api
    role = CUSTOMER.split("  AutomationRole:")[1].split("  TurnOnComputeOptimizer:")[0]
    assert not re.search(r"(Delete|Terminate|Stop|Purchase|Create(?!ServiceLinkedRole))", role), "the schedules only turn on, read and export"
    assert CUSTOMER.count("aws-sdk:computeoptimizer:export") == 8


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
