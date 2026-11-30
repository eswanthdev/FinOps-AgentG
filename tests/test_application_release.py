"""Release safeguards with fake AWS/Docker; no build, AWS call or user-repo commit."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import tarfile
from urllib.parse import parse_qs, urlsplit

import pytest

from deploy.aws import release_application as release

COMMIT = "a"*40
OLD_IMAGE, NEW_IMAGE = "sha256:"+"1"*64, "sha256:"+"2"*64


def container(identity="a"*64, name="costlens"):
    return dict(Id=identity, Name="/"+name, Image=OLD_IMAGE,
        State=dict(Running=True, Pid=123, Health={"Status": "unhealthy"}), RestartCount=0,
        Config=dict(Image=OLD_IMAGE, Hostname="kept-hostname", User="10001", Env=[
            "COSTLENS_BACKEND=cloud", "COSTLENS_WORKFLOW_ENABLED=true", "COSTLENS_ALLOWED_HOSTS=costlens.example.com",
            "COSTLENS_BEHIND_AUTH_PROXY=true", "COSTLENS_ALB_ARN=arn:aws:elasticloadbalancing:eu-central-1:207423186978:loadbalancer/app/example/id",
            "COSTLENS_OIDC_CLIENT=existing-client", "COSTLENS_OIDC_ISSUER=https://cognito-idp.eu-central-1.amazonaws.com/existing-pool",
            'COSTLENS_ACCESS_POLICY={"owner":{"role":"administrator"}}', "EXISTING_SECRET=private\nvalue"],
            Cmd=["-m", "costlens", "serve"], Entrypoint=["python"], Labels=None,
            Healthcheck={"Test": ["CMD", "python", "health.py"]}),
        HostConfig=dict(AutoRemove=False, NetworkMode="default", Binds=["/data:/data"],
            LogConfig={"Type": "awslogs", "Config": {"awslogs-group": "/costlens/demo"}},
            RestartPolicy={"Name": "unless-stopped"}, PortBindings={"8765/tcp": [{"HostIp": "", "HostPort": "8765"}]}),
        Mounts=[dict(Type="bind", Source="/data", Destination="/data", RW=True)],
        NetworkSettings={"Networks": {"bridge": {"IPAddress": "172.17.0.2"}}})


def source_tar(extra=None):
    values = {"Dockerfile.cloud": b"FROM python:3.13-slim\n", "costlens/server.py": b"# committed\n",
              "costlens/web/index.html": b"committed HTML\n", "costlens/web/design.css": b"committed CSS\n"}
    values.update(extra or {})
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, value in values.items():
            member = tarfile.TarInfo(name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return out.getvalue()


def test_archive_uses_explicit_committed_blobs_and_lf(monkeypatch, tmp_path):
    (tmp_path/"costlens").mkdir()
    (tmp_path/"costlens"/"server.py").write_text("dirty unrelated changes")
    calls = []
    def git(arguments, **kwargs):
        calls.append(arguments)
        return SimpleNamespace(stdout=(COMMIT+"\n").encode() if "rev-parse" in arguments else source_tar())
    monkeypatch.setattr(release.subprocess, "run", git)
    body, assets = release.archive_commit(tmp_path, COMMIT)
    assert "core.autocrlf=false" in calls[1] and "core.eol=lf" in calls[1]
    assert calls[1][-3:] == [COMMIT, "Dockerfile.cloud", "costlens"]
    assert b"dirty unrelated changes" not in body
    assert assets["/static/design.css"] == hashlib.sha256(b"committed CSS\n").hexdigest()
    with pytest.raises(ValueError):
        release.archive_commit(tmp_path, "main")


def test_archive_rejects_paths_outside_committed_application(monkeypatch, tmp_path):
    monkeypatch.setattr(release.subprocess, "run", lambda arguments, **kwargs: SimpleNamespace(
        stdout=(COMMIT+"\n").encode() if "rev-parse" in arguments else source_tar({"../outside": b"no"})))
    with pytest.raises(ValueError):
        release.archive_commit(tmp_path, COMMIT)


def test_container_configuration_is_preserved_without_mutating_original():
    original = container()
    before = copy.deepcopy(original)
    spec = release.container_spec(original, NEW_IMAGE)
    assert spec["Env"] == original["Config"]["Env"]
    assert spec["HostConfig"] == original["HostConfig"]
    assert spec["Cmd"] == original["Config"]["Cmd"] and spec["Healthcheck"] == original["Config"]["Healthcheck"]
    assert spec["Image"] == NEW_IMAGE and original == before
    assert "COSTLENS_PRODUCT_MEMORY_ENABLED=true" not in spec["Env"]


def test_only_observed_null_false_oom_default_is_equivalent():
    before = container()
    before["HostConfig"]["OomKillDisable"] = None
    after = copy.deepcopy(before)
    after["HostConfig"]["OomKillDisable"] = False
    assert release.equivalent_container_configuration(before, after, NEW_IMAGE)
    assert before["HostConfig"]["OomKillDisable"] is None  # Comparison never changes create settings.
    after["HostConfig"]["OomKillDisable"] = True
    assert not release.equivalent_container_configuration(before, after, NEW_IMAGE)
    after["HostConfig"]["OomKillDisable"] = 0
    assert not release.equivalent_container_configuration(before, after, NEW_IMAGE)
    after["HostConfig"]["OomKillDisable"] = False
    after["Config"]["Env"].append("CHANGED_SETTING=true")
    assert not release.equivalent_container_configuration(before, after, NEW_IMAGE)


@pytest.mark.parametrize("change", [lambda c: c["HostConfig"].update(AutoRemove=True),
    lambda c: c["HostConfig"].update(NetworkMode="host"), lambda c: c["Mounts"].clear(),
    lambda c: c["HostConfig"].update(VolumesFrom=["another-container"])])
def test_unsupported_container_config_is_rejected_before_release(change):
    original = container()
    change(original)
    with pytest.raises(ValueError):
        release.container_spec(original, NEW_IMAGE)


class Missing(Exception):
    response = {"Error": {"Code": "404"}}


class AWS:
    def __init__(self):
        self.commands, self.uploads, self.metadata = [], [], None
        self.command_status = "Success"
    def client(self, name):
        assert name in ("sts", "cloudformation", "s3", "ssm")  # IAM/AgentCore calls are forbidden.
        return self
    def get_caller_identity(self):
        return {"Account": release.ACCOUNT}
    def describe_stacks(self, **kwargs):
        return {"Stacks": [{"Outputs": [{"OutputKey": "ServerId", "OutputValue": "i-0123456789abcdef0"}]}]}
    def head_object(self, **kwargs):
        if self.metadata is None:
            raise Missing()
        return self.metadata
    def put_object(self, **kwargs):
        self.uploads.append(kwargs)
        self.metadata = {"Metadata": kwargs["Metadata"], "ContentLength": len(kwargs["Body"])}
    def send_command(self, **kwargs):
        self.commands.append(kwargs)
        return {"Command": {"CommandId": "command-"+str(len(self.commands))}}
    def get_command_invocation(self, **kwargs):
        return {"Status": self.command_status, "ResponseCode": 0, "StandardOutputContent": "Safe stage result",
                "StandardErrorContent": "not exported provider/private details"}


def test_prepare_after_inspect_and_stage_submissions_are_idempotent(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release, "archive_commit", lambda *args: (source_tar(), {"/": "abc"}))
    aws = AWS()
    application = release.Release(COMMIT, root=tmp_path, session=aws)
    application.inspect()
    application.prepare()
    application.prepare()
    assert len(aws.uploads) == 1
    assert aws.uploads[0]["Key"].startswith("artifacts/workflow-")
    application.build()
    application.build()
    assert len(aws.commands) == 2  # inspect and build, not repeated build
    application.deploy()
    application.status("deploy")
    assert "private" not in capsys.readouterr().out
    script = aws.commands[-1]["Parameters"]["commands"][0]
    assert "--once" not in script and "put_role_policy" not in script
    assert "EXISTING_SECRET" not in script and "COSTLENS_PRODUCT_MEMORY_ENABLED=true" not in script
    assert "--label" not in release.build_program(application.state)
    python_source = script.split("<<'COSTLENS_RELEASE'\n", 1)[1].rsplit("\nCOSTLENS_RELEASE", 1)[0]
    compile(python_source, "host-release", "exec")


def test_failed_or_unbuilt_stage_cannot_silently_redeploy(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "archive_commit", lambda *args: (source_tar(), {}))
    aws = AWS()
    application = release.Release(COMMIT, root=tmp_path, session=aws)
    application.prepare()
    with pytest.raises(ValueError):
        application.deploy()
    application.build()
    aws.command_status = "Failed"
    with pytest.raises(ValueError):
        application.build()
    assert len(aws.commands) == 1


def host_fixture(tmp_path, monkeypatch, failure=False, missing_auth=False):
    # Load definitions only. No Docker, network, subprocess or AWS call is made.
    namespace = {"container_spec": release.container_spec,
                 "equivalent_container_configuration": release.equivalent_container_configuration}
    exec(release.HOST_DRIVER.rsplit("\ntry:\n    main()", 1)[0], namespace)
    directory = tmp_path/"release"
    directory.mkdir()
    (directory/"image-id.txt").write_text(NEW_IMAGE)
    worker_path = tmp_path/"worker.json"
    worker_path.write_text('{"sources":[],"existing":"unchanged"}')
    namespace["Path"] = lambda value: worker_path if str(value) == "/data/workflow-config.json" else Path(value)
    namespace["SETTINGS"] = {"stage": "deploy", "directory": str(directory), "release": "test-release", "assets": {}}
    original_app, original_worker = container(), container("b"*64, "costlens-workflow-worker")
    original_app["HostConfig"]["OomKillDisable"] = None
    original_worker["HostConfig"]["OomKillDisable"] = None
    original_worker["Config"]["Cmd"] = ["-m", "costlens", "workflow-worker", "--config", "/data/workflow-config.json"]
    if missing_auth:
        original_app["Config"]["Env"] = [v for v in original_app["Config"]["Env"] if not v.startswith("COSTLENS_OIDC_CLIENT=")]
    registry = {r["Id"]: r for r in (original_app, original_worker)}
    operations, backups = [], []
    def info(name, missing=False):
        row = next((v for v in registry.values() if name in (v["Id"], v["Name"].lstrip("/"))), None)
        if row is None and not missing:
            raise RuntimeError("Missing test container")
        return copy.deepcopy(row)
    def docker(method, path, body=None, missing=False):
        if path.startswith("/images/"):
            return {"Id": NEW_IMAGE}
        assert path.startswith("/containers/create?")
        identity = str(len(registry)+1)*64
        row = container(identity, parse_qs(urlsplit(path).query)["name"][0])
        row.update(Config={k: copy.deepcopy(v) for k, v in body.items() if k != "HostConfig"},
                   HostConfig=copy.deepcopy(body["HostConfig"]), Image=NEW_IMAGE)
        row["HostConfig"]["OomKillDisable"] = False  # Actual Docker API normalization observed in the pilot.
        row["State"]["Running"] = False
        registry[identity] = row
        return {"Id": identity}
    def control(action, identity, query=""):
        operations.append((action, identity))
        if action == "rename":
            registry[identity]["Name"] = "/"+parse_qs(query.lstrip("?"))["name"][0]
        else:
            registry[identity]["State"]["Running"] = action == "start"
    def verify(*args):
        if failure:
            raise RuntimeError("Test asset verification failure")
    namespace.update(info=info, docker=docker, control=control, verify_http=verify,
                     backup_database=lambda *args: backups.append(args), time=SimpleNamespace(sleep=lambda _: None))
    return namespace, registry, operations, backups, directory, worker_path


def test_host_swap_preserves_settings_and_accepts_existing_worker_healthcheck(tmp_path, monkeypatch):
    ns, registry, operations, backups, directory, worker_path = host_fixture(tmp_path, monkeypatch)
    ns["main"]()
    current = [r for r in registry.values() if r["Name"] in ("/costlens", "/costlens-workflow-worker")]
    assert len(current) == 2 and all(r["Image"] == NEW_IMAGE and r["State"]["Running"] for r in current)
    assert len(backups) == 1 and len(registry) == 4
    assert all("EXISTING_SECRET=private\nvalue" in r["Config"]["Env"] for r in current)
    assert json.loads(worker_path.read_text())["existing"] == "unchanged"
    receipt = json.loads((directory/"deployed.json").read_text())
    assert receipt["worker_process_verified"] and receipt["backup_restore_verified"]
    count = len(operations)
    ns["main"]()
    assert len(operations) == count  # Completed host deployment is a no-op on replay.


def test_host_failure_restores_original_containers_without_restoring_database(tmp_path, monkeypatch, capsys):
    ns, registry, _, backups, directory, worker_path = host_fixture(tmp_path, monkeypatch, failure=True)
    with pytest.raises(RuntimeError):
        ns["main"]()
    for identity, name in (("a"*64, "/costlens"), ("b"*64, "/costlens-workflow-worker")):
        assert registry[identity]["Name"] == name and registry[identity]["State"]["Running"]
        assert registry[identity]["Image"] == OLD_IMAGE
    assert len(backups) == 1
    assert json.loads((directory/"rollback.json").read_text())["database_restored"] is False
    assert "private" not in capsys.readouterr().out


def test_missing_signed_auth_stops_before_creating_or_stopping_containers(tmp_path, monkeypatch):
    ns, registry, operations, backups, directory, _ = host_fixture(tmp_path, monkeypatch, missing_auth=True)
    with pytest.raises(RuntimeError, match="authentication"):
        ns["main"]()
    assert len(registry) == 2 and not operations and not backups
    assert not (directory/"deploy-started.json").exists()


def test_transactional_backup_restores_into_a_separate_readable_database(tmp_path):
    namespace = {}
    exec(release.HOST_DRIVER.rsplit("\ntry:\n    main()", 1)[0], namespace)
    source = tmp_path/"application.sqlite"
    with sqlite3.connect(source) as database:
        database.execute("CREATE TABLE reviewed_actions (id TEXT PRIMARY KEY, note TEXT)")
        database.execute("INSERT INTO reviewed_actions VALUES ('action-one','retain this history')")
    namespace["Path"] = lambda value: source if str(value) == "/data/costlens-demo.sqlite" else Path(value)
    namespace["os"] = SimpleNamespace(chmod=os.chmod, chown=lambda *args: None)
    backup, restored = tmp_path/"backup.sqlite", tmp_path/"restore-check.sqlite"
    namespace["backup_database"](backup, restored)
    for path in (source, backup, restored):
        with sqlite3.connect(path) as database:
            assert database.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert database.execute("SELECT * FROM reviewed_actions").fetchall() == [("action-one", "retain this history")]
    with pytest.raises(RuntimeError, match="not be overwritten"):
        namespace["backup_database"](backup, restored)
