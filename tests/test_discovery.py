"""Discovery tests use fake clients only; no AWS credentials or endpoints."""
import copy
import json
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

from costlens.store import connect, transaction
from costlens.workflow import discovery as d, storage
from costlens.workflow.access import AccessContext

ACCOUNT = "123456789012"
REGION = "eu-central-1"
ADMIN = AccessContext("admin", workspace_id="customer-one", role="administrator", accounts=(ACCOUNT,))
VIEWER = AccessContext("viewer", workspace_id="customer-one", accounts=(ACCOUNT,))
NOW = datetime(2026, 11, 20, tzinfo=timezone.utc)


def config(**changes):
    return dict(account_id=ACCOUNT, name="Registered account", role_arn=f"arn:aws:iam::{ACCOUNT}:role/CostLensDiscovery",
                regions=[REGION], collectors=["ec2"], external_id="customer-external-id", **changes)


def setup(conn, metadata=None, context=ADMIN):
    with transaction(conn):
        return d.register(conn, context, metadata or config())


def job(conn, key="request-0001", context=ADMIN, **kwargs):
    reply = d.request_scan(conn, context, ACCOUNT, request_key=key, **kwargs)
    return json.loads(conn.execute("SELECT payload FROM wf_jobs WHERE id=?", (reply["job_id"],)).fetchone()[0])


class AWSFailure(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code, "Message": "DO-NOT-EXPOSE-CREDENTIALS"}}


class Fake:
    def __init__(self, responses):
        self.responses = copy.deepcopy(responses)
        self.calls = []

    def __call__(self, service, account, region):
        assert account == ACCOUNT and region in (REGION, "eu-west-1")
        parent = self
        class Client:
            def __getattr__(self, operation):
                def call(**args):
                    parent.calls.append((service, operation, args, region))
                    response = parent.responses.get((service, operation))
                    if isinstance(response, list):
                        response = response.pop(0)
                    if isinstance(response, Exception):
                        raise response
                    if callable(response):
                        return response(args)
                    if response is None:
                        raise AssertionError(f"Unexpected operation: {service}.{operation}")
                    return copy.deepcopy(response)
                return call
        return Client()


def ec2(volume="vol-001", instance="i-001"):
    return {("ec2", "describe_instances"): {"Reservations": [{"Instances": [{"InstanceId": instance, "InstanceType": "t3.small",
        "VpcId": "vpc-001", "SubnetId": "subnet-001", "State": {"Name":"running"},
        "Tags":[{"Key":"Name","Value":"Orders"},{"Key":"secret","Value":"never-include"}],
        "BlockDeviceMappings":[{"Ebs":{"VolumeId":volume}}]}]}]},
        ("ec2", "describe_volumes"): {"Volumes":[{"VolumeId":volume,"VolumeType":"gp2","Size":50,"Attachments":[{"InstanceId":instance,"State":"attached"}]}]}}


@pytest.mark.parametrize("changes", [
    {"account_id":"123"}, {"role_arn":"arn:aws:iam::999999999999:role/reader"},
    {"role_arn":f"arn:aws:iam::{ACCOUNT}:role/*"}, {"regions":[]}, {"regions":["*"]},
    {"regions":[REGION,REGION]}, {"collectors":["delete"]}, {"enabled":"true"},
    {"interval_hours":True}, {"interval_hours":169}, {"external_id":"invalid space"},
    {"access_key_id":"secret"},
])
def test_registration_validation(changes):
    raw = config(); raw.update(changes)
    with pytest.raises(ValueError):
        d.validate_registration(raw)


def test_registration_permissions_cas_and_external_id_redaction(fresh_conn):
    with pytest.raises(PermissionError):
        d.register(fresh_conn, VIEWER, config())
    row = setup(fresh_conn)
    assert row["id"] == ACCOUNT and row["external_id_configured"]
    assert "external_id" not in row and row["role_arn"].endswith("CostLensDiscovery")
    raw = config(); raw["external_id"] = ""; raw["name"] = "Updated"
    with transaction(fresh_conn):
        updated = d.register(fresh_conn, ADMIN, raw, expected=row["version"])
    assert updated["external_id_configured"]
    assert "role_arn" not in d.registrations(fresh_conn, VIEWER)[0]
    with pytest.raises(storage.Conflict), transaction(fresh_conn):
        d.register(fresh_conn, ADMIN, raw, expected=1)
    assert "customer-external-id" not in json.dumps(d.inventory(fresh_conn, VIEWER))


