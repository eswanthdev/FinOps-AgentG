from datetime import datetime, timezone
import json

import pytest
from botocore.stub import Stubber
import boto3

from costlens import optimization_catalog as catalog
from costlens.optimization_view import for_service, service_key
from costlens.store import transaction
from costlens.workflow import optimization, resources, storage, api, actions
from costlens.workflow.access import AccessContext
from costlens.workflow.collectors import Collectors
from costlens.workflow.normalization import normalize

ACCOUNT = "123456789012"
REGION = "eu-central-1"
ADMIN = AccessContext("admin", role="administrator", unrestricted=True)


def resource(conn, service="ebs", **facts):
    with transaction(conn):
        return resources.record(conn, ADMIN, dict(account_id=ACCOUNT, region=REGION, resource_id="vol-test", service=service,
            source="synthetic acceptance fixture", synthetic=True, observed_at="2026-11-23T10:00:00Z", team="platform", facts=facts))


def check(identity):
    return next(c for c in catalog.CHECKS if c["id"] == identity)


def provider(**changes):
    return dict(recommendationId="aws-rec-1", accountId=ACCOUNT, region=REGION,
                resourceId="service/cluster/api", resourceArn=f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/cluster/api",
                currentResourceType="EcsService", actionType="Rightsize", recommendedResourceSummary="1 vCPU, 2 GB",
                estimatedMonthlySavings=12.5, currencyCode="USD", lastRefreshTimestamp=datetime.now(timezone.utc), **changes)


def test_every_service_is_selectable_even_with_no_snapshot():
    result = for_service({"state": "unavailable", "reason": "No exports"}, "AmazonFSx")
    assert result["service_label"] == "FSx"
    assert len(result["available_services"]) == len(catalog.SERVICES)+1
    assert len({c["id"] for c in catalog.CHECKS}) == len(catalog.CHECKS)
    assert all(c["documentation"].startswith("https://docs.aws.amazon.com/") for c in catalog.CHECKS)


@pytest.mark.parametrize("kind,expected", [("EcsService", "AmazonECS"), ("LambdaFunction", "AWSLambda"),
    ("EbsVolume", "AmazonEBS"), ("RdsDbInstanceStorage", "AmazonRDS"), ("DynamoDbTable", "AmazonDynamoDB")])
def test_resource_types_are_grouped_into_service(kind, expected):
    assert service_key({"service":kind,"resource_type":kind}) == expected


def test_normalizer_preserves_nested_resource_identity_and_exact_money():
    row = normalize(provider(), "api")
    assert row["service"] == "ecs"
    assert row["resource_id"] == "service/cluster/api"
    assert row["source_claim_nanos"] == 12_500_000_000
    with pytest.raises(ValueError, match="conflicts"):
        normalize({**provider(), "accountId":"999999999999"}, "api")


@pytest.mark.parametrize("arn_service,resource_path,expected", [("ecr","repository/team/api","team/api"),
    ("lambda","function:billing:prod","billing:prod"), ("dynamodb","table/orders","orders"),
    ("logs","log-group:/app/api:*","/app/api")])
def test_provider_prefixes_are_removed_without_losing_nested_names(arn_service,resource_path,expected):
    raw=dict(accountId=ACCOUNT,resourceArn=f"arn:aws:{arn_service}:{REGION}:{ACCOUNT}:{resource_path}")
    assert normalize(raw,"api")["resource_id"] == expected


def test_gp2_check_requires_fresh_complete_typed_evidence(fresh_conn):
    row = resource(fresh_conn, volume_type="gp2")
    assert optimization.evaluate(check("ebs.gp2"), row)["state"] == "opportunity"
    for altered in ({"facts":{}}, {"facts":{"volume_type":False}},
                    {"synthetic":False,"observed_at":"2020-01-01T00:00:00Z","fact_observed_at":{}},
                    {"source_health":{"synthetic acceptance fixture":False}}):
        assert optimization.evaluate(check("ebs.gp2"), {**row,**altered})["state"] == "needs_evidence"
    assert optimization.evaluate(check("ebs.gp2"), {**row,"facts":{"volume_type":"gp3"}})["state"] == "not_flagged"


