"""AI costs for Google Cloud: the AI lines of the GCP billing export, in the shape aicost.report reads.

AI is Vertex AI, Gemini and Google's other AI services (gcp_kpis.AI and AI_ALL below). The kind of a line comes from its service
and SKU (KIND below, first match wins): model tokens when the SKU counts input or output of a model, reserved model capacity,
agents, AI search, training, model serving, documents, vision, speech, language, or another AI service. Who is the resource (endpoint, model or project) that was charged. Amounts are before credits,
in the bill's currency, in nano-units. Read only.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from .aicost import MAX_APPS, MAX_USAGE, MAX_WHO, app_key, check_days
from .athena import _literal
from .gcp_backend import PROJECT
from .gcp_kpis import AI
from .kpis import owner_tag, team_key
from .model import CostQuery

SEARCH = r"(?i)vertex ai search|agent builder|discovery engine|enterprise search"
TOKENS = r"(?i)(input|output|token|character|prediction).*(text|image|audio|video|token|character)|(text|image|audio|video) (input|output)|cached? (input|storage)|input cach"
AI_ALL = AI  # one list for this page and for the AI spend KPI (gcp_kpis.AI)
MAX_SERVICES = 300
MAX_LABELS = 200  # label values of the token lines, the largest first
# kind -> the words that decide it, in the lower-case text "service sku". First match wins; "search" reads the service alone.
KIND = [
    ("reserved", "provisioned throughput|generative ai scale unit"),
    ("search", SEARCH[4:]),
    ("agents", "agent platform|agent engine|reasoning engine|dialogflow|contact center|conversational"),
    ("tokens", TOKENS[4:]),
    ("training", "training|tuning|pipeline|notebook|workbench|colab|automl"),
    ("serving", "prediction|endpoint|serving|deployed"),
    ("documents", "document ai"),
    ("vision", "vision|video intelligence|imagen|veo|image"),
    ("speech", "speech|chirp"),
    ("language", "translat|natural language"),
]


def kind_sql(service: str, sku: str) -> str:
    text = f"lower(concat({service}, ' ', {sku}))"
    return "CASE " + " ".join(f"WHEN regexp_like({f'lower({service})' if kind == 'search' else text}, {_literal(words)}) THEN {_literal(kind)}" for kind, words in KIND) + " ELSE 'other' END"


def athena_facts(backend, days: int, today: date) -> dict:
    q = CostQuery.from_dict({"start": (today - timedelta(days=check_days(days))).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": None})
    where, params = backend._where(q)
    service, sku = "coalesce(service, '')", "coalesce(sku, '')"
    made, tag = owner_tag(backend.virtual), team_key(backend.scope.tag_keys)
    owner_key = "vtag:" + made if made else "tag:" + tag if tag else None
    owner = "''" if not owner_key else f"coalesce({backend._dimension(owner_key)}, '')"
    if made:
        owner = f"CASE WHEN {owner} = {_literal(backend.virtual[made]['default'])} THEN '' ELSE {owner} END"
    who = f"coalesce(nullif(resource_name, ''), nullif(regexp_extract(coalesce(resource_id, ''), '[^/]+$'), ''), concat({service}, ' in ', {PROJECT}))"
    money, table, bill = backend._nanos("cost"), backend._table("gcp"), f"currency = {_literal(backend.currency)}"
    ai = f"regexp_like({service}, {_literal('(?i)' + AI_ALL)})"
    sql = (f"WITH a AS (SELECT substr(day, 1, 10) AS day, {PROJECT} AS account, {kind_sql(service, sku)} AS kind, {service} AS service, {sku} AS usage, coalesce(unit, '') AS unit, {who} AS who, "
           f"{owner} AS owner, SUM({money}) AS n, SUM(coalesce(try_cast(quantity AS DECIMAL(28,10)), 0)) AS q "
           f"FROM {table} WHERE {where} AND {bill} AND {ai} GROUP BY 1, 2, 3, 4, 5, 6, 7, 8), "
           "d AS (SELECT day, kind, SUM(n) AS n FROM a GROUP BY 1, 2), "
           "w AS (SELECT who, account, kind, owner, day, SUM(n) AS n FROM a GROUP BY 1, 2, 3, 4, 5), "
           "u AS (SELECT usage, unit, day, SUM(n) AS n, SUM(q) AS q FROM a WHERE kind = 'tokens' GROUP BY 1, 2, 3) "
           "SELECT 'day' AS part, day AS k1, '' AS k2, '' AS k3, '' AS k4, '' AS n, '' AS m, array_join(array_agg(concat(kind, '|0|', CAST(n AS VARCHAR))), ',') AS series FROM d GROUP BY day "
           f"UNION ALL SELECT * FROM (SELECT 'who', who, account, kind, owner, CAST(SUM(n) AS VARCHAR), '', array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR))), ',') FROM w "
           f"GROUP BY who, account, kind, owner ORDER BY SUM(n) DESC LIMIT {MAX_WHO}) "
           f"UNION ALL SELECT * FROM (SELECT 'usage', usage, unit, '', '', CAST(SUM(n) AS VARCHAR), CAST(SUM(q) AS VARCHAR), "
           f"array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR), '|', CAST(q AS VARCHAR))), ',') FROM u GROUP BY usage, unit ORDER BY SUM(n) DESC LIMIT {MAX_USAGE}) "
           "UNION ALL SELECT * FROM (SELECT 'svc', service, '', kind, usage, CAST(SUM(n) AS VARCHAR), '', '' FROM a "
           f"GROUP BY service, kind, usage HAVING SUM(n) > 0 ORDER BY SUM(n) DESC LIMIT {MAX_SERVICES}) "
           # The labels an app puts on its Gemini calls (custom metadata labels) are on the export's token lines: who or what made the call.
           f"UNION ALL SELECT * FROM (SELECT 'label', k, v, '', '', CAST(SUM(n) AS VARCHAR), '', array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR))), ',') FROM ("
           f"SELECT substr(day, 1, 10) AS day, lower(k) AS k, element_at(try_cast(json_parse(labels) AS map(varchar, varchar)), k) AS v, SUM({money}) AS n FROM {table} "
           f"CROSS JOIN UNNEST(map_keys(coalesce(try_cast(json_parse(labels) AS map(varchar, varchar)), MAP()))) AS t(k) "
           f"WHERE {where} AND {bill} AND {ai} AND {kind_sql(service, sku)} = 'tokens' AND NOT starts_with(lower(k), 'goog-') "
           f"GROUP BY 1, 2, 3) WHERE coalesce(v, '') <> '' GROUP BY k, v HAVING SUM(n) > 0 ORDER BY SUM(n) DESC LIMIT {MAX_LABELS})")
    key = app_key(backend.scope.tag_keys, backend.virtual)
    near = None
    if key:  # the rest of the bill of each app, to set beside the AI resources that carry its name
        near = (f"WITH b AS (SELECT coalesce({backend._dimension(key)}, '') AS app, {service} AS service, {money} AS n FROM {table} WHERE {where} AND {bill} AND NOT {ai}) "
                f"SELECT app, service, CAST(SUM(n) AS VARCHAR) AS n FROM b WHERE app <> '' GROUP BY 1, 2 HAVING SUM(n) > 0 ORDER BY SUM(b.n) DESC LIMIT {MAX_APPS}")
    with ThreadPoolExecutor(1) as side:
        other = side.submit(backend._execute, "gcp", near, params) if near else None
        rows, evidence = backend._execute("gcp", sql, params * 2)
        found, more = other.result() if other else ([], None)
    part = lambda name: [r for r in rows if r["part"] == name]  # noqa: E731
    whole = lambda text: int(text.split(".")[0])  # noqa: E731
    return {
        "days": [{"day": r["k1"], "kind": k, "idle": False, "n": whole(n)} for r in part("day") for k, _, n in (p.split("|") for p in r["series"].split(","))],
        "agents": [],
        "who": [{"name": r["k1"], "account": r["k2"], "kind": r["k3"], "owner": r["k4"] or "", "n": whole(r["n"]),
                 "series": [[d, whole(n)] for d, n in (p.split("|") for p in r["series"].split(","))]} for r in part("who")],
        "usage": [{"usage": r["k1"], "unit": r["k2"] or "", "model": "", "n": whole(r["n"]), "q": r["m"],
                   "series": [[d, whole(n), q] for d, n, q in (p.split("|") for p in r["series"].split(","))]} for r in part("usage")],
        "services": [{"service": r["k1"], "detail": "", "kind": r["k3"], "meter": r["k4"] or "", "n": whole(r["n"])} for r in part("svc")],
        "labels": [{"key": r["k1"], "value": r["k2"], "n": whole(r["n"]), "series": [[d, whole(n)] for d, n in (p.split("|") for p in r["series"].split(","))]}
                   for r in part("label")],
        "apps": [{"app": r["app"], "service": r["service"], "n": whole(r["n"])} for r in found], "owner_key": owner_key, "app_key": key, "parts": [],
        "evidence": [evidence, *([more] if more else [])], "currency": backend.currency, "cloud": "gcp"}
