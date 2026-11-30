"""Application API -> persistent job -> discovery -> scoped topology acceptance."""
import json
from datetime import datetime, timezone, timedelta
from uuid import uuid4

import pytest

from costlens.store import connect
from costlens.workflow import api, discovery, storage, worker, cli
from costlens.workflow.access import AccessContext
from tests.test_triage import ADMIN, ACCOUNT


def registration():
    return dict(name="Production", account_id=ACCOUNT, role_arn=f"arn:aws:iam::{ACCOUNT}:role/CostLensDiscovery",
                external_id="example-external-id", regions=["eu-central-1"], collectors=["ec2"], enabled=True, interval_hours=0)


def link(conn):
    return api.dispatch(conn, ADMIN, "POST", "/api/workflow/context/accounts",
                        dict(metadata=registration(), version=0, request_key=uuid4().hex))


class EC2:
    def __init__(self):
        self.calls = []

    def describe_instances(self, **kwargs):
        self.calls.append("describe_instances")
        return {"Reservations": [{"Instances": [{"InstanceId": "i-example", "InstanceType": "m6i.large",
            "VpcId": "vpc-example", "SubnetId": "subnet-example", "BlockDeviceMappings": [{"Ebs": {"VolumeId": "vol-example"}}]}]}]}

    def describe_volumes(self, **kwargs):
        self.calls.append("describe_volumes")
        return {"Volumes": [{"VolumeId": "vol-example", "VolumeType": "gp2", "Size": 100,
            "Attachments": [{"InstanceId": "i-example", "State": "attached"}]}]}


def test_real_api_queue_worker_and_restart(fresh_conn):
    account = link(fresh_conn)
    assert account["id"] == ACCOUNT and "external_id" not in account
    assert account["external_id_configured"]
    request = dict(request_key=uuid4().hex)
    route = f"/api/workflow/context/accounts/{ACCOUNT}/discover"
    queued = api.dispatch(fresh_conn, ADMIN, "POST", route, request)
    assert api.dispatch(fresh_conn, ADMIN, "POST", route, request) == queued
    assert fresh_conn.execute("SELECT count(*) FROM wf_jobs").fetchone()[0] == 1
    assert "example-external-id" not in fresh_conn.execute("SELECT payload FROM wf_jobs").fetchone()[0]
    client = EC2()
    def factory(service, account, region):
        assert (service, account, region) == ("ec2", ACCOUNT, "eu-central-1")
        return client
    assert worker.run_once(fresh_conn, {"account_discovery": lambda payload: discovery.run_scan(fresh_conn, payload, client_factory=factory)})
    assert fresh_conn.execute("SELECT status FROM wf_jobs").fetchone()[0] == "complete"
    assert client.calls == ["describe_instances", "describe_volumes"]
    reopened = connect(fresh_conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        view = api.dispatch(reopened, ADMIN, "GET", "/api/workflow/context/topology", query={"account": [ACCOUNT]})
        assert {r["resource_id"] for r in view["resources"]} == {"i-example", "vol-example"}
        assert any(e["kind"] == "attached_to" for e in view["relationships"])
        assert view["coverage"][0]["status"] == "complete"
        assert "example-external-id" not in json.dumps(view)
        viewer = AccessContext("reader", accounts=(ACCOUNT,))
        accounts = api.dispatch(reopened, viewer, "GET", "/api/workflow/context/accounts")
        assert "role_arn" not in accounts["records"][0]
        assert not accounts["can_discover"]
        unauthorized = AccessContext("other", accounts=("999999999999",))
        assert api.dispatch(reopened, unauthorized, "GET", "/api/workflow/context/topology")["resources"] == []
        with pytest.raises(PermissionError):
            api.dispatch(reopened, unauthorized, "GET", "/api/workflow/context/topology", query={"account": [ACCOUNT]})
    finally:
        reopened.close()


def test_api_discovery_permissions_and_registration_cas(fresh_conn):
    row = link(fresh_conn)
    for access in (AccessContext("viewer", accounts=(ACCOUNT,)),
                   AccessContext("operator", role="operator", accounts=("999999999999",)),
                   AccessContext("team", role="administrator", accounts=(ACCOUNT,), teams=("platform",))):
        with pytest.raises(PermissionError):
            api.dispatch(fresh_conn, access, "POST", f"/api/workflow/context/accounts/{ACCOUNT}/discover", dict(request_key=uuid4().hex))
    with pytest.raises(storage.Conflict):
        link(fresh_conn)
    with pytest.raises(ValueError):
        api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/context/accounts/999999999999",
                     dict(metadata=registration(), version=row["version"], request_key=uuid4().hex))


def test_cli_registers_handler_and_preserves_workspace_boundary(fresh_conn, monkeypatch, tmp_path):
    config = tmp_path / "worker.json"
    config.write_text("{}")
    db = fresh_conn.execute("PRAGMA database_list").fetchone()[2]
    calls = []
    monkeypatch.setattr("costlens.agent.telemetry.configure_aws_export", lambda: None)
    monkeypatch.setattr(worker, "schedule", lambda *args: None)
    monkeypatch.setattr(discovery, "schedule", lambda conn, **kwargs: calls.append(kwargs["workspace_id"]))
    monkeypatch.setattr(cli.onboarding, "schedule_revalidation", lambda *args: None)
    def once(conn, handlers):
        assert "account_discovery" in handlers
        with pytest.raises(PermissionError):
            handlers["account_discovery"]({"workspace_id": "other-workspace"})
        return False
    monkeypatch.setattr(worker, "run_once", once)
    monkeypatch.setenv("COSTLENS_WORKSPACE_ID", "test-workspace")
    cli.run(db, config, once=True)
    assert calls == ["test-workspace"]
