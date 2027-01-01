"""Verified identity and server-owned authorization; never inferred by a model."""
import json
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, asdict
from functools import lru_cache
from urllib.request import urlopen

CURRENT = ContextVar("costlens_access", default=None)
# "admin" manages budgets, policies, keys and people. "owner" is the administrator alone: buying, and who else is an administrator.
ROLES = {"viewer": {"read"}, "operator": {"read", "write"}, "approver": {"read", "write", "approve", "admin"},
         "administrator": {"read", "write", "approve", "admin", "owner"}}


@dataclass(frozen=True)
class AccessContext:
    user_id: str
    workspace_id: str = "local"
    role: str = "viewer"
    accounts: tuple[str, ...] = ()
    teams: tuple[str, ...] = ()
    unrestricted: bool = False

    def __post_init__(self):
        if (not isinstance(self.user_id, str) or not 1 <= len(self.user_id) <= 128
                or not isinstance(self.workspace_id, str) or not 1 <= len(self.workspace_id) <= 128
                or self.role not in ROLES or type(self.unrestricted) is not bool
                or not isinstance(self.accounts, tuple) or len(self.accounts) > 1000
                or any(not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in self.accounts)
                or not isinstance(self.teams, tuple) or len(self.teams) > 1000
                or any(not isinstance(t, str) or not 1 <= len(t) <= 128 for t in self.teams)):
            raise PermissionError("Invalid trusted access configuration.")

    def require(self, capability):
        if capability not in ROLES.get(self.role, set()):
            raise PermissionError("Your role does not allow this operation.")

    def permits(self, account="", team=""):
        return (self.unrestricted or account in self.accounts) and (not self.teams or team in self.teams)

    def check(self, row, capability="read"):
        self.require(capability)
        if row is None or not self.permits(row.get("account_id", ""), row.get("team", "")):
            raise PermissionError("This record is outside your authorized scope.")

    def to_dict(self):
        return asdict(self)


@lru_cache(maxsize=16)
def public_key(region, kid, hour):
    if not re.fullmatch(r"[a-z]{2}(?:-gov)?-[a-z]+-\d", region) or not re.fullmatch(r"[a-zA-Z0-9-]{1,128}", kid):
        raise PermissionError("Invalid authentication key.")
    with urlopen(f"https://public-keys.auth.elb.{region}.amazonaws.com/{kid}", timeout=4) as response:
        result = response.read(8193)
        if len(result) > 8192:
            raise PermissionError("Invalid authentication key.")
        return result


def verified_user(headers, key_loader=public_key, now=None):
    import jwt
    token = headers.get("x-amzn-oidc-data", "")
    if not token or len(token) > 32768:
        raise PermissionError("Sign in with the configured identity provider.")
    try:
        header = jwt.get_unverified_header(token)
        signer = os.environ["COSTLENS_ALB_ARN"]
        issuer = os.environ["COSTLENS_OIDC_ISSUER"]
        client = os.environ["COSTLENS_OIDC_CLIENT"]
        instant = time.time() if now is None else now
        if header.get("alg") != "ES256" or header.get("signer") != signer or header.get("iss") != issuer or header.get("client") != client:
            raise ValueError("Unexpected identity provider")
        if type(header.get("exp")) not in (int, float) or not instant < header["exp"] < float("inf"):
            raise ValueError("Expired identity")
        key = key_loader(signer.split(":")[3], header["kid"], int(instant // 3600))
        claims = jwt.decode(token, key, algorithms=["ES256"], options={"verify_aud": False})
        subject = claims["sub"]
        if not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9_.@+:-]{1,128}", subject):
            raise ValueError("Invalid subject")
        return subject
    except (ValueError, KeyError, jwt.PyJWTError, OSError) as exc:
        raise PermissionError("Authentication failed. Sign in again.") from exc


def resolve(headers):
    from .. import login
    from ..hosting import behind_auth_proxy
    policy = json.loads(os.environ.get("COSTLENS_ACCESS_POLICY", "{}"))
    if login.enabled():  # an explicit policy entry wins; otherwise the user's Cognito group is the role, for all accounts
        claims = login.claims(headers)
        if claims is None:
            raise PermissionError("Your session ended. Sign in again.")
        subject, groups = claims["sub"], claims.get("cognito:groups") or []
        role = next((r for r in reversed(ROLES) if r in groups), None)
        entry = policy.get(subject) or (role and {"role": role, "all_accounts": True})
    elif not behind_auth_proxy():
        return AccessContext("local", role="administrator", unrestricted=True)
    else:
        subject = verified_user(headers)
        entry = policy.get(subject)
    return _context(subject, entry)


def for_person(subject: str, role: str | None):
    """The access of a person known by their sign-in id and role, when no browser session is at hand (a question asked in chat).
    The same rule as a signed-in request: an explicit policy entry wins, otherwise the role covers all accounts."""
    policy = json.loads(os.environ.get("COSTLENS_ACCESS_POLICY", "{}"))
    return _context(subject, policy.get(subject) or (role in ROLES and {"role": role, "all_accounts": True}))


def _context(subject, entry):
    if not isinstance(entry, dict) or entry.get("role") not in ROLES:
        raise PermissionError("No CostLens access has been assigned to this user.")
    accounts = entry.get("accounts", [])
    if not isinstance(accounts, list) or any(not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in accounts):
        raise PermissionError("Invalid account access configuration.")
    if not isinstance(entry.get("teams", []), list) or type(entry.get("all_accounts", False)) is not bool:
        raise PermissionError("Invalid access scope configuration.")
    return AccessContext(subject, os.environ.get("COSTLENS_WORKSPACE_ID", "customer"), entry["role"],
                         tuple(accounts), tuple(entry.get("teams", [])), entry.get("all_accounts") is True)
