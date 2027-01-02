"""Local HTTP server (Python standard library only).

Binds to 127.0.0.1 by default. Defences for a local tool:
  * Host header must be localhost/127.0.0.1/[::1], or a name in
    COSTLENS_ALLOWED_HOSTS (blocks DNS-rebinding). See hosting.py.
  * POST/DELETE require Content-Type: application/json and a same-origin Origin
    when one is sent (blocks cross-site form posts).
  * Request bodies are capped; errors never include stack traces.
  * Strict Content-Security-Policy; the UI loads nothing from the internet.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import traceback
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote, urlparse, parse_qs

from . import anomalies, budgets, dashboards, hosting, login, notify, cloud_app, aws_anomalies, aws_budgets, recommendation_reviews, clouds
from .agent import govern, optimize, session, verify
from .agent.orchestrator import ACTIVE_WORKERS, Orchestrator, PLANNED_WORKERS, model_mode
from .agent import boards
from .query import aicost, answers, azure_costs, azure_kpi_tracker, gcp_costs, gcp_kpi_tracker, custom_goals, engine, kpi_tracker, kpis, virtual_tags
from .query.athena import display
from .query.model import CostQuery, QueryError
from .status import data_status
from .store import connect, utc_now
from .agent import authored_rules, governance_inventory, policy_ledger
from .workflow import enabled as workflow_enabled, stages as workflow_stages
from .workflow import api as workflow_api, access as workflow_access, storage as workflow_storage
from .workflow import environment, purchases, repositories, workspace_access

WEB_DIR = Path(__file__).parent / "web"
STATIC = {"app.js": "text/javascript", "dashboard.js": "text/javascript", "explorer.js": "text/javascript", "topology.js": "text/javascript", "kpis.js": "text/javascript", "virtual.js": "text/javascript", "showback.js": "text/javascript", "whatif.js": "text/javascript", "activity.js": "text/javascript", "aicost.js": "text/javascript", "kubernetes.js": "text/javascript", "workspaces.js": "text/javascript", "ai-providers.js": "text/javascript", "saas.js": "text/javascript", "styles.css": "text/css", "charts.js": "text/javascript", "features.js": "text/javascript",
          "optimize.js": "text/javascript", "commitments.js": "text/javascript", "azure-commitments.js": "text/javascript", "gcp-commitments.js": "text/javascript", "govern.js": "text/javascript", "aws-anomalies.js": "text/javascript", "azure-anomalies.js": "text/javascript", "aws-budgets.js": "text/javascript", "budget-settings.js": "text/javascript",
          "investigate.js": "text/javascript", "azure.js": "text/javascript", "gcp.js": "text/javascript", "agent.js": "text/javascript", "workflow.js": "text/javascript",
          "onboarding.js": "text/javascript", "onboarding.css": "text/css", "users.js": "text/javascript", "actions.js": "text/javascript", "decisions.js": "text/javascript", "rules.js": "text/javascript", "owner.css": "text/css",
          "shell.js": "text/javascript", "design.css": "text/css", "module-design.css": "text/css", "visualize.css": "text/css", "onest.woff2": "font/woff2",
          "gradientm.png": "image/png", "gradientm-dark.png": "image/png"}
MAX_BODY = 64 * 1024
PIPELINE_MAX_BODY = 4 * 1024 * 1024  # the files of a pull request, before and after
_HOST_RE = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
log = logging.getLogger("costlens.server")
_PERSON_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # a sign-in id; people are shown by email


@lru_cache(maxsize=1)
def bundle() -> tuple[bytes, dict]:
    """The page with one script and one style address that browsers may keep forever: a change to a file changes the address.

    Used where the app does its own login. There every file is a separate function call, so one file loads faster than sixteen.
    """
    page, files = (WEB_DIR / "index.html").read_text(encoding="utf-8"), {}
    for kind, tag, new in (("js", r'<script src="/static/([\w.-]+)" defer></script>\n', '<script src="/static/{}" defer></script>\n'),
                           ("css", r'<link rel="stylesheet" href="/static/([\w.-]+)">\n', '<link rel="stylesheet" href="/static/{}">\n')):
        names = re.findall(tag, page)
        body = ("\n;\n" if kind == "js" else "\n").join((WEB_DIR / n).read_text(encoding="utf-8") for n in names).encode()
        name = f"app-{hashlib.sha256(body).hexdigest()[:16]}.{kind}"
        files[name] = (STATIC[names[0]], body)
        page = re.sub(tag, lambda m: new.format(name) if m[1] == names[0] else "", page)
    return page.encode(), files


def reference_day(conn) -> date:
    return date.today() if cloud_app.enabled() else engine.reference_date(conn)


def dashboard_admin() -> bool:
    context = workflow_access.CURRENT.get()
    return context is not None and "admin" in workflow_access.ROLES[context.role]


def may_approve() -> bool:
    """Approving a change that cannot be undone: approvers and administrators (and the local single-user site)."""
    context = workflow_access.CURRENT.get()
    return context is None or "approve" in workflow_access.ROLES[context.role]


def fix_first(conn, plan_type=None, region="", commitment=None) -> dict:
    """What is open in Optimize, shown before a commitment is bought. It informs and never stops a purchase: when the Optimize report
    cannot be read, the page says so."""
    try:
        return cloud_app.waste_first(conn, plan_type, region, commitment)
    except Exception as exc:  # noqa: BLE001 - the purchase page works without it and says the figures are missing
        logging.getLogger(__name__).warning("fix first: the Optimize report was not read: %s", type(exc).__name__)
        return {"unavailable": True}


def may_buy() -> bool:
    """Buying stays with the administrator alone, whatever else a role may manage."""
    context = workflow_access.CURRENT.get()
    return context is not None and "owner" in workflow_access.ROLES[context.role]


# The pages built for Google Cloud. Every other API reads AWS and is refused in the GCP workspace, so no AWS figure is shown there.
GCP_PATHS = frozenset({"/api/topology/correct", "/api/topology/suggestions", "/api/topology/suggestions/read", "/api/topology/suggestions/decide", "/api/documentation/confluence", "/api/environment", "/api/environment/account", "/api/environment/notes", "/api/activity", "/api/status", "/api/gcp", "/api/bill", "/api/showback", "/api/showback.csv", "/api/showback/settings", "/api/showback/close", "/api/showback/reopen", "/api/ai-costs", "/api/kubernetes", "/api/kubernetes/changes", "/api/kubernetes/connect", "/api/kubernetes/connect/revoke", "/api/home", "/api/k8s/overview", "/api/ai-providers", "/api/ai-providers/refresh", "/api/ai-providers/people", "/api/ai-providers/optimize", "/api/saas", "/api/saas/refresh", "/api/saas/upload", "/api/topology", "/api/query", "/api/dimensions", "/api/ask", "/api/ask/stream", "/api/dashboard/plan",
                       "/api/virtual-tags", "/api/virtual-tags/preview", "/api/virtual-tags/together", "/api/virtual-tags/suggest",
                       "/api/audit", "/api/users", "/api/whatif", "/api/whatif/sections", "/api/whatif/stopped", "/api/whatif/check", "/api/whatif/ask",
                       "/api/optimize", "/api/recommendations/reviews", "/api/recommendations/safety", "/api/recommendations/investigate", "/api/recommendations/ask", "/api/recommendations/outcome",
                       "/api/commitments", "/api/commitments/purchases", "/api/commitments/quote", "/api/commitments/buy",
                       "/api/automations", "/api/automations/delete", "/api/automations/preview", "/api/automations/check",
                       "/api/anomalies", "/api/anomalies/feedback", "/api/anomalies/alerts", "/api/anomalies/alerts/remove", "/api/anomalies/monitors", "/api/anomalies/monitors/remove",
                       "/api/budgets", "/api/cost-budgets", "/api/cost-budgets/suggest", "/api/cost-budgets/delete", "/api/forecast", "/api/forecast/accuracy", "/api/gcp/sources", "/api/agent/runs",
                       "/api/decisions", "/api/decisions/options", "/api/decisions/approve", "/api/decisions/done", "/api/decisions/clear", "/api/decisions/ask-owner",
                       "/api/rules", "/api/rules/history", "/api/rules/edit",
                       "/api/govern", "/api/govern/suggestions", "/api/govern/suggestions/accept", "/api/govern/suggestions/dismiss", "/api/govern/ledger", "/api/govern/costs", "/api/govern/ask", "/api/govern/rules",
                       "/api/govern/rules/exception", "/api/govern/rules/exception/end", "/api/govern/rules/remove",
                       "/api/govern/code", "/api/govern/code/credit", "/api/govern/code/keys", "/api/govern/code/keys/revoke", "/api/govern/code/modes", "/api/repositories"})
GCP_PREFIXES = ("/api/environment/", "/api/kpi-goals", "/api/kpis", "/api/conversations", "/api/reports", "/api/memories", "/api/dashboards", "/api/virtual-tags/", "/api/users/", "/api/agent/runs/")


ACCOUNT_FORMS = {"azure": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "gcp": r"[a-z][a-z0-9-]{4,28}[a-z0-9]", "aws": r"\d{12}"}


_KUBE_BILL: dict = {}
KUBE_BILL_SECONDS = 300


# The providers' official icons for the first page, served only when someone has put the file in web/logos/: CostLens does not draw them.
STATIC.update({f"logos/{w}.{x}": t for w in ("aws", "azure", "gcp", "kubernetes", "ai", "saas") for x, t in (("svg", "image/svg+xml"), ("png", "image/png"))
               if (WEB_DIR / "logos" / f"{w}.{x}").is_file()})


def logo(ws: str) -> str | None:
    """The served path of a workspace's official icon, SVG before PNG, or None while none has been added."""
    return next((f"logos/{ws}.{x}" for x in ("svg", "png") if f"logos/{ws}.{x}" in STATIC), None)


def kubernetes_bill(conn, days: int) -> dict:
    """The Kubernetes part of the bill for the cloud in use, read again after five minutes. A bill that waits or fails is said so; the
    collector's part still shows."""
    import time
    from . import clouds
    from .query import kubernetes
    context = workflow_access.CURRENT.get()  # a person limited to some accounts never sees another person's cached bill
    key = (clouds.current(), days, cloud_app.enabled(), json.dumps(context.to_dict(), sort_keys=True, default=str) if context else "")
    hit = _KUBE_BILL.get(key)
    if hit and time.monotonic() - hit[0] < KUBE_BILL_SECONDS:
        return json.loads(hit[1])
    try:
        facts = cloud_app.kubernetes_facts(days) if cloud_app.enabled() else kubernetes.local_facts(conn, days, reference_day(conn))
        with clouds.bill(facts.get("currency")):
            found = kubernetes.report(facts)
    except cloud_app.CloudUnavailable as exc:
        waiting = "no cost has been copied" in str(exc)
        if not waiting:
            log.warning("kubernetes bill could not be read: %s", str(exc)[:200])
        return {"status": "no_data" if waiting else "unavailable", "cloud": clouds.current(), "window": {"days": days, "periods": list(kubernetes.PERIODS)},
                "reason": str(exc) if waiting else "Kubernetes costs could not be read from the bill just now. What the collector measured is below."}
    _KUBE_BILL[key] = (time.monotonic(), json.dumps(found))
    return found


def kubernetes_summaries(db_path) -> list[dict]:
    """The collector's 30-day summaries of the clusters in the cloud in use."""
    from . import clouds
    from .workflow import kube_reports
    provider = {"aws": "aws", "gcp": "gce", "azure": "azure"}.get(clouds.current())
    return [s for s in kube_reports.summaries(kube_reports.Storage.default(db_path)) if (s.get("provider") or provider) == provider]


def kubernetes_changes(conn, db_path) -> dict:
    """The Kubernetes cards of the cloud in use: the collector's last 30 days, priced on the last 30 days of the bill."""
    from . import clouds
    from .query import kubernetes_rules
    bill = kubernetes_bill(conn, 30)
    try:
        summaries = kubernetes_summaries(db_path)
    except Exception:  # noqa: BLE001
        log.warning("kubernetes summaries could not be read: %s", traceback.format_exc(limit=2))
        summaries = []
    asks = kubernetes_rules.price_asks(summaries, clouds.current())
    prices = {}
    if asks:  # list prices for the Graviton check: the bill does not price a type the cluster does not run
        from .query import kube_prices
        prices = kube_prices.hourly(clouds.current(), asks)
    with clouds.bill(bill.get("currency")):
        found = kubernetes_rules.check(summaries, bill, clouds.current(), prices)
    found["collector"] = bool(summaries)
    found["bill"] = {"status": bill.get("status"), "reason": bill.get("reason")}
    return found


_HOME: dict = {}
HOME_SECONDS = 300


def showback_page(conn, month: str, group: str = "") -> dict:
    """Showback for one billing month: the closed statement when the month is closed, else the month as it stands (kept five minutes)."""
    from .query import bill, showback
    known = virtual_tags.load(conn)
    this = date.today().isoformat()[:7]
    base = {"can_edit": may_buy(), "groups": [{"key": k, "name": k.replace("_", " ").capitalize()} for k in sorted(known)],
            "months": [{"key": m, "label": bill.label(m), "name": "This month" if m == this else "Last month"} for m in (this, bill.previous(this))]}
    kept = showback.closed(conn, month)
    if kept and (not group or group == kept.get("group")):
        return {**kept, **base, "months": base["months"]}
    if not cloud_app.enabled():
        return {"status": "not_connected", **base}
    if not known:
        return {"status": "no_groups", "reason": "Showback needs a business group, so each line of the bill has one owner. Make one in Business groups.", "month": {"key": month, "label": bill.label(month)}, **base}
    settings = showback.load(conn, known)
    if group:
        if group not in known:
            raise ApiError(400, "This business group no longer exists.")
        if group != settings["group"]:  # looking at another business group: the saved way of splitting, without percentages that belong to other groups
            settings = {**settings, "group": group, **({"split": "spend", "percents": {}} if settings["split"] == "fixed" else {})}
    definition = known[settings["group"]]

    def make():
        before = None
        try:
            before = cloud_app.showback_facts(bill.previous(month), definition)
        except Exception as exc:  # noqa: BLE001 - the month stands without the comparison
            logging.getLogger(__name__).warning("showback: the month before was not read: %s", type(exc).__name__)
        return showback.report(cloud_app.showback_facts(month, definition), definition, settings, month, date.today(), before)
    from .query import environment_facts
    shared = environment_facts.get(clouds.current())["shared"]  # accounts Memory marks as shared: their cost is a shared cost
    return {**home_cached(("showback", clouds.current(), month, json.dumps([settings, definition, shared], sort_keys=True)), make), **base}


def bill_strip(month: str) -> dict:
    """From usage to the bill for the cloud in use, kept five minutes per person. For AWS the month's invoices are read beside it."""
    from . import clouds
    from .query import bill

    def make():
        if not cloud_app.enabled():
            return {"status": "not_connected"}
        found = bill.report(cloud_app.bill_facts(month), month, date.today())
        if found["status"] == "ok" and found["cloud"] == "aws":
            from .query import invoices
            found["invoices"] = invoices.check(found)
        return found
    return home_cached(("bill", clouds.current(), month), make)


def home_cached(key: tuple, make):
    """A first-page answer, kept five minutes per person: limited access never sees another person's figures."""
    import time
    context = workflow_access.CURRENT.get()
    key = (*key, json.dumps(context.to_dict(), sort_keys=True, default=str) if context else "")
    hit = _HOME.get(key)
    if hit and time.monotonic() - hit[0] < HOME_SECONDS:
        return json.loads(hit[1])
    found = make()
    _HOME[key] = (time.monotonic(), json.dumps(found))
    return found


def workspace_tile(conn, cloud: str, source_label: str, figures: bool = True) -> dict:
    """One door on the first page: is the cloud connected, how far its bill reaches, and this month so far against the days before.
    Each amount is in that bill's own currency; the first page never adds clouds together."""
    tile = {"workspace": cloud, "name": {"azure": "Azure", "gcp": "Google Cloud"}.get(cloud, "AWS")}
    with clouds.using(cloud):
        try:
            if cloud != "aws" and not cloud_app.enabled():
                return {**tile, "state": "not_connected"}
            currency = cloud_app.azure_currency() if cloud == "azure" else cloud_app.gcp_currency() if cloud == "gcp" else "USD"
            if currency is None:
                return {**tile, "state": "not_connected"}
            with clouds.bill(currency):
                s = cloud_app.status() if cloud_app.enabled() else data_status(conn, source_label)
                through = s.get("data_through")
                if not through:
                    return {**tile, "state": "waiting", "currency": currency}
                if not figures:
                    return {**tile, "state": "connected", "currency": currency, "data_through": through}
                last = date.fromisoformat(through)
                start = last.replace(day=1)
                ask = {"kind": "explore", "start": start.isoformat(), "end": (last + timedelta(days=1)).isoformat(), "granularity": "total", "group_by": None}
                found = Orchestrator(conn).run_query({**ask, "credits": "exclude"})["result"]  # what was used: credits can bring a bill to zero
                after = Orchestrator(conn).run_query(ask)["result"]
        except cloud_app.CloudUnavailable as exc:
            waiting = "no cost has been copied" in str(exc)
            return {**tile, "state": "waiting" if waiting else "not_connected"}
        except Exception:  # noqa: BLE001 - one door that cannot be read does not close the others
            log.warning("first page: %s could not be read: %s", cloud, traceback.format_exc(limit=2))
            return {**tile, "state": "unavailable"}
    if found.get("status") != "ok":
        return {**tile, "state": "waiting", "currency": currency, "data_through": through}
    comparison = found.get("comparison") or {}
    credited = after.get("status") == "ok" and after.get("total") != found.get("total")
    return {**tile, "state": "connected", "currency": currency, "data_through": through, "month_to_date": found.get("total_display"),
            "after_credits": after.get("total_display") if credited else None, "start": found.get("effective_start"),
            "end": found.get("effective_end"), "change_pct": comparison.get("change_pct")}


def ai_sample_answer(conn, path: str, q: dict) -> dict:
    """The AI providers routes, answered from the sample database."""
    from .ingest import ai_providers as ai_source, ai_sample
    from .query import ai_providers as ai_view
    today = datetime.now(timezone.utc).date()
    days = int((q.get("days") or ["30"])[0]) if (q.get("days") or ["30"])[0] in ("7", "30", "60", "90") else 30
    which = (q.get("provider") or [""])[0] or None
    if which and which not in ai_source.PROVIDERS:
        raise ApiError(400, "provider must be one of " + ", ".join(ai_source.PROVIDERS))
    with clouds.bill("USD"):
        if path.endswith("people"):
            return {"people": ai_view.people(conn)[:2000]}
        if path.endswith("optimize"):
            return ai_view.recommendations(conn, today, ai_sample.COMMIT_CONTEXT)
        providers = [{**p, "state": "ok"} for p in ai_view.status(conn)]
        return {"providers": providers, "view": ai_view.view(conn, days, today, which), "tools": ai_view.tools(conn, today, which), "change": ai_view.change(conn, days, today, which),
                "insights": None if which else ai_view.insights(conn, days, today)}


def ai_cloud_facts(conn, days: int) -> list[tuple]:
    """(cloud, facts or None) for each connected cloud: its AI bill read as itself (`ai_bills.read_clouds`)."""
    from . import ai_bills
    return ai_bills.read_clouds(days, lambda: aicost.local_facts(conn, days, reference_day(conn)))


def ai_focus_rows(conn, days: int, sample: bool) -> tuple[list[dict], list[dict]]:
    """(rows, sources): every AI token charge under FOCUS 1.5 names, from the providers bought directly and from each cloud that is
    connected. The sample has no cloud bill."""
    from .query import ai_focus
    found = ai_focus.provider_rows(conn, days, datetime.now(timezone.utc).date())
    sources = [{"source": "direct", "name": "Bought directly", "state": "ok" if found else "no_data", "rows": len(found)}]
    for cloud, facts in () if sample else ai_cloud_facts(conn, days):
        rows = ai_focus.cloud_rows(facts) if facts else []
        found += rows
        sources.append({"source": cloud, "name": ai_focus.CLOUDS[cloud][0], "state": "unavailable" if facts is None else "ok" if rows else "no_data", "rows": len(rows),
                        **({"currency": facts.get("currency") or "USD"} if facts else {})})
    return found, sources


def ai_account_names() -> dict:
    """Each cloud's account, subscription or project names, for where a source is."""
    out = {}
    for cloud in clouds.CLOUDS:
        with clouds.using(cloud):
            try:
                out[cloud] = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if cloud_app.enabled() else {}
            except Exception:  # noqa: BLE001 - a name is only a label
                out[cloud] = {}
    return out


def ai_workload_sources(conn, sample: bool) -> tuple[list[dict], list[str], list[dict]]:
    """(what was found that a workload can be made of, the clouds that could not be read, the cloud applications around AI), for the last 30 days."""
    from .query import ai_workloads as view
    found, down, apps = view.provider_sources(conn, datetime.now(timezone.utc).date()), [], []
    for cloud, facts in () if sample else ai_cloud_facts(conn, view.DAYS):
        if facts is None:
            down.append(view.CLOUD_NAMES[cloud])
            continue
        with clouds.using(cloud):
            names = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if cloud_app.enabled() else engine.account_names(conn)
        found += view.cloud_sources(facts, names)
        apps += view.cloud_apps(facts)
    return found, down, apps


def ai_commit_context(conn, source_label: str) -> dict:
    """For the AI providers' "buy through what you already have" advice: the AWS credits used on the last 30 days of the AWS bill, and
    whether Azure is connected. Read only when there is direct API spend to move."""
    out: dict = {"aws": None, "azure": None}
    try:
        with clouds.using("aws"), clouds.bill("USD"):
            s = cloud_app.status() if cloud_app.enabled() else data_status(conn, source_label)
            through = s.get("data_through")
            if through:
                last = date.fromisoformat(through)
                ask = {"kind": "explore", "start": (last - timedelta(days=29)).isoformat(), "end": (last + timedelta(days=1)).isoformat(),
                       "granularity": "total", "group_by": None}
                used = Orchestrator(conn).run_query({**ask, "credits": "exclude"})["result"]
                paid = Orchestrator(conn).run_query(ask)["result"]
                if used.get("status") == "ok" and paid.get("status") == "ok":
                    credits = int((Decimal(str(used["total"])) - Decimal(str(paid["total"]))) * 10**9)
                    out["aws"] = {"credits_nanos": max(credits, 0), "data_through": through}
    except Exception:  # noqa: BLE001 - advice without the AWS figure is still advice
        log.warning("AI providers: AWS credits could not be read: %s", traceback.format_exc(limit=2))
    try:
        out["azure"] = {"connected": workspace_tile(conn, "azure", source_label, figures=False).get("state") in ("connected", "waiting")}
    except Exception:  # noqa: BLE001
        pass
    return out


def kubernetes_everywhere(conn, db_path, priced: bool = True) -> dict:
    """Every cluster CostLens knows, in every cloud: what it cost (on its own bill's currency, or at list price when the bill is not
    here), whether its collector reports, what it still lacks and what there is to change. For the Kubernetes workspace."""
    from .query import kube_prices, kubernetes, kubernetes_rules
    from .workflow import kube_connect
    rows, clouds_seen, totals, waiting = [], [], {"cards": 0, "priced": 0}, {}
    for cloud in clouds.CLOUDS:
        with clouds.using(cloud):
            try:
                summaries = kubernetes_summaries(db_path)
            except Exception:  # noqa: BLE001
                summaries = []
            bill = kubernetes_bill(conn, 30) if (priced and (cloud == "aws" or cloud_app.enabled())) else {"status": "no_data"}
            ready = {c["cluster"]: c for c in kube_connect.clusters(conn, summaries, bill, cloud)}
            billed = {c["name"]: c for c in bill.get("clusters") or []} if bill.get("status") == "ok" else {}
            measured = {x["cluster"] for x in summaries}
            for name in [n for n, c in ready.items() if n not in measured and n not in billed and not c.get("last_report")]:
                waiting[name] = ready.pop(name)  # a key made but never used belongs to no cloud yet: listed once, below
            if not (ready or billed):
                continue
            with clouds.bill(bill.get("currency")):
                changes = kubernetes_rules.check(summaries, bill, cloud)
            per = {}
            for card in changes["cards"]:
                p = per.setdefault(card["cluster"], {"cards": 0, "nanos": 0})
                p["cards"] += 1
                p["nanos"] += (card.get("monthly_savings_nanos") or 0) if card["counted"] else 0
            servers = [n for x in summaries for n in x.get("nodes") or [] if n.get("compute") not in kubernetes.SERVERLESS]
            unbilled = [n for n in servers if not billed]
            listed = kube_prices.hourly(cloud, unbilled) if (priced and unbilled) else {}
            by_cluster = {x["cluster"]: x for x in summaries}
            clouds_seen.append(cloud)
            for name in sorted(set(ready) | set(billed)):
                b, r, s = billed.get(name), ready.get(name) or {}, by_cluster.get(name) or {}
                nodes = [n for n in s.get("nodes") or [] if n.get("compute") not in kubernetes.SERVERLESS]
                list_nanos = sum(kube_prices.monthly_nanos(listed.get((n.get("instance_type") or "", n.get("region") or ""))) or 0 for n in nodes) if not b else 0
                with clouds.bill(bill.get("currency")):
                    cost = b["total"] if b else None
                    saving = money_of(per.get(name, {}).get("nanos")) if per.get(name, {}).get("nanos") else None
                with clouds.bill("USD"):
                    listed_text = money_of(list_nanos) if list_nanos else None
                rows.append({"cluster": name, "cloud": cloud, "kind": {"aws": "EKS", "gcp": "GKE", "azure": "AKS"}[cloud], "region": s.get("region") or (", ".join(b["regions"]) if b else ""),
                             "nodes": len(nodes) or None, "serverless": sorted({kubernetes.SERVERLESS[n["compute"]] for n in s.get("nodes") or [] if n.get("compute") in kubernetes.SERVERLESS}),
                             "cost_30_days": cost, "list_monthly": listed_text, "reporting": r.get("reporting", False), "last_report": r.get("last_report"),
                             "todo": r.get("todo") or [], "ready": r.get("ready", False), "changes": per.get(name, {}).get("cards", 0), "saving": saving})
                totals["cards"] += per.get(name, {}).get("cards", 0)
    for name, r in sorted(waiting.items()):
        rows.append({"cluster": name, "cloud": None, "kind": "", "region": "", "nodes": None, "serverless": [], "cost_30_days": None, "list_monthly": None,
                     "reporting": False, "last_report": None, "todo": r.get("todo") or [], "ready": False, "changes": 0, "saving": None})
    return {"clusters": rows, "clouds": clouds_seen, "totals": {**totals, "clusters": len(rows), "reporting": sum(1 for r in rows if r["reporting"])}}


