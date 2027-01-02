"""AI costs: what AI really costs, what was paid while nothing used it, whether prompt caching pays, and who owns it.

Everything comes from the bill. Money is integer nano-USD and is only rounded for display. A day counts as idle when an agent runtime
was charged and the account was billed for no model call that day; the newest billed day is never called idle, because AWS is still
adding to it. The price of uncached text comes from the same bill, never from a fixed discount. Missing evidence is said, not guessed.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from . import agent_parts
from .athena import _literal, display
from .kpis import AI, owner_tag, team_key
from .model import NO_CALLER, CostQuery, dimension_label, tag_name
from .money_text import money
from .whatif import USED, service_name

PERIODS = (7, 30, 60, 90)  # 7 days is what AWS's own AI cost dashboard opens with
MODELS_SOLD_BY_OTHERS = r"^MP:.*TokenCount"  # models bought through AWS Marketplace have their own product codes
APPS = ("app", "application", "service", "project", "component")
AGENTS, MAX_WHO, MAX_USAGE, MAX_APPS = 50, 100, 150, 300
NO_OWNER = "No owner"
# kind -> (name, what it is)
KINDS = {
    "tokens": ("Model tokens", "Text sent to and written by AI models."),
    "memory": ("Keeping agents running: memory", "Agent runtimes hold memory for as long as a session is open, also while they wait."),
    "cpu": ("Keeping agents running: processor", "Processor time of agent runtimes."),
    "tools": ("Agent tools and gateways", "Tool calls, gateways, agent memory and data transfer of Bedrock AgentCore."),
    "bedrock": ("Other Bedrock charges", "Reserved throughput, guardrails, knowledge bases and similar."),
    "other": ("Other AI services", "SageMaker, Amazon Q and Kiro."),
}
RUNNING = ("memory", "cpu")
# Azure (query/azure_aicost.py): the kinds its export can tell apart.
AZURE_KINDS = {
    "tokens": ("Model tokens", "Text sent to and written by models in Azure OpenAI and Microsoft Foundry, also models of other companies sold through Azure."),
    "reserved": ("Reserved model capacity", "Provisioned throughput units. They are charged for every hour they exist, used or not."),
    "hosting": ("Fine-tuned models kept deployed", "A fine-tuned model is charged for every hour it stays deployed, also when nobody calls it."),
    "models": ("Other model charges", "Images, audio, fine-tuning, batch work and built-in tools of Azure OpenAI and Foundry Models."),
    "agents": ("Agents and bots", "Foundry Agent Service, Azure Bot Service, Health Bot and Copilot Studio."),
    "search": ("AI search", "Search units and index storage of Azure AI Search."),
    "vision": ("Vision", "Azure Vision, Face, Custom Vision and Video Indexer."),
    "speech": ("Speech", "Speech to text, text to speech and speech translation."),
    "language": ("Language and translation", "Azure Language, Translator, Immersive Reader and the older Language Understanding and QnA Maker."),
    "documents": ("Documents", "Document Intelligence (Form Recognizer) and Content Understanding."),
    "safety": ("Content safety", "Content Safety and the older Content Moderator."),
    "ml": ("Machine learning", "Azure Machine Learning, with the virtual machines of its workspaces."),
    "other": ("Other AI services", "Any other Azure AI service, such as Anomaly Detector, Personalizer and Metrics Advisor."),
}
MAX_KINDS = 8  # as many kinds as the picture of the bill has colours
AZURE_FIXED = ("reserved", "hosting")  # charged by the hour, used or not


# Google Cloud (query/gcp_aicost.py): the kinds its export can tell apart.
GCP_KINDS = {
    "tokens": ("Model tokens", "Text, images and audio sent to and written by Gemini and other models on Vertex AI."),
    "reserved": ("Reserved model capacity", "Provisioned throughput. It is charged for as long as it is ordered, used or not."),
    "serving": ("Models kept deployed", "Endpoints and prediction nodes of your own models on Vertex AI. They are charged for every hour they run."),
    "training": ("Training and notebooks", "Training, tuning, pipelines, AutoML, Workbench and Colab Enterprise."),
    "agents": ("Agents", "Agent Platform (Agent Engine), Dialogflow and Contact Center AI."),
    "search": ("AI search", "Vertex AI Search, Agent Builder and Discovery Engine."),
    "vision": ("Vision", "Cloud Vision, Video Intelligence and image or video models."),
    "speech": ("Speech", "Speech-to-Text and Text-to-Speech."),
    "language": ("Language and translation", "Cloud Translation and Natural Language."),
    "documents": ("Documents", "Document AI."),
    "other": ("Other AI services", "Any other Google Cloud AI charge."),
}


def check_days(value) -> int:
    if isinstance(value, bool) or value not in PERIODS:
        raise ValueError("Choose 7, 30, 60 or 90 days.")
    return value


def app_key(tags, virtual) -> str | None:
    made = next((name for name in APPS if name in virtual), None)
    return "vtag:" + made if made else next(("tag:" + k for name in APPS for k in tags if tag_name(k) == name), None)


def _query(days: int, today: date) -> CostQuery:
    return CostQuery.from_dict({"start": (today - timedelta(days=days)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": None, "credits": "exclude"})


# ------------------------------------------------------------------ facts from the bill
def athena_facts(backend, days: int, today: date) -> dict:
    where, params = backend._where(_query(check_days(days), today))
    used = f"line_item_line_item_type IN ({','.join(map(_literal, USED))})"
    product, usage = "coalesce(line_item_product_code, '')", "coalesce(line_item_usage_type, '')"
    ai = f"(regexp_like({product}, {_literal(AI)}) OR regexp_like({usage}, {_literal(MODELS_SOLD_BY_OTHERS)}))"
    core = f"regexp_like({product}, 'AgentCore')"
    kind = (f"CASE WHEN {core} AND regexp_like({usage}, '(?i)runtime.*memory') THEN 'memory' WHEN {core} AND regexp_like({usage}, '(?i)runtime.*cpu') THEN 'cpu' WHEN {core} THEN 'tools' "
            f"WHEN regexp_like({usage}, '(?i)token') THEN 'tokens' WHEN regexp_like({product}, 'Bedrock') THEN 'bedrock' ELSE 'other' END")
    made, tag = owner_tag(backend.virtual), team_key(backend.scope.tag_keys)
    owner_key = "vtag:" + made if made else "tag:" + tag if tag else None
    owner = "''" if not owner_key else f"coalesce({backend._dimension(owner_key)}, '')"
    if made:
        owner = f"CASE WHEN {owner} = {_literal(backend.virtual[made]['default'])} THEN '' ELSE {owner} END"
    resource = "coalesce(line_item_resource_id, '')"
    who = (f"CASE WHEN {core} THEN coalesce(nullif(regexp_extract({resource}, ':[a-z-]+/([^/]+)', 1), ''), 'Bedrock AgentCore') "
           f"WHEN {kind} = 'tokens' OR regexp_like({product}, 'Bedrock') THEN {backend._dimension('caller')} ELSE {product} END")
    money = backend._nanos(f"coalesce({backend._workflow_amortized()}, 0)")
    run = "kind IN ('memory','cpu')"
    empty = lambda n: ", ".join(["''"] * n)
    sql = (f"WITH a AS (SELECT {backend._day()} AS day, line_item_usage_account_id AS account, {kind} AS kind, {usage} AS usage, coalesce(pricing_unit, '') AS unit, "
           f"CASE WHEN {usage} LIKE 'MP:%' THEN {backend._dimension('model')} ELSE '' END AS model, {who} AS who, {owner} AS owner, SUM({money}) AS n, "
           f"SUM(CAST(line_item_usage_amount AS DECIMAL(28,10))) AS q, count_if(coalesce(line_item_currency_code, 'USD') <> 'USD') AS foreign_rows "
           f"FROM {backend._table('cur')} WHERE {where} AND {used} AND {ai} GROUP BY 1,2,3,4,5,6,7,8), "
           "m AS (SELECT DISTINCT day, account FROM a WHERE kind = 'tokens'), "
           f"r AS (SELECT a.*, ({run} AND m.day IS NULL AND a.day < (SELECT max(day) FROM a)) AS idle FROM a LEFT JOIN m ON a.day = m.day AND a.account = m.account), "
           "d AS (SELECT day, kind, idle, SUM(n) AS n FROM r GROUP BY 1,2,3), "
           f"w AS (SELECT who, account, CASE WHEN kind = 'cpu' THEN 'memory' ELSE kind END AS kind, owner, day, SUM(n) AS n FROM a GROUP BY 1,2,3,4,5), "
           "u AS (SELECT usage, unit, model, day, SUM(n) AS n, SUM(q) AS q FROM a WHERE kind = 'tokens' GROUP BY 1,2,3,4) "
           f"SELECT 'check' AS part, {empty(4)}, CAST(coalesce(SUM(foreign_rows), 0) AS VARCHAR) AS n, '' AS m, '' AS c, '' AS i, '' AS series FROM a "
           f"UNION ALL SELECT 'day', day, {empty(3)}, '', '', '', '', array_join(array_agg(concat(kind, '|', CASE WHEN idle THEN '1' ELSE '0' END, '|', CAST(n AS VARCHAR))), ',') FROM d GROUP BY day "
           f"UNION ALL SELECT * FROM (SELECT 'agent', who, account, max(day), '', CAST(SUM(n) AS VARCHAR), CAST(SUM(CASE WHEN idle THEN n ELSE 0 END) AS VARCHAR), CAST(count(DISTINCT day) AS VARCHAR), "
           f"CAST(count(DISTINCT CASE WHEN idle THEN day END) AS VARCHAR), '' FROM r WHERE {run} GROUP BY who, account ORDER BY SUM(n) DESC LIMIT {AGENTS}) "
           f"UNION ALL SELECT * FROM (SELECT 'who', who, account, kind, owner, CAST(SUM(n) AS VARCHAR), '', '', '', array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR))), ',') FROM w "
           f"GROUP BY who, account, kind, owner ORDER BY SUM(n) DESC LIMIT {MAX_WHO}) "
           f"UNION ALL SELECT * FROM (SELECT 'usage', usage, unit, model, '', CAST(SUM(n) AS VARCHAR), CAST(SUM(q) AS VARCHAR), '', '', "
           f"array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR), '|', CAST(q AS VARCHAR))), ',') FROM u GROUP BY usage, unit, model "
           f"ORDER BY regexp_like(usage, '(?i)cache') DESC, SUM(n) DESC LIMIT {MAX_USAGE})")
    sql = sql.replace(f"SELECT 'check' AS part, {empty(4)},", "SELECT 'check' AS part, '' AS k1, '' AS k2, '' AS k3, '' AS k4,", 1)
    key = app_key(backend.scope.tag_keys, backend.virtual)
    app = f"coalesce({backend._dimension(key)}, '')" if key else "''"
    near = (f"WITH b AS (SELECT {app} AS app, {product} AS service, {money} AS n FROM {backend._table('cur')} WHERE {where} AND {used} AND NOT {ai}) "
            f"SELECT app, service, CAST(SUM(n) AS VARCHAR) AS n FROM b WHERE app <> '' GROUP BY 1,2 HAVING SUM(n) > 0 ORDER BY SUM(b.n) DESC LIMIT {MAX_APPS}")
    with ThreadPoolExecutor(2) as side:  # all read the same bill; together they take as long as the slowest one
        other = side.submit(backend._execute, "cur", near, params) if key else None
        inside = side.submit(backend._execute, "cur", agent_parts.sql(backend, where, used, ai, money), params)
        rows, evidence = backend._execute("cur", sql, params)
        found, more = other.result() if other else ([], None)
        pieces, last = inside.result()
    part = lambda name: [r for r in rows if r["part"] == name]
    if any(int(r["n"]) for r in part("check")):
        raise ValueError("AI costs need a bill in US dollars.")
    facts = {
        "days": [{"day": r["k1"], "kind": k, "idle": idle == "1", "n": int(n)} for r in part("day") for k, idle, n in (p.split("|") for p in r["series"].split(","))],
        "agents": [{"name": r["k1"], "account": r["k2"], "last": r["k3"], "n": int(r["n"]), "idle": int(r["m"]), "days": int(r["c"]), "idle_days": int(r["i"])} for r in part("agent")],
        "who": [{"name": r["k1"], "account": r["k2"], "kind": r["k3"], "owner": r["k4"] or "", "n": int(r["n"]),
                 "series": [[d, int(n)] for d, n in (p.split("|") for p in r["series"].split(","))]} for r in part("who")],
        "usage": [{"usage": r["k1"], "unit": r["k2"] or "", "model": r["k3"] or "", "n": int(r["n"]), "q": r["m"],
                   "series": [[d, int(n), q] for d, n, q in (p.split("|") for p in r["series"].split(","))]} for r in part("usage")],
        "apps": [{"app": r["app"], "service": r["service"], "n": int(r["n"])} for r in found], "owner_key": owner_key, "app_key": key,
        "parts": agent_parts.unpack(pieces), "evidence": [evidence, *([more] if more else []), last]}
    return facts


def local_facts(conn, days: int, today: date) -> dict:
    """The same from the local database, which does not keep who called a model."""
    from . import engine, virtual_tags
    q = _query(check_days(days), today)
    where, params = engine._where(q, q.start, q.end)
    known, tags = virtual_tags.CURRENT.get(), engine.dimension_values(conn)["tags"]
    made, tag = owner_tag(known), team_key(tags)
    owner_key = "vtag:" + made if made else "tag:" + tag if tag else None
    column = lambda key: "''" if not key else f"coalesce({engine._dim_expr(key)[0] if key.startswith('vtag:') else virtual_tags.local_column(key)}, '')"
    key, marks = app_key(tags, known), ",".join("?" * len(USED))
    rows, apps, lines = [], {}, []
    for r in conn.execute(f"SELECT usage_date, account_id, service, usage_type, resource_id, usage_amount, coalesce(amortized_nanos, unblended_nanos) AS n, {column(owner_key)} AS owner, {column(key)} AS app "
                          f"FROM line_items WHERE {where} AND line_item_type IN ({marks})", [*params, *USED]):
        usage, service = r["usage_type"], r["service"]
        is_ai = bool(re.search(AI, service) or re.search(MODELS_SOLD_BY_OTHERS, usage))
        lines.append({**{k: r[k] for k in ("service", "usage_type", "resource_id", "account_id", "usage_amount", "n")}, "ai": is_ai})
        if not is_ai:
            if r["app"] and r["n"] > 0:
                apps[(r["app"], service)] = apps.get((r["app"], service), 0) + r["n"]
            continue
        core = "AgentCore" in service
        kind = ("memory" if re.search("(?i)runtime.*memory", usage) else "cpu" if re.search("(?i)runtime.*cpu", usage) else "tools") if core else (
            "tokens" if re.search("(?i)token", usage) else "bedrock" if "Bedrock" in service else "other")
        name = re.search(r":[a-z-]+/([^/]+)", r["resource_id"])
        who = (name[1] if name else "Bedrock AgentCore") if core else NO_CALLER if kind in ("tokens", "bedrock") else service
        rows.append({"day": r["usage_date"], "account": r["account_id"], "kind": kind, "usage": usage, "who": who, "n": r["n"], "q": Decimal(r["usage_amount"]),
                     "owner": "" if made and r["owner"] == known[made]["default"] else r["owner"]})
    called, latest = {(r["day"], r["account"]) for r in rows if r["kind"] == "tokens"}, max((r["day"] for r in rows), default="")
    by_day, agents, who, use = {}, {}, {}, {}
    for r in rows:
        idle = r["kind"] in RUNNING and (r["day"], r["account"]) not in called and r["day"] < latest
        by_day[(r["day"], r["kind"], idle)] = by_day.get((r["day"], r["kind"], idle), 0) + r["n"]
        if r["kind"] in RUNNING:
            a = agents.setdefault((r["who"], r["account"]), {"n": 0, "idle": 0, "on": set(), "off": set()})
            a["n"], a["idle"] = a["n"] + r["n"], a["idle"] + (r["n"] if idle else 0)
            a["on"].add(r["day"])
            a["off"].update([r["day"]] if idle else [])
        k = (r["who"], r["account"], "memory" if r["kind"] == "cpu" else r["kind"], r["owner"])
        who.setdefault(k, {})[r["day"]] = who.get(k, {}).get(r["day"], 0) + r["n"]
        if r["kind"] == "tokens":
            u = use.setdefault(r["usage"], {}).setdefault(r["day"], [0, Decimal(0)])
            u[0], u[1] = u[0] + r["n"], u[1] + r["q"]
    return {"days": [{"day": d, "kind": k, "idle": i, "n": n} for (d, k, i), n in sorted(by_day.items())],
            "agents": sorted(({"name": w, "account": a, "last": max(v["on"]), "n": v["n"], "idle": v["idle"], "days": len(v["on"]), "idle_days": len(v["off"])} for (w, a), v in agents.items()), key=lambda x: -x["n"])[:AGENTS],
            "who": sorted(({"name": w, "account": a, "kind": k, "owner": o, "n": sum(by.values()), "series": sorted(map(list, by.items()))} for (w, a, k, o), by in who.items()), key=lambda x: -x["n"])[:MAX_WHO],
            "usage": [{"usage": u, "unit": "", "model": "", "n": sum(v[0] for v in d.values()), "q": str(sum((v[1] for v in d.values()), Decimal(0))), "series": [[x, v[0], str(v[1])] for x, v in d.items()]} for u, d in use.items()],
            "apps": [{"app": a, "service": s, "n": n} for (a, s), n in sorted(apps.items(), key=lambda x: -x[1])][:MAX_APPS], "owner_key": owner_key, "app_key": key, "parts": agent_parts.local(lines), "evidence": []}


# ------------------------------------------------------------------ the figures
def percent(part: int | Decimal, whole: int | Decimal) -> str | None:
    if whole <= 0:
        return None
    value = Decimal(part) * 100 / Decimal(whole)
    return "<1%" if 0 < value < 1 else ">99%" if 99 < value < 100 else f"{value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN) + 0}%"


def _level(part: int, whole: int) -> int:
    """Length of a bar, 0 to 1000."""
    return int(max(part, 0) * 1000 / whole) if whole > 0 else 0


def _tag(key: str | None) -> str | None:
    """How a sentence names the tag: the app tag, or the business group Team."""
    return None if not key else f"business group {dimension_label(key)}" if key.startswith("vtag:") else f"{tag_name(key.removeprefix('tag:'))} tag"


def agent_name(raw: str) -> str:
    return re.sub(r"-[A-Za-z0-9]{10}$", "", raw)


def caller_name(raw: str) -> str:
    """Without the random ending that CloudFormation gives a role: costlens-WebRole-bRQzyllo0tpI."""
    return re.sub(r"-(?=[A-Za-z]*\d)[A-Za-z0-9]{12}$", "", raw)


_TOKENS = re.compile(r"^(?P<place>MP:[A-Z0-9]+_|[A-Z]{2,5}\d?-)?(?P<model>.*?)[-_]?(?:(?P<form>text|speech|image|video|audio)-)?(?P<kind>cache-?read|cache-?write|input|output)(?P<tail>.*)$", re.I)


def token_line(usage: str) -> dict | None:
    """Model, kind of token and price group of a usage type: USE1-amazon.ergo-1.0-mantle-cache-write-tokens-30m-standard."""
    m = _TOKENS.match(usage)
    if not m:
        return None
    tail = re.sub(r"(?i)input|response|tokens?|count|units|(?<![a-z0-9])\d+[mh](?![a-z0-9])", "", m["tail"])
    tail = "-".join(p for p in re.split(r"[-_]+", tail.lower()) if p)
    return {"kind": m["kind"].lower().replace("-", ""), "model": re.sub(r"-mantle$", "", m["model"]), "group": (m["place"] or "", m["model"], (m["form"] or "").lower(), tail)}


_AZURE_WORDS = {"cached": "cacheread", "cchd": "cacheread", "outp": "output", "output": "output", "out": "output", "reasoning": "output", "inp": "input", "input": "input", "in": "input"}
_AZURE_PLACES = {"glbl": "Global", "global": "Global", "regnl": "Regional", "regional": "Regional", "dz": "Data zone", "dzone": "Data zone", "datazone": "Data zone"}
_AZURE_NOISE = {"tokens", "token", "1k", "1m", "10k", "100k", "unit", "units", "zone", "data"}


def azure_token_line(meter: str) -> dict | None:
    """Model, kind of token and price group of an Azure token meter: gpt 4o 1120 cached Inp regnl Tokens."""
    words = [w for w in re.split(r"[\s_]+", meter.strip()) if w]
    low = [w.lower() for w in words]
    if not any(w in ("tokens", "token") for w in low):
        return None
    kind = "cacheread" if any(_AZURE_WORDS.get(w) == "cacheread" for w in low) else next((_AZURE_WORDS[w] for w in low if w in _AZURE_WORDS), "input")
    place = next((_AZURE_PLACES[w] for w in low if w in _AZURE_PLACES), "")
    tier = next((w for w in low if w in ("batch", "priority", "flex")), "")
    model = " ".join(w for w, x in zip(words, low) if x not in _AZURE_WORDS and x not in _AZURE_PLACES and x not in _AZURE_NOISE and x != tier)
    return {"kind": kind, "model": model, "group": (place, model, "", tier)}


_GCP_STOP = re.compile(r"(?i)\b(global|regional|text|image|audio|video|input|output|cached?|caching|batch|priority|flex|long|short|thinking|tokens?|characters?|predictions?)\b")


def gcp_token_line(sku: str) -> dict | None:
    """Model, kind of token and price group of a Vertex AI SKU: Gemini 3.8 Flash Global Text Input - Predictions."""
    low = sku.lower()
    cached = bool(re.search(r"cach", low))
    if not re.search(r"input|output|token|character", low):
        return None
    kind = "cachestore" if cached and "storage" in low else "cacheread" if cached else "output" if "output" in low or "thinking" in low else "input"
    stop = _GCP_STOP.search(sku)
    model = (sku[:stop.start()] if stop else sku).strip(" -") or "Model"
    form = next((f for f in ("text", "image", "audio", "video") if re.search(rf"\b{f}\b", low)), "")
    place = "Global" if re.search(r"\bglobal\b", low) else ""
    tier = "-".join(t for t in ("batch", "priority", "flex", "long") if re.search(rf"\b{t}\b", low))
    return {"kind": kind, "model": model, "group": (place, model, form, tier)}


def _priced(parts: dict, base: tuple[int, Decimal]) -> tuple[int, int, Decimal, Decimal]:
    """(cost of the prompt text, cost of the same text without a cache, text read from the cache, all prompt text)."""
    paid = sum(parts.get(k, (0, 0))[0] for k in ("input", "cacheread", "cachewrite", "cachestore"))  # keeping a cache stored is paid too; it is no text
    read, text = Decimal(parts.get("cacheread", (0, 0))[1]), sum((Decimal(parts.get(k, (0, 0))[1]) for k in ("input", "cacheread", "cachewrite")), Decimal(0))
    plain = (text * Decimal(base[0]) / base[1]).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return paid, int(plain), read, text


def cache(usage: list[dict], line=token_line) -> list[dict]:
    """For each model and price group that used a cache: money saved or lost against sending the same text uncached."""
    groups: dict = {}
    for u in usage:
        t = line(u["usage"])
        if t:
            g = groups.setdefault((*t["group"], u["model"], u["unit"]), {"model": t["model"] or u["model"] or "Model", "place": t["group"][0], "tier": t["group"][3], "parts": {}, "days": {}})
            n, q = g["parts"].get(t["kind"], (0, Decimal(0)))
            g["parts"][t["kind"]] = (n + u["n"], q + Decimal(u["q"]))
            for day, cost, amount in u["series"]:
                was = g["days"].setdefault(day, {}).get(t["kind"], (0, Decimal(0)))
                g["days"][day][t["kind"]] = (was[0] + cost, was[1] + Decimal(amount))
    for key in [k for k, g in groups.items() if set(g["parts"]) == {"cachestore"}]:  # stored by the hour, so in a unit of its own: its cost joins the same model's text
        home = next((g for k, g in groups.items() if k[:4] == key[:4] and "cachestore" not in g["parts"] and ("cacheread" in g["parts"] or "input" in g["parts"])), None)
        if home:
            home["parts"]["cachestore"] = (groups.pop(key)["parts"]["cachestore"][0], Decimal(0))
    out = []
    for g in groups.values():
        p = g["parts"]
        if "cacheread" not in p and "cachewrite" not in p and "cachestore" not in p:
            continue
        place = re.sub(r"^MP:|[-_]$", "", g["place"])
        row = {"model": g["model"], "place": place, "tier": g["tier"], "state": "unknown", "saved_nanos": 0}
        base = p.get("input", (0, Decimal(0)))
        if base[0] > 0 and base[1] > 0:
            paid, plain, read, text = _priced(p, base)
            saved = plain - paid
            row.update(state="saving" if saved > 0 else "losing" if saved < 0 else "even", saved_nanos=saved, saved=money(saved), paid=money(paid), plain=money(plain),
                       share=percent(abs(saved), plain), reused=percent(read, text) or "0%", recent=[])
            for day in sorted(g["days"], reverse=True):
                d = g["days"][day]
                if "cacheread" in d or "cachewrite" in d:
                    d_paid, d_plain, d_read, d_text = _priced(d, base)
                    row["recent"].append({"day": day, "reused": percent(d_read, d_text) or "0%", "share": percent(abs(d_plain - d_paid), d_plain) or "0%", "state": "saving" if d_plain >= d_paid else "losing"})
            row["recent"] = row["recent"][:7]
        out.append(row)
    return sorted(out, key=lambda r: (r["state"] == "unknown", -abs(r["saved_nanos"])))


def models(usage: list[dict], total: int, line) -> dict | None:
    """Azure and Google Cloud: the token cost of each model, split into new prompt text, prompt text from the cache, and written text."""
    found: dict = {}
    for u in usage:
        t = line(u["usage"])
        if t:
            m = found.setdefault(t["model"] or "Model", {"input": 0, "cacheread": 0, "output": 0, "places": set()})
            m["cacheread" if t["kind"] == "cachestore" else t["kind"]] += u["n"]
            m["places"].update(filter(None, [t["group"][0], t["group"][3].capitalize()]))
    if not found:
        return None
    cost = lambda m: m["input"] + m["cacheread"] + m["output"]  # noqa: E731
    tokens = sum(cost(m) for m in found.values())
    return {"total": money(tokens), "share": percent(tokens, total) or "0%",
            "rows": [{"model": name, "where": ", ".join(sorted(m["places"])), "input": money(m["input"]), "cached": money(m["cacheread"]), "output": money(m["output"]),
                      "cost": money(cost(m)), "share": percent(cost(m), tokens) or "0%", "level": _level(cost(m), tokens)} for name, m in sorted(found.items(), key=lambda p: -cost(p[1]))]}


def services(lines: list[dict], total: int, kinds: dict) -> list[dict]:
    """Azure and Google Cloud: every AI service in the bill, with the meters (SKUs) it was charged by."""
    found: dict = {}
    for s in lines:
        x = found.setdefault((s["service"], s["detail"]), {"n": 0, "kinds": {}, "meters": {}})
        x["n"] += s["n"]
        x["kinds"][s["kind"]] = x["kinds"].get(s["kind"], 0) + s["n"]
        x["meters"][s["meter"]] = x["meters"].get(s["meter"], 0) + s["n"]
    out = []
    for (service, detail), x in sorted(found.items(), key=lambda p: -p[1]["n"]):
        meters = sorted(x["meters"].items(), key=lambda p: -p[1])
        rest = sum(n for _, n in meters[6:])
        out.append({"id": f"{service}|{detail}", "name": service or "AI", "about": ", ".join(filter(None, [detail if detail.lower() not in ("", "ai", service.lower()) else "", kinds[max(x["kinds"], key=x["kinds"].get)][0]])),
                    "cost": money(x["n"]), "share": percent(x["n"], total) or "0%", "level": _level(x["n"], total),
                    "subs": [{"name": name or "No meter name", "cost": money(n), "share": percent(n, x["n"]) or "0%"} for name, n in meters[:6]]
                            + ([{"name": f"{len(meters) - 6} smaller meters", "cost": money(rest), "share": percent(rest, x["n"]) or "0%"}] if rest > 0 else [])})
    return out


def around(facts: dict) -> list[dict]:
    """Apps whose tag appears in the name of an AI caller or agent, with the cost of their other resources. The longest match wins."""
    plain = lambda text: re.sub(r"[^a-z0-9]", "", text.lower())
    apps = {a["app"]: plain(a["app"]) for a in facts["apps"]}
    linked: dict = {}
    for w in facts["who"]:
        if w["name"] in (NO_CALLER, "root user") or w["kind"] == "other" or (facts.get("cloud") == "gcp" and " in " in w["name"]):  # "Vertex AI in <project>" names no resource
            continue
        best = max((a for a, p in apps.items() if len(p) >= 4 and p in plain(w["name"])), key=lambda a: len(apps[a]), default=None)
        if best:
            linked.setdefault(best, []).append(caller_name(agent_name(w["name"])))
    out = []
    for app, callers in linked.items():
        lines = sorted((a for a in facts["apps"] if a["app"] == app), key=lambda a: -a["n"])
        out.append({"app": app, "n": sum(a["n"] for a in lines), "callers": list(dict.fromkeys(callers))[:4], "services": [{"name": service_name(a["service"]), "cost": money(a["n"])} for a in lines[:4]]})
    return sorted(out, key=lambda a: -a["n"])


# ------------------------------------------------------------------ the AI bill by one dimension at a time
# What AWS's own AI cost dashboard groups by (owner's request, 2 January 2027), read from the bill: model, model provider, kind of
# token and Region from the token lines, account and IAM principal from who was charged. Today's spend is not here: the bill is a day late.
BREAKDOWNS = (("model", "Model", "tokens"), ("provider", "Model provider", "tokens"), ("token", "Kind of token", "tokens"), ("region", "Region", "tokens"),
              ("account", "Account", "all"), ("caller", "IAM principal", "calls"))
# What the dimensions are called on each cloud's bill (owner's request, 2 January 2027: Break it down for Azure and Google Cloud too).
# Azure's and Google's token lines name how a model is deployed (Global, Data zone, Regional), not a Region, and their bills name the
# resource that was charged, not an IAM principal.
DIMENSION_NAMES = {"azure": {"region": "Deployment type", "account": "Subscription", "caller": "AI resource"},
                   "gcp": {"region": "Endpoint", "account": "Project", "caller": "Resource"}}
MAX_LABEL_KEYS = 4  # Google Cloud: the label keys of the token lines shown as dimensions, the costliest first
TOKEN_NAMES = {"input": "Input", "output": "Output", "cacheread": "Read from cache", "cachewrite": "Written to cache", "cachestore": "Cache kept stored"}
_REGIONS = {"USE1": "us-east-1", "USE2": "us-east-2", "USW1": "us-west-1", "USW2": "us-west-2", "CAN1": "ca-central-1", "SAE1": "sa-east-1", "EU": "eu-west-1", "EUW1": "eu-west-1",
            "EUW2": "eu-west-2", "EUW3": "eu-west-3", "EUC1": "eu-central-1", "EUC2": "eu-central-2", "EUN1": "eu-north-1", "EUS1": "eu-south-1", "EUS2": "eu-south-2",
            "APN1": "ap-northeast-1", "APN2": "ap-northeast-2", "APN3": "ap-northeast-3", "APS1": "ap-southeast-1", "APS2": "ap-southeast-2", "APS3": "ap-south-1",
            "APS4": "ap-southeast-3", "APS5": "ap-south-2", "APS6": "ap-southeast-4", "APE1": "ap-east-1", "MES1": "me-south-1", "MEC1": "me-central-1", "AFS1": "af-south-1", "ILC1": "il-central-1"}
_PROVIDERS = (("anthropic|claude", "Anthropic"), ("amazon|nova|titan", "Amazon"), ("meta|llama", "Meta"), ("mistral|pixtral", "Mistral AI"), ("cohere", "Cohere"), ("ai21|jurassic|jamba", "AI21 Labs"),
              ("openai|gpt", "OpenAI"), ("deepseek", "DeepSeek"), ("stability|stable", "Stability AI"), ("google|gemma|gemini", "Google"), ("qwen", "Qwen"), ("writer|palmyra", "Writer"),
              ("luma", "Luma AI"), ("twelvelabs|pegasus|marengo", "TwelveLabs"), ("nvidia", "NVIDIA"), ("minimax", "MiniMax"), ("moonshot|kimi", "Moonshot AI"), ("zai|glm", "Z.ai"))
MAX_SERIES = 5


def provider_of(model: str) -> str:
    low = model.lower()
    return next((name for words, name in _PROVIDERS if re.search(rf"(?<![a-z])({words})", low)), "Other providers")


def region_of(place: str) -> str:
    code = place.rstrip("-_")
    return "Marketplace" if code.upper().startswith("MP:") else _REGIONS.get(code.upper(), code or "Not stated")


def breakdown(facts: dict, accounts: dict | None = None) -> list[dict]:
    """For each dimension: every value with its cost, its share and its tokens, and the cost by day of the largest values."""
    accounts = accounts or {}
    cloud = facts.get("cloud") or "aws"
    line = {"azure": azure_token_line, "gcp": gcp_token_line}.get(cloud, token_line)
    names = DIMENSION_NAMES.get(cloud, {})
    place = {"gcp": lambda p: p or "Regional"}.get(cloud, region_of)
    caller = caller_name if cloud == "aws" else (lambda n: n)
    labels = facts.get("labels") or []
    keys: dict = {}
    for x in labels:
        keys[x["key"]] = keys.get(x["key"], 0) + x["n"]
    label_dims = tuple((f"label:{k}", f"Label {k}", "tokens") for k in sorted(keys, key=lambda k: (-keys[k], k))[:MAX_LABEL_KEYS])
    dims = BREAKDOWNS[:5] + label_dims + BREAKDOWNS[5:]
    found: dict = {key: {} for key, _, _ in dims}

    def add(key, name, day, cost, tokens=None, kind=None):
        cell = found[key].setdefault(name, {"n": 0, "days": {}, "input": Decimal(0), "output": Decimal(0), "cached": Decimal(0)})
        cell["n"] += cost
        cell["days"][day] = cell["days"].get(day, 0) + cost
        if tokens is not None and kind in ("input", "output", "cacheread"):
            cell["cached" if kind == "cacheread" else kind] += tokens
    for u in facts["usage"]:
        t = line(u["usage"])
        if not t:
            continue
        model, per = t["model"] or u.get("model") or "Model", _per_unit(u.get("unit") or "")
        for day, cost, amount in u["series"]:
            tokens = Decimal(amount) * per
            for key, name in (("model", model), ("provider", provider_of(u.get("model") or model)), ("token", TOKEN_NAMES.get(t["kind"], t["kind"])), ("region", place(t["group"][0]))):
                add(key, name, day, cost, tokens, t["kind"])
    for w in facts["who"]:
        for day, cost in w["series"]:
            add("account", accounts.get(w["account"], w["account"]) or "Not stated", day, cost)
            if w["kind"] in ("tokens", "bedrock"):
                add("caller", caller(w["name"]) if w["name"] else "Not stated", day, cost)
    for x in labels:
        if f"label:{x['key']}" in found:
            for day, cost in x["series"]:
                add(f"label:{x['key']}", x["value"], day, cost)
    everything = sum(d["n"] for d in facts["days"])
    tokens_cost = sum(d["n"] for d in facts["days"] if d["kind"] == "tokens")
    calls_cost = sum(d["n"] for d in facts["days"] if d["kind"] in ("tokens", "bedrock"))
    dates = sorted({d["day"] for d in facts["days"]})
    first, last = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
    day_list = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    cents = lambda n: int((Decimal(n) / 10_000_000).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))  # noqa: E731
    whole = lambda q: str(int(q.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)))  # noqa: E731
    out = []
    for key, name, scope in dims:
        name = names.get(key, name)
        values = found[key]
        total = {"tokens": tokens_cost, "all": everything, "calls": calls_cost}[scope]
        rest = total - sum(v["n"] for v in values.values())
        if rest > 0 and values:  # the bill lists its largest lines only: what is left is said, not spread
            values = {**values, (f"No {key[6:]} label" if key.startswith("label:") else "Not in the listed lines"): {"n": rest, "days": {}, "input": Decimal(0), "output": Decimal(0), "cached": Decimal(0)}}
        ranked = sorted(values.items(), key=lambda p: (-p[1]["n"], p[0]))
        if not ranked or total <= 0:
            continue
        top, others = ranked[:MAX_SERIES], ranked[MAX_SERIES:]
        series = [{"key": n, "name": n, "values_cents": [cents(v["days"].get(d, 0)) for d in day_list], "total": str(Decimal(v["n"]) / Decimal(10**9)), "share_pct": percent(v["n"], total)} for n, v in top]
        if others:
            series.append({"key": "Other", "name": "Other", "values_cents": [cents(sum(v["days"].get(d, 0) for _, v in others)) for d in day_list],
                           "total": str(Decimal(sum(v["n"] for _, v in others)) / Decimal(10**9)), "share_pct": percent(sum(v["n"] for _, v in others), total)})
        has_tokens = scope == "tokens" and not key.startswith("label:")  # a label's lines carry cost, not the kind of token
        out.append({"id": key, "name": name, "scope": scope, "total": money(total), "of": money(everything), "share": percent(total, everything),
                    "rows": [{"name": n, "cost": money(v["n"]), "share": percent(v["n"], total) or "0%", "level": _level(v["n"], total),
                              **({"input": whole(v["input"]), "output": whole(v["output"]), "cached": whole(v["cached"])} if has_tokens else {})} for n, v in ranked],
                    "tokens_by_day": [whole(sum((Decimal(a) * _per_unit(u.get("unit") or "") for u in facts["usage"] if line(u["usage"]) for d, _c, a in u["series"] if d == day), Decimal(0)))
                                      for day in day_list] if key == "model" else None,
                    "chart": {"kind": "explore", "chart": "stacked", "title": f"AI cost by {name.lower()} and day", "buckets": day_list, "series": series,
                              "bucket_totals_cents": [sum(s["values_cents"][i] for s in series) for i in range(len(day_list))]}})
    return out


CHANGE_DAYS = 30
_TOKEN_KIND = {"input": "input", "output": "output", "cacheread": "cache_read", "cachewrite": "cache_write"}


def _per_unit(unit: str) -> int:
    """How many tokens one unit of the bill's quantity is: the bill counts some lines by the thousand and some by the million."""
    return 1_000_000 if re.search(r"(?i)\b1\s?m\b|million", unit) else 1_000 if re.search(r"(?i)\b1\s?k\b|1,?000\b|thousand", unit) else 1


