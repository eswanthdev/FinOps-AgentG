"""The ledger of written policies: what was non-compliant, what got fixed, and what the bill says happened afterwards.

Each time the policies are evaluated for the whole workspace, the outcome of every resource is compared with the last one kept:

- non-compliant, now compliant: a line "fixed";
- non-compliant, and the resource no longer exists: a line "removed";
- a resource that breaks a policy for the first time after the policy's first evaluation, or again: a line "new".

One row a day and policy keeps the counts for the trend. Nothing is written when nothing changed.

A resource that is missing only counts as removed when the whole place was read: an unreadable Region never produces a line. An
outcome that is not known changes nothing. The first evaluation of a policy is its starting point and writes no lines.

What a fix was worth is measured, never estimated: the resource's cost on the bill in the days after the line (30 at most), next to
its cost in as many days before it. Fewer than three days after a line is too early to say. A resource fixed under two policies
counts once. A line is written when CostLens notices the change, which can be later than the change itself; the cost before then
includes some days after the fix, so the difference is on the low side, never too high.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

ALL = "*"  # the row of a day that counts each non-compliant resource once, across all policies
ALL_AZURE = "az1:*"  # the same row for the Azure workspace's policies (keys az1:...)
ALL_GCP = "gcp1:*"  # and for the Google Cloud workspace's (keys gcp1:...)


def _cloud(cloud: str) -> tuple[str, str]:
    """The SQL condition on rule_key that keeps one workspace's lines, and the key of its daily total."""
    if cloud == "gcp":
        return "rule_key LIKE 'gcp1:%'", ALL_GCP
    return ("rule_key LIKE 'az1:%'", ALL_AZURE) if cloud == "azure" else ("rule_key NOT LIKE 'az1:%' AND rule_key NOT LIKE 'gcp1:%'", ALL)
MIN_DAYS_AFTER, WINDOW_DAYS, MEASURED_DAYS, MAX_MEASURED, MAX_LINES, MAX_DAYS = 3, 30, 60, 100, 500, 400
DECIDED = ("non_compliant", "compliant", "excepted")


