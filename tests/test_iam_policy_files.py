import json
import re
from pathlib import Path

IAM = Path(__file__).resolve().parents[1] / "deploy" / "aws" / "iam"
WRITE_PREFIXES = ("Create", "Update", "Put", "Delete", "Modify", "Provide", "Tag", "Pass", "Start", "Stop", "Batch")


def actions(name):
    policy = json.loads((IAM / name).read_text())
    assert policy["Version"] == "2012-10-17"
    found = set()
    for statement in policy["Statement"]:
        assert statement["Effect"] == "Allow" and statement["Sid"]
        found.update([statement["Action"]] if isinstance(statement["Action"], str) else statement["Action"])
    return policy, found


def test_operator_policy_is_read_only():
    _, granted = actions("finops-agent-operator-policy.json")
    assert granted == {"bedrock-agentcore:InvokeAgentRuntime", "ce:GetAnomalies", "ce:GetAnomalyMonitors", "ce:GetAnomalySubscriptions",
                       "ce:GetCostForecast", "ce:GetUsageForecast", "budgets:ViewBudget",
                       "logs:DescribeLogStreams", "logs:GetLogEvents", "logs:FilterLogEvents"}
    assert not any(action.split(":")[1].startswith(WRITE_PREFIXES) for action in granted)


def test_deployer_policy_excludes_runtime_and_billing_access():
    policy, granted = actions("finops-agent-user-policy.json")
    assert not any(action.startswith(("ce:", "budgets:", "bedrock:")) for action in granted)
    assert not {"lambda:InvokeFunction", "iam:GetRolePolicy", "bedrock-agentcore:UpdateGateway", "dynamodb:GetItem"} & granted
    for statement in policy["Statement"]:
        resources = [statement["Resource"]] if isinstance(statement["Resource"], str) else statement["Resource"]
        assert "*" not in resources
        if statement["Action"] == "s3:ListBucket":
            assert "s3:prefix" in statement["Condition"]["StringLike"]
        if statement["Action"] == "iam:PassRole":
            assert "iam:PassedToService" in statement["Condition"]["StringEquals"]


def test_policy_templates_do_not_contain_account_ids_or_bucket_names():
    for name in ("finops-agent-user-policy.json", "finops-agent-operator-policy.json"):
        policy, _ = actions(name)
        document = json.dumps(policy)
        assert not re.search(r"arn:aws:[^:]+:[^:]*:\d{12}:", document)
        buckets = re.findall(r"arn:aws:s3:::([^/\"\s]+)", document)
        assert all(re.fullmatch(r"<[a-z0-9-]+>", bucket) for bucket in buckets)


def test_source_prefix_templates_match_read_and_list_scopes():
    policy, _ = actions("finops-agent-user-policy.json")
    statements = {statement["Sid"]: statement for statement in policy["Statement"]}
    sources = (
        ("ListCurPrefix", "cur"),
        ("ListCostOptimizationHubPrefix", "cost-optimization-hub"),
        ("ListStorageLensPrefix", "storage-lens"),
        ("ListComputeOptimizerPrefixes", "compute-optimizer"),
    )
    reads = statements["SourceDataRead"]["Resource"]
    for sid, source in sources:
        prefix = f"<{source}-prefix>/"
        assert f"arn:aws:s3:::<{source}-bucket>/{prefix}*" in reads
        assert statements[sid]["Resource"] == f"arn:aws:s3:::<{source}-bucket>"
        assert statements[sid]["Condition"]["StringLike"]["s3:prefix"] == [prefix, prefix + "*"]
