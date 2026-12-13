from datetime import date, timedelta
from types import SimpleNamespace

from costlens.query import optimization_rules as rules
from costlens.query import rds_rules as rr
from costlens.query.optimize_lake import Report

THROUGH = date(2026, 11, 24)
ACCOUNT, REGION = "111111111111", "eu-west-1"
DB = f"arn:aws:rds:{REGION}:{ACCOUNT}:db:app-db"
NAMES = {ACCOUNT: "Team Production", "222222222222": "Team Development"}


def param(rid, name):
    return rules.defaults(rid)[name]


def row(resource, component, sub="", account=ACCOUNT, region=REGION, **values):
    base = {k: "0" for k in rr.METRIC_FIELDS + rr.COUNT_FIELDS}
    base.update(account_id=account, region=region, resource=resource, component=component, sub=sub,
                first_day="2026-09-23", last_day=THROUGH.isoformat(), min7=None)
    base.update({k: str(v) for k, v in values.items()})
    return base


def co(arn=DB, account=ACCOUNT, stamp="2026-11-22T120000Z", **values):
    base = {"account_id": account, "region": arn.split(":")[3], "export_stamp": stamp, "arn": arn, "cls": "db.r6i.xlarge",
            "engine": "postgres", "version": "16.3", "lookback": "14"}
    base.update({k: str(v) for k, v in values.items()})
    return base


def run(only=None, names=NAMES, **data):
    data.setdefault("through", THROUGH)
    data.setdefault("co_registered", True)
    findings, notes = rr.evaluate(data, param, (lambda rid: rid in only) if only else (lambda rid: True), names)
    out = {}
    for f in findings:
        out.setdefault(f["rule_id"], []).append(f)
    return out, notes


def test_catalogue_registers_every_customer_rule_and_supersedes_overlapping_checks():
    catalogue = [r for r in rules.bundled() if r.get("source") == rr.SOURCE]
    assert len(catalogue) == 64 and {r["id"] for r in catalogue} == set(rr.RULES) | set(rr.NOT_EVALUATED)
    listing = {r["id"]: r for r in rules.Rules.bundled().listing()}
    assert sum(listing[r["id"]]["evaluated"] for r in catalogue) == 62
    for rid, reason in rr.NOT_EVALUATED.items():
        assert not listing[rid]["evaluated"] and listing[rid]["reason"] == reason
    for old in rr.SUPERSEDES:
        assert old not in rules.CHECKS and listing[old]["reason"].startswith("Superseded by the customer-defined RDS rule")
    assert "InstanceFinding is Overprovisioned" in listing["rds-compute-optimizer-rightsize-instance"]["condition"]
    governance = {rid for rid, spec in rr.RULES.items() if spec["category"] == "governance"}
    assert governance == {"rds-single-az-production-risk", "rds-cost-allocation-gap", "rds-resource-id-coverage-gap",
                          "rds-compute-optimizer-coverage-gap", "rds-stale-compute-optimizer-export", "rds-unmapped-usage-type"}
    assert all(listing[rid]["category"] == "governance" for rid in governance)
    assert "rds-reservation-coverage" in rules.CHECKS


def test_sql_is_scoped_bounded_and_uses_effective_cost():
    literal = lambda s: "'" + s + "'"
    sql = rr.resources_sql('"db"."cur"', "1 = 1", THROUGH, literal, 1000, param, True)
    assert "AmazonRDS" in sql and "RDSOSMetrics" in sql and "reservation_effective_cost" in sql
    assert "'Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage'" in sql and "Tax" not in sql and "Credit" not in sql
    assert "element_at(resource_tags, 'user_environment')" in sql and "DATE '2026-11-18'" in sql and sql.endswith("LIMIT 1000")
    assert "element_at(resource_tags" not in rr.resources_sql('"db"."cur"', "1 = 1", THROUGH, literal, 1000, param, False)
    co_sql = rr.co_sql('"db"."co_rds"', "'111111111111'", 2000)
    assert "latest_stamp" in co_sql and "regexp_like(accountid, '^[0-9]{12}$')" in co_sql
    history = rr.history_sql('"db"."cur"', THROUGH, "2026-03", "'111111111111'", literal, 1000)
    assert "billing_period >= '2026-03'" in history and "line_item_usage_account_id IN ('111111111111')" in history
    assert rr._keys(["cost-center", "bad key'"]) == ["user_cost_center"]


