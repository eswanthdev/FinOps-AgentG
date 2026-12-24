"""Actions in the Google Cloud workspace: the four watch rules over Google's resource list. Nothing is changed in Google Cloud."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tests.test_gcp_visualize import DISK, FREE_DISK, IP, SNAP, VM, inventory
from tests.test_gcp_workspace import PROJECT

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def db():
    from costlens.store import connect
    return connect(":memory:")


def doc():
    d = inventory()
    d["resources"][3]["facts"]["status"] = "RESERVED"
    d["resources"].append({"id": FREE_DISK.replace("old-data", "kept"), "name": "kept", "type": "compute.googleapis.com/Disk", "labels": {"costlens-keep": "yes"},
                           "facts": {"users": 0, "detached_at": "2026-01-01T00:00:00Z"}, "refs": []})
    return d


def test_the_rules_belong_to_the_gcp_workspace_and_only_watch():
    from costlens.workflow import automations as a
    assert {r["kind"] for r in a.catalog("gcp")} == {"gcp_unattached_disk", "gcp_unused_ip", "gcp_old_snapshot", "gcp_stopped_vm"}
    spec = a.clean({"kind": "gcp_old_snapshot", "name": "Old snapshots", "accounts": [PROJECT], "regions": ["asia-south1"]}, "gcp")
    assert spec["wait_days"] == 90 and spec["cloud"] == "gcp" and spec["mode"] == "watch"
    assert a.clean({"kind": "gcp_stopped_vm", "name": "Stopped"}, "gcp")["wait_days"] == 90
    assert a.clean({"kind": "gcp_unattached_disk", "name": "Disks"}, "gcp")["wait_days"] == 7
    with pytest.raises(ValueError, match="Google Cloud is changed"):
        a.clean({"kind": "gcp_unused_ip", "name": "x", "mode": "act"}, "gcp")
    with pytest.raises(ValueError, match="Projects are written"):
        a.clean({"kind": "gcp_unused_ip", "name": "x", "accounts": ["123456789012"]}, "gcp")
    with pytest.raises(ValueError, match="catalogue"):
        a.clean({"kind": "gcp_unused_ip", "name": "x"}, "aws")


def test_each_rule_finds_what_google_lists_and_waits_from_google_s_own_dates():
    from costlens.workflow import automations as a
    conn = db()
    inv = a.gcp_inventory(doc(), None, {"gcp_disk", "gcp_address", "gcp_snapshot", "gcp_vm"}, NOW)
    seen = a.first_seen(conn)
    run = lambda kind, **more: a.evaluate(a.clean({"kind": kind, "name": kind, **more}, "gcp"), inv, seen, NOW)  # noqa: E731
    disks = run("gcp_unattached_disk")
    assert [i["name"] for i in disks["would_act"]] == ["old-data"] and disks["would_act"][0]["days"] == 60 and disks["kept"] == 1
    assert [i["id"] for i in run("gcp_unused_ip")["waiting"]] == [IP]  # first seen now: it waits 7 days
    snaps = run("gcp_old_snapshot")
    assert [i["id"] for i in snaps["would_act"]] == [SNAP] and snaps["would_act"][0]["days"] == 145
    vms = run("gcp_stopped_vm")
    assert [i["id"] for i in vms["would_act"]] == [VM] and vms["would_act"][0]["days"] == 113 and "e2-micro" in vms["would_act"][0]["what"]
    assert run("gcp_stopped_vm", wait_days=200)["waiting"][0]["id"] == VM
    assert run("gcp_unattached_disk", accounts=["other-project-1"])["would_act"] == []
    none = a.gcp_inventory(None, "not read yet", {"gcp_disk"})
    assert none["gcp_disk"]["records"] == [] and not none["gcp_disk"]["complete"]
    assert DISK not in [i["id"] for i in disks["would_act"] + disks["waiting"]]  # used by a VM


def test_a_check_is_priced_from_the_bill_and_recorded():
    from costlens.workflow import automations as a
    conn = db()
    rule = a.save(conn, "admin", {"kind": "gcp_unattached_disk", "name": "Disks"}, "2026-12-24T12:00:00+00:00", "gcp")
    a.save(conn, "admin", {"kind": "unattached_volume", "name": "AWS disks"}, "2026-12-24T12:00:00+00:00", "aws")
    costs = lambda resources: {"costs": [{"nanos": 40_000_000_000} if r["id"] == FREE_DISK else None for r in resources]}  # noqa: E731
    done = a.check_all(conn, lambda kinds: a.gcp_inventory(doc(), None, kinds, NOW), costs, NOW, cloud="gcp")
    assert done == {"rules": 1, "would_act": 1}
    latest = a.latest(conn, rule["id"])
    assert latest["saving_cents"] == 4000 and latest["would_act"][0]["cost_cents"] == 4000
    assert [r["kind"] for r in a.stored(conn, "gcp")] == ["gcp_unattached_disk"]
