import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]

TEXT = (INFRA / "all-accounts" / "costlens-read-role.yaml").read_text(encoding="utf-8")


def test_the_read_role_is_read_only_and_keeps_contents_closed():
    assert re.findall(r"iam::aws:policy/([\w/-]+)", TEXT) == ["job-function/ViewOnlyAccess", "SecurityAudit"]
    allows = re.findall(r"Effect: Allow", TEXT)
    assert len(allows) == 1  # the trust; permissions come only from the two AWS policies
    for action in ("s3:GetObject*", "secretsmanager:GetSecretValue", "ssm:GetParameter*", "dynamodb:Scan", "kms:Decrypt", "logs:GetLogEvents"):
        assert f"- {action}\n" in TEXT.split("Effect: Deny")[1]


def test_the_read_role_trusts_named_roles_only():
    trust = TEXT.split("AssumeRolePolicyDocument:")[1].split("ManagedPolicyArns:")[0]
    assert "aws:PrincipalOrgID" in trust and 'AWS: "*"' not in trust
    assert len(re.findall(r":role/", trust)) == 3 and ":role/*" not in trust and not re.search(r"\b\d{12}\b", TEXT)
