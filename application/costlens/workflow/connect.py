"""Connect a customer's AWS account: the payer account ID in, a pre-filled Launch stack link out, then a check.

The customer runs the stack in their own account; nothing here changes it. CostLens makes the names and the ExternalId,
and the check only opens the read-only roles that stack made (the payer's, and in an organization each child's) with
this connection's ExternalId, and lists the organization's accounts through the payer's role.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

ACCOUNT = re.compile(r"\d{12}")
REGION = re.compile(r"[a-z]{2}(?:-gov)?-[a-z]+-\d")
MOST_ACCOUNTS = 300  # opened one by one; a bigger organization is checked in part and says so
RECHECK_DAYS = 7  # the hourly check stops trying a connection nobody finished


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def settings() -> dict:
    """What this CostLens copy needs to hand out a stack: its own account, its roles' name start, and the template's address."""
    found = {"costlens_account": os.environ.get("COSTLENS_ACCOUNT", "").strip(),
             "role_prefix": os.environ.get("COSTLENS_ROLE_PREFIX", "").strip(),
             "template_url": os.environ.get("COSTLENS_CUSTOMER_TEMPLATE_URL", "").strip()}
    ready = bool(ACCOUNT.fullmatch(found["costlens_account"]) and re.fullmatch(r"[a-z][a-z0-9-]{2,24}", found["role_prefix"])
                 and re.fullmatch(r"https://[a-z0-9.-]+\.amazonaws\.com/[\w./-]+\.yaml", found["template_url"]))
    return {**found, "ready": ready}


def admin(context) -> None:
    context.require("admin")
    if not context.unrestricted or context.teams:
        raise PermissionError("Connecting AWS accounts needs an administrator who sees every account.")


def stack_name(row) -> str:
    return f"costlens-{row['prefix']}"


def parameters(row, found) -> dict:
    return {"CostLensAccountId": found["costlens_account"], "CostLensRolePrefix": found["role_prefix"], "ExternalId": row["external_id"],
            "Prefix": row["prefix"], "ChildAccounts": "Yes" if row["organization"] else "No"}


def launch_url(row, found) -> str:
    """The CloudFormation console in the customer's account, opened on this stack with every value filled in."""
    query = {"templateURL": found["template_url"], "stackName": stack_name(row), **{f"param_{k}": v for k, v in parameters(row, found).items()}}
    return f"https://{row['region']}.console.aws.amazon.com/cloudformation/home?region={row['region']}#/stacks/quickcreate?" + urlencode(query)


_TEMPLATE: dict = {}


def template_text(url: str) -> str:
    """The customer template as this copy publishes it. Kept for ten minutes; a release replaces the file."""
    held = _TEMPLATE.get(url)
    if held and held[1] > datetime.now(timezone.utc):
        return held[0]
    import urllib.request
    with urllib.request.urlopen(url, timeout=10) as answer:  # noqa: S310 - the address is this copy's own setting, https only
        text = answer.read(400_000).decode("utf-8")
    if not text.startswith("AWSTemplateFormatVersion"):
        raise ValueError("The customer template could not be read from this copy's template address.")
    _TEMPLATE[url] = text, datetime.now(timezone.utc) + timedelta(minutes=10)
    return text


def filled(text: str, values: dict) -> str:
    """The template with this connection's values as the defaults, so the customer only uploads it and clicks through."""
    lines = text.split("\n")
    for key, value in values.items():
        found = [i for i, line in enumerate(lines) if line.startswith(f"  {key}: {{Type: String,")]
        if len(found) != 1:
            raise ValueError(f"The customer template has no parameter {key}.")
        line = lines[found[0]]
        if re.search(r"Default: (\"[^\"]*\"|[^,]+),", line):
            line = re.sub(r"Default: (\"[^\"]*\"|[^,]+),", f'Default: "{value}",', line, count=1)
        else:
            line = line.replace("{Type: String,", f'{{Type: String, Default: "{value}",', 1)
        lines[found[0]] = line
    return "\n".join(lines)


def download(conn, context, data: dict) -> dict:
    """The stack file for one connection, every value filled in, for the customer to upload in their own console."""
    admin(context)
    found = settings()
    if not found["ready"]:
        raise ValueError("This CostLens copy cannot hand out the stack yet: its account, role names or template address are not set.")
    row = conn.execute("SELECT * FROM aws_connections WHERE id = ?", (str(data.get("id") or ""),)).fetchone()
    if row is None:
        raise ValueError("That connection is not known here.")
    return {"filename": f"{stack_name(row)}.yaml", "stack_name": stack_name(row), "body": filled(template_text(found["template_url"]), parameters(row, found))}


