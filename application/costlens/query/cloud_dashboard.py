"""Translate scoped Athena aggregates into the existing dashboard contract."""
from __future__ import annotations

from datetime import date, timedelta

from ..money import nanos_to_cents_str, pct_change, shares
from .athena import _literal
from .model import CostQuery, QueryError, dimension_label


def cents(value):
    result = int(nanos_to_cents_str(value).replace(".", ""))
    if abs(result) > 9_007_199_254_740_991:
        raise QueryError("chart values exceed the exact browser integer range")
    return result


def account_names(backend):
    return {account: backend.scope.account_names.get(account, account) for account in backend.scope.accounts}


def coverage_from_days(q, days, evidence):
    periods = []
    cursor = q.start.replace(day=1)
    while cursor < q.end:
        period = cursor.isoformat()[:7]
        dates = [day for day in days if day.startswith(period)]
        periods.append({"period": period, "status": "observed" if dates else "missing", "revisions_applied": None,
                        "execution_id": evidence["query_execution_id"] if dates else None, "export_timestamp": None,
                        "data_through": max(dates) if dates else None})
        cursor = date(cursor.year + (cursor.month == 12), 1 if cursor.month == 12 else cursor.month + 1, 1)
    return {"periods": periods, "has_data": bool(days), "data_through": max(days) if days else None,
            "notes": ["Live Athena query.", "Billing finality is unknown. Unobserved days are not filled with zero."]}


