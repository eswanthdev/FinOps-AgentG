from datetime import date
import sqlite3
from types import SimpleNamespace

from costlens.agent import authored_rules, policy_language
from costlens.agent.volume_checks import billing_volume_checks, evaluate, local_billing_volume_checks
from costlens.query.cloud_governance_report import CloudGovernance
from costlens.store import connect


def test_cloud_query_is_scoped_bounded_and_reports_truncation():
    class Backend:
        scope = SimpleNamespace(max_rows=2)
        def _where(self, query):
            assert query.start == date(2026, 10, 1)
            assert query.end == date(2026, 11, 1)
            return "account_scope = ?", ["'scoped'"]
        def _table(self, source):
            assert source == "cur"
            return '"db"."cur"'
        def _execute(self, source, sql, params):
            assert "account_scope = ?" in sql and params == ["'scoped'"]
            assert "LIMIT 2" in sql and "count(*) OVER ()" in sql
            return ([dict(account="123", region="eu-west-1", volume_id="vol-1", observed_at="2026-10-30",
                          usage_types="EUW1-EBS:VolumeUsage.gp2", total_observed="3")], {})
    inventory = CloudGovernance(Backend(), {}).billing_volumes(
        {"start": date(2026, 10, 1), "end": date(2026, 11, 1)})
    assert inventory["volumes"][0]["gp2_rule"] == "Non-compliant"
    assert inventory["truncated"] and inventory["total_observed"] == 3


def test_independent_volume_violations():
    v = evaluate({"VolumeId": "example", "VolumeType": "gp2", "State": "available", "Attachments": []})
    assert v["gp2_rule"] == v["attachment_rule"] == "Non-compliant"


def test_missing_or_transitional_attachment_is_unknown():
    for fields in ({}, {"State": "available"}, {"State": "creating", "Attachments": []},
                   {"State": "in-use", "Attachments": [{"State": "attaching"}]}):
        assert evaluate({"VolumeId": "example", **fields})["attachment_rule"] == "Unknown"


def test_billing_volumes_classify_explicit_types_and_keep_ambiguous_evidence_unknown():
    rows = [
        dict(account="123", region="eu-west-1", volume_id="vol-1", observed_at="2026-10-30",
             usage_types=["EUW1-EBS:VolumeUsage.gp2"]),
        dict(account="456", region="eu-west-1", volume_id="vol-2", observed_at="2026-10-30",
             usage_types=["EUW1-EBS:VolumeUsage.gp3"]),
        dict(account="456", region="eu-west-1", volume_id="vol-3", observed_at="2026-10-30",
             usage_types=["EUW1-EBS:VolumeUsage.gp2", "EUW1-EBS:VolumeUsage.gp3"]),
        dict(account="456", region="eu-west-1", volume_id="vol-4", observed_at="2026-10-30",
             usage_types=["EUW1-EBS:VolumeUsage"]),
    ]
    inventory = billing_volume_checks(rows, "2026-10-31", total=7)
    assert [v["gp2_rule"] for v in inventory["volumes"]] == ["Non-compliant", "Pass", "Unknown", "Unknown"]
    assert all(v["attachment_rule"] == "Unknown" for v in inventory["volumes"])
    assert inventory["truncated"] and inventory["total_observed"] == 7
    assert "not a complete or current" in inventory["limitation"]


def test_saved_gp2_rules_use_billing_evidence_and_keep_scope():
    conn = connect(":memory:")
    instruction = "mark all the gp2 volumes as non complaint"
    assert authored_rules.compile_rule(instruction) == "gp2_rule"
    authored_rules.save(conn, instruction, "gp2_rule")
    spec = {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"},
                                             {"field": "region", "op": "eq", "value": "eu-west-1"}]]}
    authored_rules.save(conn, "gp2 in eu-west-1", policy_language.key_for(spec))
    inv = billing_volume_checks([
        dict(account="123", region="eu-west-1", volume_id="vol-1", observed_at="2026-10-30",
             usage_types=["EUW1-EBS:VolumeUsage.gp2"]),
        dict(account="456", region="eu-central-1", volume_id="vol-2", observed_at="2026-10-30",
             usage_types=["EUC1-EBS:VolumeUsage.gp2"]),
        dict(account="456", region="eu-west-1", volume_id="vol-3", observed_at="2026-10-30",
             usage_types=["EUC1-EBS:VolumeUsage.gp3"]),
    ], "2026-10-31", total=5)
    results = {r["instruction"]: r for r in authored_rules.results(conn, {"volume_checks": inv})}
    assert results[instruction]["checked"] == 3
    assert results[instruction]["failed"] == ["vol-1 (123, eu-west-1)", "vol-2 (456, eu-central-1)"]
    assert results[instruction]["truncated"] is True
    assert results["gp2 in eu-west-1"]["failed"] == ["vol-1 (123, eu-west-1)"]


def test_local_billing_uses_latest_observation_per_volume():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE line_items (account_id TEXT, region TEXT, resource_id TEXT, usage_date TEXT,
                 usage_type TEXT, service TEXT, line_item_type TEXT)""")
    rows = [
        ("123", "eu-west-1", "vol-1", "2026-10-29", "EBS:VolumeUsage.gp2"),
        ("123", "eu-west-1", "vol-1", "2026-10-30", "EBS:VolumeUsage.gp3"),
        ("123", "eu-west-1", "vol-2", "2026-10-30", "EBS:VolumeUsage.gp2"),
    ]
    for account, region, resource, day, usage in rows:
        conn.execute("""INSERT INTO line_items (account_id, region, resource_id, usage_date, usage_type, service,
                     line_item_type) VALUES (?, ?, ?, ?, ?, 'AmazonEC2', 'Usage')""",
                     (account, region, resource, day, usage))
    inventory = local_billing_volume_checks(conn, {"start": "2026-10-01", "end": "2026-10-31"})
    assert {v["volume_id"]: v["gp2_rule"] for v in inventory["volumes"]} == {"vol-1": "Pass", "vol-2": "Non-compliant"}
