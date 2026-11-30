"""Offline checks: pinned source packaging and unchanged AgentCore settings."""
import io
import copy
import json
import subprocess
import zipfile

import pytest

from deploy.aws.release_runtime_code import build_archive, configuration, ENTRY
from deploy.aws import release_runtime_code as release


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root).decode().strip()


def test_packaging_reads_the_commit_and_replaces_old_application(tmp_path):
    git(tmp_path, "init", "-q")
    source = tmp_path / "costlens/agent"
    source.mkdir(parents=True)
    (source / "cloud_runtime.py").write_text("COMMITTED = True\n")
    (source / "new_module.py").write_text("CURRENT = True\n")
    git(tmp_path, "add", "costlens")
    git(tmp_path, "-c", "user.name=Release test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Pinned source")
    revision = git(tmp_path, "rev-parse", "HEAD")
    committed = subprocess.check_output(["git", "show", revision+":costlens/agent/cloud_runtime.py"], cwd=tmp_path)
    (source / "cloud_runtime.py").write_text("UNCOMMITTED = True\n")
    (source / "untracked.py").write_text("SHOULD_NOT_SHIP = True\n")
    dependency = io.BytesIO()
    with zipfile.ZipFile(dependency, "w") as archive:
        archive.writestr("boto3/__init__.py", "SDK = True\n")
        archive.writestr("costlens/obsolete.py", "OLD = True\n")
        archive.writestr("cloud_entry.py", "old entry")
    commit, body = build_archive(tmp_path, revision, dependency.getvalue())
    assert commit == revision
    assert build_archive(tmp_path, revision, dependency.getvalue())[1] == body
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert archive.read("costlens/agent/cloud_runtime.py") == committed
        assert archive.read("boto3/__init__.py") == b"SDK = True\n"
        assert archive.read("cloud_entry.py") == ENTRY
        assert "costlens/agent/new_module.py" in archive.namelist()
        assert "costlens/agent/untracked.py" not in archive.namelist()
        assert "costlens/obsolete.py" not in archive.namelist()


def sdk_model():
    botocore = pytest.importorskip("botocore.session")
    return botocore.get_session().get_service_model("bedrock-agentcore-control").operation_model("UpdateAgentRuntime").input_shape


def test_preserves_every_supported_runtime_setting_and_not_response_metadata():
    model = sdk_model()
    current = dict(agentRuntimeId="costlens_optimize-Abcdef1234", roleArn="arn:aws:iam::207423186978:role/existing",
        agentRuntimeArtifact={"codeConfiguration":{"runtime":"PYTHON_3_12", "entryPoint":["cloud_entry.py"], "code":{"s3":{"bucket":"existing-artifacts", "prefix":"old.zip", "versionId":"old"}}}},
        environmentVariables={"COSTLENS_AGENT_ROLE":"optimize", "COSTLENS_PRODUCT_MEMORY_ENABLED":"false"},
        networkConfiguration={"networkMode":"VPC", "networkModeConfig":{"subnets":["subnet-existing"], "securityGroups":["sg-existing"]}},
        protocolConfiguration={"serverProtocol":"HTTP"}, requestHeaderConfiguration={"requestHeaderAllowlist":["traceparent"]},
        lifecycleConfiguration={"idleRuntimeSessionTimeout":60, "maxLifetime":900}, description="Existing runtime",
        authorizerConfiguration={"customJWTAuthorizer":{"discoveryUrl":"https://example.invalid/.well-known/openid-configuration", "allowedAudience":["existing-client"]}},
        metadataConfiguration={"requireMMDSV2":True}, filesystemConfigurations=[],
        capacityProviderConfiguration={"capacityProviderArn":"arn:aws:bedrock-agentcore:eu-central-1:207423186978:runtime-capacity-provider/existing"},
        platformVersion="1", allowedPorts=[{"port":8081}], status="READY", agentRuntimeVersion="3", ResponseMetadata={"RequestId":"not-config"})
    expected = {k:v for k,v in current.items() if k not in ("status", "agentRuntimeVersion", "ResponseMetadata")}
    assert configuration(current, model) == expected
    assert current["environmentVariables"]["COSTLENS_PRODUCT_MEMORY_ENABLED"] == "false"
    with pytest.raises(ValueError, match="cannot preserve"):
        configuration({**current, "futureSecurityConfiguration":{"enabled":True}}, model)


