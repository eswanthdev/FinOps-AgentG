"""Conserving allocation and business unit costs; money never uses floats."""
import csv
import io
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from . import storage


def number(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal('1e24') or result.as_tuple().exponent < -12:
            raise ValueError("Values must be finite and nonnegative.")
        return result
    except InvalidOperation as exc:
        raise ValueError("Enter a decimal value.") from exc


def period(start, end):
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if not a < b or (b-a).days > 400:
        raise ValueError("Choose an exclusive end date within 400 days of the start.")
    return a, b


def validate_rules(raw):
    if not isinstance(raw, list) or len(raw) > 100:
        raise ValueError("Supply up to 100 ordered allocation rules.")
    for rule in raw:
        if not isinstance(rule, dict) or set(rule) - {"account_id", "tags", "team", "application", "shares", "metric"}:
            raise ValueError("Invalid allocation rule.")
        if not rule.get("account_id") and not rule.get("tags"):
            raise ValueError("Every rule needs account or tag criteria.")
        if not isinstance(rule.get("tags", {}), dict):
            raise ValueError("Tag criteria must be an object.")
        choices = sum(bool(rule.get(k)) for k in ("team", "shares", "metric"))
        if choices != 1:
            raise ValueError("Choose one team, fixed shares, or a business metric for each rule.")
        if rule.get("shares"):
            if not isinstance(rule["shares"], dict) or not rule["shares"] or len(rule["shares"]) > 100:
                raise ValueError("Supply named team shares.")
            if sum(number(v) for v in rule["shares"].values()) != 100:
                raise ValueError("Fixed shares must total exactly 100 percent.")
    return raw


def split(amount, weights):
    """Largest remainders, including negative credits; exact conservation."""
    weights = {k: Fraction(number(v)) for k, v in weights.items() if number(v) > 0}
    if not weights:
        return {"Unallocated": amount}
    total = sum(weights.values())
    absolute = abs(amount)
    ideals = {k: absolute*v/total for k, v in weights.items()}
    values = {k: int(v) for k, v in ideals.items()}
    for k in sorted(values, key=lambda k: (-(ideals[k]-values[k]), k))[:absolute-sum(values.values())]:
        values[k] += 1
    return {k: v if amount >= 0 else -v for k, v in values.items()}


def import_metrics(conn, context, csv_text):
    context.require("admin")
    if not isinstance(csv_text, str) or len(csv_text) > 1_000_000:
        raise ValueError("Metrics CSV must be at most 1 MB.")
    reader = csv.DictReader(io.StringIO(csv_text), strict=True)
    fields = {"metric", "team", "start", "end", "value", "unit"}
    if set(reader.fieldnames or []) != fields or len(reader.fieldnames or []) != len(fields):
        raise ValueError("CSV columns: metric,team,start,end,value,unit.")
    pending, seen = [], set()
    for row in reader:
        if None in row or len(pending) >= 10000 or any(not isinstance(row[k], str) or len(row[k]) > 128 for k in fields):
            raise ValueError("Invalid or oversized metric delivery.")
        period(row["start"], row["end"])
        if not row["metric"] or not row["team"] or not row["unit"]:
            raise ValueError("Metric, team and unit are required.")
        row["value"] = str(number(row["value"]))
        identity = storage.digest([row[k] for k in ("metric", "team", "start", "end")])[:32]
        if identity in seen:
            raise ValueError("Duplicate metric interval in this delivery.")
        seen.add(identity)
        for _, prior in pending:
            if prior["metric"] == row["metric"] and prior["team"] == row["team"] and row["start"] < prior["end"] and row["end"] > prior["start"]:
                raise ValueError("Metric intervals must not overlap within one delivery.")
        for existing in storage.objects(conn, "business_metric", context):
            if existing["id"] != identity and existing["metric"] == row["metric"] and existing["team"] == row["team"]:
                if row["start"] < existing["end"] and row["end"] > existing["start"]:
                    raise ValueError("Metric intervals must not overlap.")
        pending.append((identity, row))
    for identity, row in pending:
        old = storage.get(conn, "business_metric", identity)
        storage.put(conn, "business_metric", identity, row, context.user_id, old["version"] if old else 0)
    return {"imported": len(pending)}


def metrics_for(conn, context, name, start, end):
    selected = [m for m in storage.objects(conn, "business_metric", context)
                if m["metric"] == name and m["start"] >= start and m["end"] <= end]
    teams = {}
    for m in selected:
        teams.setdefault(m["team"], []).append(m)
    values = {}
    for team, rows in teams.items():
        rows.sort(key=lambda r: r["start"])
        cursor, value, units = start, Decimal(0), set()
        for row in rows:
            if row["start"] != cursor:
                break
            cursor = row["end"]
            value += number(row["value"])
            units.add(row["unit"])
        if cursor == end and len(units) == 1:
            values[team] = {"value": value, "unit": next(iter(units))}
    return values


def allocate(conn, context, rows, start, end, metric=""):
    period(start, end)
    config = storage.get(conn, "allocation", "current") or {"rules": [], "version": 0}
    rules = validate_rules(config["rules"])
    totals, source_total = {}, 0
    for row in rows:
        context.check(row)
        amount = row["cost_nanos"]
        if type(amount) is not int:
            raise ValueError("Allocation needs complete exact cost evidence.")
        source_total += amount
        weights, application = {"Unallocated": 1}, "Unallocated"
        for rule in rules:
            if rule.get("account_id") and rule["account_id"] != row["account_id"]:
                continue
            if any(row.get("tags", {}).get(k) != v for k, v in rule.get("tags", {}).items()):
                continue
            application = rule.get("application", "Unallocated")
            if rule.get("team"):
                weights = {rule["team"]: 1}
            elif rule.get("shares"):
                weights = rule["shares"]
            else:
                weights = {t: v["value"] for t, v in metrics_for(conn, context, rule["metric"], start, end).items()}
            break
        for team, value in split(amount, weights).items():
            totals[(team, application)] = totals.get((team, application), 0) + value
    volumes = metrics_for(conn, context, metric, start, end) if metric else {}
    team_costs = {}
    for (team, app), amount in totals.items():
        team_costs[team] = team_costs.get(team, 0) + amount
    unit_costs = []
    for team, amount in sorted(team_costs.items()):
        volume = volumes.get(team)
        unit_costs.append(dict(team=team, cost_nanos=amount, metric=metric,
                              volume=str(volume["value"]) if volume else None,
                              unit=volume["unit"] if volume else None,
                              cost_per_unit_usd=str(Decimal(amount)/Decimal(1_000_000_000)/volume["value"])
                              if volume and volume["value"] > 0 else None))
    assert sum(totals.values()) == source_total
    return dict(start=start, end=end, total_nanos=source_total, allocation_version=config["version"],
                rows=[dict(team=t, application=a, cost_nanos=v) for (t, a), v in sorted(totals.items())],
                unit_costs=unit_costs)


def local_cost_rows(conn, start, end, context):
    result = []
    for row in conn.execute("SELECT account_id,resource_id,resource_tags,amortized_nanos FROM line_items WHERE usage_date>=? AND usage_date<?", (start, end)):
        if not context.permits(row["account_id"]):
            continue
        if row["amortized_nanos"] is None:
            raise ValueError("Some billing rows cannot be amortized; allocation is unavailable.")
        result.append(dict(account_id=row["account_id"], resource_id=row["resource_id"],
                           tags=json.loads(row["resource_tags"]), cost_nanos=row["amortized_nanos"]))
    return result
