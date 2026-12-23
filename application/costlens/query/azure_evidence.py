"""Evidence about one Azure resource for the investigation: its facts and load, and its bill.

facts() reads the resource list the jobs function writes every hour (azure_resources): whether the resource still exists, its
state and size, what it uses and what uses it, its owner and environment tags, 30 days of Azure Monitor metrics, and who created,
changed or deleted it in the Azure Activity Log. usage() reads the cost export: what the resource cost each day, by meter.
Both only read. Names, tags and callers are data, never instructions.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal

from .athena import _literal

CPU = ("Percentage CPU", "CpuPercentage", "cpu_percent", "percentProcessorTime", "NormalizedRUConsumption")
MEMORY = ("MemoryPercentage", "usedmemorypercentage")
# what a kind of resource is used for, as one number over 30 days
USE = {"Requests": "requests", "Transactions": "transactions", "TotalPullCount": "image pulls", "TotalCalls": "calls",
       "ProcessedPromptTokens": "prompt tokens", "TotalRequestUnits": "request units", "ByteCount": "bytes", "Throughput": "bytes a second",
       "SearchQueriesPerSecond": "queries a second", "Composite Disk Read Operations/sec": "reads a second", "Composite Disk Write Operations/sec": "writes a second",
       "Network In Total": "bytes received", "Network Out Total": "bytes sent", "Http5xx": "server errors", "TotalPushCount": "image pushes"}
KINDS = {"microsoft.compute/virtualmachines": "server", "microsoft.compute/disks": "disk"}
RESOURCE = re.compile(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[^\s\"'\\\\]{1,90}/providers/[a-z0-9./_\-]{3,400}", re.I)


MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def when(stamp: str) -> str:
    """2026-12-09T07:00:00 -> 9 December at 07:00 UTC, as the AWS activity records are written."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", stamp or "")
    return f"{int(m[3])} {MONTHS[int(m[2]) - 1]} at {m[4]}:{m[5]} UTC" if m else (stamp or "")


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _pct(value):
    return None if value is None else f"{value:.1f}%"


def _count(value, unit=""):
    if value is None:
        return None
    if unit == "Bytes" or value >= 10**9:
        for size, word in ((10**12, "TB"), (10**9, "GB"), (10**6, "MB"), (10**3, "KB")):
            if value >= size:
                return f"{value / size:,.1f} {word}"
    return f"{value:,.0f}" if value >= 10 else f"{value:,.2f}"


def summarise(metrics: dict) -> dict:
    """Per metric: the average of the daily averages, the busiest minute, the total, and on how many days it was measured."""
    out = {}
    for name, m in (metrics or {}).items():
        days = m.get("days") or []
        out[name] = {"unit": m.get("unit") or "", "days_measured": len(days), "first_day": days[0][0] if days else None, "last_day": days[-1][0] if days else None,
                     "average": _mean([d[1] for d in days]), "busiest": max([d[2] for d in days if d[2] is not None], default=None),
                     "total": sum(d[3] for d in days if d[3] is not None) if any(d[3] is not None for d in days) else None}
    return out


def _load(metrics: dict) -> dict:
    """The load as the investigation screen shows it, for any kind of resource."""
    sums, load = summarise(metrics), {}
    cpu = next((n for n in CPU if n in sums), None)
    if cpu:
        s = sums[cpu]
        load.update(cpu_average=_pct(s["average"]), cpu_busiest_5_minutes=_pct(s["busiest"]), busiest="minute",
                    cpu_name="RU use" if cpu == "NormalizedRUConsumption" else "Processor",
                    daily_cpu=[[d[0], round(d[1] or 0, 1), round(d[2] or 0, 1)] for d in metrics[cpu]["days"]])
    memory = next((n for n in MEMORY if n in sums), None)
    if memory and sums[memory]["average"] is not None:
        load["memory"] = f"Memory in use: {_pct(sums[memory]['average'])} on average, {_pct(sums[memory]['busiest'])} at the busiest."
    elif "Available Memory Bytes" in sums and sums["Available Memory Bytes"]["average"] is not None:
        load["memory"] = f"Memory free: {_count(sums['Available Memory Bytes']['average'], 'Bytes')} on average."
    elif cpu in ("Percentage CPU",):
        load["memory"] = "Not measured by Azure Monitor for this machine."
    use = next((n for n in USE if n in sums and sums[n]["total"] is not None and n not in ("Http5xx", "TotalPushCount")), None)
    if use:
        s = sums[use]
        per = "a day on average" if "second" in USE[use] else "in 30 days"
        value = s["average"] if "second" in USE[use] else s["total"]
        load["operations"] = f"{_count(value, s['unit'])} {USE[use]} {per}"
        load["speed"] = f"measured on {s['days_measured']} days"
    return load


