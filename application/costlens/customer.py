"""The customer's AWS account, when CostLens runs in one account and reads another.

Without COSTLENS_CUSTOMER_ACCOUNT every call below uses CostLens's own account, as before.
With it, billing services (Cost Explorer, Budgets, Savings Plans) and live resources are read through
the read-only role in the customer's account, named by COSTLENS_READ_ROLE and opened with COSTLENS_EXTERNAL_ID.
The data lake's catalog, query results and the application's own state stay in CostLens's account.
"""
from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timedelta, timezone

_HELD: dict = {}
_LOCK = threading.Lock()


def account() -> str:
    """The customer's account number, or "" when CostLens reads its own account."""
    value = os.environ.get("COSTLENS_CUSTOMER_ACCOUNT", "").strip()
    if value and not re.fullmatch(r"\d{12}", value):
        raise ValueError("COSTLENS_CUSTOMER_ACCOUNT must be a 12-digit account number")
    return value


def billed(own: str) -> str:
    """The account whose bill and resources are shown: the customer's when set, else CostLens's own."""
    return account() or own


def external_id() -> dict:
    """The extra argument for AssumeRole when the operator set an external ID."""
    value = os.environ.get("COSTLENS_EXTERNAL_ID", "").strip()
    if value and not re.fullmatch(r"[\w+=,.@:/-]{2,1224}", value):
        raise ValueError("COSTLENS_EXTERNAL_ID has characters AWS does not accept")
    return {"ExternalId": value} if value else {}


def _keys(sts=None) -> dict:
    """Short-lived keys for the customer's read-only role, renewed five minutes before they end."""
    target, role = account(), os.environ.get("COSTLENS_READ_ROLE", "").strip()
    if not re.fullmatch(r"[\w+=,.@-]{1,64}", role):
        raise PermissionError("COSTLENS_READ_ROLE is not set, so the customer's account cannot be read.")
    with _LOCK:
        keys, until = _HELD.get((target, role), (None, None))
        if keys is None or until < datetime.now(timezone.utc) + timedelta(minutes=5):
            if sts is None:
                import boto3
                from botocore.config import Config
                sts = boto3.client("sts", config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3}))
            raw = sts.assume_role(RoleArn=f"arn:aws:iam::{target}:role/{role}", RoleSessionName="costlens-customer",
                                  DurationSeconds=3600, **external_id())["Credentials"]
            keys = dict(aws_access_key_id=raw["AccessKeyId"], aws_secret_access_key=raw["SecretAccessKey"], aws_session_token=raw["SessionToken"])
            _HELD[(target, role)] = keys, raw["Expiration"]
        return keys


def client(service: str, region_name: str | None = None, config=None, session=None, sts=None):
    """An AWS client for the account whose bill is shown. Build one per use: the keys behind it last an hour."""
    import boto3
    maker = (session or boto3).client
    extra = {k: v for k, v in (("region_name", region_name), ("config", config)) if v is not None}
    if not account():
        return maker(service, **extra)
    return maker(service, **extra, **_keys(sts))


class Fresh:
    """Stands in for a client that is kept for a long time: every call goes to a client with keys that still work."""

    def __init__(self, service: str, region_name: str | None = None, config=None, session=None):
        self._make = lambda: client(service, region_name, config, session)
        self._plain = None if account() else self._make()

    def __getattr__(self, name):
        return getattr(self._plain or self._make(), name)
