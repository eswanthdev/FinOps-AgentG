"""Scheduled work for the serverless deployment. Runs in its own Lambda function; it has no public address.

EventBridge Scheduler starts the function and the Lambda Web Adapter posts the event to /events on this local server.
"""
from __future__ import annotations

import json
import logging
import os
import re
from http.server import BaseHTTPRequestHandler, HTTPServer

log = logging.getLogger("costlens.jobs")


GROUPS = {"upkeep": ("purge", "mail", "records", "restore_drill"), "kubernetes": ("kubernetes",), "ai": ("ai_providers", "ai_budgets"), "saas": ("saas",)}


def group_of(step: str) -> str:
    """Each workspace's steps run as their own job: a slow or broken one never holds up or stops another."""
    for name, steps in GROUPS.items():
        if step in steps:
            return name
    return "azure" if step.startswith("azure") else "gcp" if step.startswith("gcp") else "aws"


def groups() -> list[str]:
    from .ingest import azure_export, gcp_export
    return ["aws", "kubernetes", "ai", "saas"] + (["azure"] if azure_export.enabled() else []) + (["gcp"] if gcp_export.enabled() else []) + ["upkeep"]


def run(db: str, group: str | None = None) -> dict:
    """The hourly steps: all of them, or one workspace's (group)."""
    from . import customer, lake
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
        if not customer.read_role():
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
    def decisions():
        """Once an hour decisions are checked against the account and the bill; on Mondays each owner hears what needs them. Reads only."""
        if not customer.read_role():
            return "skipped: this function has no read-only role"
        from datetime import datetime, timezone
        from . import alerts_sns, cloud_app
        from .agent import governance_inventory
        from .workflow import decisions as made
        conn = connect(db)
        try:
            report, now = cloud_app.governance(), datetime.now(timezone.utc)
            done = made.check_all(conn, lambda kinds: governance_inventory.survey(report, None, kinds=kinds), cloud_app.resource_costs, now.date(), now.isoformat(timespec="seconds"))
            from . import mail_ses
            host = os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            if mail_ses.sender() and host:  # an owner who has not answered is asked again after 3 and 7 days, with a new link
                import hashlib
                from . import outbox
                ids = []
                for rec_id in made.reminders_due(conn, now):
                    d, tokens = made.ask(conn, rec_id, "CostLens", now.isoformat(timespec="seconds"), reminder=True)
                    for owner, token in tokens.items():  # only the owners who have not said yes; written down first, then sent
                        ids.append(outbox.queue(conn, owner, *made.owner_email(d, f"https://{host}/owner/answer?t={token}", d.get("owner_asked_by") or d["decided_by"], True, owner),
                                                kind="owner_reminder", ref=rec_id, key=hashlib.sha256(token.encode()).hexdigest()))
                done["owner_reminders"] = outbox.deliver(conn, mail_ses.send, ids)["sent"]
            if now.weekday() == 0 and alerts_sns.topic():  # one email a week to each owner with something waiting
                week = "%04d-W%02d" % now.isocalendar()[:2]
                before = conn.total_changes
                conn.execute("INSERT INTO decision_digests (week, sent_at, sent) VALUES (?, ?, 0) ON CONFLICT(week) DO NOTHING", (week, now.isoformat()))
                if conn.total_changes > before:
                    send = alerts_sns.sender(alerts_sns.client(), alerts_sns.topic())
                    site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
                    mails = made.digest(made.listing(conn, now.date()), now.date(), site)
                    sent = sum(1 for owner, (subject, text) in mails.items() if send(owner, subject, text))
                    conn.execute("UPDATE decision_digests SET sent = ? WHERE week = ?", (sent, week))
                    done["emails"] = sent
            return done
        finally:
            conn.close()
    def automations():
        """Once an hour every Actions rule is checked in watch mode: what it would do is recorded, and nothing in AWS is changed."""
        if not customer.read_role():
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
    def coverage_policy():
        """Once a day each coverage policy that is not off asks AWS what reaches its target, and buys only when an administrator switched buying on."""
        from datetime import date, datetime, timezone
        from . import cloud_app
        from .workflow import coverage_policy as policy
        conn = connect(db)
        try:
            if not policy.active(conn):
                return "no policy is switched on"
            if not cloud_app.enabled():
                return "skipped: no cloud data lake"
            from .query import commitments_console
            return policy.check_all(conn, commitments_console.from_environment(cloud_app.backend().scope), date.today(), datetime.now(timezone.utc),
                                    waste=lambda plan: cloud_app.waste_first(conn, plan)["covered"]["hourly_usd"])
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
            from .workflow import environment
            environment.publish(conn)  # what Memory says about the accounts, for the reports this run builds
            send = alerts_sns.sender(alerts_sns.client(), alerts_sns.topic()) if alerts_sns.topic() else None
            site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            return cost_budgets.check_all(conn, cloud_app.query, date.today(), datetime.now(timezone.utc).isoformat(timespec="seconds"), send, site)
        finally:
            conn.close()
    def architecture():
        """Each account's architecture is mapped as soon as it is in scope, and again once a day; at most a few accounts an hour."""
        if not customer.read_role():
            return "skipped: this function has no read-only role"
        from datetime import datetime, timezone
        from . import cloud_app
        from .workflow import architecture as arch
        conn = connect(db)
        try:
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            known = arch.latest(conn, None)
            first = None if known else cloud_app.topology(None)  # nothing remembered yet: the default account, which also lists the rest
            accounts = [a["id"] for a in (known or first)["accounts"]]
            mapped = []
            for account in arch.due(conn, accounts, now)[:3]:
                live = first if first and first["account"] == account else cloud_app.topology(account)
                done_map = arch.remember(conn, live, now)
                from .agent.cloud_tools import _read_clients
                done_map["usage"] = {k: v for k, v in arch.read_usage(conn, account, _read_clients(), now).items() if k != "unknown"}
                mapped.append(done_map)
            return {"accounts": len(accounts), "mapped": mapped}
        finally:
            conn.close()
    def documentation():
        """Once a week the documentation is read again for each mapped account; it only suggests, an administrator confirms."""
        from datetime import datetime, timezone
        from . import cloud_app
        from .agent.investigator import make_client
        from .workflow import documentation as docs
        conn = connect(db)
        try:
            repos = [dict(r) for r in conn.execute("SELECT id, owner, name, branch, folder FROM repositories ORDER BY id")]
            try:
                names = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if cloud_app.enabled() else {}
            except Exception:  # noqa: BLE001 - the map's suggestions are still read
                names = {}
            return docs.weekly(conn, datetime.now(timezone.utc).isoformat(timespec="seconds"), repos, make_client(), names)
        finally:
            conn.close()

    def connections():
        """Connections waiting for the customer's stack are checked again each hour, for a week."""
        from .workflow import connect as aws_connect
        conn = connect(db)
        try:
            return {row["prefix"]: aws_connect.check(conn, row)["status"] for row in aws_connect.due(conn)}
        finally:
            conn.close()
    def azure_decisions():
        """Azure decisions confirmed from the resource list just read, and measured on the Azure cost export. Reads only."""
        from datetime import date, datetime, timezone
        from . import cloud_app, clouds
        from .query import azure_topology
        from .workflow import azure_decisions as az
        doc, _ = azure_topology.load()
        token = clouds.CLOUD.set("azure")
        conn = connect(db)
        try:
            backend = cloud_app.azure_backend()
            return az.check_all(conn, doc, lambda ids, start, end: az.athena_costs(backend, ids, start, end),
                                date.fromisoformat(backend.scope.reference_date), datetime.now(timezone.utc))
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def azure_facts_inputs():
        """What the facts file of written policies needs: the saved Azure policies (for their usage facts) and each resource's cost."""
        from datetime import date
        from . import cloud_app, clouds
        from .agent import azure_policy
        from .query import azure_topology
        conn = connect(db)
        try:
            specs = azure_policy.specs(conn)
        finally:
            conn.close()
        token = clouds.CLOUD.set("azure")
        try:
            backend = cloud_app.azure_backend()
            found = azure_topology.bill(backend, date.fromisoformat(backend.scope.reference_date))
            costs = {r["resource"]: r["nanos"] for r in found["resources"]}
        except Exception:  # noqa: BLE001 - the facts are written without cost_30d
            costs = None
        finally:
            clouds.CLOUD.reset(token)
        return specs, costs

    def azure_govern():
        """The Azure workspace's written policies, checked against the facts just written, and the ledger of what changed."""
        from datetime import date, timedelta
        from . import cloud_app, clouds
        from .agent import azure_policy, policy_ledger
        from .query import azure_policy_costs as azc
        from .query import policy_costs
        azure_policy.forget()  # the file written a moment ago, not one read before it
        doc, why = azure_policy.load()
        if doc is None:
            return {"skipped": why}
        token = clouds.CLOUD.set("azure")
        conn = connect(db)
        try:
            rules = azure_policy.results(conn, doc, detail=True)
            if not rules:
                return {"policies": 0}
            backend = cloud_app.azure_backend()
            today = date.fromisoformat(backend.scope.reference_date)
            asked = azc.wanted(rules)[:2000]
            found = azc.costs(backend, asked, today - timedelta(days=29), today + timedelta(days=1)) if asked else {"costs": [], "left_out": 0}
            priced = policy_costs.priced(rules, asked, found, False, money=lambda n: azc.money(n, backend.currency))
            return {"policies": len(rules), "lines": policy_ledger.record(conn, rules, priced, cloud="azure")}
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def azure_actions():
        """Once an hour every Azure Actions rule is checked in watch mode against the facts just written. Nothing in Azure is changed."""
        from datetime import date, timedelta
        from . import cloud_app, clouds
        from .agent import azure_policy
        from .query import azure_policy_costs as azc
        from .workflow import automations as rules
        doc, why = azure_policy.load()
        token = clouds.CLOUD.set("azure")
        conn = connect(db)
        try:
            backend = cloud_app.azure_backend()
            today = date.fromisoformat(backend.scope.reference_date)
            return rules.check_all(conn, lambda kinds: rules.azure_inventory(doc, why, kinds),
                                   lambda resources: azc.costs(backend, resources, today - timedelta(days=29), today + timedelta(days=1)), cloud="azure")
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def kubernetes():
        """Roll the last 30 days of each cluster's collector reports into one summary. Reads and writes only CostLens's own state bucket."""
        from datetime import datetime, timezone
        from .workflow import kube_decisions, kube_reports
        storage = kube_reports.Storage.default(db)
        done = kube_reports.rollup_all(storage)
        conn = connect(db)
        try:  # Kubernetes decisions confirmed from the summaries just made; nothing in a cluster is changed
            done["decisions"] = kube_decisions.check_all(conn, kube_reports.summaries(storage), datetime.now(timezone.utc))
        finally:
            conn.close()
        return done

    def ai_providers():
        """Anthropic and OpenAI spend from their organisation reports, for the providers whose admin key the operator set up."""
        from .ingest import ai_providers as source
        if not any(source.configured(p) for p in source.PROVIDERS):
            return {"skipped": "no AI provider key is set up"}
        conn = connect(db)
        try:
            return source.refresh(conn)
        finally:
            conn.close()

    def ai_budgets():
        """Once an hour every AI budget is measured against this month's spend and each reached alert level is told once."""
        from datetime import datetime, timezone
        from . import ai_bills, alerts_sns
        from .query import ai_workloads as view
        from .workflow import ai_budgets as budgets_
        conn = connect(db)
        try:
            if not budgets_.stored(conn):
                return {"skipped": "no AI budget is set"}
            now = datetime.now(timezone.utc)
            today = now.date()
            found, down = view.month_sources(conn, ai_bills.read_clouds(today.day + 1), today)
            send = alerts_sns.sender(alerts_sns.client(), alerts_sns.topic()) if alerts_sns.topic() else None
            site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            from .workflow import ai_workloads as register
            labels = {("workload", w["id"]): w["name"] for w in register.listing(conn)}
            return {**budgets_.check_all(conn, found, today, now.isoformat(timespec="seconds"), send, site, labels), "unread": down}
        finally:
            conn.close()

    def ai_tokens(cloud):
        """The tokens a cloud served in the last 48 hours, by the hour, for today's AI spend before the bill arrives."""
        def step():
            from .ingest import ai_cloud_tokens
            conn = connect(db)
            try:
                return (ai_cloud_tokens.azure_run if cloud == "azure" else ai_cloud_tokens.gcp_run)(conn)
            finally:
                conn.close()
        return step

    def saas():
        """Each SaaS vendor's billing, once a day, for the vendors whose key the operator set up."""
        from .ingest import saas as source
        if not any(source.configured(v) for v in source.VENDORS):
            return {"skipped": "no SaaS vendor key is set up"}
        conn = connect(db)
        try:
            return source.refresh(conn)
        finally:
            conn.close()

    def gcp_actions():
        """Once an hour every Google Cloud Actions rule is checked in watch mode against the resource list just read. Nothing in Google Cloud is changed."""
        from . import cloud_app, clouds
        from .query import gcp_optimize, gcp_topology
        from .workflow import automations as rules
        gcp_topology.forget()  # the list the step before this one wrote
        doc, why = gcp_topology.load()
        token = clouds.CLOUD.set("gcp")
        conn = connect(db)
        try:
            try:
                backend = cloud_app.gcp_backend()
                costs = lambda resources: gcp_optimize.costs(backend, resources)  # noqa: E731
            except Exception:  # noqa: BLE001 - no billing rows yet: the rules still watch, their money is unknown
                costs = None
            return rules.check_all(conn, lambda kinds: rules.gcp_inventory(doc, why, kinds), costs, cloud="gcp")
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def azure_architecture():
        """Each Azure subscription's map is remembered once a day, like the AWS accounts: what is new and what is no longer seen."""
        from datetime import datetime, timezone
        from . import cloud_app, clouds
        from .workflow import architecture as arch
        token = clouds.CLOUD.set("azure")
        conn = connect(db)
        try:
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            first = cloud_app.topology(None)  # the hourly resource list, read from the lake; it also lists the subscriptions
            subscriptions = [a["id"] for a in first.get("accounts") or [{"id": first["account"]}]]
            mapped = []
            for sub in arch.due(conn, subscriptions, now)[:5]:
                mapped.append(arch.remember(conn, first if first["account"] == sub else cloud_app.topology(sub), now))
            return {"subscriptions": len(subscriptions), "mapped": mapped}
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def gcp_architecture():
        """Each Google Cloud project's map is remembered once a day, like the AWS accounts and Azure subscriptions."""
        from datetime import datetime, timezone
        from . import cloud_app, clouds
        from .workflow import architecture as arch
        token = clouds.CLOUD.set("gcp")
        conn = connect(db)
        try:
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            try:
                first = cloud_app.topology(None)
            except cloud_app.CloudUnavailable as exc:  # no billing rows yet: nothing to map, not a failure
                return {"waiting": str(exc)[:200]}
            projects = [a["id"] for a in first.get("accounts") or [{"id": first["account"]}]]
            mapped = []
            for project in arch.due(conn, projects, now)[:5]:
                mapped.append(arch.remember(conn, first if first["account"] == project else cloud_app.topology(project), now))
            return {"projects": len(projects), "mapped": mapped}
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def azure_budgets():
        """Once an hour every Azure budget kept in CostLens is measured against the Azure cost export; each reached level is told once."""
        from datetime import date, datetime, timezone
        from . import alerts_sns, cloud_app, clouds
        from .query import virtual_tags
        from .query.azure_policy_costs import money
        from .workflow import cost_budgets
        token = clouds.CLOUD.set("azure")
        conn = connect(db)
        try:
            virtual_tags.CURRENT.set(virtual_tags.load(conn))
            from .workflow import environment
            environment.publish(conn)  # what Memory says about the accounts, for the reports this run builds
            currency = cloud_app.azure_currency() or "USD"
            send = alerts_sns.sender(alerts_sns.client(), alerts_sns.topic()) if alerts_sns.topic() else None
            site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            return cost_budgets.check_all(conn, cloud_app.query, date.today(), datetime.now(timezone.utc).isoformat(timespec="seconds"), send, site,
                                          cloud="azure", money=lambda cents: money(cents * 10_000_000, currency))
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def azure_anomalies():
        """Unusual daily rises in the Azure cost export, found, explained and kept for the page; each alert is emailed its new ones."""
        from datetime import date, datetime, timezone
        from . import azure_anomalies as anomalies
        from . import cloud_app, clouds, mail_ses
        from .query import azure_topology
        inventory, _ = azure_topology.load()
        site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
        token = clouds.CLOUD.set("azure")
        conn = connect(db)
        try:
            backend = cloud_app.azure_backend()
            now = datetime.now(timezone.utc)
            return anomalies.run(conn, backend, now.date(), now, (inventory or {}).get("activity") or [],
                                 mail_ses.send if mail_ses.sender() else None, site)
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def gcp_budgets():
        """Once an hour every Google Cloud budget kept in CostLens is measured against the billing export; each reached level is told once by SNS."""
        from datetime import date, datetime, timezone
        from . import alerts_sns, cloud_app, clouds
        from .query import virtual_tags
        from .query.azure_policy_costs import money
        from .workflow import cost_budgets
        token = clouds.CLOUD.set("gcp")
        conn = connect(db)
        try:
            virtual_tags.CURRENT.set(virtual_tags.load(conn))
            from .workflow import environment
            environment.publish(conn)  # what Memory says about the accounts, for the reports this run builds
            currency = cloud_app.gcp_currency() or "USD"
            send = alerts_sns.sender(alerts_sns.client(), alerts_sns.topic()) if alerts_sns.topic() else None
            site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            return cost_budgets.check_all(conn, cloud_app.query, date.today(), datetime.now(timezone.utc).isoformat(timespec="seconds"), send, site,
                                          cloud="gcp", money=lambda cents: money(cents * 10_000_000, currency))
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def gcp_decisions():
        """Google Cloud decisions confirmed from the resource list just read, and measured on the billing export. Reads only."""
        from datetime import date, datetime, timezone
        from . import cloud_app, clouds
        from .query import gcp_topology
        from .workflow import gcp_decisions as gd
        gcp_topology.forget()
        doc, _ = gcp_topology.load()
        token = clouds.CLOUD.set("gcp")
        conn = connect(db)
        try:
            try:
                backend = cloud_app.gcp_backend()
            except cloud_app.CloudUnavailable:  # no billing rows yet: changes are still confirmed from the resource list
                return gd.check_all(conn, doc, None, date.today(), datetime.now(timezone.utc))
            return gd.check_all(conn, doc, lambda resources, start, end: gd.athena_costs(backend, resources, start, end),
                                date.fromisoformat(backend.scope.reference_date), datetime.now(timezone.utc))
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def gcp_anomalies():
        """Unusual daily rises in the Google Cloud billing export, by the same method as Azure, with Google Cloud's own minimum (10 rupees a day,
        owner's decision of 24 December 2026); each alert is emailed its new ones. Nothing is changed in Google Cloud."""
        from datetime import datetime, timezone
        from . import azure_anomalies as anomalies
        from . import cloud_app, clouds, mail_ses
        site = "https://" + os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
        token = clouds.CLOUD.set("gcp")
        conn = connect(db)
        try:
            try:
                backend = cloud_app.gcp_backend()
            except cloud_app.CloudUnavailable as exc:  # no billing rows yet: nothing to judge, not a failure
                return {"waiting": str(exc)[:200]}
            now = datetime.now(timezone.utc)
            with anomalies.using("gcp"):
                return anomalies.run(conn, backend, now.date(), now, None, mail_ses.send if mail_ses.sender() else None, site)
        finally:
            conn.close()
            clouds.CLOUD.reset(token)
    def mail():
        """Emails still owed (a failure earlier, or a host that stopped before sending) are sent now; sent ones older than 90 days go."""
        from . import mail_ses, outbox
        conn = connect(db)
        try:
            done = outbox.deliver(conn, mail_ses.send) if mail_ses.sender() else {"sent": 0, "failed": 0, "given_up": 0}
            left = outbox.waiting(conn)
            from . import records
            records.metric("MailWaiting", left["waiting"])
            records.metric("MailGivenUp", done["given_up"])  # given up in this run: the alarm fires once, not for ever
            return {"sent": done["sent"], "failed": done["failed"], **left, "purged": outbox.purge(conn)}
        finally:
            conn.close()
    def restore_drill():
        """Once a month the records table is restored into a scratch table, compared with the live one and the scratch deleted."""
        from . import drill
        if not os.environ.get("COSTLENS_RECORDS_TABLE"):
            return "skipped: no records table"
        conn = connect(db)
        try:
            return drill.step(conn, os.environ["COSTLENS_RECORDS_TABLE"])
        finally:
            conn.close()
    def records_check():
        """The count of each kind of record, as metrics, and the second copy compared from scratch."""
        from . import records
        conn = connect(db)
        try:
            return records.reconcile(conn)
        finally:
            conn.close()
    from .ingest import azure_export
    steps = [("scope", scope), ("workflow", lambda: workflow(db, os.environ["COSTLENS_WORKER_CONFIG"], once=True)), ("ledger", ledger), ("budgets", budgets), ("decisions", decisions), ("automations", automations), ("coverage_policy", coverage_policy), ("architecture", architecture), ("documentation", documentation), ("connections", connections), ("kubernetes", kubernetes), ("ai_providers", ai_providers), ("ai_budgets", ai_budgets), ("saas", saas), ("purge", purge), ("mail", mail), ("records", records_check), ("restore_drill", restore_drill)]
    if azure_export.enabled():  # copies the Azure cost export into the lake when it changed; nothing is written to Azure
        from .ingest import azure_advisor, azure_resources
        steps[:0] = [("azure", azure_export.run), ("azure_advisor", azure_advisor.run), ("azure_resources", lambda: azure_resources.run(facts=azure_facts_inputs)),
                     ("azure_govern", azure_govern), ("azure_actions", azure_actions), ("azure_budgets", azure_budgets), ("azure_architecture", azure_architecture), ("azure_anomalies", azure_anomalies), ("azure_decisions", azure_decisions),
                     ("azure_ai_tokens", ai_tokens("azure"))]  # one failing never stops the others
    from .ingest import gcp_export
    if gcp_export.enabled():  # copies the Google Cloud billing export, resources and recommendations; nothing is written to Google
        from .ingest import gcp_prices, gcp_resources
        steps[:0] = [("gcp", gcp_export.run), ("gcp_resources", gcp_resources.run), ("gcp_prices", gcp_prices.run), ("gcp_architecture", gcp_architecture), ("gcp_actions", gcp_actions), ("gcp_budgets", gcp_budgets), ("gcp_anomalies", gcp_anomalies), ("gcp_decisions", gcp_decisions),
                     ("gcp_ai_tokens", ai_tokens("gcp")),
                     ("gcp_skus", gcp_prices.sku_names)]  # last: Google's SKU names for the bill checks, once a day
    if group is not None:
        steps = [(name, step) for name, step in steps if group_of(name) == group]
    for name, step in steps:
        try:
            done[name] = step()
        except Exception as exc:  # noqa: BLE001 - one broken step must not stop the others
            safe = str(exc)[:300] if isinstance(exc, (azure_export.AzureExportError, gcp_export.GcpError)) else ""  # its messages hold no secret or data
            log.error("job %s failed: %s %s", name, type(exc).__name__, safe)
            failed[name] = (type(exc).__name__ + ": " + safe) if safe else type(exc).__name__
    print(json.dumps({"event": "jobs", "group": group, "done": done, "failed": failed}, default=str), flush=True)
    from . import records
    records.metric("JobStepsFailed", len(failed))
    from .store import transaction
    from .workflow.storage import Conflict
    for attempt in range(3):  # each step's last outcome, for Workspace tools; groups finish at the same time, so read and write together
        try:
            from datetime import datetime, timezone
            from .workflow import azure_sources
            conn = connect(db)
            try:
                with transaction(conn):
                    azure_sources.remember_run(conn, done, failed, datetime.now(timezone.utc).isoformat(timespec="seconds"))
            finally:
                conn.close()
            break
        except Conflict:
            continue
        except Exception:  # noqa: BLE001 - the run itself is done; only its record is missing
            log.error("job record not kept")
            break
    return {"done": done, "failed": failed}


