"""AWS onboarding contracts with real export parsing and bounded fake AWS APIs."""
import copy
import csv
import io
import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from costlens.ingest.cur2 import REQUIRED_COLUMNS
from costlens.store import connect, transaction
from costlens.workflow import onboarding as ob, storage, worker, api
from costlens.workflow.access import AccessContext

ACCOUNT = "123456789012"
ADMIN = AccessContext("admin", role="administrator", unrestricted=True)


def config():
    return dict(account_id=ACCOUNT, region="eu-central-1", accounts=[ACCOUNT],
                sources=[dict(id="customer-cur", kind="cur", bucket="customer-exports", prefix="cur/")],
                athena=dict(database="billing", table="cur", workgroup="costlens", results_uri="s3://app-results/queries/", table_uri="s3://customer-exports/cur/data/"))


def post(conn, action, **values):
    values.setdefault("version", ob.read(conn)["version"])
    values.setdefault("request_key", uuid4().hex)
    return api.dispatch(conn, ADMIN, "POST", "/api/workflow/onboarding/"+action, values)


class S3:
    def __init__(self):
        self.modified = ob.instant()-timedelta(minutes=5)
        day = (ob.instant()-timedelta(days=1)).date().isoformat()
        row = {c:"" for c in REQUIRED_COLUMNS}
        row.update(identity_line_item_id="row-1", bill_billing_period_start_date=day[:7]+"-01T00:00:00Z", bill_payer_account_id=ACCOUNT,
                   line_item_usage_account_id=ACCOUNT, line_item_line_item_type="Usage", line_item_usage_start_date=day+"T00:00:00Z",
                   line_item_usage_end_date=day+"T01:00:00Z", line_item_product_code="AmazonEC2", line_item_usage_type="EBS:VolumeUsage.gp2",
                   line_item_usage_amount="1", line_item_unblended_cost="0.10", resource_tags="{}", line_item_currency_code="USD")
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(row)); writer.writeheader(); writer.writerow(row)
        self.objects = {"cur/data/rows.csv":buf.getvalue().encode(), "cur/Manifest.json":json.dumps({"reportKeys":["cur/data/rows.csv"], "billingPeriod":day[:7], "executionId":"one"}).encode()}
        self.calls = []

    def list_objects_v2(self, **kw):
        self.calls.append(("list", kw))
        return {"Contents":[{"Key":key} for key in self.objects]}

    def head_object(self, **kw):
        self.calls.append(("head", kw))
        if kw["Key"] not in self.objects:
            raise ClientError({"Error":{"Code":"NoSuchKey"}}, "HeadObject")
        data = self.objects[kw["Key"]]
        return dict(ContentLength=len(data), ETag=storage.digest(data.hex()), LastModified=self.modified)

    def get_object(self, **kw):
        self.calls.append(("get", kw))
        return {"Body":io.BytesIO(self.objects[kw["Key"]])}


class Athena:
    def __init__(self):
        a=config()["athena"]
        self.configuration=dict(EnforceWorkGroupConfiguration=True, BytesScannedCutoffPerQuery=10_000_000,
            ResultConfiguration=dict(OutputLocation=a["results_uri"], ExpectedBucketOwner=ACCOUNT, EncryptionConfiguration={"EncryptionOption":"SSE_S3"}))
        self.queries=[]
    def get_work_group(self, **kw):
        return {"WorkGroup":{"Configuration":self.configuration}}
    def start_query_execution(self, **kw):
        self.queries.append(kw)
        return {"QueryExecutionId":"bounded-query"}
    def get_query_execution(self, **kw):
        return {"QueryExecution":{"Status":{"State":"SUCCEEDED"},"Statistics":{"DataScannedInBytes":1000}}}
    def get_query_results(self, **kw):
        return {"ResultSet":{"ResultSetMetadata":{"ColumnInfo":[{"Name":"account_id"}]},"Rows":[{"Data":[{"VarCharValue":"account_id"}]},{"Data":[{"VarCharValue":ACCOUNT}]}]}}


