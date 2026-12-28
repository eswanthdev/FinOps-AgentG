"""Cost anomalies in the Azure workspace, found by CostLens in the Azure cost export.

The method is the one in anomalies.py, used for local AWS bills (decided by the owner on 23 December 2026; Azure's own anomaly alerts
need a Cost Management-supported offer and a write role):
  * Monitor: the whole bill by service. One daily series per subscription and service, in the bill's currency, in whole nanos.
  * Expected cost of a day: the median of the 14 days with data before it. Spread: 1.4826 x the median absolute deviation.
  * A day is anomalous when its cost is above expected by at least 3 x the spread, 20% of expected, and the minimum
    (850 rupees, the same as AWS's $10; in another currency, $10 at a fixed rate). Only increases count.
  * Consecutive anomalous days are one finding: 3 or more days is sustained, fewer a spike.
  * Yesterday and today are not judged: Azure fills a day in over 24 to 72 hours, so they would look low.
Drivers: meter, resource and resource group on the first day against the baseline's daily average, with the change the Activity
Log shows on the top resource and its owner tag. Nothing is changed in Azure.

Cost monitors beyond the built-in one, as AWS Cost Anomaly Detection has them (owner's request, 28 December 2026): by subscription or
project (AWS: linked accounts), by tag or label (cost allocation tags) or by CostLens business group (cost categories). A managed monitor
watches each value on its own; a custom one adds up up to ten chosen values (one business group value), as AWS allows. Each is judged by
the same rule. AWS keeps one services monitor, so the built-in one stays the only monitor by service.

The hourly jobs step (find, keep, notify) writes the findings to the state database; the page reads them from there.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from .anomalies import BASELINE_DAYS, MIN_REL, SIGMA, events

CLOUD = "azure"
MONITOR = "Whole bill by service"
HISTORY_DAYS = 120  # how far back the daily series are read
ARRIVING_DAYS = 2  # yesterday and today
KEEP_DAYS = 90  # findings that ended longer ago are not kept
NEWS_DAYS = 7  # an alert emails findings that ended within this many days, so a new alert does not mail old history
MAX_FINDINGS, MAX_DRIVERS = 50, 6
# The minimum extra cost a day, in the bill's currency: $10 at a fixed rate (the owner chose 850 rupees on 23 December 2026).
MINIMUM = {"USD": 10, "INR": 850, "EUR": 10, "GBP": 8, "AUD": 15, "CAD": 14, "SGD": 13, "JPY": 1500, "CHF": 9, "SEK": 100, "NOK": 100,
           "DKK": 70, "NZD": 17, "ZAR": 180, "BRL": 55, "AED": 37, "SAR": 38, "HKD": 78, "KRW": 14000, "MXN": 200, "IDR": 160000}
FEEDBACK = {"yes": "An anomaly", "no": "Not an anomaly", "planned": "Planned activity"}
CLOSED = ("no", "planned")
FREQUENCIES = ("immediate", "daily")
DAILY_HOUR = 3  # UTC, 08:30 in India: when the one email a day goes out
OWNER_TAGS = ("owner", "createdby", "created_by", "team", "contact")
EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}")
META_KEY = "azure_anomalies_run"
DEFAULT = "default"  # the built-in monitor's id
MAX_MONITORS = 10  # monitors made in one workspace, besides the built-in one
MAX_VALUES = 10  # values of a custom monitor, as AWS allows; a business group (cost category) takes one
MAX_MONITOR_FINDINGS = 10  # explained per monitor, besides the built-in one's
DIMENSIONS = ("account", "tag", "vtag")
# The same method serves the Google Cloud workspace (gcp_anomalies): its own table, words, findings, alerts and minimum. The owner chose
# 10 rupees a day as Google Cloud's minimum (24 December 2026); in another currency, the Azure minimum applies.
PROFILES = {
    "azure": {"cloud": "azure", "name": "Azure", "table": "azure", "meta": META_KEY, "minimum": MINIMUM, "account": "subscription",
              "export": "the Azure cost export", "group": lambda d: d("resource_group"), "tags": "tags", "tag": "tag"},
    "gcp": {"cloud": "gcp", "name": "Google Cloud", "table": "gcp", "meta": "gcp_anomalies_run", "minimum": {**MINIMUM, "INR": 10}, "account": "project",
            "export": "the Cloud Billing export", "group": lambda d: "''", "tags": "labels", "tag": "label"},
}
_CURRENT = contextvars.ContextVar("anomaly_cloud", default="azure")


def _p() -> dict:
    return PROFILES[_CURRENT.get()]


@contextmanager
def using(cloud: str):
    """Run the functions below for one cloud's workspace."""
    token = _CURRENT.set(cloud)
    try:
        yield
    finally:
        _CURRENT.reset(token)


class AlertError(ValueError):
    pass


def minimum_nanos(currency: str) -> int:
    return int(_p()["minimum"].get(currency, 10)) * 1_000_000_000


def money(nanos: int, currency: str) -> str:
    from .query.azure_policy_costs import money as shown
    return shown(nanos, currency)


def _id(subscription: str, service: str, start: str) -> str:
    return hashlib.sha256(f"{_p()['cloud']}|{subscription}|{service}|{start}".encode()).hexdigest()[:16]


def _cents(nanos: int) -> int:
    return int(round(nanos / 10_000_000))


# ------------------------------------------------------------------ reading the export
def _where(backend, start: date, end: date, filters: dict | None = None):
    from .query.athena import _literal
    from .query.model import CostQuery
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None, filters=filters or {}))
    return f"{where} AND currency = ?", [*params, _literal(backend.currency)]


