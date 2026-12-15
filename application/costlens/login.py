"""Cognito sign-in done by the application itself, for hosting without a load balancer (API Gateway and Lambda).

The browser goes to Cognito's sign-in page and returns with a one-time code (authorization code flow with PKCE). The server
exchanges it, checks the ID token and keeps it in an HttpOnly cookie. Every request checks the token's signature, issuer,
audience and expiry again; no session is stored on the server. Enabled by COSTLENS_LOGIN=cognito.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

log = logging.getLogger("costlens.login")
SESSION, PENDING = "__Host-costlens", "__Host-costlens-login"
_KEYS = {"at": 0.0, "keys": {}}
_SECRET = {}
_SUBJECT = re.compile(r"[A-Za-z0-9_.@+:-]{1,128}")


def enabled() -> bool:
    return os.environ.get("COSTLENS_LOGIN", "").strip().lower() == "cognito"


def _issuer():
    return os.environ["COSTLENS_OIDC_ISSUER"]


def _home():
    return "https://" + os.environ["COSTLENS_ALLOWED_HOSTS"].split(",")[0].strip()


def _cookie(headers, name):
    try:
        jar = SimpleCookie(headers.get("Cookie", ""))
    except CookieError:
        return ""
    return jar[name].value if name in jar else ""


def _set(name, value, seconds):
    return f"{name}={value}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={seconds}"


def _key(kid, fetch=None):
    """Cognito's public signing key. An unknown key ID reloads the list at most once a minute."""
    if kid not in _KEYS["keys"] or time.time() - _KEYS["at"] > 86400:
        if time.time() - _KEYS["at"] > 60:
            import jwt
            if fetch:
                data = fetch()
            else:
                with urlopen(_issuer() + "/.well-known/jwks.json", timeout=4) as response:
                    data = json.loads(response.read(65536))
            _KEYS.update(at=time.time(), keys={k["kid"]: jwt.PyJWK(k).key for k in data["keys"]})
    return _KEYS["keys"][kid]


def check(token, nonce=None):
    """Claims of a valid ID token for this application, else PermissionError."""
    import jwt
    try:
        if not token or len(token) > 8192:
            raise ValueError("no token")
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise ValueError("unexpected algorithm")
        claims = jwt.decode(token, _key(header["kid"]), algorithms=["RS256"], audience=os.environ["COSTLENS_OIDC_CLIENT"], issuer=_issuer(),
                            options={"require": ["exp", "iat", "aud", "iss", "sub"]})
        if claims.get("token_use") != "id" or not _SUBJECT.fullmatch(str(claims["sub"])):
            raise ValueError("unexpected token")
        if nonce is not None and not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise ValueError("unexpected nonce")
        return claims
    except (ValueError, KeyError, jwt.PyJWTError, OSError) as exc:
        raise PermissionError("Sign in again.") from exc


def claims(headers):
    """The signed-in user's claims, or None."""
    try:
        return check(_cookie(headers, SESSION))
    except PermissionError:
        return None


def _secret():
    if "value" not in _SECRET:
        import boto3
        pool = _issuer().rsplit("/", 1)[1]
        client = boto3.client("cognito-idp", region_name=pool.split("_")[0])
        _SECRET["value"] = client.describe_user_pool_client(UserPoolId=pool, ClientId=os.environ["COSTLENS_OIDC_CLIENT"])["UserPoolClient"]["ClientSecret"]
    return _SECRET["value"]


def _exchange(code, verifier):
    client = os.environ["COSTLENS_OIDC_CLIENT"]
    body = urlencode({"grant_type": "authorization_code", "client_id": client, "code": code, "redirect_uri": _home() + "/oauth2/idpresponse", "code_verifier": verifier}).encode()
    basic = base64.b64encode(f"{client}:{_secret()}".encode()).decode()
    request = Request(os.environ["COSTLENS_LOGIN_URL"] + "/oauth2/token", data=body, method="POST",
                      headers={"Content-Type": "application/x-www-form-urlencoded", "Authorization": "Basic " + basic})
    with urlopen(request, timeout=8) as response:
        return json.loads(response.read(65536))["id_token"]


def begin(target="/"):
    """(address of the sign-in page, cookie) for a new sign-in."""
    if not re.fullmatch(r"/(?![/\\])[A-Za-z0-9_./?=&%-]{0,200}", target or ""):
        target = "/"
    pending = {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": secrets.token_urlsafe(48), "next": target}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(pending["verifier"].encode()).digest()).rstrip(b"=").decode()
    address = os.environ["COSTLENS_LOGIN_URL"] + "/oauth2/authorize?" + urlencode({
        "response_type": "code", "client_id": os.environ["COSTLENS_OIDC_CLIENT"], "redirect_uri": _home() + "/oauth2/idpresponse", "scope": "openid email",
        "state": pending["state"], "nonce": pending["nonce"], "code_challenge": challenge, "code_challenge_method": "S256"})
    return address, _set(PENDING, base64.urlsafe_b64encode(json.dumps(pending).encode()).rstrip(b"=").decode(), 900)


def finish(headers, query, exchange=None):
    """(address, cookie) after Cognito sends the browser back. Any problem starts again at the sign-in page."""
    try:
        raw = _cookie(headers, PENDING)
        pending = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        if not query.get("code") or not hmac.compare_digest(pending["state"], query.get("state", [""])[0]):
            raise ValueError("unexpected sign-in response")
        token = (exchange or _exchange)(query["code"][0], pending["verifier"])
        found = check(token, pending["nonce"])
    except (ValueError, KeyError, TypeError, OSError, PermissionError) as exc:
        reason = exc.read(300).decode("utf-8", "replace") if hasattr(exc, "read") else str(exc)  # Cognito's error name, never a code or token
        log.warning("sign-in did not finish: %s: %s", type(exc).__name__, reason)
        raise PermissionError("Sign-in did not finish.") from exc
    return pending["next"], _set(SESSION, token, max(60, int(found["exp"] - time.time())))


def end():
    """(address, cookie) that end the session here and at Cognito."""
    return (os.environ["COSTLENS_LOGIN_URL"] + "/logout?" + urlencode({"client_id": os.environ["COSTLENS_OIDC_CLIENT"], "logout_uri": _home() + "/oauth2/signed-out"}),
            _set(SESSION, "", 0))


def route(path, headers):
    """(status, address, cookie, text) for a sign-in address, else None."""
    parts = urlparse(path)
    if parts.path == "/oauth2/login":
        return (302, *begin(parse_qs(parts.query).get("next", ["/"])[0]), None)
    if parts.path == "/oauth2/idpresponse":
        try:
            return (302, *finish(headers, parse_qs(parts.query)), None)
        except PermissionError:
            return 403, None, None, "Sign-in did not finish. Open the CostLens address again to start over."
    if parts.path == "/oauth2/logout":
        return (302, *end(), None)
    if parts.path == "/oauth2/signed-out":
        return 200, None, None, "You are signed out of CostLens. Open the CostLens address to sign in again."
    return None
