"""Release an explicit Git commit to the existing CostLens pilot application.

No IAM, AgentCore, Lambda, source, feature or worker configuration is changed.
Prepare uploads committed source; build and deploy are separate SSM commands.
Every command requires the same full commit SHA. Inspect/status never deploy.
"""
import argparse
import base64
import hashlib
import inspect
import io
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import tarfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT, REGION, STACK = "207423186978", "eu-central-1", "costlens-demo"
BUCKET = "costlens-scoped-pilot-207423186978"
MAX_ARCHIVE = 50_000_000


def archive_commit(root, commit):
    """Git's committed blobs only: never include dirty/untracked application files."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Provide the explicit full, lowercase Git commit SHA.")
    resolved = subprocess.run(["git", "rev-parse", "--verify", commit+"^{commit}"], cwd=root,
                              check=True, capture_output=True, timeout=30).stdout.decode().strip()
    if resolved != commit:
        raise ValueError("The requested object is not the exact Git commit.")
    archive = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", commit, "Dockerfile.cloud", "costlens"],
                             cwd=root, check=True, capture_output=True, timeout=90).stdout
    if not 0 < len(archive) <= MAX_ARCHIVE:
        raise ValueError("Committed application archive exceeds the release size limit.")
    assets, found, size = {}, set(), 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
        members = source.getmembers()
        if len(members) > 5000:
            raise ValueError("Committed application contains too many files.")
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isdir() or member.isfile()):
                raise ValueError("Release archives must contain only ordinary application files/directories.")
            if not (member.name == "Dockerfile.cloud" or member.name == "costlens" or member.name.startswith("costlens/")):
                raise ValueError("Unexpected committed application path.")
            if member.isfile():
                found.add(member.name)
                size += member.size
                if size > MAX_ARCHIVE:
                    raise ValueError("Expanded source exceeds the release size limit.")
                if member.name == "costlens/web/index.html" or (path.parent.as_posix() == "costlens/web" and path.suffix in (".css", ".js")):
                    if member.size > 2_000_000 or len(assets) >= 100:
                        raise ValueError("Static asset verification exceeds the bounded release limit.")
                    route = "/" if path.name == "index.html" else "/static/"+path.name
                    assets[route] = hashlib.sha256(source.extractfile(member).read()).hexdigest()
    if not {"Dockerfile.cloud", "costlens/server.py", "costlens/web/index.html"} <= found:
        raise ValueError("The commit lacks the cloud application build files.")
    return archive, assets


def container_spec(original, image):
    """Keep the inspected create configuration verbatim, replacing only the image.

    This helper intentionally supports the existing bind-mounted bridge-network
    pilot, not arbitrary Docker installations. Reject unsupported configurations
    before stopping anything. Docker API v1.41 accepts Config plus HostConfig.
    """
    import copy
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("A resolved immutable image ID is required.")
    host = original["HostConfig"]
    if host.get("AutoRemove") or host.get("NetworkMode") not in ("default", "bridge"):
        raise ValueError("This release requires retained bridge-network containers.")
    if host.get("VolumesFrom") or host.get("Links") or host.get("ContainerIDFile"):
        raise ValueError("Linked containers and container ID files need a separately reviewed release.")
    if set(original.get("NetworkSettings", {}).get("Networks", {}))-{"bridge"}:
        raise ValueError("Custom network attachments need a separately reviewed release.")
    mounts = original.get("Mounts", [])
    if not any(m.get("Type") == "bind" and m.get("Source") == "/data" and m.get("Destination") == "/data"
               and m.get("RW") is True for m in mounts):
        raise ValueError("The existing writable /data bind mount is required.")
    if any(m.get("Type") == "volume" for m in mounts):
        raise ValueError("Docker-managed volumes require a separately reviewed release.")
    config = copy.deepcopy(original["Config"])
    if not isinstance(config.get("Env"), list) or any(not isinstance(v, str) for v in config["Env"]):
        raise ValueError("The original environment could not be preserved.")
    config["Image"] = image
    config["HostConfig"] = copy.deepcopy(host)
    return config


def equivalent_container_configuration(before, after, image):
    """Allow only Docker's observed null-to-false OOM-killer default.

    Docker enables the OOM killer by default. The existing pilot's inspect
    response uses null; creating its identical HostConfig reports false. True
    remains materially different. Do not normalize environment, labels, resource
    limits or any other settings merely to pass a release check.
    """
    expected, actual = container_spec(before, image), container_spec(after, image)
    for spec in (expected, actual):
        value = spec["HostConfig"].get("OomKillDisable")
        if value is None:
            spec["HostConfig"]["OomKillDisable"] = False
        elif type(value) is not bool:
            return False
    return expected == actual


# Executed on the existing Linux host only. Container secrets stay in private
# local files/memory; no inspect/env/provider-error body is printed into SSM logs.
HOST_DRIVER = r'''
import copy, hashlib, http.client, json, os, re, socket, sqlite3, sys, time
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

class Docker(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/var/run/docker.sock')

def docker(method, path, body=None, missing=False):
    connection = Docker('localhost', timeout=120)
    try:
        connection.request(method, '/v1.41'+path,
            body=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        data = response.read(2_000_001)
        if missing and response.status == 404:
            return None
        if response.status not in (200, 201, 204, 304) or len(data) > 2_000_000:
            raise RuntimeError('Docker operation did not succeed')
        return json.loads(data) if data else None
    finally:
        connection.close()

def info(name, missing=False):
    return docker('GET', '/containers/'+quote(name, safe='')+'/json', missing=missing)

def control(action, identity, query=''):
    return docker('POST', '/containers/'+identity+'/'+action+query)

def private_json(path, body):
    temporary = path.with_suffix(path.suffix+'.new')
    with open(temporary, 'w', encoding='utf-8') as target:
        os.chmod(temporary, 0o600)
        json.dump(body, target, sort_keys=True)
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, path)

def public_info(name):
    row = info(name, missing=True)
    if row is None:
        return {'name': name, 'present': False}
    env = dict(v.split('=', 1) for v in row['Config']['Env'] if '=' in v)
    return {'name': name, 'present': True, 'image_id': row['Image'],
        'running': row['State']['Running'], 'pid_present': row['State'].get('Pid', 0) > 0,
        'health': row['State'].get('Health', {}).get('Status', 'not-configured'),
        'restart_count': row.get('RestartCount', 0),
        'workflow_enabled': env.get('COSTLENS_WORKFLOW_ENABLED') == 'true',
        'backend': env.get('COSTLENS_BACKEND', 'local'),
        'data_mount': any(m.get('Source') == '/data' and m.get('Destination') == '/data' for m in row['Mounts'])}

def application_hosts(environment):
    hosts = [v.strip() for v in environment.get('COSTLENS_ALLOWED_HOSTS', '').split(',') if v.strip()]
    if not hosts or any(not re.fullmatch(r'[a-zA-Z0-9.-]{1,253}', h) for h in hosts):
        raise RuntimeError('No valid existing application host is configured')
    return hosts

def require_auth(environment):
    application_hosts(environment)
    if environment.get('COSTLENS_BEHIND_AUTH_PROXY') != 'true':
        raise RuntimeError('The existing authenticated proxy configuration is required')
    for key in ('COSTLENS_ALB_ARN', 'COSTLENS_OIDC_CLIENT', 'COSTLENS_OIDC_ISSUER', 'COSTLENS_ACCESS_POLICY'):
        if not environment.get(key):
            raise RuntimeError('The existing signed authentication configuration is incomplete')
    if (not environment['COSTLENS_ALB_ARN'].startswith('arn:aws:elasticloadbalancing:eu-central-1:207423186978:loadbalancer/app/')
            or not environment['COSTLENS_OIDC_ISSUER'].startswith('https://cognito-idp.eu-central-1.amazonaws.com/')
            or not isinstance(json.loads(environment['COSTLENS_ACCESS_POLICY']), dict)):
        raise RuntimeError('The signed authentication configuration differs from the pilot')

def verify_http(environment, assets):
    hosts = application_hosts(environment)
    headers = {'Host': hosts[0], 'x-amzn-oidc-identity': 'deployment-check'}
    deadline = time.monotonic()+90
    while True:
        try:
            with urlopen('http://127.0.0.1:8765/healthz', timeout=3) as response:
                if response.status == 200:
                    break
        except (HTTPError, URLError, OSError):
            pass
        if time.monotonic() > deadline:
            raise RuntimeError('Application health did not become ready')
        time.sleep(2)
    for route, expected in assets.items():
        with urlopen(Request('http://127.0.0.1:8765'+route, headers=headers), timeout=8) as response:
            body = response.read(2_000_001)
        if hashlib.sha256(body).hexdigest() != expected:
            raise RuntimeError('A served application asset differs from the selected commit')
    if environment.get('COSTLENS_WORKFLOW_ENABLED') == 'true':
        try:
            with urlopen(Request('http://127.0.0.1:8765/api/workflow/overview', headers=headers), timeout=8):
                raise RuntimeError('The workflow accepted an unsigned identity')
        except HTTPError as error:
            if error.code != 403:
                raise RuntimeError('The signed-authentication rejection check did not pass') from None

def backup_database(destination, restored):
    if destination.exists() or restored.exists():
        raise RuntimeError('The release backup path already exists; it will not be overwritten')
    source = Path('/data/costlens-demo.sqlite')
    metadata = source.stat()
    deadline = time.monotonic()+120
    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise RuntimeError('Database backup exceeded its time limit')
    with sqlite3.connect('file:'+str(source)+'?mode=ro', uri=True, timeout=15) as original:
        with sqlite3.connect(destination, timeout=15) as target:
            original.backup(target, pages=256, progress=progress, sleep=.05)
            target.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Database backup failed integrity checking')
    os.chmod(destination, 0o600)
    os.chown(destination, metadata.st_uid, metadata.st_gid)
    # Restore to a separate private file and reopen it. Never overwrite the live
    # database during this verification or automatic container rollback.
    with sqlite3.connect('file:'+str(destination)+'?mode=ro', uri=True, timeout=15) as saved:
        with sqlite3.connect(restored, timeout=15) as target:
            saved.backup(target, pages=256, progress=progress, sleep=.05)
    os.chmod(restored, 0o600)
    with sqlite3.connect('file:'+str(restored)+'?mode=ro', uri=True, timeout=15) as checked:
        checked.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        if checked.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('The restored backup failed integrity checking')

def main():
    if SETTINGS['stage'] == 'inspect':
        print(json.dumps({'stage': 'inspect', 'containers': [public_info(n) for n in ('costlens', 'costlens-workflow-worker')]}))
        return
    directory = Path(SETTINGS['directory'])
    image = (directory/'image-id.txt').read_text().strip()
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise RuntimeError('Build the selected commit before deploying')
    docker('GET', '/images/'+image+'/json')
    names = ('costlens', 'costlens-workflow-worker')
    originals = [info(n) for n in names]
    finished = directory/'deployed.json'
    if finished.exists():
        receipt = json.loads(finished.read_text())
        if all(r['Image'] == image and r['State']['Running'] for r in originals):
            print(json.dumps({'stage': 'deploy', 'status': 'already-deployed', 'release': SETTINGS['release'], 'image_id': image}))
            return
        raise RuntimeError('This release was deployed previously but the active containers differ; inspect before retrying')
    started = directory/'deploy-started.json'
    if started.exists():
        raise RuntimeError('An earlier release attempt exists; inspect its rollback receipt instead of repeating it')
    specs = [container_spec(row, image) for row in originals]
    if not all(row['State']['Running'] for row in originals):
        raise RuntimeError('The current application and worker must both be running before release')
    environments = [dict(v.split('=', 1) for v in row['Config']['Env'] if '=' in v) for row in originals]
    if environments[0].get('COSTLENS_BACKEND') != 'cloud':
        raise RuntimeError('This helper is limited to the existing cloud-connected pilot')
    require_auth(environments[0])
    if originals[0]['Image'] != originals[1]['Image']:
        raise RuntimeError('The current application and worker versions differ; reconcile before release')
    config_path = Path('/data/workflow-config.json')
    worker_config = config_path.read_bytes()
    json.loads(worker_config)  # Validate only; never rewrite settings or registrations.
    rollback_names = [name+'-before-'+SETTINGS['release'] for name in names]
    candidate_names = [name+'-candidate-'+SETTINGS['release'] for name in names]
    failed_names = [name+'-failed-'+SETTINGS['release'] for name in names]
    for name in rollback_names+candidate_names+failed_names:
        if info(name, missing=True) is not None:
            raise RuntimeError('A retained release container name is already in use')
    backup = Path('/data/costlens-backup-'+SETTINGS['release']+'.sqlite')
    for index, original in enumerate(originals):
        private_json(directory/('previous-'+str(index)+'.json'), original)
    private_json(started, {'release': SETTINGS['release'], 'image_id': image,
        'original_ids': [r['Id'] for r in originals], 'rollback_names': rollback_names,
        'database_backup': str(backup), 'worker_config_sha256': hashlib.sha256(worker_config).hexdigest()})
    candidates, rollback_errors = [], []
    try:
        # Validate creation before disturbing either running container.
        for name, spec in zip(candidate_names, specs):
            candidates.append(docker('POST', '/containers/create?name='+quote(name, safe=''), spec)['Id'])
        for before, identity in zip(originals, candidates):
            if not equivalent_container_configuration(before, info(identity), image):
                raise RuntimeError('Docker changed the candidate configuration; originals remain available')
        for original in reversed(originals):
            control('stop', original['Id'], '?t=30')
        backup_database(backup, directory/'restore-check.sqlite')
        for original, name in zip(originals, rollback_names):
            control('rename', original['Id'], '?name='+quote(name, safe=''))
        for identity, name in zip(candidates, names):
            control('rename', identity, '?name='+quote(name, safe=''))
        control('start', candidates[0])
        verify_http(environments[0], SETTINGS['assets'])
        if config_path.read_bytes() != worker_config:
            raise RuntimeError('Worker configuration changed during release')
        control('start', candidates[1])
        initial = info(candidates[1])
        for _ in range(3):
            time.sleep(5)
            current = info(candidates[1])
            if (not current['State']['Running'] or current['State'].get('Pid', 0) <= 0
                    or current.get('RestartCount', 0) != initial.get('RestartCount', 0)):
                raise RuntimeError('The persistent worker did not remain running')
        for before, identity in zip(originals, candidates):
            after = info(identity)
            if not equivalent_container_configuration(before, after, image):
                raise RuntimeError('Container configuration changed unexpectedly')
        private_json(finished, {'release': SETTINGS['release'], 'image_id': image,
            'rollback_names': rollback_names, 'database_backup': str(backup),
            'assets_verified': len(SETTINGS['assets']), 'worker_process_verified': True, 'backup_restore_verified': True})
        print(json.dumps({'stage': 'deploy', 'status': 'deployed', 'image_id': image,
            'rollback_containers': rollback_names, 'database_backup': str(backup),
            'assets_verified': len(SETTINGS['assets']), 'worker_process_verified': True, 'backup_restore_verified': True}))
    except BaseException as failure:
        # Preserve failed candidates and the database for diagnosis. A database
        # restore is deliberately not automatic: it could discard new user work.
        for identity, name in zip(candidates, failed_names):
            try:
                control('stop', identity, '?t=30')
                control('rename', identity, '?name='+quote(name, safe=''))
            except Exception:
                rollback_errors.append('candidate')
        for original, name in zip(originals, names):
            try:
                if info(original['Id'])['Name'] != '/'+name:
                    control('rename', original['Id'], '?name='+quote(name, safe=''))
                control('start', original['Id'])
            except Exception:
                rollback_errors.append('original')
        private_json(directory/'rollback.json', {'release': SETTINGS['release'],
            'restored_containers': not rollback_errors, 'database_backup': str(backup),
            'database_restored': False, 'manual_attention_required': bool(rollback_errors),
            'failure': str(failure) if type(failure) is RuntimeError else type(failure).__name__})
        print(json.dumps({'stage': 'deploy', 'status': 'failed', 'rollback_containers_restored': not rollback_errors,
                          'database_restored': False, 'manual_attention_required': bool(rollback_errors)}))
        raise

try:
    main()
except BaseException as error:
    print(json.dumps({'stage': SETTINGS['stage'], 'status': 'failed', 'error_type': type(error).__name__,
                      'detail': str(error) if type(error) is RuntimeError else 'Release stopped. Inspect the private host release records; no secrets are included here.'}))
    sys.exit(1)
'''


def host_program(state, stage):
    settings = {k: state[k] for k in ("release", "directory", "assets")}
    settings["stage"] = stage
    source = ("import re\nSETTINGS = "+repr(settings)+"\n"+inspect.getsource(container_spec)+"\n"
              +inspect.getsource(equivalent_container_configuration)+"\n"+HOST_DRIVER)
    if len(source.encode()) > 24_000:
        raise ValueError("Release verification script exceeds its bounded SSM payload.")
    return "set -euo pipefail\nexec 9>/var/lock/costlens-application-release.lock\nflock -n 9\npython3 - <<'COSTLENS_RELEASE'\n"+source+"\nCOSTLENS_RELEASE\n"


def build_program(state):
    directory, image, key, digest = (shlex.quote(state[k]) for k in ("directory", "image", "source_key", "source_sha256"))
    return f"""set -euo pipefail
