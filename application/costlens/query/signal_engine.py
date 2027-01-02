"""Signal engine for usage-type rules evaluated from hourly CUR (CloudWatch, EC2-Other).

A rule filters CUR line items by usage-type patterns and is evaluated per account and Region, optionally per
resource ID, usage type, or usage type and operation ("level"). One Athena query computes every signal for all
rules of a rule set; `evaluate` applies each rule's base conditions (all must hold) and triggers (at least one).

Definitions (shared by all rule sets):
  latest 7 days       the 7 complete days ending on the last complete CUR day; "previous 7 days" are the 7 before
  latest / previous 14 the same for 14-day comparisons
  projected monthly   latest 7-day cost × 30 / 7
  growth              (latest − previous) / previous; usage that is new in the latest period counts as growth
  same-hour baseline  average value in that hour of the day over the 28 days before the latest 7 days
  business hours      Monday–Friday, 08:00–18:00 UTC (CUR hours are UTC)
  non-production      an account whose name contains one of the rule's non_prod_account_words
  percentile          of the account's (or, for key_percentile, the item's) 28-day cost among all with that usage
  parent share        the item's 28-day cost as a share of the rule set's total (e.g. EC2-Other) in the account and Region
"""
from __future__ import annotations

from datetime import timedelta

LOOKBACK_DAYS = 35
BUSINESS_START, BUSINESS_END = 8, 18
UNMAPPED = "<unmapped>"
LEVELS = ("account_region", "resource", "usage_type", "usage_op")
NONE_KEY = "(no resource id)"

TRIGGER_TEXT = {
    "projected_growth": "projected monthly cost ≥ ${min_projected_usd:g} with cost growth ≥ {growth_pct:g}%",
    "growth_increase": "cost growth ≥ {growth_pct:g}% and ≥ ${min_increase_usd:g} week on week",
    "usage_growth_increase": "usage growth ≥ {usage_growth_pct:g}% and ≥ {min_usage_increase:g} units week on week",
    "added_projected": "added cost ≥ ${min_added_usd:g} a month compared with the previous week",
    "non_prod_persistent": "charges on ≥ {non_prod_days:g} days in a non-production account",
    "np_projected": "non-production cost ≥ ${min_np_projected_usd:g} a month",
    "off_hours_projected": "out-of-hours cost ≥ ${min_off_hours_usd:g} a month",
    "more_than_daily": "more than one run a day on every day of the last 7",
    "dest_overlap": "≥ {overlap_pct:g}% of delivery hours with two or more destinations",
    "ref_overlap": "≥ {overlap_pct:g}% of {corr_label} hours overlap",
    "low_week": "≥ {min_hours7:g} billed hours in 7 days with < {max_gb_7d:g} GB processed in total",
    "low_units": "≥ {min_hours7:g} billed hours in 7 days with < {max_units_per_day:g} {pair_label} per day",
    "ref_parent_share": "{split_label} ≥ {ref_parent_share_pct:g}% of {parent_label} cost",
    "months_repeat": "charges in at least {min_months:g} months",
    "cost7_min": "latest 7-day cost ≥ ${min_cost7_usd:g}", "projected": "projected monthly cost ≥ ${min_projected_usd:g}",
    "cost28_min": "30-day cost ≥ ${min_cost28_usd:g}",
    "growth": "cost growth ≥ {growth_pct:g}%", "increase": "cost increase ≥ ${min_increase_usd:g}",
    "usage_growth": "usage growth ≥ {usage_growth_pct:g}%", "percentile": "account above the {percentile:g}th percentile",
    "key_percentile": "above the {key_percentile:g}th percentile of comparable items",
    "org_share": "≥ {org_share_pct:g}% of organization-wide cost", "parent_share": "≥ {parent_share_pct:g}% of {parent_label} cost in the account and Region",
    "hourly_2x": "an hour at ≥ {baseline_multiple:g}× the same-hour 28-day baseline",
    "every_hour_days": "usage in every hour for ≥ {every_hour_days:g} consecutive days", "off_hours": "≥ {off_hours_pct:g}% of usage outside business hours",
    "persistent": "usage on ≥ {persistent_days:g} days", "days30": "charges on ≥ {min_days:g} days in the last 30",
    "non_prod": "non-production account",
    "non_prod_share": "non-production accounts ≥ {non_prod_share_pct:g}% of organization-wide cost",
    "spike": "≥ {min_consecutive_hours:g} consecutive hours at ≥ {baseline_multiple:g}× the same-hour baseline and ≥ {min_excess:g} above it",
    "storage_growth": "stored volume up ≥ {storage_growth_pct:g}% over 14 days without returning to baseline",
    "growth14_hold": "14-day cost growth ≥ {growth14_pct:g}% without returning to baseline",
    "recurring": "usage in ≥ {recurring_hours_pct:g}% of the hours of the latest 7 days", "usage_run": "≥ {min_consecutive_hours:g} consecutive hours of use",
    "day_run": "usage on ≥ {min_consecutive_days:g} consecutive days",
    "days7": "use on ≥ {min_days_in_7:g} of the last 7 days", "ref_growth_gap": "growth gap ≥ {growth_gap_points:g} percentage points",
    "destinations": "≥ {min_destinations:g} delivery destinations in the account and Region", "standard_share": "Standard-class delivery ≥ {standard_share_pct:g}% of delivery cost",
    "off_hours_2x": "an hour outside business hours at ≥ {baseline_multiple:g}× the same-hour baseline",
    "new_key": "not billed in the previous 28 days and ≥ ${min_new_cost7_usd:g} in the latest 7 days",
    "new_key_run": "not billed in the previous 28 days and used for ≥ {min_consecutive_hours:g} consecutive hours",
    "level_shift": "≥ {min_elevated_hours:g} hours at ≥ {level_abs:g} units and ≥ {level_pct:g}% above the previous 7-day average",
    "pair_gap": "≥ {min_zero_hours:g} consecutive hours billed with no {pair_label}",
    "ref_corr": "hourly correlation with {corr_label} ≥ {min_correlation:g}",
    "ref_hours_share": "charges in ≥ {active_hours_pct:g}% of {ref_label} hours over 7 days",
    "ref_cost_share": "cost ≥ {ref_share_pct:g}% of {ref_label} cost",
    "low_daily": "≥ {min_hours7:g} billed hours in 7 days with < {max_gb_per_day:g} GB processed per day",
    "no_resource": "no resource ID",
}


