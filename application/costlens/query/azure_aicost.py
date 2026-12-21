"""AI costs for Azure: the AI lines of the Azure cost export, in the shape aicost.report reads.

AI is what Optimize for Azure calls AI (azure_optimize.SECTION_RULES): Azure OpenAI, Microsoft Foundry, Azure AI services,
Machine Learning and AI Search. A line is model tokens when its meter says Tokens, AI search when the service is a search
service, and another AI service otherwise. Who is the Azure resource (the AI account or search service) that was charged.

The AWS page also shows agent runtimes paid while idle, CostLens's own model calls and prompt caching. Their evidence (Bedrock
AgentCore runtimes, the CostLens role, AWS token meters) has no Azure line, so those parts are empty here and the page leaves
them out. Amounts are in the bill's currency, in nano-units. Read only.
"""
from __future__ import annotations

from datetime import date, timedelta

from .aicost import MAX_USAGE, MAX_WHO, check_days
from .athena import _literal
from .azure_optimize import SECTION_RULES
from .kpis import owner_tag, team_key
from .model import CostQuery

AI = next(pattern for section, pattern in SECTION_RULES if section == "ai")


def athena_facts(backend, days: int, today: date) -> dict:
    q = CostQuery.from_dict({"start": (today - timedelta(days=check_days(days))).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": None})
    where, params = backend._where(q)
    service, meter = "coalesce(service, '')", "coalesce(meter, '')"
    kind = f"CASE WHEN regexp_like({meter}, '(?i)tokens?') THEN 'tokens' WHEN regexp_like({service}, '(?i)search') THEN 'search' ELSE 'other' END"
    made, tag = owner_tag(backend.virtual), team_key(backend.scope.tag_keys)
    owner_key = "vtag:" + made if made else "tag:" + tag if tag else None
    owner = "''" if not owner_key else f"coalesce({backend._dimension(owner_key)}, '')"
    if made:
        owner = f"CASE WHEN {owner} = {_literal(backend.virtual[made]['default'])} THEN '' ELSE {owner} END"
    who = "coalesce(nullif(resource_name, ''), nullif(regexp_extract(coalesce(resource_id, ''), '[^/]+$'), ''), service)"
    sql = (f"WITH a AS (SELECT substr(day, 1, 10) AS day, subscription_id AS account, {kind} AS kind, {meter} AS usage, coalesce(unit, '') AS unit, {who} AS who, "
           f"{owner} AS owner, SUM({backend._nanos('cost')}) AS n, SUM(coalesce(try_cast(quantity AS DECIMAL(28,10)), 0)) AS q "
           f"FROM {backend._table('azure')} WHERE {where} AND currency = {_literal(backend.currency)} AND regexp_like({service}, {_literal('(?i)' + AI)}) GROUP BY 1, 2, 3, 4, 5, 6, 7), "
           "d AS (SELECT day, kind, SUM(n) AS n FROM a GROUP BY 1, 2), "
           "w AS (SELECT who, account, kind, owner, day, SUM(n) AS n FROM a GROUP BY 1, 2, 3, 4, 5), "
           "u AS (SELECT usage, unit, day, SUM(n) AS n, SUM(q) AS q FROM a WHERE kind = 'tokens' GROUP BY 1, 2, 3) "
           "SELECT 'day' AS part, day AS k1, '' AS k2, '' AS k3, '' AS k4, '' AS n, '' AS m, array_join(array_agg(concat(kind, '|0|', CAST(n AS VARCHAR))), ',') AS series FROM d GROUP BY day "
           f"UNION ALL SELECT * FROM (SELECT 'who', who, account, kind, owner, CAST(SUM(n) AS VARCHAR), '', array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR))), ',') FROM w "
           f"GROUP BY who, account, kind, owner ORDER BY SUM(n) DESC LIMIT {MAX_WHO}) "
           f"UNION ALL SELECT * FROM (SELECT 'usage', usage, unit, '', '', CAST(SUM(n) AS VARCHAR), CAST(SUM(q) AS VARCHAR), "
           f"array_join(array_agg(concat(day, '|', CAST(n AS VARCHAR), '|', CAST(q AS VARCHAR))), ',') FROM u GROUP BY usage, unit ORDER BY SUM(n) DESC LIMIT {MAX_USAGE})")
    rows, evidence = backend._execute("azure", sql, params)
    part = lambda name: [r for r in rows if r["part"] == name]  # noqa: E731
    whole = lambda text: int(text.split(".")[0])  # noqa: E731 - nano-units are whole numbers; some engines write 12.000
    return {
        "days": [{"day": r["k1"], "kind": k, "idle": False, "n": whole(n)} for r in part("day") for k, _, n in (p.split("|") for p in r["series"].split(","))],
        "agents": [],
        "who": [{"name": r["k1"], "account": r["k2"], "kind": r["k3"], "owner": r["k4"] or "", "n": whole(r["n"]),
                 "series": [[d, whole(n)] for d, n in (p.split("|") for p in r["series"].split(","))]} for r in part("who")],
        "usage": [{"usage": r["k1"], "unit": r["k2"] or "", "model": "", "n": whole(r["n"]), "q": r["m"],
                   "series": [[d, whole(n), q] for d, n, q in (p.split("|") for p in r["series"].split(","))]} for r in part("usage")],
        "apps": [], "owner_key": owner_key, "app_key": None, "parts": [], "evidence": [evidence], "currency": backend.currency, "cloud": "azure"}
