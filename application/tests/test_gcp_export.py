"""The GCP reader: sign-in with the service account key, copying the billing export, resources and recommendations."""
import io
import json
import urllib.error
import urllib.parse

import pytest

from costlens.ingest import gcp_export as gx
from costlens.ingest import gcp_resources as gr

pytest.importorskip("jwt")
pytest.importorskip("pyarrow")


def _key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return {"type": "service_account", "project_id": "my-shop-123", "private_key_id": "abc", "private_key": pem,
            "client_email": "costlens-reader@my-shop-123.iam.gserviceaccount.com", "token_uri": gx.TOKEN_URI}, private.public_key()


KEY, PUBLIC = _key()
SETTINGS = gx.config(json.dumps({"project": "my-shop-123", "dataset": "billing_export", "bucket": "costlens-lake-gcp-1", "key_prefix": "gcp/cost"}))
TABLE = "gcp_billing_export_resource_v1_01ABCD_234567_89EFGH"


def _error(code, status, message):
    return urllib.error.HTTPError("https://x", code, "no", {}, io.BytesIO(json.dumps({"error": {"code": code, "status": status, "message": message}}).encode()))


class Fake:
    """Google's APIs as far as the reader uses them."""

    def __init__(self, months=None, rows=None, disabled=()):
        self.calls, self.months, self.rows, self.disabled = [], months or [], rows or {}, set(disabled)

    def __call__(self, url, data=None, headers=None, timeout=60):
        self.calls.append((url, data))
        if url == gx.TOKEN_URI:
            import jwt
            form = urllib.parse.parse_qs(data.decode())
            claims = jwt.decode(form["assertion"][0], PUBLIC, algorithms=["RS256"], audience=gx.TOKEN_URI)
            assert claims["iss"] == KEY["client_email"] and claims["exp"] - claims["iat"] == 3600
            return json.dumps({"access_token": "tok", "expires_in": 3600}).encode()
        assert headers["Authorization"] == "Bearer tok"
        host = urllib.parse.urlsplit(url).hostname.split(".")[0]
        if host in self.disabled:
            raise _error(403, "PERMISSION_DENIED", f"{host} API has not been used in project 1 before or it is disabled. SERVICE_DISABLED")
        path = urllib.parse.urlsplit(url).path
        if path.endswith("/datasets/billing_export"):
            return json.dumps({"location": "US"}).encode()
        if path.endswith("/datasets/billing_export/tables"):
            return json.dumps({"tables": [{"tableReference": {"tableId": "gcp_billing_export_v1_01ABCD_234567_89EFGH"}},
                                          {"tableReference": {"tableId": TABLE}}]}).encode()
        if path.endswith("/tables/" + TABLE):
            return json.dumps({"schema": {"fields": [{"name": n} for n in ("cost", "credits", "resource", "cost_at_list")]}}).encode()
        if path.endswith("/queries"):
            body = json.loads(data)
            if "GROUP BY month" in body["query"]:
                return _page(["month", "exported", "lines"], [[m, e, n] for m, e, n in self.months])
            assert "`my-shop-123.billing_export." + TABLE + "`" in body["query"] and "resource.global_name" in body["query"]
            month = body["queryParameters"][0]["parameterValue"]["value"]
            return _page(list(self.rows[month][0]), [list(r.values()) for r in self.rows[month]])
        if "searchAllResources" in path:
            return json.dumps({"results": [
                {"name": "//compute.googleapis.com/projects/my-shop-123/zones/asia-south1-a/instances/web-1", "assetType": "compute.googleapis.com/Instance",
                 "displayName": "web-1", "location": "asia-south1-a", "state": "RUNNING", "labels": {"team": "shop"},
                 "additionalAttributes": {"machineType": "https://www.googleapis.com/compute/v1/projects/p/zones/asia-south1-a/machineTypes/e2-medium", "secret": "x"}},
                {"name": "//compute.googleapis.com/projects/my-shop-123/regions/asia-south1/addresses/ip-1", "assetType": "compute.googleapis.com/Address",
                 "displayName": "ip-1", "location": "asia-south1"}]}).encode()
        if "aggregated/commitments" in path:
            return json.dumps({"items": {"regions/asia-south1": {"commitments": [{"name": "cud-1", "region": "x/asia-south1", "status": "ACTIVE",
                                                                                  "plan": "TWELVE_MONTH", "resources": [{"type": "VCPU", "amount": "4"}]}]}}}).encode()
        if "/recommenders/" in path:
            if "compute.instance.IdleResourceRecommender" in path and "asia-south1-a" in path:
                return json.dumps({"recommendations": [{"name": "projects/1/locations/asia-south1-a/recommenders/r/recommendations/9",
                                                        "description": "Stop idle VM web-1", "recommenderSubtype": "STOP_VM",
                                                        "primaryImpact": {"category": "COST", "costProjection": {"cost": {"currencyCode": "INR", "units": "-1234", "nanos": -500000000}, "duration": "2592000s"}},
                                                        "stateInfo": {"state": "ACTIVE"}, "priority": "P2",
                                                        "content": {"operationGroups": [{"operations": [{"resource": "//compute.googleapis.com/projects/my-shop-123/zones/asia-south1-a/instances/web-1"}]}]}}]}).encode()
            if "image" in path:
                raise _error(400, "INVALID_ARGUMENT", "not here")
            return b"{}"
        raise AssertionError("unexpected call " + url)


