"""Command line: python -m costlens <command>

  demo               generate synthetic fixtures, ingest them and start the app
  generate-fixtures  write synthetic CUR 2.0 deliveries to a folder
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

from . import fixtures, hosting
from .agent.verify import load_savings_scenario
from .ingest.governance import load_governance
from .ingest.loader import ingest_source
from .ingest.optimization import ingest_optimization
from .ingest.sources import LocalDirectorySource, SourceUnavailable
from .server import serve
from .status import data_status
from .store import connect, purge_audit, set_meta


def _ingest(db: Path, source: Path, synthetic: bool) -> list:
    conn = connect(db)
    try:
        outcomes = ingest_source(conn, LocalDirectorySource(source))
        outcomes += ingest_optimization(conn, source / fixtures.OPT_FOLDER)
        outcomes += load_governance(conn, source / fixtures.GOV_FOLDER)
        if synthetic:
            set_meta(conn, "data_mode", "synthetic")
            set_meta(conn, "reference_date", fixtures.REFERENCE_DATE.isoformat())
            set_meta(conn, "expected_start_period", fixtures.EXPECTED_START_PERIOD)
        else:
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
    conn = connect(db)
    removed = purge_audit(conn, int(os.environ.get("COSTLENS_AUDIT_RETENTION_DAYS", "90")))
    from .agent import session
    removed += session.purge(conn, int(os.environ.get("COSTLENS_CHAT_RETENTION_DAYS", session.DEFAULT_RETENTION_DAYS)))
    conn.close()
    if removed:
        print(f"Purged {removed} audit events past the retention window.")
    if not hosting.bind_allowed(host):
        print("Refusing to bind to a non-local address: the app has no login of its own. It needs "
              "COSTLENS_BEHIND_AUTH_PROXY=true and COSTLENS_ALLOWED_HOSTS. See deploy/aws/RUNBOOK.md.", file=sys.stderr)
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

    d = sub.add_parser("demo", help="synthetic demo: fixtures + ingest + serve")
    d.add_argument("--data-dir", default="var")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--port", type=int, default=8765)
    d.add_argument("--no-serve", action="store_true")
    d.add_argument("--reset-db", action="store_true", help="delete the demo database file first")
    d.add_argument("--scenario", choices=["savings"], help="savings: a separate demo with billing after recorded changes")

    g = sub.add_parser("generate-fixtures")
    g.add_argument("--out", required=True)

    i = sub.add_parser("ingest")
    i.add_argument("--source", required=True)
    i.add_argument("--db", required=True)
    i.add_argument("--synthetic", action="store_true")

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

    e = sub.add_parser("eval-agent", help="run the evaluation questions. Calls a paid model.")
    e.add_argument("--db", required=True)
    e.add_argument("--min-pass", type=int, default=90, help="percent of questions that must pass")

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
    if a.cmd == "eval-agent":
        from .agent import agent_eval, investigator
        client = investigator.make_client()
        if client is None:
            print("No model is configured. Set COSTLENS_MODEL_PROVIDER=bedrock and install the bedrock extra.", file=sys.stderr)
            return 1
        conn = connect(a.db)
        report = agent_eval.run(conn, client)
        conn.close()
        print(json.dumps(report, indent=2))
        return 0 if agent_eval.gate(report, a.min_pass) else 1
    if a.cmd == "generate-fixtures":
        out = fixtures.generate(a.out)
        print(f"Synthetic fixtures in {out}")
        return 0
    if a.cmd == "demo":
        data_dir = Path(a.data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        db = data_dir / ("costlens-savings.sqlite" if a.scenario else "costlens-demo.sqlite")
        if a.reset_db:
            for suffix in ("", "-wal", "-shm"):
                Path(str(db) + suffix).unlink(missing_ok=True)
        fx = fixtures.generate(data_dir / "fixtures")
        print(f"Ingesting synthetic deliveries from {fx}")
        _print_outcomes(_ingest(db, fx, synthetic=True))
        if a.scenario:
            conn = connect(db)
            try:
                _print_outcomes(load_savings_scenario(conn, fx))
            finally:
                conn.close()
        if a.no_serve:
            return 0
        _run_server(db, a.host, a.port, "Synthetic fixtures (local folder)")
        return 0
    if a.cmd == "ingest":
        try:
            _print_outcomes(_ingest(Path(a.db), Path(a.source), a.synthetic))
        except SourceUnavailable as exc:
            print(f"Source unavailable: {exc}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "status":
        conn = connect(a.db)
        print(json.dumps(data_status(conn), indent=2, default=str))
        conn.close()
        return 0
    if a.cmd == "serve":
        _run_server(Path(a.db), a.host, a.port, "local folder")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
