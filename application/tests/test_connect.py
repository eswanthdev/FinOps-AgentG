"""Connect AWS: the payer account ID in, a pre-filled stack out, then a check of the roles it made."""
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from costlens.store import connect as open_db
from costlens.workflow import connect


class Context(SimpleNamespace):
    def require(self, role):
        if role == "admin" and self.role != "administrator":
            raise PermissionError("administrators only")


ADMIN = Context(role="administrator", unrestricted=True, teams=(), user_id="u1")


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("COSTLENS_ACCOUNT", "111111111111")
    monkeypatch.setenv("COSTLENS_ROLE_PREFIX", "acme")
    monkeypatch.setenv("COSTLENS_CUSTOMER_TEMPLATE_URL", "https://acme-onboarding-111111111111.s3.amazonaws.com/customer/customer-account.yaml")
    conn = open_db(str(tmp_path / "c.sqlite"))
    yield conn
    conn.close()


class Sts:
    def __init__(self, opens):
        self.opens, self.asked = opens, []

    def assume_role(self, RoleArn, ExternalId, **_):
        self.asked.append((RoleArn, ExternalId))
        account = RoleArn.split(":")[4]
        if account not in self.opens:
            raise type("E", (Exception,), {"response": {"Error": {"Code": "AccessDenied"}}})()
        return {"Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c"}}


class Org:
    def get_paginator(self, _):
        accounts = [{"Id": "222222222222", "Name": "payer", "Status": "ACTIVE"}, {"Id": "333333333333", "Name": "prod", "Status": "ACTIVE"},
                    {"Id": "444444444444", "Name": "dev", "Status": "ACTIVE"}, {"Id": "555555555555", "Name": "closed", "Status": "SUSPENDED"}]
        return SimpleNamespace(paginate=lambda: [{"Accounts": accounts}])


def test_one_account_id_gives_a_filled_in_stack(db):
    made = connect.start(db, ADMIN, {"account_id": "2222-2222-2222", "region": "ap-south-1", "organization": True})
    url = urlparse(made["launch_url"])
    assert url.netloc == "ap-south-1.console.aws.amazon.com" and "quickcreate" in url.fragment
    sent = {k: v[0] for k, v in parse_qs(url.fragment.split("?", 1)[1]).items()}
    assert sent["templateURL"].endswith("/customer/customer-account.yaml") and sent["param_CostLensAccountId"] == "111111111111"
    assert sent["param_CostLensRolePrefix"] == "acme" and sent["param_ChildAccounts"] == "Yes" and sent["param_Prefix"].startswith("cl-")
    assert sent["param_ExternalId"] == made["parameters"]["ExternalId"] and len(sent["param_ExternalId"]) == 27
    again = connect.start(db, ADMIN, {"account_id": "222222222222", "region": "ap-south-1", "organization": True})
    assert again["id"] == made["id"], "asking again gives the same values, so a link sent earlier still works"
    single = connect.start(db, ADMIN, {"account_id": "222222222222", "region": "ap-south-1", "organization": False})
    assert single["prefix"] != made["prefix"] and single["parameters"]["ChildAccounts"] == "No"


@pytest.mark.parametrize("bad", [{"account_id": "12345"}, {"account_id": "222222222222", "region": "mars-1"}, {"account_id": "222222222222", "organization": "yes"}])
def test_bad_input_is_refused(db, bad):
    with pytest.raises(ValueError):
        connect.start(db, ADMIN, bad)


def test_only_administrators_who_see_everything_connect(db):
    with pytest.raises(PermissionError):
        connect.dispatch(db, Context(role="operator", unrestricted=True, teams=(), user_id="u2"), "GET", [], {})
    with pytest.raises(PermissionError):
        connect.dispatch(db, Context(role="administrator", unrestricted=False, teams=(), user_id="u3"), "GET", [], {})


def test_without_the_template_address_no_stack_is_handed_out(db, monkeypatch):
    monkeypatch.setenv("COSTLENS_CUSTOMER_TEMPLATE_URL", "")
    assert connect.dispatch(db, ADMIN, "GET", [], {})["ready"] is False
    with pytest.raises(ValueError, match="cannot hand out"):
        connect.start(db, ADMIN, {"account_id": "222222222222"})


