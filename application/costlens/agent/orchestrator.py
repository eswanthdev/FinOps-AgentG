"""Orchestrator and specialist workers.

Implemented now: the Visualization worker (cost exploration and variance) here,
the Cost Optimization Engineer workers in agent/optimize.py and the Governance
workers in agent/govern.py. PLANNED_WORKERS lists anything declared but not built.

Workers only reach data through bounded, typed tools. In this release no model
is called: the orchestrator is deterministic code and says so in every reply.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from .. import clouds
from ..query import engine, kpis
from ..query.model import CostQuery, QueryError
from ..store import utc_now
from .interpreter import DeterministicInterpreter, Interpretation, Vocabulary

PLANNED_WORKERS: dict[str, str] = {}
ACTIVE_WORKERS = {
    "visualization": "Cost exploration and change analysis",
    "optimize": "Cost Optimization Engineer: validated savings estimates and reviewable plans (read-only, makes no changes)",
    "govern": "Governance: policy checks and draft guardrails (drafts only, applies nothing)",
    "anomalies": "Deterministic daily anomaly detection",
    "budgets": "Budgets, run-rate forecasts and budget alerts (CostLens budgets, not AWS Budgets)",
}
_GOVERN_RE = re.compile(r"\b(scps?|guardrails?|governance|polic(y|ies)|violations?|complian\w*|enforce\w*|limit spend|"
                        r"(no|without( an?)?) owner|who owns)\b", re.I)
_REALISED_RE = re.compile(r"\b(reali[sz]ed sav\w*|actual sav\w*|how much (have|did) (we|i) sav\w*)\b", re.I)
_OPTIMIZE_RE = re.compile(r"\b(optimi[sz]\w*|rightsiz\w*|right-siz\w*|waste\w*|idle|save money|sav\w+ opportunit\w*|"
                          r"how (much )?(can|could|do|should) (we|i|\S+) save|"
                          r"(reduce|reducing|lower|cut|trim)\b[^.?!]*\b(costs?|spend\w*|bills?))\b", re.I)
_ANOMALY_RE = re.compile(r"\b(anomal\w*|unusual|unexpected|abnormal|outliers?)\b", re.I)
_FORECAST_RE = re.compile(r"\b(forecast\w*|predict\w*|projection|projected|end of (the )?(month|quarter|year)|"
                          r"run[- ]?rate|where will .* land)\b", re.I)
_LIST_BUDGETS_RE = re.compile(r"\b(list|show|what are|which|my|all)\b.*\bbudgets\b|^budgets\??$", re.I)


def _bill_currency(facts):
    """What-if amounts in the bill's currency: the Azure export's (often INR), else US dollars."""
    return clouds.bill(facts.get("currency") if isinstance(facts, dict) else None)


_SECRET_PATTERNS = [
    re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"(?i)\b(aws_secret_access_key|secret|token|password)\s*[:=]\s*\S+"),
    re.compile(r"\b[A-Za-z0-9/+=]{40}\b"),
]


def redact(text: str) -> str:
    for p in _SECRET_PATTERNS:
        text = p.sub("[REDACTED]", text)
    return text


def model_mode() -> dict:
    from .. import cloud_app
    if cloud_app.enabled():
        return cloud_app.mode()
    provider = os.environ.get("COSTLENS_MODEL_PROVIDER", "").strip().lower()
    if provider in ("bedrock", "bedrock-nova", "bedrock-converse"):
        if importlib.util.find_spec("anthropic" if provider == "bedrock" else "boto3"):
            return {"mode": "model", "label": "AI-assisted mode",
                    "detail": "A model chooses read-only tools and writes the answer. Every number comes from code. "
                              "If the model fails, answers fall back to fixed rules."}
        return {"mode": "deterministic", "label": "Deterministic mode",
                "detail": "Bedrock is selected but the optional package is not installed. Running fixed rules only."}
    if provider:
        return {"mode": "deterministic", "label": "Deterministic mode",
                "detail": f"Model provider '{provider}' is not supported. Running deterministic rules only."}
    return {"mode": "deterministic", "label": "Deterministic mode",
            "detail": "No AI model is configured. Questions are interpreted by fixed rules and every number is "
                      "computed by code."}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    handler: Callable[..., Any]


class AuditLog:
    def __init__(self, conn):
        self.conn = conn

    def record(self, event_type: str, detail: dict) -> None:
        self.conn.execute("INSERT INTO audit_events(ts, event_type, detail) VALUES (?,?,?)",
                          (utc_now(), event_type, json.dumps(detail, sort_keys=True, default=str)))


class VisualizationWorker:
    name = "visualization"

    def __init__(self, conn, audit: AuditLog):
        self.conn = conn
        self.audit = audit
        self.tools = {
            "query_costs": Tool("query_costs", "Run a validated CostQuery against ingested CUR data.", self._query_costs),
            "data_coverage": Tool("data_coverage", "Coverage and freshness for a date range.", self._coverage),
        }

    def _query_costs(self, q: CostQuery) -> dict:
        if not isinstance(q, CostQuery):
            raise TypeError("query_costs takes a CostQuery")
        q.validate()
        return engine.run(self.conn, q)

    def _coverage(self, start: date, end: date) -> dict:
        return engine.coverage(self.conn, start, end)

    def call(self, tool: str, **kwargs) -> Any:
        if tool not in self.tools:
            raise PermissionError(f"tool {tool!r} is not available to the {self.name} worker")
        result = self.tools[tool].handler(**kwargs)
        self.audit.record("tool.call", {"worker": self.name, "tool": tool,
                                         "status": result.get("status") if isinstance(result, dict) else None})
        return result

    def follow_ups(self, result: dict) -> list[str]:
        if result.get("status") != "ok":
            return []
        q = result["query"]
        out = []
        if result["kind"] == "variance":
            groups = result["drivers"]["groups"]
            if groups:
                g = groups[0]
                out.append(f"Daily cost for usage type {g['usage_type']} in the last 30 days")
            out.append("Show the same change by account")
            out.append("Show amortized cost by service last month")
        else:
            series = result.get("series") or []
            if q["group_by"] == "service" and series and series[0]["key"] not in ("Other",):
                out.append(f"Break down {series[0]['key']} by usage type")
            if q["group_by"] != "account":
                out.append("Now by account")
            out.append("Why did it change vs the previous period?")
            if q["metric"] == "unblended":
                out.append("Show it as amortized cost")
        return out[:4]


class Orchestrator:
    def __init__(self, conn):
        self.conn = conn
        self.audit = AuditLog(conn)
        self.interpreter = DeterministicInterpreter()
        self.visualization = VisualizationWorker(conn, self.audit)

    def vocabulary(self) -> Vocabulary:
        from ..cloud_app import virtual_values
        dv = engine.dimension_values(self.conn, limit=200)
        return Vocabulary(
            services=[x["value"] for x in dv["service"]],
            accounts=engine.account_names(self.conn),
            regions=[x["value"] for x in dv["region"]],
            usage_types=[x["value"] for x in dv["usage_type"]],
            tags=dv["tags"], virtual=virtual_values(),
        )

    def plan_dashboard(self, data: dict, user_id: str = "local") -> dict:
        """Plan a live dashboard for a question, or for an adjusted query. Runs no billing query and no model."""
        from . import dashboard_plan
        from . import aicost, boards, whatif
        from .. import cloud_app, clouds
        live = cloud_app.enabled()
        azure = clouds.is_azure()
        gcp = clouds.is_gcp()  # AI costs, what-if and the activity log have Azure and GCP versions
        today = date.today() if live else engine.reference_date(self.conn)
        if data.get("query") is not None:
            plan = dashboard_plan.from_query(data["query"], str(data.get("title") or ""), data.get("asked"), str(data.get("subject") or ""), data.get("second"),
                                             today, data.get("more"), data.get("looks"))
        elif data.get("board") is not None:
            plan = boards.board(data["board"], cloud_app.vocabulary() if live else self.vocabulary(), today)
        else:
            vocabulary, days = (cloud_app.vocabulary(), cloud_app.cached_days()) if live else (self.vocabulary(), engine.data_days(self.conn))
            previous = None
            if isinstance(data.get("previous"), dict):
                try:
                    previous = CostQuery.from_dict(data["previous"])
                except QueryError:
                    previous = None
            question = str(data.get("question") or "")[:2000]
            seen = dashboard_plan.Seen.from_dict(data.get("seen"))
            if live:
                from . import audit
                known = audit.read(question, vocabulary, today, vocabulary.accounts, data.get("activity") if isinstance(data.get("activity"), dict) else None)
                if known:
                    self.audit.record("dashboard.planned", {"status": "activity", "widgets": 0})
                    return {"status": "activity"}
            wanted = None if azure else aicost.read(question)
            if wanted:
                from . import session
                names = {"idle": "what was paid while no model was called", "cache": "whether prompt caching pays", "owners": "who owns the AI cost", "answers": "what one AI answer costs", "bill": "the full AI bill", "parts": "what each part of each agent costs"}
                conversation = session.ensure_conversation(self.conn, user_id, str(data.get("conversation_id") or "") or None, question)
                session.add_message(self.conn, conversation, "user", question, user_id=user_id)
                session.add_message(self.conn, conversation, "assistant", f"Showed AI costs of the last {wanted['days']} days: {names[wanted['section']]}.", user_id=user_id)
                self.audit.record("dashboard.planned", {"status": "aicost", "widgets": 0})
                return {"status": "aicost", **wanted, "conversation_id": conversation}
            scenario = None if azure else whatif.read(question, vocabulary, previous, seen, data.get("whatif") if isinstance(data.get("whatif"), dict) else None, data.get("page") == "whatif")
            if scenario:
                self.audit.record("dashboard.planned", {"status": "whatif", "widgets": 0})
                return {"status": "whatif", "scenario": scenario}
            plan = dashboard_plan.plan(question, vocabulary, today, previous, seen, days)
            answered = plan["status"] in ("unavailable", "not_in_bill", "no_data") or plan["status"] == "ok" and model_mode()["mode"] != "model"
            if answered and question.strip():  # otherwise ask() keeps the question with the written answer
                from . import session
                conversation = session.ensure_conversation(self.conn, user_id, str(data.get("conversation_id") or "") or None, question)
                session.add_message(self.conn, conversation, "user", question, user_id=user_id)
                session.add_message(self.conn, conversation, "assistant", plan["message"] or f"Built a live dashboard: {plan['title']}.", user_id=user_id)
                plan["conversation_id"] = conversation
        plan["target"] = kpis.month_target(self.conn, plan)
        self.audit.record("dashboard.planned", {"status": plan["status"], "widgets": len(plan["widgets"])})
        return plan

    def _what_if(self, raw) -> tuple[dict, dict, dict]:
        """(checked scenario, facts from the bill, the calculated answer)."""
        from .. import cloud_app
        from ..query import whatif
        live = cloud_app.enabled()
        scenario = whatif.validate(raw)
        today = date.today() if live else engine.reference_date(self.conn)
        inside = [scenario[k] for k in ("section", "kind", "find", "page")]
        facts = (cloud_app.whatif_facts(scenario["filters"], scenario["words"], scenario["topic"], *inside) if live else
                 whatif.local_facts(self.conn, scenario["filters"], scenario["words"], scenario["topic"], today, *inside))
        if live:
            places = sorted({(x["account"], x["region"]) for x in facts["lines"] if x["region"] in whatif.REGIONS})
            titles = cloud_app.resource_names([list(p) for p in places]) if places else {}
            for x in facts["lines"]:
                name = titles.get(x["resource"].split(":")[-1].split("/")[-1]) if x["resource"] else None
                if name:
                    x["title"] = name
        unknown = ""
        if scenario["items"] is None:
            ids, matched = whatif.choose(facts, scenario) if scenario["words"] else (None, [])
            named = {whatif.item_id(x): whatif.item_name(x) for x in facts["lines"]}
            if ids:
                scenario["items"] = ids
                scenario["label"] = named[ids[0]] if len({named[i] for i in ids}) == 1 else f"{len(ids)} items named {' '.join(matched)}"
            elif not scenario["label"] and not scenario["filters"]:
                scenario["items"] = []
                unknown = (f"I found nothing named {' '.join(scenario['words'])} in the last {whatif.DAYS} days of your bill." if scenario["words"] else
                           "I could not tell which service or resource you mean.")
        prices = {}
        if scenario["action"] in ("type", "region") and live:
            picked = [x for x in facts["lines"] if scenario["items"] is None or whatif.item_id(x) in scenario["items"]]
            wanted = whatif.wanted_prices(picked, scenario)
            if clouds.is_gcp():  # Google's prices are not read yet: a new size or location is not priced, never priced from AWS
                found = [{**w, "price": None} for w in wanted]
            elif clouds.is_azure():  # Azure's public retail price list (query/azure_prices), sizes only
                from ..query import azure_prices
                asks = azure_prices.what_if_asks(wanted) if scenario["action"] == "type" else []
                got = iter(azure_prices.prices([a for a in asks if a]))
                found = [{**w, "price": next(got) if a else None} for w, a in zip(wanted, asks)]
            else:
                found = cloud_app.list_prices(wanted) if wanted else []
            prices = {tuple(p[k] for k in ("service", "usage_type", "operation", "region")): p["price"] for p in found}
        now = datetime.now(timezone.utc).replace(tzinfo=None) if live else datetime(today.year, today.month, today.day)
        accounts = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])} if live else engine.account_names(self.conn)
        with _bill_currency(facts):
            result = whatif.assess(facts, scenario, now, prices, accounts)
        if clouds.is_gcp() and scenario["action"] in ("region", "type") and result["state"] in ("ok", "misfit"):
            result["lead"] = ("Another size or location cannot be priced for Google Cloud yet. Stopping, deleting, fewer hours and using less "
                              "are worked out from the bill.")
        if clouds.is_azure() and scenario["action"] == "region" and result["state"] in ("ok", "misfit"):
            result["lead"] = ("Moving to another location cannot be priced for Azure yet. Stopping, deleting, fewer hours, using less and a size "
                              "one smaller or bigger can be worked out from the bill and Azure's retail prices.")
        if scenario["words"] and scenario["items"] is None and result["state"] == "ok":
            result["notes"].insert(0, f"No resource name contains {' or '.join(scenario['words'][:3])}, so this covers all of {scenario['label'] or 'the bill'}.")
        if unknown:
            result["lead"] = unknown + (" Choose it in the list below." if result["items"] else "")
        return scenario, facts, result

    def _what_if_checks(self, scenario: dict, facts: dict, result: dict) -> dict:
        """Live checks of the items that would change, most expensive first, and how much of the saving looks safe."""
        from .. import cloud_app
        from ..query import dependencies, whatif
        from ..query.athena import display
        empty = {"status": "ok", "checks": [], "summary": "", "total": 0}
        if clouds.is_azure():  # Azure's own records: the hourly resource list, Azure Monitor and the Activity Log (query/azure_safety)
            return self._azure_what_if_checks(scenario, result, empty)
        if clouds.is_gcp():  # Google's own records: the hourly resource list (query/gcp_safety); never AWS
            return self._gcp_what_if_checks(scenario, result, empty)
        if not cloud_app.enabled():
            return {**empty, "status": "unavailable", "summary": "Live checks need a connected AWS account. This figure comes from the bill only."}
        if not result["items"] and scenario["topic"] == "CloudTrail":
            found = cloud_app.live_checks([], scenario["action"], trails=True)
            return {**empty, "checks": found or [], "total": len(found or [])} if found is not None else {**empty, "status": "unavailable"}
        changed = [i for i in result["items"] if i["picked"] and (scenario["action"] in ("none", "percent") or int(i["saving_nanos"]))]
        if not changed or scenario["action"] == "region":
            return empty
        chosen = changed[:dependencies.MAX_CHECKS]
        lines = {i["id"]: [{k: x[k] for k in ("usage_type", "last")} for x in facts["lines"] if whatif.item_id(x) == i["id"]] for i in chosen}
        items = [{"id": i["id"], "name": i["name"], "resource": i["resource"], "code": i["code"], "kind": i["kind"], "account": i["account_id"], "region": i["region"] or "us-east-1"} for i in chosen]
        for i in items:
            if ":bedrock:" in i["resource"]:
                today = date.today()
                try:
                    who = cloud_app.query({"start": (today - timedelta(days=30)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": "caller", "granularity": "total", "filters": {"resource": [i["resource"]]}})
                    i["callers"] = [s["name"] for s in who.get("series", []) if not s["name"].startswith("(")][:5]
                except cloud_app.CloudUnavailable:
                    pass
        found = cloud_app.live_checks(items, scenario["action"], scenario.get("off"), scenario["zone"], lines)
        if found is None:
            return {**empty, "status": "unavailable", "summary": "Live checks are not connected yet. This figure comes from the bill only."}
        self._made_by(found, items)
        saving = {i["id"]: int(i["saving_nanos"]) for i in chosen}
        for c in found:
            c["saving"] = display(saving.get(c["id"], 0)) if saving.get(c["id"], 0) > 0 else ""
        count = lambda v: sum(c["verdict"] == v for c in found)
        safe, total = sum(saving[c["id"]] for c in found if c["verdict"] == "ok"), sum(saving.values())
        parts = [f"{count(v)} {text}" for v, text in (("stop", "in use or blocked"), ("care", "to check first"), ("ok", "with nothing using it"), ("unknown", "that could not be fully checked"), ("gone", "already gone")) if count(v)]
        summary = f"Checked {len(found)} of {len(changed)} item{'s' if len(changed) != 1 else ''} in AWS: {', '.join(parts)}."
        if scenario["action"] in ("stop", "delete", "hours") and total > 0:
            later = sum(saving[c["id"]] for c in found if c["verdict"] in ("care", "unknown"))
            parts = [f"{display(safe)} of the {display(total)} a month looks safe to save now"] * bool(safe) + [f"{display(later)} a month needs a check first"] * bool(later)
            summary += f" {'; '.join(parts) if parts else 'Nothing here can be saved safely as it is now'}."
        return {**empty, "checks": found, "summary": summary, "total": len(changed)}

    @staticmethod
    def _azure_what_if_checks(scenario: dict, result: dict, empty: dict) -> dict:
        from .. import cloud_app
        from ..query import azure_safety, azure_topology, dependencies
        from ..query.athena import display
        if not cloud_app.enabled():
            return {**empty, "status": "unavailable"}
        changed = [i for i in result["items"] if i["picked"] and (scenario["action"] in ("none", "percent") or int(i["saving_nanos"]))]
        if not changed or scenario["action"] == "region":
            return empty
        chosen = [i for i in changed if str(i.get("resource") or "").lower().startswith("/subscriptions/")][:dependencies.MAX_CHECKS]
        if not chosen:
            return {**empty, "summary": "These lines of the bill name no single Azure resource, so there is nothing to check in Azure."}
        doc, _ = azure_topology.load()
        found = azure_safety.what_if(chosen, scenario["action"], doc, date.today())
        saving = {i["id"]: int(i["saving_nanos"]) for i in chosen}
        for c in found:
            c["saving"] = display(saving.get(c["id"], 0)) if saving.get(c["id"], 0) > 0 else ""
        count = lambda v: sum(c["verdict"] == v for c in found)  # noqa: E731
        parts = [f"{count(v)} {text}" for v, text in (("stop", "in use"), ("care", "to check first"), ("ok", "with nothing using it"), ("unknown", "that could not be checked"), ("gone", "already gone")) if count(v)]
        summary = f"Checked {len(found)} of {len(changed)} item{'s' if len(changed) != 1 else ''} in Azure's own records: {', '.join(parts)}."
        safe, total = sum(saving[c["id"]] for c in found if c["verdict"] == "ok"), sum(saving.values())
        if scenario["action"] in ("stop", "delete", "hours") and total > 0:
            later = sum(saving[c["id"]] for c in found if c["verdict"] in ("care", "unknown"))
            said = [f"{display(safe)} of the {display(total)} a month looks safe to save now"] * bool(safe) + [f"{display(later)} a month needs a check first"] * bool(later)
            summary += f" {'; '.join(said) if said else 'Nothing here can be saved safely as it is now'}."
        return {**empty, "checks": found, "summary": summary, "total": len(changed)}

    @staticmethod
    def _titles(facts: dict) -> dict:
        """Resource ID -> name, for the items that have a Name tag."""
        return {x["resource"].split(":")[-1].split("/")[-1].lower(): x["title"] for x in facts["lines"] if x.get("title")}

    def _made_by(self, checks: list[dict], items: list[dict]) -> None:
        """Adds who created each checked resource, when the trail knows it."""
        from .. import cloud_app
        from ..query import audit
        ids = {i["id"]: i["resource"].split(":")[-1].split("/")[-1].lower() for i in items if i["resource"]}
        ids = {k: v for k, v in ids.items() if audit.WORD.fullmatch(v)}
        if not ids:
            return
        try:
            result = cloud_app.activity({"kind": "created", "names": sorted(set(ids.values()))})
        except (cloud_app.CloudUnavailable, ValueError):
            return
        events = (result or {}).get("found", {}).get("events", [])
        for c in checks:
            made = [e for e in events if ids.get(c["id"]) in e["ids"] and e["name"] not in ("CreateTags", "CreateSnapshots", "CreateSnapshot", "RegisterTargets", "CreateImage")]
            if made:
                first = min(made, key=lambda e: e["time"])
                c["facts"].insert(0, f"Created on {audit.when(first['time'])} by {first['who']}" + (f", through {first['how']}." if first["how"] != "the AWS API" else "."))

    def activity(self, data: dict, user_id: str = "local") -> dict:
        """Who did what, in every account of the organisation. Read-only, from the CloudTrail organisation trail."""
        from .. import cloud_app
        from ..query import audit as records
        from ..query import whatif
        from . import audit, session
        question, today = str(data.get("question") or "").strip()[:2000], date.today()
        last = data.get("last") if isinstance(data.get("last"), dict) and isinstance(data["last"].get("filters"), dict) else None
        from .. import clouds
        if clouds.is_azure() or clouds.is_gcp():
            return self._cloud_activity(question, last, data, user_id, today)
        if not cloud_app.enabled():
            return {"status": "unavailable", "lead": "Activity needs a connected AWS account with an organisation trail.", "changes": []}
        names = cloud_app.account_names()
        wanted = audit.read(question, cloud_app.vocabulary(), today, names, last) or {"filters": {"kind": "changed", "start": (today - timedelta(days=7)).isoformat()}, "named": [], "any_time": False}
        filters = dict(wanted["filters"])
        places = [[a, r] for a in cloud_app.vocabulary().accounts for r in cloud_app.vocabulary().regions if r in whatif.REGIONS]
        titles = {k.lower(): v for k, v in cloud_app.resource_names(places[:20]).items()}
        for word in wanted["named"]:  # checkout-api is a Name tag; the records know only i-0ee0…
            filters["names"] = list(dict.fromkeys([*filters.get("names", []), *[i for i, t in titles.items() if word == t.lower() or len(word) > 4 and word in t.lower()]]))[:60]
        result = cloud_app.activity(filters)
        if result is None:
            return {"status": "unavailable", "lead": "No organisation trail is connected yet.", "changes": []}
        found, names = result["found"], result.get("names") or names
        changes = records.group(found, titles, names)
        people = sorted({c["who"] for c in changes if c["person"]})
        since = date.fromisoformat(filters.get("start") or today.isoformat())
        period = "in the records" if wanted["any_time"] else f"since {since.day} {since:%B %Y}"
        if not changes:
            lead = f"I found no matching change {period}."
        elif (wanted["named"] or filters.get("thing") and len(changes) <= 3) and filters["kind"] in ("created", "deleted", "deployed", "stopped"):
            ok = [c for c in changes if not c["failed"] and (filters["kind"] != "created" or not c["did"].startswith("tagged"))] or changes
            lead = records.answer(min(ok, key=lambda c: c["time"]) if filters["kind"] == "created" else ok[0], filters.get("names", []), filters["kind"]) + "."
        else:
            lead = f"{len(changes)} change{'s' if len(changes) != 1 else ''} {period}" + (f", by {', '.join(people[:4])}{f' and {len(people) - 4} more' if len(people) > 4 else ''}." if people else ", all by AWS services or programs.")
        root = any(c["who"] == "the root user" for c in changes)
        notes = ["The root user is one shared login, so the records cannot show which person used it. Give each person their own login to see names here."] if root else []
        if found["hits"] > len(found["events"]):
            notes.append(f"Only the newest {len(found['events'])} of {found['hits']} records are used. Ask for a shorter period or a name.")
        out = {"status": "ok", "question": question, "lead": lead, "notes": notes, "changes": [{**{k: v for k, v in c.items() if k != "ids"}, "parts": c["parts"][:40], "more": max(0, len(c["parts"]) - 40)} for c in changes[:100]],
               "total": len(changes), "filters": filters, "named": wanted["named"], "any_time": wanted["any_time"], "accounts": len(found["accounts"]),
               "coverage": "Changes are recorded in every account of the organisation since 16 December 2026, a few minutes after they happen. For the main account, changes from the 90 days before that were added once."}
        if question and data.get("save") is not False:
            conversation = session.ensure_conversation(self.conn, user_id, str(data.get("conversation_id") or "") or None, question)
            session.add_message(self.conn, conversation, "user", question, user_id=user_id)
            session.add_message(self.conn, conversation, "assistant", lead, user_id=user_id)
            out["conversation_id"] = conversation
        self.audit.record("activity", {"kind": filters["kind"], "changes": len(changes)})
        out["_titles"] = titles
        return out

    def _cloud_activity(self, question: str, last, data: dict, user_id: str, today: date) -> dict:
        """Who did what in Azure or Google Cloud, from the copy the hourly job keeps of the cloud's own activity log. Read-only."""
        from .. import cloud_app, clouds
        from ..query import audit as records
        from ..query import azure_topology, cloud_activity, gcp_topology
        from . import audit, session
        cloud, name = clouds.current(), clouds.name()
        log = "Azure Activity Log" if cloud == "azure" else "Google Cloud Admin Activity audit log"
        if not cloud_app.enabled():
            return {"status": "unavailable", "lead": f"Activity needs {name} connected to this CostLens.", "changes": []}
        doc, why = azure_topology.load() if cloud == "azure" else gcp_topology.load()
        if doc is None:
            return {"status": "unavailable", "lead": why or f"The {log} has not been read yet. The jobs function reads it every hour.", "changes": []}
        if "activity" not in doc:
            return {"status": "unavailable", "lead": f"The {log} has not been read yet. The jobs function reads it every hour.", "changes": []}
        vocabulary = cloud_app.vocabulary()
        names = dict(vocabulary.accounts) if isinstance(vocabulary.accounts, dict) else {}
        wanted = audit.read(question, vocabulary, today, names, last) or {"filters": {"kind": "changed", "start": (today - timedelta(days=7)).isoformat()}, "named": [], "any_time": False}
        filters = {k: v for k, v in wanted["filters"].items() if k not in ("accounts", "regions")}
        filters["names"] = cloud_activity.known_names(doc, cloud, [n.lower() for n in filters.get("names") or []])
        wanted = {**wanted, "named": [n for n in wanted["named"] if n.lower() in filters["names"]]}
        found = cloud_activity.search(doc, cloud, filters, today)
        widened = False
        if not found["events"] and filters.get("kind") != "logins" and date.fromisoformat(filters.get("start") or today.isoformat()) > today - timedelta(days=cloud_activity.KEPT_DAYS):
            # nothing in the days asked for: the copy holds 30 days, so look at all of them and say so
            filters = {**filters, "start": (today - timedelta(days=cloud_activity.KEPT_DAYS)).isoformat(), "end": (today + timedelta(days=1)).isoformat()}
            found = cloud_activity.search(doc, cloud, filters, today)
            widened = bool(found["events"])
        changes = records.group(found, {}, names)
        people = sorted({c["who"] for c in changes if c["person"]})
        since = max(date.fromisoformat(filters.get("start") or today.isoformat()), today - timedelta(days=cloud_activity.KEPT_DAYS))
        period = f"in the last {cloud_activity.KEPT_DAYS} days" if wanted["any_time"] else f"since {since.day} {since:%B %Y}"
        if filters.get("kind") == "logins":
            lead = f"Sign-ins are not in the {log}, so they cannot be shown here."
        elif not changes:
            lead = f"I found no matching change {period}."
        elif (wanted["named"] or filters.get("thing") and len(changes) <= 3) and filters["kind"] in ("created", "deleted", "deployed", "stopped"):
            lead = records.sentence(min(changes, key=lambda c: c["time"]) if filters["kind"] == "created" else changes[0]) + "."
        else:
            lead = f"{len(changes)} change{'s' if len(changes) != 1 else ''} {period}" + (f", by {', '.join(people[:4])}{f' and {len(people) - 4} more' if len(people) > 4 else ''}." if people else ", all by applications or the cloud itself.")
        notes = [f"Only the newest {len(found['events'])} of {found['hits']} records are used. Ask for a shorter period or a name."] if found["hits"] > len(found["events"]) else []
        if widened:
            notes.append(f"Nothing matched in the days you asked about, so this shows the last {cloud_activity.KEPT_DAYS} days.")
        if cloud == "azure" and filters.get("kind") == "created" and changes:
            notes.append("Azure's log does not tell a new resource from a changed one, so every write is listed. The oldest one in the period is the likely creation.")
        notes += [str(e)[:200] for e in (doc.get("errors") or []) if "activity" in str(e).lower()][:1]
        out = {"status": "ok", "question": question, "lead": lead, "notes": notes, "changes": [{**{k: v for k, v in c.items() if k != "ids"}, "parts": [], "more": 0} for c in changes[:100]],
               "total": len(changes), "filters": filters, "named": wanted["named"], "any_time": wanted["any_time"], "accounts": len(found["accounts"]), "talk": False, "cloud": cloud,
               "coverage": f"From the {log}, read every hour: the successful changes of the last {cloud_activity.KEPT_DAYS} days, the newest 2,000 at most. Last read {str(doc.get('read_at') or '')[:16].replace('T', ' ')} UTC."
                           if cloud == "azure" else f"From the {log}, read every hour: the changes of the last {cloud_activity.KEPT_DAYS} days, the newest 2,000 at most. Last read {str(doc.get('read_at') or '')[:16].replace('T', ' ')} UTC."}
        if question and data.get("save") is not False:
            conversation = session.ensure_conversation(self.conn, user_id, str(data.get("conversation_id") or "") or None, question)
            session.add_message(self.conn, conversation, "user", question, user_id=user_id)
            session.add_message(self.conn, conversation, "assistant", lead, user_id=user_id)
            out["conversation_id"] = conversation
        self.audit.record("activity", {"kind": filters["kind"], "changes": len(changes), "cloud": cloud})
        return out

    def ask_activity(self, data: dict, user_id: str = "local") -> dict:
        """The agent's written answer about the activity on screen; it can search the records again by itself."""
        from .. import cloud_app
        from . import session
        question = str(data.get("question") or "").strip()[:2000]
        if not question:
            raise QueryError("Ask a question first.")
        if not cloud_app.enabled() or model_mode()["mode"] != "model":
            return {"status": "unavailable", "message": "The written answer needs the AI model, which is not connected here."}
        shown = self.activity({"question": str(data.get("about") or question), "last": data.get("last"), "save": False}, user_id)
        from ..query import audit as records
        lines = [f"{records.sentence(c)} [account {c['account']}, {c['region']}]" + (f". It included: {'; '.join(c['parts'][:8])}" if c["parts"] else "") for c in shown["changes"][:30]]
        context = {"today": date.today().isoformat(), "searched": {k: v for k, v in shown.get("filters", {}).items() if v}, "summary": shown["lead"], "changes": lines, "total": shown.get("total", 0), "notes": shown.get("notes", []),
                   "coverage": shown.get("coverage", ""), "titles": dict(list(shown.get("_titles", {}).items())[:400])}
        wanted = str(data.get("conversation_id") or "") or None
        past = session.history(self.conn, user_id, wanted)[-6:]
        conversation = session.ensure_conversation(self.conn, user_id, wanted, question)
        answer = cloud_app.ask_what_if(self.conn, question, context, user_id, conversation, past, "audit_ask", "Activity")
        if data.get("first") is not True:
            session.add_message(self.conn, conversation, "user", question, user_id=user_id)
        session.add_message(self.conn, conversation, "assistant", answer["message"], user_id=user_id)
        return {"status": answer.get("status"), "message": answer["message"], "conversation_id": conversation}

    def what_if(self, data: dict, user_id: str = "local") -> dict:
        """What a change would do to the monthly bill. Reads the bill and the AWS price list; changes nothing in AWS."""
        scenario, _, result = self._what_if(data.get("scenario"))
        question = str(data.get("question") or "").strip()[:2000]
        if question:
            from . import session
            conversation = session.ensure_conversation(self.conn, user_id, str(data.get("conversation_id") or "") or None, question)
            session.add_message(self.conn, conversation, "user", question, user_id=user_id)
            if not (scenario["section"] and result["state"] == "choose"):  # a question about a section is answered by the agent
                session.add_message(self.conn, conversation, "assistant", result["lead"], user_id=user_id)
            result["conversation_id"] = conversation
        self.audit.record("whatif", {"action": scenario["action"], "state": result["state"], "items": len(result["items"])})
        return result

    def what_if_sections(self, account: str = "") -> dict:
        """What is running now, by section: Compute, Storage, Network and so on."""
        from .. import cloud_app
        from ..query import sections, whatif
        live = cloud_app.enabled()
        facts = cloud_app.whatif_sections(account) if live else whatif.local_sections(self.conn, engine.reference_date(self.conn))
        with _bill_currency(facts):
            found = sections.overview(facts["rows"], facts["latest"])
        return {**found, "account": account, "accounts": facts.get("accounts", []), "live": live, "cloud": clouds.current()}

    def stopped_servers(self) -> dict:
        """Servers that are switched off and still cost money: their disks and fixed IP addresses, with the cost from the bill."""
        from .. import cloud_app
        from ..query import whatif
        if clouds.is_azure():  # Azure's hourly resource list: machines that are off, and their disks and addresses on the bill
            return self._azure_stopped_machines()
        if clouds.is_gcp():  # Google's hourly resource list: VMs that are stopped, and their disks and addresses on the bill
            return self._gcp_stopped_machines()
        found = cloud_app.stopped_servers() if cloud_app.enabled() else None
        if found is None:
            return {"status": "unavailable", "servers": []}
        accounts = {a["value"]: a["label"] for a in cloud_app.cached_dimensions().get("account", [])}
        servers = []
        for s in found["servers"]:
            parts = [{"id": i, "kind": kind, **found["costs"][i]} for kind, ids in (("Disk", s["disks"]), ("Fixed IP address", s["addresses"])) for i in ids if i in found["costs"]]
            servers.append({**{k: s[k] for k in ("id", "name", "type", "region", "since")}, "account": accounts.get(s["account"], s["account"]), "account_id": s["account"], "disks": len(s["disks"]), "addresses": len(s["addresses"]),
                            "nanos": sum(p["now"] for p in parts), "parts": [{"id": p["id"], "kind": p["kind"], "item": p["item"], "now": whatif._money(p["now"])} for p in parts]})
        servers.sort(key=lambda s: (-s["nanos"], s["name"]))
        return {"status": "ok", "total": whatif._money(sum(s["nanos"] for s in servers)), "servers": [{**{k: v for k, v in s.items() if k != "nanos"}, "now": whatif._money(s["nanos"])} for s in servers],
                "missed": len(found["missed"])}

    @staticmethod
    def _gcp_what_if_checks(scenario: dict, result: dict, empty: dict) -> dict:
        """What the hourly Google resource list says about each item that would change: whether it still exists and is running."""
        from ..query import gcp_safety, gcp_topology
        changed = [i for i in result["items"] if i["picked"] and (scenario["action"] in ("none", "percent") or int(i["saving_nanos"]))]
        if not changed or scenario["action"] == "region":
            return empty
        doc, why = gcp_topology.load()
        if doc is None:
            return {**empty, "status": "unavailable", "summary": why}
        found = gcp_safety.what_if(changed[:20], scenario["action"], doc)
        return {**empty, "checks": found, "total": len(found),
                "summary": f"Checked {len(found)} item{'s' if len(found) != 1 else ''} against the Google Cloud resource list read within the last hour."}

    @staticmethod
    def _gcp_stopped_machines() -> dict:
        """Stopped VMs from Google's hourly resource list, with what their disks and addresses cost in the last 30 days."""
        from .. import cloud_app
        from ..query import gcp_safety, gcp_topology, whatif
        doc, why = gcp_topology.load()
        if doc is None:
            return {"status": "unavailable", "servers": [], "reason": why}
        try:
            backend = cloud_app.gcp_backend()
        except cloud_app.CloudUnavailable as exc:
            return {"status": "unavailable", "servers": [], "reason": str(exc)}
        cost = gcp_topology.bill(backend, date.today())
        servers = gcp_safety.stopped_machines(doc, cost)
        with clouds.bill(backend.currency):
            return {"status": "ok", "total": whatif._money(sum(s["nanos"] for s in servers)),
                    "servers": [{**{k: v for k, v in s.items() if k not in ("nanos", "parts")}, "now": whatif._money(s["nanos"]),
                                 "parts": [{**p, "now": whatif._money(p["nanos"])} for p in s["parts"]]} for s in servers], "missed": 0}

    @staticmethod
    def _azure_stopped_machines() -> dict:
        from .. import cloud_app
        from ..query import azure_policy_costs, azure_safety, azure_topology, whatif
        if not cloud_app.enabled():
            return {"status": "unavailable", "servers": []}
        doc, _ = azure_topology.load()
        if doc is None:
            return {"status": "unavailable", "servers": []}
        found = azure_safety.stopped_machines(doc)
        if not found:
            return {"status": "ok", "total": whatif._money(0), "servers": [], "missed": 0}
        backend = cloud_app.azure_backend()
        today = date.fromisoformat(backend.scope.reference_date)
        by_id = {x["id"]: x for x in doc.get("resources") or []}
        asked = [{"kind": kind, "account": m["account"], "id": rid} for m in found for kind, ids in (("Disk", m["disks"]), ("Public IP address", m["addresses"])) for rid in ids]
        costs = azure_policy_costs.costs(backend, asked, today - timedelta(days=29), today + timedelta(days=1))["costs"] if asked else []
        cost = {a["id"]: c["nanos"] for a, c in zip(asked, costs) if c}
        items = {}  # resource -> the what-if item of its bill line (subscription|service|resource, as the export writes them)
        if cost:
            from ..query.athena import _literal
            where, params = azure_policy_costs._where(backend, today - timedelta(days=29), today + timedelta(days=1))
            ids = sorted(cost)[:200]
            sql = (f"SELECT DISTINCT subscription_id AS a, service AS s, resource_id AS r FROM {backend._table('azure')} WHERE {where} "
                   f"AND lower(resource_id) IN ({', '.join('?' for _ in ids)})")
            for row in backend._execute("azure", sql, [*params, *map(_literal, ids)])[0]:
                items.setdefault(str(row["r"]).lower(), f"{row['a']}|{row['s']}|{row['r']}")
        names = dict(backend.scope.account_names or {})
        servers = []
        for m in found:
            parts = [{"id": by_id[rid]["name"], "kind": kind, "item": items[rid], "nanos": cost[rid]}
                     for kind, ids in (("Disk", m["disks"]), ("Public IP address", m["addresses"])) for rid in ids if rid in cost and rid in items]
            servers.append({"id": m["id"], "name": m["name"], "type": m["power"], "region": m["region"], "since": m["since"], "account": names.get(m["account"]) or m["account"],
                            "account_id": m["account"], "disks": len(m["disks"]), "addresses": len(m["addresses"]), "nanos": sum(p["nanos"] for p in parts),
                            "parts": [{"id": p["id"], "kind": p["kind"], "item": p["item"], "now": whatif._money(p["nanos"])} for p in parts]})
        servers.sort(key=lambda x: (-x["nanos"], x["name"]))
        return {"status": "ok", "total": whatif._money(sum(x["nanos"] for x in servers)), "servers": [{**{k: v for k, v in x.items() if k != "nanos"}, "now": whatif._money(x["nanos"])} for x in servers],
                "missed": 0}

    def check_what_if(self, data: dict) -> dict:
        """Is it safe? Live, read-only checks in AWS of what the what-if would change."""
        found = self._what_if_checks(*self._what_if(data.get("scenario")))
        self.audit.record("whatif.checked", {"items": len(found["checks"]), "verdicts": sorted({c["verdict"] for c in found["checks"]})})
        return found

    def _adopt(self, question: str, scenario):
        """A follow-up such as "what if I delete it?" sets the change, so the answer has its exact figures. What is ticked stays ticked."""
        from .. import cloud_app
        from . import whatif as reader
        if not isinstance(scenario, dict):
            return scenario
        vocabulary = cloud_app.vocabulary() if cloud_app.enabled() else self.vocabulary()
        found = reader.read(question, vocabulary, None, None, scenario, True)
        if not found or found.get("action") in (None, "none"):
            return scenario
        out = {**scenario, "action": found["action"]}
        for key in ("off", "percent", "to"):
            out.pop(key, None)
            if found.get(key) is not None:
                out[key] = found[key]
        return out

    def ask_what_if(self, data: dict, user_id: str = "local") -> dict:
        """Any question about the what-if on screen, answered by the agent from the bill and the live checks."""
        from .. import cloud_app
        from . import session
        question = str(data.get("question") or "").strip()[:2000]
        if not question:
            raise QueryError("Ask a question first.")
        if not cloud_app.enabled() or model_mode()["mode"] != "model":
            return {"status": "unavailable", "message": "The written analysis needs the AI model, which is not connected here."}
        scenario, facts, result = self._what_if(self._adopt(question, data.get("scenario")))
        checks = self._what_if_checks(scenario, facts, result)
        keep = ("id", "verdict", "headline", "facts", "steps", "unknown", "chain", "name", "saving")
        context = {"change": result["title"], "cost": result["lead"], "totals": result.get("totals"), "notes": result["notes"],
                   "items": [{k: i[k] for k in ("name", "resource", "kind", "service", "region", "account_id", "now", "after", "saving", "why")} for i in result["items"] if i["picked"]][:20],
                   **self._section_context(scenario, result),
                   "live_checks": [{k: c[k] for k in keep if k in c} for c in checks["checks"]], "live_summary": checks["summary"],
                   "titles": self._titles(facts), "cost_warnings": [f"{c['name']}: {c['text']}" for c in result["checks"]]}
        wanted = str(data.get("conversation_id") or "") or None
        past = session.history(self.conn, user_id, wanted)[-6:]
        conversation = session.ensure_conversation(self.conn, user_id, wanted, question)
        answer = cloud_app.ask_what_if(self.conn, question, context, user_id, conversation, past)
        if data.get("first") is not True:  # the first question is already saved with the card
            session.add_message(self.conn, conversation, "user", question, user_id=user_id)
        session.add_message(self.conn, conversation, "assistant", answer["message"], user_id=user_id)
        return {"status": answer.get("status"), "message": answer["message"], "conversation_id": conversation,
                "checked": [s["input"] for s in answer.get("trace", []) if s.get("tool") == "check_resource"]}

    def _section_context(self, scenario: dict, result: dict) -> dict:
        """For a question about a whole section: its items, most expensive first, and how many are not listed."""
        if not scenario["section"] or result["state"] != "choose":
            return {}
        listed = [{k: i[k] for k in ("name", "resource", "kind", "service", "region", "account_id", "now")} for i in result["items"]][:40]
        stopped = []
        if scenario["section"] == "compute":
            try:
                stopped = self.stopped_servers()["servers"][:20]
            except (RuntimeError, ValueError) as exc:  # the answer works without them
                logging.getLogger("costlens.whatif").warning("stopped servers: %s", type(exc).__name__)
        return {"change": "None yet. The person is looking at a section of the bill and asks about it.", "section": result["section"]["name"], "group": scenario["kind"], "search": scenario["find"],
                "items": listed, "items_not_listed": max(result["running_items"] - len(listed), 0), "stopped_servers": stopped}

    def _special(self, question: str) -> dict | None:
        """Route budget, anomaly and forecast requests to their workers."""
        from .. import anomalies, budgets
        text = question.strip()
        ref = engine.reference_date(self.conn)
        if budgets.is_budget_request(text):
            parsed = budgets.parse_budget(text, self.vocabulary(), ref)
            self.audit.record("tool.call", {"worker": "budgets", "tool": "parse_budget", "status": parsed["status"]})
            if parsed["status"] != "ok":
                return {"kind": "budget_clarify", "message": parsed["message"], "worker": "budgets",
                        "suggestions": ["Set up a monthly budget of $5,000 for account 123456789012 and alert ops@example.com at 80% and 100%"]}
            return {"kind": "budget_preview", "worker": "budgets", "preview": parsed,
                    "message": "Here is the budget I understood. Check it, then press Create budget. Nothing is saved until you do."}
        if _LIST_BUDGETS_RE.search(text):
            items = budgets.list_status(self.conn)
            return {"kind": "budget_list", "worker": "budgets", "budgets": items,
                    "message": f"You have {len(items)} budget{'s' if len(items) != 1 else ''}." if items
                    else "No budgets yet. Describe one in plain English, for example: set up a monthly budget of $5,000 for account 123456789012."}
        if _GOVERN_RE.search(text):
            from . import govern
            understood: list[str] = []
            filters = self.interpreter._filters(text.lower(), self.vocabulary(), understood)
            return govern.answer(self.conn, understood, filters, text)
        realised = bool(_REALISED_RE.search(text))
        if realised or _OPTIMIZE_RE.search(text):
            from . import optimize
            understood: list[str] = []
            filters = self.interpreter._filters(text.lower(), self.vocabulary(), understood)
            return optimize.answer(self.conn, understood, filters, realised)
        if _ANOMALY_RE.search(text):
            summ = anomalies.summary(self.conn)
            self.audit.record("tool.call", {"worker": "anomalies", "tool": "detect", "status": "ok"})
            items = summ["anomalies"]
            open_items = [a for a in items if a["status"] == "open"]
            if not items:
                msg = "No cost anomalies found in the ingested data with the current detection rules."
            else:
                top = items[0]
                msg = (f"I found {len(items)} cost anomal{'ies' if len(items) != 1 else 'y'} ({len(open_items)} open). "
                       f"The largest: {top['service']} in {top['account']} from {top['start']}, "
                       f"{top['impact_display']} above expected. {top['explanation']}")
            return {"kind": "anomalies", "worker": "anomalies", "anomalies": items[:5], "total": len(items),
                    "method": summ["method"], "message": msg}
        if _FORECAST_RE.search(text):
            if re.search(r"\bnext (month|quarter|year)\b", text, re.I):
                return {"kind": "forecast_clarify", "worker": "budgets",
                        "message": "This release forecasts only to the end of the current month, quarter or year.",
                        "suggestions": ["Forecast this month's cost", "Forecast EC2 cost for this quarter"]}
            understood: list[str] = []
            filters = self.interpreter._filters(text.lower(), self.vocabulary(), understood)
            period = "quarterly" if re.search(r"quarter", text, re.I) else "yearly" if re.search(r"\byear", text, re.I) else "monthly"
            metric = "amortized" if re.search(r"amorti[sz]ed", text, re.I) else "unblended"
            start, end = budgets.period_window(period, ref)
            fc = budgets.forecast(self.conn, filters, metric, start, end)
            self.audit.record("tool.call", {"worker": "budgets", "tool": "forecast", "status": fc["status"]})
            fc.update({"filters": filters, "metric": metric, "period": period,
                       "period_label": budgets.period_label(period, start), "understood": understood})
            if fc["status"] != "ok":
                return {"kind": "forecast", "worker": "budgets", "forecast": fc, "message": fc["reason"]}
            return {"kind": "forecast", "worker": "budgets", "forecast": fc,
                    "message": (f"Estimated {metric} cost for {fc['period_label']}: {fc['forecast_display']} "
                                f"(range {fc['low_display']} – {fc['high_display']}, {fc['confidence']} confidence). "
                                f"Spent so far: {fc['actual_display']}."),
                    "suggestions": [self._budget_suggestion(fc, filters, period), "Show cost by service this month"]}
        return None

    def _budget_suggestion(self, fc: dict, filters: dict, period: str) -> str:
        """A ready-to-use budget sentence: forecast rounded up to the next $1,000."""
        dollars = -(-fc["forecast_nanos"] // (1000 * 1_000_000_000)) * 1000
        names = engine.account_names(self.conn)
        parts = []
        for dim, vals in filters.items():
            for v in vals:
                parts.append(names.get(v, v) if dim == "account" else v)
        scope = f" for {' and '.join(parts)}" if parts else ""
        return f"Set up a {period} budget of ${dollars:,}{scope} and alert me at 80% and 100%"

    def ask(self, question: str, previous: dict | None = None, *, user_id: str = "local", conversation_id: str | None = None,
            on_event=None, anomaly_id: str | None = None) -> dict:
        """Answer inside a saved conversation. An empty question is answered but not saved."""
        from . import session
        question = (question or "")[:2000]
        if not question.strip():
            return self._ask_deterministic(question, previous)
        conversation = session.ensure_conversation(self.conn, user_id, conversation_id, question)
        past = session.history(self.conn, user_id, conversation)
        session.add_message(self.conn, conversation, "user", question, user_id=user_id)
        response = self._answer(question, previous, user_id, conversation, past, on_event, anomaly_id)
        session.add_message(self.conn, conversation, "assistant", str(response.get("message") or ""), response.get("run_id"), user_id=user_id)
        response["conversation_id"] = conversation
        return response

    def _answer(self, question: str, previous: dict | None, user_id: str, conversation: str, past: list[dict], on_event, anomaly_id: str | None = None) -> dict:
        """Use the investigator when a model is configured. Budget creation stays on its reviewed preview flow."""
        from .. import budgets
        from . import investigator, session
        wanted = session.remember_request(question)
        if wanted:
            try:
                session.add_memory(self.conn, user_id, wanted)
                message = "Saved to your memory. You can see or delete it on the Memory page."
            except session.SessionError as exc:
                message = f"I did not save that: {exc}"
            return {"kind": "memory", "worker": "memory", "message": message, "suggestions": [], "mode": model_mode(), "result": None,
                    "interpretation": {"status": "ok", "module": "memory", "understood": [], "assumptions": [], "query": None}}
        from .. import cloud_app
        if cloud_app.enabled():
            return cloud_app.ask(self.conn,question,previous,user_id,conversation,past,on_event,anomaly_id=anomaly_id)
        if budgets.is_budget_request(question):
            return self._ask_deterministic(question, previous)
        client = investigator.make_client()
        if client is None:
            return self._ask_deterministic(question, previous)
        if session.tokens_this_month(self.conn) >= session.monthly_token_cap():
            response = self._ask_deterministic(question, previous)
            response["model_note"] = "The monthly model limit has been reached. This answer comes from fixed rules."
            return response
        notes = [m["text"] for m in session.list_memories(self.conn, user_id)]
        started = time.monotonic()
        result = investigator.investigate(self.conn, client, question, previous, history=past, notes=notes, on_event=on_event)
        run_id = session.record_run(self.conn, user_id, conversation, investigator.model_name(client), question, result,
                                    int((time.monotonic() - started) * 1000))
        if result["status"] == "ok":
            self.audit.record("question.received", {"question": redact(question[:500]), "interpretation": "investigation",
                                                    "module": "investigator"})
            response = investigator.reply(result)
            response["mode"] = model_mode()
            response["interpretation"] = {"status": "ok", "module": "investigator", "understood": [], "assumptions": [], "query": None}
            response["result"] = None
            response["run_id"] = run_id
            response["memories_used"] = len(notes)
            return response
        response = self._ask_deterministic(question, previous)
        response["model_note"] = f"{result['note']} This answer comes from fixed rules."
        response["mode"] = {"mode": "deterministic", "label": "Deterministic mode", "detail": result["note"]}
        return response

    def _ask_deterministic(self, question: str, previous: dict | None = None) -> dict:
        qhash = hashlib.sha256(question.encode()).hexdigest()[:16]
        special = self._special(question) if question.strip() else None
        if special:
            self.audit.record("question.received", {"question": redact(question[:500]), "sha256_16": qhash,
                                                    "interpretation": special["kind"], "module": special["worker"]})
            special.setdefault("suggestions", [])
            special["mode"] = model_mode()
            special["interpretation"] = {"status": "ok", "module": special["worker"], "understood": [],
                                         "assumptions": [], "query": None}
            special["result"] = None
            return special
        prev_q = None
        if previous:
            try:
                prev_q = CostQuery.from_dict(previous)
            except QueryError:
                prev_q = None
        interp: Interpretation = self.interpreter.interpret(question, self.vocabulary(),
                                                            engine.reference_date(self.conn), prev_q)
        self.audit.record("question.received", {"question": redact(question[:500]), "sha256_16": qhash,
                                                "interpretation": interp.status, "module": interp.module})
        response = {"mode": model_mode(), "interpretation": interp.to_dict(), "worker": None, "result": None}
        if interp.status != "ok":
            response["message"] = interp.message
            response["suggestions"] = interp.suggestions
            return response
        result = self.visualization.call("query_costs", q=interp.query)
        response["worker"] = self.visualization.name
        response["result"] = result
        response["message"] = result.get("summary") or result.get("reason", "")
        response["suggestions"] = self.visualization.follow_ups(result)
        return response

    def run_query(self, query: dict) -> dict:
        q = CostQuery.from_dict(query)
        self.audit.record("query.direct", {"query": q.to_dict()})
        from .. import cloud_app
        result = cloud_app.query(q.to_dict()) if cloud_app.enabled() else self.visualization.call("query_costs", q=q)
        return {"mode": model_mode(), "result": result, "worker": self.visualization.name,
                "suggestions": self.visualization.follow_ups(result)}