@pytest.mark.parametrize("identity,facts", [
    ("ebs.unattached", {"attached":False,"state":"available"}),
    ("rds.gp2", {"storage_type":"gp2"}), ("efs.lifecycle", {"lifecycle_policy_count":0}),
    ("ecr.lifecycle", {"lifecycle_policy_present":False}),
    ("cloudwatch.retention", {"effective_retention_days":0}),
    ("public_ip.unassociated", {"associated":False}),
    ("s3.early-delete", {"early_delete_cost_nanos":1}),
])
def test_supported_checks_flag_only_observed_conditions(fresh_conn, identity, facts):
    row = resource(fresh_conn, identity.split(".")[0], **facts)
    result = optimization.evaluate(check(identity), row)
    assert result["state"] == "opportunity"
    assert result["counted"] is False and result["savings_nanos"] is None


def test_s3_versions_waits_for_retention_and_lock_evidence(fresh_conn):
    row=resource(fresh_conn,"s3",noncurrent_version_pct=50)
    result=optimization.evaluate(check("s3.versions"),row)
    assert result["state"] == "needs_evidence"
    assert set(result["missing"]) == {"retention_requirements","object_lock"}


def test_review_guidance_does_not_become_a_resource_finding(fresh_conn):
    row=resource(fresh_conn,"ec2",hourly_activity={},metric_coverage={},operating_schedule={})
    result=optimization.evaluate(check("ec2.schedule"),row)
    assert result["state"] == "review_required" and "id" not in result


def test_coverage_does_not_leak_account_or_team(fresh_conn):
    resource(fresh_conn,volume_type="gp2")
    assert optimization.report(fresh_conn,ADMIN,"ebs")["findings"]
    for context in (AccessContext("other", accounts=("999999999999",)), AccessContext("other",accounts=(ACCOUNT,),teams=("finance",))):
        report=optimization.report(fresh_conn,context,"ebs")
        assert report["findings"] == []
        assert all(c["resources"] == 0 for c in report["checks"])


def test_aws_refresh_paginates_and_returns_unverified_proposals():
    client=boto3.client("cost-optimization-hub",region_name="us-east-1",aws_access_key_id="test",aws_secret_access_key="test")
    args=dict(filter={"accountIds":[ACCOUNT],"regions":[REGION]},maxResults=100,includeAllRecommendations=True)
    with Stubber(client) as stub:
        stub.add_response("list_recommendations",{"items":[provider()],"nextToken":"next"},args)
        stub.add_response("list_recommendations",{"items":[]},{**args,"nextToken":"next"})
        result=optimization.fetch(Collectors(lambda *a:client,[ACCOUNT],[REGION]),ADMIN,ACCOUNT,REGION)
    assert result["status"] == "ok"
    row=result["recommendations"][0]
    assert row["service"] == "ecs" and not row["counted"] and row["savings_nanos"] is None


def test_aws_repeated_token_preserves_last_complete_snapshot(fresh_conn):
    class Client:
        def list_recommendations(self, **kwargs): return {"items":[provider()],"nextToken":"repeat"}
    args=dict(account=ACCOUNT,region=REGION)
    with transaction(fresh_conn):
        optimization.save_refresh(fresh_conn,ADMIN,args,{"status":"ok","collected_at":"2026-11-23T10:00:00Z","recommendations":[optimization._normalize(provider(),ADMIN)]})
        result=optimization.fetch(Collectors(lambda *a:Client(),[ACCOUNT],[REGION]),ADMIN,ACCOUNT,REGION)
        saved=optimization.save_refresh(fresh_conn,ADMIN,args,result)
    assert result["status"] == "incomplete" and len(saved["recommendations"]) == 1
    assert optimization.report(fresh_conn,ADMIN,"ecs")["provider_findings"][0]["blockers"]


def test_aws_response_scope_and_team_refresh_are_rejected():
    class Client:
        def list_recommendations(self, **kwargs): return {"items":[{**provider(),"accountId":"999999999999"}]}
    collectors=Collectors(lambda *a:Client(),[ACCOUNT],[REGION])
    with pytest.raises(PermissionError):optimization.fetch(collectors,ADMIN,ACCOUNT,REGION)
    with pytest.raises(PermissionError):optimization.fetch(collectors,AccessContext("team",role="operator",accounts=(ACCOUNT,),teams=("platform",)),ACCOUNT,REGION)