def daily(backend, start: date, end: date) -> list[dict]:
    """[{subscription, service, day, nanos}] for start <= day < end, in the bill's currency."""
    where, params = _where(backend, start, end)
    d = backend._dimension
    sql = (f"SELECT sub, svc, d, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT {d('account')} AS sub, coalesce(nullif({d('service')}, ''), '(untagged)') AS svc, "
           f"substr(day, 1, 10) AS d, {backend._nanos('cost')} AS n FROM {backend._table(_p()['table'])} WHERE {where}) x GROUP BY 1, 2, 3")
    rows, _ = backend._execute(_p()["table"], sql, params)
    return [{"subscription": r["sub"], "service": r["svc"], "day": r["d"], "nanos": int(str(r["nanos"]).split(".")[0])} for r in rows]


def driver_rows(backend, finding: dict) -> list[dict]:
    """Cost by meter, resource and resource group on the first day and over the baseline, for one finding's subscription and service,
    or for what a monitor's finding covers (its filters), where the meter is named with its service."""
    from .query.athena import _literal
    first, (b0, b1) = finding["start"], finding["baseline_window"]
    filters = finding.get("filters") or {"account": [finding["account_id"]], "service": [finding["service"]]}
    where, params = _where(backend, date.fromisoformat(b0), date.fromisoformat(first) + timedelta(days=1), filters)
    d = backend._dimension
    meter = f"coalesce(nullif({d('usage_type')}, ''), '(no meter)')"
    if finding.get("filters"):
        meter = f"coalesce(nullif({d('service')}, ''), '(no service)') || ' · ' || {meter}"
    sql = (f"SELECT meter, resource, grp, CAST(SUM(CASE WHEN d = {_literal(first)} THEN n ELSE 0 END) AS VARCHAR) AS first, "
           f"CAST(SUM(CASE WHEN d <= {_literal(b1)} THEN n ELSE 0 END) AS VARCHAR) AS base, max(tags) AS tags FROM ("
           f"SELECT {meter} AS meter, lower({d('resource')}) AS resource, {_p()['group'](d)} AS grp, "
           f"substr(day, 1, 10) AS d, {_p()['tags']} AS tags, {backend._nanos('cost')} AS n FROM {backend._table(_p()['table'])} WHERE {where}) x GROUP BY 1, 2, 3")
    rows, _ = backend._execute(_p()["table"], sql, params)
    return [{"meter": r["meter"], "resource": r["resource"] or "", "group": r["grp"] or "", "tags": r.get("tags") or "",
             "first": int(str(r["first"] or 0).split(".")[0]), "base": int(str(r["base"] or 0).split(".")[0])} for r in rows]


# ------------------------------------------------------------------ finding
def judged_days(rows: list[dict], today: date) -> tuple[list[str], list[str]]:
    """(days with data that are judged, days with data still arriving)."""
    cut = (today - timedelta(days=ARRIVING_DAYS - 1)).isoformat()  # today and yesterday are still arriving
    days = sorted({r["day"] for r in rows})
    return [d for d in days if d < cut], [d for d in days if d >= cut]


def find(rows: list[dict], today: date, currency: str, names: dict | None = None) -> tuple[list[dict], dict]:
    """The findings in the daily rows, newest first by impact, without drivers; and what was judged."""
    all_days, arriving = judged_days(rows, today)
    keep_from = (today - timedelta(days=KEEP_DAYS)).isoformat()
    judged_set = set(all_days)
    series: dict[tuple[str, str], dict[str, int]] = {}
    for r in rows:
        if r["day"] in judged_set:
            values = series.setdefault((r["subscription"], r["service"]), {})
            values[r["day"]] = values.get(r["day"], 0) + r["nanos"]
    minimum = minimum_nanos(currency)
    show = lambda n: money(n, currency)  # noqa: E731
    found = []
    for (sub, svc), vals in series.items():
        for ev in events(all_days, vals, minimum):
            start, end = ev[0]["day"], ev[-1]["day"]
            if end < keep_from:
                continue
            impact = sum(d["actual"] - d["expected"] for d in ev)
            expected_total = sum(d["expected"] for d in ev)
            peak = max(ev, key=lambda d: d["actual"] - d["expected"])
            ongoing = end == all_days[-1]
            new_normal = False
            if not ongoing:
                nxt = all_days[all_days.index(end) + 1]
                new_normal = vals.get(nxt, 0) >= 0.8 * ev[0]["actual"]
            i0, i1 = all_days.index(start) - BASELINE_DAYS, min(len(all_days), all_days.index(end) + 4)
            context_days = all_days[i0:i1]
            expected_by_day = {d["day"]: d["expected"] for d in ev}
            found.append({
                "drivers": [], "owner": (names or {}).get(sub) or sub, "owner_source": _p()["account"], "explanation": "", "change": None,
                "id": _id(sub, svc, start), "cloud": _p()["cloud"], "monitor": MONITOR, "monitor_id": DEFAULT, "currency": currency,
                "account_id": sub, "account": (names or {}).get(sub) or sub, "service": svc,
                "start": start, "end": end, "days": len(ev), "ongoing": ongoing, "type": "sustained" if len(ev) >= 3 else "spike",
                "impact_nanos": impact, "impact_display": show(impact), "impact_cents": _cents(impact),
                "actual_nanos": impact + expected_total, "expected_nanos": expected_total,
                "percentage": round(impact * 100 / expected_total, 1) if expected_total > 0 else None,
                "first_day_actual_display": show(ev[0]["actual"]), "expected_daily_display": show(ev[0]["expected"]),
                "peak_day": peak["day"], "peak_excess_display": show(peak["actual"] - peak["expected"]),
                "baseline_window": [ev[0]["baseline_start"], ev[0]["baseline_end"]], "new_normal": new_normal,
                "context": {"days": context_days, "actual_cents": [_cents(vals.get(d, 0)) for d in context_days],
                            "expected_cents": [_cents(expected_by_day.get(d, ev[0]["expected"])) for d in context_days],
                            "flagged": [d in expected_by_day for d in context_days]},
            })
    found.sort(key=lambda a: -a["impact_nanos"])
    totals: dict[str, int] = {}
    for vals in series.values():
        for d, n in vals.items():
            totals[d] = totals.get(d, 0) + n
    judged = {"through": all_days[-1] if all_days else None, "arriving": arriving, "days": len(all_days),
              "from": all_days[BASELINE_DAYS] if len(all_days) > BASELINE_DAYS else None,
              "daily": [[d, _cents(totals.get(d, 0))] for d in all_days[-60:]],
              "flagged": sorted({d for f in found for d, on in zip(f["context"]["days"], f["context"]["flagged"]) if on})}
    return found[:MAX_FINDINGS], judged


