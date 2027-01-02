"""The ledger: what was fixed under a written policy, and what the bill says the fix was worth."""
from datetime import date, datetime, timedelta, timezone

from costlens import store
from costlens.agent import governance_inventory, policy_language, policy_ledger
from costlens.query import policy_costs

from .test_group_clues import bill
from .test_kpi_tracker import line
from .test_server import call, server  # noqa: F401 - fixtures

ONE, KEY = "111111111111", "v1:policy"
DAY1, DAY2, DAY3 = (datetime(2026, 12, d, 9, tzinfo=timezone.utc) for d in (1, 2, 3))


def rule(*resources, key=KEY, whole=True):
    return {"rule_key": key, "instruction": "Mark disks that are not gp3 as non-compliant", "status": "evaluated", "truncated": not whole,
            "resources": [dict(kind="ebs", id=i, account=ONE, region="us-east-1", outcome=o) for i, o in resources]}


def priced(**nanos):
    return {"rules": {KEY: {"nanos": sum(nanos.values()), "item_nanos": {f"{ONE}|us-east-1|{i.replace('_', '-')}": n for i, n in nanos.items()}}}, "total": {"nanos": sum(nanos.values())}}


def test_the_first_evaluation_is_the_start_and_later_changes_become_lines(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    first = rule(("vol-a", "non_compliant"), ("vol-b", "non_compliant"), ("vol-c", "compliant"), ("vol-d", "non_compliant"), ("vol-e", "unknown"))
    assert policy_ledger.record(conn, [first], priced(vol_a=6_000_000_000, vol_b=2_000_000_000), DAY1) == 0  # a start, not three new breaches
    changes = conn.total_changes
    assert policy_ledger.record(conn, [first], priced(vol_a=6_000_000_000, vol_b=2_000_000_000), DAY1) == 0 and conn.total_changes == changes  # nothing changed: nothing written
    # the next day: a is fixed, b is gone, c breaks the policy, d is not known any more, f is new and non-compliant
    second = rule(("vol-a", "compliant"), ("vol-c", "non_compliant"), ("vol-d", "unknown"), ("vol-f", "non_compliant"))
    assert policy_ledger.record(conn, [second], None, DAY2) == 4
    lines = {(r["resource_id"], r["change"]): r for r in conn.execute("SELECT * FROM gov_ledger_events")}
    assert set(lines) == {("vol-a", "fixed"), ("vol-b", "removed"), ("vol-c", "new"), ("vol-f", "new")}  # "not known" is no change: d stays as it was
    assert (lines["vol-a", "fixed"]["cost_nanos"], lines["vol-a", "fixed"]["open_since"][:10], lines["vol-a", "fixed"]["day"], lines["vol-b", "removed"]["cost_nanos"]) == (6_000_000_000, "2026-12-01", "2026-12-02", 2_000_000_000)
    assert policy_ledger.record(conn, [second], None, DAY2) == 0  # the same evaluation again writes no second line
    days = {r["day"]: (r["checked"], r["non_compliant"], r["cost_nanos"]) for r in conn.execute("SELECT * FROM gov_ledger_days WHERE rule_key = ?", (policy_ledger.ALL,))}
    assert days == {"2026-12-01": (5, 3, 8_000_000_000), "2026-12-02": (4, 2, None)}
    # a Region that could not be read: its resources are missing, and nothing is called removed
    assert policy_ledger.record(conn, [rule(("vol-a", "compliant"), whole=False)], None, DAY3) == 0
    assert {r["resource_id"] for r in conn.execute("SELECT * FROM gov_ledger_state WHERE outcome = 'non_compliant'")} == {"vol-c", "vol-d", "vol-f"}
    assert policy_ledger.record(conn, [rule(("vol-a", "compliant"), ("vol-d", "excepted"))], None, DAY3) == 2  # read whole: c and f are gone; an exception is not a fix
    assert conn.execute("SELECT COUNT(*) FROM gov_ledger_events WHERE change = 'removed'").fetchone()[0] == 3


def test_a_fix_is_worth_what_the_bill_says_over_equal_days_before_and_after():
    event = {"day": "2026-12-10"}
    daily = {(date(2026, 11, 20) + timedelta(days=n)).isoformat(): 1_000_000_000 for n in range(20)}  # 1 USD a day until 9 December, nothing after
    daily["2026-12-10"] = 500_000_000  # the day of the line belongs to neither side
    assert policy_ledger.measure(event, daily, date(2026, 12, 12)) == {"too_early": True}  # one day after
    assert policy_ledger.measure(event, daily, date(2026, 12, 14)) == {"too_early": False, "days": 3, "before_nanos": 3_000_000_000, "after_nanos": 0, "less_nanos": 3_000_000_000}
    late = policy_ledger.measure(event, daily, date(2027, 3, 1))
    assert (late["days"], late["before_nanos"]) == (30, 20_000_000_000)  # 30 days at most, so a line's worth is final after a month
    daily["2026-12-12"] = 4_000_000_000
    assert policy_ledger.measure(event, daily, date(2026, 12, 14))["less_nanos"] == -1_000_000_000  # the cost went up: said as it is
    assert policy_ledger.measure(event, None, date(2026, 12, 20)) is None  # never on the bill: nothing to say


def test_the_page_counts_a_resource_once_and_says_what_is_too_early(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    other = "v1:other"
    for key in (KEY, other):
        policy_ledger.record(conn, [rule(("vol-a", "non_compliant"), ("vol-b", "non_compliant"), key=key)], None, DAY1)
        policy_ledger.record(conn, [rule(("vol-a", "compliant"), ("vol-b", "compliant"), key=key)], None, DAY2)
    today = date(2026, 12, 20)
    assert [(e["resource_id"], e["change"]) for e in policy_ledger.closed(conn, today)] == [("vol-a", "fixed"), ("vol-a", "fixed"), ("vol-b", "fixed"), ("vol-b", "fixed")]
    assert policy_ledger.closed(conn, date(2027, 3, 1)) == []  # measured for 60 days after the line
    measured = {("ebs", ONE, "vol-a", "2026-12-02"): {"too_early": False, "days": 17, "before_nanos": 5_000_000_000, "after_nanos": 1_000_000_000, "less_nanos": 4_000_000_000},
                ("ebs", ONE, "vol-b", "2026-12-02"): {"too_early": True}}
    made = policy_ledger.view(conn, measured, today, policy_costs.money)
    assert (made["since"], made["fixed"], made["removed"], made["new"], made["waiting"]) == ("2026-12-01", 2, 0, 0, 2) and made["measured"] == {"resources": 1, "less": "$4.00", "more": False}
    assert made["lines"][0]["measured"] == {"too_early": False, "days": 17, "before": "$5.00", "after": "$1.00", "less": "$4.00", "more": False} and made["lines"][0]["open_days"] == 1
    assert [d["non_compliant"] for d in made["trend"]] == [2, 0]
    empty = policy_ledger.view(store.connect(tmp_path / "e.sqlite"), None, today, policy_costs.money)
    assert (empty["since"], empty["lines"], empty["measured"]) == (None, [], None)


def test_the_bill_gives_the_cost_of_a_resource_day_by_day():
    lines = [line("AmazonEC2", "EBS:VolumeUsage.gp2", 2, day="2026-11-10", resource="vol-0bb", line_item_usage_account_id=ONE),
             line("AmazonEC2", "EBS:VolumeUsage.gp2", 3, day="2026-11-10", resource="vol-0bb", line_item_usage_account_id=ONE),
             line("AmazonEC2", "EBS:VolumeUsage.gp3", 1, day="2026-11-12", resource="vol-0bb", line_item_usage_account_id=ONE),
             line("AmazonEC2", "EBS:VolumeUsage.gp2", 9, day="2026-11-10", resource="vol-0bb", line_item_usage_account_id="222222222222")]
    found = policy_costs.athena_days(bill(lines), [{"kind": "ebs", "account": ONE, "id": "vol-0bb"}, {"kind": "ebs", "account": ONE, "id": "vol-0zz"}], date(2026, 10, 1), date(2026, 12, 1))
    assert found == [{"2026-11-10": 5_000_000_000, "2026-11-12": 1_000_000_000}, None]


class Aws:
    runtime = "python3.9"

    def describe_regions(self, **kw):
        return {"Regions": [{"RegionName": "us-east-1"}]}

    def list_functions(self, **kw):
        return {"Functions": [{"FunctionName": "old", "Runtime": Aws.runtime}, {"FunctionName": "new", "Runtime": "python3.12"}]}


def test_opening_govern_keeps_the_ledger_and_the_ledger_page_reads_it(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    spec = {"service": "lambda", "any_of": [[{"field": "runtime", "op": "eq", "value": "python3.9"}]]}
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "governance", lambda: {"state": "ok", "registered_accounts": [ONE], "violations": [], "guardrails": [], "policies": [], "totals": {}})
    monkeypatch.setattr(app.cloud_app, "compile_policy", lambda text: spec)
    monkeypatch.setattr(governance_inventory, "_read_role", lambda: (lambda api, account, region: Aws()))
    monkeypatch.setattr(app.cloud_app, "resource_costs", lambda resources, group="": {"status": "ok", "window": None, "left_out": 0, "costs": [{"nanos": 3_100_000_000, "groups": {"": 3_100_000_000}} if r["id"] == "old" else None for r in resources]})
    monkeypatch.setattr(app.cloud_app, "resource_days", lambda resources: [None for _ in resources])
    assert call(server, "GET", "/api/govern/ledger")[1]["since"] is None  # nothing evaluated yet
    monkeypatch.setattr(Aws, "runtime", "python3.9")
    status, saved, _ = call(server, "POST", "/api/govern/rules", {"instruction": "old python"})
    assert status == 200 and saved["authored_rules"][0]["failed"] == [f"old ({ONE}, us-east-1)"] and "resources" not in saved["authored_rules"][0]
    assert call(server, "GET", "/api/govern/costs")[1]["total"]["display"] == "$3.10" and "item_nanos" not in str(call(server, "GET", "/api/govern/costs")[1])
    started = call(server, "GET", "/api/govern/ledger")[1]
    assert started["lines"] == [] and [(d["non_compliant"], d["cost_display"]) for d in started["trend"]] == [(1, "$3.10")]  # the start: one resource outside policy, no line
    monkeypatch.setattr(Aws, "runtime", "python3.13")  # somebody fixes the function
    assert call(server, "GET", "/api/govern")[1]["authored_rules"][0]["failed"] == []
    after = call(server, "GET", "/api/govern/ledger")[1]
    fixed = after["lines"][0]
    assert (after["fixed"], fixed["change"], fixed["id"], fixed["cost_display"], fixed["instruction"], fixed["open_days"]) == (1, "fixed", "old", "$3.10", "old python", 0) and after["trend"][-1]["non_compliant"] == 0
    assert "measured" not in fixed and after["measured"] is None  # the bill does not show the function: nothing is claimed
