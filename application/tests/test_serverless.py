"""The pieces that let CostLens run on API Gateway and Lambda: shared database, own sign-in, lake scope and scheduled jobs."""
import gzip
import hashlib
import http.client
import io
import json
import re
import threading
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from costlens import hosting, jobs, lake, login, shared_store
from costlens.server import WEB_DIR, serve
from costlens.store import transaction
from costlens.workflow import access
from costlens.workflow.storage import Conflict


class Refused(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class S3:
    """One bucket with S3's conditional request rules."""
    def __init__(self):
        self.objects, self.puts, self.fail = {}, 0, None

    def get_object(self, Bucket, Key, IfNoneMatch=None, **_):
        if Key not in self.objects:
            raise Refused("NoSuchKey")
        etag = hashlib.md5(self.objects[Key]).hexdigest()
        if IfNoneMatch == etag:
            raise Refused("304")
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": etag}

    def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None, **_):
        if self.fail:
            raise self.fail
        current = hashlib.md5(self.objects[Key]).hexdigest() if Key in self.objects else None
        if (IfNoneMatch == "*" and current) or (IfMatch and IfMatch != current):
            raise Refused("PreconditionFailed")
        self.objects[Key], self.puts = bytes(Body), self.puts + 1
        return {"ETag": hashlib.md5(self.objects[Key]).hexdigest()}


@pytest.fixture()
def hosts(tmp_path):
    s3 = S3()
    states = [shared_store.SharedState("s3://state-bucket/app/costlens.sqlite", s3) for _ in range(2)]
    return s3, lambda i: shared_store.connect(tmp_path / f"host{i}.sqlite", states[i])


def pin(conn, title):
    return conn.execute("INSERT INTO pins(title, query_json, created_at) VALUES (?,?,?)", (title, "{}", "now"))


def titles(conn):
    return [r["title"] for r in conn.execute("SELECT title FROM pins ORDER BY id")]


def test_a_change_on_one_host_is_visible_on_the_other(hosts):
    s3, host = hosts
    one = host(0)
    pin(one, "a")
    one.flush()
    one.close()
    assert titles(host(1)) == ["a"] and s3.puts == 1


def test_reading_never_writes_to_s3(hosts):
    s3, host = hosts
    titles(host(0))
    host(0).close()
    assert s3.puts == 0


def test_two_hosts_saving_at_once_keep_both_changes(hosts):
    _, host = hosts
    one, two = host(0), host(1)
    first, second = pin(one, "a").lastrowid, pin(two, "b").lastrowid
    one.flush()
    two.flush()
    assert sorted(titles(host(0))) == ["a", "b"] == sorted(titles(two))
    saved = {r["title"]: r["id"] for r in host(0).execute("SELECT id, title FROM pins")}
    assert saved == {"a": first, "b": second}  # the IDs already sent to the browsers


def test_a_transaction_that_lost_the_race_saves_nothing(hosts):
    _, host = hosts
    one, two = host(0), host(1)
    with pytest.raises(Conflict):
        with transaction(one):
            pin(one, "checked against old data")
            pin(two, "first")
            two.flush()
    assert titles(one) == ["first"] == titles(host(1))


def test_a_rolled_back_transaction_is_not_published(hosts):
    s3, host = hosts
    one = host(0)
    with pytest.raises(ZeroDivisionError):
        with transaction(one):
            pin(one, "a")
            1 / 0
    one.flush()
    assert titles(one) == [] and s3.puts == 0


def test_a_failed_save_is_reported_and_not_kept_locally(hosts):
    s3, host = hosts
    one = host(0)
    pin(one, "kept")
    one.flush()
    s3.fail = Refused("SlowDown")
    pin(one, "lost")
    with pytest.raises(Refused):
        one.flush()
    one.pending.clear()
    s3.fail = None
    assert titles(host(0)) == ["kept"]