def record(conn, rules: list[dict], priced: dict | None = None, now: datetime | None = None, cloud: str = "aws") -> int:
    """Compare this evaluation with the last one kept, and write what changed. Returns the number of new lines."""
    now = now or datetime.now(timezone.utc)
    at, day, lines = now.isoformat(timespec="seconds"), now.date().isoformat(), 0
    outside = {}
    for rule in rules:
        if "resources" not in rule:
            continue
        key, whole = rule["rule_key"], rule.get("status") == "evaluated" and not rule.get("truncated")
        kept = {(r["account"], r["region"], r["resource_id"]): r for r in conn.execute("SELECT * FROM gov_ledger_state WHERE rule_key = ?", (key,))}
        started = bool(kept) or conn.execute("SELECT 1 FROM gov_ledger_days WHERE rule_key = ? LIMIT 1", (key,)).fetchone() is not None
        costs = ((priced or {}).get("rules") or {}).get(key, {}).get("item_nanos") or {}
        seen = set()

        def line(place, change, kind, since=None, cost=None):
            nonlocal lines
            lines += conn.execute("INSERT INTO gov_ledger_events(day, rule_key, account, region, resource_id, change, at, instruction, kind, open_since, cost_nanos) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                                  "ON CONFLICT DO NOTHING", (day, key, *place, change, at, rule["instruction"], kind, since, cost)).rowcount

        for item in rule["resources"]:
            place = (item["account"], item["region"], item["id"])
            seen.add(place)
            if item["outcome"] not in DECIDED:
                continue
            before, cost = kept.get(place), costs.get("|".join(place))
            if item["outcome"] == "non_compliant":
                outside[(item["kind"], item["account"], item["id"])] = cost
            if before is None or before["outcome"] != item["outcome"]:
                if before is not None and before["outcome"] == "non_compliant" and item["outcome"] == "compliant":
                    line(place, "fixed", item["kind"], before["since"], before["cost_nanos"])
                elif item["outcome"] == "non_compliant" and started and (before is None or before["outcome"] == "compliant"):
                    line(place, "new", item["kind"])
                conn.execute("INSERT INTO gov_ledger_state(rule_key, account, region, resource_id, kind, outcome, since, cost_nanos) VALUES (?,?,?,?,?,?,?,?) "
                             "ON CONFLICT(rule_key, account, region, resource_id) DO UPDATE SET outcome = excluded.outcome, since = excluded.since, cost_nanos = excluded.cost_nanos",
                             (key, *place, item["kind"], item["outcome"], at, cost))
            elif cost is not None and cost != before["cost_nanos"] and item["outcome"] == "non_compliant":
                conn.execute("UPDATE gov_ledger_state SET cost_nanos = ? WHERE rule_key = ? AND account = ? AND region = ? AND resource_id = ?", (cost, key, *place))
        for place, before in kept.items():
            if place in seen or not whole:
                continue
            if before["outcome"] == "non_compliant":
                line(place, "removed", before["kind"], before["since"], before["cost_nanos"])
            conn.execute("DELETE FROM gov_ledger_state WHERE rule_key = ? AND account = ? AND region = ? AND resource_id = ?", (key, *place))
        counts = [sum(i["outcome"] == o for i in rule["resources"]) for o in ("non_compliant", "compliant", "excepted", "unknown")]
        cost = ((priced or {}).get("rules") or {}).get(key, {}).get("nanos")
        _day(conn, day, key, len(rule["resources"]), counts, cost)
    if any("resources" in r for r in rules):
        total = (priced or {}).get("total", {}).get("nanos") if priced else None
        _day(conn, day, _cloud(cloud)[1], len({k for r in rules for k in ((i["kind"], i["account"], i["id"]) for i in r.get("resources", []))}), [len(outside), 0, 0, 0], total)
    return lines


def _day(conn, day, key, checked, counts, cost) -> None:
    """Today's row of one policy. Written only when it differs, so opening the page again saves nothing."""
    kept = conn.execute("SELECT * FROM gov_ledger_days WHERE day = ? AND rule_key = ?", (day, key)).fetchone()
    cost = cost if cost is not None else kept["cost_nanos"] if kept else None
    values = (checked, *counts, cost)
    if kept is None or tuple(kept[k] for k in ("checked", "non_compliant", "compliant", "excepted", "unknown", "cost_nanos")) != values:
        conn.execute("INSERT INTO gov_ledger_days(day, rule_key, checked, non_compliant, compliant, excepted, unknown, cost_nanos) VALUES (?,?,?,?,?,?,?,?) "
                     "ON CONFLICT(day, rule_key) DO UPDATE SET checked = excluded.checked, non_compliant = excluded.non_compliant, compliant = excluded.compliant, "
                     "excepted = excluded.excepted, unknown = excluded.unknown, cost_nanos = excluded.cost_nanos", (day, key, *values))


def closed(conn, today: date | None = None, cloud: str = "aws") -> list[dict]:
    """The lines whose worth can be measured on the bill: resources fixed or removed in the last 60 days, the newest first."""
    today = today or datetime.now(timezone.utc).date()
    return [dict(r) for r in conn.execute(f"SELECT * FROM gov_ledger_events WHERE change IN ('fixed', 'removed') AND day >= ? AND {_cloud(cloud)[0]} ORDER BY at DESC, resource_id LIMIT ?",
                                          ((today - timedelta(days=MEASURED_DAYS)).isoformat(), MAX_MEASURED))]


def measure(event: dict, days: dict | None, today: date) -> dict | None:
    """What the bill says about one line: the resource's cost in the days after it, and in as many days before it (30 at most).

    None when the bill does not show the resource. The day of the line belongs to neither side.
    """
    if days is None:
        return None
    at = date.fromisoformat(event["day"])
    span = min((today - at).days - 1, WINDOW_DAYS)
    if span < MIN_DAYS_AFTER:
        return {"too_early": True}
    before = sum(n for d, n in days.items() if at - timedelta(days=span) <= date.fromisoformat(d) < at)
    after = sum(n for d, n in days.items() if at < date.fromisoformat(d) <= at + timedelta(days=span))
    return {"too_early": False, "days": span, "before_nanos": before, "after_nanos": after, "less_nanos": before - after}


def view(conn, measured: dict | None = None, today: date | None = None, money=str, cloud: str = "aws") -> dict:
    """What the page shows: the trend, the lines, and what the fixes were worth on the bill so far. One workspace's only."""
    today = today or datetime.now(timezone.utc).date()
    only, total_key = _cloud(cloud)
    trend = [dict(day=r["day"], non_compliant=r["non_compliant"], checked=r["checked"], cost_display=money(r["cost_nanos"]) if r["cost_nanos"] is not None else None, cost_nanos=r["cost_nanos"])
             for r in conn.execute("SELECT * FROM (SELECT * FROM gov_ledger_days WHERE rule_key = ? ORDER BY day DESC LIMIT ?) ORDER BY day", (total_key, MAX_DAYS))]
    lines, once = [], {}
    for r in conn.execute(f"SELECT * FROM gov_ledger_events WHERE {only} ORDER BY at DESC, resource_id LIMIT ?", (MAX_LINES,)):
        item = dict(day=r["day"], change=r["change"], instruction=r["instruction"], id=r["resource_id"], account=r["account"], region=r["region"],
                    open_days=(date.fromisoformat(r["day"]) - date.fromisoformat(r["open_since"][:10])).days if r["open_since"] else None,
                    cost_display=money(r["cost_nanos"]) if r["cost_nanos"] is not None else None)
        found = (measured or {}).get((r["kind"], r["account"], r["resource_id"], r["day"])) if r["change"] in ("fixed", "removed") else None
        if found:
            item["measured"] = {"too_early": True} if found["too_early"] else {"too_early": False, "days": found["days"], "before": money(found["before_nanos"]), "after": money(found["after_nanos"]),
                                                                              "less": money(abs(found["less_nanos"])), "more": found["less_nanos"] < 0}
            if not found["too_early"]:
                once.setdefault((r["kind"], r["account"], r["resource_id"]), found["less_nanos"])  # the newest line of a resource; a resource counts once
        lines.append(item)
    count = lambda change: conn.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT kind, account, resource_id FROM gov_ledger_events WHERE change = ? AND {only})", (change,)).fetchone()[0]
    less = sum(once.values())
    return {"state": "ok", "since": trend[0]["day"] if trend else None, "trend": trend, "lines": lines, "fixed": count("fixed"), "removed": count("removed"), "new": count("new"),
            "measured": {"resources": len(once), "less": money(abs(less)), "more": less < 0} if once else None,
            "waiting": sum(1 for line in lines if line.get("measured", {}).get("too_early"))}