_VERSION = re.compile(r"[A-Za-z0-9._-]{1,1024}")


def maintenance(db: str, event: dict) -> dict:
    """Operator work. It starts only when someone allowed to invoke this function sends it directly; the schedule sends {"job": ...}
    and the function has no public address.

    reconcile: compare every record with the second copy now (also the first fill of it).
    move-conversations: copy the Ask conversations still in the state into their own table, check, then remove them from the state.
    restore-from-records: put back at once every live record of the second copy that the state lacks ("apply": true to write).
    clear-sample: remove SaaS and AI provider rows of vendors with no key set up: made-up data left in the state by the bad saves of
               26-29 December 2026. Nothing is removed unless "apply" is true.
    inspect:   counts per kind of record in saved copies of the state (bucket versions).
    recover:   put back the records that bad saves removed. "versions" lists [good, bad] version pairs, newest first; nothing is
               written unless "apply" is true."""
    import sqlite3
    import tempfile
    from . import records, recovery, shared_store
    from .store import connect
    what = event.get("maintenance")
    if what == "move-conversations":
        from .agent import conversation_table
        if conversation_table.table() is None:
            raise ValueError("there is no conversations table (COSTLENS_CONVERSATIONS_TABLE)")
        conn = connect(db)
        try:
            return conversation_table.move(conn, conversation_table.table(), event.get("apply") is True)
        finally:
            conn.close()
    if what == "restore-from-records":
        conn = connect(db)
        try:
            return records.restore_all(conn, event.get("apply") is True)
        finally:
            conn.close()
    if what == "clear-sample":
        return clear_sample(db, event.get("apply") is True)
    if what == "reconcile":
        conn = connect(db)
        try:
            return records.reconcile(conn)
        finally:
            conn.close()
    if what not in ("inspect", "recover"):
        raise ValueError("maintenance must be reconcile, inspect or recover")
    pairs = event.get("versions")
    flat = [v for pair in pairs for v in pair] if isinstance(pairs, list) and all(isinstance(p, list) for p in pairs) else []
    if not flat or len(flat) > 24 or (what == "recover" and any(len(p) != 2 for p in pairs)) or not all(isinstance(v, str) and _VERSION.fullmatch(v) for v in flat):
        raise ValueError("versions must be a list of bucket version ids, in pairs [good, bad] for recover")
    state = shared_store.current()
    with tempfile.TemporaryDirectory() as folder:
        opened = {}
        for v in dict.fromkeys(flat):
            body = state.s3.get_object(Bucket=state.bucket, Key=state.key, VersionId=v, **state.owner)["Body"].read()
            path = os.path.join(folder, f"{len(opened)}.sqlite")
            with open(path, "wb") as handle:
                handle.write(body)
            opened[v] = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if what == "inspect":
                every = event.get("all") is True  # every table, derived ones included
                return {v: {t: n for t, n in records.counts(c, sorted(records.present(c)) if every else records.RECORDS).items() if n}
                        for v, c in opened.items()}
            found = [recovery.victims(opened[good], opened[bad]) for good, bad in pairs]
            conn = connect(db)
            try:
                return recovery.merge(conn, found, apply=event.get("apply") is True)
            finally:
                conn.close()
        finally:
            for c in opened.values():
                c.close()


