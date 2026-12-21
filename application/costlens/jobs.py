"""Scheduled work for the serverless deployment. Runs in its own Lambda function; it has no public address.

EventBridge Scheduler starts the function and the Lambda Web Adapter posts the event to /events on this local server.
"""
from __future__ import annotations

import json
import logging
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

log = logging.getLogger("costlens.jobs")


def run(db: str) -> dict:
    from . import lake
    from .agent import session
    from .store import connect, purge_audit
    from .workflow.cli import run as workflow
    done, failed = {}, {}

    def scope():
        found = lake.refresh()
        return {"sources": len(found["tables"]), "accounts": len(found["accounts"]), "tags": len(found["tag_keys"])}

    def purge():
        conn = connect(db)
        try:
            return purge_audit(conn, int(os.environ.get("COSTLENS_AUDIT_RETENTION_DAYS", "90"))) + session.purge(
                conn, int(os.environ.get("COSTLENS_CHAT_RETENTION_DAYS", session.DEFAULT_RETENTION_DAYS)))
        finally:
            conn.close()
    def ledger():
        """Once an hour the written policies are evaluated and the ledger is brought up to date, also when nobody opens Govern."""
        if not os.environ.get("COSTLENS_READ_ROLE", "").strip():
            return "skipped: this function has no read-only role"
        from . import cloud_app
        from .agent import authored_rules, governance_inventory, policy_ledger
        from .query import policy_costs
        conn = connect(db)
        try:
            report = cloud_app.governance()
            governance_inventory.augment(conn, report, None)
            rules = authored_rules.results(conn, report, detail=True)
            asked = policy_costs.wanted(rules)[:2000]
            priced = policy_costs.priced(rules, asked, cloud_app.resource_costs(asked), False) if asked else None
            return {"policies": len(rules), "lines": policy_ledger.record(conn, rules, priced)}
        finally:
            conn.close()
    def automations():
        """Once an hour every Actions rule is checked in watch mode: what it would do is recorded, and nothing in AWS is changed."""
        if not os.environ.get("COSTLENS_READ_ROLE", "").strip():
            return "skipped: this function has no read-only role"
        from . import cloud_app
        from .agent import governance_inventory
        from .workflow import automations as rules
        conn = connect(db)
        try:
            report = cloud_app.governance()
            return rules.check_all(conn, lambda kinds: governance_inventory.survey(report, None, kinds=kinds), cloud_app.resource_costs)
        finally:
            conn.close()
    def budgets():
        """Once an hour every CostLens budget is measured against the bill and each reached alert level is told once."""
        from datetime import date, datetime, timezone
        from . import alerts_sns, cloud_app
        from .query import virtual_tags
        from .workflow import cost_budgets
        conn = connect(db)
        try:
            virtual_tags.CURRENT.set(virtual_tags.load(conn))
            send = alerts_sns.sender(alerts_sns.client(), alerts_sns.topic()) if alerts_sns.topic() else None
            site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            return cost_budgets.check_all(conn, cloud_app.query, date.today(), datetime.now(timezone.utc).isoformat(timespec="seconds"), send, site)
        finally:
            conn.close()
    from .ingest import azure_export
    steps = [("scope", scope), ("workflow", lambda: workflow(db, os.environ["COSTLENS_WORKER_CONFIG"], once=True)), ("ledger", ledger), ("budgets", budgets), ("automations", automations), ("purge", purge)]
    if azure_export.enabled():  # copies the Azure cost export into the lake when it changed; nothing is written to Azure
        from .ingest import azure_advisor, azure_resources
        steps[:0] = [("azure", azure_export.run), ("azure_advisor", azure_advisor.run), ("azure_resources", azure_resources.run)]  # one failing never stops the others
    for name, step in steps:
        try:
            done[name] = step()
        except Exception as exc:  # noqa: BLE001 - one broken step must not stop the others
            safe = str(exc)[:300] if isinstance(exc, azure_export.AzureExportError) else ""  # its messages hold no secret or data
            log.error("job %s failed: %s %s", name, type(exc).__name__, safe)
            failed[name] = (type(exc).__name__ + ": " + safe) if safe else type(exc).__name__
    print(json.dumps({"event": "jobs", "done": done, "failed": failed}, default=str), flush=True)
    return {"done": done, "failed": failed}


def serve(db: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, value):
            body = json.dumps(value, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(200 if self.path == "/healthz" else 404, {"status": "ok"})

        def do_POST(self):
            self.rfile.read(min(65536, int(self.headers.get("Content-Length") or 0)))
            if self.path != "/events":
                return self.reply(404, {})
            result = run(db)
            self.reply(500 if result["failed"] else 200, result)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