exec 9>/var/lock/costlens-application-release.lock
flock -n 9
DIR={directory}
install -d -m 700 "$DIR"
trap 'printf "Application build failed; inspect the private host build log.\\n"' ERR
if test -f "$DIR/image-id.txt"; then
  docker image inspect "$(cat "$DIR/image-id.txt")" --format '{{{{.Id}}}}'
  exit 0
fi
aws s3api get-object --bucket {BUCKET} --key {key} --expected-bucket-owner {ACCOUNT} --region {REGION} "$DIR/source.tar" >"$DIR/download.log" 2>&1
printf '%s  %s\\n' {digest} "$DIR/source.tar" | sha256sum -c - >/dev/null
install -d -m 700 "$DIR/source"
tar -xf "$DIR/source.tar" -C "$DIR/source"
docker build --build-arg ENABLE_OBSERVABILITY=true -f "$DIR/source/Dockerfile.cloud" -t {image} "$DIR/source" >"$DIR/build.log" 2>&1
docker image inspect {image} --format '{{{{.Id}}}}' > "$DIR/image-id.txt"
chmod 600 "$DIR/image-id.txt" "$DIR/build.log" "$DIR/download.log"
printf 'Application image built: '
cat "$DIR/image-id.txt"
"""


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(state, indent=2)+"\n", encoding="utf-8")
    temporary.replace(path)


class Release:
    def __init__(self, commit, profile="costlens-demo", *, root=ROOT, session=None):
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("An explicit full Git commit SHA is required.")
        self.root, self.commit = Path(root), commit
        self.path = self.root/"var"/("application-release-"+commit+".json")
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {}
        if session is None:
            import boto3
            session = boto3.Session(profile_name=profile, region_name=REGION)
        self.session = session
        if session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
            raise ValueError("This release helper is restricted to the existing CostLens pilot account.")
        stacks = session.client("cloudformation").describe_stacks(StackName=STACK)["Stacks"]
        outputs = {v["OutputKey"]: v["OutputValue"] for v in stacks[0]["Outputs"]}
        self.instance = outputs["ServerId"]
        if not re.fullmatch(r"i-[0-9a-f]{8,17}", self.instance):
            raise ValueError("The existing stack did not provide a valid server ID.")
        if self.state and any(self.state.get(k) != v for k, v in {
                "commit": commit, "account": ACCOUNT, "region": REGION, "instance_id": self.instance}.items()):
            raise ValueError("The saved release belongs to a different commit or deployment target.")

    def prepare(self):
        archive, assets = archive_commit(self.root, self.commit)
        digest = hashlib.sha256(archive).hexdigest()
        release = self.commit[:12]+"-"+digest[:12]
        key = f"artifacts/workflow-application-{self.commit}-{digest[:20]}.tar"
        if self.state.get("source_sha256") and self.state["source_sha256"] != digest:
            raise ValueError("The saved release archive differs from the selected Git commit.")
        s3 = self.session.client("s3")
        try:
            previous = s3.head_object(Bucket=BUCKET, Key=key, ExpectedBucketOwner=ACCOUNT)
        except Exception as error:
            code = getattr(error, "response", {}).get("Error", {}).get("Code")
            if code not in ("404", "NoSuchKey", "NotFound"):
                raise
            s3.put_object(Bucket=BUCKET, Key=key, Body=archive, ExpectedBucketOwner=ACCOUNT,
                          ServerSideEncryption="AES256", Metadata={"sha256": digest, "git-commit": self.commit})
        else:
            if previous.get("Metadata", {}).get("sha256") != digest or previous.get("ContentLength") != len(archive):
                raise ValueError("The existing release object differs; it will not be overwritten.")
        self.state.update(commit=self.commit, account=ACCOUNT, region=REGION, instance_id=self.instance,
            source_key=key, source_sha256=digest, source_bytes=len(archive), assets=assets, release=release,
            directory="/var/lib/costlens-deployments/application-"+release,
            image=f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/costlens:application-{release}")
        save(self.path, self.state)
        print(json.dumps({"stage": "prepare", "commit": self.commit, "source_sha256": digest,
                          "image": self.state["image"], "state_file": str(self.path)}))

    def command(self, stage, script, timeout):
        ssm = self.session.client("ssm")
        prior = self.state.get("commands", {}).get(stage)
        if prior:
            try:
                result = ssm.get_command_invocation(CommandId=prior, InstanceId=self.instance)
            except Exception as error:
                if getattr(error, "response", {}).get("Error", {}).get("Code") == "InvocationDoesNotExist":
                    print(json.dumps({"stage": stage, "command_id": prior, "status": "awaiting-invocation"}))
                    return
                raise
            if result["Status"] in ("Pending", "InProgress", "Delayed", "Success"):
                print(json.dumps({"stage": stage, "command_id": prior, "status": result["Status"]}))
                return
            raise ValueError("The earlier stage failed. Inspect its retained host records before submitting another attempt.")
        response = ssm.send_command(InstanceIds=[self.instance], DocumentName="AWS-RunShellScript",
            Parameters={"commands": [script], "executionTimeout": [str(timeout)]}, TimeoutSeconds=timeout,
            Comment=f"CostLens application {stage}: commit {self.commit[:12]}; preserve settings and data")
        identity = response["Command"]["CommandId"]
        self.state.setdefault("commands", {})[stage] = identity
        self.state["last_stage"] = stage
        save(self.path, self.state)
        print(json.dumps({"stage": stage, "command_id": identity, "instance_id": self.instance}))

    def inspect(self):
        # Inspect does not require source preparation and has no environment output.
        minimal = dict(release="inspect", directory="", assets={})
        self.state.setdefault("commit", self.commit)
        self.state.update(account=ACCOUNT, region=REGION, instance_id=self.instance)
        self.command("inspect", host_program(minimal, "inspect"), 120)

    def build(self):
        self.require_prepared()
        self.command("build", build_program(self.state), 1800)

    def deploy(self):
        self.require_prepared()
        command = self.state.get("commands", {}).get("build")
        if not command or self.session.client("ssm").get_command_invocation(CommandId=command, InstanceId=self.instance)["Status"] != "Success":
            raise ValueError("The selected commit must finish building successfully before deployment.")
        self.command("deploy", host_program(self.state, "deploy"), 900)

    def require_prepared(self):
        if not self.state.get("source_sha256"):
            raise ValueError("Prepare the selected Git commit first.")

    def status(self, stage=None):
        stage = stage or self.state.get("last_stage")
        identity = self.state.get("commands", {}).get(stage)
        if not identity:
            raise ValueError("No command was submitted for this stage.")
        try:
            response = self.session.client("ssm").get_command_invocation(CommandId=identity, InstanceId=self.instance)
        except Exception as error:
            if getattr(error, "response", {}).get("Error", {}).get("Code") == "InvocationDoesNotExist":
                print(json.dumps({"stage": stage, "command_id": identity, "status": "awaiting-invocation"}))
                return
            raise
        print(json.dumps({"stage": stage, "command_id": identity, "status": response["Status"],
            "response_code": response.get("ResponseCode"), "output": response.get("StandardOutputContent", "")[-6000:]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("prepare", "build", "deploy", "status", "inspect"))
    parser.add_argument("--commit", required=True, help="Full immutable Git commit SHA; the working tree is never packaged")
    parser.add_argument("--profile", default="costlens-demo")
    parser.add_argument("--for-stage", choices=("build", "deploy", "inspect"), help="Stage to inspect with status")
    args = parser.parse_args()
    release = Release(args.commit, args.profile)
    if args.stage == "status":
        release.status(args.for_stage)
    else:
        if args.for_stage:
            parser.error("--for-stage is only valid with status")
        getattr(release, args.stage)()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # SDK errors can contain sensitive provider details. Never print them.
        print(json.dumps({"status": "failed", "error_type": type(error).__name__,
                          "detail": str(error) if isinstance(error, ValueError) else "Release command failed; check profile access and retained release records."}))
        raise SystemExit(1) from None