def use(conn, context, data: dict, put=None) -> dict:
    """Makes a connected account the one this CostLens copy reads: its bill, recommendations and resources, in every account it opened."""
    admin(context)
    from .. import customer
    row = conn.execute("SELECT * FROM aws_connections WHERE id = ?", (str(data.get("id") or ""),)).fetchone()
    if row is None:
        raise ValueError("That connection is not known here.")
    if row["status"] not in ("connected", "partial"):
        raise ValueError("Check the connection first: CostLens has to open the payer account's role before it can use it.")
    uri = os.environ.get("COSTLENS_CONNECTION_URI", "").strip()
    if not uri.startswith("s3://"):
        raise ValueError("This CostLens copy has no place to keep the chosen account. Its operator has to set it.")
    result = json.loads(row["result"] or "{}")
    chosen = {"account_id": row["account_id"], "prefix": row["prefix"], "external_id": row["external_id"], "region": row["region"],
              "organization": bool(row["organization"]), "accounts": [a["id"] for a in result.get("accounts", []) if a.get("open")] or [row["account_id"]],
              "chosen_at": now(), "chosen_by": context.user_id}
    if put is None:
        import boto3
        put = boto3.client("s3").put_object
    bucket, _, key = uri[5:].partition("/")
    put(Bucket=bucket, Key=key, Body=json.dumps(chosen).encode(), ContentType="application/json", ServerSideEncryption="AES256")
    customer.forget_active()
    return {**view(row), "in_use": True}


def in_use_prefix() -> str:
    from .. import customer
    chosen = customer.active()
    return chosen["prefix"] if chosen else ""


def view(row, found=None, using=None) -> dict:
    found = found or settings()
    item = {k: row[k] for k in ("id", "account_id", "region", "prefix", "status", "created_at", "created_by", "checked_at")}
    item["in_use"] = (using if using is not None else in_use_prefix()) == row["prefix"]
    item.update(organization=bool(row["organization"]), result=json.loads(row["result"]) if row["result"] else None,
                stack_name=stack_name(row), parameters=parameters(row, found), template_url=found["template_url"],
                launch_url=launch_url(row, found) if found["ready"] else None)
    return item


def start(conn, context, data: dict) -> dict:
    """A connection waiting for its stack. Asking again for the same account and choice gives the same values, so a link sent earlier still works."""
    admin(context)
    found = settings()
    if not found["ready"]:
        raise ValueError("This CostLens copy cannot hand out the stack yet: its account, role names or template address are not set.")
    account = str(data.get("account_id") or "").strip().replace("-", "").replace(" ", "")
    region = str(data.get("region") or "us-east-1").strip()
    organization = data.get("organization", True)
    if not ACCOUNT.fullmatch(account):
        raise ValueError("Enter the 12-digit AWS account ID of the payer (management) account.")
    if not REGION.fullmatch(region):
        raise ValueError("Choose a Region such as us-east-1 or ap-south-1.")
    if not isinstance(organization, bool):
        raise ValueError("Say whether this is an organization's payer account.")
    row = conn.execute("SELECT * FROM aws_connections WHERE account_id = ? AND region = ? AND organization = ? AND status != 'connected' "
                       "ORDER BY created_at DESC LIMIT 1", (account, region, int(organization))).fetchone()
    if row is None:
        for _ in range(5):  # the prefix names the customer's buckets, which must be new everywhere
            prefix = "cl-" + secrets.token_hex(3)
            if not conn.execute("SELECT 1 FROM aws_connections WHERE prefix = ?", (prefix,)).fetchone():
                break
        key = secrets.token_hex(8)
        conn.execute("INSERT INTO aws_connections (id, account_id, region, organization, prefix, external_id, created_by, created_at, status) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting')",
                     (key, account, region, int(organization), prefix, "cl-" + secrets.token_hex(12), context.user_id, now()))
        conn.commit()
        row = conn.execute("SELECT * FROM aws_connections WHERE id = ?", (key,)).fetchone()
    return view(row, found)


def _open(sts, account: str, prefix: str, external_id: str):
    raw = sts.assume_role(RoleArn=f"arn:aws:iam::{account}:role/{prefix}-reader", RoleSessionName="costlens-connect",
                          ExternalId=external_id, DurationSeconds=900)["Credentials"]
    return dict(aws_access_key_id=raw["AccessKeyId"], aws_secret_access_key=raw["SecretAccessKey"], aws_session_token=raw["SessionToken"])