def test_rejects_archive_path_traversal(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "costlens/agent").mkdir(parents=True)
    (tmp_path / "costlens/agent/cloud_runtime.py").write_text("pass\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Release test", "-c", "user.email=test@example.invalid", "commit", "-qm", "source")
    dependencies = io.BytesIO()
    with zipfile.ZipFile(dependencies, "w") as archive:
        archive.writestr("../escape.py", "pass")
    with pytest.raises(ValueError, match="Unsafe archive"):
        build_archive(tmp_path, "HEAD", dependencies.getvalue())


def test_apply_only_changes_artifacts_preserves_settings_and_resumes(tmp_path, monkeypatch):
    boto3 = pytest.importorskip("boto3")
    model = sdk_model()
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True))
    folder = tmp_path / "var/release"
    folder.mkdir(parents=True)
    body = b"prebuilt zip bytes"
    (folder / "runtime.zip").write_bytes(body)
    ids = {role:"costlens_"+role+"-Abcdef1234" for role in release.ROLES}
    manifest = dict(commit="a"*40, archive_sha256=release.digest(body), account=release.ACCOUNT, region=release.REGION,
                    bucket="existing-artifacts", key="artifacts/runtime-code-"+release.digest(body)+".zip", runtimes=ids)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "var/module-agents-deployment.json").write_text(json.dumps({"runtimes":{role:{"id":value} for role,value in ids.items()}}))
    (tmp_path / "var/scoped-pilot-deployment.json").write_text(json.dumps({"results_bucket":"existing-artifacts"}))
    currents = {identity:dict(agentRuntimeId=identity, agentRuntimeArn=f"arn:aws:bedrock-agentcore:{release.REGION}:{release.ACCOUNT}:runtime/{identity}",
        agentRuntimeVersion="4", status="READY", roleArn=f"arn:aws:iam::{release.ACCOUNT}:role/existing-{role}",
        agentRuntimeArtifact={"codeConfiguration":{"runtime":"PYTHON_3_12", "entryPoint":["cloud_entry.py"], "code":{"s3":{"bucket":"existing-artifacts", "prefix":"old.zip", "versionId":"old-version"}}}},
        environmentVariables={"COSTLENS_AGENT_ROLE":role,"COSTLENS_PRODUCT_MEMORY_ENABLED":"false","SENSITIVE_SETTING":"keep-private"},
        networkConfiguration={"networkMode":"PUBLIC"}, protocolConfiguration={"serverProtocol":"HTTP"},
        requestHeaderConfiguration={"requestHeaderAllowlist":["traceparent"]}, lifecycleConfiguration={"idleRuntimeSessionTimeout":60,"maxLifetime":900})
        for role,identity in ids.items()}
    original = copy.deepcopy(currents)
    class ServiceModel:
        def operation_model(self, name):
            assert name == "UpdateAgentRuntime"
            return type("Operation", (), {"input_shape":model})()
    class Core:
        meta = type("Meta", (), {"service_model":ServiceModel()})()
        def __init__(self): self.calls = []
        def get_agent_runtime(self, agentRuntimeId): return copy.deepcopy(currents[agentRuntimeId])
        def update_agent_runtime(self, **args):
            self.calls.append(copy.deepcopy(args))
            identity = args["agentRuntimeId"]
            current = currents[identity]
            current.update({key:copy.deepcopy(value) for key,value in args.items() if key != "clientToken"})
            current.update(status="READY", agentRuntimeVersion="5")
            return dict(agentRuntimeVersion="5")
    class S3:
        def __init__(self): self.calls = []
        def put_object(self, **args):
            self.calls.append(args)
            return {"VersionId":"release-version"}
    core, s3 = Core(), S3()
    class Session:
        def client(self, name, **kwargs):
            if name == "sts": return type("STS", (), {"get_caller_identity":lambda self:{"Account":release.ACCOUNT}})()
            if name == "s3": return s3
            assert name == "bedrock-agentcore-control", "No other AWS service is permitted"
            return core
    monkeypatch.setattr(boto3, "Session", lambda **kwargs:Session())
    release.apply(folder, "test-profile")
    release.apply(folder, "test-profile")
    assert len(core.calls) == 4 and len(s3.calls) == 1
    for role, identity in ids.items():
        updated = configuration(currents[identity], model)
        before = configuration(original[identity], model)
        assert updated.pop("agentRuntimeArtifact") != before.pop("agentRuntimeArtifact")
        assert updated == before
        assert release.read_json(folder / (role+"-before.json")) == original[identity]
    assert release.read_json(folder / "state.json")["runtimes"]["coordinator"]["status"] == "ready"