class Glue:
    def __init__(self):
        self.partition="s3://customer-exports/cur/data/2026/"
    def get_table(self, **kw):
        return {"Table":{"TableType":"EXTERNAL_TABLE","StorageDescriptor":{"Location":config()["athena"]["table_uri"]}}}
    def get_partitions(self, **kw):
        return {"Partitions":[{"StorageDescriptor":{"Location":self.partition}}]}


class Session:
    def __init__(self, account=ACCOUNT):
        self.s3,self.athena,self.glue=S3(),Athena(),Glue()
        self.sts=SimpleNamespace(get_caller_identity=lambda:dict(Account=account,Arn=f"arn:aws:sts::{account}:assumed-role/worker/session"))
    def client(self, service, **kw):
        return getattr(self,service)


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("COSTLENS_BACKEND","local")
    monkeypatch.delenv("COSTLENS_BEHIND_AUTH_PROXY",raising=False)


def validate(conn, session=None):
    row=post(conn,"validate")
    job=worker.claim(conn)
    assert job["kind"]=="onboarding"
    ob.validate_job(conn,job["payload"],session or Session())
    worker.complete(conn,job)
    return ob.read(conn)


def test_end_to_end_validation_activation_and_restart(fresh_conn):
    row=post(fresh_conn,"save",config=config())
    assert row["status"]=="draft"
    assert all(m["enabled"] for m in ob.read(fresh_conn)["modules"])
    with pytest.raises(ValueError,match="validation"):
        post(fresh_conn,"finish")
    session=Session()
    row=validate(fresh_conn,session)
    assert row["status"]=="validated",row["checks"]
    assert len(row["checks"])==4
    assert fresh_conn.execute("SELECT COUNT(*) FROM line_items").fetchone()[0]==0
    assert all(call[0] in {"list","get","head"} for call in session.s3.calls)
    assert "LIMIT 1" in session.athena.queries[0]["QueryString"]
    row=post(fresh_conn,"finish")
    assert row["status"]=="ready"
    assert ob.active_registrations(fresh_conn)[0].id=="customer-cur"
    assert fresh_conn.execute("SELECT COUNT(*) FROM wf_jobs WHERE kind='source'").fetchone()[0]==1
    path=fresh_conn.execute("PRAGMA database_list").fetchone()[2]
    reopened=connect(path)
    try:
        assert ob.read(reopened)["status"]=="ready"
    finally:
        reopened.close()


@pytest.mark.parametrize("case",["identity","missing","stale","schema","scope","empty","partition","workgroup","denied"])
def test_failed_checks_never_activate_or_replace_data(fresh_conn,case):
    post(fresh_conn,"save",config=config())
    session=Session("999999999999" if case=="identity" else ACCOUNT)
    if case=="missing": del session.s3.objects["cur/data/rows.csv"]
    if case=="empty": session.s3.objects={}
    if case=="stale": session.s3.modified-=timedelta(days=10)
    if case=="schema": session.s3.objects["cur/data/rows.csv"]=b"unknown\nsensitive-example-value\n"
    if case=="scope": session.s3.objects["cur/data/rows.csv"]=session.s3.objects["cur/data/rows.csv"].replace(ACCOUNT.encode(),b"999999999999")
    if case=="partition": session.glue.partition="s3://unrelated-private/data/"
    if case=="workgroup": session.athena.configuration["EnforceWorkGroupConfiguration"]=False
    if case=="denied":
        def denied(**kw): raise ClientError({"Error":{"Code":"AccessDenied","Message":"secret-body"}},"GetObject")
        session.s3.get_object=denied
    row=validate(fresh_conn,session)
    assert row["status"] in ("needs_attention","waiting_for_data"),row
    with pytest.raises(ValueError): post(fresh_conn,"finish")
    assert not ob.active_registrations(fresh_conn)
    assert fresh_conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]==0
    assert "secret-body" not in json.dumps(row) and "sensitive-example-value" not in json.dumps(row)