def test_compute_optimizer_rightsizing_thresholds_risk_and_join():
    cur = [row(DB, "compute", c7=70, d7=7)]
    good = co(finding="Overprovisioned", rec_cls="db.r6i.large", rec_risk="1.0", rec_save="30", rec_pct="20", hourly="0.5")
    got, _ = run(resources=cur, co=[good])
    f = got["rds-compute-optimizer-rightsize-instance"][0]
    assert f["classification"] == "FULL" and f["savings"] == 30 and f["recommended"] == "db.r6i.large"
    assert run(resources=cur, co=[{**good, "rec_risk": "3"}])[0].get("rds-compute-optimizer-rightsize-instance") is None
    assert run(resources=cur, co=[{**good, "rec_save": "10", "rec_pct": "5"}])[0].get("rds-compute-optimizer-rightsize-instance") is None
    unjoined, _ = run(resources=[], co=[good])
    assert unjoined["rds-compute-optimizer-rightsize-instance"][0]["classification"] == "PARTIAL_EVIDENCE"


def test_stale_export_rows_are_not_used_and_are_reported():
    old = co(stamp="2026-11-01T000000Z", finding="Overprovisioned", rec_cls="db.r6i.large", rec_risk="0", rec_save="300")
    got, notes = run(resources=[row(DB, "compute", c7=70, d7=7)], co=[old], history=[])
    assert "rds-compute-optimizer-rightsize-instance" not in got and "rds-stale-compute-optimizer-export" in got
    assert any("older than 7 days" in n for n in notes)


def test_underprovisioned_is_a_risk_finding_without_savings():
    got, _ = run(only={"rds-underprovisioned-instance"}, resources=[],
                 co=[co(finding="Underprovisioned", cpu_under="true", rec_cls="db.r6i.2xlarge", hourly="0.5", rec_hourly="1.0")])
    f = got["rds-underprovisioned-instance"][0]
    assert f["classification"] == "PERFORMANCE_RISK" and f["savings"] is None and "CPU" in f["logic"] and "$365.00" in f["logic"]


def test_idle_requires_billing_days_and_counts_instance_hours_only():
    cur = [row(DB, "compute", c7=21, d7=7), row(DB, "storage", "gp3", c7=14, d7=7)]
    got, _ = run(only={"rds-idle-database"}, resources=cur, co=[co(idle="true", cpu="0.5", conn="0")])
    f = got["rds-idle-database"][0]
    assert f["classification"] == "FULL" and round(f["savings"], 2) == 90.0
    assert run(only={"rds-idle-database"}, resources=[row(DB, "compute", c7=21, d7=5)], co=[co(idle="true")])[0] == {}
    assert run(only={"rds-idle-database"}, resources=[], co=[co(idle="true")])[0] == {}
    partial, _ = run(only={"rds-idle-database"}, resources=cur, co=[co(idle="", cpu="1", conn="0")])
    assert partial["rds-idle-database"][0]["classification"] == "PARTIAL_EVIDENCE" and partial["rds-idle-database"][0]["savings"] is None
    assert run(only={"rds-idle-database"}, resources=cur, co=[co(idle="", cpu="1")])[0] == {}


def test_possibly_idle_never_treats_missing_metrics_as_zero():
    full = dict(cpu="1", conn="0", riops="0", wiops="0", netrx="10", nettx="10")
    got, _ = run(only={"rds-possibly-idle-low-connections"}, resources=[], co=[co(**full)])
    assert got["rds-possibly-idle-low-connections"][0]["classification"] == "INVESTIGATE"
    partial, _ = run(only={"rds-possibly-idle-low-connections"}, resources=[], co=[co(cpu="1", conn="0")])
    assert partial["rds-possibly-idle-low-connections"][0]["classification"] == "PARTIAL_EVIDENCE"
    assert run(only={"rds-possibly-idle-low-connections"}, resources=[], co=[co(cpu="1")])[0] == {}
    assert run(only={"rds-possibly-idle-low-connections"}, resources=[], co=[co(**{**full, "conn": "3"})])[0] == {}


def test_nightly_shutdown_is_a_scenario_for_non_production_only():
    dev = DB.replace(ACCOUNT, "222222222222")
    cur = [row(dev, "compute", account="222222222222", c7=35, c30=150, od30=150, full7=7, full14=14)]
    got, _ = run(only={"rds-nightly-shutdown-candidate"}, resources=cur, co=[])
    f = got["rds-nightly-shutdown-candidate"][0]
    assert f["savings"] is None and round(f["modeled"], 2) == round(150 * 108 / 168, 2)
    assert f["classification"] == "PARTIAL_EVIDENCE" and "Team Development" in f["logic"]
    with_co, _ = run(only={"rds-nightly-shutdown-candidate"}, resources=cur, co=[co(arn=dev, account="222222222222", cpu="12")])
    assert with_co["rds-nightly-shutdown-candidate"][0]["classification"] == "SCENARIO_ONLY"
    assert run(only={"rds-nightly-shutdown-candidate"}, resources=[{**cur[0], "account_id": ACCOUNT}])[0] == {}
    assert run(only={"rds-nightly-shutdown-candidate"}, resources=cur, co=[co(arn=dev, account="222222222222", cpu="45")])[0] == {}