def change(facts: dict) -> dict | None:
    """Why the AI cost of the bill's last 30 days differs from the 30 days before (`ai_change.explain`). The facts must reach back 60 days;
    None when the earlier 30 days have no AI cost. Token lines are the bill's own, a model's price groups (Region, batch) together, so a
    move to a cheaper group shows as price. AI cost outside the listed token lines is the part that is not priced by the token."""
    from . import ai_change
    if not facts.get("days"):
        return None
    last = date.fromisoformat(max(d["day"] for d in facts["days"]))
    cut, first = last - timedelta(days=CHANGE_DAYS - 1), last - timedelta(days=2 * CHANGE_DAYS - 1)
    late = lambda day: None if day < first.isoformat() else day >= cut.isoformat()  # noqa: E731
    total = {False: 0, True: 0}
    for d in facts["days"]:
        if late(d["day"]) is not None:
            total[late(d["day"])] += d["n"]
    if total[False] <= 0:
        return None
    line = {"azure": azure_token_line, "gcp": gcp_token_line}.get(facts.get("cloud") or "aws", token_line)
    cells: dict = {}
    for u in facts["usage"]:
        t = line(u["usage"])
        kind = _TOKEN_KIND.get(t["kind"]) if t else None
        if not kind:
            continue
        per = _per_unit(u.get("unit") or "")
        for day, cost, amount in u["series"]:
            if late(day) is not None:
                cell = cells.setdefault((late(day), t["model"] or u.get("model") or "Model", kind), [0, Decimal(0)])
                cell[0] += cost
                cell[1] += Decimal(amount) * per
    lines = {False: [], True: []}
    for (when, model, kind), (cost, tokens) in cells.items():
        lines[when].append({"model": model, "kind": kind, "nanos": cost, "tokens": tokens})
    for when in (False, True):  # everything else on the AI bill of that period
        lines[when].append({"model": "", "kind": "other", "nanos": total[when] - sum(x["nanos"] for x in lines[when]), "tokens": None})
    found = ai_change.explain(lines[False], lines[True])
    return {**found, "days": CHANGE_DAYS, "start": cut.isoformat(), "end": last.isoformat(), "before_start": first.isoformat()}


