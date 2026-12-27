"""CostLens's own KPIs for Google Cloud: the daily sums kpis.report reads, from the GCP billing export.

Cost is before Google's credits and billed is after them, as on AWS (cost before credits, billed after). The saved-against-list KPI
uses the export's cost at list price, so free tier, sustained use and committed use discounts all count. Unused static IP addresses
are the SKUs Google bills for reserved external addresses that nothing uses. Amounts are in the bill's currency, as nano-units.
"""
from __future__ import annotations

from datetime import date

from .athena import _literal
from .gcp_backend import NET
from .kpis import MEASURES, _window, owner_tag, team_key
from .model import CostQuery

AI = (r"Vertex AI|Gemini|Generative|AI Platform|Document AI|Cloud Vision|Speech|Translat|Natural Language|Dialogflow|Contact Center AI|"
      r"Agent Builder|Discovery Engine|Agent Platform|Agent Engine|Video Intelligence|Recommendations AI|AutoML|Notebooks|Colab Enterprise")  # the AI costs page counts the same lines
IDLE_IP = r"(?i)static ip charge|ip address on standby|unused (external|static) ip"


def athena_facts(backend, today: date) -> dict:
    start, end = _window(today)
    if start == end:
        end = date.fromordinal(end.toordinal() + 1)
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None))
    made = owner_tag(backend.virtual)
    key = "vtag:" + made if made else team_key(backend.scope.tag_keys)
    owned = (f"{backend._dimension(key)} <> {_literal(backend.virtual[made]['default'])}" if made else
             f"nullif({backend._dimension('tag:' + key)}, '') IS NOT NULL" if key else "false")
    gross, net, listed = backend._nanos("cost"), backend._nanos(NET), backend._nanos("nullif(list_cost, '')")
    used = "coalesce(cost_type, '') IN ('', 'regular')"
    amounts = {
        "cost": ("true", gross), "billed": ("true", net),
        "ai": (f"regexp_like(coalesce(service, ''), {_literal('(?i)' + AI)})", gross),
        "used": (used, gross), "tagged": (f"{used} AND {owned}", gross),
        "rate_paid": (f"{used} AND nullif(list_cost, '') IS NOT NULL", net), "rate_list": (f"{used} AND nullif(list_cost, '') IS NOT NULL", listed),
        "idle_ip": (f"regexp_like(coalesce(sku, ''), {_literal(IDLE_IP)})", gross),
    }
    sums = ", ".join(f"CAST(coalesce(SUM(CASE WHEN {amounts[m][0]} THEN {amounts[m][1]} END), 0) AS VARCHAR) AS {m}" if m in amounts else f"'0' AS {m}"
                     for m in MEASURES)
    rows, evidence = backend._execute("gcp", f"SELECT substr(day, 1, 10) AS day, {sums} FROM {backend._table('gcp')} WHERE {where} "
                                             f"AND currency = {_literal(backend.currency)} GROUP BY 1 ORDER BY 1 LIMIT 200", params)
    return {"days": [{"day": r["day"], **{m: int(r[m].split(".")[0]) for m in MEASURES}} for r in rows], "tag_key": key, "evidence": [evidence],
            "cloud": "gcp", "currency": backend.currency}