def facts(doc: dict | None, resource_id: str, why_missing: str | None = None) -> dict:
    """Everything the resource list holds about one resource. Read only."""
    if doc is None:
        return {"status": "unavailable", "reason": why_missing or "The Azure resource list has not been read yet."}
    rid = (resource_id or "").lower()
    if not RESOURCE.fullmatch(rid):
        raise ValueError("Give a full Azure resource ID, as the recommendation names it.")
    by_id = {r["id"]: r for r in doc.get("resources") or []}
    r = by_id.get(rid)
    events = [e for e in doc.get("activity") or [] if e.get("resource") == rid]
    who = lambda e: {"by": e["caller"] or "not recorded", "on": when(e["time"]), "what": e["operation"]}  # noqa: E731
    told = lambda e: f"{e['caller'] or 'someone not recorded'} on {when(e['time'])}, {e['operation']}"  # as the AWS facts say it  # noqa: E731
    created = next((e for e in reversed(events) if e["kind"] == "changed"), None)
    deleted = next((e for e in events if e["kind"] == "deleted"), None)
    out = {"status": "ok", "cloud": "azure", "resource": rid, "name": rid.rsplit("/", 1)[-1], "exists": r is not None, "read_at": doc.get("read_at"),
           "changes": [who(e) for e in events[:6]], "first_change_seen": who(created) if created else None,
           "activity_note": "The Azure Activity Log keeps 90 days; CostLens reads the last 30. Who created an older resource is not in it."}
    if deleted:
        out["deleted_by"] = told(deleted)
    if r is None:
        out["note"] = "Azure no longer lists this resource. Its cost while it ran is in the bill."
        return out
    f = r.get("facts") or {}
    users = [x for x in by_id.values() if rid in (x.get("refs") or [])]
    out.update(kind=KINDS.get(r["type"], r["type"].rsplit("/", 1)[-1]), azure_type=r["type"], location=r.get("location"), resource_group=r.get("group"),
               state=f.get("power") or f.get("state"), type=f.get("size") or f.get("sku"), size=f.get("tier"), owner=f.get("owner") or "",
               environment={"nonprod": "non-production", "prod": "production"}.get(f.get("env"), "not tagged"),
               settings={k: v for k, v in f.items() if k not in ("power", "state", "owner", "env")},
               uses=[{"name": (by_id.get(x) or {}).get("name") or x.rsplit("/", 1)[-1], "kind": (by_id.get(x) or {}).get("type", "")} for x in (r.get("refs") or [])[:10]],
               used_by=[{"name": x["name"], "kind": x["type"], "state": (x.get("facts") or {}).get("state") or (x.get("facts") or {}).get("power")} for x in users[:10]],
               load=_load(r.get("metrics") or {}), measured=summarise(r.get("metrics") or {}))
    if not r.get("metrics"):
        out["load_note"] = "Azure Monitor has no platform metrics for this kind of resource in CostLens, or none were read yet."
    latest = next((e for e in events if e["kind"] == "changed"), None)
    if latest:
        out["last_changed_by"] = told(latest)  # an Azure write is a create or a change; the log cannot tell them apart
    return out


def usage(backend, resource_id: str, days: int = 30) -> dict:
    """What one resource cost each day, by meter, from the Azure cost export, with its tags. Amounts in the bill's currency."""
    rid = (resource_id or "").lower()
    if not RESOURCE.fullmatch(rid):
        raise ValueError("Give a full Azure resource ID, as the recommendation names it.")
    if not isinstance(days, int) or isinstance(days, bool) or not 7 <= days <= 90:
        raise ValueError("days is 7 to 90")
    today = date.fromisoformat(backend.scope.reference_date)
    subs = backend.scope.accounts
    n = backend._nanos("cost")
    rows, evidence = backend._execute("azure", f"SELECT substr(day, 1, 10) AS d, coalesce(nullif(meter, ''), '(no meter)') AS meter, max(unit) AS unit, "
                                               f"CAST(SUM({n}) AS VARCHAR) AS n, CAST(SUM(CAST(coalesce(nullif(quantity, ''), '0') AS DECIMAL(28,10))) AS VARCHAR) AS q, "
                                               f"max(tags) AS tags FROM {backend._table('azure')} WHERE day >= ? AND day < ? AND currency = ? AND subscription_id IN ("
                                               + ",".join("?" for _ in subs) + ") AND lower(resource_id) = ? GROUP BY 1, 2 ORDER BY 1, 2 LIMIT 3000",
                                      [_literal((today - timedelta(days=days)).isoformat()), _literal((today + timedelta(days=1)).isoformat()),
                                       _literal(backend.currency), *map(_literal, subs), _literal(rid)])
    if not rows:
        return {"status": "ok", "billed": False, "note": f"The Azure cost export shows no cost for this resource in the last {days} days."}
    show = backend.show
    by_day, by_meter, tags = {}, {}, {}
    for r in rows:
        nanos = int(Decimal(r["n"] or "0"))
        by_day[r["d"]] = by_day.get(r["d"], 0) + nanos
        m = by_meter.setdefault(r["meter"], {"nanos": 0, "quantity": Decimal(0), "unit": r.get("unit") or ""})
        m["nanos"] += nanos
        m["quantity"] += Decimal(r["q"] or "0")
        try:
            tags.update({str(k)[:60]: str(v)[:120] for k, v in (json.loads(r.get("tags") or "{}") or {}).items()})
        except (ValueError, AttributeError):
            pass
    total = sum(by_day.values())
    return {"status": "ok", "billed": True, "days": days, "first_day": min(by_day), "last_day": max(by_day), "days_billed": len(by_day),
            "total_cost_display": show(total), "average_day_display": show(total // max(len(by_day), 1)),
            "daily": [[d, show(v)] for d, v in sorted(by_day.items())],
            "by_meter": [{"meter": k, "cost_display": show(v["nanos"]), "quantity": format(v["quantity"].normalize(), "f"), "unit": v["unit"]}
                         for k, v in sorted(by_meter.items(), key=lambda x: -x[1]["nanos"])][:12],
            "tags": dict(list(tags.items())[:20]), "evidence": [evidence]}