def test_action_is_idempotent_and_reapproval_is_required_when_evidence_changes(fresh_conn):
    resource(fresh_conn,volume_type="gp2")
    finding=optimization.report(fresh_conn,ADMIN,"ebs")["findings"][0]
    body=dict(source="optimization",finding_id=finding["id"],request_key="new-optimization-action")
    action=api.dispatch(fresh_conn,ADMIN,"POST","/api/workflow/actions",body)
    assert api.dispatch(fresh_conn,ADMIN,"POST","/api/workflow/actions",body)["id"] == action["id"]
    assert action["estimate_nanos"] is None
    with transaction(fresh_conn):
        action=actions.update(fresh_conn,ADMIN,action["id"],action["version"],{"status":"in_review"})
        action=actions.update(fresh_conn,ADMIN,action["id"],action["version"],{"status":"approved"})
    resource(fresh_conn,volume_type="gp3")
    with pytest.raises(ValueError,match="source evidence changed"):
        api.dispatch(fresh_conn,ADMIN,"POST","/api/workflow/actions/"+action["id"],dict(version=action["version"],changes={"status":"implemented"},request_key="cannot-implement-old-plan"))
    with pytest.raises(ValueError,match="source evidence changed"):
        api.dispatch(fresh_conn,ADMIN,"POST","/api/workflow/actions/bulk",dict(items=[{"id":action["id"],"version":action["version"]}],changes={"status":"implemented"},request_key="cannot-bulk-implement-old-plan"))
    latest=api.dispatch(fresh_conn,ADMIN,"GET","/api/workflow/actions/"+action["id"])["record"]
    assert latest["approval"] is None and latest["status"] == "in_review"
    assert latest["blockers"]


def test_lambda_configuration_does_not_retain_secrets_or_foreign_arns():
    class Client:
        def get_function_configuration(self, **kwargs):
            assert kwargs == {"FunctionName":"my-function"}
            return {"MemorySize":512,"Timeout":60,"Environment":{"Variables":{"SECRET":"never-retain"}},"Role":"private-role"}
    collectors=Collectors(lambda *a:Client(),[ACCOUNT],[REGION])
    row=collectors.configuration("lambda",ACCOUNT,REGION,"my-function")
    assert row["facts"]["memory_mb"] == 512
    assert "SECRET" not in json.dumps(row) and "private-role" not in json.dumps(row)
    with pytest.raises(PermissionError):
        collectors.configuration("lambda",ACCOUNT,REGION,f"arn:aws:lambda:{REGION}:999999999999:function:foreign")


def test_efs_lifecycle_collector_uses_native_apis():
    client=boto3.client("efs",region_name=REGION,aws_access_key_id="test",aws_secret_access_key="test")
    with Stubber(client) as stub:
        stub.add_response("describe_file_systems",{"FileSystems":[{"OwnerId":ACCOUNT,"CreationToken":"test","FileSystemId":"fs-12345678","CreationTime":datetime.now(timezone.utc),"LifeCycleState":"available","NumberOfMountTargets":1,"SizeInBytes":{"Value":100},"PerformanceMode":"generalPurpose","ThroughputMode":"elastic","Tags":[]}]},{"FileSystemId":"fs-12345678"})
        stub.add_response("describe_lifecycle_configuration",{"LifecyclePolicies":[]},{"FileSystemId":"fs-12345678"})
        row=Collectors(lambda *a:client,[ACCOUNT],[REGION]).configuration("efs",ACCOUNT,REGION,"fs-12345678")
    assert row["facts"]["lifecycle_policy_count"] == 0


def test_missing_ecr_policy_is_distinct_from_access_denied():
    client=boto3.client("ecr",region_name=REGION,aws_access_key_id="test",aws_secret_access_key="test")
    args={"registryId":ACCOUNT,"repositoryName":"my/repo"}
    collectors=Collectors(lambda *a:client,[ACCOUNT],[REGION])
    with Stubber(client) as stub:
        stub.add_client_error("get_lifecycle_policy",service_error_code="LifecyclePolicyNotFoundException",expected_params=args)
        assert collectors.configuration("ecr",ACCOUNT,REGION,"my/repo")["facts"]["lifecycle_policy_present"] is False
        stub.add_client_error("get_lifecycle_policy",service_error_code="AccessDeniedException",expected_params=args)
        from botocore.exceptions import ClientError
        with pytest.raises(ClientError):collectors.configuration("ecr",ACCOUNT,REGION,"my/repo")


def test_cloudwatch_account_policy_prevents_false_indefinite_retention():
    class Client:
        def describe_log_groups(self,**kwargs):return {"logGroups":[{"logGroupName":"/app/test"}]}
        def describe_account_policies(self,**kwargs):return {"accountPolicies":[{"policyName":"org-retention"}]}
    result=Collectors(lambda *a:Client(),[ACCOUNT],[REGION]).configuration("cloudwatch",ACCOUNT,REGION,"/app/test")
    assert result["facts"]["log_retention_days"] == 0
    assert result["facts"]["effective_retention_days"] is None