SAMPLE_TABLES = {"saas": ("saas_costs", "saas_vendors"),
                 "ai": ("ai_provider_costs", "ai_provider_usage", "ai_provider_hours", "ai_provider_status", "ai_tool_daily", "ai_tool_days",
                        "ai_tool_seats", "ai_tool_summary", "ai_user_spend")}


def clear_sample(db: str, apply: bool) -> dict:
    """Rows of a SaaS vendor or AI provider whose key is not set up cannot have come from it: they are sample data."""
    from .ingest import ai_providers, saas
    from .store import connect, transaction
    conn = connect(db)
    try:
        plan = {}
        for kind, tables in SAMPLE_TABLES.items():
            column, real = ("vendor", saas.configured) if kind == "saas" else ("provider", ai_providers.configured)
            for table in tables:
                for name, n in conn.execute(f"SELECT {column}, COUNT(*) FROM {table} GROUP BY {column}").fetchall():
                    if not real(str(name)):
                        plan.setdefault(table, {})[str(name)] = n
        if apply and plan:
            with transaction(conn):
                for table, names in plan.items():
                    column = "vendor" if table.startswith("saas") else "provider"
                    conn.execute(f"DELETE FROM {table} WHERE {column} IN ({','.join('?' * len(names))})", list(names))
        return {"applied": bool(apply and plan), "rows": plan}
    finally:
        conn.close()