def dashboard(backend, raw):
    q = CostQuery.from_dict(raw)
    names = account_names(backend)
    blank = None if not q.group_by or q.group_by.startswith("tag:") else f"(no {dimension_label(q.group_by).lower()})"

    def label(key):
        """Cost without a value for a split, such as a global service without a Region, is not missing a tag."""
        return names.get(key, key) if q.group_by == "account" else blank if blank and key == "(untagged)" else key
    rows, evidence = backend._aggregate(q)
    days = sorted({day for row in rows for day in row["days"]})
    cov = coverage_from_days(q, days, evidence)
    if not rows or not days:
        return {"status": "insufficient_data", "query": q.to_dict(), "reason": "No observed billing data in this scope and range.", "coverage": cov}
    metric = q.metric_label
    group = dimension_label(q.group_by) if q.group_by else None
    title = metric + (" by " + group.lower() if group else "")
    total = sum(row["nanos"] for row in rows)
    calculation = {"formula": f"Athena sums exact row-level half-even nano-{backend.currency} values. Groups outside top N are combined into Other.",
        "sql_template": "Typed, scoped Athena SELECT (no user SQL).", "parameters": [], "groups_found": len({r["key"] for r in rows}),
        "sources": [{"billing_period": "selected range", "execution_id": evidence["query_execution_id"],
                     "export_timestamp": None, "status": "observed", "data_through": max(days)}]}
    result = {"status": "ok", "query": q.to_dict(), "title": title, "metric_label": metric, "group_label": group,
              "coverage": cov, "warnings": list(cov["notes"]), "calculation": calculation, "backend": "cloud",
              "athena_evidence": [evidence]}
    if q.kind == "variance":
        before_q = CostQuery.from_dict({**q.to_dict(), "kind": "explore", "start": q.compare_start.isoformat(), "end": q.compare_end.isoformat()})
        before, before_evidence = backend._aggregate(before_q)
        before_days = sorted({day for row in before for day in row["days"]})
        if not before_days:
            return {"status": "insufficient_data", "query": q.to_dict(), "coverage": cov, "reason": "There is no bill for the period before this one, so there is nothing to compare yet."}
        bases, currents = {}, {}
        for row in before:
            bases[row["key"]] = bases.get(row["key"], 0) + row["nanos"]
        for row in rows:
            currents[row["key"]] = currents.get(row["key"], 0) + row["nanos"]
        keys = sorted(set(bases) | set(currents), key=lambda key: (key == "Other", -abs(currents.get(key, 0)-bases.get(key, 0)), key))
        keep = keys[:q.top_n]
        combined = [(key, bases.get(key, 0), currents.get(key, 0)) for key in keep]
        if len(keys) > q.top_n:
            combined.append(("Other", sum(bases.get(key, 0) for key in keys[q.top_n:]), sum(currents.get(key, 0) for key in keys[q.top_n:])))
        shown = []
        for key, base, current in combined:
            shown.append({"key": key, "name": label(key), "base": nanos_to_cents_str(base), "current": nanos_to_cents_str(current),
                          "base_display": backend.show(base), "current_display": backend.show(current), "delta_display": backend.show(current-base),
                          "base_cents": cents(base), "current_cents": cents(current), "delta_cents": cents(current-base),
                          "change_pct": pct_change(current,base), "other_count": len(keys)-q.top_n if key == "Other" else None})
        base = sum(r["nanos"] for r in before)
        period = lambda dates, value: {"label": dates[0]+" to "+dates[-1], "days": len(dates), "total": nanos_to_cents_str(value),
                                       "total_display": backend.show(value), "per_day_display": backend.show(value//len(dates))}
        result.update(kind="variance", chart="diverging", baseline=period(before_days,base), current=period(days,total),
                      delta_display=("+" if total>=base else "")+backend.show(total-base), delta_pct=pct_change(total,base), rows=shown,
                      drivers={"groups":[],"increases":[],"decreases":[]}, baseline_coverage=coverage_from_days(before_q,before_days,before_evidence),
                      summary=f"{metric} changed from {backend.show(base)} to {backend.show(total)}.")
        result["warnings"].append("Resource-level variance drivers are not queried by this chart. Compare per-day values for unequal windows.")
        result["athena_evidence"].append(before_evidence)
        calculation.update(baseline_window=[before_q.start.isoformat(),before_q.end.isoformat()],current_window=[q.start.isoformat(),q.end.isoformat()])
        return result
    totals = {}
    for row in rows:
        totals[row["key"]] = totals.get(row["key"], 0)+row["nanos"]
    keep = sorted((key for key in totals if key != "Other"),key=lambda key:(-totals[key],key))[:q.top_n]
    extra = len(totals)>len(keep)
    cells = {}
    for row in rows:
        key = row["key"] if row["key"] in keep else "Other"
        bucket = "total" if row["bucket"] == "Total" else row["bucket"]
        cells[(bucket,key)] = cells.get((bucket,key),0)+row["nanos"]
    buckets = sorted({key[0] for key in cells})
    series = []
    for key in keep+(["Other"] if extra else []):
        values = [cells.get((bucket,key),0) for bucket in buckets]
        value = sum(values)
        series.append({"key":key,"name":label(key),"values_cents":[cents(v) for v in values],"total":nanos_to_cents_str(value),
                       "total_display":backend.show(value),"share_pct":None,"other_count":len(totals)-q.top_n if key=="Other" else None})
    for entry, share in zip(series, shares([sum(cells.get((bucket, entry["key"]), 0) for bucket in buckets) for entry in series], total)):
        entry["share_pct"] = share
    chart = q.chart if q.chart != "auto" else ("hbar" if q.granularity=="total" and q.group_by else "table" if q.granularity=="total" else "stacked" if q.group_by else "line")
    daily = [sum(cells.get((bucket, key), 0) for key in keep + (["Other"] if extra else [])) for bucket in buckets]
    result.update(kind="explore",chart=chart,buckets=buckets,series=series,
                  bucket_totals_cents=[cents(v) for v in daily], bucket_totals_nanos=[str(v) for v in daily],
                  total=nanos_to_cents_str(total),total_display=backend.show(total),days_with_data=len(days),daily_average_display=backend.show(total//len(days)),
                  effective_start=days[0],effective_end=(date.fromisoformat(days[-1])+timedelta(days=1)).isoformat(),
                  range_label=days[0]+" to "+days[-1],comparison=None,comparison_note="Previous-period comparison was not requested.",
                  summary=f"{metric} for {days[0]} to {days[-1]}: {backend.show(total)}.")
    return result


def dimensions(backend):
    # Filter values come from the latest ~3 billing months, ranked by spend, so the scan stays bounded.
    ref = date.fromisoformat(backend.scope.reference_date)
    start = (ref.replace(day=1) - timedelta(days=62)).replace(day=1)
    q = CostQuery.from_dict({"start": start.isoformat(), "end": (ref + timedelta(days=1)).isoformat(), "group_by": None})
    where, where_params = backend._where(q)
    base = backend.dimension_names()
    names_list = (*base, *("tag:"+key for key in backend.scope.tag_keys))
    per_dimension = max(1, backend.scope.max_rows // len(names_list) - 1)
    selections = []
    params = []
    cost = backend._cost(q)
    for dimension in names_list:
        expr = backend._dimension(dimension)
        selections.append(f"SELECT {_literal(dimension)} AS dimension, {expr} AS value, sum({backend._nanos(cost)}) AS cost "
                          f"FROM {backend._table(backend.source)} WHERE {where} GROUP BY 2")
        params.extend(where_params)
    sql = ("SELECT dimension, value FROM (SELECT dimension, value, row_number() OVER (PARTITION BY dimension ORDER BY cost DESC, value) AS rn "
           "FROM (" + " UNION ALL ".join(selections) + f")) WHERE rn <= {per_dimension} AND value IS NOT NULL AND value <> '' "
           f"ORDER BY 1,2 LIMIT {backend.scope.max_rows+1}")
    rows,_ = backend._execute(backend.source,sql,params)
    result = {key:[] for key in base}
    result["tags"] = {}
    names = account_names(backend)
    for row in rows:
        if row["dimension"].startswith("tag:"):
            result["tags"].setdefault(row["dimension"][4:],[]).append(row["value"])
        else:
            result[row["dimension"]].append({"value":row["value"],"label":names.get(row["value"],row["value"]) if row["dimension"]=="account" else row["value"]})
    return result


def status(backend):
    ref = date.fromisoformat(backend.scope.reference_date)
    start = (ref-timedelta(days=120)).replace(day=1)
    raw = backend.coverage(start.isoformat(),ref.isoformat())
    days = sorted({day for p in raw["periods"] for day in (p["first_day"],p["data_through"])})
    evidence = raw["evidence"][0]
    cov = coverage_from_days(CostQuery(start=start,end=ref),days,evidence)
    by_period = {p["period"]:p for p in raw["periods"]}
    deliveries = []
    for period in cov["periods"]:
        if period["period"] in by_period:
            deliveries.append({"billing_period":period["period"],"execution_id":evidence["query_execution_id"],"export_timestamp":None,
                               "status":"observed","row_count":int(by_period[period["period"]]["rows"]),"detail":"Queried live from S3 through scoped Athena; export finality is unknown."})
    names = account_names(backend)
    labels = {"cur": ("cur2", "CUR 2.0 billing", "Billing line items"),
              "cost-optimization-hub": ("coh", "Cost Optimization Hub", "Deduplicated savings recommendations"),
              "storage-lens": ("storage_lens", "S3 Storage Lens", "Storage usage evidence"),
              "trusted-advisor": ("trusted_advisor", "Trusted Advisor", "Best-practice checks"),
              "savings-plans": ("savings_plans", "Savings Plans", "Commitment recommendations"),
              "opportunities": ("opportunities", "Common opportunities", "Deduplicated opportunity table"),
              "azure": ("azure_cost", "Azure cost export", "Daily actual cost and usage from Azure Cost Management" if backend.source == "azure"
                        else "Azure billing, shown only in the Azure workspace"),
              "gcp": ("gcp_cost", "Google Cloud billing export", "Daily cost and credits from the Cloud Billing export in BigQuery" if backend.source == "gcp"
                      else "Google Cloud billing, shown only in the GCP workspace")}
    for source in backend.scope.tables:
        if source.startswith("compute-optimizer-"):
            kind = source.rsplit("-", 1)[1]
            labels[source] = ("compute_optimizer_" + kind, f"Compute Optimizer ({kind.upper() if len(kind) <= 3 else kind.title()})", "Rightsizing recommendations")
    sources = [{"key":labels[source][0],"name":labels[source][1],"purpose":labels[source][2],"state":"connected",
                "detail":"Registered Athena source: "+backend.scope.tables[source]} for source in backend.sources() if source in labels]  # a source added later must not take status down
    if backend.source == "cur" and "storage-lens" not in backend.scope.tables:
        sources.append({"key":"storage_lens","name":"S3 Storage Lens","purpose":"Storage usage evidence","state":"not_connected","detail":"Storage Lens export is not registered"})
    if backend.source == "azure":
        permissions = {"azure_access": "scoped_read", "detail": "CostLens copies the Azure cost export into its data lake with a read-only Azure identity. "
                                                               "Charts and the agent read that copy through the scoped Athena workgroup. Nothing is written to Azure."}
    elif backend.source == "gcp":
        permissions = {"gcp_access": "scoped_read", "detail": "CostLens copies the Cloud Billing export from BigQuery into its data lake with a read-only "
                                                             "Google service account. Charts read that copy through the scoped Athena workgroup. Nothing is written to Google Cloud."}
    else:
        permissions = {"aws_access":"scoped_read","detail":"Charts and the agent query S3 only through the scoped Athena workgroup and registered Glue tables. The app cannot write source buckets."}
    return {"backend":"cloud","data_mode":"cloud",
            "reference_date":ref.isoformat(),"data_from":days[0] if days else None,"data_through":cov["data_through"],"lag_days":(ref-date.fromisoformat(cov["data_through"])).days if days else None,
            "freshness":"snapshot","accounts":[{"id":key,"name":value} for key,value in names.items()],"coverage":cov,"sources":sources,
            "deliveries":deliveries,"delivery_issues":[],"permissions":permissions,"cloud":{"azure":"azure","gcp":"gcp"}.get(backend.source,"aws"),"currency":backend.currency}