def test_workspace_account_and_team_isolation(fresh_conn):
    setup(fresh_conn)
    other = AccessContext("other", workspace_id="other-workspace", role="administrator", unrestricted=True)
    assert d.registrations(fresh_conn, other) == []
    assert d.inventory(fresh_conn, other)["resources"] == []
    with pytest.raises(ValueError):
        job(fresh_conn, context=other)
    outsider = AccessContext("outsider", workspace_id=ADMIN.workspace_id, role="administrator", accounts=("999999999999",))
    with pytest.raises(PermissionError):
        d.register(fresh_conn, outsider, config())
    assert d.registrations(fresh_conn, outsider) == []
    scoped = AccessContext("team", workspace_id=ADMIN.workspace_id, role="administrator", accounts=(ACCOUNT,), teams=("team-one",))
    for operation in (lambda:d.register(fresh_conn, scoped, config()), lambda:d.inventory(fresh_conn, scoped), lambda:job(fresh_conn, context=scoped)):
        with pytest.raises(PermissionError):
            operation()


def test_job_requests_are_idempotent_and_scope_bound(fresh_conn):
    row = setup(fresh_conn)
    first = job(fresh_conn)
    assert job(fresh_conn) == first
    assert fresh_conn.execute("SELECT count(*) FROM wf_jobs").fetchone()[0] == 1
    with pytest.raises(PermissionError):
        job(fresh_conn, regions=["eu-west-1"])
    with pytest.raises(PermissionError):
        job(fresh_conn, context=VIEWER)
    with transaction(fresh_conn):
        d.register(fresh_conn, ADMIN, config(), expected=row["version"])
    with pytest.raises(storage.Conflict):
        job(fresh_conn)
    assert d.run_scan(fresh_conn, first, client_factory=lambda *_:pytest.fail("AWS called"))["status"] == "obsolete"


def test_scheduling_is_explicit_workspace_scoped_and_slot_idempotent(fresh_conn):
    row = setup(fresh_conn)
    assert d.schedule(fresh_conn, NOW, workspace_id=ADMIN.workspace_id) == []
    raw = config(); raw["interval_hours"] = 6
    with transaction(fresh_conn):
        d.register(fresh_conn, ADMIN, raw, expected=row["version"])
    assert d.schedule(fresh_conn, NOW) == []
    assert d.schedule(fresh_conn, NOW, workspace_id="other") == []
    first = d.schedule(fresh_conn, NOW, workspace_id=ADMIN.workspace_id)
    assert d.schedule(fresh_conn, NOW + timedelta(minutes=1), workspace_id=ADMIN.workspace_id) == first
    assert fresh_conn.execute("SELECT count(*) FROM wf_jobs").fetchone()[0] == 1


def test_discovery_records_resources_observed_edges_and_no_compliance(fresh_conn):
    setup(fresh_conn)
    payload = job(fresh_conn)
    fake = Fake(ec2())
    assert d.run_scan(fresh_conn, payload, client_factory=fake, now=NOW)["status"] == "complete"
    result = d.inventory(fresh_conn, VIEWER)
    assert len(result["resources"]) == 2 and len(result["relationships"]) == 4
    assert {r["service"] for r in result["resources"]} == {"ec2","ebs"}
    assert all(r["id"].startswith(f"arn:aws:ec2:{REGION}:{ACCOUNT}:") for r in result["resources"])
    assert all(r["confidence"] == "observed" for r in result["relationships"])
    assert "never-include" not in json.dumps(result)
    assert all("compliant" not in r for r in result["resources"])
    assert result["coverage"][0]["status"] == "complete"
    d.run_scan(fresh_conn, payload, client_factory=lambda *_:pytest.fail("Idempotent replay called AWS"))
    assert fresh_conn.execute("SELECT count(*) FROM wf_objects WHERE kind=?", (d.GENERATION,)).fetchone()[0] == 1


def test_denied_refresh_keeps_last_good_generation_and_safe_reason(fresh_conn):
    setup(fresh_conn)
    d.run_scan(fresh_conn, job(fresh_conn), client_factory=Fake(ec2()), now=NOW)
    first = d.inventory(fresh_conn, VIEWER)
    responses = ec2(); responses[("ec2","describe_volumes")] = AWSFailure("AccessDenied")
    result = d.run_scan(fresh_conn, job(fresh_conn,"request-0002"), client_factory=Fake(responses), now=NOW+timedelta(days=1))
    assert result["status"] == "failed"
    view = d.inventory(fresh_conn, VIEWER)
    assert view["coverage"][0]["generation_id"] == first["coverage"][0]["generation_id"]
    assert view["coverage"][0]["retained_previous"]
    assert view["coverage"][0]["status"] == "access_denied" and len(view["resources"]) == 2
    assert "DO-NOT-EXPOSE" not in json.dumps(view)