def _owner(tags: str) -> str:
    try:
        found = {str(k).lower(): str(v) for k, v in (json.loads(tags) if tags else {}).items()}
    except (ValueError, AttributeError):
        return ""
    return next((found[k][:120] for k in OWNER_TAGS if found.get(k)), "")


def _short(resource: str) -> str:
    return resource.rstrip("/").rsplit("/", 1)[-1] if resource else ""


def explain(finding: dict, rows: list[dict], activity: list[dict] | None = None) -> dict:
    """Drivers, owner and the change behind the finding, from driver_rows and the Activity Log of the hourly resource list."""
    currency = finding["currency"]
    drivers = []
    for r in rows:
        average = r["base"] // BASELINE_DAYS
        delta = r["first"] - average
        if delta <= 0:
            continue
        drivers.append({"usage_type": r["meter"], "resource_id": r["resource"] or "(no resource)", "resource": _short(r["resource"]) or "(no resource)",
                        "resource_group": r["group"], "new": r["base"] == 0, "delta": delta, "delta_display": money(delta, currency), "owner": _owner(r["tags"])})
    drivers.sort(key=lambda d: -d["delta"])
    top = drivers[:MAX_DRIVERS]
    owner, source = "", ""
    for d in top:
        if d["owner"]:
            owner, source = d["owner"], f"owner tag on {d['resource']}"
            break
    if not owner:
        owner, source = finding["account"], f"{_p()['account']} (no owner tag on the drivers)"
    change = None
    if top and activity:
        start = date.fromisoformat(finding["start"])
        lo, hi = (start - timedelta(days=2)).isoformat(), (start + timedelta(days=1)).isoformat()
        wanted = {d["resource_id"] for d in top if d["resource_id"].startswith("/subscriptions/")}
        for event in sorted(activity, key=lambda e: str(e.get("time", "")), reverse=True):
            resource = str(event.get("resource", "")).lower()
            when = str(event.get("time", ""))[:10]
            if any(resource == w or w.startswith(resource + "/") or resource.startswith(w + "/") for w in wanted) and lo <= when < hi:
                change = {"when": str(event.get("time", ""))[:19], "who": str(event.get("caller", ""))[:120],
                          "what": str(event.get("operation", ""))[:160], "resource": _short(resource)}
                break
    new = [d for d in top if d["new"]]
    if new:
        explanation = f"{len(new)} new cost line{'s' if len(new) > 1 else ''} appeared: " + ", ".join(sorted({f'{d["usage_type"]} on {d["resource"]}' for d in new})[:3]) + "."
    elif top:
        explanation = f"Higher {top[0]['usage_type']} cost on {top[0]['resource']}."
    else:
        explanation = ""
    if change:
        explanation += f" {change['who'] or 'Someone'} ran {change['what']} on {change['resource']} on {change['when'][:10]}."
    for d in top:
        d.pop("delta", None)
        d.pop("owner", None)
    return {"drivers": top, "owner": owner, "owner_source": source, "explanation": explanation.strip(), "change": change}


# ------------------------------------------------------------------ keeping
def keep(conn, findings: list[dict], judged: dict, now: str) -> dict:
    """Write this run's findings. A finding no longer found is removed unless someone answered it, which keeps it as it was."""
    seen = set()
    for f in findings:
        seen.add(f["id"])
        conn.execute("INSERT INTO cloud_anomalies (id, cloud, data, first_seen, last_seen) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET data = excluded.data, last_seen = excluded.last_seen",
                     (f["id"], _p()["cloud"], json.dumps(f, sort_keys=True), now, now))
    gone = [r["id"] for r in conn.execute("SELECT id FROM cloud_anomalies WHERE cloud = ? AND feedback = ''", (_p()["cloud"],)) if r["id"] not in seen]
    for found_id in gone:
        conn.execute("DELETE FROM cloud_anomalies WHERE id = ?", (found_id,))
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (_p()["meta"], json.dumps({**judged, "read_at": now, "findings": len(findings)})))
    return {"findings": len(findings), "removed": len(gone)}