def money_of(nanos: int) -> str:
    from .query.money_text import money
    return money(nanos)


def kpi_kit():
    """The KPI list of the cloud being used, and the prefix its targets are kept under."""
    from . import clouds
    return {"azure": (azure_kpi_tracker, "azure:"), "gcp": (gcp_kpi_tracker, "gcp:")}.get(clouds.current(), (kpi_tracker, ""))


def written_goals(conn) -> list[dict]:
    """The goals people wrote for the cloud this request is in. A goal keeps its cloud in its saved text; one without is an AWS goal."""
    found = []
    for r in conn.execute("SELECT id, spec, words FROM kpi_goals ORDER BY id"):
        spec = json.loads(r["spec"])
        if spec.pop("cloud", "aws") == clouds.current():
            found.append({"id": r["id"], "spec": spec, "words": r["words"]})
    return found


def kept_goal(spec: dict) -> str:
    return json.dumps(spec if clouds.current() == "aws" else {**spec, "cloud": clouds.current()})


def gcp_path(path: str) -> bool:
    return path in GCP_PATHS or path.startswith(GCP_PREFIXES)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


savings_plans_client = purchases.client  # the AWS client that buys a Savings Plan; tests put their own here
def documentation_client():
    """The model that reads documentation into suggestions; tests put their own here."""
    from .agent.investigator import make_client
    return make_client()


fetch_repository = repositories.download  # one read-only download from GitHub; tests put their own archive here


