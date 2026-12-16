"""CloudWatch cost rules (customer-defined): cost growth, volume, spikes and patterns, measured from hourly CUR.

Every rule filters AmazonCloudWatch CUR line items by usage type and is evaluated per linked account and Region.
Thresholds are rule parameters, so they can be edited in the rules table. Definitions used throughout:

  latest 7 days       the 7 days ending on the last day with CUR data; "previous 7 days" are the 7 before them
  projected monthly   latest 7-day cost × 30 / 7
  growth              (latest 7 days − previous 7 days) / previous 7 days; usage that is new this week counts as growth
  same-hour baseline  average usage in that hour of the day over the 28 days before the latest 7 days
  business hours      Monday–Friday, 08:00–18:00 UTC (fixed; CUR hours are UTC)
  non-production      an account whose name contains one of non_prod_account_words
  percentile / share  of the account's 28-day cost for the rule among all accounts with that usage

Findings report cost behaviour to review; savings are not calculable from billing alone.
"""
from __future__ import annotations

from . import signal_engine as engine

SOURCE = "CostLens CloudWatch cost rules (customer-defined)"
LOOKBACK_DAYS = 35
BUSINESS_START, BUSINESS_END = 8, 18
NON_PROD_WORDS = ["dev", "development", "test", "testing", "playground", "sandbox", "qa", "uat", "staging"]