def report(facts: dict, days: int, accounts: dict | None = None) -> dict:
    accounts = accounts or {}
    cloud = facts.get("cloud") or "aws"
    fixed = {"aws": RUNNING, "azure": AZURE_FIXED, "gcp": ("reserved", "serving")}.get(cloud, ())  # the kinds that are charged by the hour, used or not
    kinds = {"azure": AZURE_KINDS, "gcp": GCP_KINDS}.get(cloud, KINDS)
    total = sum(d["n"] for d in facts["days"])
    if total <= 0:
        return {"status": "no_data", "days": days, "reason": f"There is no AI cost in the last {days} days of your bill."}
    by_kind = {k: sum(d["n"] for d in facts["days"] if d["kind"] == k) for k in kinds}
    running, idle = sum(by_kind.get(k, 0) for k in fixed), sum(d["n"] for d in facts["days"] if d["idle"])
    idle_days = sorted({d["day"] for d in facts["days"] if d["idle"] and d["n"] > 0})
    run_days = sorted({d["day"] for d in facts["days"] if d["kind"] in fixed and d["n"] > 0})
    dates = sorted({d["day"] for d in facts["days"]})
    plural = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"

    per_day = []
    first, last = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
    for n in range((last - first).days + 1):
        day = (first + timedelta(days=n)).isoformat()
        rows = [d for d in facts["days"] if d["day"] == day]
        off, on = sum(d["n"] for d in rows if d["idle"]), sum(d["n"] for d in rows if d["kind"] in fixed and not d["idle"])
        rest = sum(d["n"] for d in rows) - off - on
        per_day.append({"day": day, "idle": off, "busy": on, "rest": rest})
    top = max((d["idle"] + d["busy"] + d["rest"] for d in per_day), default=0)
    chart = [{"day": d["day"], "total": money(d["idle"] + d["busy"] + d["rest"]), **{k: {"cost": money(d[k]), "level": _level(d[k], top)} for k in ("idle", "busy", "rest")}} for d in per_day]

    who: dict = {}
    for w in facts["who"]:
        x = who.setdefault((w["name"], w["account"]), {"n": 0, "owners": {}, "kinds": {}})
        x["n"] += w["n"]
        x["owners"][w["owner"]] = x["owners"].get(w["owner"], 0) + w["n"]
        x["kinds"][w["kind"]] = x["kinds"].get(w["kind"], 0) + w["n"]
    listed = sum(x["n"] for x in who.values())
    owned: dict = {}
    for w in facts["who"]:
        if w["owner"]:
            owned[w["owner"]] = owned.get(w["owner"], 0) + w["n"]
    unowned = total - sum(owned.values())  # a caller outside the list counts as unowned: it cannot be shown to have an owner
    labels = {**{k: v[0] for k, v in kinds.items()}, "tokens": "Model calls", "memory": "Agent runtime", "tools": "Agent tools", "bedrock": "Bedrock", "other": "AI service", "search": "AI search"}
    shown = lambda name, x: name if cloud != "aws" else service_name(name) if set(x["kinds"]) == {"other"} else agent_name(name) if "tokens" not in x["kinds"] and "bedrock" not in x["kinds"] else caller_name(name)  # noqa: E731
    people = [{"name": shown(name, x), "id": name,
               "account": accounts.get(account, account), "what": labels[max(x["kinds"], key=x["kinds"].get)], "owner": max(x["owners"], key=x["owners"].get) or None,
               "cost": money(x["n"]), "share": percent(x["n"], total), "level": _level(x["n"], total)} for (name, account), x in sorted(who.items(), key=lambda p: -p[1]["n"])]

    line = {"azure": azure_token_line, "gcp": gcp_token_line}.get(cloud, token_line)
    caches = cache(facts["usage"], line)
    known = [c for c in caches if c["state"] != "unknown"]
    saved = sum(c["saved_nanos"] for c in known)
    near = around(facts)
    share = {"tokens": percent(by_kind["tokens"], total), "running": percent(running, total), "idle": percent(idle, running)}
    lead = f"AI cost {money(total)} in this period."
    if cloud == "aws" and running > 0 and by_kind["tokens"] < running:
        lead += f" Only {share['tokens'] or '0%'} of it was model tokens; {share['running']} kept agents running."
    elif by_kind["tokens"] > 0:
        lead += f" {share['tokens']} of it was model tokens."
    if cloud == "azure" and running > 0:
        lead += f" {money(running)} paid for model capacity by the hour, used or not."
    if idle > 0:
        lead += (f" {money(idle)} of that kept fine-tuned models deployed on {plural(len(idle_days), 'day')} when they were not called." if cloud == "azure"
                 else f" {money(idle)} was paid on {plural(len(idle_days), 'day')} when no model was called.")
    ratio = Decimal(running) / by_kind["tokens"] if cloud == "aws" and by_kind["tokens"] > 0 else None
    owner = _tag(facts["owner_key"])
    shown_kinds = dict(by_kind)
    small = sorted((k for k, n in by_kind.items() if n > 0 and k != "other"), key=lambda k: -by_kind[k])[MAX_KINDS - 1:]
    if len([n for n in by_kind.values() if n > 0]) > MAX_KINDS:  # a picture reads up to eight colours: the smallest kinds join the others, and stay listed under Services
        shown_kinds = {**{k: n for k, n in by_kind.items() if k not in small}, "other": by_kind.get("other", 0) + sum(by_kind[k] for k in small)}
    tiles = [
        {"id": "total", "label": "AI cost", "value": money(total), "note": f"{plural(len(dates), 'day')} with AI charges"},
        {"id": "tokens", "label": "Model tokens", "value": money(by_kind["tokens"]), "note": f"{share['tokens'] or '0%'} of AI cost"},
        {"id": "idle", "label": "Paid while idle", "value": money(idle) if running > 0 else None, "note": (f"{share['idle'] or '0%'} of the cost of keeping agents running" if idle > 0 else "No idle days found") if running > 0 else "No agent runtimes in this bill"},
        {"id": "unowned", "label": "Cost with no owner", "value": money(unowned), "note": f"{percent(unowned, total) or '0%'} of AI cost"},
    ]
    if cloud != "aws":  # no agent runtimes on an Azure or Google Cloud bill: what is paid by the hour is reserved capacity and deployed models
        tiles[2] = {"id": "fixed", "label": "Reserved model capacity" if cloud == "azure" else "Capacity paid by the hour", "value": money(running) if running > 0 else None,
                    "note": (f"{money(idle)} of it while not called" if idle > 0 else "Paid by the hour, used or not") if running > 0 else "None in this bill"}
    return {
        "status": "ok", "days": days, "start": dates[0], "data_through": dates[-1], "lead": lead, "tiles": tiles, "cloud": cloud,
        "total_nanos": total, "total": money(total), "currency": facts.get("currency") or "USD",
        "bill": {"rows": [{"id": k, "name": kinds[k][0], "about": kinds[k][1], "cost": money(n), "share": percent(n, total) or "0%", "level": _level(n, total)} for k, n in shown_kinds.items() if n > 0],
                 "ratio": f"For each $1 of model tokens, you paid {display(int(ratio * 1_000_000_000))} to keep agents running." if ratio and ratio >= 2 else None,
                 "around": [{**{k: v for k, v in a.items() if k != "n"}, "cost": money(a["n"])} for a in near], "around_total": money(sum(a["n"] for a in near)) if near else None,
                 "app_tag": _tag(facts["app_key"])},
        "parts": agent_parts.report(facts.get("parts") or [], accounts, money, percent, _level),
        "idle": {"cost": money(idle), "running": money(running), "days": len(idle_days), "run_days": len(run_days), "share": share["idle"] or "0%", "chart": chart, "has_agents": running > 0,
                 "agents": [{"name": agent_name(a["name"]), "id": a["name"], "account": accounts.get(a["account"], a["account"]), "cost": money(a["n"]), "idle": money(a["idle"]), "days": a["days"], "idle_days": a["idle_days"],
                             "last": a["last"], "stopped": (last - date.fromisoformat(a["last"])).days >= 2, "level": _level(a["idle"], a["n"]),
                             **({"what": kinds[a["kind"]][0]} if a.get("kind") in kinds else {})} for a in facts["agents"] if a["n"] > 0]},
        **({"models": models(facts["usage"], total, line), "services": services(facts.get("services") or [], total, kinds)} if cloud != "aws" else {}),
        "breakdown": breakdown(facts, accounts),
        "cache": {"rows": [{k: v for k, v in c.items() if k != "saved_nanos"} for c in caches], "saved": money(abs(saved)) if known else None, "state": "losing" if saved < 0 else "saving"},
        "owners": {"tag": owner, "unowned": money(unowned), "unowned_share": percent(unowned, total) or "0%", "rows": people[:15], "more": max(0, len(people) - 15), "unlisted": money(total - listed) if total - listed > 0 else None,
                   "teams": [{"name": k, "cost": money(n), "share": percent(n, total)} for k, n in sorted(owned.items(), key=lambda p: -p[1])[:10]]},
    }