def test_audit_events_wait_for_the_next_change(hosts, capsys):
    s3, host = hosts
    one = host(0)
    one.execute("INSERT INTO audit_events(ts, event_type, detail) VALUES (?,?,?)", ("now", "question.received", "{}"))
    one.close()
    assert s3.puts == 0 and '"audit"' in capsys.readouterr().out  # the server log has it at once
    other = host(1)
    pin(other, "a")
    other.close()
    one = host(0)  # loads the newer copy and keeps its own waiting event
    pin(one, "b")
    one.close()
    last = host(1)
    assert titles(last) == ["a", "b"] and last.execute("SELECT count(*) FROM audit_events").fetchone()[0] == 1


def test_state_address_is_checked():
    for bad in ("", "s3://b", "file:///x.sqlite", "s3://Bad_Bucket/x.sqlite", "s3://bucket/x.db"):
        with pytest.raises(ValueError):
            shared_store.SharedState(bad, object())


# ---------------------------------------------------------------- sign-in
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER, CLIENT, HOST = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_test", "client1", "costlens.example.com"


def token(key=KEY, alg="RS256", **changes):
    now = int(time.time())
    claims = {"sub": "user-1", "iss": ISSUER, "aud": CLIENT, "token_use": "id", "iat": now, "exp": now + 3600, "cognito:groups": ["administrator"], **changes}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm=alg, headers={"kid": "k1"})


@pytest.fixture()
def signin(monkeypatch):
    for name, value in {"COSTLENS_LOGIN": "cognito", "COSTLENS_OIDC_ISSUER": ISSUER, "COSTLENS_OIDC_CLIENT": CLIENT, "COSTLENS_ALLOWED_HOSTS": HOST,
                        "COSTLENS_LOGIN_URL": "https://x.auth.us-east-1.amazoncognito.com", "COSTLENS_WORKFLOW_ENABLED": "true"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("COSTLENS_ACCESS_POLICY", raising=False)
    monkeypatch.delenv("COSTLENS_BEHIND_AUTH_PROXY", raising=False)
    monkeypatch.setattr(login, "_KEYS", {"at": time.time(), "keys": {"k1": KEY.public_key()}})


def with_session(value):
    return {"Cookie": f"{login.SESSION}={value}"}


def test_a_valid_session_gives_the_group_role(signin):
    assert hosting.current_user(with_session(token())) == "user-1"
    context = access.resolve(with_session(token(**{"cognito:groups": ["viewer", "operator"]})))
    assert (context.role, context.unrestricted) == ("operator", True)


def test_an_access_policy_entry_wins_over_the_group(signin, monkeypatch):
    monkeypatch.setenv("COSTLENS_ACCESS_POLICY", json.dumps({"user-1": {"role": "viewer", "accounts": ["123456789012"]}}))
    context = access.resolve(with_session(token()))
    assert (context.role, context.accounts, context.unrestricted) == ("viewer", ("123456789012",), False)


def test_a_user_without_a_group_has_no_access(signin):
    with pytest.raises(PermissionError, match="No CostLens access"):
        access.resolve(with_session(token(**{"cognito:groups": None})))


@pytest.mark.parametrize("bad", [
    lambda: token(exp=int(time.time()) - 5), lambda: token(aud="another"), lambda: token(iss="https://evil.example"), lambda: token(token_use="access"),
    lambda: token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048)), lambda: token(key="s" * 32, alg="HS256"), lambda: token(sub="a b"), lambda: "", lambda: "a.b.c"])
def test_other_tokens_are_refused(signin, bad):
    assert login.claims(with_session(bad())) is None


def test_load_balancer_headers_are_not_trusted(signin):
    assert hosting.current_user({"x-amzn-oidc-identity": "user-1", "x-amzn-oidc-data": token()}) is None


