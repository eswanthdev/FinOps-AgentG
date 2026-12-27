"""AI costs for Azure: every AI line of the Azure cost export, in the shape aicost.report reads.

A line is AI when its service is one of Azure's AI services (azure_optimize.SECTION_RULES: Azure OpenAI and Foundry Models, the
Foundry tools for vision, speech, language, translation, documents and content safety, AI Search, Machine Learning, bots and
agents), when the charged resource belongs to one of their resource providers (so a virtual machine of a Machine Learning
workspace counts), or when its meter counts model tokens (models of other companies, sold through Azure Marketplace).

The kind of a line comes from its service, sub-category and meter (KIND below, first match wins). Reserved model capacity and the
hosting of fine-tuned models are charged by the hour, used or not. A day of hosting is idle when the same Azure resource was billed
for no model tokens that day; the newest day is never idle, because Azure is still adding to it. Reserved capacity is never called
idle: its tokens are not billed one by one, so the bill cannot show whether it was used. Who is the Azure resource that was charged.
Amounts are in the bill's currency, in nano-units. Read only.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from .aicost import AGENTS, MAX_APPS, MAX_USAGE, MAX_WHO, app_key, check_days
from .athena import _literal
from .azure_optimize import SECTION_RULES
from .kpis import owner_tag, team_key
from .model import CostQuery

AI = next(pattern for section, pattern in SECTION_RULES if section == "ai")
# Resource providers whose every charge is AI, whatever service the line is billed under.
PROVIDERS = "microsoft[.](cognitiveservices|machinelearningservices|search|botservice|videoindexer|healthbot|copilotstudio)"
TOKEN_METER = "(inp|input|outp|output|cached|cchd|reasoning|embedding).* tokens?"
MAX_SERVICES = 300
SERVICE, DETAIL, METER = "coalesce(service, '')", "coalesce(service_detail, '')", "coalesce(meter, '')"
TEXT = f"lower(concat({SERVICE}, ' ', {DETAIL}, ' ', {METER}))"
PROVIDER = "lower(coalesce(regexp_extract(coalesce(resource_id, ''), '(?i)/providers/([a-z.]+)/', 1), ''))"
# kind -> the words that decide it, in the lower-case text "service sub-category meter" (or, for "ml", the resource provider). First match wins.
KIND = [
    ("hosting", "hosting"),
    ("reserved", "provisioned|(^| )ptus?( |$)|prov[a-z]* m[a-z]*g[a-z]*d"),
    ("tokens", "tokens?( |$)"),
    ("search", "search"),
    ("ml", "machine learning"),
    ("agents", "agent|bot service|health bot|copilot"),
    ("models", "openai|foundry models"),
    ("safety", "content safety|content moderator"),
    ("documents", "document intelligence|form recognizer|content understanding"),
    ("vision", "vision|face|video indexer|image"),
    ("speech", "speech|voice|audio"),
    ("language", "language|translat|luis|qna|immersive reader|text analytics"),
]


def ai_sql() -> str:
    """The condition that makes a line of the Azure cost table an AI line."""
    return (f"(regexp_like({SERVICE}, {_literal('(?i)' + AI)}) OR regexp_like({PROVIDER}, {_literal(PROVIDERS)}) "
            f"OR regexp_like(lower({METER}), {_literal(TOKEN_METER)}))")


def kind_sql() -> str:
    whens = " ".join(f"WHEN regexp_like({'lower(' + METER + ')' if kind in ('hosting', 'reserved', 'tokens') else TEXT}, {_literal(words)}) THEN {_literal(kind)}"
                     + (f" WHEN regexp_like({PROVIDER}, 'machinelearningservices') THEN 'ml'" if kind == "ml" else "") for kind, words in KIND)
    return f"CASE {whens} ELSE 'other' END"


def athena_facts(backend, days: int, today: date) -> dict:
    q = CostQuery.from_dict({"start": (today - timedelta(days=check_days(days))).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": None})
    where, params = backend._where(q)
    made, tag = owner_tag(backend.virtual), team_key(backend.scope.tag_keys)
    owner_key = "vtag:" + made if made else "tag:" + tag if tag else None
    owner = "''" if not owner_key else f"coalesce({backend._dimension(owner_key)}, '')"
    if made:
        owner = f"CASE WHEN {owner} = {_literal(backend.virtual[made]['default'])} THEN '' ELSE {owner} END"
    who = f"coalesce(nullif(resource_name, ''), nullif(regexp_extract(coalesce(resource_id, ''), '[^/]+$'), ''), {SERVICE})"
    money, table, bill = backend._nanos("cost"), backend._table("azure"), f"currency = {_literal(backend.currency)}"
    fixed = "kind IN ('reserved', 'hosting')"
    sql = (f"WITH a AS (SELECT substr(day, 1, 10) AS day, subscription_id AS account, {kind_sql()} AS kind, {SERVICE} AS service, {DETAIL} AS detail, {METER} AS usage, coalesce(unit, '') AS unit, "
           f"{who} AS who, lower(coalesce(resource_id, '')) AS rid, {owner} AS owner, SUM({money}) AS n, SUM(coalesce(try_cast(quantity AS DECIMAL(28,10)), 0)) AS q "
           f"FROM {table} WHERE {where} AND {bill} AND {ai_sql()} GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10), "
           "m AS (SELECT DISTINCT day, rid FROM a WHERE kind = 'tokens'), "
           "r AS (SELECT a.*, (a.kind = 'hosting' AND m.day IS NULL AND a.day < (SELECT max(day) FROM a)) AS idle FROM a LEFT JOIN m ON a.day = m.day AND a.rid = m.rid), "
           "d AS (SELECT day, kind, idle, SUM(n) AS n FROM r GROUP BY 1, 2, 3), "
           "w AS (SELECT who, account, kind, owner, day, SUM(n) AS n FROM a GROUP BY 1, 2, 3, 4, 5), "
           "u AS (SELECT usage, unit, day, SUM(n) AS n, SUM(q) AS q FROM a WHERE kind = 'tokens' GROUP BY 1, 2, 3) "
           "SELECT 'day' AS part, day AS k1, '' AS k2, '' AS k3, '' AS k4, '' AS n, '' AS m, '' AS c, '' AS i, "
           "array_join(array_agg(concat(kind, '|', CASE WHEN idle THEN '1' ELSE '0' END, '|', CAST(n AS VARCHAR))), ',') AS series FROM d GROUP BY day "
           "UNION ALL SELECT * FROM (SELECT 'agent', who, account, max(day), min(kind), CAST(SUM(n) AS VARCHAR), CAST(SUM(CASE WHEN idle THEN n ELSE 0 END) AS VARCHAR), CAST(count(DISTINCT day) AS VARCHAR), "
           f"CAST(count(DISTINCT CASE WHEN idle THEN day END) AS VARCHAR), '' FROM r WHERE {fixed} GROUP BY who, account ORDER BY SUM(n) DESC LIMIT {AGENTS}) "
           "UNION ALL SELECT * FROM (SELECT 'who', who, account, kind, owner, CAST(SUM(n) AS VARCHAR), '', '', '', array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR))), ',') FROM w "
           f"GROUP BY who, account, kind, owner ORDER BY SUM(n) DESC LIMIT {MAX_WHO}) "
           "UNION ALL SELECT * FROM (SELECT 'usage', usage, unit, '', '', CAST(SUM(n) AS VARCHAR), CAST(SUM(q) AS VARCHAR), '', '', "
           f"array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR), '|', CAST(q AS VARCHAR))), ',') FROM u GROUP BY usage, unit ORDER BY SUM(n) DESC LIMIT {MAX_USAGE}) "
           "UNION ALL SELECT * FROM (SELECT 'svc', service, detail, kind, usage, CAST(SUM(n) AS VARCHAR), '', '', '', '' FROM a "
           f"GROUP BY service, detail, kind, usage HAVING SUM(n) > 0 ORDER BY SUM(n) DESC LIMIT {MAX_SERVICES})")
    key = app_key(backend.scope.tag_keys, backend.virtual)
    near = None
    if key:  # the rest of the bill of each app, to set beside the AI resources that carry its name
        near = (f"WITH b AS (SELECT coalesce({backend._dimension(key)}, '') AS app, {SERVICE} AS service, {money} AS n FROM {table} WHERE {where} AND {bill} AND NOT {ai_sql()}) "
                f"SELECT app, service, CAST(SUM(n) AS VARCHAR) AS n FROM b WHERE app <> '' GROUP BY 1, 2 HAVING SUM(n) > 0 ORDER BY SUM(b.n) DESC LIMIT {MAX_APPS}")
    with ThreadPoolExecutor(1) as side:
        other = side.submit(backend._execute, "azure", near, params) if near else None
        rows, evidence = backend._execute("azure", sql, params)
        found, more = other.result() if other else ([], None)
    part = lambda name: [r for r in rows if r["part"] == name]  # noqa: E731
    whole = lambda text: int(text.split(".")[0])  # noqa: E731 - nano-units are whole numbers; some engines write 12.000
    return {
        "days": [{"day": r["k1"], "kind": k, "idle": idle == "1", "n": whole(n)} for r in part("day") for k, idle, n in (p.split("|") for p in r["series"].split(","))],
        "agents": [{"name": r["k1"], "account": r["k2"], "last": r["k3"], "kind": r["k4"], "n": whole(r["n"]), "idle": whole(r["m"]), "days": int(r["c"]), "idle_days": int(r["i"])} for r in part("agent")],
        "who": [{"name": r["k1"], "account": r["k2"], "kind": r["k3"], "owner": r["k4"] or "", "n": whole(r["n"]),
                 "series": [[d, whole(n)] for d, n in (p.split("|") for p in r["series"].split(","))]} for r in part("who")],
        "usage": [{"usage": r["k1"], "unit": r["k2"] or "", "model": "", "n": whole(r["n"]), "q": r["m"],
                   "series": [[d, whole(n), q] for d, n, q in (p.split("|") for p in r["series"].split(","))]} for r in part("usage")],
        "services": [{"service": r["k1"], "detail": r["k2"] or "", "kind": r["k3"], "meter": r["k4"] or "", "n": whole(r["n"])} for r in part("svc")],
        "apps": [{"app": r["app"], "service": r["service"], "n": whole(r["n"])} for r in found], "owner_key": owner_key, "app_key": key, "parts": [],
        "evidence": [evidence, *([more] if more else [])], "currency": backend.currency, "cloud": "azure"}
