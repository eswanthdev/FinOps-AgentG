"""Operator CLI for the single-host worker, backups and sanitized plan previews."""
import json
import os
import time
from pathlib import Path

from . import api, storage, worker, savings, tools, governance, resources, normalization, collectors, reconciliation, onboarding, discovery, stages
from .access import AccessContext, CURRENT
from ..ingest.native import SourceRegistration, RegisteredS3Source, ingest_registered
from ..store import connect, transaction


def context():
    return AccessContext("workflow-worker", os.environ.get("COSTLENS_WORKSPACE_ID", "local"), "administrator", unrestricted=True)


def run(db, config_path, once=False):
    from ..agent.telemetry import configure_aws_export
    configure_aws_export()
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    if set(config)-{"sources", "publication", "evidence_imports", "collectors", "reconciliations", "backup_directory"}:
        raise ValueError("Unknown worker configuration fields.")
    registrations = [SourceRegistration(**{**s, "accounts": tuple(s["accounts"])}) for s in config.get("sources", [])]
    static_registrations = list(registrations)
    registry = {r.id: r for r in registrations}
    if len(registry) != len(registrations):
        raise ValueError("Duplicate source registration.")
    conn, access = connect(db), context()
    token = CURRENT.set(access)
    session = None
    def sdk():
        nonlocal session
        if session is None:
            import boto3
            session = boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None)
        return session
    def source_job(payload):
        registration = registry.get(payload["source_id"])
        if registration is None:
            return  # A newer activated configuration removed this source.
        source = RegisteredS3Source(registration, sdk().client("s3", region_name=registration.region))
        if registration.discovery == "compute-optimizer-jobs":
            from ..ingest.compute_exports import ComputeOptimizerSource
            source = ComputeOptimizerSource(registration, source.s3, sdk().client("compute-optimizer", region_name=registration.region))
        try:
            deliveries = list(source.list_deliveries())
            if not deliveries:
                raise ValueError("Registered source has no complete deliveries.")
            for ref in deliveries:
                ingest_registered(conn, source, ref)
            with transaction(conn):
                normalization.synchronize(conn, access)
                resources.source_status(conn, access, registration.id, True)
        except Exception:
            with transaction(conn):
                resources.source_status(conn, access, registration.id, False)
                governance.evaluate(conn, access)
            raise
        evaluate({})
    def collect_job(payload):
        request = config.get("collectors", [])[payload["index"]]
        collector = collectors.configured(sdk())
        kind = request["kind"]
        if kind == "configuration":
            evidence = collector.configuration(**request["arguments"])
            with transaction(conn):
                resources.record(conn, access, evidence)
                governance.evaluate(conn, access)
        elif kind in ("metrics", "storage_lens", "commitments"):
            evidence = getattr(collector, kind)(**request["arguments"])
            identity = storage.digest([kind, request["arguments"]])[:32]
            record_kind = "native_commitments" if kind == "commitments" else "resource_telemetry"
            with transaction(conn):
                old = storage.get(conn, record_kind, identity)
                storage.put(conn, record_kind, identity, evidence, "collector", old["version"] if old else 0)
        else:
            raise ValueError("Unknown registered collector.")
    def reconcile_job(payload):
        request = config.get("reconciliations", [])[payload["index"]]
        total = reconciliation.local_total(conn, **request)
        result = reconciliation.reconcile(sdk().client("ce", region_name="us-east-1"), local_total=total, **request)
        identity = storage.digest(request)[:32]
        with transaction(conn):
            old = storage.get(conn, "reconciliation", identity)
            storage.put(conn, "reconciliation", identity, result, "billing-reconciler", old["version"] if old else 0)
    def backup_job(payload):
        destination = Path(config["backup_directory"])/f"workflow-{payload['day']}.sqlite"
        if not destination.exists():
            storage.backup(conn, destination)
    def discovery_job(payload):
        if "architecture" not in stages():
            return
        if payload.get("workspace_id") != access.workspace_id:
            raise PermissionError("Discovery job is outside this worker's workspace.")
        # Discovery initializes its own SDK inside the recorded failure boundary.
        discovery.run_scan(conn, payload)
    def architecture_job(payload, kind):
        if "architecture" not in stages():
            return
        if payload.get("workspace_id") != access.workspace_id:
            raise PermissionError("Architecture job is outside this worker's workspace.")
        if kind == "interpretation":
            from .diagram_interpretation import run_job
            run_job(conn, payload)
        else:
            from .product_memory import publish_job
            publish_job(conn, payload)
    def evaluate(payload):
        api.synchronize(conn, access)
        from .. import cloud_app
        provider = savings.RemoteEvidence(lambda tool, **args: cloud_app.Client().invoke("workflow", tool=tool, arguments=args)) if cloud_app.enabled() else savings.LocalEvidence(conn)
        savings.refresh(conn, access, provider)
        publication = config.get("publication")
        if publication:
            for registration in registrations:
                if publication["uri"].startswith(f"s3://{registration.bucket}/{registration.prefix}"):
                    raise PermissionError("Workflow publication cannot write to customer source prefixes.")
            tools.publish(conn, access, sdk().client("s3", region_name=publication["region"]), publication["uri"], publication["account_id"])
    try:
        import_evidence(conn, access, config.get("evidence_imports", []), Path(config_path).parent)
        while True:
            registrations = onboarding.merge_registrations(conn, static_registrations)
            registry = {r.id: r for r in registrations}
            onboarding.schedule_revalidation(conn)
            if "architecture" in stages():
                discovery.schedule(conn, workspace_id=access.workspace_id)
            worker.schedule(conn, registrations)
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            slot = int(now.timestamp())//21600
            for index, _ in enumerate(config.get("collectors", [])):
                worker.enqueue(conn, "collect", {"index": index}, f"collect:{index}:{slot}")
            for index, _ in enumerate(config.get("reconciliations", [])):
                worker.enqueue(conn, "reconcile", {"index": index}, f"reconcile:{index}:{now.date()}")
            if config.get("backup_directory"):
                worker.enqueue(conn, "backup", {"day": str(now.date())}, f"backup:{now.date()}")
            processed = worker.run_once(conn, {"source": source_job, "evaluate": evaluate, "collect": collect_job, "reconcile": reconcile_job, "backup": backup_job,
                "account_discovery": discovery_job,
                "diagram_interpretation": lambda payload: architecture_job(payload, "interpretation"),
                "product_memory": lambda payload: architecture_job(payload, "memory"),
                "onboarding": lambda payload: onboarding.validate_job(conn, payload, sdk(), static_registrations, config.get("publication"))})
            if once and not processed:
                break
            if not processed:
                time.sleep(10)
    finally:
        CURRENT.reset(token)
        conn.close()


def import_evidence(conn, access, imports, root):
    """Operator-supplied evidence contracts, never accepted from model/browser writes."""
    permitted = {"price", "model_pricing", "commitment_evidence"}
    for entry in imports:
        if entry["kind"] not in permitted:
            raise ValueError("Unsupported operator evidence kind.")
        path = (root/entry["file"]).resolve()
        if not path.is_relative_to(root.resolve()) or path.stat().st_size>2_000_000:
            raise ValueError("Evidence file is outside the configuration directory or too large.")
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or len(rows)>1000:
            raise ValueError("Evidence import needs a bounded list.")
        with transaction(conn):
            for row in rows:
                if not row.get("id") or not row.get("source") or not row.get("as_of"):
                    raise ValueError("Evidence requires identity, source and observation date.")
                old = storage.get(conn, entry["kind"], row["id"])
                if old and all(old.get(k)==v for k,v in row.items() if k not in ("version", "created_at", "updated_at")):
                    continue
                storage.put(conn, entry["kind"], row["id"], row, access.user_id, old["version"] if old else 0)
