"""CostLens's own KPIs for Azure: the daily sums kpis.report reads, from the Azure cost export.

The Azure export is actual cost with no credit lines and no list prices, so cost and billed are the same, and the two KPIs that need
AWS evidence (unused public IP addresses, saved against on-demand prices) are not shown for Azure (kpis.AZURE_HIDDEN). The KPI list
with goals (kpi_tracker) is the AWS Cloud Intelligence KPI Dashboard's and has no Azure version. Amounts in the bill's currency.
"""
from __future__ import annotations

from datetime import date

from .athena import _literal
from .azure_aicost import AI
from .kpis import MEASURES, _window, owner_tag, team_key
from .model import CostQuery


def athena_facts(backend, today: date) -> dict:
    start, end = _window(today)
    if start == end:
        end = date.fromordinal(end.toordinal() + 1)
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None))
    made = owner_tag(backend.virtual)
    key = "vtag:" + made if made else team_key(backend.scope.tag_keys)
    owned = (f"{backend._dimension(key)} <> {_literal(backend.virtual[made]['default'])}" if made else
             f"nullif({backend._dimension('tag:' + key)}, '') IS NOT NULL" if key else "false")
    n = backend._nanos("cost")
    when = {"cost": "true", "billed": "true", "ai": f"regexp_like(coalesce(service, ''), {_literal('(?i)' + AI)})", "used": "true", "tagged": owned}
    sums = ", ".join(f"CAST(coalesce(SUM(CASE WHEN {when[name]} THEN {n} END), 0) AS VARCHAR) AS {name}" if name in when else f"'0' AS {name}" for name in MEASURES)
    rows, evidence = backend._execute("azure", f"SELECT substr(day, 1, 10) AS day, {sums} FROM {backend._table('azure')} WHERE {where} AND currency = {_literal(backend.currency)} "
                                               f"GROUP BY 1 ORDER BY 1 LIMIT 200", params)
    return {"days": [{"day": r["day"], **{m: int(r[m].split(".")[0]) for m in MEASURES}} for r in rows], "tag_key": key, "evidence": [evidence],
            "cloud": "azure", "currency": backend.currency}
