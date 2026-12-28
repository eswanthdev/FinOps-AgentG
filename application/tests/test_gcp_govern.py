"""Govern in the Google Cloud workspace: written policies over Google's resource list, kept apart from AWS and Azure. Nothing is changed."""
from __future__ import annotations

from datetime import date

import pytest

from tests.test_gcp_visualize import FREE_DISK, VM, inventory
from tests.test_gcp_workspace import PROJECT

TODAY = date(2026, 12, 24)


def db():
    from costlens.store import connect
    return connect(":memory:")


def doc():
    from costlens.agent import gcp_policy
    inv = inventory()
    inv["resources"][0].update(labels={"owner": "asha", "env": "dev"}, created="2026-01-01T00:00:00Z")
    cost = {"resources": [{"project": PROJECT, "name": "old-data", "resource": FREE_DISK.replace("old-data", "77"), "nanos": 40_000_000_000}]}
    return gcp_policy.facts(inv, cost, TODAY)


def test_the_facts_hold_labels_owner_age_and_cost():
    d = doc()
    vm = next(r for r in d["resources"] if r["kind"] == "compute_instance")
    assert vm["facts"]["tag_owner"] == "asha" and vm["facts"]["has_owner"] and vm["facts"]["environment"] == "non-production" and vm["facts"]["age_days"] == 357
    assert vm["facts"]["state"] == "TERMINATED" and vm["facts"]["stopped_days"] == 114 and vm["facts"]["machine_type"] == "e2-micro"
    disk = next(r for r in d["resources"] if r["id"] == FREE_DISK)
    assert disk["kind"] == "compute_disk" and disk["facts"]["attached"] is False and disk["cost_nanos"] == 40_000_000_000 and disk["facts"]["cost_30d"] == 40.0
    assert vm["cost_nanos"] == 0  # the bill was read and names nothing for it


def test_a_policy_decides_each_resource_and_stays_in_its_workspace():
    from costlens.agent import authored_rules, gcp_policy
    conn = db()
    key = gcp_policy.key_for({"service": "compute_disk", "any_of": [[{"field": "attached", "op": "eq", "value": "false"}]]})
    assert key.startswith("gcp1:")
    authored_rules.save(conn, "Unattached disks are non-compliant", key)
    found = gcp_policy.results(conn, doc(), detail=True, today=TODAY)
    assert len(found) == 1 and [i["id"] for i in found[0]["failed_items"]] == [FREE_DISK] and found[0]["passed"] == 1
    assert found[0]["failed_items"][0]["service"] == "persistent disks" and found[0]["service"] == "persistent disks"  # the Non-compliant tab groups by it
    assert [(i["service"], i["kind"]) for i in found[0]["compliant_items"]] == [("persistent disks", "compute_disk")] and FREE_DISK not in [i["id"] for i in found[0]["compliant_items"]]
    assert authored_rules.results(conn, {"volume_checks": []}, today=TODAY) == []  # the AWS workspace does not see it
    from costlens.agent import azure_policy
    assert azure_policy.saved(conn) == []
    owner = gcp_policy.ask("Which resources have no owner?", conn, doc(), lambda n: f"₹{n / 1e9:.2f}")
    assert "have no owner label" in owner["message"]
    cost = gcp_policy.ask("What do non-compliant resources cost?", conn, doc(), lambda n: f"₹{n / 1e9:.2f}")
    assert "₹40.00" in cost["message"]
    with pytest.raises(ValueError):
        gcp_policy.validate({"service": "disks", "any_of": [[{"field": "x", "op": "eq", "value": "1"}]]})


def test_the_ledger_and_the_server_keep_gcp_apart():
    from costlens import server
    from costlens.agent import policy_ledger
    assert policy_ledger._cloud("gcp")[0] == "rule_key LIKE 'gcp1:%'" and "gcp1" in policy_ledger._cloud("aws")[0]
    assert {"/api/govern", "/api/govern/rules", "/api/govern/rules/remove"} <= server.GCP_PATHS
    assert {"/api/govern/code", "/api/repositories"} <= server.GCP_PATHS  # the code check reads google_ Terraform too


def test_habits_of_the_google_resources_are_suggested_as_policies_in_googles_words():
    from costlens.agent import gcp_policy
    conn = db()
    address = lambda n, status: {"id": f"//compute.googleapis.com/projects/{PROJECT}/regions/asia-south1/addresses/ip-{n}", "name": f"ip-{n}", "type": "compute.googleapis.com/Address",  # noqa: E731
                                 "location": "asia-south1", "attributes": {"status": status}, "labels": {"team": "web"} if n else {}, "facts": {}, "refs": []}
    inv = {"read_at": "2026-12-24T10:00:00Z", "resources": [address(n, "RESERVED" if n == 0 else "IN_USE") for n in range(10)]}
    found = gcp_policy.suggestions(conn, gcp_policy.facts(inv, None, TODAY))
    by = {o["instruction"]: o for o in found["suggestions"]}
    idle = by["Mark static IP addresses that are reserved and not in use as non-compliant"]
    assert idle["key"].startswith("gcp1:") and idle["outlier_count"] == 1 and idle["outliers"][0]["id"].endswith("/ip-0") and "9 of 10" in idle["evidence"]
    assert "Mark static IP addresses without the label team as non-compliant" in by and found["read"] == ["10 static IP addresses"]
    conn.execute("INSERT INTO gov_suggestions_dismissed VALUES (?, ?, ?)", (idle["key"], "a", "now"))
    assert idle["key"] not in [o["key"] for o in gcp_policy.suggestions(conn, gcp_policy.facts(inv, None, TODAY))["suggestions"]]
    assert gcp_policy.suggestions(conn, None)["state"] == "unavailable"