def _n(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _growth(now, before):
    if before > 0:
        return (now - before) / before * 100
    return float("inf") if now > 0 else 0.0


def parameter_specs(spec):
    """Rules-table parameters: numbers as (default, min, max), word lists as lists."""
    out = {}
    for name, value in spec["params"].items():
        if isinstance(value, list):
            out[name] = value
        elif isinstance(value, str):
            continue
        elif name.endswith("_pct") or name in ("percentile", "key_percentile"):
            out[name] = (value, 0, 100)
        elif name == "min_correlation":
            out[name] = (value, -1, 1)
        else:
            out[name] = (value, 0, 1000000)
    return out


def describe(spec, scope_label):
    p = {k: (v if not isinstance(v, list) else "the configured words") for k, v in spec["params"].items()}
    p.setdefault("parent_label", spec.get("parent_label", "total"))
    p.setdefault("min_excess", p.get("min_excess_gb", 0))
    for key in ("pair_label", "corr_label", "ref_label", "split_label"):
        p.setdefault(key, spec.get(key, "the reference usage"))
    base = " and ".join(TRIGGER_TEXT[t].format(**p) for t in spec["base"]) or None
    any_ = " or ".join(TRIGGER_TEXT[t].format(**p) for t in spec["any"]) or None
    level = {"account_region": "per account and Region", "resource": "per resource ID", "usage_type": "per usage type",
             "usage_op": "per usage type and operation"}[spec.get("level", "account_region")]
    usage = ", ".join("unmapped usage types" if n == UNMAPPED else n for n in spec["main"])
    test = (f"{scope_label} usage types {usage}{' (each evaluated separately)' if spec.get('separate') else ''}, {level}: "
            + (base or "") + (" and at least one of: " if base and any_ else "" if base else "any of: ") + (any_ or "") + ".")
    return test + (" " + spec["not_measured"] if spec.get("not_measured") else "")


def build_sql(rules, table, where, through, nonprod_accounts, literal, max_rows, scope_sql, unmapped_sql=None, parent_sql=None,
              special=None, exact=None, contains=False, main_scope_sql=None):
    """One query over `rules` (dict id -> spec) returning every signal per rule, group, account, Region and key."""
    values = []
    for rule_id, spec in rules.items():
        lvl, metric = spec.get("level", "account_region"), spec.get("metric", "u")
        ex = float(spec["params"].get("min_excess", spec["params"].get("min_excess_gb", 0)) or 0)
        la, lp = float(spec["params"].get("level_abs", 0) or 0), float(spec["params"].get("level_pct", 0) or 0)
        for name in spec["main"]:
            values.append((rule_id, name if spec.get("separate") else "all", name, lvl, metric, ex, la, lp))
        for ref, names in (spec.get("refs") or {}).items():
            values += [(rule_id, "ref:" + ref, n, lvl, metric, ex, la, lp) for n in names]
    special = dict(special or {})
    if unmapped_sql:
        special.setdefault(UNMAPPED, unmapped_sql)
    exact = set(exact or ())

    def pattern(rule_id, name):
        if name in special:
            return name
        return "%" + name + ("%" if contains and rule_id not in exact else "")
    spec_values = ", ".join(f"({literal(r)}, {literal(g)}, {literal(pattern(r, n))}, {literal(lv)}, {literal(m)}, "
                            f"{ex!r}, {la!r}, {lp!r})" for r, g, n, lv, m, ex, la, lp in values)
    np_values = ", ".join(f"({literal(a)})" for a in sorted(nonprod_accounts)) or "('000000000000')"
    d = lambda days: f"DATE {literal((through - timedelta(days=days)).isoformat())}"
    l7, p7, l14, p14, l28, l30, b0 = d(6), d(13), d(13), d(27), d(27), d(29), d(34)
    off = f"NOT (dow <= 5 AND hod >= {BUSINESS_START} AND hod < {BUSINESS_END})"
    keys = "rule, grp, account_id, region, k"
    on = lambda a, b, cols=("rule", "grp", "account_id", "region", "k"): " AND ".join(f"{a}.{c} = {b}.{c}" for c in cols)
    markers = ", ".join(literal(m) for m in special) or "''"
    match = f"line_item_usage_type LIKE s.pat AND s.pat NOT IN ({markers})"
    if main_scope_sql:
        match += f" AND (s.grp LIKE 'ref:%' OR ({main_scope_sql}))"
    match = "((" + match + ")" + "".join(f" OR (s.pat = {literal(m)} AND ({cond}))" for m, cond in special.items()) + ")"
    key_sql = (f"CASE s.lvl WHEN 'resource' THEN coalesce(nullif(line_item_resource_id, ''), '{NONE_KEY}') "
               f"WHEN 'usage_type' THEN line_item_usage_type WHEN 'usage_op' THEN line_item_usage_type || ' | ' || coalesce(line_item_operation, '') "
               f"ELSE '' END")
    parent = (f"pa AS (SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, sum(line_item_unblended_cost) AS parent28 "
              f"FROM {table} WHERE {where} AND ({parent_sql}) AND date(line_item_usage_start_date) >= {l28} "
              f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2), ") if parent_sql else \
        "pa AS (SELECT '' AS account_id, '' AS region, 0.0 AS parent28), "
    # Athena inlines CTEs, so every CTE that reads the table again rescans CUR. Signals are therefore computed in a
    # linear chain of window stages over a single scan (plus one scan for the parent total).
    part, hour_part = f"PARTITION BY {keys}", "PARTITION BY rule, account_id, region, k"
    run_len = lambda flag, grp_col, by=part: f"CASE WHEN {flag} THEN count(*) OVER ({by}, {flag}, {grp_col}) END"
    sql = (
        f"WITH spec(rule, grp, pat, lvl, metric, ex, la, lp) AS (VALUES {spec_values}), np(account_id) AS (VALUES {np_values}), {parent}"
        f"f AS (SELECT s.rule, s.grp, s.metric, s.ex, s.la, s.lp, line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, "
        f"{key_sql} AS k, date_trunc('hour', line_item_usage_start_date) AS h, sum(line_item_unblended_cost) AS c, sum(line_item_usage_amount) AS u "
        f"FROM {table} JOIN spec s ON {match} WHERE {where} AND ({scope_sql}) "
        f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10), "
        f"k1 AS (SELECT *, date(h) AS d, hour(h) AS hod, day_of_week(h) AS dow, CAST(to_unixtime(h) / 3600 AS bigint) AS hix, "
        f"CASE WHEN metric = 'c' THEN c ELSE u END AS v FROM f), "
        f"k2 AS (SELECT *, sum(CASE WHEN d >= {b0} AND d < {l7} THEN v ELSE 0 END) OVER ({part}, hod) / 28.0 AS bu, "
        f"sum(CASE WHEN d >= {p7} AND d < {l7} THEN u ELSE 0 END) OVER ({part}) / 168.0 AS pbu, "
        f"sum(CASE WHEN grp NOT LIKE 'ref:%' THEN u ELSE 0 END) OVER ({hour_part}, hix) AS mu, "
        f"sum(CASE WHEN grp = 'ref:pair' THEN u ELSE 0 END) OVER ({hour_part}, hix) AS pu, "
        f"sum(CASE WHEN grp = 'ref:a' THEN v ELSE 0 END) OVER ({hour_part}, hix) AS av, "
        f"sum(CASE WHEN grp = 'ref:b' THEN v ELSE 0 END) OVER ({hour_part}, hix) AS bv, "
        f"row_number() OVER ({hour_part}, hix ORDER BY grp) AS hrep, "
        f"sum(CASE WHEN grp LIKE 'ref:dest:%' AND u > 0 THEN 1 ELSE 0 END) OVER ({hour_part}, hix) AS ndest, "
        f"sum(u) OVER ({part}, d) AS du, sum(c) OVER ({part}, d) AS dc, sum(CASE WHEN u > 0 THEN 1 ELSE 0 END) OVER ({part}, d) AS dh, "
        f"row_number() OVER ({part}, d ORDER BY hix) AS drep FROM k1), "
        f"k3 AS (SELECT *, (d >= {l7} AND v >= 2 * bu AND v - bu >= ex) AS fs, (u > 0) AS fu, "
        f"(d >= {l7} AND la > 0 AND u >= pbu + la AND u >= pbu * (1 + lp / 100)) AS fl, (hrep = 1 AND mu > 0 AND pu = 0) AS fz, "
        f"(drep = 1 AND dh >= 24) AS ffd, (drep = 1 AND du > 0) AS fdr, "
        f"corr(CASE WHEN hrep = 1 THEN av END, CASE WHEN hrep = 1 THEN bv END) OVER ({hour_part}) AS cor_k FROM k2), "
        f"k4 AS (SELECT *, hix - row_number() OVER ({part}, fs ORDER BY hix) AS gs, hix - row_number() OVER ({part}, fu ORDER BY hix) AS gu, "
        f"hix - row_number() OVER ({part}, fl ORDER BY hix) AS gl, hix - row_number() OVER ({hour_part}, fz ORDER BY hix) AS gz, "
        f"date_diff('day', DATE '1970-01-01', d) - row_number() OVER ({part}, ffd ORDER BY hix) AS gfd, "
        f"date_diff('day', DATE '1970-01-01', d) - row_number() OVER ({part}, fdr ORDER BY hix) AS gdr FROM k3), "
        f"k5 AS (SELECT *, {run_len('fs', 'gs')} AS ls, {run_len('fu', 'gu')} AS lu, {run_len('fl', 'gl')} AS ll, "
        f"{run_len('fz', 'gz', hour_part)} AS lz, {run_len('ffd', 'gfd')} AS lfd, {run_len('fdr', 'gdr')} AS ldr FROM k4), "
        f"m AS (SELECT {keys}, sum(CASE WHEN d >= {l7} THEN c ELSE 0 END) AS cost7, sum(CASE WHEN d >= {p7} AND d < {l7} THEN c ELSE 0 END) AS prev7, "
        f"sum(CASE WHEN d >= {l7} THEN u ELSE 0 END) AS usage7, sum(CASE WHEN d >= {p7} AND d < {l7} THEN u ELSE 0 END) AS prevu7, "
        f"sum(CASE WHEN d >= {l14} THEN c ELSE 0 END) AS cost14, sum(CASE WHEN d >= {p14} AND d < {l14} THEN c ELSE 0 END) AS prev14, "
        f"sum(CASE WHEN d >= {l14} THEN u ELSE 0 END) AS usage14, sum(CASE WHEN d < {l7} THEN c ELSE 0 END) AS prior28, "
        f"sum(CASE WHEN d >= {l28} THEN c ELSE 0 END) AS cost28, count(DISTINCT CASE WHEN du > 0 THEN d END) AS days_used, "
        f"count(DISTINCT CASE WHEN dc > 0 AND d >= {l30} THEN d END) AS days30, count(DISTINCT CASE WHEN du > 0 AND d >= {l7} THEN d END) AS days7, "
        f"sum(CASE WHEN d = {d(0)} THEN u ELSE 0 END) AS u_last, sum(CASE WHEN d = {d(14)} THEN u ELSE 0 END) AS u_14ago, "
        f"avg(CASE WHEN drep = 1 AND d >= {p14} AND d < {l14} THEN du END) AS u_base14, min(CASE WHEN drep = 1 AND d >= {d(2)} THEN du END) AS u_min3, "
        f"sum(CASE WHEN d >= {l28} THEN u ELSE 0 END) AS u28, sum(CASE WHEN d >= {l28} AND {off} THEN u ELSE 0 END) AS u28_off, "
        f"count_if(d >= {l7} AND u > 0) AS hours7, max(ls) AS spike_run, max(lu) AS usage_run, max(ll) AS level_run, "
        f"max(lfd) AS full_day_run, max(ldr) AS day_run, max(lz) AS zr_k, max(cor_k) AS cor_k, "
        f"count_if(hrep = 1 AND d >= {l28} AND ndest >= 2) AS d2_k, count_if(hrep = 1 AND d >= {l28} AND ndest >= 1) AS d1_k, "
        f"count_if(hrep = 1 AND d >= {l28} AND bv > 0) AS bh_k, count_if(hrep = 1 AND d >= {l28} AND av > 0 AND bv > 0) AS abh_k, "
        f"max(CASE WHEN d >= {l7} AND bu > 0 THEN v / bu END) AS max_ratio, max(CASE WHEN d >= {l7} AND bu > 0 AND {off} THEN v / bu END) AS max_off_ratio "
        f"FROM k5 GROUP BY 1, 2, 3, 4, 5), "
        f"w1 AS (SELECT *, max(zr_k) OVER ({hour_part}) AS zero_run, sum(d2_k) OVER ({hour_part}) AS dest2_h, sum(d1_k) OVER ({hour_part}) AS dest_h, "
        f"sum(bh_k) OVER ({hour_part}) AS b_h, sum(abh_k) OVER ({hour_part}) AS ab_h, sum(cost28) OVER (PARTITION BY rule, grp, account_id) AS acct28, "
        f"sum(cost28) OVER (PARTITION BY rule, grp) AS org28, "
        f"sum(CASE WHEN npf THEN cost28 ELSE 0 END) OVER (PARTITION BY rule, grp) AS np28, "
        f"percent_rank() OVER (PARTITION BY rule, grp ORDER BY round(cost28, 4)) AS kpr, "
        f"row_number() OVER (PARTITION BY rule, grp, account_id ORDER BY region, k) AS arep "
        f"FROM (SELECT m.*, n.account_id IS NOT NULL AS npf FROM m LEFT JOIN np n ON m.account_id = n.account_id)), "
        f"w2 AS (SELECT *, CASE WHEN arep = 1 THEN percent_rank() OVER (PARTITION BY rule, grp, arep = 1 ORDER BY round(acct28, 4)) END AS pr_rep FROM w1), "
        f"w AS (SELECT *, max(pr_rep) OVER (PARTITION BY rule, grp, account_id) AS pr FROM w2) "
        f"SELECT w.rule, w.grp, w.account_id, w.region, w.k, "
        + ", ".join(f"CAST({c} AS VARCHAR) AS {alias}" for c, alias in (
            ("w.cost7", "cost7"), ("w.prev7", "prev7"), ("w.usage7", "usage7"), ("w.prevu7", "prevu7"), ("w.cost14", "cost14"),
            ("w.prev14", "prev14"), ("w.usage14", "usage14"), ("w.prior28", "prior28"), ("w.cost28", "cost28"), ("w.days_used", "days_used"),
            ("w.days30", "days30"), ("w.days7", "days7"), ("w.u_last", "u_last"), ("w.u_14ago", "u_14ago"), ("w.u_base14", "u_base14"),
            ("w.u_min3", "u_min3"), ("w.u28", "u28"), ("w.u28_off", "u28_off"), ("w.hours7", "hours7"), ("w.spike_run", "spike_run"),
            ("w.usage_run", "usage_run"), ("w.level_run", "level_run"),
            ("CASE WHEN w.grp NOT LIKE 'ref:%' THEN w.zero_run END", "zero_run"), ("CASE WHEN w.grp NOT LIKE 'ref:%' THEN w.cor_k END", "cor"),
            ("w.max_ratio", "max_ratio"), ("w.max_off_ratio", "max_off_ratio"), ("w.full_day_run", "full_day_run"), ("w.day_run", "day_run"),
            ("w.dest2_h", "dest2_h"), ("w.dest_h", "dest_h"), ("w.b_h", "b_h"), ("w.ab_h", "ab_h"), ("w.acct28", "acct28"), ("w.pr", "pr"), ("w.kpr", "kpr"), ("w.org28", "org28"), ("w.np28", "np28"), ("pa.parent28", "parent28")))
        + f" FROM w LEFT JOIN pa ON w.account_id = pa.account_id AND w.region = pa.region "
        f"WHERE w.cost28 >= 0.5 OR w.cost7 >= 0.1 OR (w.grp LIKE 'ref:%' AND w.usage14 > 0) ORDER BY w.rule, w.cost28 DESC LIMIT {max_rows}")
    return sql