def test_pagination_limits_never_publish_partial_as_complete(fresh_conn, monkeypatch):
    setup(fresh_conn)
    monkeypatch.setattr(d,"MAX_PAGES",2)
    fake = Fake({("ec2","describe_instances"):[{"Reservations":[],"NextToken":"one"},{"Reservations":[],"NextToken":"two"}]})
    d.run_scan(fresh_conn, job(fresh_conn), client_factory=fake, now=NOW)
    scope = d.inventory(fresh_conn, VIEWER)["coverage"][0]
    assert scope["status"] == "partial" and scope["generation_id"] is None
    assert fake.calls[1][2]["NextToken"] == "one"


def test_repeated_token_and_duplicate_rows_are_incomplete(fresh_conn):
    setup(fresh_conn)
    fake = Fake({("ec2","describe_instances"):[{"Reservations":[],"NextToken":"same"},{"Reservations":[],"NextToken":"same"}]})
    d.run_scan(fresh_conn, job(fresh_conn), client_factory=fake)
    assert d.inventory(fresh_conn, VIEWER)["coverage"][0]["status"] == "partial"
    responses = ec2(); responses[("ec2","describe_volumes")]["Volumes"] *= 2
    d.run_scan(fresh_conn, job(fresh_conn,"request-0002"), client_factory=Fake(responses))
    assert d.inventory(fresh_conn, VIEWER)["coverage"][0]["status"] == "partial"


def test_discovery_persists_across_restart_and_caps_views(tmp_path, monkeypatch):
    path = tmp_path / "discovery.sqlite"
    conn = connect(path); setup(conn)
    d.run_scan(conn, job(conn), client_factory=Fake(ec2()), now=NOW)
    conn.close(); conn = connect(path)
    try:
        monkeypatch.setattr(d,"MAX_VISIBLE_RESOURCES",1)
        result = d.inventory(conn, VIEWER)
        assert result["truncated"] and len(result["resources"]) == 1
        assert result["coverage"][0]["resource_count"] == 2
    finally:
        conn.close()


def test_transient_retry_cannot_republish_an_old_generation(fresh_conn):
    raw = config(); raw["collectors"] = ["ec2","s3"]
    setup(fresh_conn, raw)
    first = job(fresh_conn)
    responses = ec2(); responses[("s3","list_buckets")] = AWSFailure("Throttling")
    with pytest.raises(d.RetryableDiscoveryError):
        d.run_scan(fresh_conn, first, client_factory=Fake(responses), now=NOW)
    newer = ec2(volume="vol-002"); newer[("s3","list_buckets")] = {"Buckets":[]}
    d.run_scan(fresh_conn, job(fresh_conn,"request-0002"), client_factory=Fake(newer), now=NOW+timedelta(hours=1))
    retried = ec2(volume="vol-003"); retried[("s3","list_buckets")] = {"Buckets":[]}
    d.run_scan(fresh_conn, first, client_factory=Fake(retried), now=NOW+timedelta(hours=2))
    resources = {r["resource_id"] for r in d.inventory(fresh_conn, VIEWER)["resources"]}
    assert "vol-003" in resources and "vol-001" not in resources and "vol-002" not in resources


def test_older_scan_cannot_replace_newer_snapshot(fresh_conn):
    setup(fresh_conn)
    old, new = job(fresh_conn), job(fresh_conn,"request-0002")
    d.run_scan(fresh_conn, new, client_factory=Fake(ec2(volume="vol-002")), now=NOW+timedelta(hours=1))
    d.run_scan(fresh_conn, old, client_factory=Fake(ec2()), now=NOW)
    assert "vol-002" in {r["resource_id"] for r in d.inventory(fresh_conn, VIEWER)["resources"]}