def _page(names, rows):
    return json.dumps({"jobComplete": True, "jobReference": {"jobId": "j1"}, "schema": {"fields": [{"name": n} for n in names]},
                       "rows": [{"f": [{"v": v} for v in r]} for r in rows]}).encode()


class S3:
    def __init__(self):
        self.objects = {}

    def get_object(self, Bucket, Key, ExpectedBucketOwner):
        if Key not in self.objects:
            error = Exception("missing")
            error.response = {"Error": {"Code": "NoSuchKey"}}
            raise error
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ExpectedBucketOwner, **_):
        assert Bucket == "costlens-lake-gcp-1" and ExpectedBucketOwner == "111"
        self.objects[Key] = Body


ROW = {"day": "2026-12-03", "billing_account_id": "01ABCD-234567-89EFGH", "project_id": "my-shop-123", "project_name": "My Shop",
       "location": "asia-south1", "service": "Compute Engine", "sku": "E2 Instance Core running in Mumbai",
       "resource_id": "//compute.googleapis.com/projects/my-shop-123/zones/asia-south1-a/instances/web-1", "resource_name": "web-1",
       "cost_type": "regular", "cost": "123.456789", "credits": "-23.456789", "credit_commitment": "0", "credit_sustained": "-3.4",
       "credit_promotion": "-20.056789", "credit_other": "0", "currency": "inr", "quantity": "720.5", "unit": "hour",
       "labels": json.dumps([{"key": "team", "value": "shop"}]), "list_cost": "130.1"}


def test_settings_are_checked():
    with pytest.raises(gx.GcpError):
        gx.config(json.dumps({"project": "Bad Project", "dataset": "d", "bucket": "b-b-b"}))
    with pytest.raises(gx.GcpError):
        gx.config(json.dumps({"project": "my-shop-123", "dataset": "d;drop", "bucket": "abc"}))
    with pytest.raises(gx.GcpError):
        gx.config(json.dumps({"project": "my-shop-123", "dataset": "d", "bucket": "abc", "extra": 1}))


def test_key_is_checked_and_never_echoed():
    for bad in ({}, {**KEY, "type": "user"}, {**KEY, "client_email": "me@gmail.com"}, {**KEY, "private_key": ""},
                {**KEY, "token_uri": "https://evil.example/token"}):
        with pytest.raises(gx.GcpError) as exc:
            gx.Google(bad)
        assert "PRIVATE KEY" not in str(exc.value)
    broken = gx.Google({**KEY, "private_key": "-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n"}, http=Fake())
    with pytest.raises(gx.GcpError) as exc:
        broken.get(gx.BQ + "/projects/x/datasets/y")
    assert "not a key" not in str(exc.value)


def test_only_google_hosts():
    google = gx.Google(KEY, http=Fake())
    with pytest.raises(gx.GcpError):
        google.get("https://example.com/steal")
    with pytest.raises(gx.GcpError):
        google.get("http://bigquery.googleapis.com/x")