def enqueue(queue_url: str, sqs=None) -> list[str]:
    if sqs is None:
        import boto3
        sqs = boto3.client("sqs")
    wanted = groups()
    for start in range(0, len(wanted), 10):
        part = wanted[start:start + 10]
        answer = sqs.send_message_batch(QueueUrl=queue_url, Entries=[{"Id": g, "MessageBody": json.dumps({"group": g})} for g in part])
        if answer.get("Failed"):
            raise RuntimeError("the jobs queue refused " + ", ".join(f["Id"] for f in answer["Failed"]))
    return wanted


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
            raw = self.rfile.read(min(65536, int(self.headers.get("Content-Length") or 0)))
            if self.path != "/events":
                return self.reply(404, {})
            try:
                event = json.loads(raw or b"{}")
            except ValueError:
                event = {}
            if isinstance(event, dict) and "maintenance" in event:
                try:
                    return self.reply(200, maintenance(db, event))
                except Exception as exc:  # noqa: BLE001
                    log.error("maintenance failed: %s", type(exc).__name__)
                    return self.reply(500, {"error": type(exc).__name__, "detail": str(exc)[:300]})
            if isinstance(event, dict) and isinstance(event.get("Records"), list):  # from the jobs queue: one workspace each
                results = {}
                for message in event["Records"]:
                    try:
                        wanted = json.loads(message.get("body") or "{}").get("group")
                    except (ValueError, AttributeError):
                        wanted = None
                    if wanted in groups():
                        results[wanted] = run(db, wanted)  # a failed step is recorded and counted; the message is done
                return self.reply(200, {"ran": list(results)})
            if os.environ.get("COSTLENS_JOBS_QUEUE"):  # the hourly start: one message per workspace, each run on its own
                try:
                    return self.reply(200, {"queued": enqueue(os.environ["COSTLENS_JOBS_QUEUE"])})
                except Exception as exc:  # noqa: BLE001 - the queue is down: do the work here instead
                    log.error("jobs queue refused: %s; running here", type(exc).__name__)
            result = run(db)
            self.reply(500 if result["failed"] else 200, result)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
