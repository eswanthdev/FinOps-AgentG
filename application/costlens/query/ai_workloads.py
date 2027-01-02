"""AI spend by workload: the register's confirmed workloads with what their sources cost, and what was found that is in no workload yet.

The sources are what each bill can name: a workspace or project of a provider bought directly, and a caller, agent or resource on
a cloud's AI bill. A cost is one amount for each currency; currencies are never added. Spend in no workload is said, never spread."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
import re

from ..ingest import ai_providers as source
from ..workflow import ai_workloads as register
from . import aicost
from .ai_providers import identity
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


def month_sources(conn, read: list[tuple], today: date, names: dict | None = None) -> tuple[list[dict], list[str]]:
    """This month's sources (UTC), from the providers' reports and each cloud's AI bill read as `ai_bills.read_clouds` gives it.
    Returns (sources, the clouds that could not be read)."""
    from ..ai_bills import since
    first = today.replace(day=1).isoformat()
    found, down = provider_sources(conn, today, today.day), []
    for cloud, facts in read:
        if facts is None:
            down.append(CLOUD_NAMES[cloud])
        else:
            found += cloud_sources(since(facts, first), (names or {}).get(cloud))
    return found, down


def cloud_apps(facts: dict) -> list[dict]:
    """The other cloud cost around AI, by the bill's application tag (`aicost` facts): what a workload runs on besides its tokens."""
    cloud, by = facts.get("cloud") or "aws", {}
    for a in facts.get("apps") or []:
        if a["app"] and a["n"] > 0:
            by[a["app"]] = by.get(a["app"], 0) + a["n"]
    return [{"app": f"{cloud}|{name}", "label": name, "where": f"{CLOUD_NAMES[cloud]} application", "currency": facts.get("currency") or "USD", "nanos": n} for name, n in by.items()]