def set_feedback(conn, anomaly_id: str, feedback: str, user: str, now: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{16}", str(anomaly_id or "")):
        raise AlertError("Choose an anomaly.")
    if feedback not in FEEDBACK and feedback != "":
        raise AlertError("Answer an anomaly, not an anomaly, or planned activity.")
    changed = conn.execute("UPDATE cloud_anomalies SET feedback = ?, feedback_by = ?, feedback_at = ? WHERE id = ? AND cloud = ?",
                           (feedback, user[:200] if feedback else "", now if feedback else "", anomaly_id, _p()["cloud"])).rowcount
    if not changed:
        raise AlertError("That anomaly is no longer listed. Refresh the page.")
    return {"id": anomaly_id, "feedback": feedback}


# ------------------------------------------------------------------ alerts
def _number(value, label: str):
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise AlertError(f"Enter the {label} as a number.") from None
    if not number >= 0 or number > 1e12:
        raise AlertError(f"Enter the {label} as a number of 0 or more.")
    return number


def validate_alert(data: dict) -> dict:
    if not isinstance(data, dict) or set(data) - {"id", "name", "recipients", "frequency", "amount", "percentage", "join", "monitors"}:
        raise AlertError("Unsupported alert fields.")
    name = str(data.get("name") or "").strip()
    if not 0 < len(name) <= 80:
        raise AlertError("Give the alert a name of up to 80 characters.")
    recipients = data.get("recipients")
    if isinstance(recipients, str):
        recipients = [r.strip() for r in recipients.split(",")]
    if not isinstance(recipients, list):
        raise AlertError("Enter one to ten email addresses.")
    recipients = sorted({str(r).strip().lower() for r in recipients if str(r).strip()})
    if not 1 <= len(recipients) <= 10 or not all(EMAIL.fullmatch(r) for r in recipients):
        raise AlertError("Enter one to ten email addresses.")
    if data.get("frequency") not in FREQUENCIES:
        raise AlertError("Choose right away or once a day.")
    amount, percentage = _number(data.get("amount"), "amount"), _number(data.get("percentage"), "percentage")
    if amount is None and percentage is None:
        raise AlertError("Enter an amount, a percentage, or both.")
    join = str(data.get("join") or "or").lower()
    if join not in ("or", "and"):
        raise AlertError("Choose either threshold or both.")
    watched = data.get("monitors") or []  # none: every monitor, as an AWS subscription lists its monitors
    if not isinstance(watched, list) or len(watched) > MAX_MONITORS + 1 or not all(isinstance(m, str) and re.fullmatch(r"default|m\d{1,9}", m) for m in watched):
        raise AlertError("Choose the monitors this alert watches.")
    return {"name": name, "recipients": recipients, "frequency": data["frequency"], "amount_nanos": None if amount is None else int(round(amount * 1e9)),
            "percentage": percentage, "join_with": join, "monitors": sorted(set(watched))}


def save_alert(conn, data: dict, user: str, now: str) -> int:
    alert = validate_alert(data)
    known = {DEFAULT} | {m["id"] for m in monitors(conn)}
    if set(alert["monitors"]) - known:
        raise AlertError("A monitor this alert watches no longer exists. Refresh the page.")
    values = (alert["name"], json.dumps(alert["recipients"]), alert["frequency"], alert["amount_nanos"], alert["percentage"], alert["join_with"])
    if data.get("id") not in (None, ""):
        changed = conn.execute("UPDATE cloud_anomaly_alerts SET name = ?, recipients = ?, frequency = ?, amount_nanos = ?, percentage = ?, join_with = ? "
                               "WHERE id = ? AND cloud = ?", (*values, int(data["id"]) if str(data["id"]).isdigit() else -1, _p()["cloud"])).rowcount
        if not changed:
            raise AlertError("That alert no longer exists. Refresh the page.")
        saved = int(data["id"])
    else:
        if conn.execute("SELECT COUNT(*) FROM cloud_anomaly_alerts WHERE cloud = ?", (_p()["cloud"],)).fetchone()[0] >= 20:
            raise AlertError("A workspace has at most 20 alerts.")
        saved = conn.execute("INSERT INTO cloud_anomaly_alerts (cloud, name, recipients, frequency, amount_nanos, percentage, join_with, created_by, created_at) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (_p()["cloud"], *values, user[:200], now)).lastrowid
    conn.execute("DELETE FROM cloud_anomaly_alert_monitors WHERE alert_id = ?", (saved,))
    conn.executemany("INSERT INTO cloud_anomaly_alert_monitors (alert_id, monitor) VALUES (?, ?)", [(saved, m) for m in alert["monitors"]])
    return saved


def _watched(conn, alert_id: int) -> list[str]:
    return [r["monitor"] for r in conn.execute("SELECT monitor FROM cloud_anomaly_alert_monitors WHERE alert_id = ? ORDER BY monitor", (alert_id,))]


def remove_alert(conn, alert_id) -> None:
    if not str(alert_id).isdigit() or not conn.execute("DELETE FROM cloud_anomaly_alerts WHERE id = ? AND cloud = ?", (int(alert_id), _p()["cloud"])).rowcount:
        raise AlertError("That alert no longer exists. Refresh the page.")
    conn.execute("DELETE FROM cloud_anomaly_sent WHERE alert_id = ?", (int(alert_id),))
    conn.execute("DELETE FROM cloud_anomaly_alert_monitors WHERE alert_id = ?", (int(alert_id),))


def matches(alert: dict, finding: dict) -> bool:
    if alert.get("monitors") and finding.get("monitor_id", DEFAULT) not in alert["monitors"]:
        return False
    tests = []
    if alert.get("amount_nanos") is not None:
        tests.append(finding["impact_nanos"] >= alert["amount_nanos"])
    if alert.get("percentage") is not None:
        tests.append(finding.get("percentage") is not None and finding["percentage"] >= alert["percentage"])
    return bool(tests) and (all(tests) if alert.get("join_with") == "and" else any(tests))


def email(findings: list[dict], site: str, alert_name: str) -> tuple[str, str]:
    """(subject, plain text) of one email about one or more findings."""
    first = findings[0]
    name = _p()["name"]
    subject = (f"{name} cost anomaly: {first['service']} {first['impact_display']} above expected" if len(findings) == 1
               else f"{len(findings)} {name} cost anomalies, {money(sum(f['impact_nanos'] for f in findings), first['currency'])} above expected")
    lines = [f"CostLens found {'an unusual rise' if len(findings) == 1 else 'unusual rises'} in your {name} cost (alert: {alert_name}).", ""]
    for f in findings:
        span = f["start"] if f["start"] == f["end"] else f"{f['start']} to {f['end']}"
        lines += [f"{f['service']} in {f['account']}, {span}: {f['impact_display']} above expected"
                  + (f" ({f['percentage']:g}% more)" if f.get("percentage") is not None else "") + ("; still going" if f["ongoing"] else "") + ".",
                  f"  First day {f['first_day_actual_display']} against {f['expected_daily_display']} expected."]
        if f.get("explanation"):
            lines.append("  " + f["explanation"])
        lines.append("")
    lines += [f"See it and answer whether it was expected: {site}/?view=anomalies", "",
              f"CostLens compares each day with the median of the 14 days before. Nothing was changed in {name}."]
    return subject[:200], "\n".join(lines)


def notify(conn, now: datetime, send, site: str) -> dict:
    """Email each alert's new findings once per recipient: right away, or in one email a day after DAILY_HOUR UTC.

    send(to, subject, text) -> None when sent, else a short reason (mail_ses.send)."""
    today, stamp = now.date().isoformat(), now.isoformat(timespec="seconds")
    since = (now.date() - timedelta(days=NEWS_DAYS)).isoformat()
    findings = [json.loads(r["data"]) for r in conn.execute("SELECT data FROM cloud_anomalies WHERE cloud = ? AND feedback NOT IN ('no', 'planned')", (_p()["cloud"],))]
    findings = [f for f in findings if f["end"] >= since]
    sent = failed = 0
    for row in conn.execute("SELECT * FROM cloud_anomaly_alerts WHERE cloud = ? ORDER BY id", (_p()["cloud"],)).fetchall():
        alert = dict(row, monitors=_watched(conn, row["id"]))
        if alert["frequency"] == "daily" and (alert["last_daily"] == today or now.hour < DAILY_HOUR):
            continue
        done = {(r["anomaly_id"], r["recipient"]) for r in conn.execute("SELECT anomaly_id, recipient FROM cloud_anomaly_sent WHERE alert_id = ?", (alert["id"],))}
        wanted = sorted((f for f in findings if matches(alert, f)), key=lambda f: -f["impact_nanos"])
        for recipient in json.loads(alert["recipients"]):
            new = [f for f in wanted if (f["id"], recipient) not in done]
            batches = [new] if alert["frequency"] == "daily" else [[f] for f in new]
            for batch in (b for b in batches if b):
                problem = send(recipient, *email(batch, site, alert["name"]))
                for f in batch:
                    conn.execute("INSERT OR REPLACE INTO cloud_anomaly_sent (alert_id, anomaly_id, recipient, sent_at, problem) VALUES (?, ?, ?, ?, ?)",
                                 (alert["id"], f["id"], recipient, stamp, problem or ""))
                sent, failed = (sent + 1, failed) if not problem else (sent, failed + 1)
        if alert["frequency"] == "daily":
            conn.execute("UPDATE cloud_anomaly_alerts SET last_daily = ? WHERE id = ?", (today, alert["id"]))
    return {"emails": sent, "not_sent": failed}


# ------------------------------------------------------------------ monitors
def _kind(dimension: str) -> tuple[str, str]:
    """(account, tag or vtag; the key) of a stored dimension."""
    return ("account", "") if dimension == "account" else tuple(dimension.split(":", 1))


def validate_monitor(data: dict, tag_keys, groups, accounts) -> dict:
    """A monitor as AWS Cost Anomaly Detection allows it: managed watches each value of the dimension on its own; custom adds up one to
    ten chosen values, and one value of a business group (a cost category)."""
    if not isinstance(data, dict) or set(data) - {"name", "mode", "dimension", "key", "values"}:
        raise AlertError("Unsupported monitor fields.")
    name = str(data.get("name") or "").strip()
    if not 0 < len(name) <= 80:
        raise AlertError("Give the monitor a name of up to 80 characters.")
    account, tag = _p()["account"], _p()["tag"]
    kind = data.get("dimension")
    if kind == "service":
        raise AlertError("The built-in monitor already watches every service; AWS keeps one services monitor too. "
                         f"Choose {account}s, {tag}s or business groups.")
    if kind not in DIMENSIONS:
        raise AlertError(f"Choose {account}s, {tag}s or business groups.")
    key = str(data.get("key") or "").strip()
    if kind == "tag" and key not in set(tag_keys):
        raise AlertError(f"Choose a {tag} key that the bill carries.")
    if kind == "vtag" and key not in set(groups):
        raise AlertError("Choose one of your business groups.")
    dimension = "account" if kind == "account" else f"{kind}:{key}"
    mode = data.get("mode")
    if mode not in ("managed", "custom"):
        raise AlertError("Choose managed (each value on its own) or custom (chosen values added up).")
    values = data.get("values") or []
    if isinstance(values, str):
        values = values.split(",")
    if not isinstance(values, list):
        raise AlertError("Enter the values as a list.")
    values = sorted({str(v).strip() for v in values if str(v).strip()})
    if mode == "managed" and values:
        raise AlertError("A managed monitor watches every value on its own: leave the values empty, or choose custom.")
    if mode == "custom":
        most = 1 if kind == "vtag" else MAX_VALUES
        if not 1 <= len(values) <= most or any(len(v) > 200 for v in values):
            raise AlertError("Choose one value of the business group." if kind == "vtag" else f"Choose one to {MAX_VALUES} values.")
        if kind == "account" and not set(values) <= set(accounts):
            raise AlertError(f"Choose {account}s in this workspace.")
    return {"name": name, "mode": mode, "dimension": dimension, "values": values}


def monitors(conn) -> list[dict]:
    """The monitors made in this workspace, oldest first (the built-in one is not among them)."""
    made = []
    for r in conn.execute("SELECT * FROM cloud_anomaly_monitors WHERE cloud = ? ORDER BY id", (_p()["cloud"],)):
        kind, key = _kind(r["dimension"])
        made.append({"id": f"m{r['id']}", "name": r["name"], "mode": r["mode"], "dimension": r["dimension"], "kind": kind, "key": key,
                     "values": json.loads(r["vals"]), "created_by": r["created_by"], "created_at": r["created_at"]})
    return made


def save_monitor(conn, data: dict, tag_keys, groups, accounts, user: str, now: str) -> str:
    made = validate_monitor(data, tag_keys, groups, accounts)
    existing = monitors(conn)
    if len(existing) >= MAX_MONITORS:
        raise AlertError(f"A workspace has at most {MAX_MONITORS} monitors besides the built-in one.")
    if made["name"].lower() in {m["name"].lower() for m in existing} | {MONITOR.lower()}:
        raise AlertError("Another monitor has that name.")
    same = next((m for m in existing if (m["mode"], m["dimension"], m["values"]) == (made["mode"], made["dimension"], made["values"])), None)
    if same:
        raise AlertError(f"The monitor {same['name']} already watches this.")
    new = conn.execute("INSERT INTO cloud_anomaly_monitors (cloud, name, mode, dimension, vals, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (_p()["cloud"], made["name"], made["mode"], made["dimension"], json.dumps(made["values"]), user[:200], now)).lastrowid
    return f"m{new}"


def remove_monitor(conn, monitor_id) -> None:
    """Remove a monitor with its findings; alerts that watched it watch the rest."""
    match = re.fullmatch(r"m?(\d{1,9})", str(monitor_id or ""))
    if not match or not conn.execute("DELETE FROM cloud_anomaly_monitors WHERE id = ? AND cloud = ?", (int(match[1]), _p()["cloud"])).rowcount:
        raise AlertError("That monitor no longer exists. Refresh the page.")
    mid = f"m{match[1]}"
    for r in conn.execute("SELECT id, data FROM cloud_anomalies WHERE cloud = ?", (_p()["cloud"],)).fetchall():
        if json.loads(r["data"]).get("monitor_id") == mid:
            conn.execute("DELETE FROM cloud_anomalies WHERE id = ?", (r["id"],))
    conn.execute("DELETE FROM cloud_anomaly_alert_monitors WHERE monitor = ? AND alert_id IN (SELECT id FROM cloud_anomaly_alerts WHERE cloud = ?)",
                 (mid, _p()["cloud"]))


def monitor_daily(backend, monitor: dict, start: date, end: date) -> list[dict]:
    """The monitor's daily series in find's form: one per value (managed), or one of the chosen values added up (custom)."""
    from .query.athena import _literal
    custom = monitor["mode"] == "custom"
    where, params = _where(backend, start, end, {monitor["dimension"]: monitor["values"]} if custom else None)
    value = _literal("*") if custom else f"coalesce(nullif({backend._dimension(monitor['dimension'])}, ''), '(untagged)')"
    sql = (f"SELECT v, d, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT {value} AS v, substr(day, 1, 10) AS d, {backend._nanos('cost')} AS n "
           f"FROM {backend._table(_p()['table'])} WHERE {where}) x GROUP BY 1, 2")
    rows, _ = backend._execute(_p()["table"], sql, params)
    return [{"subscription": "", "service": r["v"], "day": r["d"], "nanos": int(str(r["nanos"]).split(".")[0])} for r in rows]


def monitor_find(monitor: dict, rows: list[dict], today: date, currency: str, names: dict | None = None) -> list[dict]:
    """The monitor's findings, with what each covers (filters) and an id of its own."""
    names = names or {}
    found, _ = find(rows, today, currency)
    kind, key = monitor["kind"], monitor["key"]
    custom = monitor["mode"] == "custom"
    shown = lambda v: names.get(v) or v  # noqa: E731
    what = {"account": f"{_p()['account'].capitalize()}s", "tag": f"{_p()['tag'].capitalize()} {key}", "vtag": f"Business group {key}"}[kind]
    for f in found:
        value = f["service"]
        f.update(id=hashlib.sha256(f"{_p()['cloud']}|{monitor['id']}|{value}|{f['start']}".encode()).hexdigest()[:16],
                 monitor=monitor["name"], monitor_id=monitor["id"], dimension=monitor["dimension"], value=None if custom else value,
                 filters={monitor["dimension"]: monitor["values"] if custom else [value]})
        if kind == "account":
            f.update(account_id="" if custom else value, service="All services",
                     account=", ".join(shown(v) for v in monitor["values"])[:200] if custom else shown(value))
        else:
            f.update(account_id="", account=f"All {_p()['account']}s",
                     service=f"{what}: " + (", ".join(monitor["values"]) if custom else value)[:200])
        f["owner"] = f["account"]
    return found[:MAX_MONITOR_FINDINGS]


# ------------------------------------------------------------------ the page
def summary(conn, currency: str, mail_ready: bool, options: dict | None = None) -> dict:
    """The page. options: what a new monitor can watch ({"accounts": [{id, name}], "tag_keys": [...], "groups": {name: [values]}})."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_p()["meta"],)).fetchone()
    run = json.loads(row["value"]) if row else None
    items = []
    for r in conn.execute("SELECT * FROM cloud_anomalies WHERE cloud = ?", (_p()["cloud"],)):
        f = json.loads(r["data"])
        f.update(feedback=r["feedback"], feedback_by=r["feedback_by"], feedback_at=r["feedback_at"], first_seen=r["first_seen"],
                 status="closed" if r["feedback"] in CLOSED else "open", still_found=bool(run) and r["last_seen"] == run.get("read_at"))
        items.append(f)
    items.sort(key=lambda f: (f["status"] != "open", -f["impact_nanos"]))
    open_items = [f for f in items if f["status"] == "open"]
    alerts = []
    for r in conn.execute("SELECT * FROM cloud_anomaly_alerts WHERE cloud = ? ORDER BY id", (_p()["cloud"],)):
        last = conn.execute("SELECT sent_at, problem, recipient FROM cloud_anomaly_sent WHERE alert_id = ? ORDER BY sent_at DESC LIMIT 1", (r["id"],)).fetchone()
        alerts.append({"id": r["id"], "name": r["name"], "recipients": json.loads(r["recipients"]), "frequency": r["frequency"],
                       "amount": None if r["amount_nanos"] is None else r["amount_nanos"] / 1e9,
                       "amount_display": None if r["amount_nanos"] is None else money(r["amount_nanos"], currency),
                       "percentage": r["percentage"], "join": r["join_with"], "created_by": r["created_by"], "monitors": _watched(conn, r["id"]),
                       "last": dict(last) if last else None})
    minimum = minimum_nanos(currency)
    count = lambda mid: sum(1 for f in open_items if f.get("monitor_id", DEFAULT) == mid)  # noqa: E731
    watching = [{"id": DEFAULT, "name": MONITOR, "built_in": True, "mode": "managed", "dimension": "service", "kind": "service", "key": "", "values": [],
                 "open": count(DEFAULT)}, *({**m, "built_in": False, "open": count(m["id"])} for m in monitors(conn))]
    return {
        "source": "costlens_" + _p()["cloud"], "cloud": _p()["cloud"], "currency": currency, "run": run, "anomalies": items,
        "open_count": len(open_items), "open_impact_display": money(sum(f["impact_nanos"] for f in open_items), currency),
        "monitor": {"name": MONITOR, "minimum_display": money(minimum, currency)},
        "monitors": watching, "monitor_options": options or {}, "max_monitors": MAX_MONITORS, "max_values": MAX_VALUES,
        "words": {"account": _p()["account"], "tag": _p()["tag"], "cloud": _p()["name"]},
        "alerts": alerts, "mail_ready": mail_ready, "feedback_options": FEEDBACK,
        "method": {
            "series": f"Daily cost per {_p()['account']} and service, from {_p()['export']}, in the bill's currency",
            "baseline": f"Median of the previous {BASELINE_DAYS} days with data",
            "rule": f"Flag when actual minus expected is at least the largest of: {SIGMA:g} x robust spread (1.4826 x MAD), "
                    f"{MIN_REL:.0%} of expected, and {money(minimum, currency)}",
            "grouping": "Consecutive flagged days form one anomaly; impact is the sum of excess over expected",
            "limits": f"Only increases are flagged. Yesterday and today are not judged while {_p()['name']} fills them in. Needs {BASELINE_DAYS} days of history.",
        },
    }


def brief(conn, limit: int = 8) -> str:
    """What the hourly check found, in a few lines for the Azure agent (at most 4,000 characters). Empty before the first check."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_p()["meta"],)).fetchone()
    if not row:
        return ""
    run = json.loads(row["value"])
    items = sorted((dict(json.loads(r["data"]), feedback=r["feedback"]) for r in conn.execute("SELECT data, feedback FROM cloud_anomalies WHERE cloud = ?", (_p()["cloud"],))),
                   key=lambda f: (f["feedback"] in CLOSED, -f["impact_nanos"]))
    currency = items[0]["currency"] if items else ""
    extra = [m["name"] for m in monitors(conn)]
    lines = [f"Monitor: {MONITOR}" + (f"; also {', '.join(extra)}" if extra else "") + f". Checked through {run.get('through')}; {', '.join(run.get('arriving') or []) or 'no days'} still arriving and not judged."
             + (f" Minimum: {money(minimum_nanos(currency), currency)} a day above expected." if currency else "")]
    if not items:
        lines.append("No anomaly found." + (f" Judged from {run['from']}." if run.get("from") else " Not enough history yet."))
    for f in items[:limit]:
        answer = {"": "open", "yes": "confirmed as an anomaly", "no": "answered: not an anomaly", "planned": "answered: planned activity"}[f["feedback"]]
        lines.append("- " + ("" if f.get("monitor_id", DEFAULT) == DEFAULT else f"[{f['monitor']}] ") + f"{f['service']} in {f['account']}, {f['start']} to {f['end']} ({f['type']}{', still going' if f['ongoing'] else ''}): "
                     f"{f['impact_display']} above expected" + (f" ({f['percentage']:g}% more)" if f.get("percentage") is not None else "")
                     + f"; first day {f['first_day_actual_display']} against {f['expected_daily_display']}. {f.get('explanation') or ''} [{answer}]")
    return "\n".join(lines)[:4000]


def breakdown(first: str, last: str, filters: dict, group_by: str) -> dict:
    """A query_costs input that explains the rise: the anomaly's days against as many days just before it, by group_by.
    Root cause runs it before the model's first turn, so the analysis starts from the bill."""
    start, end = date.fromisoformat(first[:10]), date.fromisoformat(last[:10]) + timedelta(days=1)
    span = max(1, (end - start).days)
    return {"kind": "variance", "start": start.isoformat(), "end": end.isoformat(), "compare_start": (start - timedelta(days=span)).isoformat(),
            "compare_end": start.isoformat(), "metric": "unblended", "granularity": "total", "group_by": group_by,
            "filters": [{"dimension": k, "values": [str(v) for v in values]} for k, values in filters.items() if values], "top_n": 10,
            "credits": "exclude"}


def detail(conn, anomaly_id: str) -> tuple[str, dict]:
    """One finding as text for the agent's root-cause analysis: what rose, when, by how much, the days around it, its drivers and the change
    behind it, and the bill filters that select what it covers. Every amount is CostLens's own, from the bill."""
    if not re.fullmatch(r"[0-9a-f]{16}", str(anomaly_id or "")):
        raise AlertError("Choose an anomaly.")
    row = conn.execute("SELECT data, feedback FROM cloud_anomalies WHERE id = ? AND cloud = ?", (anomaly_id, _p()["cloud"])).fetchone()
    if not row:
        raise AlertError("That anomaly is no longer listed. Refresh the page.")
    f, currency = json.loads(row["data"]), json.loads(row["data"])["currency"]
    cents = lambda c: money(int(c) * 10_000_000, currency)  # noqa: E731
    filters = f.get("filters") or {"account": [f["account_id"]], "service": [f["service"]]}
    span = "1 day" if f["days"] == 1 else f"{f['days']} days"
    lines = [f"Cloud: {_p()['name']}. Anomaly id {anomaly_id}, found by CostLens in {_p()['export']} (bill currency {currency}).",
             f"Monitor: {f['monitor']}.",
             f"What rose: {f['service']} in {f['account']}" + (f" ({_p()['account']} {f['account_id']})" if f.get("account_id") and f["account_id"] != f["account"] else "") + ".",
             f"Dates: {f['start']} to {f['end']} ({span}, {f['type']}" + (", still going" if f["ongoing"] else "") + ").",
             f"Impact: {f['impact_display']} above expected" + (f" ({f['percentage']:g}% more)" if f.get("percentage") is not None else "")
             + f"; actual {money(f['actual_nanos'], currency)} against expected {money(f['expected_nanos'], currency)} over those days.",
             f"First day: {f['first_day_actual_display']} against {f['expected_daily_display']} expected. Largest day {f['peak_day']}, "
             f"{f['peak_excess_display']} above expected.",
             f"Expected cost of a day is the median of the {BASELINE_DAYS} days with data before it (baseline {f['baseline_window'][0]} to {f['baseline_window'][1]})."
             + (" After it ended, cost stayed near the new level." if f.get("new_normal") else ""),
             "Bill filters that select what this anomaly covers (use them with query_costs): " + json.dumps(filters, ensure_ascii=False)]
    ctx = f.get("context") or {}
    if ctx.get("days"):
        lines.append("Daily cost around it, actual against expected: " + "; ".join(
            f"{d} {cents(a)} / {cents(e)}" + (" (flagged)" if fl else "")
            for d, a, e, fl in zip(ctx["days"], ctx["actual_cents"], ctx["expected_cents"], ctx["flagged"])))
    if f.get("drivers"):
        lines.append("Drivers, first day against the baseline's daily average:")
        for d in f["drivers"]:
            lines.append(f"- {d['usage_type']} on {d['resource']}" + (f" (resource group {d['resource_group']})" if d.get("resource_group") else "")
                         + f": {d['delta_display']} more" + (", a new cost line" if d.get("new") else "") + f". Resource ID {d['resource_id']}.")
    else:
        lines.append("Drivers: not worked out for this finding.")
    if f.get("change"):
        c = f["change"]
        lines.append(f"Change found near the start: {c['who'] or 'someone'} ran {c['what']} on {c['resource']} at {c['when']}.")
    lines.append(f"Owner: {f.get('owner') or f['account']} ({f.get('owner_source') or _p()['account']}).")
    answer = {"": "none yet", "yes": "confirmed as an anomaly", "no": "not an anomaly", "planned": "planned activity"}.get(row["feedback"], row["feedback"])
    lines.append(f"Answer given on the page: {answer}.")
    return "\n".join(lines)[:6000], breakdown(f["start"], f["end"], filters, "service" if f.get("filters") else "usage_type")


def run(conn, backend, today: date, now: datetime, activity: list[dict] | None, send=None, site: str = "") -> dict:
    """The hourly step: read the export, find, explain, keep, and email the alerts."""
    start, end = today - timedelta(days=HISTORY_DAYS), today + timedelta(days=1)
    rows = daily(backend, start, end)
    names = dict(getattr(backend.scope, "account_names", None) or {})
    found, judged = find(rows, today, backend.currency, names)
    for f in found[:20]:  # drivers for the largest; each is one query
        f.update(explain(f, driver_rows(backend, f), activity))
    made = monitors(conn)
    if made:
        from .query.model import QueryError
        if any(m["kind"] == "vtag" for m in made):
            from .query import virtual_tags
            backend = backend.with_virtual(virtual_tags.load(conn))
        before = {r["id"]: json.loads(r["data"]) for r in conn.execute("SELECT id, data FROM cloud_anomalies WHERE cloud = ?", (_p()["cloud"],))}
        problems = []
        for m in made:
            try:
                theirs = monitor_find(m, monitor_daily(backend, m, start, end), today, backend.currency, names)
                for f in theirs:  # drivers depend on the first day and the baseline only: a finding already explained keeps them
                    old = before.get(f["id"])
                    kept = {k: old[k] for k in ("drivers", "owner", "owner_source", "explanation", "change")} if old and old.get("drivers") is not None and old.get("start") == f["start"] else None
                    f.update(kept or explain(f, driver_rows(backend, f), activity))
            except (QueryError, PermissionError, ValueError, KeyError) as exc:  # a tag or group that is gone: the other monitors still run
                problems.append({"monitor": m["name"], "problem": str(exc)[:200]})
                continue
            found += theirs
        judged["monitor_problems"] = problems
    done = keep(conn, found, judged, now.isoformat(timespec="seconds"))
    if send is not None:
        done.update(notify(conn, now, send, site))
    return {**done, "through": judged["through"]}