def test_config_change_during_aws_call_prevents_publication(fresh_conn):
    row = setup(fresh_conn)
    responses = ec2()
    def changed(_):
        with transaction(fresh_conn):
            d.register(fresh_conn, ADMIN, config(), expected=row["version"])
        return {"Volumes":[]}
    responses[("ec2","describe_volumes")] = changed
    result = d.run_scan(fresh_conn, job(fresh_conn), client_factory=Fake(responses), now=NOW)
    assert result["status"] == "obsolete" and not d.inventory(fresh_conn, VIEWER)["resources"]


def test_s3_uses_regional_pagination_without_reading_objects(fresh_conn):
    raw=config(); raw["collectors"]=["s3"]; setup(fresh_conn,raw)
    fake = Fake({("s3","list_buckets"):[{"Buckets":[{"Name":"first-bucket","BucketRegion":REGION}],"ContinuationToken":"next"},{"Buckets":[{"Name":"second-bucket","BucketRegion":REGION}]}]})
    d.run_scan(fresh_conn,job(fresh_conn),client_factory=fake,now=NOW)
    assert fake.calls[0][2] == {"BucketRegion":REGION,"MaxBuckets":100}
    assert fake.calls[1][2]["ContinuationToken"] == "next"
    assert len(d.inventory(fresh_conn,VIEWER)["resources"]) == 2


def test_fixed_catalog_rejects_mutation_before_client_creation():
    obs = d.Observation(lambda *_:pytest.fail("Client must not be retrieved"),ACCOUNT,REGION,NOW.isoformat(),d.Budget())
    with pytest.raises(PermissionError):
        obs.call("ec2","delete_volume",VolumeId="vol-1")


def test_assumed_role_always_used_with_read_only_session_and_identity_check(monkeypatch):
    fake_boto = types.ModuleType("boto3")
    fake_config = types.ModuleType("botocore.config"); fake_config.Config=lambda **kw:kw
    monkeypatch.setitem(sys.modules,"boto3",fake_boto)
    monkeypatch.setitem(sys.modules,"botocore.config",fake_config)
    calls=[]; assumes=[]
    class Session:
        def client(self, service, **kwargs):
            calls.append((service,kwargs))
            class Client:
                def assume_role(self, **request):
                    assumes.append(request)
                    return {"Credentials":{"AccessKeyId":"test-key","SecretAccessKey":"test-secret","SessionToken":"test-token"}}
                def get_caller_identity(self):
                    return {"Account":ACCOUNT,"Arn":f"arn:aws:sts::{ACCOUNT}:assumed-role/CostLensDiscovery/session"}
            return Client()
    factory=d.client_factory(config(),session=Session())
    factory("ec2",ACCOUNT,REGION); factory("ec2",ACCOUNT,REGION)
    assert len(assumes)==1 and assumes[0]["DurationSeconds"]==900
    assert assumes[0]["ExternalId"]=="customer-external-id"
    policy=json.loads(assumes[0]["Policy"])
    assert len(assumes[0]["Policy"])<=2048
    assert any(s["Effect"]=="Deny" and "NotAction" in s for s in policy["Statement"])
    assert all("GetObject" not in json.dumps(s) for s in policy["Statement"])
    assert calls[-1][1]["aws_session_token"]=="test-token"
    with pytest.raises(PermissionError): factory("ec2","999999999999",REGION)
    with pytest.raises(PermissionError): factory("ec2",ACCOUNT,"eu-west-1")
    with pytest.raises(PermissionError): factory("iam",ACCOUNT,REGION)


def test_all_collectors_fit_regional_sts_policy_limit():
    raw=config(); raw["collectors"]=list(d.COLLECTORS)
    assert len(storage.encode(d.session_policy(raw,REGION))) <= 2048


def test_sdk_initialization_failure_is_visible_and_retains_previous(fresh_conn, monkeypatch):
    setup(fresh_conn)
    d.run_scan(fresh_conn, job(fresh_conn), client_factory=Fake(ec2()), now=NOW)
    def unavailable(*args, **kwargs):
        raise ModuleNotFoundError("SDK detail must not leak")
    monkeypatch.setattr(d,"client_factory",unavailable)
    d.run_scan(fresh_conn,job(fresh_conn,"request-0002"),now=NOW+timedelta(hours=1))
    result=d.inventory(fresh_conn,VIEWER)
    assert result["coverage"][0]["status"]=="failed"
    assert result["coverage"][0]["retained_previous"] and len(result["resources"])==2
    assert "SDK detail" not in json.dumps(result)