def test_stopped_signal_needs_persistent_cost_without_instance_hours():
    cur = [row(DB, "storage", "gp2", c7=10, d7=7, d30=30), row(DB, "backup", c7=1, d7=7)]
    got, _ = run(only={"rds-stopped-instance-storage-cost"}, resources=cur)
    assert got["rds-stopped-instance-storage-cost"][0]["classification"] == "STOPPED_OR_NONRUNNING_SIGNAL"
    assert run(only={"rds-stopped-instance-storage-cost"}, resources=cur + [row(DB, "compute", c7=5, d7=2)])[0] == {}


def test_storage_growth_requires_every_threshold_and_no_return_to_baseline():
    grown = row(DB, "storage", "gp3", c7=35, c14=70, p14=50, min7=5, d7=7)
    assert "rds-storage-cost-growth" in run(only={"rds-storage-cost-growth"}, resources=[grown])[0]
    assert run(only={"rds-storage-cost-growth"}, resources=[{**grown, "min7": "3"}])[0] == {}
    assert run(only={"rds-storage-cost-growth"}, resources=[{**grown, "p14": "66"}])[0] == {}
    assert run(only={"rds-storage-cost-growth"}, resources=[{**grown, "d7": "6"}])[0] == {}


def test_multi_az_scenarios_and_single_az_production_risk():
    dev = DB.replace(ACCOUNT, "222222222222")
    multi = row(dev, "compute", account="222222222222", c7=40, d30=30, deployment="Multi-AZ", engine="PostgreSQL")
    got, _ = run(only={"rds-multi-az-nonproduction-review"}, resources=[multi])
    f = got["rds-multi-az-nonproduction-review"][0]
    assert f["classification"] == "SCENARIO_ONLY" and f["savings"] is None and round(f["modeled"], 2) == round(40 * 30 / 7 / 2, 2)
    assert run(only={"rds-multi-az-nonproduction-review"}, resources=[{**multi, "engine": "Aurora PostgreSQL"}])[0] == {}
    single = row(DB, "compute", c7=40, deployment="Single-AZ", engine="PostgreSQL")
    risk, _ = run(only={"rds-single-az-production-risk"}, resources=[single])
    assert risk["rds-single-az-production-risk"][0]["kind"] == "governance" and risk["rds-single-az-production-risk"][0]["savings"] is None


def test_backup_share_and_snapshot_age_from_billing_history():
    snap = f"arn:aws:rds:{REGION}:{ACCOUNT}:snapshot:"
    cur = [row(DB, "backup", c7=30, c14=60, p14=60), row(DB, "compute", c7=20)]
    assert "rds-backup-storage-high-cost" in run(only={"rds-backup-storage-high-cost"}, resources=cur)[0]
    first = (THROUGH - timedelta(days=200)).isoformat()
    months = rr._months(first[:7], THROUGH.isoformat()[:7])
    history = [dict(account_id=ACCOUNT, region=REGION, resource=snap + name, part="all", first_day=first, periods=str(months),
                    first_period=first[:7], cost30="12", cost7="2.8") for name in ("manual-keep", "rds:app-db-2026-05-01-01-00")]
    history.append(dict(account_id=ACCOUNT, region=REGION, resource=DB, part="all", first_day=first, periods=str(months),
                        first_period=first[:7], cost30="100", cost7="20"))
    got, _ = run(only={"rds-aged-manual-snapshot-investigation", "rds-orphaned-snapshot-signal"}, resources=[], history=history)
    aged = got["rds-aged-manual-snapshot-investigation"]
    assert [f["key"] for f in aged] == [snap + "manual-keep"] and aged[0]["classification"] == "AGE_IN_BILLING_DATA"
    orphans = got["rds-orphaned-snapshot-signal"]
    assert [f["key"] for f in orphans] == [snap + "manual-keep"] and orphans[0]["classification"] == "PARTIAL_EVIDENCE"


def test_extended_support_and_cost_growth_breakdown():
    got, _ = run(only={"rds-extended-support-cost"}, resources=[row(DB, "extended_support", c7=10, engine="Aurora PostgreSQL", major="13")])
    assert "$514.29 per year" in got["rds-extended-support-cost"][0]["logic"]
    small = [row(DB, "compute", c7=100, p7=70)]
    assert run(only={"rds-cost-growth"}, resources=small)[0] == {}
    grown, _ = run(only={"rds-cost-growth"}, resources=[row(DB, "compute", c7=100, p7=60), row(DB, "storage", "gp3", c7=50, p7=40)])
    assert "Instance compute: $100.00 vs $60.00" in grown["rds-cost-growth"][0]["logic"]


