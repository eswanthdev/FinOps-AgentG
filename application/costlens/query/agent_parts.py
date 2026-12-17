"""What each part of an AI agent costs: the model, the parts of Bedrock AgentCore, and the logs and traces of the agent.

Everything comes from the bill and every charge lands in exactly one part of one agent, so the parts add up. A charge that AWS gives a
name we do not know is kept under "Other AgentCore charges". A model call, gateway or memory store belongs to an agent when their names
are the same apart from generic words and generated endings; with two candidates or none, it is shown as not tied to an agent.
AWS does not charge for the harness: its loops show up in the other parts. Money is integer nano-USD.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_EVEN, Decimal

from .model import NO_CALLER

LISTED, PACK, SHOWN = 5000, 25, 2000  # charges read, charges in one result row, agents sent to the page
TOP = 5
PLACE = r"^(?:[A-Z]{2,5}\d?-)?"
LOGS = r"log-group:(aws/spans|/aws/(vendedlogs/)?bedrock-agentcore/)"
# part -> (name, what it is)
PARTS = {
    "model": ("Model", "Text that the agent sends to and gets from the AI model. Charged by Amazon Bedrock."),
    "runtime": ("Runtime", "The computer that the agent runs on."),
    "gateway": ("Gateway", "The door to tools, and the searches behind it."),
    "memory": ("Memory", "What the agent saves and looks up."),
    "browser": ("Browser", "Web pages that the agent opens."),
    "code": ("Code interpreter", "Programs that the agent runs."),
    "knowledge": ("Knowledge base", "Documents that the agent searches."),
    "policy": ("Policy", "Checks whether the agent may do something."),
    "identity": ("Identity", "Keys and tokens for other services. Free through Runtime or Gateway."),
    "observability": ("Observability", "Logs and traces of agents. Charged by CloudWatch."),
    "evaluations": ("Evaluations", "Checks of how good the answers are."),
    "other": ("Other AgentCore charges", "Charges with a name that CostLens does not know yet."),
}
# usage type without its Region -> part, sub-part, what raises it
RULES = [(re.compile(pattern, re.I), part, name, why) for pattern, part, name, why in (
    (r"^Runtime:Instance", "runtime", "Instance management fee", "Hours that a fixed instance is on. The instance itself is an EC2 charge."),
    (r"^Runtime:.*Memory", "runtime", "Memory", "Charged for as long as a session is open, also while it waits."),
    (r"^Runtime:.*vCPU", "runtime", "Processor", "Charged only while the agent works."),
    (r"^Gateway:.*Search", "gateway", "Tool search", "Each search for a fitting tool."),
    (r"^Gateway:.*Index", "gateway", "Tool indexing", "Tools kept ready for search."),
    (r"^Gateway:.*Invocation", "gateway", "Tool calls", "Each call to a tool or to the list of tools."),
    (r"^Gateway:.*(?:Vpc|Bytes)", "gateway", "Data to a private network", "Data sent to tools in a private network."),
    (r"^WebSearch", "gateway", "Web search", "Each search on the web."),
    (r"^WebAnswer", "gateway", "Web answers", "Each question answered from the web."),
    (r"^Memory:.*STM-Ingest", "memory", "Short-term: saving", "Each event that is saved. Small events are charged as 12 KB."),
    (r"^Memory:.*STM-Read", "memory", "Short-term: reading", "Each time saved events are read back."),
    (r"^Memory:.*(?:STM-Storage|Short-Term)", "memory", "Short-term: keeping", "How much is kept, and for how long."),
    (r"^Memory:.*(?:LTM-Storage|Long-Term-Memory-Storage)", "memory", "Long-term: keeping", "Number of memories kept."),
    (r"^Memory:.*Retriev", "memory", "Long-term: looking up", "Each look-up, also when nothing is found."),
    (r"^Browser.*Memory", "browser", "Memory", "Time that a web page stays open."),
    (r"^Browser.*vCPU", "browser", "Processor", "Work that the web page does."),
    (r"^CodeInterpreter.*Memory", "code", "Memory", "Time that the program stays open."),
    (r"^CodeInterpreter.*vCPU", "code", "Processor", "Work that the program does."),
    (r"^Knowledge-?Base:.*AgenticRetrieval", "knowledge", "Searches by an agent", "Each search in several steps."),
    (r"^Knowledge-?Base:.*Retrieval", "knowledge", "Searches", "Each search."),
    (r"^Knowledge-?Base:.*Storage", "knowledge", "Storage", "Size of the documents."),
    (r"^Policy:.*Authorization", "policy", "Checks", "One check for each action of the agent."),
    (r"^Policy:.*Token", "policy", "Writing policies", "Text that is turned into a policy."),
    (r"^(?:Workload)?Identity", "identity", "Keys and tokens", "Each key or token that is asked for."),
    (r"^Evaluations:.*Custom", "evaluations", "Own checks", "Each check with your own evaluator."),
    (r"^Evaluations:.*Input", "evaluations", "Built-in checks: text read", "Share of sessions that are checked, and their length."),
    (r"^Evaluations:.*Output", "evaluations", "Built-in checks: text written", "Share of sessions that are checked."),
    (r"^Evaluations:", "evaluations", "Checks", "Share of sessions that are checked."),
)]
TOKENS = {"input": ("Text sent", "New text in each call. Every loop sends the conversation again."), "cachewrite": ("Text stored for reuse", "New text that is kept in the prompt cache."),
          "cacheread": ("Text reused", "Text read again from the prompt cache, at a lower price."), "output": ("Text written", "Length of the answers and of the steps between them.")}
CARRIER = {"runtime": "runtime", "gateway": "gateway", "memory": "memory", "browser": "browser", "browser-custom": "browser", "code-interpreter": "code", "code-interpreter-custom": "code"}
GENERIC = frozenset("agent agents agentcore bedrock amazon aws core runtime harness gateway memory tool tools mcp role execution exec service policy engine browser evaluation evaluations evaluator eval evals online config default log logs".split())


def token_kind(usage: str) -> str:
    return ("cacheread" if re.search("(?i)cache-?read", usage) else "cachewrite" if re.search("(?i)cache-?write", usage) else "output" if re.search("(?i)output|response", usage) else "input")


# ------------------------------------------------------------------ facts from the bill
def sql(backend, where: str, used: str, ai: str, money: str) -> str:
    """One row for each caller or resource and charge. What does not fit in the list comes back as one sum, so that nothing is lost."""
    product, usage, resource = "coalesce(line_item_product_code, '')", "coalesce(line_item_usage_type, '')", "coalesce(line_item_resource_id, '')"
    core = f"regexp_like({product}, 'AgentCore')"
    logs = f"({product} = 'AmazonCloudWatch' AND regexp_like({resource}, '{LOGS}'))"
    token = f"({ai} AND NOT {core} AND regexp_like({usage}, '(?i)token'))"
    kind = (f"CASE WHEN regexp_like({usage}, '(?i)cache-?read') THEN 'cacheread' WHEN regexp_like({usage}, '(?i)cache-?write') THEN 'cachewrite' "
            f"WHEN regexp_like({usage}, '(?i)output|response') THEN 'output' ELSE 'input' END")
    line = ", chr(9), ".join(["part", "who", "account", "region", "usage", "unit", "CAST(n AS VARCHAR)", "CAST(q AS VARCHAR)"])
    return (f"WITH p AS (SELECT CASE WHEN {core} THEN 'core' WHEN {logs} THEN 'logs' ELSE 'model' END AS part, "
            f"CASE WHEN {core} THEN coalesce(regexp_extract({resource}, ':([a-z-]+/[^/]+)', 1), '') WHEN {logs} THEN coalesce(regexp_extract({resource}, 'log-group:(.*)$', 1), '') ELSE {backend._dimension('caller')} END AS who, "
            f"line_item_usage_account_id AS account, CASE WHEN {core} OR {logs} THEN split_part({resource}, ':', 4) ELSE '' END AS region, "
            f"CASE WHEN {core} OR {logs} THEN regexp_replace({usage}, '{PLACE}', '') ELSE {kind} END AS usage, coalesce(pricing_unit, '') AS unit, "
            f"SUM({money}) AS n, SUM(CAST(line_item_usage_amount AS DECIMAL(28,10))) AS q FROM {backend._table('cur')} WHERE {where} AND {used} AND ({core} OR {logs} OR {token}) GROUP BY 1,2,3,4,5,6), "
            "r AS (SELECT p.*, row_number() OVER (ORDER BY n DESC, part, who, account, region, usage, unit) AS place FROM p WHERE n <> 0) "
            f"SELECT 'lines' AS part, array_join(array_agg(concat({line})), chr(10)) AS lines FROM r WHERE place <= {LISTED} GROUP BY (place - 1) / {PACK} "
            f"UNION ALL SELECT 'rest', CAST(coalesce(SUM(n), 0) AS VARCHAR) FROM r WHERE place > {LISTED}")


def unpack(rows: list[dict]) -> list[dict]:
    """Charges from the packed result. Hundreds of agents have thousands of charges, more than a result may have rows."""
    out = []
    for r in rows:
        if r["part"] == "rest":
            out.append({"part": "rest", "who": "", "account": "", "region": "", "usage": "", "unit": "", "n": int(r["lines"]), "q": "0"})
            continue
        for text in r["lines"].split("\n"):
            values = dict(zip(("part", "who", "account", "region", "usage", "unit", "n", "q"), text.split("\t"), strict=True))
            out.append({**values, "n": int(values["n"])})
    return out


def local(rows) -> list[dict]:
    """The same rows from line items: service, usage_type, resource_id, account_id, usage_amount and n. ai says whether it is an AI charge."""
    found: dict = {}
    for r in rows:
        core, resource, usage = "AgentCore" in r["service"], r["resource_id"] or "", r["usage_type"] or ""
        logs = not core and r["service"] == "AmazonCloudWatch" and re.search(LOGS, resource)
        if not core and not logs and not (r["ai"] and re.search("(?i)token", usage)) or not r["n"]:
            continue
        if core or logs:
            name = re.search(r":([a-z-]+/[^/]+)" if core else r"log-group:(.*)$", resource)
            key = ("core" if core else "logs", name[1] if name else "", r["account_id"], (resource.split(":") + [""] * 4)[3], re.sub(PLACE, "", usage), "")
        else:
            key = ("model", NO_CALLER, r["account_id"], "", token_kind(usage), "")
        was = found.setdefault(key, [0, Decimal(0)])
        was[0], was[1] = was[0] + r["n"], was[1] + Decimal(str(r["usage_amount"] or 0))
    return [dict(zip(("part", "who", "account", "region", "usage", "unit"), k), n=n, q=str(q)) for k, (n, q) in found.items()]


# ------------------------------------------------------------------ which agent a charge belongs to
def resource_name(raw: str) -> str:
    """Without the ending that AgentCore puts after every name: support_bot-Ab12Cd34Ef."""
    return re.sub(r"-[A-Za-z0-9]{10}$", "", raw)


def role_name(raw: str) -> str:
    """Without the random ending that CloudFormation gives a role: costlens-WebRole-bRQzyllo0tpI."""
    return re.sub(r"-(?=[A-Za-z]*\d)[A-Za-z0-9]{12}$", "", raw)


def words(name: str) -> frozenset:
    parts = re.findall(r"[a-z]+|\d+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower())
    return frozenset(p for p in parts if p not in GENERIC)


def place(row: dict) -> tuple[str, str, str]:
    """(part, sub-part, what raises it) of one charge."""
    if row["part"] == "model":
        return ("model", *TOKENS[row["usage"]])
    if row["part"] == "logs":
        traces = row["who"] == "aws/spans" or re.search("(?i)application-signals|xray", row["usage"])
        if re.search("(?i)TimedStorage", row["usage"]):
            return "observability", "Keeping logs and traces", "How long they are kept."
        return "observability", "Traces" if traces else "Logs", "How much each step records." if traces else "How much the agent writes to its log."
    if re.search("DataTransfer", row["usage"]):
        return CARRIER.get(row["who"].split("/")[0], "other"), "Data transfer", "Data moved in and out."
    return next(((part, name, why) for pattern, part, name, why in RULES if pattern.search(row["usage"])), ("other", row["usage"] or "Unnamed charge", ""))


def owners(rows: list[dict]) -> list[tuple | None]:
    """For each row the agent it belongs to, (name, account, region), or None."""
    runtimes = {r["who"].split("/", 1)[1]: (resource_name(r["who"].split("/", 1)[1]), r["account"], r["region"]) for r in rows if r["part"] == "core" and r["who"].startswith("runtime/")}
    by_words: dict = {}
    for agent in set(runtimes.values()):
        if words(agent[0]):
            by_words.setdefault((agent[1], words(agent[0])), set()).add(agent)
    out = []
    for r in rows:
        name = r["who"].split("/", 1)[-1]
        if r["part"] == "core" and r["who"].startswith("runtime/"):
            out.append(runtimes[name])
            continue
        if r["part"] == "logs":
            log = re.search(r"/runtimes/(.+-[A-Za-z0-9]{10})-[^/]+$", r["who"])
            out.append(runtimes.get(log[1]) if log else None)
            continue
        known = words(role_name(name) if r["part"] == "model" else resource_name(name))
        fits = by_words.get((r["account"], known), set()) if known else set()
        fits = {a for a in fits if not r["region"] or a[2] == r["region"]}
        out.append(next(iter(fits)) if len(fits) == 1 else None)
    return out


# ------------------------------------------------------------------ the figures
def amount(q: Decimal, unit: str, part: str, usage: str) -> str | None:
    """How much was used, in words. None when the unit is not known."""
    size = re.match(r"(?i)^(?:1 ?)?([km]) (?:\w+ )?tokens?$", unit.strip())
    if size:
        q, unit = q * (1000 if size[1].lower() == "k" else 1_000_000), "tokens"
    if not unit:
        unit = "GB-Hours" if re.search("(?i)memory$|memory-v2", usage) and part in ("runtime", "browser", "code") else "vCPU-Hours" if "vCPU" in usage else ""
    label = {"gb-hours": "GB-hours", "vcpu-hours": "processor hours", "invocations": "calls", "tokens": "tokens", "gb": "GB", "gigabytes": "GB", "hours": "hours", "queries": "searches", "memory-retrieved": "look-ups", "evaluations": "checks"}.get(unit.lower())
    if not label or q <= 0:
        return None
    shown = q.quantize(Decimal(1) if q >= 10 or q == q.to_integral_value() else Decimal("0.1"), rounding=ROUND_HALF_EVEN)
    return f"{shown:,} {label}" if shown > 0 else f"under 0.1 {label}"


def report(rows: list[dict], accounts: dict, money, percent, level) -> dict | None:
    """Parts of the whole, and the same for each agent. The helpers write amounts the way the AI costs page does."""
    rest = sum(r["n"] for r in rows if r["part"] == "rest")
    rows = [r for r in rows if r["part"] != "rest" and r["n"]]
    total = sum(r["n"] for r in rows) + rest
    if not rows or total <= 0:
        return None
    people: dict = {}
    for r, agent in zip(rows, owners(rows)):
        key = ("agent", *agent) if agent else ("app", r["who"], r["account"], "") if r["part"] == "model" else ("shared", "", "", "")
        people.setdefault(key, []).append(r)

    def split(of: list[dict], whole: int) -> list[dict]:
        made: dict = {}
        for r in of:
            part, name, why = place(r)
            s = made.setdefault(part, {}).setdefault(name, {"n": 0, "q": {}, "why": why, "usage": r["usage"]})
            s["n"] += r["n"]
            unit = r["unit"].lower()
            s["q"][unit] = s["q"].get(unit, Decimal(0)) + Decimal(r["q"])
        out = []
        for part, subs in made.items():
            n = sum(s["n"] for s in subs.values())
            out.append({"id": part, "name": PARTS[part][0], "about": PARTS[part][1], "n": n, "cost": money(n), "share": percent(n, whole) or "0%", "level": level(n, whole),
                        "subs": [{"name": k, "cost": money(s["n"]), "share": percent(s["n"], n) or "0%", "level": level(s["n"], n), "why": s["why"],
                                  "used": amount(next(iter(s["q"].values())), next(iter(s["q"])), part, s["usage"]) if len(s["q"]) == 1 else None} for k, s in sorted(subs.items(), key=lambda p: -p[1]["n"])]})
        return sorted(out, key=lambda p: -p["n"])

    def finding(parts: list[dict], n: int) -> str | None:
        top = parts[0]
        if n < 10_000_000 or top["n"] * 10 < n * 7:
            return None
        sub = top["subs"][0]
        if top["id"] == "runtime" and sub["name"] == "Memory":
            return "Most of this is runtime memory. AWS charges it for as long as a session is open, also while the agent waits for the next question."
        if top["id"] == "model":
            return "Most of this is model text. Each extra loop, a longer prompt or a longer answer raises it."
        return f"Most of this is {top['name']}."

    agents = []
    for (kind, name, account, region), of in people.items():
        n = sum(r["n"] for r in of)
        parts = split(of, n)
        title = {"agent": name, "app": role_name(name), "shared": "Not tied to one agent"}[kind]
        where = " · ".join(x for x in (accounts.get(account, account), region) if x)
        agents.append({"kind": kind, "name": title, "id": name, "where": where, "n": n, "cost": money(n), "share": percent(n, total) or "0%", "parts": parts, "finding": finding(parts, n),
                       "note": {"agent": None, "app": "AWS recorded no caller for these calls." if name == NO_CALLER else "Runs outside AgentCore, or under a name that fits no agent. Only its model cost is known.",
                                "shared": "Used by more than one agent, or with a name that fits no agent."}[kind]})
    agents.sort(key=lambda a: (a["kind"] == "shared", -a["n"], a["name"]))  # what belongs to nobody is never among the dearest agents
    whole = split(rows, total)
    logs = next((p["n"] for p in whole if p["id"] == "observability"), 0)
    texts: dict = {}  # each explanation is sent once, not again for every agent
    for a in agents:
        for p in a["parts"]:
            texts.setdefault(p["id"], {}).update({s["name"]: s.pop("why") for s in p["subs"]})
        a["parts"] = [{k: v for k, v in p.items() if k not in ("n", "about", "level")} for p in a["parts"]]
    own = [a for a in agents if a["kind"] != "shared"]
    dear, others = own[:TOP], own[TOP:]
    for a in agents:  # bars compare agents with the dearest one; against the total, hundreds of agents would all look empty
        a["level"] = level(a["n"], max(x["n"] for x in agents))
    top = whole[0]
    return {"lead": f"AI agents and apps cost {money(total)}. {top['share']} of it was {top['name']}" + (f", mostly {top['subs'][0]['name'].lower()}." if len(top["subs"]) > 1 else "."),
            "total": money(total), "parts": [{k: v for k, v in p.items() if k != "n"} for p in whole], "unused": [PARTS[p][0] for p in PARTS if p != "other" and p not in {w["id"] for w in whole}],
            "agents": [{k: v for k, v in a.items() if k != "n"} for a in agents[:SHOWN]], "more": max(0, len(agents) - SHOWN), "more_cost": money(sum(a["n"] for a in agents[SHOWN:])) if len(agents) > SHOWN else None,
            "texts": texts, "top": len(dear), "others": None if not others else {"count": len(others), "cost": money(sum(a["n"] for a in others)), "share": percent(sum(a["n"] for a in others), total) or "0%"},
            "rest": money(rest) if rest else None, "logs": money(logs) if logs else None}