def check(conn, row, sts=None, organizations=None) -> dict:
    """Opens the payer's role; in an organization, lists the accounts and opens each child's role. Saves and returns what it found."""
    if sts is None:
        import boto3
        from botocore.config import Config
        sts = boto3.client("sts", config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 2}))
    try:
        keys = _open(sts, row["account_id"], row["prefix"], row["external_id"])
    except Exception as exc:  # noqa: BLE001 - not there yet is the usual answer
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
        result = {"payer": False, "message": "CostLens cannot open the role in the payer account yet. Run the stack there, wait for "
                  "CREATE_COMPLETE, then check again." if code in ("AccessDenied", "AccessDeniedException") else f"The check did not finish ({code}). Try again in a minute."}
        return _save(conn, row, "waiting", result)
    accounts = [{"id": row["account_id"], "name": "", "open": True, "payer": True}]
    note = ""
    if row["organization"]:
        if organizations is None:
            import boto3
            organizations = boto3.client("organizations", **keys)
        try:
            listed = [a for page in organizations.get_paginator("list_accounts").paginate() for a in page["Accounts"] if a.get("Status") == "ACTIVE"]
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
            return _save(conn, row, "partial", {"payer": True, "accounts": accounts, "opened": 1, "total": 1,
                                                 "message": f"The payer's role opens, but the organization's accounts could not be listed ({code}). Is this the management account?"})
        names = {a["Id"]: a.get("Name", "") for a in listed}
        accounts[0]["name"] = names.get(row["account_id"], "")
        children = sorted(a for a in names if a != row["account_id"])
        if len(children) > MOST_ACCOUNTS:
            note = f" Only the first {MOST_ACCOUNTS} of {len(children)} child accounts were checked."
            children = children[:MOST_ACCOUNTS]

        def opens(account):
            try:
                _open(sts, account, row["prefix"], row["external_id"])
                return True
            except Exception:  # noqa: BLE001
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            for account, ok in zip(children, pool.map(opens, children)):
                accounts.append({"id": account, "name": names[account], "open": ok, "payer": False})
    opened = sum(a["open"] for a in accounts)
    every = opened == len(accounts)
    message = ("CostLens can read every account." if every else
               f"CostLens can read {opened} of {len(accounts)} accounts. The stack places the role in child accounts a few minutes after it finishes; check again shortly.") + note
    return _save(conn, row, "connected" if every else "partial", {"payer": True, "accounts": accounts, "opened": opened, "total": len(accounts), "message": message})


def _save(conn, row, status: str, result: dict) -> dict:
    conn.execute("UPDATE aws_connections SET status = ?, checked_at = ?, result = ? WHERE id = ?", (status, now(), json.dumps(result), row["id"]))
    conn.commit()
    return view(conn.execute("SELECT * FROM aws_connections WHERE id = ?", (row["id"],)).fetchone())


def due(conn) -> list:
    """Connections the hourly check still tries: not connected, and made in the last week."""
    since = (datetime.now(timezone.utc) - timedelta(days=RECHECK_DAYS)).isoformat(timespec="seconds")
    return conn.execute("SELECT * FROM aws_connections WHERE status != 'connected' AND created_at >= ? ORDER BY created_at", (since,)).fetchall()


def dispatch(conn, context, method: str, parts: list, data: dict) -> dict:
    admin(context)
    if method == "GET" and not parts:
        found = settings()
        rows = conn.execute("SELECT * FROM aws_connections ORDER BY created_at DESC LIMIT 50").fetchall()
        using = in_use_prefix()
        return {"ready": found["ready"], "costlens_account": found["costlens_account"], "can_use": os.environ.get("COSTLENS_CONNECTION_URI", "").startswith("s3://"),
                "connections": [view(r, found, using) for r in rows]}
    if method == "POST" and parts == ["start"]:
        return start(conn, context, data)
    if method == "POST" and parts == ["use"]:
        return use(conn, context, data)
    if method == "POST" and parts == ["download"]:
        return download(conn, context, data)
    if method == "POST" and parts == ["check"]:
        row = conn.execute("SELECT * FROM aws_connections WHERE id = ?", (str(data.get("id") or ""),)).fetchone()
        if row is None:
            raise ValueError("That connection is not known here.")
        return check(conn, row)
    if method == "POST" and parts == ["forget"]:
        row = conn.execute("SELECT * FROM aws_connections WHERE id = ?", (str(data.get("id") or ""),)).fetchone()
        if row is None:
            raise ValueError("That connection is not known here.")
        if row["status"] == "connected":
            raise ValueError("A connected account stays. Delete the stack in the customer's account to end the access.")
        conn.execute("DELETE FROM aws_connections WHERE id = ?", (row["id"],))
        conn.commit()
        return {"forgotten": row["id"]}
    raise ValueError("Unknown request.")
