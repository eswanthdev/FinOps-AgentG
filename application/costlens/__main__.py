"""Command line: python -m costlens <command>

  ingest             ingest deliveries from a local folder into a database
  status             print data coverage and delivery outcomes
  serve              start the local web app on an existing database
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import hosting
from .ingest.governance import load_governance
from .ingest.loader import ingest_source
from .ingest.optimization import ingest_optimization
from .ingest.sources import LocalDirectorySource, SourceUnavailable
from .server import serve
from .status import data_status
from .store import connect, purge_audit, set_meta


def _ingest(db: Path, source: Path) -> list:
    conn = connect(db)
    try:
        outcomes = ingest_source(conn, LocalDirectorySource(source))
        outcomes += ingest_optimization(conn, source / "optimization")
        outcomes += load_governance(conn, source / "governance")
        set_meta(conn, "data_mode", "customer-local")
        from .budgets import evaluate
        for n in evaluate(conn):
            print(f"  budget alert: {n['budget']} {n['threshold']} -> {n['status']}")
        return outcomes
    finally:
        conn.close()


def _print_outcomes(outcomes) -> None:
    for o in outcomes:
        print(f"  {o.status:<20} {o.billing_period:<8} {o.execution_id:<16} rows={o.row_count:<6} {o.detail}")


def _run_server(db: Path, host: str, port: int, label: str) -> None:
    from . import shared_store
    if shared_store.enabled():  # the scheduled jobs purge; a web environment starts as fast as possible
        return _listen(db, host, port, label)
    conn = connect(db)
    removed = purge_audit(conn, int(os.environ.get("COSTLENS_AUDIT_RETENTION_DAYS", "90")))
    from .agent import session
    removed += session.purge(conn, int(os.environ.get("COSTLENS_CHAT_RETENTION_DAYS", session.DEFAULT_RETENTION_DAYS)))
    conn.close()
    if removed:
        print(f"Purged {removed} audit events past the retention window.")
    _listen(db, host, port, label)


def _listen(db: Path, host: str, port: int, label: str) -> None:
    if not hosting.bind_allowed(host):
        print("Refusing to bind to a non-local address: the app has no login of its own. It needs "
              "COSTLENS_BEHIND_AUTH_PROXY=true and COSTLENS_ALLOWED_HOSTS. See infrastructure/us-east-1/RUNBOOK.md.", file=sys.stderr)
        sys.exit(2)
    httpd = serve(str(db), host, port, label)
    print(f"CostLens running at http://{host}:{port}  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=hosting.log_level(), format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="costlens")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("ingest")
    i.add_argument("--source", required=True)
    i.add_argument("--db", required=True)

    native = sub.add_parser("ingest-aws-cur", help="ingest an explicitly listed local CUR CSV snapshot (no AWS access)")
    native.add_argument("--source", required=True)
    native.add_argument("--file", action="append", required=True, dest="files")
    native.add_argument("--db", required=True)
    native.add_argument("--export-name", required=True)
    native.add_argument("--execution-id", required=True)
    native.add_argument("--billing-period", required=True)
    native.add_argument("--generated-at", required=True)

    s = sub.add_parser("status")
    s.add_argument("--db", required=True)

    sv = sub.add_parser("serve")
    sv.add_argument("--db", required=True)
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)

    jb = sub.add_parser("jobs", help="scheduled work for the serverless deployment, started by the Lambda Web Adapter")
    jb.add_argument("--db", required=True)
    jb.add_argument("--port", type=int, default=8765)
    ta = sub.add_parser("teams-app", help="write the Teams app package an administrator uploads in Teams (it holds no secret)")
    ta.add_argument("--app-id", required=True)
    ta.add_argument("--site", required=True)
    ta.add_argument("--out", default="costlens-teams.zip")
    sa = sub.add_parser("slack-app", help="write the Slack app manifest to paste at api.slack.com/apps (it holds no secret)")
    sa.add_argument("--site", required=True)
    sa.add_argument("--out", default="costlens-slack-manifest.json")
    ch = sub.add_parser("chat", help="answers questions asked in Teams, from the chat queue; started by the Lambda Web Adapter")
    ch.add_argument("--db", required=True)
    ch.add_argument("--port", type=int, default=8765)

    preview = sub.add_parser("plan-review", help="review Terraform JSON without executing Terraform")
    preview.add_argument("--file", required=True)
    preview.add_argument("--rates", help="dated configuration price evidence JSON")
    preview.add_argument("--aws-prices", action="store_true", help="read public AWS price evidence using the configured profile")
    preview.add_argument("--profile")
    preview.add_argument("--region", required=True)
    preview.add_argument("--hours", default="730")
    backup = sub.add_parser("backup", help="create and integrity-check a new SQLite backup")
    backup.add_argument("--db", required=True)
    backup.add_argument("--out", required=True)
    worker_cmd = sub.add_parser("workflow-worker", help="run registered refresh/evaluation jobs on the existing host")
    worker_cmd.add_argument("--db", required=True)
    worker_cmd.add_argument("--config", required=True)
    worker_cmd.add_argument("--once", action="store_true")
    a = p.parse_args(argv)
    if a.cmd == "plan-review":
        from .workflow.plan_review import review
        if Path(a.file).stat().st_size>5_000_000 or a.rates and Path(a.rates).stat().st_size>2_000_000:
            p.error("Plan or pricing evidence exceeds the input limit")
        plan = json.loads(Path(a.file).read_text(encoding="utf-8"))
        rates = json.loads(Path(a.rates).read_text(encoding="utf-8")) if a.rates else []
        warnings = []
        if a.aws_prices:
            from .workflow.pricing import PriceEvidence
            import boto3
            rates, warnings = PriceEvidence(boto3.Session(profile_name=a.profile).client("pricing", region_name="us-east-1")).for_plan(plan, a.region)
        result = review(plan, region=a.region, hours=a.hours, rates=rates)
        result["pricing_warnings"] = warnings
        print(json.dumps(result, indent=2))
        return 0 if result["complete"] else 2
    if a.cmd == "backup":
        from .workflow.storage import backup as create_backup
        conn = connect(a.db)
        try:
            print(create_backup(conn, a.out))
        finally:
            conn.close()
        return 0
    if a.cmd == "workflow-worker":
        from .workflow.cli import run
        run(a.db, a.config, a.once)
        return 0
    if a.cmd == "ingest-aws-cur":
        from .ingest.aws_cur import LocalAwsCurDelivery
        try:
            source = LocalAwsCurDelivery(a.source, files=a.files, export_name=a.export_name,
                                         execution_id=a.execution_id, billing_period=a.billing_period,
                                         generated_at=a.generated_at)
            conn = connect(a.db)
            try:
                outcome = source.ingest(conn)
                if outcome.status == "active":
                    set_meta(conn, "data_mode", "customer-local")
                _print_outcomes([outcome])
            finally:
                conn.close()
            return 0 if outcome.status in ("active", "duplicate", "stale") else 1
        except (OSError, ValueError, EOFError) as exc:
            print(f"CUR snapshot rejected: {exc}", file=sys.stderr)
            return 1
    if a.cmd == "ingest":
        try:
            _print_outcomes(_ingest(Path(a.db), Path(a.source)))
        except SourceUnavailable as exc:
            print(f"Source unavailable: {exc}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "status":
        conn = connect(a.db)
        print(json.dumps(data_status(conn), indent=2, default=str))
        conn.close()
        return 0
    if a.cmd == "jobs":
        from .jobs import serve as jobs
        jobs(a.db, a.port)
        return 0
    if a.cmd == "teams-app":
        from .chat import teams_app
        Path(a.out).write_bytes(teams_app.package(a.app_id.lower(), a.site.lower()))
        print(f"Wrote {a.out}. In Teams: Apps, Manage your apps, Upload an app.")
        return 0
    if a.cmd == "slack-app":
        import json as _json
        from .chat import slack_app
        Path(a.out).write_text(_json.dumps(slack_app.manifest(a.site.lower()), indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {a.out}. At api.slack.com/apps: Create New App, From a manifest, paste it.")
        return 0
    if a.cmd == "chat":
        from .chat.worker import serve as chat
        chat(a.db, a.port)
        return 0
    if a.cmd == "serve":
        _run_server(Path(a.db), a.host, a.port, "local folder")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