def test_sign_in_round_trip(signin):
    address, cookie = login.begin("/")
    sent = {k: v[0] for k, v in parse_qs(urlparse(address).query).items()}
    assert sent["redirect_uri"] == f"https://{HOST}/oauth2/idpresponse" and sent["code_challenge_method"] == "S256"
    headers = {"Cookie": cookie.split(";")[0]}
    good = lambda code, verifier: token(nonce=sent["nonce"])
    target, session = login.finish(headers, {"code": ["c"], "state": [sent["state"]]}, good)
    assert target == "/" and all(x in session for x in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/"))
    assert login.claims({"Cookie": session.split(";")[0]})["sub"] == "user-1"
    for query, exchange in (({"code": ["c"], "state": ["other"]}, good), ({"state": [sent["state"]]}, good),
                            ({"code": ["c"], "state": [sent["state"]]}, lambda *_: token(nonce="other"))):
        with pytest.raises(PermissionError):
            login.finish(headers, query, exchange)
    with pytest.raises(PermissionError):  # a link sent by someone else has no matching cookie
        login.finish({}, {"code": ["c"], "state": [sent["state"]]}, good)


def test_sign_in_only_returns_to_this_site(signin):
    import base64
    for target in ("//evil.example", "https://evil.example", "/\\evil.example", "/a\r\nSet-Cookie: x=1"):
        value = login.begin(target)[1].split(";")[0].split("=", 1)[1]
        assert json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))["next"] == "/"


@pytest.fixture()
def site(signin, tmp_path):
    httpd = serve(str(tmp_path / "site.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path, headers=None, host=HOST):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        connection.request("GET", path, headers={"Host": host, **(headers or {})})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response.status, response.headers, body
    yield get
    httpd.shutdown()
    httpd.server_close()


def test_the_site_asks_for_a_login(site):
    status, headers, _ = site("/")
    assert status == 302 and headers["Location"].startswith("https://x.auth.us-east-1.amazoncognito.com/oauth2/authorize?") and login.PENDING in headers["Set-Cookie"]
    assert site("/api/status")[0] == 401 and site("/api/pins")[0] == 401
    assert site("/healthz")[0] == 200
    assert site("/", host="evil.example")[0] == 421
    session = with_session(token())
    status, _, page = site("/", session)
    scripts = re.findall(rb'<script src="(/static/[^"]+)"', page)
    assert status == 200 and len(scripts) == 1 and page.count(b'rel="stylesheet"') == 1
    status, headers, body = site(scripts[0].decode(), {"Accept-Encoding": "gzip"})
    code = gzip.decompress(body).decode()
    assert status == 200 and "immutable" in headers["Cache-Control"]
    assert all((WEB_DIR / name).read_text(encoding="utf-8") in code for name in re.findall(r'<script src="/static/([^"]+)"', (WEB_DIR / "index.html").read_text(encoding="utf-8")))
    for logo in re.findall(rb'<img[^>]+src="(/static/[^"]+)"', page):
        status, headers, body = site(logo.decode(), session)
        assert status == 200 and headers["Content-Type"] == "image/png" and body.startswith(b"\x89PNG")
    status, _, body = site("/api/status", session)
    assert status == 200 and json.loads(body)["sign_out"] is True
    status, headers, _ = site("/oauth2/logout", session)
    assert status == 302 and "/logout?" in headers["Location"] and "Max-Age=0" in headers["Set-Cookie"]
    assert site("/oauth2/idpresponse?code=x&state=y")[0] == 403


# ---------------------------------------------------------------- lake scope and jobs
class Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_):
        return self.pages


class Glue:
    def get_paginator(self, name):
        table = lambda n, source=None: {"Name": n, "StorageDescriptor": {"Location": f"s3://lake-{n.replace('_', '-')}-1/data/"}, "Parameters": {"costlens.source": source} if source else {}}
        return Pages([{"TableList": [table("cur"), table("coh", "cost-optimization-hub"), table("notes")]}] if name == "get_tables"
                     else [{"Partitions": [{"Values": [v]} for v in ("2026-10", "2026-12", "2026-11", "x' OR 1=1")]}])


class Athena:
    def __init__(self):
        self.sql = []

    def start_query_execution(self, QueryString, **_):
        self.sql.append(QueryString)
        return {"QueryExecutionId": str(len(self.sql))}

    def get_query_execution(self, **_):
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}

    def get_query_results(self, QueryExecutionId, **_):
        rows = [["id", "name"], ["210987654321", "staging"]] if QueryExecutionId == "1" else [["k", "n"], ["user_team", "5"], ["bad key!", "1"]]
        return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": v} for v in r]} for r in rows]}}