def make_handler(db_path: str, source_label: str):
    extra_hosts = hosting.allowed_hosts()

    class Handler(BaseHTTPRequestHandler):
        server_version = "CostLens"
        sys_version = ""

        def log_message(self, fmt, *args):  # keep request logs free of bodies
            log.info("%s %s", self.command, self.path.split("?")[0])

        # ---------------------------------------------------------- plumbing
        def _headers(self, status: int, ctype: str, length: int | None, cache: bool = False, packed: bool = False, forever: bool = False, day: bool = False):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if length is not None:  # None streams until the connection closes
                self.send_header("Content-Length", str(length))
            if packed:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            # the owner's answer page is the one page with forms: they post to it, and nowhere else (seen live: form-action 'none' blocked them)
            self.send_header("Content-Security-Policy", CSP.replace("form-action 'none'", "form-action 'self'") if self.path.split("?")[0] == "/owner/answer" else CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "private, max-age=31536000, immutable" if forever else "private, max-age=86400" if day else "no-cache" if cache else "no-store")
            if extra_hosts:  # only ever reached over HTTPS through the login proxy
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.end_headers()

        def _save(self) -> None:
            """Store changes before the answer is sent. Without a disk of its own, the host may stop right after the answer."""
            flush = getattr(getattr(self, "conn", None), "flush", None)
            if flush:
                flush()

        def _login(self) -> bool:
            """Handle a sign-in address, or send a visitor without a session to the sign-in page. True when answered."""
            if not login.enabled():
                return False
            try:
                self._check_host()
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message})
                return True
            path = urlparse(self.path).path
            answer = login.route(self.path, self.headers)
            if answer is None and path in ("/", "/index.html") and login.claims(self.headers) is None:
                wanted = re.fullmatch(r"/\?d=\d{1,12}", self.path)  # a link to a saved dashboard opens it after sign-in
                answer = login.route("/oauth2/login" + (f"?next={quote(self.path, safe='')}" if wanted else ""), self.headers)
            if answer is None:
                return False
            status, address, cookie, text = answer
            body = (text or "").encode()
            self.send_response(status)
            for name, value in (("Location", address), ("Set-Cookie", cookie)):
                if value:
                    self.send_header(name, value)
            for name, value in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                                ("Referrer-Policy", "no-referrer"), ("X-Content-Type-Options", "nosniff"), ("Strict-Transport-Security", "max-age=31536000")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
            return True

        def _json(self, status: int, payload) -> None:
            if status < 400:
                self._save()
            self._send(status, "application/json; charset=utf-8", json.dumps(payload, default=str).encode())

        def _send(self, status: int, ctype: str, body: bytes, **options) -> None:
            packed = login.enabled() and len(body) > 1400 and "gzip" in self.headers.get("Accept-Encoding", "")
            if packed:  # nothing in front of the app compresses answers there
                body = gzip.compress(body, 5)
            self._headers(status, ctype, len(body), packed=packed, **options)
            self.wfile.write(body)

        def _site(self) -> str:
            """The address users open: the first allowed host, or this request's host when there is none."""
            first = os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
            return "https://" + (first if first.lower() in extra_hosts else self.headers.get("Host", ""))

        def _check_host(self):
            host = self.headers.get("Host", "")
            if not _HOST_RE.match(host) and host.rsplit(":", 1)[0].lower() not in extra_hosts:
                raise ApiError(421, "Requests must use an allowed host.")

        def _body(self) -> dict:
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                raise ApiError(415, "Content-Type must be application/json")
            origin = self.headers.get("Origin")
            if origin:
                host = urlparse(origin).netloc
                if host != self.headers.get("Host") and host.lower() not in extra_hosts:  # behind CloudFront the Host is the API's own name
                    raise ApiError(403, "Cross-origin requests are not allowed.")
            length = int(self.headers.get("Content-Length") or 0)
            limit = 5 * 1024 * 1024 if urlparse(self.path).path in ("/api/workflow/change-previews", "/api/workflow/metrics") else \
                6 * 1024 * 1024 if urlparse(self.path).path == "/api/saas/upload" else MAX_BODY
            if length < 0 or length > limit:
                raise ApiError(413, "Request body too large.")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except json.JSONDecodeError as exc:
                raise ApiError(400, "Body is not valid JSON.") from exc
            if not isinstance(data, dict):
                raise ApiError(400, "Body must be a JSON object.")
            return data

        def _rules(self, conn, report, priced=None, detail=False) -> list:
            """The written policies with what they decided. An evaluation of the whole workspace is also written to the ledger."""
            rules = authored_rules.results(conn, report, detail=True)
            context = workflow_access.CURRENT.get()
            if context is None or (context.unrestricted and not context.teams):  # a person who sees some accounts only would make the others look removed
                try:
                    policy_ledger.record(conn, rules, priced)
                except Exception:  # noqa: BLE001 - the ledger must never keep the policies from being shown
                    log.error("ledger not written: %s", traceback.format_exc(limit=3))
            if not detail:
                for rule in rules:
                    rule.pop("resources", None)
            return rules

        def _azure_anomalies(self, conn, path: str, data: dict | None = None, user: str | None = None, orch=None):
            """Anomalies in the Azure workspace: CostLens's findings in the Azure cost export, answers to them, and email alerts.
            The hourly jobs step finds them; nothing here reads Azure or changes it."""
            from datetime import datetime, timezone
            from . import azure_anomalies as found
            from . import mail_ses
            if not cloud_app.enabled():
                raise ApiError(501, "Cost anomalies here need the cloud data lake.")
            cloud = "gcp" if clouds.is_gcp() else "azure"  # the Google Cloud workspace uses the same method on its own findings and alerts
            currency = cloud_app.gcp_currency() if cloud == "gcp" else cloud_app.azure_currency()

            def options():
                """What a new monitor can watch: the workspace's subscriptions or projects, tag or label keys, and business groups."""
                from .query import virtual_tags
                try:
                    scope = cloud_app.backend().scope
                except cloud_app.CloudUnavailable:
                    return {}
                names = dict(getattr(scope, "account_names", None) or {})
                return {"accounts": [{"id": a, "name": names.get(a) or a} for a in scope.accounts], "tag_keys": sorted(scope.tag_keys),
                        "groups": {key: virtual_tags.values(d) for key, d in virtual_tags.CURRENT.get().items()}}

            def page():
                with found.using(cloud):
                    return found.summary(conn, currency, bool(mail_ses.sender()), options())
            if data is None:
                if path != "/api/anomalies":
                    raise ApiError(404, "Not found")
                return self._json(200, {**page(), "read_only": False})
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            try:
                with found.using(cloud):
                    return self._azure_anomalies_change(conn, path, data, user, orch, found, now, page, options)
            except found.AlertError as exc:
                raise ApiError(400, str(exc)) from exc

        def _azure_anomalies_change(self, conn, path, data, user, orch, found, now, page, options=dict):
            """One change to the findings or alerts of the workspace's cloud (found.using is set by the caller)."""
            cloud = found._p()["cloud"]
            if path == "/api/anomalies/feedback":
                answer = found.set_feedback(conn, data.get("id"), str(data.get("feedback") or ""), user or "", now)
                orch.audit.record(f"{cloud}.anomalies.feedback", {"id": answer["id"], "feedback": answer["feedback"], "user": user})
            elif path == "/api/anomalies/alerts":
                alert = found.save_alert(conn, data, user or "", now)
                orch.audit.record(f"{cloud}.anomalies.alert", {"id": alert, "user": user})
            elif path == "/api/anomalies/alerts/remove":
                found.remove_alert(conn, data.get("id"))
                orch.audit.record(f"{cloud}.anomalies.alert_removed", {"id": data.get("id"), "user": user})
            elif path == "/api/anomalies/monitors":  # a monitor made in CostLens; nothing is created in the cloud
                can = options()
                if not can:
                    raise ApiError(409, "The bill has not been read yet, so there is nothing to watch.")
                made = found.save_monitor(conn, data, can["tag_keys"], list(can["groups"]), [a["id"] for a in can["accounts"]], user or "", now)
                orch.audit.record(f"{cloud}.anomalies.monitor", {"id": made, "dimension": str(data.get("dimension"))[:40], "user": user})
            elif path == "/api/anomalies/monitors/remove":
                found.remove_monitor(conn, data.get("id"))
                orch.audit.record(f"{cloud}.anomalies.monitor_removed", {"id": str(data.get("id"))[:20], "user": user})
            else:
                raise ApiError(404, "Not found")
            return self._json(200, {**page(), "read_only": False})

        def _azure_govern(self, conn, path: str, data: dict | None = None, user: str | None = None, orch=None):
            """Govern in the Azure workspace: written policies over the hourly Azure facts, their exceptions, suggestions, costs and
            ledger. Only az1: policies are read or changed here; nothing is changed in Azure."""
            from datetime import timedelta
            from .agent import azure_policy, policy_suggestions  # noqa: F401
            from .query import azure_policy_costs as azc
            from .query import policy_costs
            doc, why = azure_policy.load()
            backend = cloud_app.azure_backend()
            money = lambda n: azc.money(n, backend.currency)  # noqa: E731
            today = date.fromisoformat(backend.scope.reference_date)
            context = workflow_access.CURRENT.get()
            whole = context is None or (context.unrestricted and not context.teams)

            def rules(priced=None, detail=False):
                found = azure_policy.results(conn, doc, detail=True, why=why)
                if whole and doc is not None:
                    try:
                        policy_ledger.record(conn, found, priced, cloud="azure")
                    except Exception:  # noqa: BLE001 - the ledger must never keep the policies from being shown
                        log.error("Azure ledger not written: %s", traceback.format_exc(limit=3))
                if not detail:
                    for rule in found:
                        rule.pop("resources", None)
                return found

            if data is None:  # reading
                self._user()
                if path == "/api/govern":
                    return self._json(200, {"state": "ok" if doc else "unavailable", "reason": why, "cloud": "azure", "authored_rules": rules(),
                                            "policies": [], "violations": [], "guardrails": [], "window": None, "as_of": (doc or {}).get("read_at"),
                                            "totals": {"open_count": 0, "excepted_count": 0, "spend_display": money(0)},
                                            "policy_origin": "Written policies are checked against every Azure resource of their kind, from Azure Resource Graph and Azure Monitor, read every hour.",
                                            "method": {"Resources": "Azure Resource Graph: every property of every resource, read hourly",
                                                       "Usage": "Azure Monitor: the metrics saved policies name, one value a day",
                                                       "Cost": "The Azure cost export, last 30 days, in the bill's currency"}})
                if path == "/api/govern/suggestions":
                    found = azure_policy.suggestions(conn, doc)
                    if "costs=1" in urlparse(self.path).query.split("&") and found["suggestions"]:
                        asked = list({(o["id"]): {"kind": offer["kind"], "account": o["account"], "id": o["id"]} for offer in found["suggestions"] for o in offer["outliers"]}.values())[:2000]
                        priced = dict(zip((a["id"] for a in asked), azc.costs(backend, asked, today - timedelta(days=29), today + timedelta(days=1))["costs"]))
                        for offer in found["suggestions"]:
                            known = [priced.get(o["id"]) for o in offer["outliers"]]
                            offer["cost_display"] = money(sum(c["nanos"] for c in known if c))
                            offer["unpriced"] = sum(1 for c in known if not c)
                    for offer in found["suggestions"]:
                        offer["outliers"] = offer["outliers"][:5]
                    return self._json(200, found)
                if path == "/api/govern/ledger":
                    events = policy_ledger.closed(conn, today, "azure")
                    measured = {}
                    if events:
                        asked = list({e["resource_id"]: {"kind": e["kind"], "account": e["account"], "id": e["resource_id"]} for e in events}.values())
                        days = dict(zip((a["id"] for a in asked), azc.days(backend, asked, today - timedelta(days=120), today + timedelta(days=1))))
                        measured = {(e["kind"], e["account"], e["resource_id"], e["day"]): policy_ledger.measure(e, days.get(e["resource_id"]), today) for e in events}
                    return self._json(200, policy_ledger.view(conn, measured, today, money, cloud="azure"))
                if path == "/api/govern/costs":
                    groups = sorted(virtual_tags.CURRENT.get())
                    group = (parse_qs(urlparse(self.path).query).get("group") or [groups[0] if groups else ""])[0]
                    if group and group not in groups:
                        raise ApiError(400, "This business group no longer exists.")
                    if doc is None:
                        return self._json(200, {"state": "unavailable", "reason": why})
                    found_rules = azure_policy.results(conn, doc, detail=True)
                    wanted = azc.wanted(found_rules)
                    asked, start = wanted[:2000], today - timedelta(days=29)
                    found = azc.costs(backend, asked, start, today + timedelta(days=1), virtual_tags.CURRENT.get().get(group) if group else None) if asked else {"costs": [], "left_out": 0}
                    priced = policy_costs.priced(found_rules, asked, found, bool(group), money=money)
                    priced["left_out"] += len(wanted) - len(asked)
                    rules(priced)  # the ledger keeps today's cost with today's counts
                    for rule in priced["rules"].values():
                        rule.pop("item_nanos", None)
                    return self._json(200, {"state": "ok", "window": {"start": start.isoformat(), "end": today.isoformat()}, "group": group, "groups": groups, **priced})
                raise ApiError(404, "Not found")
            # changing CostLens's own records: Azure is never written to
            if path == "/api/govern/ask":  # answered from the facts and the policy results; nothing is applied
                return self._json(200, azure_policy.ask(data.get("question"), conn, doc, money))
            if path == "/api/govern/rules":
                instruction = data.get("instruction")
                if not isinstance(instruction, str) or not 0 < len(instruction.strip()) <= 1200:
                    raise ApiError(400, "Enter a policy of up to 1200 characters.")
                try:
                    key = azure_policy.key_for(cloud_app.compile_policy(instruction))
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                authored_rules.save(conn, instruction, key)
                orch.audit.record("govern.rule_saved", {"user": user, "rule_key": key[:300], "cloud": "azure"})
                return self._json(200, {"authored_rules": rules()})
            if path in ("/api/govern/suggestions/accept", "/api/govern/suggestions/dismiss"):
                key = data.get("key")
                offer = next((o for o in azure_policy.suggestions(conn, doc)["suggestions"] if o["key"] == key), None) if isinstance(key, str) else None
                if offer is None:
                    raise ApiError(400, "This suggestion is no longer offered. Ask for the suggestions again.")
                if path.endswith("/dismiss"):
                    conn.execute("INSERT INTO gov_suggestions_dismissed VALUES (?, ?, ?) ON CONFLICT(rule_key) DO NOTHING", (key, user, utc_now()))
                    orch.audit.record("govern.suggestion_dismissed", {"user": user, "rule_key": key[:300]})
                    return self._json(200, {"dismissed": True})
                authored_rules.save(conn, offer["instruction"], key)
                orch.audit.record("govern.suggestion_accepted", {"user": user, "rule_key": key[:300]})
                return self._json(200, {"authored_rules": rules()})
            if path in ("/api/govern/rules/exception", "/api/govern/rules/exception/end"):
                if path.endswith("/end"):
                    mine = {r["id"] for r in conn.execute("SELECT id FROM gov_rule_exceptions WHERE rule_key LIKE 'az1:%' AND ended_at IS NULL")}
                    if type(data.get("id")) is not int or data["id"] not in mine or not authored_rules.end_exception(conn, data["id"]):
                        raise ApiError(400, "This exception has already ended.")
                    orch.audit.record("govern.rule_exception_ended", {"user": user, "id": data["id"]})
                else:
                    key, place = data.get("rule_key"), {k: data.get(k) for k in ("id", "account", "region")}
                    rule = next((r for r in azure_policy.results(conn, doc) if r["rule_key"] == key), None) if isinstance(key, str) else None
                    if rule is None or not any({k: str(i[k]) for k in place} == place for i in rule["failed_items"]):
                        raise ApiError(400, "This resource is no longer non-compliant with this policy.")
                    try:
                        until = authored_rules.add_exception(conn, key, place, data.get("owner"), data.get("reason"), data.get("expires_on"), user, today)
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("govern.rule_exception", {"user": user, "rule_key": key[:300], "resource": str(place["id"])[:300], "account": place["account"], "expires_on": until})
                return self._json(200, {"authored_rules": rules()})
            if path == "/api/govern/rules/remove":
                key = data.get("rule_key")
                if not isinstance(key, str) or not key.startswith(azure_policy.PREFIX) or len(key) > 20000 or not authored_rules.remove(conn, key):
                    raise ApiError(400, "This policy no longer exists.")
                orch.audit.record("govern.rule_removed", {"user": user, "rule_key": key[:300]})
                return self._json(200, {"authored_rules": rules()})
            raise ApiError(404, "Not found")

        def _gcp_govern(self, conn, path: str, data: dict | None = None, user: str | None = None, orch=None):
            """Govern in the Google Cloud workspace: written policies over Google's hourly resource list, their exceptions, costs and ledger.
            Only gcp1: policies are read or changed here; nothing is changed in Google Cloud."""
            from .agent import gcp_policy
            from .query import policy_costs
            from .query.azure_policy_costs import money as shown
            if not cloud_app.enabled():
                raise ApiError(501, "Google Cloud is read through the cloud data lake, which is not connected here.")
            try:
                backend = cloud_app.gcp_backend()
                currency = backend.currency
            except cloud_app.CloudUnavailable:  # no billing rows yet: policies still check the resources, without cost
                backend, currency = None, "INR"
            doc, why = gcp_policy.load(backend)
            money = lambda n: shown(n, currency)  # noqa: E731
            today = date.fromisoformat(backend.scope.reference_date) if backend else reference_day(conn)
            context = workflow_access.CURRENT.get()
            whole = context is None or (context.unrestricted and not context.teams)
            by_id = {r["id"]: r for r in (doc or {}).get("resources") or []}

            def priced_rules():
                found = gcp_policy.results(conn, doc, detail=True, why=why)
                asked = list({(i["kind"], i["account"], i["id"]): {"kind": i["kind"], "account": i["account"], "id": i["id"]}
                              for rule in found for i in rule.get("resources", [])}.values())
                costs = [{"nanos": by_id[a["id"]]["cost_nanos"], "groups": {"": by_id[a["id"]]["cost_nanos"]}}
                         if a["id"] in by_id and by_id[a["id"]]["cost_nanos"] is not None else None for a in asked]
                return found, policy_costs.priced(found, asked, {"costs": costs, "left_out": 0}, False, money=money)

            def rules(detail=False):
                found, priced = priced_rules()
                if whole and doc is not None:
                    try:
                        policy_ledger.record(conn, found, priced, cloud="gcp")
                    except Exception:  # noqa: BLE001 - the ledger must never keep the policies from being shown
                        log.error("GCP ledger not written: %s", traceback.format_exc(limit=3))
                if not detail:
                    for rule in found:
                        rule.pop("resources", None)
                return found

            if data is None:
                self._user()
                if path == "/api/govern":
                    return self._json(200, {"state": "ok" if doc else "unavailable", "reason": why, "cloud": "gcp", "authored_rules": rules(),
                                            "policies": [], "violations": [], "guardrails": [], "window": None, "as_of": (doc or {}).get("read_at"),
                                            "totals": {"open_count": 0, "excepted_count": 0, "spend_display": money(0)},
                                            "policy_origin": "Written policies are checked against every Google Cloud resource of their kind, from Cloud Asset Inventory and Compute Engine, read every hour.",
                                            "method": {"Resources": "Cloud Asset Inventory and Compute Engine: every resource, its labels and details, read hourly",
                                                       "Cost": "The Cloud Billing export, last 30 days, after discounts, in the bill's currency"}})
                if path == "/api/govern/suggestions":
                    found = gcp_policy.suggestions(conn, doc)
                    for offer in found["suggestions"]:
                        offer["outliers"] = offer["outliers"][:5]
                    return self._json(200, found)
                if path == "/api/govern/ledger":
                    return self._json(200, policy_ledger.view(conn, {}, today, money, cloud="gcp"))
                if path == "/api/govern/costs":
                    if doc is None:
                        return self._json(200, {"state": "unavailable", "reason": why})
                    found, priced = priced_rules()
                    for rule in priced["rules"].values():
                        rule.pop("item_nanos", None)
                    return self._json(200, {"state": "ok", "window": {"start": (today - timedelta(days=29)).isoformat(), "end": today.isoformat()}, "group": "", "groups": [], **priced})
                raise ApiError(404, "Not found")
            if path == "/api/govern/ask":
                return self._json(200, gcp_policy.ask(data.get("question"), conn, doc, money))
            if path in ("/api/govern/suggestions/accept", "/api/govern/suggestions/dismiss"):
                key = data.get("key")
                offer = next((o for o in gcp_policy.suggestions(conn, doc)["suggestions"] if o["key"] == key), None) if isinstance(key, str) else None
                if offer is None:
                    raise ApiError(400, "This suggestion is no longer offered. Ask for the suggestions again.")
                if path.endswith("/dismiss"):
                    conn.execute("INSERT INTO gov_suggestions_dismissed VALUES (?, ?, ?) ON CONFLICT(rule_key) DO NOTHING", (key, user, utc_now()))
                    orch.audit.record("govern.suggestion_dismissed", {"user": user, "rule_key": key[:300], "cloud": "gcp"})
                    return self._json(200, {"dismissed": True})
                authored_rules.save(conn, offer["instruction"], key)
                orch.audit.record("govern.suggestion_accepted", {"user": user, "rule_key": key[:300], "cloud": "gcp"})
                return self._json(200, {"authored_rules": rules()})
            if path == "/api/govern/rules":
                instruction = data.get("instruction")
                if not isinstance(instruction, str) or not 0 < len(instruction.strip()) <= 1200:
                    raise ApiError(400, "Enter a policy of up to 1200 characters.")
                try:
                    key = gcp_policy.key_for(cloud_app.compile_policy(instruction))
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                authored_rules.save(conn, instruction, key)
                orch.audit.record("govern.rule_saved", {"user": user, "rule_key": key[:300], "cloud": "gcp"})
                return self._json(200, {"authored_rules": rules()})
            if path in ("/api/govern/rules/exception", "/api/govern/rules/exception/end"):
                if path.endswith("/end"):
                    mine = {r["id"] for r in conn.execute("SELECT id FROM gov_rule_exceptions WHERE rule_key LIKE 'gcp1:%' AND ended_at IS NULL")}
                    if type(data.get("id")) is not int or data["id"] not in mine or not authored_rules.end_exception(conn, data["id"]):
                        raise ApiError(400, "This exception has already ended.")
                    orch.audit.record("govern.rule_exception_ended", {"user": user, "id": data["id"]})
                else:
                    key, place = data.get("rule_key"), {k: data.get(k) for k in ("id", "account", "region")}
                    rule = next((r for r in gcp_policy.results(conn, doc) if r["rule_key"] == key), None) if isinstance(key, str) else None
                    if rule is None or not any({k: str(i[k]) for k in place} == place for i in rule["failed_items"]):
                        raise ApiError(400, "This resource is no longer non-compliant with this policy.")
                    try:
                        until = authored_rules.add_exception(conn, key, place, data.get("owner"), data.get("reason"), data.get("expires_on"), user, today)
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("govern.rule_exception", {"user": user, "rule_key": key[:300], "resource": str(place["id"])[:300], "account": place["account"], "expires_on": until})
                return self._json(200, {"authored_rules": rules()})
            if path == "/api/govern/rules/remove":
                key = data.get("rule_key")
                if not isinstance(key, str) or not key.startswith(gcp_policy.PREFIX) or len(key) > 20000 or not authored_rules.remove(conn, key):
                    raise ApiError(400, "This policy no longer exists.")
                orch.audit.record("govern.rule_removed", {"user": user, "rule_key": key[:300]})
                return self._json(200, {"authored_rules": rules()})
            raise ApiError(404, "Not found")

        def _code_rules(self, conn) -> tuple[list, dict]:
            """The written policies the code check can use, and what a new breach of each does to a pull request.
            AWS policies check aws_ resources, Azure policies (az1:) azurerm_ resources and Google Cloud policies (gcp1:) google_ resources, in one check."""
            from .agent import azure_policy, code_check, gcp_policy, policy_language
            rules = []
            for saved in conn.execute("SELECT rule_key, instruction FROM gov_authored_rules ORDER BY created_at, rule_key"):
                for prefix, module in ((azure_policy.PREFIX, azure_policy), (gcp_policy.PREFIX, gcp_policy)):
                    if saved["rule_key"].startswith(prefix):
                        try:
                            rules.append({"key": saved["rule_key"], "text": saved["instruction"], "spec": module.spec_of(saved["rule_key"])})
                        except (ValueError, json.JSONDecodeError):
                            pass
                        break
                else:
                    if saved["rule_key"].startswith("v1:") or saved["rule_key"] in code_check.OLDER:
                        spec = code_check.OLDER.get(saved["rule_key"]) or json.loads(saved["rule_key"][3:])
                        rules.append({"key": saved["rule_key"], "text": saved["instruction"], "spec": policy_language.validate(spec)})
            modes = {r["rule_key"]: r["mode"] for r in conn.execute("SELECT rule_key, mode FROM gov_rule_pull_requests") if r["mode"] in code_check.MODES}
            return rules, modes

        def _code_prices(self, rows, notes) -> dict | None:
            from .agent import code_check
            asks = code_check.asks(rows, os.environ.get("AWS_REGION") or "")
            if not asks:
                return {}
            azure = [a for a in asks if str(a.get("what", "")).startswith("azure_")]
            google = [a for a in asks if str(a.get("what", "")).startswith("gcp_")]
            aws = [a for a in asks if a not in azure and a not in google]
            found: dict = {}
            if azure:  # the public Azure retail price list, in US dollars like the AWS list prices
                from .query import azure_prices
                found.update(zip((tuple(sorted(a.items())) for a in azure), azure_prices.prices(azure)))
            if google:  # Google's public price catalogue, kept in the lake once a day by the jobs function
                from .ingest import gcp_prices
                held = gcp_prices.load()
                if held is None:
                    notes.append("Google Cloud prices are not read yet, so Google Cloud resources are not priced.")
                found.update(zip((tuple(sorted(a.items())) for a in google), gcp_prices.prices(google, held or {})))
                azure = azure + google  # either list is enough to price something
            if aws and cloud_app.enabled():
                try:
                    found.update(zip((tuple(sorted(a.items())) for a in aws), cloud_app.code_prices(aws)))
                except cloud_app.CloudUnavailable:
                    notes.append("The AWS price list could not be read, so " + ("AWS resources are not priced." if azure else "nothing is priced."))
                    if not azure:
                        return None
            elif aws:
                return None if not azure else found
            return found

        def _owner(self, method: str) -> None:
            """The page a resource owner opens from their email: what would change, and two buttons. The answer is a POST, so a mail
            system that opens links to check them cannot answer for the owner. Only this page and the decision it names are reachable."""
            from html import escape
            from .workflow import decisions
            conn = None

            def page(status: int, title: str, *parts: str) -> None:
                body = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<meta name="robots" content="noindex"><title>CostLens</title><link rel="stylesheet" href="/static/owner.css"></head><body><main>'
                        f'<p class="brand">CostLens</p><h1>{escape(title)}</h1>{"".join(parts)}</main></body></html>').encode()
                self._send(status, "text/html; charset=utf-8", body)

            try:
                self._check_host()
                conn = self.conn = connect(db_path)
                if method == "GET":
                    token = (parse_qs(urlparse(self.path).query).get("t") or [""])[0]
                    d, _, why = decisions.by_token(conn, token)
                else:
                    length = int(self.headers.get("Content-Length") or 0)
                    if not self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded") or not 0 < length <= 8192:
                        return page(400, "This answer could not be read.", "<p>Open the link in your email again.</p>")
                    form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
                    token, said, note = (form.get("t") or [""])[0], (form.get("answer") or [""])[0], (form.get("note") or [""])[0]
                    if said == "moved":  # not their resource: they name the owner, who is asked instead
                        from . import mail_ses
                        try:
                            d, owner, fresh = decisions.hand_over(conn, token, (form.get("owner") or [""])[0], utc_now())
                        except ValueError as exc:
                            d, _, _ = decisions.by_token(conn, token)
                            if d:
                                return self._owner_form(page, d, token, escape, str(exc))
                            return page(400, "Your answer was not recorded.", f"<p>{escape(str(exc))}</p>")
                        self._save()
                        problem = self._mail_owners(mail_ses, decisions, d, {owner: fresh}, self._person(d.get("owner_asked_by") or d["decided_by"]))
                        Orchestrator(conn).audit.record("decision.owner_handed_over", {"recommendation_id": d["recommendation_id"], "to": owner})
                        return page(200, "Thank you. They are asked instead.", f"<p>{escape(owner)} gets the same question" + (", but the email could not be sent; the team is told in CostLens." if problem else ".") + "</p>")
                    try:
                        d = decisions.answer(conn, token, {"yes": True, "no": False}.get(said, said), note, utc_now())
                    except ValueError as exc:
                        if "Say why" in str(exc):
                            d, _, _ = decisions.by_token(conn, token)
                            if d:
                                return self._owner_form(page, d, token, escape, str(exc))
                        return page(400, "Your answer was not recorded.", f"<p>{escape(str(exc))}</p>")
                    self._save()
                    Orchestrator(conn).audit.record("decision.owner_answer", {"recommendation_id": d["recommendation_id"], "owners": decisions.owners_of(d), "answer": d["owner_state"]})
                    if d["status"] == "waiting_owner":  # one of two owners said yes
                        return page(200, "Thank you. Your yes is recorded.", "<p>The change goes ahead once the other owner says yes too.</p>")
                    if d["owner_state"] == "confirmed":
                        return page(200, "Thank you. The change can go ahead.", f"<p>{escape(d['choice_label'])} for {escape(d['resource_id'])} is recorded as confirmed by you. The team is told in CostLens.</p>")
                    return page(200, "Thank you. It stays as it is.", f"<p>{escape(d['resource_id'])} is kept, with your reason. It will be looked at again in three months.</p>")
                if d is None:
                    return page(410 if why == "expired" else 404, "This link does not work any more.",
                                "<p>It may have been used already, it may have expired, or a newer email replaced it. Ask the person who wrote to you to send it again.</p>")
                return self._owner_form(page, d, token, escape, "")
            except ApiError as exc:
                return self._json(exc.status, {"error": exc.message})
            except Exception:  # noqa: BLE001
                log.error("owner page error: %s", traceback.format_exc(limit=3))
                return page(500, "Something went wrong.", "<p>Nothing was recorded. Try the link again later.</p>")
            finally:
                if conn is not None:
                    conn.close()

        @classmethod
        def _named(cls, found):
            """Decisions as people read them: who decided, approved, asked and did each step by email address, never an internal id."""
            rows = found if isinstance(found, list) else [found]
            ids = {v for d in rows if d for k in ("decided_by", "approved_by", "done_by", "owner_asked_by") for v in [d.get(k)]
                   if isinstance(v, str) and _PERSON_ID.fullmatch(v)} | {e.get("by") for d in rows if d for e in d.get("history") or []
                                                                     if isinstance(e.get("by"), str) and _PERSON_ID.fullmatch(e["by"])}
            if not ids:
                return found
            emails = {}
            try:
                from .workflow import users
                if users.available():
                    for p in users.listing(users.client(), users.pool()):
                        for key in (p["id"], p["sub"]):
                            if key in ids and p.get("email"):
                                emails[key] = p["email"]
            except Exception:  # noqa: BLE001 - shown as "a CostLens user" instead
                pass
            name = lambda v: emails.get(v, "a CostLens user") if isinstance(v, str) and _PERSON_ID.fullmatch(v) else v  # noqa: E731
            out = [None if d is None else {**d, **{k: name(d.get(k)) for k in ("decided_by", "approved_by", "done_by", "owner_asked_by")},
                                           "history": [{**e, "by": name(e.get("by"))} for e in d.get("history") or []]} for d in rows]
            return out if isinstance(found, list) else out[0]

        @staticmethod
        def _person(user: str) -> str:
            """The email address of a signed-in person, for what an owner reads; never their internal id."""
            if "@" in (user or "") or user in ("local", "CostLens"):
                return user
            try:
                from .workflow import users
                if users.available():
                    for p in users.listing(users.client(), users.pool()):
                        if user in (p["id"], p["sub"]) and p.get("email"):
                            return p["email"]
            except Exception:  # noqa: BLE001 - the owner still gets the email
                pass
            return "A CostLens user"

        def _mail_owners(self, mail_ses, decisions, saved: dict, tokens: dict, asked_by: str) -> str:
            """One email to each owner asked, each with their own link; the first problem, or "". Each email is written to the outbox
            first, so one that fails now is sent again by the hourly job."""
            from . import outbox
            ids = [outbox.queue(self.conn, owner, *decisions.owner_email(saved, f"{self._site()}/owner/answer?t={token}", asked_by, False, owner),
                                kind="owner", ref=saved["recommendation_id"], key=hashlib.sha256(token.encode()).hexdigest())
                   for owner, token in tokens.items()]
            done = outbox.deliver(self.conn, mail_ses.send, ids)
            return next(iter(done["problems"].values()), "")

        def _briefed(self, conn, decisions, saved: dict) -> dict:
            """The AI summary the owner is sent, written once per decision from its facts; without it the owner gets the facts alone."""
            if saved.get("brief") or not cloud_app.enabled():
                return saved
            brief = cloud_app.owner_brief("\n".join(f"{k}: {v}" for k, v in decisions.facts(saved)))
            return decisions.with_brief(conn, saved["recommendation_id"], brief) if brief else saved

        def _owner_form(self, page, d, token, escape, problem: str) -> None:
            from .workflow import decisions
            to = decisions.by_token(self.conn, token)[1] or d["owner"]
            others = [o for o in decisions.owners_of(d) if o != to]
            rows = decisions.facts(d) + [("Asked by", self._person(d.get("owner_asked_by") or d["decided_by"]))] + ([("Also asked", " and ".join(others) + " (both must say yes)")] if others else [])
            facts = "".join(f"<dt>{escape(k)}</dt><dd>{escape(str(v))}</dd>" for k, v in rows)
            brief = f'<p class="brief">{escape(d["brief"])}</p><p class="small">Summary written by CostLens\'s AI from the facts below.</p>' if d.get("brief") else ""
            return page(200, "Can this change go ahead?", f"<p>You are named as the owner of this resource. Nothing changes until you answer.</p>{brief}<dl>{facts}</dl>",
                        f'<p class="problem" role="alert">{escape(problem)}</p>' if problem else "",
                        f'<form method="post" action="/owner/answer"><input type="hidden" name="t" value="{escape(token)}">'
                        '<label for="note">Reason <span>(needed if it should stay)</span></label><textarea id="note" name="note" rows="3" maxlength="1000"></textarea>'
                        '<div class="buttons"><button name="answer" value="yes" class="yes">Yes, go ahead</button><button name="answer" value="no">No, keep it</button></div></form>'
                        f'<form method="post" action="/owner/answer" class="moved"><input type="hidden" name="t" value="{escape(token)}">'
                        '<label for="owner">Not your resource? Name its owner and they are asked instead</label>'
                        '<input id="owner" name="owner" type="email" maxlength="254" placeholder="owner@company.com">'
                        '<div class="buttons"><button name="answer" value="moved">Ask them instead</button></div></form>'
                        f'<p class="small">This link works once. It was sent to {escape(to)}.</p>')

        def _pipeline(self) -> None:
            """The one route a pipeline key opens: would the code of this pull request pass, and what would it cost. No session is used or made."""
            from .agent import code_check, code_credit
            from .agent.orchestrator import AuditLog
            from .query import policy_costs
            from .workflow import pipeline_keys
            conn = None
            try:
                self._check_host()
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    raise ApiError(415, "Content-Type must be application/json")
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= PIPELINE_MAX_BODY:
                    raise ApiError(413, "The request is empty or too large.")
                conn = self.conn = connect(db_path)
                sent = self.headers.get("Authorization", "")
                key = pipeline_keys.verify(conn, sent[7:].strip() if sent.startswith("Bearer ") else None)
                if key is None:
                    raise ApiError(401, "This key is not valid. Make a pipeline key in CostLens: Govern, Code, Pull requests.")
                if not pipeline_keys.within_limit(conn, key):
                    raise ApiError(429, "This key was used too often in the last hour. Try again later.")
                try:
                    data = json.loads(self.rfile.read(length))
                except ValueError as exc:
                    raise ApiError(400, "The request is not JSON.") from exc
                author, event, merged = code_check.who(data)
                if event == "closed":  # the pull request was merged or closed: nothing to check, only who gets the credit
                    repository, number = code_check.closed(data)
                    known = code_credit.close(conn, repository, number, merged)
                    pipeline_keys.used(conn, key, repository, "merged" if merged else "closed")
                    AuditLog(conn).record("pipeline.pull_request_closed", {"key": key["name"], "repository": repository, "pull_request": number, "merged": merged, "known": known})
                    return self._json(200, {"result": "pass", "closed": True, "merged": merged, "markdown": "", "annotations": []})
                repository, number, before, after = code_check.request(data)
                base, head = code_check.read(before)[0], code_check.read(after)
                rules, modes = self._code_rules(conn)
                notes = list(head[1])
                found = code_check.pull_request(base, head[0], rules, modes, self._code_prices(base + head[0], notes), os.environ.get("AWS_REGION") or "", policy_costs.money)
                credit = code_credit.record(conn, repository, number, author, found) if number else None
                pipeline_keys.used(conn, key, repository, found["result"])
                AuditLog(conn).record("pipeline.code_check", {"key": key["name"], "repository": repository, "pull_request": number, "result": found["result"],
                                                              "new_breaches": len(found["new_breaches"]), "resources": found["resources"]})
                self._json(200, {"result": found["result"], "markdown": code_check.comment(found, credit), "annotations": code_check.annotations(found),
                                 "summary": {"new_breaches": len(found["new_breaches"]), "fixed": len(found["fixed"]), "not_known": len(found["unknown"]), "avoided": len(credit["avoided"]) if credit else 0,
                                             "monthly_change": found["cost"]["display"] if found["priced"] else None, "resources": found["resources"]}, "notes": [str(n)[:300] for n in notes][:10]})
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception:  # noqa: BLE001
                log.error("unhandled pipeline error: %s", traceback.format_exc(limit=3))
                self._json(500, {"error": "Internal error. Check the server log."})
            finally:
                if conn is not None:
                    conn.close()

        def _teams(self) -> None:
            """The one route Microsoft Teams calls. The token is checked in full before the message is read; the answer is sent later, by the chat worker."""
            from .chat import teams, worker
            try:
                self._check_host()
                config = teams.settings()
                if config is None:
                    raise ApiError(404, "Not found")
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    raise ApiError(415, "Content-Type must be application/json")
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= teams.MAX_BODY:
                    raise ApiError(413, "The message is empty or too large.")
                try:
                    activity = json.loads(self.rfile.read(length))
                except ValueError as exc:
                    raise ApiError(400, "The message is not JSON.") from exc
                if not isinstance(activity, dict):
                    raise ApiError(400, "The message is not JSON.")
                teams.verify(self.headers.get("Authorization", ""), activity, config["app_id"])
                asked = teams.read(activity, config["tenant_id"])
                if asked is not None:
                    worker.enqueue(asked, db_path)
                self._json(200, {})
            except PermissionError:
                self._json(403, {"error": "This request is not from Microsoft Teams for this bot."})
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message})
            except Exception:  # noqa: BLE001
                log.error("unhandled Teams error: %s", traceback.format_exc(limit=3))
                self._json(500, {"error": "Internal error. Check the server log."})

        def _slack(self, clicked: bool) -> None:
            """The two routes Slack calls: events (a message, a mention) and a click on a suggested question. The signature is checked
            on the raw body before anything is read; the answer is sent later, by the chat worker."""
            from urllib.parse import parse_qs
            from .chat import slack, worker
            try:
                self._check_host()
                config = slack.settings()
                if config is None:
                    raise ApiError(404, "Not found")
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= slack.MAX_BODY:
                    raise ApiError(413, "The message is empty or too large.")
                raw = self.rfile.read(length)
                slack.verify(self.headers.get("X-Slack-Request-Timestamp", ""), self.headers.get("X-Slack-Signature", ""), raw, slack.signing_secret())
                try:
                    body = json.loads((parse_qs(raw.decode()).get("payload") or ["null"])[0] if clicked else raw)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise ApiError(400, "The message could not be read.") from exc
                if not clicked and isinstance(body, dict) and body.get("type") == "url_verification":  # Slack checking the address, once, when it is set
                    return self._json(200, {"challenge": str(body.get("challenge") or "")[:200]})
                asked = slack.read_action(body, config) if clicked else slack.read(body, config)
                if asked is not None:
                    worker.enqueue(asked, db_path)
                self._json(200, {})
            except PermissionError:
                self._json(403, {"error": "This request is not from Slack for this app."})
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message})
            except Exception:  # noqa: BLE001
                log.error("unhandled Slack error: %s", traceback.format_exc(limit=3))
                self._json(500, {"error": "Internal error. Check the server log."})

        def _kubernetes_report(self) -> None:
            """The route a CostLens collector sends its hourly report to, with a pipeline key. It stores the report and answers 202; nothing is read back."""
            import io
            from .agent.orchestrator import AuditLog
            from .workflow import kube_reports, pipeline_keys
            conn = None
            try:
                self._check_host()
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    raise ApiError(415, "Content-Type must be application/json")
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= kube_reports.MAX_BODY:
                    raise ApiError(413, "The report is empty or too large.")
                conn = self.conn = connect(db_path)
                sent = self.headers.get("Authorization", "")
                key = pipeline_keys.verify(conn, sent[7:].strip() if sent.startswith("Bearer ") else None)
                if key is None:
                    raise ApiError(401, "This key is not valid. Connect the cluster on CostLens's Kubernetes page to make its key.")
                if not pipeline_keys.within_limit(conn, key):
                    raise ApiError(429, "This key was used too often in the last hour.")
                raw = self.rfile.read(length)
                if self.headers.get("Content-Encoding", "").lower() == "gzip":
                    try:
                        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(kube_reports.MAX_EXPANDED + 1)
                    except OSError as exc:
                        raise ApiError(400, "The report is not valid gzip.") from exc
                    if len(raw) > kube_reports.MAX_EXPANDED:
                        raise ApiError(413, "The report is too large.")
                try:
                    data = json.loads(raw)
                except ValueError as exc:
                    raise ApiError(400, "The report is not JSON.") from exc
                from .workflow import kube_connect
                bound = kube_connect.key_cluster(key["name"])
                if bound is not None and (data.get("cluster") if isinstance(data, dict) else None) != bound:  # a cluster's own key reports that cluster only
                    raise ApiError(403, f"This key is for the cluster {bound}. Set clusterName to {bound}, or connect this cluster on CostLens's Kubernetes page.")
                kept = kube_reports.store(kube_reports.Storage.default(db_path), data)
                pipeline_keys.used(conn, key, "kubernetes/" + kept["cluster"], "stored")
                AuditLog(conn).record("pipeline.kubernetes_report", {"key": key["name"], **kept})
                self._json(202, {"stored": True, **kept})
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception:  # noqa: BLE001
                log.error("unhandled kubernetes report error: %s", traceback.format_exc(limit=3))
                self._json(500, {"error": "Internal error. Check the server log."})
            finally:
                if conn is not None:
                    conn.close()

        def _automation_readers(self, conn):
            """How Actions reads the account (live, read-only) and what a resource costs on the bill. Neither can change anything."""
            if clouds.is_azure():  # the hourly Azure facts file and the Azure cost export; nothing in Azure is changed
                from datetime import timedelta
                from .agent import azure_policy
                from .query import azure_policy_costs as azc
                from .workflow import automations
                if not cloud_app.enabled():
                    raise PermissionError("Azure is read from the cloud data lake, which is not connected here.")
                doc, why = azure_policy.load()
                backend = cloud_app.azure_backend()
                today = date.fromisoformat(backend.scope.reference_date)
                return (lambda kinds: automations.azure_inventory(doc, why, kinds),
                        lambda resources: azc.costs(backend, resources, today - timedelta(days=29), today + timedelta(days=1)))
            if clouds.is_gcp():  # Google's hourly resource list and the billing export; nothing in Google Cloud is changed
                from .query import gcp_optimize, gcp_topology
                from .workflow import automations
                if not cloud_app.enabled():
                    raise PermissionError("Google Cloud is read from the cloud data lake, which is not connected here.")
                doc, why = gcp_topology.load()
                backend = cloud_app.gcp_backend()
                return (lambda kinds: automations.gcp_inventory(doc, why, kinds), lambda resources: gcp_optimize.costs(backend, resources))
            report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
            context = workflow_access.CURRENT.get()
            survey = lambda kinds: governance_inventory.survey(report, context, kinds=kinds)
            costs = (lambda resources: cloud_app.resource_costs(resources)) if cloud_app.enabled() else None
            return survey, costs

        def _suggestions(self, conn) -> dict:
            """Policies the account's own habits suggest, without the ones that are saved or were turned down."""
            from .agent import policy_suggestions
            report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
            try:
                inventory = governance_inventory.survey(report, workflow_access.CURRENT.get())
            except (PermissionError, ValueError) as exc:
                return {"state": "unavailable", "reason": "The account cannot be read here: " + str(exc), "suggestions": []}
            saved = governance_inventory.requested(conn)
            taken = [r["rule_key"] for r in conn.execute("SELECT rule_key FROM gov_authored_rules")] + [r["rule_key"] for r in conn.execute("SELECT rule_key FROM gov_suggestions_dismissed")]
            notes = list(dict.fromkeys(e for info in inventory.values() for e in info["errors"]))
            counts = [f"{len(info['records'])} {policy_suggestions.WHAT.get(kind, (kind, kind))[len(info['records']) != 1]}" for kind, info in sorted(inventory.items()) if info["records"]]
            return {"state": "ok", "suggestions": policy_suggestions.find(inventory, taken, [(kind, field) for kind, fields in saved.items() for field in fields]), "read": counts, "notes": notes[:5],
                    "rule": f"A habit needs at least {policy_suggestions.MIN_RESOURCES} resources of a kind, and {round(policy_suggestions.SHARE * 10)} in 10 of them doing the same."}

        def _optimize_rules(self, path: str, data: dict | None, user: str, orch) -> None:
            """The Optimize rules: everyone signed in reads them; only the CostLens team (COSTLENS_RULE_EDITORS) changes them.
            Customers and their administrators never edit a rule (owner's decision, 29 December 2026)."""
            from . import rules_store
            query = parse_qs(urlparse(self.path).query)
            cloud = "k8s" if path.startswith("/api/kubernetes/rules") or (data or {}).get("set") == "k8s" or (query.get("set") or [""])[0] == "k8s" else clouds.current()
            person = self._person(user)
            may = rules_store.may_edit(person)
            try:
                if path in ("/api/rules", "/api/kubernetes/rules"):
                    service = (query.get("service") or [""])[0]
                    if service and not re.fullmatch(r"[a-z0-9-]{1,60}", service):
                        raise ApiError(400, "Choose a service.")
                    docs = rules_store.of_service(cloud, service) if service else rules_store.documents(cloud)
                    evaluated = set()
                    if cloud == "aws":
                        from .query import optimization_rules
                        optimization_rules.ensure()
                        evaluated = set(optimization_rules.CHECKS)
                    keep = ("id", "title", "action", "service", "resource", "family", "enabled", "parameters", "sources", "source_url", "source_title",
                            "confidence", "why", "risk", "effort", "note", "version", "edited_by", "edited_at", "criteria")
                    if cloud == "azure":
                        from .query import azure_optimize
                        evaluated = {d["id"] for d in docs if azure_optimize.checked(d)}
                    if cloud == "gcp":
                        from .query import gcp_optimize
                        evaluated = {d["id"] for d in docs if gcp_optimize.checked(d)}
                    if cloud == "k8s":
                        from .query import kubernetes_rules
                        evaluated = {d["id"] for d in docs if kubernetes_rules.checked(d)}
                    rules = [{**{k: d.get(k) for k in keep if d.get(k) not in (None, "", [], {})}, **({"checked": d["id"] in evaluated} if cloud in ("aws", "azure", "gcp", "k8s") else {})}
                             for d in docs]
                    return self._json(200, {"cloud": cloud, "rules": rules, "service": service or None, "services": rules_store.services(cloud),
                                            "can_edit": may and rules_store.kind() == "dynamodb", "source": rules_store.source(cloud),
                                            "editable": list(rules_store.EDITABLE)})
                if path == "/api/rules/history":
                    rule = (query.get("id") or [""])[0]
                    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", rule):
                        raise ApiError(400, "Choose a rule.")
                    return self._json(200, {"cloud": cloud, "id": rule, "versions": rules_store.history(cloud, rule) if rules_store.kind() == "dynamodb" else []})
                if path == "/api/rules/edit":
                    if not may:
                        raise ApiError(403, "Rules are changed by the CostLens team only.")
                    rule, changes = data.get("id"), data.get("changes")
                    if not isinstance(rule, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", rule) or not isinstance(changes, dict) or not changes:
                        raise ApiError(400, "Choose a rule and what changes.")
                    if not isinstance(data.get("version"), int):
                        raise ApiError(400, "Open the rule again before changing it.")
                    saved = rules_store.write(cloud, rule, changes, person, str(data.get("note") or "").strip(), data["version"])
                    orch.audit.record("rules.edit", {"user": person, "cloud": cloud, "rule": rule, "version": saved["version"], "fields": sorted(changes)})
                    return self._json(200, {"rule": saved})
            except rules_store.RulesUnavailable as exc:
                raise ApiError(503, str(exc)) from exc
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
            except Exception as exc:  # noqa: BLE001 - a condition that failed: someone saved first
                if "ConditionalCheckFailed" in str(exc) or "TransactionCanceled" in type(exc).__name__ + str(exc):
                    raise ApiError(409, "Someone changed this rule since you opened it. Open it again.") from exc
                raise
            raise ApiError(404, "Not found")

        def _user(self) -> str:
            context = workflow_access.CURRENT.get()
            if context is not None:
                return context.user_id
            user = hosting.current_user(self.headers)
            if user is None:
                raise ApiError(401, "Sign in first.")
            return user

        def _stream_ask(self, orch, user: str, data: dict) -> None:
            """Send progress as one JSON object per line, then the full response."""
            self._headers(200, "application/x-ndjson; charset=utf-8", None)

            def send(event: dict) -> None:
                self.wfile.write(json.dumps(event, default=str).encode() + b"\n")
                self.wfile.flush()
            try:
                response = orch.ask(data["question"], data.get("previous") if isinstance(data.get("previous"), dict) else None,
                                    user_id=user, conversation_id=str(data.get("conversation_id") or "") or None, on_event=send,
                                    anomaly_id=data.get("anomaly_id") or None)
                self._save()
                send({"type": "done", "response": response})
            except (BrokenPipeError, ConnectionResetError):
                log.info("client left during a stream")
            except cloud_app.CloudUnavailable as exc:
                send({"type":"error","error":str(exc)})
            except Exception:  # noqa: BLE001 - headers are sent, so report inside the stream
                log.error("unhandled stream error: %s", traceback.format_exc(limit=3))
                send({"type": "error", "error": "Internal error. Check the server log."})

        def _dispatch(self, fn):
            conn = None
            access_token = None
            cloud_token = money = None
            self.conn = None
            try:
                self._check_host()
                path = urlparse(self.path).path
                try:  # the workspace the browser is in: AWS, or Azure from its own cost export
                    cloud_token = clouds.CLOUD.set(clouds.parse(self.headers.get(clouds.HEADER)))
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                if clouds.is_azure() and path.startswith("/api/") and not cloud_app.enabled() and path != "/api/azure":
                    raise cloud_app.CloudUnavailable("Azure is not connected to this CostLens server. It needs the cloud backend.")
                if clouds.is_gcp() and path.startswith("/api/") and not gcp_path(path):  # fail closed: a page not built for GCP never shows AWS figures
                    raise ApiError(404, "This is not available for Google Cloud yet. Nothing from AWS or Azure is shown in the GCP workspace.")
                if clouds.is_gcp() and path.startswith("/api/") and not cloud_app.enabled() and path != "/api/gcp":
                    raise cloud_app.CloudUnavailable("Google Cloud is not connected to this CostLens server. It needs the cloud backend.")
                money = clouds.bill(cloud_app.azure_currency() if clouds.is_azure() and path.startswith("/api/")
                                    else cloud_app.gcp_currency() if clouds.is_gcp() and path.startswith("/api/") and cloud_app.enabled() else None)  # every amount in that bill's currency
                money.__enter__()
                if login.enabled() and login.claims(self.headers) is None:
                    raise ApiError(401, "Your session ended. Sign in again.")
                if workflow_enabled() and path.startswith("/api/"):
                    context = workflow_access.resolve(self.headers)
                    access_token = workflow_access.CURRENT.set(context)
                    if self.command in ("POST", "DELETE") and not path.startswith("/api/workflow/"):
                        read_operations = {"/api/query", "/api/dashboard/plan", "/api/virtual-tags/preview", "/api/whatif", "/api/whatif/check", "/api/whatif/ask", "/api/activity", "/api/activity/ask", "/api/ask", "/api/ask/stream", "/api/budgets/forecast", "/api/forecast", "/api/forecast/accuracy", "/api/recommendations/investigate", "/api/recommendations/ask", "/api/recommendations/safety", "/api/commitments/analysis", "/api/govern/ask"}
                        personal = ("/api/conversations", "/api/reports", "/api/memories", "/api/agent/runs/")
                        if path not in read_operations and not path.startswith(personal):
                            context.require("admin" if path.startswith(("/api/budgets", "/api/cost-budgets", "/api/anomalies", "/api/govern", "/api/users", "/api/automations", "/api/kubernetes/connect", "/api/ai-providers/refresh", "/api/ai-providers/workloads", "/api/ai-providers/budgets", "/api/saas/refresh", "/api/saas/upload")) else "write")
                    # Legacy modules are being migrated to scoped providers. Fail closed
                    # for restricted users until a route enforces their exact scope.
                    if (not context.unrestricted or context.teams) and path == "/api/status":
                        return self._json(200, {"workflow_enabled": True, "workflow_stages": workflow_stages(), "backend": "cloud" if cloud_app.enabled() else "local",
                            "state": "scoped", "source": "Authorized workspace", "model": model_mode(),
                            "periods": [], "accounts": [{"account_id": a} for a in context.accounts], "sources": [],
                            "coverage": {"periods": []}, "delivery_issues": [], "data_through": None,
                            "reference_date": utc_now()[:10],
                            "note": "Account and team permissions apply to workspace views."})
                    if (not context.unrestricted or context.teams) and not path.startswith("/api/workflow/"):
                        raise PermissionError("Use the scoped workspace views for this account-limited role.")
                if cloud_app.enabled() and urlparse(self.path).path.startswith("/api/"):
                    self._user()
                conn = self.conn = connect(db_path)
                self.workspaces = workspace_access.WORKSPACES
                if path.startswith("/api/") and workflow_access.CURRENT.get() is not None:  # access is by workspace: refused here, whatever the page asks
                    self.workspaces = workspace_access.check(conn, workflow_access.CURRENT.get(), path, clouds.current(), self.command)
                virtual_tags.CURRENT.set(virtual_tags.load(conn))
                environment.publish(conn)  # what Memory says about the accounts of this workspace, for every report this request builds
                if path.startswith("/api/workflow/"):
                    if not workflow_enabled():
                        raise ApiError(404, "Workflow features are not enabled.")
                    result = workflow_api.dispatch(conn, workflow_access.CURRENT.get(), self.command, path,
                                                   self._body() if self.command == "POST" else None, parse_qs(urlparse(self.path).query))
                    return self._json(200, result)
                fn(conn)
            except workflow_storage.Conflict as exc:
                self._json(409, {"error": str(exc)})
            except PermissionError as exc:
                self._json(403, {"error": str(exc)})
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message})
            except QueryError as exc:
                self._json(400, {"error": str(exc)})
            except (aws_anomalies.AnomalyError, aws_budgets.BudgetError) as exc:
                self._json(400, {"error": str(exc)})
            except cloud_app.CloudUnavailable as exc:
                self._json(503,{"error":str(exc)})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception:  # noqa: BLE001
                log.error("unhandled error: %s", traceback.format_exc(limit=3))
                self._json(500, {"error": "Internal error. Check the server log."})
            finally:
                if money is not None:
                    money.__exit__()
                if cloud_token is not None:
                    clouds.CLOUD.reset(cloud_token)
                if access_token is not None:
                    workflow_access.CURRENT.reset(access_token)
                if conn is not None:
                    conn.close()

        # ---------------------------------------------------------- routes
        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/owner/answer":  # a resource owner's one-time link: no sign-in, the link itself is the key
                return self._owner("GET")
            if path == "/healthz":
                # Load balancers call this by IP, so it skips the host check. It reveals no data.
                try:
                    conn = connect(db_path)
                    conn.execute("SELECT 1").fetchone()
                    conn.close()
                except Exception:  # noqa: BLE001
                    return self._json(503, {"status": "unavailable"})
                return self._json(200, {"status": "ok"})
            if path.startswith("/charts/"):  # the collector's Helm chart repository: public, it holds no secret and no data
                from .workflow import kube_connect
                try:
                    self._check_host()
                    file, body = kube_connect.package()
                except ApiError as exc:
                    return self._json(exc.status, {"error": exc.message})
                except (OSError, RuntimeError):
                    return self._json(404, {"error": "Not found"})
                if path == "/charts/index.yaml":
                    return self._send(200, "text/yaml; charset=utf-8", kube_connect.index(self._site()).encode(), cache=True)
                if path == "/charts/" + file:
                    return self._send(200, "application/gzip", body, cache=True)
                return self._json(404, {"error": "Not found"})
            if self._login():
                return None
            if path == "/" or path == "/index.html":
                try:
                    self._check_host()
                except ApiError as exc:
                    return self._json(exc.status, {"error": exc.message})
                body = bundle()[0] if login.enabled() else (WEB_DIR / "index.html").read_bytes()
                return self._send(200, "text/html; charset=utf-8", body, cache=True)
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                if login.enabled() and name in bundle()[1]:
                    kind, body = bundle()[1][name]
                    return self._send(200, kind + "; charset=utf-8", body, forever=True)
                if name not in STATIC:
                    return self._json(404, {"error": "Not found"})
                if STATIC[name].startswith("font/"):  # a typeface never changes under the same name
                    return self._send(200, STATIC[name], (WEB_DIR / name).read_bytes(), forever=True)
                if name.startswith("logos/"):  # the first page shows them at once: kept a day, so they are not asked for again on every visit
                    return self._send(200, STATIC[name], (WEB_DIR / name).read_bytes(), day=True)
                if STATIC[name].startswith("image/"):
                    return self._send(200, STATIC[name], (WEB_DIR / name).read_bytes(), cache=True)
                return self._send(200, STATIC[name] + "; charset=utf-8", (WEB_DIR / name).read_bytes(), cache=True)

            def route(conn):
                def optimization_service():
                    values=parse_qs(urlparse(self.path).query).get("service",["all"])
                    if len(values)!=1:
                        raise QueryError("select one optimization service")
                    return values[0]
                if path == "/api/status" and clouds.current() not in self.workspaces:  # asked by the first page and the own workspaces: only what they need
                    return self._json(200, {"state": "no_access", "sign_out": login.enabled(), "workspaces": list(self.workspaces)})
                if path == "/api/status":
                    try:
                        s = cloud_app.status() if cloud_app.enabled() else data_status(conn, source_label)
                    except cloud_app.CloudUnavailable as exc:
                        if not (clouds.is_gcp() and "no cost has been copied" in str(exc)):
                            raise
                        # connected, before Google's first export rows: the pages that read the resource list still work
                        s = {"backend": "cloud", "state": "waiting", "waiting": str(exc), "source": "Google Cloud", "periods": [], "accounts": [], "sources": [],
                             "coverage": {"periods": []}, "delivery_issues": [], "data_through": None, "reference_date": utc_now()[:10]}
                    s["model"] = model_mode()
                    s["planned_modules"] = PLANNED_WORKERS
                    s["active_modules"] = ACTIVE_WORKERS
                    s["email"] = notify.describe()
                    s["workflow_enabled"] = workflow_enabled()
                    s["sign_out"] = login.enabled()
                    s["aws_writes"] = cloud_app.aws_writes_enabled()
                    s["workflow_stages"] = workflow_stages() if workflow_enabled() else []
                    return self._json(200, s)
                if cloud_app.enabled() and path == "/api/opportunities":
                    self._user()
                    return self._json(200,cloud_app.opportunities())
                if cloud_app.enabled() and path=="/api/optimize":
                    self._user()
                    query = parse_qs(urlparse(self.path).query)
                    views = query.get("view") or ["service:" + s for s in query.get("service", []) if s != "all"] or ["overview"]
                    if len(views) != 1 or not re.fullmatch(r"overview|commitments|governance|(ai/)?(overview|applications|application|unplaced|idle|idle:[a-z]{1,20}|section:[a-z]{1,20}|service:[a-z0-9_]{1,40})", views[0]):
                        raise ApiError(400, "Select one optimization view.")
                    if views[0].removeprefix("ai/") in ("applications", "application", "unplaced"):  # by application: the values of one business group
                        group, value = (query.get("group") or [""])[0], (query.get("value") or [""])[0]
                        known = virtual_tags.CURRENT.get()
                        one = views[0].removeprefix("ai/") == "application"
                        if group not in known or one != (value in virtual_tags.values(known[group])) or not one and value:
                            raise ApiError(400, "Choose a business group and one of its applications.")
                        return self._json(200, cloud_app.optimization(views[0], group, value))
                    return self._json(200, cloud_app.optimization(views[0]))
                if clouds.is_azure() and path.startswith("/api/govern") and not path.startswith("/api/govern/code"):
                    return self._azure_govern(conn, path)
                if clouds.is_gcp() and path.startswith("/api/govern") and not path.startswith("/api/govern/code"):
                    return self._gcp_govern(conn, path)
                if (clouds.is_azure() or clouds.is_gcp()) and path.startswith("/api/anomalies"):
                    return self._azure_anomalies(conn, path)
                if path == "/api/gcp/sources":  # Workspace tools for Google Cloud: what is read from Google, and how each hourly step went
                    self._user()
                    if not clouds.is_gcp():
                        raise ApiError(404, "Not found")
                    if not cloud_app.enabled():
                        raise ApiError(400, "Google Cloud is read through the cloud data lake, which is not connected here.")
                    from .workflow import azure_sources
                    return self._json(200, azure_sources.gcp_summary(conn))
                if path == "/api/azure/sources":  # Workspace tools for Azure: what is read from Azure, and how each hourly step went
                    self._user()
                    if not clouds.is_azure():
                        raise ApiError(404, "Not found")
                    if not cloud_app.enabled():
                        raise ApiError(400, "Azure is read through the cloud data lake, which is not connected here.")
                    from .workflow import azure_sources
                    return self._json(200, azure_sources.summary(conn))
                if path == "/api/govern":
                    self._user()
                    report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
                    governance_inventory.augment(conn, report, workflow_access.CURRENT.get())
                    report["authored_rules"] = self._rules(conn, report)
                    return self._json(200, report)
                if path == "/api/govern/suggestions":  # the habits of the account, offered as policies; with costs=1 also what the outliers cost
                    self._user()
                    found = self._suggestions(conn)
                    if "costs=1" in urlparse(self.path).query.split("&") and cloud_app.enabled() and found["suggestions"]:
                        from .query import policy_costs
                        asked = [dict(kind=offer["kind"], account=o["account"], id=o["id"]) for offer in found["suggestions"] for o in offer["outliers"]
                                 if policy_costs.ID.fullmatch(o["id"]) and re.fullmatch(r"\d{12}", o["account"])]
                        asked = [dict(pairs) for pairs in dict.fromkeys(tuple(a.items()) for a in asked)][:2000]
                        costs = dict(zip((tuple(a.items()) for a in asked), cloud_app.resource_costs(asked)["costs"])) if asked else {}
                        for offer in found["suggestions"]:
                            known = [costs.get(tuple(dict(kind=offer["kind"], account=o["account"], id=o["id"]).items())) for o in offer["outliers"]]
                            offer["cost_display"] = policy_costs.money(sum(c["nanos"] for c in known if c))
                            offer["unpriced"] = sum(1 for c in known if not c)
                    for offer in found["suggestions"]:
                        offer["outliers"] = offer["outliers"][:5]
                    return self._json(200, found)
                if path == "/api/govern/code":  # would the code of the connected repositories pass the written policies, and what would it cost
                    self._user()
                    from .agent import code_check
                    from .query import policy_costs
                    repos = [dict(r) for r in conn.execute("SELECT id, owner, name, branch, folder FROM repositories ORDER BY id")]
                    if not repos:
                        return self._json(200, {"state": "none"})
                    read, unknown = repositories.code(repos, fetch=fetch_repository)
                    rows, notes, sources = [], [], []
                    for one in read:
                        found, said = code_check.read(one["files"])
                        rows += [{**row, "file": f"{one['repository']}/{row['file']}"} for row in found]
                        notes += [f"{one['repository']}: {note}" for note in said]
                        sources.append({"name": one["repository"], "files": len(one["files"]), "resources": len(found)})
                    rows = rows[:code_check.MAX_ROWS]
                    rules, modes = self._code_rules(conn)
                    home = os.environ.get("AWS_REGION") or ""
                    prices = self._code_prices(rows, notes)
                    made = code_check.evaluate(rows, rules, prices, home, policy_costs.money)
                    later = {p["key"]: p["later"] for p in made["policies"]}
                    context = workflow_access.CURRENT.get()
                    text = lambda value, size: str(value)[:size]
                    return self._json(200, {"state": "ready", **made, "policies_saved": len(rules), "repositories": sources,
                                            "saved": [{"key": r["key"], "text": text(r["text"], 300), "kind": r["spec"]["service"], "mode": modes.get(r["key"], "warn"), "later": later.get(r["key"], False)} for r in rules],
                                            "can_edit": context is None or "admin" in workflow_access.ROLES[context.role],
                                            "unknown": [text(u, 300) for u in unknown][:20], "notes": [text(n, 300) for n in notes][:20]})
                if path == "/api/govern/code/credit":  # what developers avoided and fixed in pull requests, as an estimate at list price
                    self._user()
                    from .agent import code_credit
                    from .query import policy_costs
                    return self._json(200, code_credit.view(conn, policy_costs.money))
                if path in ("/api/rules", "/api/kubernetes/rules", "/api/rules/history"):  # the Optimize rules, read by everyone signed in
                    return self._optimize_rules(path, None, self._user(), None)
                if path == "/api/decisions":  # every decision on an Optimize recommendation, with what needs attention
                    self._user()
                    from . import alerts_sns, mail_ses
                    from .workflow import decisions
                    decisions.migrate(conn, utc_now())
                    rows = decisions.listing(conn, reference_day(conn), clouds.current())
                    context = workflow_access.CURRENT.get()
                    return self._json(200, {"decisions": self._named(rows), "families": decisions.families(clouds.current()), "cloud": clouds.current(), "can_edit": context is None or "write" in workflow_access.ROLES[context.role],
                                            "can_approve": may_approve(), "wrong_by_rule": decisions.wrong_by_rule(rows), "today": reference_day(conn).isoformat(),
                                            "overdue_days": decisions.OVERDUE_DAYS, "measure_days": decisions.MEASURE_DAYS, "emails_ready": bool(alerts_sns.topic()),
                                            "owner_mail": bool(mail_ses.sender())})
                if path == "/api/automations":  # Actions: the standing rules and what the last check of each found
                    self._user()
                    from .workflow import automations
                    context = workflow_access.CURRENT.get()
                    now = datetime.now(timezone.utc)
                    cloud = clouds.current()
                    return self._json(200, {"can_edit": context is None or "admin" in workflow_access.ROLES[context.role], "acting": False, "keep_tag": automations.KEEP_TAG,
                                            "catalog": automations.catalog(cloud), "cloud": cloud,
                                            "rules": [{**r, "latest": automations.latest(conn, r["id"]), "runs": automations.runs(conn, r["id"]), "next_run": automations.next_run(r["schedule"], now)}
                                                      for r in automations.stored(conn, cloud)]})
                if path == "/api/cost-budgets":  # budgets kept in CostLens, with what the last check found
                    self._user()
                    from . import alerts_sns
                    from .workflow import cost_budgets
                    context = workflow_access.CURRENT.get()
                    can_edit = context is None or "admin" in workflow_access.ROLES[context.role]
                    states = {}
                    if can_edit and alerts_sns.topic():
                        try:
                            states = alerts_sns.states(alerts_sns.client(), alerts_sns.topic())
                        except Exception:  # noqa: BLE001 - the list still opens when AWS does not answer
                            states = {}
                    found = cost_budgets.stored(conn, clouds.current())
                    return self._json(200, {"can_edit": can_edit, "alerts_ready": bool(alerts_sns.topic()), "today": reference_day(conn).isoformat(), "cloud": clouds.current(),
                                            "budgets": [{**b, "emails": [{"email": e, "state": states.get(e, "waiting" if alerts_sns.topic() else "off")} for e in b["emails"]] if can_edit else [],
                                                         "limit": b["limit_nanos"] // cost_budgets.NANOS_PER_CENT, "told": cost_budgets.history(conn, b["id"])} for b in found]})
                if path == "/api/users":  # who may sign in and with which role; only people who manage access may read it
                    self._user()
                    from .workflow import users
                    context = workflow_access.CURRENT.get()
                    if context is None or not users.available():
                        return self._json(200, {"available": False, "users": [], "roles": list(workflow_access.ROLES)})
                    context.require("admin")
                    people = users.listing(users.client(), users.pool())
                    given = workspace_access.stored(conn)
                    return self._json(200, {"available": True, "roles": list(workflow_access.ROLES), "can_grant_administrator": "owner" in workflow_access.ROLES[context.role],
                                            "workspaces": [{"id": w, "name": workspace_access.NAMES[w]} for w in workspace_access.WORKSPACES],
                                            "users": [{**{k: p[k] for k in ("id", "email", "role", "enabled", "waiting", "created")}, "you": context.user_id in (p["id"], p["sub"]),
                                                       "workspaces": list(workspace_access.WORKSPACES if p["role"] == "administrator" else given.get(p["sub"], workspace_access.WORKSPACES))} for p in people]})
                if path == "/api/govern/code/keys":  # the pipeline keys, without their secrets
                    self._user()
                    from .workflow import pipeline_keys
                    return self._json(200, {"keys": pipeline_keys.listing(conn), "per_hour": pipeline_keys.PER_HOUR})
                if path == "/api/govern/ledger":  # what was fixed, and what the bill says the fixes were worth
                    self._user()
                    from .query import policy_costs
                    today, measured = datetime.now(timezone.utc).date(), {}
                    events = [e for e in policy_ledger.closed(conn, today) if policy_costs.ID.fullmatch(e["resource_id"]) and e["kind"] in policy_costs.MARKS]
                    if cloud_app.enabled() and events:
                        asked = [dict(pairs) for pairs in dict.fromkeys(tuple(dict(kind=e["kind"], account=e["account"], id=e["resource_id"]).items()) for e in events)]
                        try:
                            days = dict(zip((tuple(a.items()) for a in asked), cloud_app.resource_days(asked)))
                            measured = {(e["kind"], e["account"], e["resource_id"], e["day"]): policy_ledger.measure(e, days.get(tuple(dict(kind=e["kind"], account=e["account"], id=e["resource_id"]).items())), today) for e in events}
                        except cloud_app.CloudUnavailable:
                            measured = {}  # the lines are still shown, without what the bill says
                    return self._json(200, policy_ledger.view(conn, measured, today, policy_costs.money))
                if path == "/api/govern/costs":  # what the non-compliant resources of the written policies cost, and per application
                    self._user()
                    if not cloud_app.enabled():
                        return self._json(200, {"state": "unavailable"})
                    from .query import policy_costs
                    groups = sorted(virtual_tags.CURRENT.get())
                    group = (parse_qs(urlparse(self.path).query).get("group") or [groups[0] if groups else ""])[0]
                    if group and group not in groups:
                        raise ApiError(400, "This business group no longer exists.")
                    report = cloud_app.governance()
                    governance_inventory.augment(conn, report, workflow_access.CURRENT.get())
                    rules = authored_rules.results(conn, report, detail=True)
                    wanted = policy_costs.wanted(rules)
                    asked = wanted[:2000]
                    found = cloud_app.resource_costs(asked, group) if asked else {"costs": [], "left_out": 0, "window": None}
                    priced = policy_costs.priced(rules, asked, found, bool(group))
                    priced["left_out"] += len(wanted) - len(asked)
                    self._rules(conn, report, priced)  # the ledger keeps today's cost with today's counts
                    for rule in priced["rules"].values():
                        rule.pop("item_nanos", None)
                    return self._json(200, {"state": "ok", "window": found.get("window"), "group": group, "groups": groups, **priced})
                if path == "/api/recommendations/reviews":
                    self._user()
                    services = parse_qs(urlparse(self.path).query).get("service", [])
                    if len(services) != 1:
                        raise ApiError(400, "Select one service.")
                    found = recommendation_reviews.reviews(conn, services[0])
                    from .workflow import decisions  # each recommendation's decision, for the badge in the list
                    decisions.migrate(conn, utc_now())
                    for row in conn.execute("SELECT data FROM decisions WHERE service = ?", (services[0],)):
                        d = json.loads(row[0])
                        if decisions.cloud_of(d) != clouds.current():
                            continue  # the other workspace's decision
                        found["reviews"].setdefault(d["recommendation_id"], {"investigation": None, "outcome": None})["decision"] = {
                            "choice": d["choice"], "label": d["choice_label"], "status": d["status"], "attention": decisions.attention(d, reference_day(conn))}
                    return self._json(200, {**found, "investigation_available": cloud_app.enabled()})
                if cloud_app.enabled() and path in ("/api/optimize","/api/govern"):
                    raise ApiError(501,"This module is not connected to the cloud backend yet.")
                if path == "/api/commitments/purchases" and clouds.is_azure():  # Azure savings plans ordered through CostLens
                    self._user()
                    from .workflow import azure_purchases
                    return self._json(200, {"enabled": azure_purchases.enabled() and cloud_app.enabled(), "configured": azure_purchases.configured(),
                                            "setup": azure_purchases.SETUP, "can_buy": may_buy(), "currency": cloud_app.azure_currency(),
                                            "limit": str(azure_purchases.limit(cloud_app.azure_currency() or "") or ""), "purchases": azure_purchases.listing(conn)})
                if path == "/api/commitments/purchases" and clouds.is_gcp():  # Google committed use discounts ordered through CostLens
                    self._user()
                    from .workflow import gcp_purchases
                    backend = cloud_app.gcp_backend() if cloud_app.enabled() else None
                    return self._json(200, {"enabled": gcp_purchases.enabled() and cloud_app.enabled(), "configured": gcp_purchases.configured(),
                                            "setup": gcp_purchases.SETUP, "can_buy": may_buy(), "limit_vcpu": gcp_purchases.limit(),
                                            "projects": [p for p in (backend.scope.accounts if backend else ()) if p != "(no project)"],
                                            "plans": gcp_purchases.PLANS, "types": gcp_purchases.TYPES, "purchases": gcp_purchases.listing(conn)})
                if path == "/api/commitments/policy":  # the coverage policy: what it is set to, and what each daily check found
                    self._user()
                    if clouds.is_azure() or clouds.is_gcp():
                        raise ApiError(501, "The coverage policy is built for AWS Savings Plans so far.")
                    from .workflow import coverage_policy
                    return self._json(200, {"enabled": purchases.enabled() and cloud_app.enabled(), "can_buy": may_buy(), "limit_usd": str(purchases.limit()),
                                            "policies": coverage_policy.listing(conn), "checks": coverage_policy.checks(conn)})
                if path == "/api/commitments/purchases":  # what was ordered through CostLens, and whether this person may buy
                    self._user()
                    return self._json(200, {"enabled": purchases.enabled() and cloud_app.enabled(), "can_buy": may_buy(), "limit_usd": str(purchases.limit()), "purchases": purchases.listing(conn),
                                            "fix_first": fix_first(conn) if cloud_app.enabled() and purchases.enabled() else None})
                if path == "/api/commitments/analysis":  # Purchase Analyzer: where one analysis stands
                    if not cloud_app.enabled():
                        raise ApiError(501, "Purchase Analyzer needs the cloud data lake (AWS Cost Explorer).")
                    self._user()
                    return self._json(200, cloud_app.commitments("sp_analysis", {"id": (parse_qs(urlparse(self.path).query).get("id") or [""])[0]}))
                if path == "/api/commitments":
                    if not cloud_app.enabled():
                        raise ApiError(501, "Commitments needs the cloud data lake (AWS Cost Explorer).")
                    self._user()
                    query = parse_qs(urlparse(self.path).query)
                    if any(len(v) != 1 for v in query.values()):
                        raise ApiError(400, "Give each selector once.")
                    values = {k: v[0] for k, v in query.items()}
                    page = values.pop("page", "sp_overview")
                    return self._json(200, cloud_app.commitments(page, values))
                if path == "/api/anomalies":
                    if cloud_app.enabled():
                        values = parse_qs(urlparse(self.path).query).get("days", ["30"])
                        if len(values) != 1 or values[0] not in ("7", "30", "90"):
                            raise ApiError(400, "Select 7, 30 or 90 days.")
                        return self._json(200, {**aws_anomalies.backend().summary(int(values[0])), "read_only": not cloud_app.aws_writes_enabled()})
                    return self._json(200, anomalies.summary(conn))
                if path == "/api/optimize":
                    from .optimization_view import for_service
                    return self._json(200,for_service(optimize.summary(conn),optimization_service()))
                user = self._user()
                if path == "/api/conversations":
                    return self._json(200, {"conversations": session.list_conversations(conn, user)})
                m = re.match(r"^/api/conversations/([0-9a-f]{16})$", path)
                if m:
                    found = session.get_conversation(conn, user, m.group(1))
                    if not found:
                        raise ApiError(404, "Conversation not found")
                    return self._json(200, found)
                if path == "/api/memories":
                    return self._json(200, {"memories": session.list_memories(conn, user)})
                if path == "/api/reports":
                    return self._json(200, {"reports": session.list_reports(conn, user)})
                m = re.match(r"^/api/reports/(\d+)$", path)
                if m:
                    found = session.get_report(conn, user, int(m.group(1)))
                    if not found:
                        raise ApiError(404, "Report not found")
                    return self._json(200, found)
                if path == "/api/agent/runs":
                    return self._json(200, session.runs_summary(conn))
                if (clouds.is_azure() or clouds.is_gcp()) and path.startswith("/api/budgets"):  # only the budgets kept in CostLens; AWS Budgets is never read here
                    if path != "/api/budgets":
                        raise ApiError(404, "Not found")
                    gcp = clouds.is_gcp()
                    return self._json(200, {"source": "costlens_gcp" if gcp else "costlens_azure", "cloud": clouds.current(), "budgets": [], "read_only": True,
                                            "today": reference_day(conn).isoformat(),
                                            "currency": (cloud_app.gcp_currency() if gcp else cloud_app.azure_currency()) if cloud_app.enabled() else None})
                if path == "/api/budgets":
                    if cloud_app.enabled():
                        return self._json(200, {**aws_budgets.backend().summary(), "read_only": not cloud_app.aws_writes_enabled()})
                    return self._json(200, {"budgets": budgets.list_status(conn), "outbox": budgets.outbox(conn),
                                            "email": notify.describe(), "forecast": budgets.org_forecast(conn)})
                if cloud_app.enabled() and path == "/api/budgets/detail":
                    names = parse_qs(urlparse(self.path).query).get("name", [])
                    if len(names) != 1:
                        raise ApiError(400, "Select one budget.")
                    return self._json(200, aws_budgets.backend().detail(names[0]))
                if path == "/api/dimensions":
                    return self._json(200, {**(cloud_app.cached_dimensions() if cloud_app.enabled() else engine.dimension_values(conn)), "virtual": cloud_app.virtual_values()})
                if path == "/api/pins":
                    pins = [{"id": r["id"], "title": r["title"], "query": json.loads(r["query_json"]),
                             "created_at": r["created_at"]}
                            for r in conn.execute("SELECT * FROM pins ORDER BY id DESC")]
                    return self._json(200, {"pins": pins})
                if path == "/api/virtual-tags":
                    context = workflow_access.CURRENT.get()
                    return self._json(200, {"tags": virtual_tags.listing(conn), "fields": virtual_tags.fields(), "operators": virtual_tags.OPERATORS,
                                            "can_edit": context is None or "write" in workflow_access.ROLES[context.role]})
                if path == "/api/whatif/sections":
                    self._user()
                    account = parse_qs(urlparse(self.path).query).get("account", [""])[0]
                    if account and not re.fullmatch(ACCOUNT_FORMS[clouds.current()], account):
                        raise ApiError(400, "Choose an account from the list.")
                    return self._json(200, Orchestrator(conn).what_if_sections(account))
                if path == "/api/repositories":
                    self._user()
                    rows = [dict(r) for r in conn.execute("SELECT id, owner, name, branch, folder, added_by FROM repositories ORDER BY id")]
                    found, unknown = repositories.read(rows, fetch=fetch_repository)
                    context = workflow_access.CURRENT.get()
                    text = lambda value, size: str(value)[:size]
                    return self._json(200, {"can_edit": context is None or "write" in workflow_access.ROLES[context.role], "unknown": [text(u, 300) for u in unknown][:20],
                                            "repositories": [{"id": r["id"], "name": f"{r['owner']}/{r['name']}", "branch": r["branch"], "folder": r["folder"], "added_by": r["added_by"]} for r in rows],
                                            "topologies": [{"name": text(t["name"], 120), "repository": text(t["repository"], 220), "description": text(t["description"], 400), "resources": int(t["resources"]), "display": None,
                                                            "boxes": [{"id": text(b["id"], 300), "label": text(b["label"], 40), "kind": text(b["kind"], 40), "column": int(b["column"]), "count": int(b["count"])} for b in t["boxes"]],
                                                            "edges": [[text(a, 300), text(b, 300)] for a, b in t["edges"]]} for t in found]})
                if path == "/api/topology/suggestions":  # what the documentation suggests for the map; nothing changes until an administrator accepts
                    self._user()
                    from .workflow import documentation
                    account = parse_qs(urlparse(self.path).query).get("account", [""])[0]
                    if not re.fullmatch(ACCOUNT_FORMS.get(clouds.current(), r"\d{12}"), account):
                        raise ApiError(400, "Choose an account from the list.")
                    return self._json(200, documentation.page(conn, account, conn.execute("SELECT count(*) FROM repositories").fetchone()[0], may_buy()))
                if path == "/api/topology":
                    self._user()
                    account = parse_qs(urlparse(self.path).query).get("account", [""])[0]
                    if account and not re.fullmatch(ACCOUNT_FORMS.get(clouds.current(), r"\d{12}"), account):
                        raise ApiError(400, "Choose an account from the list.")
                    if not cloud_app.enabled():
                        raise ApiError(400, "The topology is read from AWS, which is not connected here.")
                    size = {"azure": 36, "gcp": 30}.get(clouds.current(), 12)  # a subscription or project ID is longer than an AWS account ID
                    if clouds.is_azure() or clouds.is_gcp():  # read hourly by the jobs function (Resource Graph, Cloud Asset Inventory), remembered like the AWS map
                        from .workflow import architecture
                        now = utc_now()
                        found = None if parse_qs(urlparse(self.path).query).get("refresh", [""])[0] == "1" else architecture.latest(conn, account or None)
                        live = cloud_app.topology(account or None)  # the picture is drawn from the latest hourly read
                        if not architecture.fresh(found, now) or found["account"] != live["account"]:
                            architecture.remember(conn, live, now)
                        found = {**live, "memory": architecture.latest(conn, live["account"])["memory"], "config": {}}
                    else:
                        from .workflow import architecture  # the remembered map; read again from AWS when a day old or when asked
                        now = utc_now()
                        found = None if parse_qs(urlparse(self.path).query).get("refresh", [""])[0] == "1" else architecture.latest(conn, account or None)
                        if not architecture.fresh(found, now) or (account and found["account"] != account):
                            live = cloud_app.topology(account or None)
                            architecture.remember(conn, live, now)
                            try:  # usage from CloudWatch; a map without it is still a map
                                from .agent.cloud_tools import _read_clients
                                architecture.read_usage(conn, live["account"], _read_clients(), now)
                            except Exception as exc:  # noqa: BLE001
                                log.warning("usage read: %s", type(exc).__name__)
                            found = architecture.latest(conn, live["account"])
                    memory = found["memory"]
                    said = architecture.corrections(conn, found["account"])  # what an administrator corrected in Memory: names, descriptions, what is part of what
                    found = {**found, "topologies": architecture.corrected(found["topologies"], said)}
                    text = lambda value, size: str(value)[:size]
                    named = {part: t["name"] for t in found["topologies"] for part in (t["key"], *t["parts"])}  # an application is called what the corrected map calls it
                    change = lambda rows: [{"resource": text(r["resource"], 200), "label": text(r["label"], 80), "kind": text(r["kind"], 40), "app": text(named.get(r["app"], r["app"]), 80)} for r in rows][:20]
                    return self._json(200, {"memory": None if memory is None else {"scanned_at": text(memory["scanned_at"], 30), "first_scanned_at": text(memory["first_scanned_at"], 30), "scans": int(memory["scans"]),
                                                       "applications": int(memory["applications"]), "resources": int(memory["resources"]), "links": int(memory["links"]),
                                                       "new_count": int(memory["new_count"]), "gone_count": int(memory["gone_count"]), "new": change(memory["new"]), "gone": change(memory["gone"]),
                                                       "usage": {"read_at": text(memory["usage"]["read_at"], 30) if memory["usage"]["read_at"] else None, "read": int(memory["usage"]["read"]),
                                                                 "idle_count": int(memory["usage"]["idle_count"]), "idle": change(memory["usage"]["idle"])}},
                                            "config": {text(k, 30): text(v, 120) for k, v in list((found.get("config") or {}).items())[:12]},
                                            "account": text(found["account"], size), "accounts": [{"id": text(a["id"], size), "name": text(a.get("name") or "", 80)} for a in found["accounts"]][:200],
                                            "others": int(found.get("others") or 0), "unknown": [text(u, 240) for u in found.get("unknown") or []][:20], "notes": [text(u, 300) for u in found.get("notes") or []][:5],
                                            "can_edit": may_buy(),
                                            "topologies": [{"key": text(t["key"], 80), "parts": [text(p, 80) for p in t["parts"]][:20], "correction": ({k: text(said[t["key"]][k], 400) for k in ("name", "description", "by", "at")} if t["key"] in said else None),
                                                            "mapped_as": ({k: text(v, 400) for k, v in t["mapped_as"].items()} if t["mapped_as"] else None),
                                                            "name": text(t["name"], 80), "description": text(t["description"], 400), "resources": int(t["resources"]), "display": display(t["nanos"]) if t["nanos"] >= 5_000_000 else "less than 1 cent" if t["nanos"] else None,
                                                            "boxes": [{"id": text(b["id"], 200), "label": text(b["label"], 40), "kind": text(b["kind"], 40), "column": int(b["column"]), "count": int(b["count"])} for b in t["boxes"]],
                                                            "edges": [[text(a, 200), text(b, 200)] for a, b in t["edges"]]} for t in found["topologies"]]})
                if path == "/api/whatif/stopped":
                    self._user()
                    return self._json(200, Orchestrator(conn).stopped_servers())
                if path == "/api/kpis":
                    self._user()
                    today = reference_day(conn)
                    group = parse_qs(urlparse(self.path).query).get("group", [""])[0]
                    if group and group != "account" and not re.fullmatch(r"v?tag:[A-Za-z0-9_:/.-]{1,128}", group):
                        raise ApiError(400, "Choose a group from the list.")
                    live = cloud_app.enabled()
                    written = written_goals(conn)
                    context = workflow_access.CURRENT.get()
                    can_edit = context is None or "write" in workflow_access.ROLES[context.role]
                    if clouds.is_azure() or clouds.is_gcp():  # the own KPIs and the cloud's KPI list, in the bill's currency, with their own targets
                        if not live:
                            raise ApiError(400, f"The {clouds.name()} KPIs are read from the data lake, which is not connected here.")
                        kit, prefix = kpi_kit()
                        facts, tracked = cloud_app.kpi_facts(group, written)
                        targets = {r["kpi"][len(prefix):]: r["target"] for r in conn.execute("SELECT kpi, target FROM kpi_targets WHERE kpi LIKE ?", (prefix + "%",))}
                        names = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if group == "account" else {}
                        with clouds.bill(facts.get("currency")):
                            made = kpis.report(facts, targets, today)
                            listed = kpi_tracker.report(tracked if tracked.get("rows") is not None else {"rows": []}, targets, today, names, written, kit=kit)
                        return self._json(200, {**made, "tracker": listed, "group": group, "can_edit": can_edit})
                    facts, tracked = cloud_app.kpi_facts(group, written) if live else (kpis.local_facts(conn, today), {"rows": []})
                    names = ({a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if live else engine.account_names(conn)) if group == "account" else {}
                    targets = {r["kpi"]: r["target"] for r in conn.execute("SELECT kpi, target FROM kpi_targets WHERE kpi NOT LIKE 'azure:%' AND kpi NOT LIKE 'gcp:%'")}
                    return self._json(200, {**kpis.report(facts, targets, today), "tracker": kpi_tracker.report(tracked, targets, today, names, written), "group": group, "can_edit": can_edit})
                if path == "/api/azure":
                    self._user()
                    try:
                        period = azure_costs.check_period(parse_qs(urlparse(self.path).query).get("period", ["mtd"])[0])
                    except ValueError as exc:
                        raise ApiError(400, "Choose this month, last month, 30 days or 90 days.") from exc
                    facts = cloud_app.azure_facts(period) if cloud_app.enabled() else azure_costs.local_facts()
                    return self._json(200, azure_costs.report(facts, period, date.today()))
                if path == "/api/gcp":
                    self._user()
                    try:
                        period = gcp_costs.check_period(parse_qs(urlparse(self.path).query).get("period", ["mtd"])[0])
                    except ValueError as exc:
                        raise ApiError(400, "Choose this month, last month, 30 days or 90 days.") from exc
                    try:
                        facts = cloud_app.gcp_facts(period) if cloud_app.enabled() else gcp_costs.local_facts()
                    except cloud_app.CloudUnavailable as exc:
                        if "no cost has been copied" in str(exc):
                            facts = {"connected": True, "currencies": []}  # connected, before Google's first export rows
                        elif "not connected" in str(exc):
                            facts = {"connected": False}
                        else:
                            raise
                    return self._json(200, gcp_costs.report(facts, period, date.today()))
                if path == "/api/environment":  # Memory, the shared part: what an administrator told every agent about the accounts
                    try:
                        names = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if cloud_app.enabled() else engine.account_names(conn)
                    except Exception as exc:  # noqa: BLE001 - what is stated is still shown
                        logging.getLogger(__name__).warning("environment: the accounts were not listed: %s", type(exc).__name__)
                        names = {}
                    from .workflow import documentation
                    return self._json(200, {**environment.page(conn, names, may_buy()), "pages": documentation.fact_page(conn, conn.execute("SELECT count(*) FROM repositories").fetchone()[0])})
                if path in ("/api/showback", "/api/showback.csv"):  # the month's bill by the groups of a business group; closed months are chargeback
                    self._user()
                    from .query import bill, showback
                    asked = parse_qs(urlparse(self.path).query)
                    try:
                        month = bill.check_month(asked.get("month", [""])[0], date.today())
                    except ValueError as exc:
                        raise ApiError(400, "Choose this month or one of the 24 before it, as YYYY-MM.") from exc
                    group = asked.get("group", [""])[0]
                    if group and not re.fullmatch(r"[a-z0-9_]{1,40}", group):
                        raise ApiError(400, "This business group no longer exists.")
                    found = showback_page(conn, month, group)
                    if path == "/api/showback":
                        return self._json(200, found)
                    if found.get("status") != "ok":
                        raise ApiError(409, found.get("reason") or "There is no statement for this month yet.")
                    return self._send(200, "text/csv; charset=utf-8", showback.csv(found).encode())
                if path == "/api/bill":  # from usage to the bill: steps that add up to the amount billed, and for AWS the month's invoices
                    self._user()
                    from .query import bill
                    try:
                        month = bill.check_month(parse_qs(urlparse(self.path).query).get("month", [""])[0], date.today())
                    except ValueError as exc:
                        raise ApiError(400, "Choose this month or one of the 24 before it, as YYYY-MM.") from exc
                    return self._json(200, bill_strip(month))
                if path == "/api/kubernetes":  # Kubernetes cost from the bill: clusters, namespaces, workloads and idle capacity
                    self._user()
                    from .query import kubernetes
                    try:
                        days = kubernetes.check_days(int(parse_qs(urlparse(self.path).query).get("days", ["30"])[0]))
                    except ValueError as exc:
                        raise ApiError(400, "Choose 7, 30 or 90 days.") from exc
                    found = kubernetes_bill(conn, days)
                    try:  # what the CostLens collector measured in this cloud's clusters, kept in the state bucket
                        summaries = kubernetes_summaries(db_path)
                        found["usage"] = kubernetes.usage(summaries)
                        found["node_view"] = kubernetes.nodes(summaries, found, clouds.current()) if summaries else None
                        if found["node_view"] and any(r["cost_nanos"] is None for r in found["node_view"]["nodes"]):  # no bill for them: list prices
                            from .query import kube_prices
                            unpriced = [n for x in summaries for n in x.get("nodes") or [] if n.get("compute") not in kubernetes.SERVERLESS]
                            found["node_view"] = kubernetes.nodes(summaries, found, clouds.current(), kube_prices.hourly(clouds.current(), unpriced))
                        found["labels"] = kubernetes.by_label(summaries, found) if summaries else None
                    except Exception:  # noqa: BLE001 - the bill part still shows
                        log.warning("kubernetes usage could not be read: %s", traceback.format_exc(limit=2))
                        found["usage"] = found["node_view"] = found["labels"] = None
                    return self._json(200, found)
                if path == "/api/home":  # the first page: which workspaces are connected (quick); ?workspace= adds that door's figures
                    self._user()
                    which = (parse_qs(urlparse(self.path).query).get("workspace") or [""])[0]
                    if which and which not in (*clouds.CLOUDS, "kubernetes", "ai", "saas"):
                        raise ApiError(400, "workspace must be aws, azure, gcp, kubernetes, ai or saas")
                    if which and which not in self.workspaces:
                        raise PermissionError(workspace_access.refusal(which))

                    def door(ws, figures):
                        if ws == "saas":
                            from .query import saas as saas_view
                            found = saas_view.status(conn)
                            return {"workspace": "saas", "name": "SaaS", "state": "connected" if any(v["state"] != "not_connected" for v in found) else "not_connected"}
                        if ws == "ai":
                            from .query import ai_providers as ai_view
                            found = ai_view.status(conn)
                            return {"workspace": "ai", "name": "AI providers", "state": "connected" if any(p["state"] != "not_connected" for p in found) else "not_connected"}
                        if ws != "kubernetes":
                            return workspace_tile(conn, ws, source_label, figures)
                        if not figures:  # the quick list: is any cluster reporting or connected, from one listing, not every cluster's figures
                            from .workflow import kube_connect, kube_reports, pipeline_keys
                            known = set(kube_reports.Storage.default(db_path).clusters())
                            known |= {kube_connect.key_cluster(k["name"]) for k in pipeline_keys.listing(conn) if not k["revoked_at"] and kube_connect.key_cluster(k["name"])}
                            return {"workspace": "kubernetes", "name": "Kubernetes", "state": "connected" if known else "not_connected", "clusters": len(known)}
                        k8s = kubernetes_everywhere(conn, db_path, priced=False)
                        t = k8s["totals"]
                        return {"workspace": "kubernetes", "name": "Kubernetes", "state": "connected" if k8s["clusters"] else "not_connected",
                                "clusters": t["clusters"], "reporting": t["reporting"], "changes": t["cards"],
                                "kinds": sorted({r["kind"] for r in k8s["clusters"] if r["kind"]})}
                    if which:
                        return self._json(200, home_cached(("door", which), lambda: door(which, True)))
                    found = home_cached(("doors",), lambda: {"workspaces": [{**door(ws, False), "icon": logo(ws)} for ws in (*clouds.CLOUDS, "kubernetes", "ai", "saas")]})
                    return self._json(200, {"workspaces": [d for d in found["workspaces"] if d["workspace"] in self.workspaces]})  # only the workspaces this person was given
                if path == "/api/k8s/overview":  # the Kubernetes workspace: every cluster in every cloud
                    self._user()
                    return self._json(200, kubernetes_everywhere(conn, db_path))
                if path == "/api/saas":  # every SaaS vendor's spend down to the meter; ?sample=1 answers from the made-up sample instead
                    from .query import saas as saas_view
                    self._user()
                    q = parse_qs(urlparse(self.path).query)
                    days = int((q.get("days") or ["30"])[0]) if (q.get("days") or ["30"])[0] in ("7", "30", "60", "90") else 30
                    which = (q.get("vendor") or [""])[0] or None
                    if which and not re.fullmatch(r"[a-z0-9-]{1,60}", which):
                        raise ApiError(400, "vendor is not a vendor name")
                    sample = (q.get("sample") or [""])[0] == "1"
                    if sample:
                        from .ingest import saas_sample
                    source_conn = saas_sample.connection() if sample else conn
                    try:
                        today = datetime.now(timezone.utc).date()
                        return self._json(200, {"vendors": saas_view.status(source_conn), "view": saas_view.view(source_conn, days, today, which), "sample": sample})
                    finally:
                        if sample:
                            source_conn.close()
                if path in ("/api/ai-providers", "/api/ai-providers/people", "/api/ai-providers/optimize") and \
                        (parse_qs(urlparse(self.path).query).get("sample") or [""])[0] == "1":
                    # made-up data from its own database, behind the page's "Sample data" switch: never the operator's data
                    from .ingest import ai_sample
                    self._user()
                    sample = ai_sample.connection()
                    try:
                        return self._json(200, {**ai_sample_answer(sample, path, parse_qs(urlparse(self.path).query)), "sample": True})
                    finally:
                        sample.close()
                if path in ("/api/ai-providers/focus", "/api/ai-providers/focus.csv"):  # one AI bill across every source, under FOCUS 1.5 names
                    from .query import ai_focus
                    self._user()
                    q = parse_qs(urlparse(self.path).query)
                    days = int((q.get("days") or ["30"])[0]) if (q.get("days") or ["30"])[0] in ("7", "30", "60", "90") else 30
                    if (q.get("sample") or [""])[0] == "1":
                        from .ingest import ai_sample
                        sample = ai_sample.connection()
                        try:
                            rows, sources = ai_focus_rows(sample, days, True)
                        finally:
                            sample.close()
                    else:  # kept five minutes for each person: it reads every cloud's bill
                        rows, sources = home_cached(("ai-focus", days), lambda: ai_focus_rows(conn, days, False))
                    if path.endswith(".csv"):
                        return self._send(200, "text/csv; charset=utf-8", ai_focus.csv(rows).encode())
                    return self._json(200, {**ai_focus.summary(rows), "days": days, "sources": sources, "sample": (q.get("sample") or [""])[0] == "1"})
                if path == "/api/ai-providers/workloads":  # AI spend by workload: the register, and what was found that is in none yet
                    from .query import ai_workloads as workloads_view
                    self._user()
                    if (parse_qs(urlparse(self.path).query).get("sample") or [""])[0] == "1":  # the sample's own sources; the register is the operator's and is not shown with it
                        from .ingest import ai_sample
                        sample = ai_sample.connection()
                        try:
                            found, down, apps = ai_workload_sources(sample, True)
                            report = workloads_view.report(None, found, apps)
                        finally:
                            sample.close()
                        return self._json(200, {**report, "down": down, "can_edit": False, "sample": True})
                    found, down, apps = home_cached(("ai-workload-sources",), lambda: ai_workload_sources(conn, False))
                    context = workflow_access.CURRENT.get()
                    today = datetime.now(timezone.utc).date()
                    report = workloads_view.report(conn, found, apps, today)
                    with clouds.bill("USD"):
                        by_team = workloads_view.teams(conn, report["workloads"], today)
                    return self._json(200, {**report, "teams": by_team, "down": down, "can_edit": context is None or dashboard_admin()})
                if path == "/api/ai-providers/budgets":  # AI budgets: each one's month so far, where it is heading, and what it may be set for
                    from .query import ai_workloads as workloads_view
                    from .workflow import ai_budgets
                    from .workflow import ai_workloads as register
                    self._user()
                    if (parse_qs(urlparse(self.path).query).get("sample") or [""])[0] == "1":
                        return self._json(200, {"sample": True, "budgets": [], "can_edit": False, "choices": {}, "down": []})
                    today = datetime.now(timezone.utc).date()
                    found, down = home_cached(("ai-budget-sources", today.isoformat()), lambda: workloads_view.month_sources(conn, ai_cloud_facts(conn, today.day + 1), today, ai_account_names()))
                    spent = ai_budgets.spend(conn, found, today)
                    workloads = {w["id"]: w["name"] for w in register.listing(conn)}
                    people = register.people_map(conn)
                    persons = sorted(set(spent["person"]) | set(people))
                    label = lambda b: workloads.get(b["target"], "a workload that was removed") if b["kind"] == "workload" else b["target"]  # noqa: E731
                    told = ai_budgets.history(conn)
                    rows = []
                    for b in ai_budgets.stored(conn):
                        m = ai_budgets.measure(b, spent, today)
                        from .query.money_text import money as written_money
                        with clouds.bill(b["currency"]):
                            written = {k: written_money(m[k]) for k in ("limit", "actual", "fixed", "usage", "expected")}
                        other = []
                        for c, n in m["other"].items():  # spend in another currency: said beside the budget, never converted into it
                            with clouds.bill(c):
                                other.append(written_money(n))
                        rows.append({**{k: b[k] for k in ("id", "name", "kind", "target", "currency", "alerts", "emails", "updated_by", "updated_at")}, "kind_label": ai_budgets.KINDS[b["kind"]],
                                     "label": label(b), "limit_amount": format(Decimal(b["limit_nanos"]) / 10**9, "f"), "measured": m, "written": written, "other": other,
                                     "pct": round(Decimal(m["actual"]) * 100 / m["limit"]), "expected_pct": round(Decimal(m["expected"]) * 100 / m["limit"]), "told": told.get(b["id"], [])})
                    context = workflow_access.CURRENT.get()
                    return self._json(200, {"budgets": rows, "can_edit": context is None or dashboard_admin(), "down": down, "today": today.isoformat(),
                                            "choices": {"person": persons[:2000], "workload": [{"id": k, "name": v} for k, v in sorted(workloads.items(), key=lambda p: p[1].lower())],
                                                        "team": sorted({v["team"] for v in people.values()}, key=str.lower)},
                                            "currencies": list(ai_budgets.CURRENCIES), "defaults": ai_budgets.DEFAULT_ALERTS})
                if path == "/api/ai-providers":  # Anthropic and OpenAI spend from their organisation reports, in US dollars
                    from .query import ai_providers as ai_view
                    self._user()
                    q = parse_qs(urlparse(self.path).query)
                    days = int((q.get("days") or ["30"])[0]) if (q.get("days") or ["30"])[0] in ("7", "30", "60", "90") else 30
                    which = (q.get("provider") or [""])[0] or None
                    from .ingest import ai_providers as ai_source
                    if which and which not in ai_source.PROVIDERS:
                        raise ApiError(400, "provider must be one of " + ", ".join(ai_source.PROVIDERS))
                    today = datetime.now(timezone.utc).date()
                    with clouds.bill("USD"):
                        return self._json(200, {"providers": ai_view.status(conn), "view": ai_view.view(conn, days, today, which),
                                                "tools": ai_view.tools(conn, today, which), "change": ai_view.change(conn, days, today, which),
                                                "insights": None if which else ai_view.insights(conn, days, today)})
                if path in ("/api/ai-providers/people", "/api/ai-providers/optimize"):  # everyone's AI seats, and what to change
                    from .query import ai_providers as ai_view
                    self._user()
                    today = datetime.now(timezone.utc).date()
                    with clouds.bill("USD"):
                        if path.endswith("people"):
                            return self._json(200, {"people": ai_view.people(conn)[:2000]})
                        return self._json(200, ai_view.recommendations(conn, today, lambda: home_cached(("ai-commit",), lambda: ai_commit_context(conn, source_label))))
                if path == "/api/kubernetes/connect":  # the clusters this cloud knows of, what each still lacks, and the steps to connect one
                    self._user()
                    from .workflow import kube_connect
                    found = kube_connect.clusters(conn, kubernetes_summaries(db_path), kubernetes_bill(conn, 30), clouds.current())
                    context = workflow_access.CURRENT.get()
                    return self._json(200, {"clusters": found, "can_connect": context is None or "admin" in workflow_access.ROLES[context.role],
                                            "cloud": clouds.current(), "site": self._site(), "quiet_hours": kube_connect.QUIET_HOURS,
                                            "example": kube_connect.steps("<cluster>", clouds.current(), self._site())})
                if path == "/api/kubernetes/changes":  # what to change, from the collector, priced only from the bill's node cost; with each card's decision
                    self._user()
                    from .workflow import decisions
                    found = kubernetes_changes(conn, db_path)
                    for card in found["cards"]:
                        card["decision"] = decisions.get(conn, card["id"])
                    return self._json(200, found)
                if path == "/api/ai-costs/now":  # today's AI spend on AWS from Cost Explorer, within minutes: the bill is a day late
                    self._user()
                    context = workflow_access.CURRENT.get()
                    if not cloud_app.enabled():
                        return self._json(200, {"status": "unavailable", "reason": "Today's spend is read on the live site."})
                    if context is not None and not context.unrestricted:  # Cost Explorer's total is the whole account's
                        return self._json(200, {"status": "unavailable", "reason": "Today's spend covers every account, so it is shown only to people who see every account."})
                    from . import customer
                    from .query import ai_live
                    if clouds.current() != "aws":  # Azure and Google Cloud: the tokens they counted, priced at the bill's own recent rate
                        def estimate():
                            facts = cloud_app.ai_cost_facts(30)
                            with clouds.bill(facts.get("currency")):
                                return ai_live.cloud_now(conn, clouds.current(), facts, datetime.now(timezone.utc))
                        try:
                            return self._json(200, ai_live.kept("cloud:" + clouds.current(), estimate))
                        except cloud_app.CloudUnavailable:
                            return self._json(200, {"status": "unavailable", "reason": "The bill could not be read just now."})
                    with clouds.bill("USD"):
                        return self._json(200, ai_live.kept(customer.account() or "own", lambda: ai_live.read(customer.client("ce", "us-east-1"), datetime.now(timezone.utc))))
                if path == "/api/ai-costs":
                    user = self._user()
                    try:
                        days = aicost.check_days(int(parse_qs(urlparse(self.path).query).get("days", ["30"])[0]))
                    except ValueError as exc:
                        raise ApiError(400, "Choose 7, 30, 60 or 90 days.") from exc
                    facts = cloud_app.ai_cost_facts(days) if cloud_app.enabled() else aicost.local_facts(conn, days, reference_day(conn))
                    accounts = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if cloud_app.enabled() else engine.account_names(conn)
                    with clouds.bill(facts.get("currency")):
                        found = aicost.report(facts, days, accounts)
                        if found["status"] == "ok":  # why the last 30 days differ from the 30 before: it needs 60 days of the bill
                            try:
                                long = facts if days >= 2 * aicost.CHANGE_DAYS else cloud_app.ai_cost_facts(2 * aicost.CHANGE_DAYS) if cloud_app.enabled() \
                                    else aicost.local_facts(conn, 2 * aicost.CHANGE_DAYS, reference_day(conn))
                                found["change"] = aicost.change(long)
                            except (cloud_app.CloudUnavailable, ValueError):
                                found["change"] = None  # the page stands without it
                    if found["status"] == "ok" and clouds.current() == "aws":  # the cost of CostLens's own answers is read from its AWS model calls
                        found["answers"] = answers.report(conn, facts, days, date.today() if cloud_app.enabled() else reference_day(conn), user, cloud_app.own_role() if cloud_app.enabled() else None)
                    return self._json(200, found)
                if path == "/api/dashboards":
                    return self._json(200, {"dashboards": dashboards.listing(conn, self._user(), reference_day(conn)), "boards": boards.listing(clouds.current())})
                opened = re.match(r"^/api/dashboards/(\d+)$", path)
                if opened:
                    return self._json(200, dashboards.open_(conn, self._user(), int(opened.group(1)), reference_day(conn)))
                if path == "/api/audit":
                    rows = [dict(r) for r in conn.execute(
                        "SELECT ts, event_type, detail FROM audit_events ORDER BY id DESC LIMIT 100")]
                    return self._json(200, {"events": rows})
                raise ApiError(404, "Not found")
            self._dispatch(route)

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/pipeline/code-check":
                return self._pipeline()
            if path == "/api/teams/messages":  # Microsoft Teams: no session, the Bot Connector's signed token is the key
                return self._teams()
            if path in ("/api/slack/events", "/api/slack/actions"):  # Slack: no session, Slack's signature on the request is the key
                return self._slack(path.endswith("/actions"))
            if path == "/pipeline/kubernetes":
                return self._kubernetes_report()
            if path == "/owner/answer":
                return self._owner("POST")

            def route(conn):
                data = self._body()
                orch = Orchestrator(conn)
                user = self._user()
                if clouds.is_azure() and path.startswith("/api/govern") and not path.startswith("/api/govern/code"):
                    return self._azure_govern(conn, path, data, user, orch)
                if clouds.is_gcp() and path.startswith("/api/govern") and not path.startswith("/api/govern/code"):
                    return self._gcp_govern(conn, path, data, user, orch)
                if (clouds.is_azure() or clouds.is_gcp()) and path.startswith("/api/anomalies"):
                    return self._azure_anomalies(conn, path, data, user, orch)
                if clouds.is_azure() and path.startswith("/api/budgets"):
                    raise ApiError(404, "AWS Budgets is not part of the Azure workspace. Azure budgets are kept in CostLens.")
                if path == "/api/govern/rules":
                    try:
                        key = authored_rules.compile_rule(data.get("instruction"), cloud_app.compile_policy if cloud_app.enabled() else None)
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
                    authored_rules.save(conn, data["instruction"], key)
                    governance_inventory.augment(conn, report, workflow_access.CURRENT.get())
                    return self._json(200, {"authored_rules": self._rules(conn, report)})
                if path == "/api/saas/refresh":  # read the SaaS vendors' billing now, with the keys the operator configured
                    from .ingest import saas as saas_source
                    if not any(saas_source.configured(v) for v in saas_source.VENDORS):
                        raise ApiError(400, "No SaaS vendor key is set up on this site yet.")
                    done = saas_source.refresh(conn, datetime.now(timezone.utc), full=True)
                    orch.audit.record("saas.refreshed", {"user": user, "vendors": sorted(done)})
                    return self._json(200, {"refreshed": done})
                if path == "/api/saas/upload":  # an administrator's FOCUS export for a vendor CostLens has no reader for
                    from .ingest import saas as saas_source
                    text = data.get("csv")
                    if not isinstance(text, str) or not isinstance(data.get("name"), str):
                        raise ApiError(400, "Send the vendor's name and the FOCUS file's text.")
                    try:
                        done = saas_source.upload(conn, data["name"], text, datetime.now(timezone.utc))
                    except saas_source.VendorError as e:
                        raise ApiError(400, str(e)) from None
                    orch.audit.record("saas.uploaded", {"user": user, "vendor": done["vendor"], "rows": done["rows"], "days": done["days"]})
                    return self._json(200, {"uploaded": done})
                if path in ("/api/ai-providers/budgets", "/api/ai-providers/budgets/remove"):  # an administrator sets, changes or removes an AI budget
                    from .workflow import ai_budgets
                    try:
                        if path.endswith("/remove"):
                            if not ai_budgets.remove(conn, data.get("id")):
                                raise ApiError(400, "This budget is no longer there. Refresh to see the list.")
                            orch.audit.record("ai_budget.removed", {"user": user, "id": data.get("id")})
                            return self._json(200, {"removed": True})
                        saved = ai_budgets.save(conn, data, user, utc_now())
                    except ai_budgets.BudgetError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("ai_budget.saved", {"user": user, "id": saved["id"], "name": saved["name"], "kind": saved["kind"]})
                    return self._json(200, {"id": saved["id"]})
                if path in ("/api/ai-providers/workloads", "/api/ai-providers/workloads/remove", "/api/ai-providers/workloads/people"):  # an administrator confirms, changes or removes a workload
                    from .workflow import ai_workloads as register
                    try:
                        if path.endswith("/people"):  # who is in which team: the whole map, from one pasted file
                            count = register.save_people(conn, data.get("people"))
                            orch.audit.record("ai_people_map.saved", {"user": user, "people": count})
                            return self._json(200, {"people": count})
                        if path.endswith("/remove"):
                            if not register.remove(conn, data.get("id")):
                                raise ApiError(400, "This workload is no longer there. Refresh to see the list.")
                            orch.audit.record("ai_workload.removed", {"user": user, "id": data.get("id")})
                            return self._json(200, {"removed": True})
                        saved = register.save(conn, data, user, utc_now())
                    except register.WorkloadError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("ai_workload.saved", {"user": user, "id": saved["id"], "name": saved["name"], "sources": len(saved["sources"])})
                    return self._json(200, saved)
                if path == "/api/ai-providers/refresh":  # read the providers' reports now, with the admin keys the operator configured
                    from .ingest import ai_providers as ai_source
                    if not any(ai_source.configured(p) for p in ai_source.PROVIDERS):
                        raise ApiError(400, "No AI provider key is set up on this site yet.")
                    done = ai_source.refresh(conn, datetime.now(timezone.utc), full=True)
                    orch.audit.record("ai_providers.refreshed", {"user": user, "providers": sorted(done)})
                    return self._json(200, {"refreshed": done})
                if path in ("/api/kubernetes/connect", "/api/kubernetes/connect/revoke"):  # one key per cluster, made by an administrator
                    from .workflow import kube_connect, pipeline_keys
                    if path.endswith("/revoke"):
                        found = next((k for k in pipeline_keys.listing(conn) if not k["revoked_at"] and kube_connect.key_cluster(k["name"]) == data.get("cluster")), None)
                        if found is None or not pipeline_keys.revoke(conn, found["id"]):
                            raise ApiError(400, "This cluster has no key in use.")
                        orch.audit.record("kubernetes.key_revoked", {"user": user, "cluster": found["name"][len(kube_connect.KEY_PREFIX):], "id": found["id"]})
                        return self._json(200, {"revoked": True})
                    try:
                        made = kube_connect.connect(conn, data.get("cluster"), clouds.current(), self._site(), user)
                    except kube_connect.ConnectError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("kubernetes.cluster_connected", {"user": user, "cluster": made["cluster"], "cloud": clouds.current(), "hint": made["hint"]})
                    return self._json(201, made)
                if path == "/api/rules/edit":  # the CostLens team changes a rule; customers cannot
                    return self._optimize_rules(path, data, user, orch)
                if path.startswith("/api/decisions"):  # decisions on Optimize recommendations, kept in CostLens only: nothing here changes AWS
                    from .workflow import decisions
                    rec_id, service = data.get("recommendation_id"), data.get("service")
                    if not isinstance(rec_id, str) or not decisions.REC_ID.fullmatch(rec_id):
                        raise ApiError(400, "Choose a recommendation.")
                    if clouds.current() not in self.workspaces and not decisions.is_k8s({"id": rec_id}):  # with Kubernetes alone, only its own cards
                        raise PermissionError(workspace_access.refusal(clouds.current()))
                    now, today = utc_now(), reference_day(conn)
                    if path == "/api/decisions/ask-owner":  # email the owner a one-time link to confirm or keep
                        from . import mail_ses
                        if not mail_ses.sender():
                            raise ApiError(400, "Email is not switched on for this site.")
                        saved, tokens = decisions.ask(conn, rec_id, self._person(user), now)
                        saved = self._briefed(conn, decisions, saved)
                        problem = self._mail_owners(mail_ses, decisions, saved, tokens, saved["owner_asked_by"])
                        if problem:
                            raise ApiError(502, problem)
                        orch.audit.record("decision.ask_owner", {"user": user, "recommendation_id": rec_id, "owners": list(tokens)})
                        return self._json(200, self._named(saved))
                    if path == "/api/decisions/approve":
                        if not may_approve():
                            raise ApiError(403, "Only an approver or an administrator can approve this change.")
                        saved = decisions.approve(conn, rec_id, user, now)
                    elif path == "/api/decisions/done":
                        saved = decisions.done(conn, rec_id, user, data.get("done_on"), today, now)
                    elif path == "/api/decisions/clear":
                        decisions.clear(conn, rec_id, user, now)
                        orch.audit.record("decision.clear", {"user": user, "recommendation_id": rec_id})
                        return self._json(200, {"cleared": True})
                    elif path in ("/api/decisions/options", "/api/decisions"):
                        if not isinstance(service, str) or not decisions.SERVICE.fullmatch(service):
                            raise ApiError(400, "Choose a service.")
                        if decisions.is_k8s({"id": rec_id}):  # a Kubernetes card, as the checks make it now, never as the page sent it
                            rec = next((c for c in kubernetes_changes(conn, db_path)["cards"] if c["id"] == rec_id), None)
                        elif cloud_app.enabled():  # the recommendation as the current report has it, never as the page sent it
                            found = cloud_app.optimization("service:" + service)
                            rec = next((r for r in found.get("recommendations", []) if r.get("id") == rec_id), None)
                        else:
                            given = data.get("recommendation")
                            rec = {k: given.get(k) for k in ("id", "service", "account_id", "region", "resource_id", "resource_arn", "rule_id", "action", "title",
                                                              "monthly_savings_usd", "current_monthly_cost_usd")} if isinstance(given, dict) else None
                        if not rec or rec.get("id") != rec_id:
                            raise ApiError(404, "This recommendation is not in the current Optimize report. Reload the page.")
                        if path == "/api/decisions/options":
                            from . import mail_ses
                            made = decisions.get(conn, rec_id)
                            tagged = cloud_app.owner_from_tags(rec) if cloud_app.enabled() and not (made or {}).get("owner") else {}
                            return self._json(200, {**decisions.options(rec), "decision": self._named(made), "can_approve": may_approve(), "owner_mail": bool(mail_ses.sender()),
                                                    "tag_owner": tagged})
                        saved = decisions.decide(conn, rec, data, user, may_approve(), today, now)
                        if saved["status"] == "waiting_owner":  # asked for: the owner's email goes now
                            from . import mail_ses
                            saved, tokens = decisions.ask(conn, rec_id, self._person(user), now)
                            saved = self._briefed(conn, decisions, saved)
                            problem = self._mail_owners(mail_ses, decisions, saved, tokens, saved["owner_asked_by"])
                            if problem:
                                saved = {**saved, "mail_problem": problem + " The decision is kept; send it again from the logbook."}
                        if saved.get("owner"):  # the owner gets the weekly email; AWS sends them one confirmation first
                            from . import alerts_sns
                            if alerts_sns.topic():
                                try:
                                    sns = alerts_sns.client()
                                    alerts_sns.subscribe(sns, alerts_sns.topic(), [saved["owner"]], alerts_sns.states(sns, alerts_sns.topic()))
                                except Exception:  # noqa: BLE001 - the decision is kept; the email can be confirmed later
                                    pass
                    else:
                        raise ApiError(404, "Not found")
                    orch.audit.record("decision." + path.rsplit("/", 1)[-1].replace("decisions", "record"),
                                      {"user": user, "recommendation_id": rec_id, "choice": saved["choice"], "status": saved["status"]})
                    return self._json(200, self._named(saved))
                if path.startswith("/api/automations"):  # Actions rules: saved, removed, previewed and checked. Watch mode only: nothing here changes AWS
                    from .workflow import automations
                    cloud = clouds.current()
                    if path == "/api/automations/delete":
                        try:
                            automations.remove(conn, data.get("id"), user, utc_now(), cloud)
                        except ValueError as exc:
                            raise ApiError(400, str(exc)) from exc
                        orch.audit.record("automation.remove", {"user": user, "id": str(data.get("id"))[:32]})
                        return self._json(200, {"removed": True})
                    try:
                        survey, costs = self._automation_readers(conn)
                        if path == "/api/automations/preview":
                            return self._json(200, automations.preview(conn, data, survey, costs, cloud=cloud))
                        if path == "/api/automations/check":
                            if not isinstance(data.get("id"), str) or data["id"] not in {r["id"] for r in automations.stored(conn, cloud)}:
                                raise ApiError(400, "This rule no longer exists.")
                            automations.check_all(conn, survey, costs, only=data["id"], cloud=cloud)
                            return self._json(200, {"checked": True})
                        if path != "/api/automations":
                            raise ApiError(404, "Not found")
                        saved = automations.save(conn, user, data, utc_now(), cloud)
                        orch.audit.record("automation.save", {"user": user, "id": saved["id"], "kind": saved["kind"], "name": saved["name"], "mode": saved["mode"]})
                        note = ""
                        try:  # look at the account right away, so the rule shows what it would do
                            automations.check_all(conn, survey, costs, only=saved["id"], cloud=cloud)
                        except Exception:  # noqa: BLE001 - the rule is saved; the hourly check reads the account
                            note = "Saved. The account could not be read just now; the rule is checked within the hour."
                        return self._json(200, {"id": saved["id"], "note": note})
                    except PermissionError as exc:
                        raise ApiError(400, "The account cannot be read here: " + str(exc)) from exc
                if path == "/api/forecast/accuracy":  # the forecast replayed on the bill's own past months
                    from .query import forecast
                    today = reference_day(conn)
                    asked = {"start": (today - timedelta(days=215)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "kind": "explore", "granularity": "daily",
                             "metric": data.get("metric", "amortized"), "credits": data.get("credits", "exclude"), "group_by": None,
                             "filters": data.get("filters") if isinstance(data.get("filters"), dict) else {}, "top_n": 1, "chart": "auto"}
                    if clouds.is_azure():  # the Azure export holds actual cost only, with no credits
                        asked.update(metric="unblended", credits="exclude")
                    return self._json(200, forecast.backtest(forecast.settled_days(orch.run_query(asked)["result"], today)))
                if path == "/api/cost-budgets/suggest":  # limits proposed from the bill; nothing is kept until a budget is created
                    from .workflow import cost_budgets
                    azure = clouds.is_azure()  # the Azure export holds actual cost only, with no credits
                    return self._json(200, cost_budgets.suggest(conn, lambda q: orch.run_query(q)["result"], reference_day(conn), data.get("group_by") or None,
                                                                "unblended" if azure or clouds.is_gcp() else data.get("metric", "amortized"), "exclude" if azure else data.get("credits", "exclude"),
                                                                clouds.current()))
                if path in ("/api/cost-budgets", "/api/cost-budgets/delete"):
                    from . import alerts_sns
                    from .workflow import cost_budgets
                    if path.endswith("/delete"):
                        try:
                            cost_budgets.remove(conn, data.get("id"), user, utc_now(), clouds.current())
                        except ValueError as exc:
                            raise ApiError(400, str(exc)) from exc
                        orch.audit.record("budget.remove", {"user": user, "id": str(data.get("id"))[:32]})
                        return self._json(200, {"removed": True})
                    saved = cost_budgets.save(conn, user, data, utc_now(), clouds.current())
                    orch.audit.record("budget.save", {"user": user, "id": saved["id"], "name": saved["name"], "limit_nanos": saved["limit_nanos"], "period": saved["period"]})
                    note = ""
                    try:  # look at the bill right away, so the list shows where the budget stands
                        cost_budgets.keep(conn, saved["id"], cost_budgets.measure(saved, lambda q: orch.run_query(q)["result"], reference_day(conn)), utc_now())
                    except Exception:  # noqa: BLE001 - the budget is saved; the hourly check measures it
                        note = "Saved. The bill could not be read just now; the figures appear within the hour."
                    if saved["emails"] and alerts_sns.topic():
                        try:
                            sns = alerts_sns.client()
                            alerts_sns.subscribe(sns, alerts_sns.topic(), saved["emails"], alerts_sns.states(sns, alerts_sns.topic()))
                        except Exception:  # noqa: BLE001
                            note = (note + " " if note else "") + "The email addresses could not be registered for alerts. Save again in a few minutes."
                    return self._json(200, {"id": saved["id"], "note": note})
                if path in ("/api/users", "/api/users/role", "/api/users/enabled", "/api/users/resend", "/api/users/workspaces"):
                    from .workflow import users
                    context = workflow_access.CURRENT.get()
                    if context is None or not users.available():
                        raise ApiError(501, "People are managed in the sign-in service of the hosted CostLens.")
                    idp, pool_id = users.client(), users.pool()
                    if path == "/api/users":
                        chosen = workspace_access.clean(data["workspaces"]) if "workspaces" in data else None  # checked before anyone is added
                        done, event = users.invite(idp, pool_id, context, data.get("email"), data.get("role")), "users.invite"
                        if chosen and data.get("role") != "administrator":
                            sub = next((p["sub"] for p in users.listing(idp, pool_id) if p["id"] == done["id"]), "")
                            if sub:
                                done["workspaces"] = list(workspace_access.save(conn, sub, list(chosen), user))
                    elif path.endswith("/workspaces"):  # which workspaces a person may open; the whole of each
                        person = users.may_change(idp, pool_id, context, data.get("id"))
                        if person["role"] == "administrator":
                            raise ApiError(400, "An administrator always has every workspace. Change the role first.")
                        done, event = {"id": person["id"], "email": person["email"], "workspaces": list(workspace_access.save(conn, person["sub"], data.get("workspaces"), user))}, "users.workspaces"
                    elif path.endswith("/role"):
                        done, event = users.change(idp, pool_id, context, data.get("id"), data.get("role")), "users.role"
                    elif path.endswith("/enabled"):
                        done, event = users.switch(idp, pool_id, context, data.get("id"), data.get("enabled")), "users.enabled"
                    else:
                        done, event = users.resend(idp, pool_id, context, data.get("id")), "users.resend"
                    orch.audit.record(event, {"user": user, **done})
                    return self._json(200, done)
                if path in ("/api/govern/code/keys", "/api/govern/code/keys/revoke", "/api/govern/code/modes"):
                    from .agent import code_check
                    from .workflow import pipeline_keys
                    if path.endswith("/modes"):
                        known = {r["key"] for r in self._code_rules(conn)[0]}
                        if data.get("rule_key") not in known or data.get("mode") not in code_check.MODES:
                            raise ApiError(400, "Choose warn, block or ignore for one of the written policies.")
                        conn.execute("INSERT INTO gov_rule_pull_requests VALUES (?, ?) ON CONFLICT(rule_key) DO UPDATE SET mode = excluded.mode", (data["rule_key"], data["mode"]))
                        orch.audit.record("govern.pull_request_mode", {"user": user, "rule_key": data["rule_key"][:300], "mode": data["mode"]})
                        return self._json(200, {"mode": data["mode"]})
                    if path.endswith("/revoke"):
                        if not pipeline_keys.revoke(conn, data.get("id")):
                            raise ApiError(400, "This key is already revoked.")
                        orch.audit.record("pipeline.key_revoked", {"user": user, "id": data["id"]})
                        return self._json(200, {"keys": pipeline_keys.listing(conn)})
                    try:
                        made = pipeline_keys.create(conn, data.get("name"), user)
                    except pipeline_keys.KeyError_ as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("pipeline.key_created", {"user": user, "name": made["name"], "hint": made["hint"]})
                    return self._json(201, {**made, "keys": pipeline_keys.listing(conn)})
                if path in ("/api/govern/suggestions/accept", "/api/govern/suggestions/dismiss"):
                    key = data.get("key")
                    offer = next((s for s in self._suggestions(conn)["suggestions"] if s["key"] == key), None) if isinstance(key, str) else None
                    if offer is None:
                        raise ApiError(400, "This suggestion is no longer offered. Ask for the suggestions again.")
                    if path.endswith("/dismiss"):
                        conn.execute("INSERT INTO gov_suggestions_dismissed VALUES (?, ?, ?) ON CONFLICT(rule_key) DO NOTHING", (key, user, utc_now()))
                        orch.audit.record("govern.suggestion_dismissed", {"user": user, "rule_key": key[:300]})
                        return self._json(200, {"dismissed": True})
                    authored_rules.save(conn, offer["instruction"], key)
                    orch.audit.record("govern.suggestion_accepted", {"user": user, "rule_key": key[:300]})
                    report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
                    governance_inventory.augment(conn, report, workflow_access.CURRENT.get())
                    return self._json(200, {"authored_rules": self._rules(conn, report)})
                if path in ("/api/govern/rules/exception", "/api/govern/rules/exception/end"):
                    report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
                    governance_inventory.augment(conn, report, workflow_access.CURRENT.get())
                    if path.endswith("/end"):
                        if type(data.get("id")) is not int or not authored_rules.end_exception(conn, data["id"]):
                            raise ApiError(400, "This exception has already ended.")
                        orch.audit.record("govern.rule_exception_ended", {"user": user, "id": data["id"]})
                    else:
                        key, place = data.get("rule_key"), {k: data.get(k) for k in ("id", "account", "region")}
                        rule = next((r for r in authored_rules.results(conn, report) if r["rule_key"] == key), None) if isinstance(key, str) else None
                        if rule is None or not any({k: str(i[k]) for k in place} == place for i in rule["failed_items"]):
                            raise ApiError(400, "This resource is no longer non-compliant with this policy.")
                        try:
                            until = authored_rules.add_exception(conn, key, place, data.get("owner"), data.get("reason"), data.get("expires_on"), user)
                        except ValueError as exc:
                            raise ApiError(400, str(exc)) from exc
                        orch.audit.record("govern.rule_exception", {"user": user, "rule_key": key[:300], "resource": place["id"][:300], "account": place["account"], "expires_on": until})
                    return self._json(200, {"authored_rules": self._rules(conn, report)})
                if path == "/api/govern/rules/remove":
                    key = data.get("rule_key")
                    if not isinstance(key, str) or not 0 < len(key) <= 20000 or not authored_rules.remove(conn, key):
                        raise ApiError(400, "This policy no longer exists.")
                    orch.audit.record("govern.rule_removed", {"user": user, "rule_key": key[:300]})
                    report = cloud_app.governance() if cloud_app.enabled() else govern.summary(conn)
                    governance_inventory.augment(conn, report, workflow_access.CURRENT.get())
                    return self._json(200, {"authored_rules": self._rules(conn, report)})
                if cloud_app.enabled() and path in ("/api/budgets/create", "/api/budgets/update", "/api/budgets/settings", "/api/budgets/subscribers", "/api/budgets/alerts", "/api/budgets/forecast"):
                    if path != "/api/budgets/forecast" and not cloud_app.aws_writes_enabled():
                        raise ApiError(403, "Read-only: CostLens does not create or change AWS Budgets.")
                    backend = aws_budgets.backend()
                    action = {"/api/budgets/create": backend.create, "/api/budgets/update": backend.update,
                              "/api/budgets/settings": backend.settings, "/api/budgets/subscribers": backend.subscribers,
                              "/api/budgets/alerts": backend.alert, "/api/budgets/forecast": backend.forecast}[path]
                    result = action(data)
                    orch.audit.record("aws.budgets.request", {"operation": path, "user": user})
                    return self._json(200, result)
                if cloud_app.enabled() and path in ("/api/anomalies/monitors", "/api/anomalies/subscriptions", "/api/anomalies/feedback"):
                    if not cloud_app.aws_writes_enabled():
                        raise ApiError(403, "Read-only: CostLens does not change AWS Cost Anomaly Detection.")
                    backend = aws_anomalies.backend()
                    action = {"/api/anomalies/monitors": backend.monitor,
                              "/api/anomalies/subscriptions": backend.subscription,
                              "/api/anomalies/feedback": backend.feedback}[path]
                    result = action(data)
                    orch.audit.record("aws.anomalies.settings", {"operation": path, "user": user})
                    return self._json(200, result)
                if path == "/api/recommendations/investigate":
                    if not cloud_app.enabled():
                        raise ApiError(501, "Recommendation investigation needs the cloud data lake backend.")
                    result = cloud_app.investigate_recommendation(conn, data.get("recommendation_id"), user)
                    orch.audit.record("recommendation.investigate", {"recommendation_id": result["recommendation_id"], "user": user, "status": result["status"]})
                    return self._json(200, result)
                if path in ("/api/commitments/quote", "/api/commitments/buy") and clouds.is_azure():  # an Azure savings plan: the same rails as on AWS
                    from .workflow import azure_purchases
                    if not cloud_app.enabled() or not azure_purchases.enabled():
                        raise ApiError(403, "Buying is switched off in CostLens.")
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can buy a savings plan.")
                    backend = cloud_app.azure_backend()
                    subs, currency = list(backend.scope.accounts), backend.currency
                    try:
                        buyer = azure_purchases.buyer()
                        if path == "/api/commitments/quote":
                            return self._json(200, azure_purchases.quote(buyer, data.get("order"), subs, currency))
                        orch.audit.record("commitments.azure_purchase.asked", {"user": user, "order": data.get("order") if isinstance(data.get("order"), dict) else None, "token": str(data.get("token"))[:36]})
                        bought = azure_purchases.buy(conn, buyer, user, data.get("order"), data.get("token"), data.get("confirm"), subs, currency, datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    except azure_purchases.NotAllowed as exc:
                        raise ApiError(403, str(exc)) from exc
                    except ValueError as exc:
                        if path == "/api/commitments/buy":
                            orch.audit.record("commitments.azure_purchase.not_bought", {"user": user, "token": str(data.get("token"))[:36], "reason": str(exc)[:300]})
                        raise
                    orch.audit.record("commitments.azure_purchase.bought", {"user": user, "token": data.get("token"), "order_id": bought["order_id"], "status": bought["status"],
                                                                           "order": bought["order"], "total": bought["totals"]["total"], "currency": bought["totals"]["currency"]})
                    return self._json(200, bought)
                if path in ("/api/commitments/quote", "/api/commitments/buy") and clouds.is_gcp():  # a Google commitment: the same rails as on AWS and Azure
                    from .workflow import gcp_purchases
                    if not cloud_app.enabled() or not gcp_purchases.enabled():
                        raise ApiError(403, "Buying is switched off in CostLens.")
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can buy a committed use discount.")
                    projects = list(cloud_app.gcp_backend().scope.accounts)
                    try:
                        buyer = gcp_purchases.buyer()
                        if path == "/api/commitments/quote":
                            return self._json(200, gcp_purchases.quote(buyer, data.get("order"), projects))
                        orch.audit.record("commitments.gcp_purchase.asked", {"user": user, "order": data.get("order") if isinstance(data.get("order"), dict) else None, "token": str(data.get("token"))[:36]})
                        bought = gcp_purchases.buy(conn, buyer, user, data.get("order"), data.get("token"), data.get("confirm"), projects, datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    except gcp_purchases.NotAllowed as exc:
                        raise ApiError(403, str(exc)) from exc
                    except ValueError as exc:
                        if path == "/api/commitments/buy":
                            orch.audit.record("commitments.gcp_purchase.not_bought", {"user": user, "token": str(data.get("token"))[:36], "reason": str(exc)[:300]})
                        raise
                    orch.audit.record("commitments.gcp_purchase.bought", {"user": user, "token": data.get("token"), "commitment": bought["commitment"], "status": bought["status"], "order": bought["order"]})
                    return self._json(200, bought)
                if path == "/api/commitments/policy":  # set by an administrator; letting it buy by itself needs the monthly cap typed again
                    if clouds.is_azure() or clouds.is_gcp():
                        raise ApiError(501, "The coverage policy is built for AWS Savings Plans so far.")
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can set the coverage policy.")
                    from .workflow import coverage_policy
                    try:
                        saved = coverage_policy.save(conn, user, data.get("policy"), data.get("confirm"), datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    except purchases.NotAllowed as exc:
                        raise ApiError(403, str(exc)) from exc
                    orch.audit.record("commitments.policy.saved", {"user": user, "plan_type": saved["plan_type"], "mode": saved["mode"], "settings": saved["settings"]})
                    return self._json(200, {"enabled": purchases.enabled() and cloud_app.enabled(), "can_buy": may_buy(), "limit_usd": str(purchases.limit()),
                                            "policies": coverage_policy.listing(conn), "checks": coverage_policy.checks(conn)})
                if path in ("/api/commitments/quote", "/api/commitments/buy"):  # buying a Savings Plan: an administrator, a typed confirmation, a limit
                    if not cloud_app.enabled() or not purchases.enabled():
                        raise ApiError(403, "Buying is switched off in CostLens.")
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can buy a Savings Plan.")
                    today = date.today()
                    if path == "/api/commitments/quote":
                        quoted = purchases.quote(savings_plans_client(), data.get("order"), today)
                        order = quoted["order"]
                        return self._json(200, {**quoted, "fix_first": fix_first(conn, order["plan_type"], order.get("region", ""), order["hourly_commitment"])})
                    orch.audit.record("commitments.purchase.asked", {"user": user, "order": data.get("order") if isinstance(data.get("order"), dict) else None, "token": str(data.get("token"))[:36]})
                    try:
                        bought = purchases.buy(conn, savings_plans_client(), user, data.get("order"), data.get("token"), data.get("confirm"), today, datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    except purchases.NotAllowed as exc:
                        raise ApiError(403, str(exc)) from exc
                    except ValueError as exc:
                        orch.audit.record("commitments.purchase.not_bought", {"user": user, "token": str(data.get("token"))[:36], "reason": str(exc)[:300]})
                        raise
                    orch.audit.record("commitments.purchase.bought", {"user": user, "token": data.get("token"), "savings_plan_id": bought["savings_plan_id"], "order": bought["order"], "total_usd": bought["totals"]["total_usd"]})
                    return self._json(200, bought)
                if path == "/api/commitments/analysis":  # Purchase Analyzer: AWS analyses one planned Savings Plan; nothing is bought
                    if not cloud_app.enabled():
                        raise ApiError(501, "Purchase Analyzer needs the cloud data lake (AWS Cost Explorer).")
                    result = cloud_app.commitments("sp_analyze", data)
                    orch.audit.record("commitments.analysis", {"user": user, "analysis_id": result.get("analysis_id"), "choices": result.get("params")})
                    return self._json(200, result)
                if path == "/api/recommendations/safety":
                    if not cloud_app.enabled():
                        raise ApiError(501, "The safety check needs the cloud data lake backend.")
                    from .query import safety
                    ids = data.get("ids")
                    if not isinstance(ids, list) or not 1 <= len(ids) <= safety.MAX_IDS or any(not isinstance(i, str) or not 0 < len(i) <= 200 for i in ids):
                        raise ApiError(400, f"Give 1 to {safety.MAX_IDS} recommendation IDs.")
                    from .workflow import decisions  # a person's decision wins over the earlier outcome
                    said = {i: decisions.as_outcome(decisions.get(conn, i)) or (None if decisions.get(conn, i) else recommendation_reviews.outcome_of(conn, i))
                            for i in ids if recommendation_reviews.REC_ID.fullmatch(i)}
                    return self._json(200, {"verdicts": cloud_app.safety(ids, {i: o for i, o in said.items() if o})})
                if path == "/api/recommendations/ask":
                    if not cloud_app.enabled():
                        raise ApiError(501, "Questions need the cloud data lake backend.")
                    result = cloud_app.ask_recommendation(conn, data.get("recommendation_id"), data.get("question"), user)
                    orch.audit.record("recommendation.ask", {"recommendation_id": result["recommendation_id"], "user": user, "status": result["status"]})
                    return self._json(200, result)
                if path == "/api/recommendations/outcome":
                    rec_id = recommendation_reviews.valid_id(data.get("recommendation_id"))
                    saved = recommendation_reviews.set_outcome(conn, user, rec_id, data.get("outcome"), data.get("note") or "",
                                                               data.get("service") or "", data.get("investigation_id"))
                    orch.audit.record("recommendation.outcome", {"recommendation_id": rec_id, "user": user, "outcome": data.get("outcome")})
                    return self._json(200, {"recommendation_id": rec_id, "outcome": saved})
                if cloud_app.enabled() and any(path.startswith(prefix) for prefix in ("/api/optimize/","/api/govern/","/api/anomalies/","/api/budgets")):
                    raise ApiError(501,"This workflow is not connected to the cloud backend yet.")
                if path in ("/api/ask", "/api/ask/stream"):
                    q = data.get("question")
                    if not isinstance(q, str):
                        raise ApiError(400, "question must be a string")
                    if data.get("anomaly_id") not in (None, "") and not (isinstance(data["anomaly_id"], str) and re.fullmatch(r"[A-Za-z0-9-]{1,100}", data["anomaly_id"])):
                        raise ApiError(400, "Choose an anomaly.")  # the root cause of one finding: Ask is given that finding
                    if path == "/api/ask/stream":
                        return self._stream_ask(orch, user, data)
                    prev = data.get("previous")
                    return self._json(200, orch.ask(q, prev if isinstance(prev, dict) else None, user_id=user,
                                                    conversation_id=str(data.get("conversation_id") or "") or None, anomaly_id=data.get("anomaly_id") or None))
                if path == "/api/memories":
                    try:
                        return self._json(201, session.add_memory(conn, user, str(data.get("text", ""))))
                    except session.SessionError as exc:
                        raise ApiError(400, str(exc)) from exc
                if path == "/api/reports":
                    try:
                        report = session.save_report(conn, user, int(data.get("run_id") or 0), str(data.get("title") or ""))
                    except (session.SessionError, ValueError) as exc:
                        raise ApiError(400, str(exc)) from exc
                    return self._json(201, {"id": report})
                m = re.match(r"^/api/agent/runs/(\d+)/feedback$", path)
                if m:
                    try:
                        session.set_feedback(conn, user, int(m.group(1)), int(data.get("rating") or 0), str(data.get("note") or ""))
                    except (session.SessionError, ValueError) as exc:
                        raise ApiError(400, str(exc)) from exc
                    return self._json(200, {"id": int(m.group(1))})
                if path == "/api/dashboard/plan":
                    return self._json(200, orch.plan_dashboard(data, user))
                if path == "/api/whatif":
                    return self._json(200, orch.what_if(data, user))
                if path == "/api/activity":
                    return self._json(200, {k: v for k, v in orch.activity(data, user).items() if not k.startswith("_")})
                if path == "/api/activity/ask":
                    return self._json(200, orch.ask_activity(data, user))
                if path == "/api/whatif/check":
                    return self._json(200, orch.check_what_if(data))
                if path == "/api/whatif/ask":
                    return self._json(200, orch.ask_what_if(data, user))
                if path == "/api/forecast":  # CostLens's own forecast from the bill, for any split including business groups
                    from .query import forecast
                    months, until = data.get("months", 0), None
                    if data.get("until") is not None:  # a last day chosen on the calendar
                        try:
                            until = date.fromisoformat(data["until"]) if isinstance(data["until"], str) else None
                        except ValueError:
                            until = None
                        if until is None:
                            raise ApiError(400, "Choose a last day for the forecast.")
                    elif type(months) is not int or months not in forecast.HORIZONS:
                        raise ApiError(400, "Forecast to the end of this month, or 1, 3, 6 or 12 months further.")
                    today = reference_day(conn)
                    asked = {"start": (today - timedelta(days=91)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "kind": "explore", "granularity": "daily",
                             "metric": data.get("metric", "amortized"), "credits": data.get("credits", "exclude"), "group_by": data.get("group_by") or None,
                             "filters": data.get("filters") if isinstance(data.get("filters"), dict) else {}, "top_n": 12, "chart": "auto"}
                    if clouds.is_azure():  # the Azure export holds actual cost only, with no credits
                        asked.update(metric="unblended", credits="exclude")
                    if clouds.is_gcp():  # the Google Cloud export has cost before and after credits, and no amortized cost
                        asked.update(metric="unblended")
                    found = forecast.report(orch.run_query(asked)["result"], months, today, until)
                    if not asked["group_by"] and not asked["filters"]:  # decided savings that are not yet on the bill, for the whole bill
                        from .workflow import decisions
                        found["decided"] = decisions.planned(conn, clouds.current())
                    return self._json(200, found)
                if path == "/api/query":
                    if not isinstance(data.get("query"), dict):
                        raise ApiError(400, "query must be an object")
                    return self._json(200, orch.run_query(data["query"]))
                m = re.match(r"^/api/anomalies/([0-9a-f]{16})$", path)
                if m:
                    try:
                        anomalies.set_status(conn, m.group(1), str(data.get("status", "")), str(data.get("note", "")))
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("anomaly.status", {"id": m.group(1), "status": data.get("status")})
                    return self._json(200, {"id": m.group(1), "status": data.get("status")})
                m = re.match(r"^/api/optimize/([0-9a-f]{16})/implemented$", path)
                if m:
                    try:
                        result = verify.mark_implemented(conn, m.group(1), str(data.get("implemented_on", "")), str(data.get("note", "")))
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("optimize.implemented", result)
                    return self._json(201, result)
                m = re.match(r"^/api/optimize/([0-9a-f]{16})$", path)
                if m:
                    try:
                        optimize.set_status(conn, m.group(1), str(data.get("status", "")), str(data.get("note", "")))
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("optimize.status", {"id": m.group(1), "status": data.get("status")})
                    return self._json(200, {"id": m.group(1), "status": data.get("status")})
                m = re.match(r"^/api/govern/guardrails/([0-9a-f]{16})$", path)
                if m:
                    try:
                        result = govern.set_guardrail_status(conn, m.group(1), str(data.get("status", "")), str(data.get("note", "")))
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("govern.guardrail", {"id": m.group(1), "status": result["status"]})
                    return self._json(200, result)
                m = re.match(r"^/api/govern/violations/([0-9a-f]{16})/exception$", path)
                if m:
                    try:
                        result = govern.add_exception(conn, m.group(1), str(data.get("owner", "")), str(data.get("reason", "")),
                                                      str(data.get("expires_on", "")))
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("govern.exception", {"id": m.group(1), "expires_on": result["expires_on"]})
                    return self._json(201, result)
                m = re.match(r"^/api/govern/policies/([a-z0-9-]{1,63})$", path)
                if m:
                    if not isinstance(data.get("enabled"), bool):
                        raise ApiError(400, "enabled must be true or false")
                    try:
                        govern.set_policy_enabled(conn, m.group(1), data["enabled"])
                    except ValueError as exc:
                        raise ApiError(404, str(exc)) from exc
                    orch.audit.record("govern.policy", {"id": m.group(1), "enabled": data["enabled"]})
                    return self._json(200, {"id": m.group(1), "enabled": data["enabled"]})
                if path == "/api/budgets/parse":
                    text = data.get("text")
                    if not isinstance(text, str):
                        raise ApiError(400, "text must be a string")
                    return self._json(200, budgets.parse_budget(text, orch.vocabulary(), engine.reference_date(conn)))
                if path == "/api/budgets":
                    try:
                        spec = budgets.BudgetSpec.from_dict(data.get("spec"))
                        bid = budgets.create(conn, spec, str(data.get("source_text") or "")[:600])
                    except budgets.BudgetError as exc:
                        raise ApiError(400, str(exc)) from exc
                    handled = [h for h in budgets.evaluate(conn) if h["budget_id"] == bid]
                    return self._json(201, {"id": bid, "notifications": handled})
                if path == "/api/budgets/evaluate":
                    return self._json(200, {"notifications": budgets.evaluate(conn)})
                if path == "/api/repositories":
                    try:
                        repo = repositories.parse(data)
                        if conn.execute("SELECT count(*) FROM repositories").fetchone()[0] >= repositories.MAX_REPOSITORIES:
                            raise repositories.RepositoryError(f"There can be {repositories.MAX_REPOSITORIES} repositories. Remove one first.")
                        found = repositories.topologies(repo, fetch_repository)  # read it once before keeping it: a wrong name is said now
                    except repositories.RepositoryError as exc:
                        raise ApiError(400, str(exc)) from exc
                    try:
                        cur = conn.execute("INSERT INTO repositories(owner, name, branch, folder, added_by, added_at) VALUES (?,?,?,?,?,?)", (repo["owner"], repo["name"], repo["branch"], repo["folder"], user, utc_now()))
                    except Exception as exc:  # noqa: BLE001 - the unique rule
                        raise ApiError(400, "This repository is already connected.") from exc
                    orch.audit.record("repository.connected", {"repository": f"{repo['owner']}/{repo['name']}", "branch": repo["branch"], "folder": repo["folder"], "user": user})
                    return self._json(201, {"id": cur.lastrowid, "name": f"{repo['owner']}/{repo['name']}", "folders": len(found)})
                if path in ("/api/topology/suggestions/read", "/api/topology/suggestions/decide", "/api/documentation/confluence"):
                    from .workflow import documentation
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can read the documentation into suggestions and decide on them.")
                    try:
                        if path == "/api/documentation/confluence":
                            keys = documentation.save_spaces(conn, user, data.get("spaces"), utc_now())
                            orch.audit.record("documentation.confluence_spaces", {"user": user, "spaces": keys})
                            return self._json(200, {"spaces": keys})
                        account = str(data.get("account") or "")
                        if not re.fullmatch(ACCOUNT_FORMS.get(clouds.current(), r"\d{12}"), account):
                            raise ApiError(400, "Choose an account from the list.")
                        if path == "/api/topology/suggestions/decide":
                            made = documentation.decide(conn, user, account, data.get("id"), data.get("accept") is True, utc_now())
                            orch.audit.record("topology.suggestion_" + ("accepted" if made["accepted"] else "dismissed"), {"user": user, "account": account, "app": made["app"], "correction": made["correction"]})
                            return self._json(200, made)
                        repos = [dict(r) for r in conn.execute("SELECT id, owner, name, branch, folder FROM repositories ORDER BY id")]
                        done = documentation.read(conn, account, user, utc_now(), repos, documentation_client(), fetch=fetch_repository)
                        orch.audit.record("documentation.read", {"user": user, "account": account, "pages": done["pages"], "mentions": done["mentions"]})
                        return self._json(200, documentation.page(conn, account, len(repos), True))
                    except documentation.DocumentationError as exc:
                        raise ApiError(400, str(exc)) from exc
                if path == "/api/topology/correct":  # an administrator corrects the map in Memory: a name, what it is, what it is part of
                    from .workflow import architecture
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can correct the map.")
                    account = str(data.get("account") or "")
                    if not re.fullmatch(ACCOUNT_FORMS.get(clouds.current(), r"\d{12}"), account):
                        raise ApiError(400, "Choose an account from the list.")
                    try:
                        saved = architecture.correct(conn, user, account, data.get("correction"), utc_now())
                    except architecture.CorrectionError as exc:
                        raise ApiError(400, str(exc)) from exc
                    orch.audit.record("topology.corrected", {"user": user, "account": account, "correction": saved})
                    return self._json(200, saved)
                if path in ("/api/environment/suggestions/read", "/api/environment/suggestions/decide"):  # what pages say about an account: suggested, then confirmed
                    from .workflow import documentation
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can read the documentation into suggestions and decide on them.")
                    try:
                        if path.endswith("/decide"):
                            made = documentation.decide_fact(conn, user, data.get("id"), data.get("accept") is True, utc_now())
                            orch.audit.record("environment.suggestion_" + ("accepted" if made["accepted"] else "dismissed"), {"user": user, "account": made["account"], "fact": made["fact"]})
                            environment.publish(conn)
                            return self._json(200, made)
                        names = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if cloud_app.enabled() else engine.account_names(conn)
                        repos = [dict(r) for r in conn.execute("SELECT id, owner, name, branch, folder FROM repositories ORDER BY id")]
                        done = documentation.read_environment(conn, user, utc_now(), names, repos, documentation_client(), fetch=fetch_repository)
                        orch.audit.record("documentation.read_environment", {"user": user, "pages": done["pages"], "mentions": done["mentions"]})
                        return self._json(200, done)
                    except documentation.DocumentationError as exc:
                        raise ApiError(400, str(exc)) from exc
                if path in ("/api/environment/account", "/api/environment/notes"):  # an administrator tells every agent about the environment
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can change what every agent is told about the environment.")
                    try:
                        if path == "/api/environment/account":
                            saved = environment.save_account(conn, user, data.get("fact"), utc_now())
                            orch.audit.record("environment.account.saved", {"user": user, "fact": saved})
                        else:
                            saved = environment.add_note(conn, user, data.get("text"), utc_now())
                            orch.audit.record("environment.note.added", {"user": user, "id": saved["id"]})
                    except session.SessionError as exc:
                        raise ApiError(400, str(exc)[:1].upper() + str(exc)[1:]) from exc
                    environment.publish(conn)
                    return self._json(201 if path.endswith("/notes") else 200, saved)
                if path in ("/api/showback/settings", "/api/showback/close", "/api/showback/reopen"):  # an administrator sets the split and closes a month
                    from .query import bill, showback
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can change showback settings or close a month.")
                    if path == "/api/showback/settings":
                        saved = showback.save(conn, user, data.get("settings"), virtual_tags.load(conn), utc_now())
                        orch.audit.record("showback.settings.saved", {"user": user, "settings": saved})
                        return self._json(200, {"settings": saved})
                    try:
                        month = bill.check_month(data.get("month"), date.today())
                    except ValueError as exc:
                        raise ApiError(400, "Choose this month or one of the 24 before it, as YYYY-MM.") from exc
                    if path == "/api/showback/reopen":
                        showback.reopen(conn, month)
                        orch.audit.record("showback.month.reopened", {"user": user, "month": month})
                        return self._json(200, showback_page(conn, month))
                    done = showback.close(conn, user, showback_page(conn, month), date.today(), utc_now())
                    orch.audit.record("showback.month.closed", {"user": user, "month": month, "billed_nanos": done["billed"]["nanos"], "group": done["group"]})
                    return self._json(200, showback_page(conn, month))
                if path == "/api/virtual-tags/together":
                    if data:
                        raise ApiError(400, "Send nothing.")
                    if not cloud_app.enabled():
                        raise ApiError(400, "Finding what belongs together needs the bill in the cloud, which is not connected here.")
                    found = cloud_app.belonging()
                    if clouds.is_azure() and "groups" in found:  # Azure: one candidate per resource group, in the shape of a suggestion
                        share = lambda nanos: None if not found["total"] else str((Decimal(nanos) * 100 / found["total"]).quantize(Decimal("0.1")))
                        covered = found["total"] - found["rest"]
                        orch.audit.record("virtual_tag.candidates", {"groups": len(found["groups"]), "user": user})
                        return self._json(200, {"title": found["title"], "default": found["default"], "by": "groups", "total": display(found["total"]), "covered": {"display": display(covered), "share": share(covered)},
                                                "groups": [{"name": g["name"], "why": g["why"], "rules": virtual_tags.validate({"rules": g["rules"]})["rules"], "display": display(g["nanos"]), "share": share(g["nanos"])} for g in found["groups"]]})
                    unknown = [str(u)[:200] for u in found.get("unknown") or []][:20]
                    if "families" not in found:
                        return self._json(200, {"clarification": str(found.get("clarification") or "Nothing could be linked.")[:400], "unknown": unknown})
                    share = lambda nanos: None if not found["total"] else str((Decimal(nanos) * 100 / found["total"]).quantize(Decimal("0.1")))
                    part = lambda p: {"name": p["name"], "display": display(p["nanos"]), "share": share(p["nanos"]), "sure": p["sure"], "count": p["count"], "evidence": [str(e)[:200] for e in p["evidence"]][:8],
                                      "examples": [{"name": str(x["name"])[:80], "display": display(x["nanos"])} for x in p["examples"]][:5], "rules": virtual_tags.validate({"rules": p["rules"]})["rules"]}
                    covered = found["total"] - found["rest"]
                    orch.audit.record("virtual_tag.candidates", {"groups": len(found["families"]), "user": user})
                    return self._json(200, {"title": "Application", "default": found["default"], "by": "links", "total": display(found["total"]), "covered": {"display": display(covered), "share": share(covered)},
                                            "alone": {"display": display(found["alone"]["nanos"]), "count": found["alone"]["count"]}, "unknown": unknown, "looked": {k: int(v) for k, v in found["looked"].items()},
                                            "groups": [{"name": f["name"], "display": display(f["nanos"]), "share": share(f["nanos"]), "parts": [part(p) for p in f["parts"]]} for f in found["families"]]})
                if path == "/api/virtual-tags/suggest":
                    if data not in ({}, {"refine": True}):
                        raise ApiError(400, "Send nothing, or refine.")
                    if not cloud_app.enabled():
                        raise ApiError(400, "Suggesting groups needs the bill in the cloud, which is not connected here.")
                    if data and model_mode()["mode"] != "model":
                        raise ApiError(400, "The AI check needs the AI model, which is not connected here.")
                    found = cloud_app.suggest_groups(bool(data))
                    if "groups" not in found:
                        return self._json(200, {"clarification": str(found.get("clarification") or "No groups could be suggested.")[:400]})
                    share = lambda nanos: None if not found["total"] else str((Decimal(nanos) * 100 / found["total"]).quantize(Decimal("0.1")))
                    covered = found["total"] - found["rest"]
                    orch.audit.record("virtual_tag.suggested", {"groups": len(found["groups"]), "by": found.get("by"), "user": user})
                    return self._json(200, {"title": found["title"], "default": found["default"], "by": "names" if found.get("by") == "names" else "ai",
                                            "changed": {k: [str(x)[:60] for x in (found.get("changed") or {}).get(k, [])][:25] for k in ("dropped", "merged", "renamed")}, "total": display(found["total"]), "covered": {"display": display(covered), "share": share(covered)},
                                            "groups": [{"name": g["name"], "why": g["why"], "rules": virtual_tags.validate({"rules": g["rules"]})["rules"], "display": display(g["nanos"]), "share": share(g["nanos"])} for g in found["groups"]]})
                if path == "/api/virtual-tags/preview":
                    definition, today = virtual_tags.validate(data.get("definition")), reference_day(conn)
                    found = (cloud_app.virtual_preview(definition) if cloud_app.enabled() else
                             virtual_tags.local_preview(conn, definition, today - timedelta(days=30), today))
                    show = lambda nanos: {"display": display(nanos), "share": None if not found["total"] else str((Decimal(nanos) * 100 / found["total"]).quantize(Decimal("0.1")))}
                    by = {}
                    for r in found["rules"]:
                        by[r["value"]] = by.get(r["value"], 0) + r["nanos"]
                    return self._json(200, {"total": display(found["total"]), "rest": show(found["rest"]), "default": definition["default"], "adds_up": found["adds_up"],
                                            "covered": show(found["total"] - found["rest"]), "values": [{"value": v, **show(n)} for v, n in by.items()],
                                            "rules": [{"value": r["value"], **show(r["nanos"]), "earlier": display(r["earlier"]) if r["earlier"] else None} for r in found["rules"]]})
                if path == "/api/virtual-tags":
                    saved = virtual_tags.save(conn, user, data.get("name"), data.get("definition"), utc_now(), data.get("replace") is True)
                    orch.audit.record("virtual_tag.saved", {**saved, "user": user})
                    return self._json(201, saved)
                if path == "/api/kpis":
                    if data != {"reset": True}:
                        raise ApiError(400, "Send reset.")
                    kit, prefix = kpi_kit()
                    keys = [prefix + k for k in kit.GOALS]
                    conn.execute(f"DELETE FROM kpi_targets WHERE kpi IN ({','.join('?' * len(keys))})", keys)
                    orch.audit.record("kpi.goals_reset", {"user": user, "cloud": clouds.current()})
                    return self._json(200, {"goals": kit.GOALS})
                if path == "/api/kpi-goals/draft":
                    words = data.get("words")
                    if set(data) != {"words"} or not isinstance(words, str) or not 0 < len(words.strip()) <= 1200:
                        raise ApiError(400, "Describe the goal in up to 1,200 characters.")
                    if not cloud_app.enabled() or model_mode()["mode"] != "model":
                        raise ApiError(400, "Writing goals in plain words needs the AI model, which is not connected here.")
                    found = cloud_app.compile_goal(words.strip())
                    if "goal" in found:
                        spec = custom_goals.validate(found["goal"])
                        return self._json(200, {"goal": spec, "sentence": custom_goals.describe(spec)})
                    return self._json(200, {"clarification": str(found.get("clarification") or "Say what part of the bill the goal is about, and the target.")[:400]})
                if path == "/api/kpi-goals":
                    if set(data) != {"goal", "words"} or not isinstance(data["words"], str) or not 0 < len(data["words"].strip()) <= 1200:
                        raise ApiError(400, "Send the goal and the words it came from.")
                    try:
                        spec = custom_goals.validate(data["goal"])
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    if len(written_goals(conn)) >= custom_goals.MAX_GOALS:
                        raise ApiError(400, f"There can be {custom_goals.MAX_GOALS} goals. Delete one first.")
                    cur = conn.execute("INSERT INTO kpi_goals(words, spec, created_by, created_at) VALUES (?,?,?,?)", (data["words"].strip(), kept_goal(spec), user, utc_now()))
                    orch.audit.record("kpi.goal_saved", {"id": cur.lastrowid, "name": spec["name"], "user": user, "cloud": clouds.current()})
                    return self._json(201, {"id": cur.lastrowid, "goal": spec, "sentence": custom_goals.describe(spec)})
                mine = re.match(r"^/api/kpi-goals/([0-9]{1,9})$", path)
                if mine:  # a new target for a goal someone wrote; what it measures stays as written
                    if set(data) != {"target"} or not isinstance(data["target"], (str, int)) or isinstance(data["target"], bool):
                        raise ApiError(400, "Send the target.")
                    saved = next((g for g in written_goals(conn) if g["id"] == int(mine.group(1))), None)  # only a goal of this cloud's workspace
                    if saved is None:
                        raise ApiError(404, "That goal no longer exists.")
                    try:
                        spec = custom_goals.validate({**saved["spec"], "target": str(data["target"]).strip()})
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                    conn.execute("UPDATE kpi_goals SET spec = ? WHERE id = ?", (kept_goal(spec), int(mine.group(1))))
                    orch.audit.record("kpi.goal_target", {"id": int(mine.group(1)), "target": spec["target"], "user": user})
                    return self._json(200, {"id": int(mine.group(1)), "target": spec["target"], "goal": spec, "sentence": custom_goals.describe(spec)})
                goal = re.match(r"^/api/kpis/([a-z0-9_]{1,40})$", path)
                if goal:
                    if set(data) != {"target"}:
                        raise ApiError(400, "Send the target.")
                    kit, prefix = kpi_kit()
                    if goal.group(1) not in kpis.IDS and goal.group(1) not in kit.IDS:
                        raise ApiError(400, f"That KPI is not measured on the {clouds.name()} bill.")
                    target = kpis.parse_target(goal.group(1), data["target"])
                    key = prefix + goal.group(1)  # an Azure or GCP target is in that bill's currency, so it is kept apart
                    conn.execute("INSERT INTO kpi_targets(kpi, target, updated_by, updated_at) VALUES (?,?,?,?) ON CONFLICT(kpi) DO UPDATE SET "
                                 "target=excluded.target, updated_by=excluded.updated_by, updated_at=excluded.updated_at", (key, target, user, utc_now()))
                    orch.audit.record("kpi.target", {"kpi": goal.group(1), "target": target, "user": user})
                    return self._json(200, {"kpi": goal.group(1), "target": target})
                if path == "/api/dashboards":
                    saved = dashboards.save(conn, user, data, reference_day(conn))
                    orch.audit.record("dashboard.saved", {"id": saved["id"], "user": user})
                    return self._json(201, saved)
                changed = re.match(r"^/api/dashboards/(\d+)$", path)
                if changed:
                    saved = dashboards.change(conn, user, int(changed.group(1)), data, reference_day(conn), dashboard_admin())
                    orch.audit.record("dashboard.changed", {"id": saved["id"], "user": user, "shared": saved["shared"]})
                    return self._json(200, saved)
                if path == "/api/pins":
                    title = data.get("title")
                    if not isinstance(title, str) or not 0 < len(title.strip()) <= 120:
                        raise ApiError(400, "title must be 1-120 characters")
                    q = CostQuery.from_dict(data.get("query") or {})
                    cur = conn.execute("INSERT INTO pins(title, query_json, created_at) VALUES (?,?,?)",
                                       (title.strip(), json.dumps(q.to_dict()), utc_now()))
                    orch.audit.record("pin.created", {"id": cur.lastrowid, "title": title.strip()})
                    return self._json(201, {"id": cur.lastrowid})
                raise ApiError(404, "Not found")
            self._dispatch(route)

        def do_DELETE(self):
            path = urlparse(self.path).path

            def route(conn):
                data = self._body()  # enforces JSON content type + same origin
                user = self._user()
                if clouds.is_azure() and path.startswith("/api/budgets"):
                    raise ApiError(404, "AWS Budgets is not part of the Azure workspace.")
                if cloud_app.enabled() and path == "/api/budgets/aws":
                    if not cloud_app.aws_writes_enabled():
                        raise ApiError(403, "Read-only: CostLens does not delete AWS Budgets.")
                    result = aws_budgets.backend().delete(data)
                    Orchestrator(conn).audit.record("aws.budgets.delete", {"name": data.get("name"), "user": user})
                    return self._json(200, result)
                if cloud_app.enabled() and any(path.startswith(prefix) for prefix in ("/api/optimize/","/api/govern/","/api/anomalies/","/api/budgets")):
                    raise ApiError(501,"This workflow is not connected to the cloud backend yet.")
                for pattern, remove, cast in ((r"^/api/memories/(\d+)$", session.delete_memory, int),
                                              (r"^/api/reports/(\d+)$", session.delete_report, int),
                                              (r"^/api/conversations/([0-9a-f]{16})$", session.delete_conversation, str)):
                    ms = re.match(pattern, path)
                    if ms:
                        if not remove(conn, user, cast(ms.group(1))):
                            raise ApiError(404, "Not found")
                        return self._json(200, {"deleted": ms.group(1)})
                mi = re.match(r"^/api/optimize/([0-9a-f]{16})/implemented$", path)
                if mi:
                    if not verify.undo(conn, mi.group(1)):
                        raise ApiError(404, "No recorded change for this finding")
                    Orchestrator(conn).audit.record("optimize.implemented_undone", {"id": mi.group(1)})
                    return self._json(200, {"undone": mi.group(1)})
                mb = re.match(r"^/api/budgets/(\d+)$", path)
                if mb:
                    if not budgets.delete(conn, int(mb.group(1))):
                        raise ApiError(404, "Budget not found")
                    return self._json(200, {"deleted": int(mb.group(1))})
                told = re.match(r"^/api/environment/notes/(\d{1,12})$", path)
                if told:
                    if not may_buy():
                        raise ApiError(403, "Only an administrator can change what every agent is told about the environment.")
                    if not environment.delete_note(conn, int(told.group(1))):
                        raise ApiError(404, "Note not found")
                    Orchestrator(conn).audit.record("environment.note.deleted", {"id": int(told.group(1)), "user": user})
                    return self._json(200, {"deleted": int(told.group(1))})
                repo = re.match(r"^/api/repositories/(\d{1,12})$", path)
                if repo:
                    if not conn.execute("DELETE FROM repositories WHERE id = ?", (int(repo.group(1)),)).rowcount:
                        raise ApiError(404, "Repository not found")
                    Orchestrator(conn).audit.record("repository.removed", {"id": int(repo.group(1)), "user": user})
                    return self._json(200, {"deleted": int(repo.group(1))})
                written = re.match(r"^/api/kpi-goals/(\d{1,12})$", path)
                if written:
                    if not any(g["id"] == int(written.group(1)) for g in written_goals(conn)):  # only a goal of this cloud's workspace
                        raise ApiError(404, "Goal not found")
                    if not conn.execute("DELETE FROM kpi_goals WHERE id = ?", (int(written.group(1)),)).rowcount:
                        raise ApiError(404, "Goal not found")
                    Orchestrator(conn).audit.record("kpi.goal_deleted", {"id": int(written.group(1)), "user": user})
                    return self._json(200, {"deleted": int(written.group(1))})
                saved = re.match(r"^/api/dashboards/(\d+)$", path)
                if saved:
                    dashboards.remove(conn, user, int(saved.group(1)), dashboard_admin())
                    Orchestrator(conn).audit.record("dashboard.deleted", {"id": int(saved.group(1)), "user": user})
                    return self._json(200, {"deleted": int(saved.group(1))})
                made = re.match(r"^/api/virtual-tags/([a-z0-9_]{1,40})$", path)
                if made:
                    virtual_tags.remove(conn, made.group(1))
                    Orchestrator(conn).audit.record("virtual_tag.deleted", {"key": made.group(1), "user": user})
                    return self._json(200, {"deleted": made.group(1)})
                m = re.match(r"^/api/pins/(\d+)$", path)
                if not m:
                    raise ApiError(404, "Not found")
                cur = conn.execute("DELETE FROM pins WHERE id=?", (int(m.group(1)),))
                if cur.rowcount == 0:
                    raise ApiError(404, "Pin not found")
                Orchestrator(conn).audit.record("pin.deleted", {"id": int(m.group(1))})
                return self._json(200, {"deleted": int(m.group(1))})
            self._dispatch(route)

    return Handler


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8765, source_label: str = "local folder") -> ThreadingHTTPServer:
    from .agent.telemetry import configure_aws_export
    configure_aws_export()
    httpd = ThreadingHTTPServer((host, port), make_handler(db_path, source_label))
    httpd.daemon_threads = True
    return httpd
