from datetime import date

from costlens.agent.service_checks import storage_checks, utilization


def test_ec2_requires_fresh_complete_peaks():
    end = date(2026, 11, 2)
    row = dict(last_refresh="2026-11-02", lookback_days=14, cpu_max="2", memory_max="9")
    assert utilization(row, end)[0] == "Non-compliant"
    for override, expected in [({"memory_max": ""}, "Unknown"), ({"cpu_max": "10"}, "Pass"),
                               ({"last_refresh": "2026-10-30"}, "Unknown"), ({"lookback_days": 7}, "Unknown")]:
        assert utilization(dict(row, **override), end)[0] == expected


def test_s3_checks_require_unambiguous_scoped_same_day_metrics():
    row = dict(account="1", region="east", resource="bucket", service="S3")
    day = "2026-11-02"
    m = dict(account_id="1", region="east", bucket="bucket", metric="IncompleteMultipartUploadStorageBytes",
             aggregation_level="bucket", unit="bytes", observation_date=day, value=10 * 1024**3)
    for metrics, expected in [([m, m], "Non-compliant"), ([dict(m, value=0)], "Pass"),
                              ([dict(m, account_id="2")], "Unknown"), ([dict(m, observation_date="2026-11-01")], "Unknown"),
                              ([m, dict(m, value=1)], "Unknown")]:
        result = storage_checks([row, row], metrics, day)
        assert [r["status"] for r in result] == [expected]
