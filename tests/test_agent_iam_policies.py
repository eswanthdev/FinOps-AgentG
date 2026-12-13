import json

from deploy.aws.deploy_agent import Deployment, trust_policy


ACCOUNT = "123456789012"
REGION = "eu-central-1"


def deployment(tmp_path, governance=None):
    scope = {
        "region": REGION,
        "account_id": ACCOUNT,
        "workspace_id": "test",
        "database": "finops",
        "workgroup": "costlens",
        "results_uri": "s3://results-bucket/costlens/",
        "accounts": [ACCOUNT],
        "tables": {"cur": "billing.cur"},
        "locations": {"cur": "s3://source-bucket/cur/"},
    }
    scope_file = tmp_path / "scope.json"
    scope_file.write_text(json.dumps(scope))
    config = {
        "region": REGION,
        "account_id": ACCOUNT,
        "model": "eu.example.model",
        "artifact_uri": "s3://artifact-bucket/artifacts/",
        "rules_table": "finops-rules",
        "governance": governance or {},
    }
    return Deployment(config, None, scope_file)


def statement_for(statements, action):
    return next(statement for statement in statements if action in (
        [statement["Action"]] if isinstance(statement["Action"], str) else statement["Action"]
    ))


def test_agentcore_trust_is_limited_to_named_resources():
    for kind, name in (("gateway", "costlens-finops"), ("runtime", "costlens_finops")):
        policy = trust_policy("bedrock-agentcore.amazonaws.com", kind, ACCOUNT, REGION)
        statement = policy["Statement"][0]
        assert statement["Principal"] == {"Service": "bedrock-agentcore.amazonaws.com"}
        assert statement["Condition"] == {
            "StringEquals": {"aws:SourceAccount": ACCOUNT},
            "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:{kind}/{name}-*"},
        }
    assert "Condition" not in trust_policy("lambda.amazonaws.com", None, ACCOUNT, REGION)["Statement"][0]


def test_agentcore_roles_are_scoped_and_source_data_is_read_only(tmp_path):
    policies = deployment(tmp_path).policies()
    _, _, tools = policies["costlens-finops-tools"]
    _, _, gateway = policies["costlens-finops-gateway"]
    _, _, runtime = policies["costlens-finops-runtime"]

    assert gateway == [{
        "Effect": "Allow",
        "Action": "lambda:InvokeFunction",
        "Resource": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:costlens-finops-tools",
    }]
    assert statement_for(runtime, "s3:GetObject")["Resource"] == "arn:aws:s3:::artifact-bucket/artifacts/runtime-*.zip"
    assert statement_for(runtime, "logs:PutLogEvents")["Resource"] == (
        f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/bedrock-agentcore/runtimes/costlens_finops-*"
    )
    assert statement_for(runtime, "bedrock-agentcore:InvokeGateway")["Resource"] == (
        f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:gateway/costlens-finops-*"
    )
    assert statement_for(tools, "s3:GetObject")["Resource"] == ["arn:aws:s3:::source-bucket/cur/*"]
    assert statement_for(tools, "s3:PutObject")["Resource"] == "arn:aws:s3:::results-bucket/costlens/*"
    source_listing = next(s for s in tools if s["Action"] == ["s3:ListBucket"] and s["Resource"] == "arn:aws:s3:::source-bucket")
    assert source_listing["Condition"] == {"StringLike": {"s3:prefix": ["cur/", "cur/*"]}}
    assert statement_for(tools, "dynamodb:Scan")["Resource"] == f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/finops-rules"
    assert not any(action in ("budgets:ModifyBudget", "ce:CreateAnomalyMonitor", "ce:UpdateAnomalyMonitor")
                   for statement in tools for action in (
                       [statement["Action"]] if isinstance(statement["Action"], str) else statement["Action"]
                   ))


def test_governance_permissions_are_opt_in(tmp_path):
    _, _, baseline = deployment(tmp_path).policies()["costlens-finops-tools"]
    baseline_actions = {action for statement in baseline for action in (
        [statement["Action"]] if isinstance(statement["Action"], str) else statement["Action"]
    )}
    assert "budgets:ViewBudget" not in baseline_actions
    assert "organizations:DescribeOrganization" not in baseline_actions
    _, _, enabled = deployment(tmp_path, {"budget_coverage": True, "organization": True}).policies()["costlens-finops-tools"]
    assert statement_for(enabled, "budgets:ViewBudget")["Resource"] == f"arn:aws:budgets::{ACCOUNT}:budget/*"
    assert statement_for(enabled, "organizations:DescribeOrganization")["Resource"] == "*"


def test_plan_shows_the_actual_trust_policy(tmp_path, capsys):
    deployment(tmp_path).plan()
    output = capsys.readouterr().out
    for kind, name in (("gateway", "costlens-finops"), ("runtime", "costlens_finops")):
        assert f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:{kind}/{name}-*" in output
