"""Version-pinned, code-only update of the four existing synthetic pilot runtimes.

`package` is local only. `apply` uses STS, S3 and AgentCore control-plane APIs;
it does not alter IAM, Lambda, Gateway, endpoints or feature configuration.
Runtime configuration backups may contain secrets and stay in ignored var/.
AWS API contract: https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_UpdateAgentRuntime.html
"""
import argparse
import copy
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT, REGION = "207423186978", "eu-central-1"
ROLES = ("visualize", "optimize", "operate", "coordinator")
ENTRY = b"from costlens.agent.cloud_runtime import main\nmain()\n"
MAX_ARCHIVE = 100 * 1024 * 1024
MAX_EXPANDED = 500 * 1024 * 1024
READ_ONLY_FIELDS = {"agentRuntimeArn", "agentRuntimeName", "agentRuntimeVersion", "createdAt",
                    "lastUpdatedAt", "status", "failureReason", "workloadIdentityDetails", "ResponseMetadata"}


def digest(body):
    return hashlib.sha256(body).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def private_json(path, value):
    """Atomic private state; never print runtime environments or failure payloads."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as output:
        json.dump(value, output, indent=2, default=str)
        output.write("\n")
    temporary.replace(path)
    path.chmod(0o600)


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "nt":
        # chmod on Windows only changes the read-only bit, not the access list.
        identity = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True)
        sid = next(csv.reader(io.StringIO(identity.strip())))[1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise ValueError("Could not establish the backup owner's Windows identity.")
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", "*"+sid+":(OI)(CI)F"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    else:
        path.chmod(0o700)


def safe_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or "\\" in name or any(v in ("..", ".") for v in path.parts):
        raise ValueError("Unsafe archive member.")
    return name


def build_archive(repo, revision, dependencies):
    """Return immutable commit ID and deterministic runtime bytes, ignoring worktree files."""
    repo = Path(repo)
    commit = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"], cwd=repo).decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError("A committed Git revision is required.")
    source = subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", commit, "costlens"], cwd=repo)
    if len(source) > MAX_EXPANDED or len(dependencies) > MAX_ARCHIVE:
        raise ValueError("Runtime input exceeds package limits.")
    members = {}
    with zipfile.ZipFile(io.BytesIO(dependencies)) as archive:
        if sum(v.file_size for v in archive.infolist()) > MAX_EXPANDED:
            raise ValueError("Dependency archive exceeds expanded size limit.")
        for info in archive.infolist():
            name = safe_name(info.filename)
            if info.is_dir() or name.startswith("costlens/") or name == "cloud_entry.py" or "__pycache__" in PurePosixPath(name).parts or name.endswith(".pyc"):
                continue
            if name in members or (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("Duplicate or symbolic dependency member.")
            members[name] = archive.read(info)
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as archive:
        for info in archive:
            name = safe_name(info.name)
            if info.isdir():
                continue
            if not info.isfile():
                raise ValueError("Runtime source must contain regular files only.")
            if name.startswith("costlens/") and name.endswith(".py") and "__pycache__" not in PurePosixPath(name).parts:
                members[name] = archive.extractfile(info).read()
    if "costlens/agent/cloud_runtime.py" not in members:
        raise ValueError("Commit does not contain the agent runtime entry point.")
    members["cloud_entry.py"] = ENTRY
    if sum(map(len, members.values())) > MAX_EXPANDED:
        raise ValueError("Runtime exceeds expanded size limit.")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, body in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body)
    body = output.getvalue()
    if len(body) > MAX_ARCHIVE:
        raise ValueError("Runtime archive exceeds package limit.")
    return commit, body


def release_path(path):
    path = Path(path).resolve()
    if not path.is_relative_to((ROOT / "var").resolve()):
        raise ValueError("Release state must stay inside ignored var/.")
    return path


def package(revision):
    dependencies = (ROOT / "var/module-runtime.zip").read_bytes()
    commit, body = build_archive(ROOT, revision, dependencies)
    modules = read_json(ROOT / "var/module-agents-deployment.json")
    pilot = read_json(ROOT / "var/scoped-pilot-deployment.json")
    if any(v.get("account") != ACCOUNT or v.get("region") != REGION for v in (modules, pilot)):
        raise ValueError("Pilot account or region does not match.")
    if set(modules.get("runtimes", {})) != set(ROLES):
        raise ValueError("Exactly the four existing module runtimes must be registered.")
    ids = {role: modules["runtimes"][role]["id"] for role in ROLES}
    if len(set(ids.values())) != 4 or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}-[A-Za-z0-9]{10}", v) for v in ids.values()):
        raise ValueError("Invalid registered runtime IDs.")
    bucket = pilot["results_bucket"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        raise ValueError("Invalid existing artifact bucket.")
    sha = digest(body)
    folder = release_path(ROOT / "var" / ("runtime-code-" + commit[:12] + "-" + sha[:12]))
    private_directory(folder)
    manifest = dict(schema_version=1, commit=commit, archive_sha256=sha, dependencies_sha256=digest(dependencies),
                    account=ACCOUNT, region=REGION, bucket=bucket, key="artifacts/runtime-code-"+sha+".zip", runtimes=ids)
    if (folder / "manifest.json").exists():
        if read_json(folder / "manifest.json") != manifest or digest((folder / "runtime.zip").read_bytes()) != sha:
            raise ValueError("An existing release directory does not match this package.")
    else:
        (folder / "runtime.zip").write_bytes(body)
        private_json(folder / "manifest.json", manifest)
    print(json.dumps({"release_dir": str(folder), "commit": commit, "archive_sha256": sha}))
    return folder


def project(value, shape):
    """Preserve every supported update field, excluding response-only nested metadata."""
    if shape.type_name == "structure":
        return {k: project(v, shape.members[k]) for k, v in value.items() if k in shape.members}
    if shape.type_name == "list":
        return [project(v, shape.member) for v in value]
    if shape.type_name == "map":
        return {k: project(v, shape.value) for k, v in value.items()}
    return copy.deepcopy(value)


def configuration(current, model):
    unknown = set(current) - set(model.members) - READ_ONLY_FIELDS
    if unknown:
        raise ValueError("Runtime has configuration this SDK cannot preserve: " + ", ".join(sorted(unknown)))
    return {key: project(current[key], shape) for key, shape in model.members.items()
            if key in current and key != "clientToken"}


def validate_runtime(current, role, runtime_id, bucket):
    if current.get("agentRuntimeId") != runtime_id or current.get("agentRuntimeArn") != f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:runtime/{runtime_id}":
        raise ValueError("Runtime identity does not match the registered pilot.")
    if current.get("status") != "READY" or current.get("environmentVariables", {}).get("COSTLENS_AGENT_ROLE") != role:
        raise ValueError("Runtime is not ready or its specialist role differs.")
    artifact = current.get("agentRuntimeArtifact", {})
    code = artifact.get("codeConfiguration", {})
    if set(artifact) != {"codeConfiguration"} or code.get("runtime") != "PYTHON_3_12" or code.get("entryPoint") != ["cloud_entry.py"] or code.get("code", {}).get("s3", {}).get("bucket") != bucket:
        raise ValueError("Runtime artifact is outside this updater's existing Python deployment shape.")
    if not current.get("roleArn", "").startswith(f"arn:aws:iam::{ACCOUNT}:role/"):
        raise ValueError("Runtime execution role is outside the pilot account.")


def wait_ready(core, runtime_id, version, timeout=600):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = core.get_agent_runtime(agentRuntimeId=runtime_id)
        if current.get("agentRuntimeVersion") != version:
            raise RuntimeError("Runtime version changed during release; inspect the saved release state.")
        if current["status"] == "READY":
            return current
        if current["status"] not in ("UPDATING", "CREATING"):
            raise RuntimeError("Runtime update failed; private backups are retained.")
        time.sleep(4)
    raise TimeoutError("Runtime update is still pending; rerun apply using this release directory.")


def apply(folder, profile):
    import boto3
    from botocore.config import Config
    from botocore.validate import validate_parameters
    folder = release_path(folder)
    private_directory(folder)
    manifest = read_json(folder / "manifest.json")
    body = (folder / "runtime.zip").read_bytes()
    if manifest["account"] != ACCOUNT or manifest["region"] != REGION or digest(body) != manifest["archive_sha256"] or set(manifest["runtimes"]) != set(ROLES):
        raise ValueError("Release manifest or archive is invalid.")
    modules = read_json(ROOT / "var/module-agents-deployment.json")
    pilot = read_json(ROOT / "var/scoped-pilot-deployment.json")
    if (manifest["bucket"] != pilot["results_bucket"]
            or manifest["key"] != "artifacts/runtime-code-"+digest(body)+".zip"
            or manifest["runtimes"] != {role: modules["runtimes"][role]["id"] for role in ROLES}
            or not re.fullmatch(r"[0-9a-f]{40,64}", manifest["commit"])):
        raise ValueError("Release targets differ from the registered pilot.")
    session = boto3.Session(profile_name=profile, region_name=REGION)
    if session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
        raise ValueError("Wrong AWS account.")
    core = session.client("bedrock-agentcore-control", config=Config(connect_timeout=5, read_timeout=90, retries={"max_attempts": 0}))
    model = core.meta.service_model.operation_model("UpdateAgentRuntime").input_shape
    state_path = folder / "state.json"
    state = read_json(state_path) if state_path.exists() else {"runtimes": {}}
    if "s3" in state and (state["s3"].get("bucket") != manifest["bucket"]
            or state["s3"].get("prefix") != manifest["key"] or not state["s3"].get("versionId")):
        raise ValueError("Saved artifact does not match this release.")
    # Capture all four configurations before the first write to AWS.
    for role in ROLES:
        if role in state["runtimes"]:
            continue
        current = core.get_agent_runtime(agentRuntimeId=manifest["runtimes"][role])
        validate_runtime(current, role, manifest["runtimes"][role], manifest["bucket"])
        arguments = configuration(current, model)
        validate_parameters(arguments, model)
        private_json(folder / (role + "-before.json"), current)
        state["runtimes"][role] = {"before_version": current["agentRuntimeVersion"], "status": "prepared"}
        private_json(state_path, state)
    if "s3" not in state:
        uploaded = session.client("s3").put_object(Bucket=manifest["bucket"], Key=manifest["key"], Body=body,
                    ExpectedBucketOwner=ACCOUNT, ServerSideEncryption="AES256")
        version = uploaded.get("VersionId")
        if not version or version == "null":
            raise ValueError("The existing artifact bucket must provide a versioned object.")
        state["s3"] = dict(bucket=manifest["bucket"], prefix=manifest["key"], versionId=version)
        private_json(state_path, state)
    for role in ROLES:
        entry = state["runtimes"][role]
        previous = read_json(folder / (role + "-before.json"))
        arguments = configuration(previous, model)
        arguments["agentRuntimeArtifact"]["codeConfiguration"]["code"]["s3"] = state["s3"]
        token = digest(json.dumps([manifest["commit"], manifest["archive_sha256"], role, entry["before_version"], state["s3"]], sort_keys=True).encode())
        arguments["clientToken"] = token
        validate_parameters(arguments, model)
        current = core.get_agent_runtime(agentRuntimeId=manifest["runtimes"][role])
        expected = {k: v for k, v in arguments.items() if k != "clientToken"}
        if configuration(current, model) == expected:
            result = wait_ready(core, current["agentRuntimeId"], current["agentRuntimeVersion"])
        else:
            if entry.get("status") == "ready" or current["agentRuntimeVersion"] != entry["before_version"] or configuration(current, model) != configuration(previous, model):
                raise RuntimeError("Runtime configuration drifted; no update was sent. Inspect private release backups.")
            validate_runtime(current, role, manifest["runtimes"][role], manifest["bucket"])
            entry["status"] = "submitting"
            private_json(state_path, state)
            response = core.update_agent_runtime(**arguments)
            entry.update(status="updating", version=response["agentRuntimeVersion"])
            private_json(state_path, state)
            result = wait_ready(core, current["agentRuntimeId"], response["agentRuntimeVersion"])
        if configuration(result, model) != expected:
            raise RuntimeError("Runtime settings changed unexpectedly; inspect private release backups.")
        entry.update(status="ready", version=result["agentRuntimeVersion"])
        private_json(state_path, state)
        print(json.dumps({"role": role, "status": "READY", "version": entry["version"], "commit": manifest["commit"]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    local = commands.add_parser("package", help="Local only: package an explicit committed revision")
    local.add_argument("--revision", required=True)
    deploy = commands.add_parser("apply", help="Upload and update only the four registered runtimes")
    deploy.add_argument("--release-dir", required=True)
    deploy.add_argument("--profile", default="costlens-demo")
    args = parser.parse_args()
    if args.command == "package":
        package(args.revision)
    else:
        apply(args.release_dir, args.profile)


if __name__ == "__main__":
    main()