def network():
    return {("ec2",op):{field:[]} for op,field in (
        ("describe_vpcs","Vpcs"),("describe_subnets","Subnets"),
        ("describe_route_tables","RouteTables"),("describe_nat_gateways","NatGateways"),
        ("describe_addresses","Addresses"),("describe_network_interfaces","NetworkInterfaces"),
        ("describe_security_groups","SecurityGroups"),("describe_internet_gateways","InternetGateways"))}


def test_shared_vpc_uses_observed_owner_not_participant_account(fresh_conn):
    raw=config();raw["collectors"]=["ec2","network"];setup(fresh_conn,raw)
    owner="222222222222"
    responses={**ec2(),**network()}
    responses[("ec2","describe_vpcs")]["Vpcs"]=[{"VpcId":"vpc-001","OwnerId":owner}]
    responses[("ec2","describe_subnets")]["Subnets"]=[{"SubnetId":"subnet-001","OwnerId":owner,
        "SubnetArn":f"arn:aws:ec2:{REGION}:{owner}:subnet/subnet-001","VpcId":"vpc-001"}]
    d.run_scan(fresh_conn,job(fresh_conn),client_factory=Fake(responses),now=NOW)
    result=d.inventory(fresh_conn,VIEWER)
    shared=[r for r in result["resources"] if r["resource_type"] in ("vpc","subnet")]
    assert len(shared)==2
    assert all(r["account_id"]==ACCOUNT and r["owner_account_id"]==owner for r in shared)
    assert all(f":{owner}:" in r["arn"] for r in shared)
    links=[e for e in result["relationships"] if e["kind"] in ("in_vpc","in_subnet")]
    assert links and all(f":{owner}:" in e["target"] and not e["unresolved"] for e in links)
    assert not any(f":{ACCOUNT}:vpc/" in e["target"] for e in links)


def test_missing_network_ownership_stays_an_unresolved_reference(fresh_conn):
    setup(fresh_conn)
    d.run_scan(fresh_conn,job(fresh_conn),client_factory=Fake(ec2()),now=NOW)
    result=d.inventory(fresh_conn,VIEWER)
    links=[e for e in result["relationships"] if e["kind"] in ("in_vpc","in_subnet")]
    assert len(links)==2 and all(e["unresolved"] for e in links)
    assert all(e["target"].startswith("aws-ref:") for e in links)


def test_elb_nested_reads_preserve_each_pages_provenance(fresh_conn):
    raw=config();raw["collectors"]=["elb"];setup(fresh_conn,raw)
    arn=lambda name:f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT}:targetgroup/{name}/123"
    groups=[{"TargetGroupArn":arn(name),"TargetGroupName":name,"TargetType":"instance"} for name in ("one","two")]
    fake=Fake({("elbv2","describe_load_balancers"):{"LoadBalancers":[]},
        ("elbv2","describe_target_groups"):{"TargetGroups":groups,"ResponseMetadata":{"RequestId":"groups-request"}},
        ("elbv2","describe_target_health"):{"TargetHealthDescriptions":[],"ResponseMetadata":{"RequestId":"health-request"}}})
    d.run_scan(fresh_conn,job(fresh_conn),client_factory=fake,now=NOW)
    result=d.inventory(fresh_conn,VIEWER)
    assert result["coverage"][0]["status"]=="complete"
    assert all(r["provenance"]["operation"]=="elasticloadbalancing:DescribeTargetGroups" for r in result["resources"])
    assert all(r["provenance"]["request_id"]=="groups-request" for r in result["resources"])


def test_rds_keeps_canonical_arns_and_omits_credentials(fresh_conn):
    raw=config();raw["collectors"]=["rds"];setup(fresh_conn,raw)
    fake=Fake({("rds","describe_db_instances"):{"DBInstances":[{"DBInstanceIdentifier":"orders",
        "DBInstanceArn":f"arn:aws:rds:{REGION}:{ACCOUNT}:db:orders","MasterUsername":"not-required", "DBClusterIdentifier":"orders-cluster"}]},
        ("rds","describe_db_clusters"):{"DBClusters":[{"DBClusterIdentifier":"orders-cluster","Engine":"aurora-postgresql"}]}})
    d.run_scan(fresh_conn,job(fresh_conn),client_factory=fake,now=NOW)
    result=d.inventory(fresh_conn,VIEWER)
    assert len(result["resources"])==2 and "not-required" not in json.dumps(result)
    assert any(e["target"].endswith(":cluster:orders-cluster") for e in result["relationships"])