def evaluate(rules, rows, param, is_non_prod, extra=None):
    """Findings from the query rows. param(rule, name) returns the rule's (table) parameter.
    extra(rule_id, row, refs) may return False to drop a finding (rule-specific filters such as a Compute Optimizer join)."""
    by_key, refs = {}, {}
    for r in rows:
        key = (r["rule"], r["account_id"], r["region"], r.get("k") or "")
        if r["grp"].startswith("ref:"):
            refs.setdefault(key, {})[r["grp"][4:]] = r
        else:
            by_key.setdefault(key, []).append(r)
    findings = []
    for (rule_id, account, region, k), groups in by_key.items():
        spec = rules.get(rule_id)
        if spec is None:
            continue
        p = lambda name: param(rule_id, name)
        rr = refs.get((rule_id, account, region, k), {})
        for r in groups:
            cost7, prev7, cost28 = _n(r["cost7"]), _n(r["prev7"]), _n(r["cost28"])
            projected = cost7 * 30 / 7
            growth, usage_growth = _growth(cost7, prev7), _growth(_n(r["usage7"]), _n(r["prevu7"]))
            growth14 = _growth(_n(r.get("cost14")), _n(r.get("prev14")))
            org28, np28, acct28 = _n(r["org28"]), _n(r["np28"]), _n(r["acct28"])
            parent28 = _n(r.get("parent28"))
            u_last, u_14, u_min3, u_base14 = _n(r["u_last"]), _n(r["u_14ago"]), _n(r["u_min3"]), _n(r.get("u_base14"))
            ref_growth = {name: _growth(_n(v["cost7"]), _n(v["prev7"])) for name, v in rr.items()}
            gap = spec.get("gap")
            gap_points = 0.0
            if gap:
                a = growth if gap[0] == "main" else ref_growth.get(gap[0], 0.0)
                b_ = ref_growth.get(gap[1], 0.0)
                gap_points = (a - b_) if all(v != float("inf") for v in (a, b_)) else (float("inf") if a == float("inf") and b_ != float("inf") else 0.0)
            non_prod = is_non_prod(rule_id, account)
            dest = [name[5:] for name, v in rr.items() if name.startswith("dest:") and _n(v["cost28"]) > 0]
            standard_share = _n(rr["standard"]["cost28"]) / cost28 * 100 if "standard" in rr and cost28 else 0.0
            ref = rr.get("ref") or {}
            bytes_ref = rr.get("pair") or rr.get("bytes") or {}
            tests = {
                "cost7_min": lambda: cost7 >= p("min_cost7_usd"),
                "cost28_min": lambda: cost28 >= p("min_cost28_usd"),
                "projected": lambda: projected >= p("min_projected_usd"),
                "growth": lambda: growth >= p("growth_pct"),
                "increase": lambda: cost7 - prev7 >= p("min_increase_usd"),
                "usage_growth": lambda: usage_growth >= p("usage_growth_pct"),
                "percentile": lambda: _n(r["pr"]) * 100 > p("percentile"),
                "key_percentile": lambda: _n(r.get("kpr")) * 100 > p("key_percentile"),
                "org_share": lambda: org28 > 0 and acct28 / org28 * 100 >= p("org_share_pct"),
                "parent_share": lambda: parent28 > 0 and cost28 / parent28 * 100 >= p("parent_share_pct"),
                "hourly_2x": lambda: _n(r["max_ratio"]) >= p("baseline_multiple"),
                "every_hour_days": lambda: _n(r["full_day_run"]) >= p("every_hour_days"),
                "off_hours": lambda: _n(r["u28"]) > 0 and _n(r["u28_off"]) / _n(r["u28"]) * 100 >= p("off_hours_pct"),
                "persistent": lambda: _n(r["days_used"]) >= p("persistent_days"),
                "days30": lambda: _n(r.get("days30")) >= p("min_days"),
                "non_prod": lambda: non_prod,
                "non_prod_share": lambda: non_prod and org28 > 0 and np28 / org28 * 100 >= p("non_prod_share_pct"),
                "spike": lambda: _n(r["spike_run"]) >= p("min_consecutive_hours"),
                "storage_growth": lambda: u_14 > 0 and u_last >= u_14 * (1 + p("storage_growth_pct") / 100)
                                          and u_min3 >= u_14 * (1 + p("storage_growth_pct") / 100),
                "growth14_hold": lambda: growth14 >= p("growth14_pct") and u_base14 > 0 and u_min3 >= u_base14 * (1 + p("growth14_pct") / 100),
                "recurring": lambda: _n(r["hours7"]) / 168 * 100 >= p("recurring_hours_pct"),
                "usage_run": lambda: _n(r["usage_run"]) >= p("min_consecutive_hours"),
                "day_run": lambda: _n(r.get("day_run")) >= p("min_consecutive_days"),
                "days7": lambda: _n(r["days7"]) >= p("min_days_in_7"),
                "ref_growth_gap": lambda: gap_points >= p("growth_gap_points"),
                "destinations": lambda: len(dest) >= p("min_destinations"),
                "standard_share": lambda: standard_share >= p("standard_share_pct"),
                "off_hours_2x": lambda: _n(r["max_off_ratio"]) >= p("baseline_multiple"),
                "new_key": lambda: _n(r.get("prior28")) == 0 and cost7 >= p("min_new_cost7_usd"),
                "new_key_run": lambda: _n(r.get("prior28")) == 0 and _n(r["usage_run"]) >= p("min_consecutive_hours"),
                "level_shift": lambda: _n(r.get("level_run")) >= p("min_elevated_hours"),
                "pair_gap": lambda: _n(r.get("zero_run")) >= p("min_zero_hours"),
                "ref_corr": lambda: r.get("cor") not in (None, "") and _n(r.get("cor")) >= p("min_correlation"),
                "ref_hours_share": lambda: _n(ref.get("hours7")) > 0 and _n(r["hours7"]) / _n(ref.get("hours7")) * 100 >= p("active_hours_pct"),
                "ref_cost_share": lambda: _n(ref.get("cost28")) > 0 and cost28 / _n(ref.get("cost28")) * 100 >= p("ref_share_pct"),
                "low_daily": lambda: _n(r["hours7"]) >= p("min_hours7") and _n(bytes_ref.get("usage7")) / 7 < p("max_gb_per_day"),
                "no_resource": lambda: k == NONE_KEY,
                "projected_growth": lambda: projected >= p("min_projected_usd") and growth >= p("growth_pct"),
                "growth_increase": lambda: growth >= p("growth_pct") and cost7 - prev7 >= p("min_increase_usd"),
                "usage_growth_increase": lambda: usage_growth >= p("usage_growth_pct") and _n(r["usage7"]) - _n(r["prevu7"]) >= p("min_usage_increase"),
                "added_projected": lambda: (cost7 - prev7) * 30 / 7 >= p("min_added_usd"),
                "non_prod_persistent": lambda: non_prod and _n(r["days_used"]) >= p("non_prod_days"),
                "np_projected": lambda: non_prod and np28 * 30 / 28 >= p("min_np_projected_usd"),
                "off_hours_projected": lambda: _n(r["u28"]) > 0 and projected * _n(r["u28_off"]) / _n(r["u28"]) >= p("min_off_hours_usd"),
                "more_than_daily": lambda: _n(r["days7"]) >= 7 and _n(r["usage7"]) > 7,
                "dest_overlap": lambda: _n(r.get("dest_h")) > 0 and _n(r.get("dest2_h")) / _n(r.get("dest_h")) * 100 >= p("overlap_pct"),
                "ref_overlap": lambda: _n(r.get("b_h")) > 0 and _n(r.get("ab_h")) / _n(r.get("b_h")) * 100 >= p("overlap_pct"),
                "low_week": lambda: _n(r["hours7"]) >= p("min_hours7") and _n(bytes_ref.get("usage7")) < p("max_gb_7d"),
                "low_units": lambda: _n(r["hours7"]) >= p("min_hours7") and _n(bytes_ref.get("usage7")) / 7 < p("max_units_per_day"),
                "ref_parent_share": lambda: parent28 > 0 and _n((rr.get("split") or {}).get("cost28")) / parent28 * 100 >= p("ref_parent_share_pct"),
                "months_repeat": lambda: False,
            }
            base_ok = all(tests[t]() for t in spec["base"])
            hits = [t for t in spec["any"] if tests[t]()]
            if not base_ok or (spec["any"] and not hits) or (not spec["base"] and not hits):
                continue
            if cost7 <= 0 and cost28 <= 0:
                continue
            if extra is not None and extra(rule_id, r, rr) is False:
                continue
            fmt = {name: (v if not isinstance(v, list) else 0) for name, v in spec["params"].items()}
            fmt.update({name: p(name) for name, v in spec["params"].items() if not isinstance(v, (list, str))})
            for key in ("parent_label", "pair_label", "corr_label", "ref_label", "split_label"):
                fmt.setdefault(key, spec.get(key, "the reference usage"))
            fmt.setdefault("min_excess", fmt.get("min_excess_gb", 0))
            met = [TRIGGER_TEXT[t].format(**fmt) for t in spec["base"] + hits]
            facts = [f"latest 7 days ${cost7:,.2f} vs previous 7 days ${prev7:,.2f} "
                     f"({'new' if growth == float('inf') else f'{growth:+.0f}%'}), projected ${projected:,.0f}/month"]
            if "percentile" in hits or "org_share" in hits:
                facts.append(f"account share {acct28 / org28 * 100 if org28 else 0:.0f}% of ${org28:,.0f} (28 days), percentile {_n(r['pr']) * 100:.0f}")
            if "key_percentile" in hits:
                facts.append(f"percentile {_n(r.get('kpr')) * 100:.0f} among comparable items")
            if "parent_share" in hits:
                facts.append(f"{cost28 / parent28 * 100:.0f}% of ${parent28:,.0f} {spec.get('parent_label', 'total')} cost (28 days)")
            if "non_prod_share" in hits:
                facts.append(f"non-production {np28 / org28 * 100:.0f}% of organization cost")
            if {"hourly_2x", "off_hours_2x", "spike"} & set(spec["base"] + hits):
                facts.append(f"peak hour {_n(r['max_ratio']):.1f}× its same-hour baseline" + (f", {int(_n(r['spike_run']))} consecutive spike hours" if "spike" in spec["base"] else ""))
            if "destinations" in hits or "standard_share" in hits:
                facts.append(f"destinations: {', '.join(dest) or 'none'}; Standard-class share {standard_share:.0f}%")
            if "ref_growth_gap" in hits:
                facts.append(f"growth gap {gap_points:.0f} points ({gap[0]} vs {gap[1]})")
            if "storage_growth" in spec["base"]:
                facts.append(f"stored volume {u_14:,.2f} → {u_last:,.2f} over 14 days (lowest of the last 3 days {u_min3:,.2f})")
            if "growth14_hold" in spec["base"] + hits:
                facts.append(f"14-day cost {'new' if growth14 == float('inf') else f'{growth14:+.0f}%'}; daily usage {u_base14:,.2f} → lowest of the last 3 days {u_min3:,.2f}")
            if "off_hours" in hits:
                facts.append(f"{_n(r['u28_off']) / _n(r['u28']) * 100:.0f}% of usage outside business hours")
            if "every_hour_days" in hits:
                facts.append(f"usage in every hour for {int(_n(r['full_day_run']))} consecutive days")
            if {"usage_run", "new_key_run"} & set(spec["base"] + hits):
                facts.append(f"{int(_n(r['usage_run']))} consecutive hours of use")
            if "day_run" in spec["base"] + hits:
                facts.append(f"{int(_n(r.get('day_run')))} consecutive days of use")
            if "days30" in spec["base"] + hits:
                facts.append(f"charges on {int(_n(r.get('days30')))} of the last 30 days")
            if "level_shift" in spec["base"] + hits:
                facts.append(f"{int(_n(r.get('level_run')))} consecutive elevated hours")
            if "pair_gap" in spec["base"] + hits:
                facts.append(f"{int(_n(r.get('zero_run')))} consecutive hours with no {spec.get('pair_label', 'matching usage')}")
            if "ref_corr" in spec["base"] + hits:
                facts.append(f"hourly correlation {_n(r.get('cor')):.2f}")
            if {"ref_hours_share", "ref_cost_share"} & set(spec["base"] + hits):
                facts.append(f"{_n(r['hours7']):.0f} of {_n(ref.get('hours7')):.0f} {spec.get('ref_label', 'reference')} hours; "
                             f"${cost28:,.2f} vs ${_n(ref.get('cost28')):,.2f} {spec.get('ref_label', 'reference')} cost (28 days)")
            if "low_daily" in spec["base"] + hits:
                facts.append(f"{_n(r['hours7']):.0f} billed hours and {_n(bytes_ref.get('usage7')) / 7:,.2f} GB/day in the latest 7 days")
            if "dest_overlap" in spec["base"] + hits:
                facts.append(f"{_n(r.get('dest2_h')):.0f} of {_n(r.get('dest_h')):.0f} delivery hours (28 days) had two or more destinations")
            if "ref_overlap" in spec["base"] + hits:
                facts.append(f"{_n(r.get('ab_h')):.0f} of {_n(r.get('b_h')):.0f} {spec.get('corr_label', 'reference')} hours (28 days) overlap")
            if {"low_week", "low_units"} & set(spec["base"] + hits):
                facts.append(f"{_n(r['hours7']):.0f} billed hours and {_n(bytes_ref.get('usage7')):,.2f} {spec.get('pair_label', 'GB')} in the latest 7 days")
            if spec.get("split_label") and "split" in rr:
                facts.append(f"{spec['split_label']} ${_n(rr['split'].get('cost28')):,.2f} of ${cost28:,.2f} (28 days)")
            if {"added_projected", "np_projected", "off_hours_projected"} & set(spec["base"] + hits):
                facts.append(f"added cost ${(cost7 - prev7) * 30 / 7:,.0f}/month; non-production ${np28 * 30 / 28:,.0f}/month; "
                             f"out-of-hours share {(_n(r['u28_off']) / _n(r['u28']) * 100) if _n(r['u28']) else 0:.0f}%")
            if "new_key" in spec["base"] + hits:
                facts.append("not billed in the previous 28 days")
            priority = None
            if spec.get("priority") == "large_dashboards" and cost28 and _n(rr.get("large", {}).get("cost28")) / cost28 * 100 >= p("large_dashboard_share_pct"):
                priority = "high"
            group = None if r["grp"] == "all" else r["grp"]
            findings.append({"rule_id": rule_id, "account_id": account, "region": region, "group": group, "key": k,
                             "cost7": cost7, "cost28": cost28, "projected": projected, "met": met, "facts": facts, "priority": priority,
                             "title": spec["title"] + (f" ({group})" if group else "") + (" — high priority" if priority else ""),
                             "action": spec.get("action"), "row": r, "refs": rr})
    return findings