def test_the_check_waits_for_the_stack_then_reads_every_account(db):
    made = connect.start(db, ADMIN, {"account_id": "222222222222", "organization": True})
    row = db.execute("SELECT * FROM aws_connections WHERE id = ?", (made["id"],)).fetchone()
    waiting = connect.check(db, row, sts=Sts(set()), organizations=Org())
    assert waiting["status"] == "waiting" and "Run the stack" in waiting["result"]["message"]
    sts = Sts({"222222222222", "333333333333"})
    partial = connect.check(db, row, sts=sts, organizations=Org())
    assert partial["status"] == "partial" and partial["result"]["opened"] == 2 and partial["result"]["total"] == 3, "suspended accounts are left out"
    assert all(arn.endswith(f"role/{made['prefix']}-reader") and xid == row["external_id"] for arn, xid in sts.asked)
    done = connect.check(db, row, sts=Sts({"222222222222", "333333333333", "444444444444"}), organizations=Org())
    assert done["status"] == "connected" and done["result"]["message"] == "CostLens can read every account."
    assert connect.due(db) == [], "a connected account is not checked again"
    with pytest.raises(ValueError, match="stays"):
        connect.dispatch(db, ADMIN, "POST", ["forget"], {"id": made["id"]})


def test_a_single_account_needs_only_its_own_role(db):
    made = connect.start(db, ADMIN, {"account_id": "222222222222", "organization": False})
    row = db.execute("SELECT * FROM aws_connections WHERE id = ?", (made["id"],)).fetchone()
    done = connect.check(db, row, sts=Sts({"222222222222"}), organizations=None)
    assert done["status"] == "connected" and done["result"]["total"] == 1
    assert json.loads(db.execute("SELECT result FROM aws_connections WHERE id = ?", (made["id"],)).fetchone()[0])["payer"] is True


def test_the_downloaded_file_carries_every_value_as_its_default(db, monkeypatch):
    from pathlib import Path
    import yaml
    text = (Path(__file__).resolve().parents[2] / "infrastructure" / "customer" / "customer-account.yaml").read_text(encoding="utf-8")
    monkeypatch.setattr(connect, "template_text", lambda url: text)
    made = connect.start(db, ADMIN, {"account_id": "222222222222", "region": "ap-south-1", "organization": True})
    file = connect.dispatch(db, ADMIN, "POST", ["download"], {"id": made["id"]})
    assert file["filename"] == f"costlens-{made['prefix']}.yaml"

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor("!", lambda loader, tag, node: None)
    parameters = yaml.load(file["body"], Loader=Loader)["Parameters"]
    assert {k: parameters[k]["Default"] for k in made["parameters"]} == made["parameters"]
    assert file["body"].count("\n") == text.count("\n"), "only the parameter lines change"
    with pytest.raises(ValueError, match="no parameter"):
        connect.filled("AWSTemplateFormatVersion: x\nParameters:\n", {"ExternalId": "x"})


def test_using_a_connection_points_every_reader_at_it(db, monkeypatch):
    from costlens import customer
    monkeypatch.setenv("COSTLENS_CONNECTION_URI", "s3://lake-athena-111111111111/costlens/connection.json")
    monkeypatch.setenv("COSTLENS_READ_ROLE", "old-reader")
    monkeypatch.setenv("COSTLENS_COLLECTOR_CONFIG", '{"accounts": ["999999999999"], "regions": ["us-east-1"]}')
    made = connect.start(db, ADMIN, {"account_id": "222222222222", "region": "ap-south-1", "organization": True})
    row = db.execute("SELECT * FROM aws_connections WHERE id = ?", (made["id"],)).fetchone()
    with pytest.raises(ValueError, match="Check the connection first"):
        connect.use(db, ADMIN, {"id": made["id"]}, put=lambda **kw: None)
    connect.check(db, row, sts=Sts({"222222222222", "333333333333"}), organizations=Org())
    stored = {}
    connect.use(db, ADMIN, {"id": made["id"]}, put=lambda **kw: stored.update(kw))
    chosen = json.loads(stored["Body"])
    assert stored["Bucket"] == "lake-athena-111111111111" and stored["Key"] == "costlens/connection.json"
    assert chosen["accounts"] == ["222222222222", "333333333333"], "only the accounts whose role opened"
    monkeypatch.setattr(customer, "active", lambda: chosen)
    assert customer.read_role() == f"{made['prefix']}-reader" and customer.account() == "222222222222"
    assert customer.external_id() == {"ExternalId": row["external_id"]}
    config = customer.collector_config()
    assert config["accounts"] == chosen["accounts"] and config["regions"] == ["ap-south-1", "us-east-1"]
    assert config["roles"]["333333333333"] == f"arn:aws:iam::333333333333:role/{made['prefix']}-reader"
    monkeypatch.setattr(customer, "active", lambda: None)
    assert customer.read_role() == "old-reader" and customer.collector_config()["accounts"] == ["999999999999"], "without a choice the operator's settings stand"