# rule id -> spec.  main: usage types evaluated (one finding per account, Region and group);
# separate: True evaluates each usage type on its own; refs: extra series used by comparison triggers.
# base: all must hold; any: at least one must hold (empty = none needed). Parameters hold every threshold.
RULES = {
    "cloudwatch-custom-metrics-cost-growth": dict(
        title="Custom metrics cost growth", main=["MetricMonitorUsage"],
        base=["cost7_min", "growth", "increase"], any=[],
        params=dict(min_cost7_usd=10, growth_pct=20, min_increase_usd=10)),
    "cloudwatch-custom-metrics-high-unit-volume": dict(
        title="High custom metric volume", main=["MetricMonitorUsage"],
        base=["projected"], any=["percentile", "org_share", "usage_growth"],
        params=dict(min_projected_usd=100, percentile=90, org_share_pct=20, usage_growth_pct=20)),
    "cloudwatch-api-requests-cost-growth": dict(
        title="CloudWatch API request cost growth", main=["CW:Requests"],
        base=["projected", "growth", "increase"], any=[],
        params=dict(min_projected_usd=25, growth_pct=20, min_increase_usd=10)),
    "cloudwatch-getmetricdata-excessive-usage": dict(
        title="Excessive GetMetricData usage", main=["GMD-Metrics"],
        base=["projected"], any=["usage_growth", "hourly_2x", "org_share"],
        params=dict(min_projected_usd=50, usage_growth_pct=20, baseline_multiple=2, org_share_pct=25)),
    "cloudwatch-getmetricwidgetimage-cost": dict(
        title="GetMetricWidgetImage cost", main=["GMWI-Metrics"],
        base=["projected"], any=["usage_growth", "every_hour_days", "off_hours"],
        params=dict(min_projected_usd=10, usage_growth_pct=20, every_hour_days=7, off_hours_pct=30)),
    "cloudwatch-contributor-insights-cost": dict(
        title="Contributor Insights cost", main=["GIRR-Metrics", "ContributorInsightRules", "ContributorInsightEvents",
                                                  "ContributorRulesManaged", "ContributorEventsManaged"],
        base=["projected"], any=["growth", "persistent", "non_prod"],
        params=dict(min_projected_usd=25, growth_pct=20, persistent_days=30, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-metric-stream-high-cost": dict(
        title="Metric stream cost", main=["MetricStreamUsage"],
        base=["projected"], any=["growth", "org_share", "non_prod"],
        params=dict(min_projected_usd=50, growth_pct=20, org_share_pct=20, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-paid-dashboard-cost": dict(
        title="Paid dashboards", main=["DashboardsUsageHour-Basic", "DashboardsUsageHour"], refs={"large": ["DashboardsUsageHour"]},
        base=["projected", "persistent"], any=[], priority="large_dashboards",
        params=dict(min_projected_usd=10, persistent_days=30, large_dashboard_share_pct=50)),
    "cloudwatch-standard-alarm-cost": dict(
        title="Standard alarm cost", main=["CW:AlarmMonitorUsage"],
        base=["projected"], any=["growth", "non_prod_share", "percentile"],
        params=dict(min_projected_usd=25, growth_pct=20, non_prod_share_pct=30, percentile=90, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-high-resolution-alarm-cost": dict(
        title="High-resolution alarm cost", main=["HighResAlarmMonitorUsage"],
        base=[], any=["projected", "usage_growth"],
        action="Validate whether sub-minute alarm evaluation is necessary",
        params=dict(min_projected_usd=10, usage_growth_pct=20)),
    "cloudwatch-advanced-alarm-cost": dict(
        title="Advanced alarm cost", main=["MetricInsightAlarmUsage", "CompositeAlarmMonitorUsage", "PromQLAlarmMonitorUsage"], separate=True,
        base=["projected"], any=["growth", "persistent", "non_prod"],
        params=dict(min_projected_usd=10, growth_pct=20, persistent_days=30, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-container-insights-cost": dict(
        title="Container Insights cost", main=["ObservationUsage", "MetricsUsage", "OTEL:Bytes:EKS-CI"],
        base=["projected"], any=["growth", "non_prod_share", "percentile"],
        params=dict(min_projected_usd=100, growth_pct=20, non_prod_share_pct=25, percentile=90, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-log-ingestion-high-cost": dict(
        title="High log ingestion cost", main=["DataProcessing-Bytes", "DataProcessingIA-Bytes"], separate=True,
        base=["projected"], any=["growth", "hourly_2x", "org_share"],
        params=dict(min_projected_usd=100, growth_pct=20, baseline_multiple=2, org_share_pct=20)),
    "cloudwatch-log-ingestion-hourly-spike": dict(
        title="Hourly log ingestion spike", main=["DataProcessing-Bytes", "DataProcessingIA-Bytes"],
        base=["spike"], any=[],
        params=dict(baseline_multiple=2, min_excess_gb=5, min_consecutive_hours=3)),
    "cloudwatch-log-storage-cost-growth": dict(
        title="Log storage growth", main=["TimedStorage-ByteHrs", "TimedStorage-IA-ByteHrs", "TimedStorage-AIA-ByteHrs"],
        base=["projected", "storage_growth"], any=[],
        params=dict(min_projected_usd=50, storage_growth_pct=10)),
    "cloudwatch-logs-insights-scan-cost": dict(
        title="Logs Insights scan cost", main=["DataScanned-Bytes"],
        base=["projected"], any=["growth", "recurring", "off_hours"],
        params=dict(min_projected_usd=25, growth_pct=20, recurring_hours_pct=80, off_hours_pct=30)),
    "cloudwatch-live-tail-cost": dict(
        title="Live Tail usage", main=["Logs-LiveTail"],
        base=[], any=["projected", "usage_run", "days7"],
        params=dict(min_projected_usd=10, min_consecutive_hours=4, min_days_in_7=5)),
    "cloudwatch-data-protection-cost": dict(
        title="Log data protection cost", main=["DataProtection-Bytes"], refs={"ingestion": ["DataProcessing-Bytes", "DataProcessingIA-Bytes"]},
        base=["projected"], any=["growth", "ref_growth_gap"], gap=("main", "ingestion"),
        params=dict(min_projected_usd=25, growth_pct=20, growth_gap_points=20)),
    "cloudwatch-vended-logs-delivery-cost": dict(
        title="Vended log delivery cost", main=["VendedLog-Bytes", "VendedLogIA-Bytes", "S3-Egress-Bytes", "S3-Egress-InputBytes", "FH-Egress-Bytes"],
        refs={"dest:CloudWatch Logs": ["VendedLog-Bytes", "VendedLogIA-Bytes"], "dest:S3": ["S3-Egress-Bytes", "S3-Egress-InputBytes"],
              "dest:Firehose": ["FH-Egress-Bytes"], "standard": ["VendedLog-Bytes"]},
        base=["projected"], any=["growth", "destinations", "standard_share"],
        params=dict(min_projected_usd=100, growth_pct=20, min_destinations=2, standard_share_pct=75)),
    "cloudwatch-application-signals-cost": dict(
        title="Application Signals cost", main=["Application-Signals", "Application-Signals-Bytes", "XRay-Spans-Indexed"],
        refs={"spans": ["XRay-Spans-Indexed"], "signals": ["Application-Signals", "Application-Signals-Bytes"]},
        base=["projected"], any=["growth", "non_prod_share", "ref_growth_gap"], gap=("spans", "signals"),
        params=dict(min_projected_usd=100, growth_pct=20, non_prod_share_pct=25, growth_gap_points=20, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-opentelemetry-cost": dict(
        title="OpenTelemetry ingestion cost", main=["OTEL:Values", "OTEL:Bytes", "OTEL:Bytes:EKS-CI", "OTEL:Bytes:AWS"],
        base=["projected"], any=["growth", "non_prod_share", "percentile"],
        params=dict(min_projected_usd=100, growth_pct=20, non_prod_share_pct=25, percentile=90, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-database-insights-cost": dict(
        title="Database Insights cost", main=["DatabaseInsights-vCPU-Hours", "DatabaseInsights-ACU-Hours"],
        base=["projected"], any=["growth", "non_prod"],
        not_measured="The check against hours with little or no matching RDS usage is not evaluated: CUR does not link Database Insights charges to the RDS resource.",
        params=dict(min_projected_usd=100, growth_pct=20, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-synthetics-canary-cost": dict(
        title="Synthetics canary cost", main=["Canary-runs"],
        base=["projected"], any=["growth", "every_hour_days", "non_prod_share"],
        params=dict(min_projected_usd=25, growth_pct=20, every_hour_days=28, non_prod_share_pct=25, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-rum-cost": dict(
        title="CloudWatch RUM cost", main=["RUM-event"],
        base=["projected"], any=["growth", "off_hours_2x"],
        not_measured="Event growth compared with application or business usage is not evaluated: business usage is not in CUR.",
        params=dict(min_projected_usd=50, growth_pct=20, baseline_multiple=2)),
    "cloudwatch-internet-monitor-cost": dict(
        title="Internet Monitor cost", main=["InternetMonitor-MonitoredResource", "InternetMonitor-CityNetwork"],
        refs={"city": ["InternetMonitor-CityNetwork"], "resource": ["InternetMonitor-MonitoredResource"]},
        base=["projected"], any=["growth", "non_prod", "ref_growth_gap"], gap=("city", "resource"),
        params=dict(min_projected_usd=50, growth_pct=20, growth_gap_points=20, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-network-monitor-cost": dict(
        title="Network Monitor cost", main=["CWNMHybrid-Paid"],
        base=["projected"], any=["growth", "persistent", "non_prod"],
        params=dict(min_projected_usd=50, growth_pct=20, persistent_days=30, non_prod_account_words=NON_PROD_WORDS)),
    "cloudwatch-promql-query-cost": dict(
        title="PromQL query cost", main=["PromQL:SamplesScanned"],
        base=["projected"], any=["growth", "recurring", "percentile"],
        params=dict(min_projected_usd=25, growth_pct=20, recurring_hours_pct=80, percentile=90)),
    "cloudwatch-metrics-centralization-cost": dict(
        title="Metrics centralization cost", main=["CentralizedBytes"],
        base=["projected"], any=["usage_growth", "non_prod_share"],
        params=dict(min_projected_usd=50, usage_growth_pct=20, non_prod_share_pct=25, non_prod_account_words=NON_PROD_WORDS)),
}


def parameter_specs(rule_id):
    """Parameters for the rules table: numbers as (default, min, max), word lists as lists."""
    return engine.parameter_specs(RULES[rule_id])


def describe(rule_id):
    spec = RULES[rule_id]
    test = engine.describe(spec, "CloudWatch")
    if spec.get("priority"):
        test += f" Higher priority when large dashboards (DashboardsUsageHour) are ? {spec['params']['large_dashboard_share_pct']:g}% of dashboard cost."
    return test


def build_sql(table, where, through, nonprod_accounts, literal, max_rows, spike_excess_gb=None):
    """One query: per rule, group, account and Region, every signal the rules need (see signal_engine)."""
    rules = {k: v for k, v in RULES.items()}
    if spike_excess_gb is not None:
        rules["cloudwatch-log-ingestion-hourly-spike"] = {**RULES["cloudwatch-log-ingestion-hourly-spike"],
                                                         "params": {**RULES["cloudwatch-log-ingestion-hourly-spike"]["params"], "min_excess_gb": spike_excess_gb}}
    return engine.build_sql(rules, table, where, through, nonprod_accounts, literal, max_rows, "line_item_product_code = 'AmazonCloudWatch'")


def evaluate(rows, param, is_non_prod):
    """Findings from the query rows. param(rule, name) returns the rule's (table) parameter."""
    return engine.evaluate(RULES, rows, param, is_non_prod)
