"""Reading the Azure Monitor figures the hourly resource read keeps (azure_resources.metrics): [day, average, busiest minute, total]."""
from __future__ import annotations

from datetime import date, timedelta


def days(resource: dict, name: str) -> list:
    return ((resource.get("metrics") or {}).get(name) or {}).get("days") or []


def measured(resource: dict, name: str) -> int:
    """On how many days the metric has a value."""
    return len(days(resource, name))


def total(resource: dict, name: str, since: date | None = None) -> float | None:
    """The sum of the daily totals (from a day on), or None when the metric was not read."""
    rows = [d for d in days(resource, name) if since is None or d[0] >= since.isoformat()]
    return sum(d[3] or 0 for d in rows) if rows else None


def average(resource: dict, name: str, since: date | None = None) -> float | None:
    rows = [d[1] for d in days(resource, name) if d[1] is not None and (since is None or d[0] >= since.isoformat())]
    return sum(rows) / len(rows) if rows else None


def busiest(resource: dict, name: str, since: date | None = None) -> float | None:
    rows = [d[2] for d in days(resource, name) if d[2] is not None and (since is None or d[0] >= since.isoformat())]
    return max(rows) if rows else None


def last_used(resource: dict, name: str) -> str | None:
    """The last day on which the metric's total was above zero."""
    return next((d[0] for d in reversed(days(resource, name)) if (d[3] or 0) > 0), None)


def since(today: date, n: int) -> date:
    return today - timedelta(days=n)