def _per(nanos: int, count: int) -> int:
    return int((Decimal(nanos) / count).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def report(conn, found: list[dict], apps: list[dict] | None = None, today: date | None = None) -> dict:
    """apps: the cloud applications found around AI. today: the last day of the 30 days the tickets are counted for."""
    by_source, by_app = {f["source"]: f for f in found}, {a["app"]: a for a in apps or []}
    first = (today - timedelta(days=DAYS - 1)).isoformat() if today else ""
    placed, around_placed, workloads = set(), set(), []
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
        # total cost: the AI spend, the cloud applications around it as the bill has them, and what its people cost, as typed
        around: dict = {}
        linked = []
        for a in w["apps"]:
            f = by_app.get(a)
            around_placed.add(a)
            if f:
                around[f["currency"]] = around.get(f["currency"], 0) + f["nanos"]
            linked.append({"app": a, "label": f["label"] if f else a.split("|", 1)[1], "where": f["where"] if f else "No cost in the last 30 days",
                           "cost": _written({f["currency"]: f["nanos"]})[0]["cost"] if f else None})
        people = {w["people_currency"]: w["people_nanos"]} if w["people_nanos"] else {}
        total = dict(cost)
        for part in (around, people):
            for c, n in part.items():
                total[c] = total.get(c, 0) + n
        has_more = bool(around or people)
        # tickets: a count for each day wins over a typed number; either is for the same 30 days as the cost
        in_days = {d: n for d, n in w["ticket_days"].items() if today and first <= d <= today.isoformat()}
        tickets = sum(in_days.values()) if in_days else w["tickets"] if not w["ticket_days"] else None
        basis = (f"{len(in_days)} of the last {DAYS} days in the ticket file" if in_days else f"typed on {w['tickets_at']} for the last {DAYS} days" if tickets else
                 "The ticket file has no day in the last 30 days" if w["ticket_days"] else None)
        each = lambda amounts: [{"currency": c["currency"], "nanos": _per(c["nanos"], tickets), "cost": _written({c["currency"]: _per(c["nanos"], tickets)})[0]["cost"]} for c in _written(amounts)] if tickets else []  # noqa: E731
        share = f"{round(Decimal(sum(cost.values())) * 100 / sum(total.values()))}%" if has_more and len(total) == 1 and sum(total.values()) > 0 else None
        workloads.append({**{k: w[k] for k in ("id", "name", "owner", "purpose", "serves", "confirmed_by", "updated_at")}, "serves_label": register.SERVES[w["serves"]],
                          "sources": sources, "cost": _written(cost), "nanos": sum(cost.values()),
                          "apps": linked, "around": _written(around), "people": _written(people), "people_amount": format(Decimal(w["people_nanos"]) / 10**9, "f") if w["people_nanos"] else "",
                          "people_currency": w["people_currency"], "total": _written(total) if has_more else [], "ai_share": share,
                          "tickets": tickets, "tickets_typed": w["tickets"], "tickets_basis": basis, "ticket_days": len(w["ticket_days"]),
                          "per_ticket": each(cost), "per_ticket_total": each(total) if has_more else []})
    loose = [f for f in found if f["source"] not in placed]
    total = lambda rows: _written({c: sum(f["nanos"] for f in rows if f["currency"] == c) for c in {f["currency"] for f in rows}})  # noqa: E731
    return {"days": DAYS, "workloads": sorted(workloads, key=lambda w: (-w["nanos"], w["name"].lower())),
            "found": [{"source": f["source"], "label": f["label"], "where": f["where"], "suggested": suggested(f["label"]), "cost": _written({f["currency"]: f["nanos"]})[0]["cost"], "nanos": f["nanos"]}
                      for f in sorted(loose, key=lambda f: (-f["nanos"], f["source"]))],
            "apps": [{"app": a["app"], "label": a["label"], "where": a["where"], "cost": _written({a["currency"]: a["nanos"]})[0]["cost"], "taken": a["app"] in around_placed}
                     for a in sorted(apps or [], key=lambda a: (-a["nanos"], a["app"]))],
            "currencies": list(register.CURRENCIES), "in_workloads": total([f for f in found if f["source"] in placed]), "not_in_workloads": total(loose)}


def teams(conn, workloads: list[dict], today: date) -> dict:
    """AI spend by team and by cost centre, from one map of people to teams: each person's seats at the seat price, what the tools
    report they spent beyond the seat, and the workloads a team owns. A workload's owner is a person in the map, or a team's name.
    Seats are a month at the seat price; the rest is the last 30 days. A person or owner the map does not know is in no team."""
    known = register.people_map(conn)
    price = {r["provider"]: r["seat_price_nanos"] or 0 for r in conn.execute("SELECT provider, seat_price_nanos FROM ai_tool_summary")}
    people: dict = {}
    for r in conn.execute("SELECT provider, user FROM ai_tool_seats"):
        p = people.setdefault(identity(r["user"]), {"seats": 0, "usage": 0, "tools": set()})
        p["seats"] += price.get(r["provider"], 0)
        p["tools"].add(source.PROVIDERS[r["provider"]])
    end = today + timedelta(days=1)
    for r in conn.execute("SELECT user, SUM(nanos) AS n FROM ai_user_spend WHERE day >= ? AND day < ? GROUP BY lower(user)", ((end - timedelta(days=DAYS)).isoformat(), end.isoformat())):
        people.setdefault(identity(r["user"]), {"seats": 0, "usage": 0, "tools": set()})["usage"] += r["n"]
    team_names = {v["team"].lower(): v["team"] for v in known.values()}

    def grouped(key):
        groups: dict = {}
        cell = lambda name: groups.setdefault(name, {"people": 0, "seats": 0, "usage": 0, "workloads": [], "cost": {}})  # noqa: E731
        for person, p in people.items():
            g = cell((known.get(person) or {}).get(key) or "")
            g["people"] += 1
            g["seats"] += p["seats"]
            g["usage"] += p["usage"]
            g["cost"]["USD"] = g["cost"].get("USD", 0) + p["seats"] + p["usage"]
        for w in workloads:
            owner = (w["owner"] or "").strip().lower()
            if owner in known:
                name = known[owner][key]
            elif owner in team_names:  # owned by a team: its cost centre only where all of its people share one
                values = {v[key] for v in known.values() if v["team"].lower() == owner}
                name = values.pop() if len(values) == 1 else ""
            else:
                name = ""
            g = cell(name)
            g["workloads"].append(w["name"])
            for c in w["cost"]:
                g["cost"][c["currency"]] = g["cost"].get(c["currency"], 0) + c["nanos"]
        return [{"name": name or None, "people": g["people"], "seats": money(g["seats"]) if g["seats"] else None, "usage": money(g["usage"]) if g["usage"] else None,
                 "workloads": sorted(g["workloads"]), "total": _written({c: n for c, n in g["cost"].items() if n})}
                for name, g in sorted(groups.items(), key=lambda p: (p[0] == "", -sum(p[1]["cost"].values()), p[0].lower()))]
    return {"mapped": len(known), "people": len(people), "unmapped": sorted(p for p in people if p not in known)[:200], "teams": grouped("team"), "cost_centres": grouped("cost_centre"),
            "map": [{"person": p, **v} for p, v in sorted(known.items())][:5000]}