def test_latest_incomplete_manifest_cannot_fall_back_to_old_valid_delivery(fresh_conn):
    post(fresh_conn,"save",config=config())
    session=Session()
    session.s3.objects["cur/new-Manifest.json"]=json.dumps({"reportKeys":["cur/missing.csv"]}).encode()
    original=session.s3.head_object
    def head(**kw):
        result=original(**kw)
        if kw["Key"]=="cur/new-Manifest.json":result["LastModified"]+=timedelta(minutes=1)
        return result
    session.s3.head_object=head
    assert validate(fresh_conn,session)["status"]=="needs_attention"


def test_queued_job_cannot_validate_newer_draft(fresh_conn):
    post(fresh_conn,"save",config=config())
    post(fresh_conn,"validate")
    job=worker.claim(fresh_conn)
    new=config(); new["sources"][0]["prefix"]="cur/updated/"; new["athena"]["table_uri"]="s3://customer-exports/cur/updated/data/"
    post(fresh_conn,"save",config=new)
    ob.validate_job(fresh_conn,job["payload"],Session())
    assert ob.read(fresh_conn)["status"]=="draft"


def test_idempotency_cas_and_no_caller_readiness(fresh_conn):
    body=dict(version=0,request_key="same-request-key",config=config())
    first=post(fresh_conn,"save",**body)
    assert post(fresh_conn,"save",**body)==first
    with pytest.raises(storage.Conflict):post(fresh_conn,"save",version=0,config=config())
    with pytest.raises(ValueError):post(fresh_conn,"finish",status="ready")
    with pytest.raises(ValueError):post(fresh_conn,"save",config=config(),aws_secret_access_key="never-store")
    assert "never-store" not in json.dumps([dict(r) for r in fresh_conn.execute("SELECT * FROM wf_requests")])


@pytest.mark.parametrize("context",[AccessContext("viewer",unrestricted=True),AccessContext("op",role="operator",unrestricted=True),AccessContext("scoped",role="administrator",accounts=(ACCOUNT,)),AccessContext("team",role="administrator",unrestricted=True,teams=("team",))])
def test_only_installation_admin_can_access(context,fresh_conn):
    for method in ("GET","POST"):
        with pytest.raises(PermissionError):
            api.dispatch(fresh_conn,context,method,"/api/workflow/onboarding"+("/save" if method=="POST" else ""),dict(config=config(),version=0,request_key="request-123"))


def test_expired_checks_block_finish_and_preserve_active_registration(fresh_conn,monkeypatch):
    post(fresh_conn,"save",config=config())
    row=validate(fresh_conn)
    monkeypatch.setattr(ob,"instant",lambda:ob.timestamp(row["valid_until"])+timedelta(seconds=1))
    assert ob.read(fresh_conn)["status"]=="needs_attention"
    with pytest.raises(ValueError):post(fresh_conn,"finish")


def test_revalidation_failure_preserves_prior_source(fresh_conn):
    post(fresh_conn,"save",config=config());validate(fresh_conn);post(fresh_conn,"finish")
    # Activation schedules source ingestion. Do not let it precede this test's validation job.
    fresh_conn.execute("UPDATE wf_jobs SET status='complete' WHERE kind='source'")
    bad=Session();bad.s3.objects={}
    assert validate(fresh_conn,bad)["status"]=="waiting_for_data"
    assert len(ob.active_registrations(fresh_conn))==1


def test_rejects_unsafe_configurations():
    for change in (lambda c:c.update(access_key="bad"),lambda c:c["athena"].update(results_uri="s3://customer-exports/results/"),
                   lambda c:c["athena"].update(table="cur; DROP TABLE x"),lambda c:c["sources"][0].update(prefix="cur/../"),
                   lambda c:c["sources"].append(copy.deepcopy(c["sources"][0]))):
        c=config();change(c)
        with pytest.raises(ValueError):ob.configuration(c)


