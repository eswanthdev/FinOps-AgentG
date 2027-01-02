"""AI spend by workload: the register's confirmed workloads with what their sources cost, and what was found that is in no workload yet.

The sources are what each bill can name: a workspace or project of a provider bought directly, and a caller, agent or resource on
a cloud's AI bill. A cost is one amount for each currency; currencies are never added. Spend in no workload is said, never spread."""
from __future__ import annotations

from datetime import date, timedelta
import re

from ..ingest import ai_providers as source
from ..workflow import ai_workloads as register
from . import aicost
from .money_text import money

DAYS = 30
CLOUD_NAMES = {"aws": "AWS", "azure": "Azure", "gcp": "Google Cloud"}
_KINDS = {"tokens": "model calls", "bedrock": "model calls", "memory": "agent runtime", "tools": "agent tools", "other": "AI service"}


def provider_sources(conn, today: date, days: int = DAYS) -> list[dict]:
    end = today + timedelta(days=1)
    out = []
    for r in conn.execute("SELECT provider, project, SUM(nanos) AS n FROM ai_provider_costs WHERE day >= ? AND day < ? GROUP BY 1, 2 HAVING SUM(nanos) > 0",
                          ((end - timedelta(days=days)).isoformat(), end.isoformat())):
        name = source.PROVIDERS[r["provider"]]
        plain = r["project"] == "default"
        out.append({"source": f"{r['provider']}|{r['project']}", "label": f"{name}, everything without a workspace or project" if plain else r["project"],
                    "where": name if plain else f"{name} {'workspace' if r['provider'] == 'anthropic' else 'project'}", "currency": "USD", "nanos": r["n"]})
    return out


def cloud_sources(facts: dict, accounts: dict | None = None) -> list[dict]:
    """Who each line of a cloud's AI bill was charged to (`aicost` facts): a caller, an agent or a resource in an account."""
    cloud, accounts = facts.get("cloud") or "aws", accounts or {}
    found: dict = {}
    for w in facts.get("who") or []:
        if not w["name"] or w["n"] <= 0:
            continue
        cell = found.setdefault((w["name"], w["account"]), {"n": 0, "kinds": {}})
        cell["n"] += w["n"]
        cell["kinds"][w["kind"]] = cell["kinds"].get(w["kind"], 0) + w["n"]
    out = []
    for (name, account), cell in found.items():
        kind = max(cell["kinds"], key=cell["kinds"].get)
        shown = name if cloud != "aws" else aicost.agent_name(name) if kind in ("memory", "tools") else aicost.caller_name(name)
        out.append({"source": f"{cloud}|{account}|{name}", "label": shown, "where": f"{CLOUD_NAMES[cloud]}, {accounts.get(account, account) or 'account not stated'}, {_KINDS.get(kind, 'AI service')}",
                    "currency": facts.get("currency") or "USD", "nanos": cell["n"]})
    return out


def suggested(label: str) -> str:
    """A name read from the source, for the administrator to correct: role/support-bot-prod -> Support bot prod."""
    words = re.sub(r"^(role|user|assumed-role|wrkspc|proj)[/_:-]", "", label.split(",")[0].strip(), flags=re.I)
    words = re.sub(r"[-_./:]+", " ", words).strip()
    return (words[:1].upper() + words[1:])[:80] or "Workload"


def _written(by_currency: dict) -> list[dict]:
    from .. import clouds
    out = []
    for currency, nanos in sorted(by_currency.items(), key=lambda p: (p[0] != "USD", p[0])):
        with clouds.bill(currency):
            out.append({"currency": currency, "nanos": nanos, "cost": money(nanos)})
    return out


def report(conn, found: list[dict]) -> dict:
    by_source = {f["source"]: f for f in found}
    placed, workloads = set(), []
    for w in register.listing(conn) if conn is not None else []:  # the sample is shown without the operator's register
        cost: dict = {}
        sources = []
        for s in w["sources"]:
            f = by_source.get(s)
            placed.add(s)
            if f:
                cost[f["currency"]] = cost.get(f["currency"], 0) + f["nanos"]
            sources.append({"source": s, "label": f["label"] if f else s.split("|")[-1], "where": f["where"] if f else "No spend in the last 30 days",
                            "cost": _written({f["currency"]: f["nanos"]})[0]["cost"] if f else None})
        workloads.append({**{k: w[k] for k in ("id", "name", "owner", "purpose", "serves", "confirmed_by", "updated_at")}, "serves_label": register.SERVES[w["serves"]],
                          "sources": sources, "cost": _written(cost), "nanos": sum(cost.values())})
    loose = [f for f in found if f["source"] not in placed]
    total = lambda rows: _written({c: sum(f["nanos"] for f in rows if f["currency"] == c) for c in {f["currency"] for f in rows}})  # noqa: E731
    return {"days": DAYS, "workloads": sorted(workloads, key=lambda w: (-w["nanos"], w["name"].lower())),
            "found": [{"source": f["source"], "label": f["label"], "where": f["where"], "suggested": suggested(f["label"]), "cost": _written({f["currency"]: f["nanos"]})[0]["cost"], "nanos": f["nanos"]}
                      for f in sorted(loose, key=lambda f: (-f["nanos"], f["source"]))],
            "in_workloads": total([f for f in found if f["source"] in placed]), "not_in_workloads": total(loose)}