def test_scope_comes_from_the_lake(monkeypatch):
    for name, value in {"COSTLENS_ACCOUNT": "123456789012", "COSTLENS_LAKE": "costlens-lake", "COSTLENS_LAKE_DATABASE": "costlens_lake",
                        "COSTLENS_WORKSPACE_ID": "production", "AWS_REGION": "us-east-1"}.items():
        monkeypatch.setenv(name, value)
    athena = Athena()
    scope = lake.build(Glue(), athena, sleep=lambda _: None)
    assert scope["accounts"] == ["123456789012", "210987654321"] and scope["account_names"] == {"210987654321": "staging"}
    assert set(scope["tables"]) == {"cur", "cost-optimization-hub"} and scope["tag_keys"] == ["user_team"]
    assert all("'2026-11','2026-12'" in sql and "OR 1=1" not in sql for sql in athena.sql)


def test_one_failed_job_does_not_stop_the_others(monkeypatch, tmp_path):
    monkeypatch.setattr(lake, "refresh", lambda: 1 / 0)
    monkeypatch.setenv("COSTLENS_WORKER_CONFIG", '{"sources": []}')
    result = jobs.run(str(tmp_path / "jobs.sqlite"))
    assert result["failed"] == {"scope": "ZeroDivisionError"} and set(result["done"]) == {"workflow", "ledger", "budgets", "decisions", "automations", "coverage_policy", "architecture", "documentation", "connections", "kubernetes", "ai_providers", "ai_budgets", "saas", "purge", "mail", "records", "restore_drill"}
    assert result["done"]["ledger"].startswith("skipped") and result["done"]["automations"].startswith("skipped") and result["done"]["decisions"].startswith("skipped") and result["done"]["architecture"].startswith("skipped")  # the ledger step waits until this function is given the read-only role


def test_behind_cloudfront_the_site_answers_for_its_address(signin, monkeypatch, tmp_path):
    front, api = "d1abc.cloudfront.net", "abc123.execute-api.us-east-1.amazonaws.com"
    monkeypatch.setenv("COSTLENS_ALLOWED_HOSTS", f"{front},{api}")
    assert login.begin("/")[0].count(f"redirect_uri=https%3A%2F%2F{front}%2Foauth2%2Fidpresponse") == 1
    httpd = serve(str(tmp_path / "site.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def post(origin):
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            connection.request("POST", "/api/pins", body=b"{}", headers={"Host": api, "Origin": origin, "Content-Type": "application/json", **with_session(token())})
            response = connection.getresponse()
            body = response.read()
            connection.close()
            return response.status, body
        status, body = post(f"https://{front}")  # CloudFront passes the API's name as Host, the browser its own address as Origin
        assert b"Cross-origin" not in body
        status, body = post("https://evil.example")
        assert status == 403 and b"Cross-origin" in body
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_sample_databases_never_replace_the_application_data(tmp_path, monkeypatch):
    """Seen live on 29 December 2026: building the AI providers or SaaS sample database opened it through the shared state, and its
    file was saved over the application's data in S3. Decisions, policies and dashboards were lost."""
    import tempfile
    from costlens.ingest import ai_sample, saas_sample
    s3 = S3()
    state = shared_store.SharedState("s3://state-bucket/app/costlens.sqlite", s3)
    monkeypatch.setenv("COSTLENS_STATE_URI", "s3://state-bucket/app/costlens.sqlite")
    monkeypatch.setattr(shared_store, "_STATE", state)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    from costlens.store import connect
    app = connect(tmp_path / "app.sqlite")
    pin(app, "my dashboard")
    app.flush()
    saved = s3.objects["app/costlens.sqlite"]
    ai_sample.connection().close()
    saas_sample.connection().close()
    assert s3.objects["app/costlens.sqlite"] == saved and s3.puts == 1  # the samples are files of this machine only
    assert titles(connect(tmp_path / "app.sqlite")) == ["my dashboard"]
    with pytest.raises(ValueError, match="Only the application database is shared"):  # any other file opened through the state is refused
        shared_store.connect(tmp_path / "other.sqlite", state)
