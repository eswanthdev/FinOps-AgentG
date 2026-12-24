"""Anomalies and budgets in the Google Cloud workspace: the Azure method on Google's bill, its own findings, alerts and minimum."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from tests.test_gcp_workspace import PROJECT, backend


def db():
    from costlens.store import connect
    return connect(":memory:")


def rows(spike_day="2026-12-20", spike=50):
    out = []
    for i in range(1, 23):
        day = f"2026-12-{i:02d}"
        out.append({"subscription": PROJECT, "service": "Compute Engine", "day": day, "nanos": (spike if day == spike_day else 20) * 1_000_000_000})
    return out


def test_gcp_findings_use_their_own_minimum_and_never_mix_with_azure():
    from costlens import azure_anomalies as a
    today = date(2026, 12, 24)
    with a.using("gcp"):
        found, judged = a.find(rows(), today, "INR", {PROJECT: "My Shop"})
        assert a.minimum_nanos("INR") == 10_000_000_000  # 10 rupees a day: the owner's choice for Google Cloud
        assert len(found) == 1 and found[0]["cloud"] == "gcp" and found[0]["owner_source"] == "project" and found[0]["account"] == "My Shop"
        conn = db()
        a.keep(conn, found, judged, "2026-12-24T10:00:00+00:00")
        page = a.summary(conn, "INR", False)
        assert page["source"] == "costlens_gcp" and page["open_count"] == 1 and "Cloud Billing export" in page["method"]["series"]
        subject, text = a.email(found, "https://costlens.example", "Team")
        assert subject.startswith("Google Cloud cost anomaly") and "Nothing was changed in Google Cloud." in text
    assert a.summary(conn, "INR", False)["anomalies"] == []  # the Azure workspace does not see Google's findings
    with a.using("gcp"):
        assert a.find(rows(spike=29), today, "INR")[0] == [] and a.find(rows(spike=31), today, "INR")[0]  # 10 rupees and 20%: 9 is not enough
    assert a.minimum_nanos("INR") == 850_000_000_000  # Azure's stays 850 rupees


def test_gcp_reads_its_own_table_with_labels_for_owners():
    from costlens import azure_anomalies as a
    b, seen = backend(), []
    b._execute = lambda source, sql, params: (seen.append((source, sql)) or [], {})
    with a.using("gcp"):
        a.daily(b, date(2026, 12, 1), date(2026, 12, 24))
        a.driver_rows(b, {"start": "2026-12-20", "baseline_window": ["2026-12-06", "2026-12-19"], "account_id": PROJECT, "service": "Compute Engine"})
    assert all(source == "gcp" and '"gcp_cost"' in sql for source, sql in seen) and "labels AS tags" in seen[1][1]


def test_gcp_budgets_are_on_the_billing_export_before_or_after_credits():
    from costlens.workflow import cost_budgets as cb
    spec = cb.clean({"name": "Shop", "period": "monthly", "limit": "5000", "credits": "include", "filters": {"account": [PROJECT]}}, "gcp")
    assert spec["metric"] == "unblended" and spec["credits"] == "include" and spec["cloud"] == "gcp"
    with pytest.raises(ValueError, match="amortized"):
        cb.clean({"name": "x", "period": "monthly", "limit": "10", "metric": "amortized"}, "gcp")
    conn = db()
    cb.save(conn, "admin", {"name": "Shop", "period": "monthly", "limit": "5000"}, "2026-12-24T10:00:00+00:00", "gcp")
    assert [b["name"] for b in cb.stored(conn, "gcp")] == ["Shop"] and cb.stored(conn, "azure") == [] and cb.stored(conn, "aws") == []


def test_the_server_opens_actions_anomalies_and_budgets_in_gcp():
    from costlens import server
    assert {"/api/automations", "/api/anomalies", "/api/anomalies/alerts", "/api/budgets", "/api/cost-budgets", "/api/forecast"} <= server.GCP_PATHS