def test_hourly_spike_needs_consecutive_hours():
    spike = lambda h: dict(kind="spike", account_id=ACCOUNT, region=REGION, k="compute", hr=f"2026-11-22 {h:02d}:00:00.000", v1="30", v2="5")
    assert "rds-hourly-cost-spike" in run(only={"rds-hourly-cost-spike"}, resources=[], hourly=[spike(1), spike(2), spike(3)])[0]
    assert run(only={"rds-hourly-cost-spike"}, resources=[], hourly=[spike(1), spike(2), spike(5)])[0] == {}


def test_compute_optimizer_coverage_gap_and_query_failure():
    cur = [row(DB, "compute", c7=70)]
    got, _ = run(only={"rds-compute-optimizer-coverage-gap"}, resources=cur, co=[])
    assert "0 of 1" in got["rds-compute-optimizer-coverage-gap"][0]["title"]
    assert run(only={"rds-compute-optimizer-coverage-gap"}, resources=cur, co=[co(finding="Optimized")])[0] == {}
    assert run(only={"rds-compute-optimizer-coverage-gap"}, resources=cur, co=[], co_error="RuntimeError")[0] == {}


def test_reservation_utilization_and_expiration():
    base = dict(account_id=ACCOUNT, region=REGION, arn="arn:aws:rds:eu-west-1:111111111111:ri:r-1", bp="2026-10", usage_type="HeavyUsage:db.r6g.large",
                units="720", unused="360", unused_cost="50", od30="400", eff30="250", u7="168", p7="168",
                end_time=(THROUGH + timedelta(days=20)).isoformat() + "T00:00:00Z")
    got, notes = run(only={"rds-reservation-utilization-below-80", "rds-reservation-expiration-risk"}, resources=[], reservations=[base])
    assert "50.0%" in got["rds-reservation-utilization-below-80"][0]["logic"]
    assert "within 30 days" in got["rds-reservation-expiration-risk"][0]["title"] and not notes
    _, notes = run(only={"rds-reservation-expiration-risk"}, resources=[], reservations=[{**base, "end_time": ""}])
    assert any("no reservation end dates" in n for n in notes)


def test_commitment_candidate_needs_stable_on_demand_usage():
    stable = row(DB, "compute", c30=150, od30=150, od30b=150, h60=1440, d30=30, nu30=2880, first_day="2026-09-23",
                 engine="PostgreSQL", family="R6i", deployment="Single-AZ")
    got, _ = run(only={"rds-on-demand-commitment-candidate", "rds-reservation-coverage-below-80"}, resources=[stable])
    assert got["rds-on-demand-commitment-candidate"][0]["kind"] == "commitment"
    assert "0.0%" in got["rds-reservation-coverage-below-80"][0]["logic"]
    assert run(only={"rds-on-demand-commitment-candidate"}, resources=[{**stable, "od30b": "60"}])[0] == {}


def test_unmapped_usage_and_allocation_gap_are_governance():
    label = "AmazonRDS | | EUW1-NewFeature | Op | Hrs"
    got, _ = run(only={"rds-unmapped-usage-type"}, resources=[row(DB, "unmapped", label, c7=5)])
    assert got["rds-unmapped-usage-type"][0]["kind"] == "governance" and "EUW1-NewFeature" in got["rds-unmapped-usage-type"][0]["logic"]
    cur = [row(DB, "compute", c7=70, t_owner=70, t_application=70)]
    gap, _ = run(only={"rds-cost-allocation-gap"}, resources=cur, tags=True)
    assert "owner $0.00" in gap["rds-cost-allocation-gap"][0]["logic"]
    _, notes = run(only={"rds-cost-allocation-gap"}, resources=cur, tags=False)
    assert any("resource_tags" in n for n in notes)


def test_report_adds_read_only_recommendations_and_table_parameters_apply():
    scope = SimpleNamespace(reference_date="2026-11-25", account_names=NAMES, account_id=ACCOUNT, accounts=(ACCOUNT,))
    data = {"through": THROUGH, "co_registered": True, "tags": True,
            "resources": [row(DB, "extended_support", c7=10, engine="Aurora PostgreSQL"), row(DB, "compute", c7=70, d30=30)]}
    rep = Report(SimpleNamespace(scope=scope), rules=rules.Rules.bundled())
    recs = []
    keys = rep.rds_recs(data, lambda rule, service, **f: recs.append({"rule_id": rule, "service": service, **f}))
    support = next(r for r in recs if r["rule_id"] == "rds-extended-support-cost")
    assert support["automatic_remediation"] is False and support["service"] == "rds" and keys == {DB}
    tuned = rules.Rules([{"id": "rds-extended-support-cost", "service": "rds", "parameters": {"min_projected_usd": 100}}], {})
    recs.clear()
    Report(SimpleNamespace(scope=scope), rules=tuned).rds_recs(data, lambda rule, service, **f: recs.append(rule))
    assert recs == []