def test_hosted_scope_must_match_deployed_agents(fresh_conn,monkeypatch):
    monkeypatch.setenv("COSTLENS_BEHIND_AUTH_PROXY","true")
    monkeypatch.delenv("COSTLENS_ATHENA_SCOPE",raising=False)
    post(fresh_conn,"save",config=config())
    row=validate(fresh_conn)
    assert row["status"]=="needs_attention"
    assert "COSTLENS_ATHENA_SCOPE" in row["checks"][1]["message"]


def test_worker_discovers_wizard_registration_without_restart(fresh_conn):
    post(fresh_conn,"save",config=config());validate(fresh_conn);post(fresh_conn,"finish")
    assert ob.merge_registrations(fresh_conn,[])[0].id=="customer-cur"
    existing=ob.active_registrations(fresh_conn)[0]
    assert ob.merge_registrations(fresh_conn,[existing])==[existing]


def test_inflight_edit_discards_validation_results(fresh_conn,monkeypatch):
    post(fresh_conn,"save",config=config());post(fresh_conn,"validate")
    job=worker.claim(fresh_conn)
    original=ob.inspect_source
    def changed(*args):
        post(fresh_conn,"save",config=config())
        return original(*args)
    monkeypatch.setattr(ob,"inspect_source",changed)
    ob.validate_job(fresh_conn,job["payload"],Session())
    assert ob.read(fresh_conn)["status"]=="draft"
    assert ob.read(fresh_conn)["checks"]==[]


def test_expired_active_connection_is_revalidated_automatically(fresh_conn):
    post(fresh_conn,"save",config=config());validate(fresh_conn);row=post(fresh_conn,"finish")
    fresh_conn.execute("UPDATE wf_jobs SET status='complete' WHERE kind='source'")
    with transaction(fresh_conn):
        storage.put(fresh_conn,"onboarding","aws",dict(row,valid_until=(ob.instant()-timedelta(seconds=1)).isoformat()),"test",row["version"])
    ob.schedule_revalidation(fresh_conn)
    job=worker.claim(fresh_conn)
    assert job["kind"]=="onboarding"
    ob.validate_job(fresh_conn,job["payload"],Session())
    assert ob.read(fresh_conn)["status"]=="ready"


def test_activated_registration_is_ingested_by_existing_worker(fresh_conn,monkeypatch,tmp_path):
    import boto3
    from costlens.workflow import cli
    post(fresh_conn,"save",config=config());validate(fresh_conn);post(fresh_conn,"finish")
    worker.enqueue(fresh_conn,"source",{"source_id":"retired-export"},"retired")
    worker_config=tmp_path/"worker.json";worker_config.write_text('{"sources":[]}')
    monkeypatch.setattr(boto3,"Session",lambda **kw:Session())
    monkeypatch.setattr(cli.api,"synchronize",lambda *args:None)
    monkeypatch.setattr(cli.savings,"refresh",lambda *args:None)
    database=fresh_conn.execute("PRAGMA database_list").fetchone()[2]
    cli.run(database,worker_config,once=True)
    assert fresh_conn.execute("SELECT COUNT(*) FROM line_items").fetchone()[0]==1
    assert not fresh_conn.execute("SELECT 1 FROM wf_jobs WHERE status='failed'").fetchone()


def test_waiting_connection_retries_after_export_arrives(fresh_conn):
    post(fresh_conn,"save",config=config())
    missing=Session();missing.s3.objects={}
    row=validate(fresh_conn,missing)
    assert row["status"]=="waiting_for_data"
    ob.schedule_revalidation(fresh_conn)
    assert worker.claim(fresh_conn) is None
    with transaction(fresh_conn):
        storage.put(fresh_conn,"onboarding","aws",dict(row,checked_at=(ob.instant()-timedelta(hours=2)).isoformat()),"test",row["version"])
    ob.schedule_revalidation(fresh_conn)
    job=worker.claim(fresh_conn)
    ob.validate_job(fresh_conn,job["payload"],Session())
    assert ob.read(fresh_conn)["status"]=="validated"
    assert not ob.active_registrations(fresh_conn)