def test_copies_each_changed_month_once():
    fake = Fake(months=[("202612", "2026-12-24 01:00:00", "40")], rows={"202612": [ROW]})
    s3 = S3()
    google = gx.Google(KEY, http=fake)
    done = gx.sync(google, s3, SETTINGS, "111")
    assert done["copied"] == [{"month": "2026-12", "rows": 1}] and done["detailed"] and done["table"] == TABLE
    import pyarrow.parquet as pq
    table = pq.read_table(io.BytesIO(s3.objects["gcp/cost/2026-12.parquet"]))
    assert table.column_names == list(gx.COLUMNS)
    row = table.to_pylist()[0]
    assert row["cost"] == "123.4567890000" and row["credits"] == "-23.4567890000" and row["currency"] == "INR"
    assert row["billing_period"] == "2026-12" and json.loads(row["labels"]) == {"team": "shop"} and row["pricing_model"] == "OnDemand"
    assert row["list_cost"] == "130.1000000000" and row["quantity"] == "720.5"
    state = json.loads(s3.objects["gcp/state.json"])
    assert state["about"]["reader"] == KEY["client_email"] and state["about"]["location"] == "US"
    queries = len([c for c in fake.calls if c[0].endswith("/queries")])
    assert gx.sync(google, s3, SETTINGS, "111")["copied"] == []  # nothing changed, nothing copied
    assert len([c for c in fake.calls if c[0].endswith("/queries")]) == queries + 1  # only the month check ran again
    assert len([c for c in fake.calls if c[0] == gx.TOKEN_URI]) == 1  # one sign-in, reused


def test_pricing_model():
    assert gx.pricing("Commitment v1: Cpu in Mumbai for 1 Year", "0") == "Commitment"
    assert gx.pricing("E2 Instance Core", "-1.5") == "Commitment"
    assert gx.pricing("Spot Preemptible E2 Instance Core", "0") == "Spot"
    assert gx.pricing("E2 Instance Core", "0") == "OnDemand"


def test_no_export_table_says_so():
    with pytest.raises(gx.GcpError, match="no gcp_billing_export table"):
        gx.choose(["something_else"])
    assert gx.choose(["gcp_billing_export_v1_X"]) == ("gcp_billing_export_v1_X", False)


def test_dataset_refused_names_the_role():
    class Refuse(Fake):
        def __call__(self, url, data=None, headers=None, timeout=60):
            if "/datasets/" in url and url != gx.TOKEN_URI:
                raise _error(403, "PERMISSION_DENIED", "Access Denied")
            return super().__call__(url, data, headers, timeout)
    with pytest.raises(gx.GcpError, match="BigQuery Data Viewer"):
        gx.dataset(gx.Google(KEY, http=Refuse()), SETTINGS)


def test_resources_commitments_and_recommendations():
    google = gx.Google(KEY, http=Fake())
    found = gr.assets(google, "my-shop-123")
    assert [r["name"] for r in found] == ["web-1", "ip-1"]
    assert found[0]["attributes"] == {"machineType": "e2-medium"} and found[0]["labels"] == {"team": "shop"}
    assert gr.places(found) == {"zone": ["asia-south1-a"], "region": ["asia-south1"], "global": ["global"], "wide": []}
    held = gr.commitments(google, "my-shop-123")
    assert held[0]["region"] == "asia-south1" and held[0]["resources"] == [{"type": "VCPU", "amount": "4"}]
    recs, errors = gr.recommendations(google, "my-shop-123", gr.places(found))
    assert errors == [] and len(recs) == 1
    assert recs[0]["savings"] == "1234.5" and recs[0]["currency"] == "INR" and recs[0]["resources"][0].endswith("/instances/web-1")


def test_recommender_switched_off_is_one_note():
    google = gx.Google(KEY, http=Fake(disabled={"recommender"}))
    recs, errors = gr.recommendations(google, "my-shop-123", {"zone": ["a-b1-c"], "region": ["a-b1"], "global": ["global"]})
    assert recs == [] and errors == ["the Recommender API is off in the project; turn it on to see Google's recommendations"]


