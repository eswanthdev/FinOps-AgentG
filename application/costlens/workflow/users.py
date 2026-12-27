"""People who may sign in, and the role each one has. The sign-in service (Cognito) holds them; nothing is kept here.

CostLens never sees or sets a password: a new person gets a temporary one by email from the sign-in service and
chooses their own at first sign-in. Only an administrator may give or take away the administrator role, or change
an administrator. Nobody changes their own access, and the last administrator cannot be removed.
"""
from __future__ import annotations

import os
import re

from .access import ROLES

EMAIL = re.compile(r"[a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
NAME = re.compile(r"[A-Za-z0-9_.@+:-]{1,128}")
MOST = 500
WAITING = "FORCE_CHANGE_PASSWORD"


def available() -> bool:
    return os.environ.get("COSTLENS_LOGIN", "").strip().lower() == "cognito"


def pool() -> str:
    return os.environ["COSTLENS_OIDC_ISSUER"].rsplit("/", 1)[1]


def client():
    import boto3
    from botocore.config import Config
    return boto3.client("cognito-idp", region_name=pool().split("_")[0], config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3}))


def _pages(call, key, **asked):
    found, token = [], None
    while len(found) < MOST:
        page = call(**asked, **({("NextToken" if "GroupName" in asked else "PaginationToken"): token} if token else {}))
        found += page.get(key, [])
        token = page.get("NextToken") or page.get("PaginationToken")
        if not token:
            break
    return found[:MOST]


def listing(idp, pool_id: str) -> list[dict]:
    """Everyone in the sign-in service with the highest role they hold. Four group reads, not one per person."""
    role = {}
    for name in ROLES:  # later roles are higher and win
        for member in _pages(idp.list_users_in_group, "Users", UserPoolId=pool_id, GroupName=name):
            role[member["Username"]] = name
    people = []
    for u in _pages(idp.list_users, "Users", UserPoolId=pool_id):
        attrs = {a["Name"]: a["Value"] for a in u.get("Attributes", [])}
        people.append({"id": u["Username"], "sub": attrs.get("sub", ""), "email": attrs.get("email", "")[:254], "role": role.get(u["Username"], ""),
                       "enabled": bool(u.get("Enabled")), "waiting": u.get("UserStatus") == WAITING,
                       "created": u["UserCreateDate"].isoformat(timespec="seconds") if u.get("UserCreateDate") else ""})
    return sorted(people, key=lambda p: p["email"])


def _may(context, *roles):
    context.require("admin")
    if "administrator" in roles and "owner" not in ROLES[context.role]:
        raise PermissionError("Only an administrator can give, change or remove the administrator role.")


def _person(idp, pool_id, context, user_id):
    if not isinstance(user_id, str) or not NAME.fullmatch(user_id):
        raise ValueError("Choose a person from the list.")
    person = next((p for p in listing(idp, pool_id) if p["id"] == user_id), None)
    if person is None:
        raise ValueError("This person is no longer in the list. Refresh and try again.")
    if context.user_id in (person["id"], person["sub"]):
        raise PermissionError("You cannot change your own access. Ask another administrator.")
    return person


def _keeps_an_administrator(idp, pool_id, leaving):
    if not any(p["role"] == "administrator" and p["enabled"] and p["id"] != leaving for p in listing(idp, pool_id)):
        raise ValueError("This is the last administrator. Make someone else an administrator first.")


def invite(idp, pool_id: str, context, email, role) -> dict:
    """Adds a person. The sign-in service emails them a temporary password; CostLens never holds it."""
    if role not in ROLES:
        raise ValueError("Choose viewer, operator, approver or administrator.")
    _may(context, role)
    email = email.strip().lower() if isinstance(email, str) else ""
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise ValueError("Enter one email address, for example name@company.com.")
    try:
        made = idp.admin_create_user(UserPoolId=pool_id, Username=email, DesiredDeliveryMediums=["EMAIL"],
                                     UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}])["User"]
    except idp.exceptions.UsernameExistsException:
        raise ValueError("This email already has access. Change the role in the list instead.") from None
    idp.admin_add_user_to_group(UserPoolId=pool_id, Username=made["Username"], GroupName=role)
    return {"id": made["Username"], "email": email, "role": role}


def change(idp, pool_id: str, context, user_id, role) -> dict:
    if role not in ROLES:
        raise ValueError("Choose viewer, operator, approver or administrator.")
    person = _person(idp, pool_id, context, user_id)
    _may(context, role, person["role"])
    if person["role"] == "administrator" and role != "administrator":
        _keeps_an_administrator(idp, pool_id, person["id"])
    idp.admin_add_user_to_group(UserPoolId=pool_id, Username=person["id"], GroupName=role)  # add first: a failure never leaves a person with no role
    for old in ROLES:
        if old != role:
            idp.admin_remove_user_from_group(UserPoolId=pool_id, Username=person["id"], GroupName=old)
    return {"id": person["id"], "email": person["email"], "role": role, "was": person["role"]}


def switch(idp, pool_id: str, context, user_id, enabled) -> dict:
    """Stops or restores a person's sign-in. A stopped person keeps their role and history."""
    if type(enabled) is not bool:
        raise ValueError("Choose whether this person may sign in.")
    person = _person(idp, pool_id, context, user_id)
    _may(context, person["role"])
    if not enabled:
        if person["role"] == "administrator":
            _keeps_an_administrator(idp, pool_id, person["id"])
        idp.admin_disable_user(UserPoolId=pool_id, Username=person["id"])
        idp.admin_user_global_sign_out(UserPoolId=pool_id, Username=person["id"])
    else:
        idp.admin_enable_user(UserPoolId=pool_id, Username=person["id"])
    return {"id": person["id"], "email": person["email"], "enabled": enabled}


def may_change(idp, pool_id: str, context, user_id) -> dict:
    """The person, if this signed-in person may change their access: not themselves, and an administrator only by an administrator."""
    person = _person(idp, pool_id, context, user_id)
    _may(context, person["role"])
    return person


def resend(idp, pool_id: str, context, user_id) -> dict:
    person = _person(idp, pool_id, context, user_id)
    _may(context, person["role"])
    if not person["waiting"]:
        raise ValueError("This person has already signed in. They can use Forgot password on the sign-in page.")
    idp.admin_create_user(UserPoolId=pool_id, Username=person["email"], MessageAction="RESEND", DesiredDeliveryMediums=["EMAIL"])
    return {"id": person["id"], "email": person["email"]}
