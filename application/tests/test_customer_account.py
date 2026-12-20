"""CostLens in one account reading another: which account each call goes to."""
from datetime import datetime, timedelta, timezone

import pytest

from costlens import customer
from costlens.workflow import purchases


class Sts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **asked):
        self.calls.append(asked)
        return {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": "T",
                                "Expiration": datetime.now(timezone.utc) + timedelta(hours=1)}}


class Maker:
    def __init__(self):
        self.made = []

    def client(self, service, **given):
        self.made.append((service, given))
        return object()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("COSTLENS_CUSTOMER_ACCOUNT", "COSTLENS_EXTERNAL_ID", "COSTLENS_READ_ROLE"):
        monkeypatch.delenv(name, raising=False)
    customer._HELD.clear()


def test_without_a_customer_nothing_changes():
    maker, sts = Maker(), Sts()
    customer.client("ce", "us-east-1", session=maker, sts=sts)
    assert maker.made == [("ce", {"region_name": "us-east-1"})] and not sts.calls
    assert customer.billed("111111111111") == "111111111111" and customer.external_id() == {}


def test_customer_calls_use_the_role_with_the_external_id(monkeypatch):
    monkeypatch.setenv("COSTLENS_CUSTOMER_ACCOUNT", "222222222222")
    monkeypatch.setenv("COSTLENS_READ_ROLE", "CostLensReadOnly")
    monkeypatch.setenv("COSTLENS_EXTERNAL_ID", "abc-123")
    maker, sts = Maker(), Sts()
    customer.client("ce", "us-east-1", session=maker, sts=sts)
    customer.client("budgets", "us-east-1", session=maker, sts=sts)
    assert len(sts.calls) == 1, "keys are reused until they are about to end"
    assert sts.calls[0]["RoleArn"] == "arn:aws:iam::222222222222:role/CostLensReadOnly" and sts.calls[0]["ExternalId"] == "abc-123"
    assert maker.made[0][1]["aws_session_token"] == "T" and customer.billed("111111111111") == "222222222222"


def test_keys_are_renewed_before_they_end(monkeypatch):
    monkeypatch.setenv("COSTLENS_CUSTOMER_ACCOUNT", "222222222222")
    monkeypatch.setenv("COSTLENS_READ_ROLE", "CostLensReadOnly")
    maker, sts = Maker(), Sts()
    customer.client("ce", session=maker, sts=sts)
    key = ("222222222222", "CostLensReadOnly")
    customer._HELD[key] = customer._HELD[key][0], datetime.now(timezone.utc) + timedelta(minutes=2)
    customer.client("ce", session=maker, sts=sts)
    assert len(sts.calls) == 2


def test_a_customer_without_a_role_is_refused_not_read_from_our_account(monkeypatch):
    monkeypatch.setenv("COSTLENS_CUSTOMER_ACCOUNT", "222222222222")
    maker = Maker()
    with pytest.raises(PermissionError):
        customer.client("ce", session=maker, sts=Sts())
    assert not maker.made


@pytest.mark.parametrize("name,value", [("COSTLENS_CUSTOMER_ACCOUNT", "12345"), ("COSTLENS_EXTERNAL_ID", "has space")])
def test_bad_settings_are_refused(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        customer.account(), customer.external_id()


def test_buying_is_off_for_a_customer(monkeypatch):
    monkeypatch.setenv("COSTLENS_CUSTOMER_ACCOUNT", "222222222222")
    with pytest.raises(ValueError, match="turned off"):
        purchases.client()