def test_the_jobs_role_may_write_only_the_four_gcp_files_and_read_one_secret():
    import pathlib
    text = (pathlib.Path(__file__).resolve().parents[2] / "infrastructure/us-east-1/costlens-app.yaml").read_text()
    policy = text.split("  GcpCopy:")[1].split("  AzureBuy:")[0]
    for key in ("/gcp/cost/*", "/gcp/state.json", "/gcp/resources/inventory.json", "/gcp/recommender/recommendations.json"):
        assert key in policy
    assert "Condition: HasGcp" in policy and policy.count("s3:PutObject") == 1 and "/gcp/*" not in policy
    assert policy.count("secretsmanager:GetSecretValue") == 1 and "${GcpSecretName}-??????" in policy


AUDIENCE = "//iam.googleapis.com/projects/720947642775/locations/global/workloadIdentityPools/costlens/providers/costlens-aws"
READER = "costlens-reader@my-shop-123.iam.gserviceaccount.com"


def test_keyless_sign_in_exchanges_a_signed_aws_request_for_the_readers_token():
    from botocore.credentials import Credentials
    calls = []

    def http(url, data=None, headers=None, timeout=60):
        calls.append((url, data, headers))
        if url == gx.STS:
            form = urllib.parse.parse_qs(data.decode())
            assert form["audience"] == [AUDIENCE] and form["subject_token_type"] == ["urn:ietf:params:aws:token-type:aws4_request"]
            token = json.loads(urllib.parse.unquote(form["subject_token"][0]))
            assert token["url"] == "https://sts.us-east-1.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15" and token["method"] == "POST"
            heads = {h["key"]: h["value"] for h in token["headers"]}
            assert heads["x-goog-cloud-target-resource"] == AUDIENCE and heads["host"] == "sts.us-east-1.amazonaws.com"
            assert "x-goog-cloud-target-resource" in heads["Authorization"] and heads["x-amz-security-token"] == "session"
            assert "secret" not in json.dumps(token)  # the AWS secret key never leaves: only its signature does
            return json.dumps({"access_token": "federated"}).encode()
        if url == gx.IAM_CREDENTIALS.format(READER):
            assert headers["Authorization"] == "Bearer federated" and json.loads(data)["scope"] == [gx.SCOPE]
            return json.dumps({"accessToken": "reader-token", "expireTime": "2026-12-24T12:00:00Z"}).encode()
        assert headers["Authorization"] == "Bearer reader-token"
        return json.dumps({"location": "US"}).encode()

    google = gx.Federated(AUDIENCE, READER, http=http, credentials=Credentials("AKIAEXAMPLE", "secret", "session"))
    assert gx.dataset(google, SETTINGS) == {"location": "US"}
    gx.dataset(google, SETTINGS)
    assert [c[0] for c in calls].count(gx.STS) == 1  # one exchange, reused for an hour


def test_keyless_sign_in_refused_says_what_to_grant():
    from botocore.credentials import Credentials

    def http(url, data=None, headers=None, timeout=60):
        if url == gx.STS:
            return json.dumps({"access_token": "federated"}).encode()
        raise _error(403, "PERMISSION_DENIED", "Permission 'iam.serviceAccounts.getAccessToken' denied")
    google = gx.Federated(AUDIENCE, READER, http=http, credentials=Credentials("AKIAEXAMPLE", "secret", "session"))
    with pytest.raises(gx.GcpError, match="Workload Identity User"):
        gx.dataset(google, SETTINGS)
    with pytest.raises(gx.GcpError):
        gx.Federated("//iam.googleapis.com/projects/1/elsewhere", READER)


def test_settings_choose_keyless_sign_in(monkeypatch):
    settings = gx.config(json.dumps({"project": "my-shop-123", "dataset": "billing_export", "bucket": "costlens-lake-gcp-1", "audience": AUDIENCE}))
    found = gx.connect(settings)
    assert isinstance(found, gx.Federated) and found.email == READER and found.audience == AUDIENCE
    monkeypatch.delenv("COSTLENS_GCP_SECRET", raising=False)
    with pytest.raises(gx.GcpError, match="no sign-in"):
        gx.connect({**settings, "audience": ""})
    with pytest.raises(gx.GcpError):
        gx.config(json.dumps({"project": "my-shop-123", "dataset": "d", "bucket": "abc", "audience": "https://evil.example"}))
