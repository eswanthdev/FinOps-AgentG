"""Actions: standing rules that clean up on a schedule, such as removing a disk that has been unattached for a week.

This is the only place such a rule may ever change anything in AWS (owner's decision, 21 December 2026), and in this release it
changes nothing: every rule runs in watch mode, which reads the account and records what the rule would have done and what that
is worth on the bill. The rails are part of the rule itself, so that acting can be switched on later without redesign:

  watch first   a rule starts in watch mode; acting is a separate, typed decision by an administrator
  recoverable   a rule that deletes says how long the snapshot it takes first is kept
  narrow        a rule is limited to accounts, Regions and tags; the keep tag on a resource always wins
  capped        a run touches at most `cap` resources; the rest wait for the next run
  recorded      every run is kept, with each resource and the reason
  never a tool  nothing here is offered to the agent

A resource's time in a state is counted from the first check that saw it there, because AWS does not say when a disk was detached.
Money is read from the bill for each resource (last 30 days); a resource the bill does not name has no amount, never a guess.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from uuid import uuid4

from ..agent import policy_facts

KEEP_TAG = "costlens:keep"  # a resource with this tag, whatever its value, is never touched by any rule
MODES, SCHEDULES = ("watch",), ("daily", "weekly", "monthly")
MOST_RULES, MOST_SHOWN = 50, 200
NANOS_PER_CENT = 10_000_000
# kind -> what it looks for and what it would do. `share` is the part of the resource's bill the change saves.
CATALOG = {
    "unattached_volume": dict(title="Remove unattached disks", reads="ebs", waits=True, deletes=True, share=Decimal(1),
        looks_for="EBS volumes that are attached to nothing", does="Takes a snapshot, then deletes the volume",
        undo="Restore the volume from its snapshot", saving_note="The snapshot that is kept costs a little; the bill after a real run shows the net figure."),
    "unused_address": dict(title="Release unused public addresses", reads="public_ip", waits=True, deletes=False, share=Decimal(1),
        looks_for="Elastic IP addresses that are attached to nothing", does="Releases the address",
        undo="A released address cannot be had back; allocate a new one", saving_note=""),
    "old_volume_type": dict(title="Move disks to gp3", reads="ebs", waits=False, deletes=False, share=Decimal("0.20"),
        looks_for="EBS volumes of the older gp2 type", does="Changes the volume type to gp3, without downtime",
        undo="Change the type back to gp2", saving_note="gp3 storage is priced up to a fifth below gp2; the figure is that fifth of what each disk costs now."),
    "office_hours": dict(title="Stop servers outside working hours", reads="ec2", waits=False, deletes=False, share=None, needs_tags=True,
        default_tags={"nightly-shutdown": ["true"]},
        looks_for="Running EC2 instances tagged for it, such as nightly-shutdown: true", does="Stops them in the evening and starts them again in the morning, on working days",
        undo="Start the instance", saving_note="The figure is the share of the week the servers would be off, taken from what they cost now. Their disks are still billed."),
    # Azure (owner's decision, 23 December 2026): read from the hourly Azure facts file; watch only, nothing is changed in Azure
    "azure_unattached_disk": dict(cloud="azure", title="Remove unattached disks", reads="azure_disk", waits=True, deletes=True, share=Decimal(1),
        looks_for="Managed disks that are attached to nothing", does="Takes a snapshot, then deletes the disk",
        undo="Create a disk from its snapshot", saving_note="The snapshot that is kept costs a little; the bill after a real run shows the net figure."),
    "azure_unused_ip": dict(cloud="azure", title="Remove unused public IP addresses", reads="azure_public_ip", waits=True, deletes=False, share=Decimal(1),
        looks_for="Public IP addresses that are associated with nothing", does="Deletes the address",
        undo="A deleted address cannot be had back; create a new one", saving_note=""),
    "azure_empty_plan": dict(cloud="azure", title="Scale down App Service plans with no running app", reads="azure_app_service_plan", waits=True, deletes=False, share=Decimal(1),
        looks_for="App Service plans whose apps are all stopped, or that have no app", does="Moves the plan to the Free tier (F1), keeping its apps",
        undo="Scale the plan back to its size", saving_note="The Free tier costs nothing. Scaling down fails if an app uses something Free does not have; the rule would then say so."),
    # Google Cloud (owner's decision, 24 December 2026): read from Google's hourly resource list; watch only, nothing is changed in Google
    # Cloud. Google says when a disk was detached, a VM stopped and a snapshot taken, so those waits count from then.
    "gcp_unattached_disk": dict(cloud="gcp", title="Remove unattached disks", reads="gcp_disk", waits=True, deletes=True, share=Decimal(1), wait=7,
        looks_for="Persistent disks that no VM uses", does="Takes a snapshot, then deletes the disk",
        undo="Create a disk from its snapshot", saving_note="The snapshot that is kept costs a little; the bill after a real run shows the net figure."),
    "gcp_unused_ip": dict(cloud="gcp", title="Release unused static IP addresses", reads="gcp_address", waits=True, deletes=False, share=Decimal(1), wait=7,
        looks_for="Static IP addresses that are reserved and used by nothing", does="Releases the address",
        undo="A released address cannot be had back; reserve a new one", saving_note=""),
    "gcp_old_snapshot": dict(cloud="gcp", title="Delete old snapshots", reads="gcp_snapshot", waits=True, deletes=False, share=Decimal(1), wait=90,
        looks_for="Disk snapshots older than the days you set (90 by default)", does="Deletes the snapshot",
        undo="A deleted snapshot cannot be had back", saving_note="Snapshots are stored by change, so deleting one may free less than it shows when a newer snapshot of the same disk depends on it."),
    "gcp_stopped_vm": dict(cloud="gcp", title="Remove VMs stopped for a long time", reads="gcp_vm", waits=True, deletes=True, share=Decimal(1), wait=90,
        looks_for="VMs that have been stopped for the days you set (90 by default)", does="Takes a snapshot of each disk, then deletes the VM and its disks",
        undo="Create the disks from their snapshots and a new VM from them", saving_note="A stopped VM costs only its disks and static addresses; the figure is what those cost now."),
}
CLOUDS = ("aws", "azure", "gcp")
_PROJECT, _GCP_PLACE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]"), re.compile(r"[a-z]+-[a-z]+\d{1,2}(-[a-z])?|global")
_ACCOUNT, _REGION = re.compile(r"\d{12}"), re.compile(r"[a-z]{2}(-[a-z]+)+-\d")
_SUBSCRIPTION, _LOCATION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), re.compile(r"[a-z0-9]{2,40}")


def cloud_of(entry_or_spec: dict) -> str:
    return entry_or_spec.get("cloud", "aws")
_TAG_KEY, _TAG_VALUE = re.compile(r"[\w .:/=+@-]{1,128}"), re.compile(r"[\w .:/=+@-]{0,256}")


def _tag(key: str) -> str:
    return "tag_" + policy_facts.snake(key)


def clean(data, cloud: str = "aws") -> dict:
    """Exactly what a rule may hold. Anything else, and any mode other than watch, is refused. A rule belongs to one cloud's workspace."""
    allowed = {"id", "kind", "name", "mode", "schedule", "accounts", "regions", "tags", "wait_days", "cap", "snapshot_days", "stop_hour", "start_hour", "weekend_off"}
    if not isinstance(data, dict) or set(data) - allowed:
        raise ValueError("A rule has a kind, a name, a schedule, a scope and its limits.")
    kind = data.get("kind")
    if kind not in CATALOG or cloud_of(CATALOG[kind]) != cloud:
        raise ValueError("Choose one of the rules in the catalogue.")
    if data.get("mode", "watch") not in MODES:
        raise ValueError(f"Rules only watch in this release. Nothing in {({'azure': 'Azure', 'gcp': 'Google Cloud'}).get(cloud, 'AWS')} is changed.")
    name = data.get("name").strip() if isinstance(data.get("name"), str) else ""
    if not 1 <= len(name) <= 100 or any(ord(c) < 32 for c in name):
        raise ValueError("Give the rule a name of up to 100 characters.")
    if data.get("schedule", "daily") not in SCHEDULES:
        raise ValueError("A rule runs daily, weekly or monthly.")
    accounts, regions, tags = data.get("accounts") or [], data.get("regions") or [], data.get("tags") or {}
    account_form, region_form = {"azure": (_SUBSCRIPTION, _LOCATION), "gcp": (_PROJECT, _GCP_PLACE)}.get(cloud, (_ACCOUNT, _REGION))
    if not isinstance(accounts, list) or len(accounts) > 50 or any(not isinstance(a, str) or not account_form.fullmatch(a) for a in accounts):
        raise ValueError({"azure": "Subscriptions are written as their ID, like a54bc50d-aed4-4161-811c-f62db29603ad.",
                          "gcp": "Projects are written as their ID, like my-project-123."}.get(cloud, "Accounts are 12-digit account numbers."))
    if not isinstance(regions, list) or len(regions) > 40 or any(not isinstance(r, str) or not region_form.fullmatch(r) for r in regions):
        raise ValueError({"azure": "Locations are written like centralindia.", "gcp": "Locations are written like asia-south1 or asia-south1-a."}.get(cloud, "Regions are written like us-east-1."))
    if not isinstance(tags, dict) or len(tags) > 10 or any(
            not isinstance(k, str) or not _TAG_KEY.fullmatch(k) or not isinstance(v, list) or not 1 <= len(v) <= 20 or any(not isinstance(x, str) or not _TAG_VALUE.fullmatch(x) for x in v)
            for k, v in tags.items()):
        raise ValueError("A tag is a key with one or more values.")
    if kind == "office_hours" and not tags:
        raise ValueError("This rule needs a tag, such as nightly-shutdown: true. Only servers with that tag are stopped; it never applies to every server.")

    def whole(field, default, low, high, what):
        value = data.get(field, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{what} is a whole number from {low} to {high}.")
        return value

    spec = {"kind": kind, "name": name, "mode": "watch", "schedule": data.get("schedule", "daily"), "accounts": sorted(set(accounts)), "regions": sorted(set(regions)),
            "tags": {k: sorted(set(v)) for k, v in sorted(tags.items())}, "cap": whole("cap", 20, 1, 100, "The most resources in one run")}
    if cloud != "aws":
        spec["cloud"] = cloud
    if CATALOG[kind]["waits"]:
        spec["wait_days"] = whole("wait_days", CATALOG[kind].get("wait", 7), 1, 365, "The days to wait")
    if CATALOG[kind]["deletes"]:
        spec["snapshot_days"] = whole("snapshot_days", 30, 7, 3650, "The days a snapshot is kept")
    if kind == "office_hours":
        spec["stop_hour"], spec["start_hour"] = whole("stop_hour", 20, 0, 23, "The hour to stop"), whole("start_hour", 8, 0, 23, "The hour to start")
        if spec["stop_hour"] == spec["start_hour"]:
            raise ValueError("The hour to stop and the hour to start must differ.")
        spec["weekend_off"] = data.get("weekend_off", True) is not False
    return spec


def off_share(spec: dict) -> Decimal:
    """The part of a week a server is stopped under an office-hours rule."""
    night = (spec["start_hour"] - spec["stop_hour"]) % 24
    hours = night * 5 + 48 if spec["weekend_off"] else night * 7
    return Decimal(hours) / Decimal(168)


def save(conn, user: str, data, now: str, cloud: str = "aws") -> dict:
    spec, rule_id = clean(data, cloud), data.get("id") if isinstance(data, dict) else None
    if rule_id is not None:
        if not isinstance(rule_id, str) or rule_id not in {r["id"] for r in stored(conn, cloud)}:
            raise ValueError("This rule no longer exists.")
        conn.execute("UPDATE automation_rules SET spec = ?, updated_by = ?, updated_at = ? WHERE id = ?", (json.dumps(spec, sort_keys=True), user, now, rule_id))
    else:
        if conn.execute("SELECT COUNT(*) FROM automation_rules WHERE deleted = 0").fetchone()[0] >= MOST_RULES:
            raise ValueError(f"There can be at most {MOST_RULES} rules.")
        rule_id = uuid4().hex
        conn.execute("INSERT INTO automation_rules (id, spec, created_by, created_at, updated_by, updated_at, deleted) VALUES (?, ?, ?, ?, ?, ?, 0) ON CONFLICT(id) DO NOTHING",
                     (rule_id, json.dumps(spec, sort_keys=True), user, now, user, now))
    return {"id": rule_id, **spec}


def remove(conn, rule_id, user: str, now: str, cloud: str = "aws") -> None:
    if not isinstance(rule_id, str) or rule_id not in {r["id"] for r in stored(conn, cloud)}:
        raise ValueError("This rule no longer exists.")
    conn.execute("UPDATE automation_rules SET deleted = 1, updated_by = ?, updated_at = ? WHERE id = ?", (user, now, rule_id))


def stored(conn, cloud: str = "aws") -> list[dict]:
    """The rules of one cloud's workspace."""
    rows = conn.execute("SELECT id, spec, updated_by, updated_at FROM automation_rules WHERE deleted = 0 ORDER BY created_at").fetchall()
    found = [{"id": r[0], **json.loads(r[1]), "updated_by": r[2], "updated_at": r[3]} for r in rows]
    return [r for r in found if cloud_of(r) == cloud]


def _in_state(kind: str, row: dict) -> bool:
    if kind == "gcp_unattached_disk":
        return row.get("users") == 0
    if kind == "gcp_unused_ip":
        return row.get("status") == "RESERVED"
    if kind == "gcp_old_snapshot":
        return row.get("status") in (None, "READY")
    if kind == "gcp_stopped_vm":
        return row.get("status") in ("TERMINATED", "STOPPED", "SUSPENDED")
    if kind == "azure_unattached_disk":
        return row.get("attached") is False
    if kind == "azure_unused_ip":
        return row.get("associated") is False
    if kind == "azure_empty_plan":
        return row.get("apps_running") == 0
    if kind == "unattached_volume":
        return row.get("state") == "available"
    if kind == "unused_address":
        return row.get("associated") is False
    if kind == "old_volume_type":
        return row.get("volume_type") == "gp2" and row.get("state") in ("available", "in-use")
    return row.get("state") == "running"


def _in_scope(spec: dict, row: dict) -> bool:
    return ((not spec["accounts"] or row.get("account") in spec["accounts"]) and (not spec["regions"] or row.get("region") in spec["regions"])
            and all(row.get(_tag(k)) in v for k, v in spec["tags"].items()))


def _what(kind: str, row: dict) -> str:
    if kind in ("gcp_unattached_disk", "gcp_old_snapshot"):
        return " ".join(str(p) for p in (f"{row.get('size_gib')} GB" if row.get("size_gib") else "", row.get("sku") or "") if p)
    if kind == "gcp_unused_ip":
        return str(row.get("public_ip") or "")
    if kind == "gcp_stopped_vm":
        return " · ".join(p for p in (str(row.get("sku") or ""), f"{row.get('parts')} disk{'s' if row.get('parts') != 1 else ''}" if row.get("parts") else "") if p)
    if kind == "azure_unattached_disk":
        return " ".join(str(p) for p in (f"{row.get('size_gib')} GiB" if row.get("size_gib") is not None else "", row.get("sku") or "") if p)
    if kind == "azure_unused_ip":
        return str(row.get("public_ip") or row.get("sku") or "")
    if kind == "azure_empty_plan":
        apps = row.get("apps")
        return " · ".join(p for p in (str(row.get("sku") or ""), f"{apps} stopped app{'s' if apps != 1 else ''}" if isinstance(apps, int) and apps else "no app") if p)
    if CATALOG[kind]["reads"] == "ebs":
        return " ".join(str(p) for p in (f"{row.get('size_gib')} GiB" if row.get("size_gib") is not None else "", row.get("volume_type") or "") if p)
    return str(row.get("public_ip") or "") if kind == "unused_address" else str(row.get("instance_type") or "")


def note_seen(conn, inventory: dict, now: datetime) -> None:
    """Remember when each resource was first seen in a waiting state, and forget the ones that left it. A kind that could not be read whole forgets nothing."""
    stamp = now.isoformat()
    for kind, entry in CATALOG.items():
        info = inventory.get(entry["reads"])
        if not entry["waits"] or info is None:
            continue
        for row in info["records"]:
            if _in_state(kind, row) and row.get("resource_id"):
                conn.execute("INSERT INTO automation_seen (state, account, resource_id, first_seen, last_seen) VALUES (?, ?, ?, ?, ?) "
                             "ON CONFLICT(state, account, resource_id) DO UPDATE SET last_seen = excluded.last_seen", (kind, row["account"], row["resource_id"], stamp, stamp))
        if info.get("complete"):
            conn.execute("DELETE FROM automation_seen WHERE state = ? AND last_seen < ?", (kind, stamp))


def first_seen(conn) -> dict:
    return {(r[0], r[1], r[2]): datetime.fromisoformat(r[3]) for r in conn.execute("SELECT state, account, resource_id, first_seen FROM automation_seen")}


def evaluate(spec: dict, inventory: dict, seen: dict, now: datetime) -> dict:
    """What one rule would do now. Reads only what was already read from AWS; changes nothing."""
    kind = spec["kind"]
    entry, info = CATALOG[kind], inventory.get(CATALOG[kind]["reads"])
    found = {"would_act": [], "waiting": [], "kept": 0, "over_cap": 0, "complete": bool(info and info.get("complete")), "notes": list((info or {}).get("errors") or [])[:3]}
    if info is None:
        found["notes"] = ["These resources could not be read."]
        return found
    for row in info["records"]:
        if not _in_state(kind, row) or not _in_scope(spec, row) or not row.get("resource_id"):
            continue
        if _tag(KEEP_TAG) in row:
            found["kept"] += 1
            continue
        item = {"id": row["resource_id"], "account": row.get("account"), "region": row.get("region"), "name": row.get("tag_name") or "", "what": _what(kind, row)}
        if entry["waits"]:
            since = seen.get((kind, row.get("account"), row["resource_id"]), now)
            known = row.get("days_in_state")  # Azure says when a disk was last detached; use it when it is longer than CostLens's own clock
            if isinstance(known, int) and not isinstance(known, bool) and known >= 0:
                since = min(since, now - timedelta(days=known))
            item["days"] = int((now - since).total_seconds() // 86400)
            item["since"] = since.date().isoformat()
            if item["days"] < spec["wait_days"]:
                found["waiting"].append(item)
                continue
        found["would_act"].append(item)
    found["would_act"].sort(key=lambda i: (-(i.get("days") or 0), i["id"]))
    found["waiting"].sort(key=lambda i: (-(i.get("days") or 0), i["id"]))
    found["over_cap"] = max(0, len(found["would_act"]) - spec["cap"])
    return found


def price(spec: dict, found: dict, resource_costs) -> None:
    """Put the bill's figure on each resource a rule would act on or is waiting for, and add up what acting would save a month.

    `resource_costs(resources)` gives the bill of the last 30 days per resource, or None for one the bill does not name."""
    entry = CATALOG[spec["kind"]]
    share = off_share(spec) if spec["kind"] == "office_hours" else entry["share"]
    items = (found["would_act"] + found["waiting"])[:MOST_SHOWN]
    found.update(saving_cents=None, priced=0, unpriced=0)
    if not items or resource_costs is None:
        return
    try:
        costs = resource_costs([{"kind": entry["reads"], "account": i["account"], "id": i["id"]} for i in items])["costs"]
    except Exception:  # noqa: BLE001 - the rule is still shown; its money is said to be unknown
        return
    total = 0
    for item, cost in zip(items, costs):
        if cost is None:
            continue
        item["cost_cents"] = int((Decimal(cost["nanos"]) / NANOS_PER_CENT).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
        item["saving_cents"] = int((Decimal(cost["nanos"]) * share / NANOS_PER_CENT).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
    acting = found["would_act"][:spec["cap"]]
    for item in acting:
        total += item.get("saving_cents", 0)
    found["priced"] = sum(1 for i in acting if "saving_cents" in i)
    found["unpriced"] = len(acting) - found["priced"]
    found["saving_cents"] = total if found["priced"] else None


def period(schedule: str, now: datetime) -> str:
    """The name of the run a check belongs to: one a day, a week or a month."""
    if schedule == "weekly":
        year, week, _ = now.isocalendar()
        return f"{year:04d}-W{week:02d}"
    return now.strftime("%Y-%m") if schedule == "monthly" else now.strftime("%Y-%m-%d")


def record(conn, rule: dict, found: dict, now: datetime) -> None:
    """Keep what this run found. Checks within one run period replace each other, so a daily rule has one line a day."""
    kept = {**found, "would_act": found["would_act"][:MOST_SHOWN], "waiting": found["waiting"][:MOST_SHOWN], "would_act_count": len(found["would_act"]), "waiting_count": len(found["waiting"])}
    conn.execute("INSERT INTO automation_runs (rule_id, period, mode, found, checked_at) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT(rule_id, period) DO UPDATE SET mode = excluded.mode, found = excluded.found, checked_at = excluded.checked_at",
                 (rule["id"], period(rule["schedule"], now), rule["mode"], json.dumps(kept, sort_keys=True), now.isoformat()))


def runs(conn, rule_id: str, limit: int = 10) -> list[dict]:
    out = []
    for r in conn.execute("SELECT period, mode, found, checked_at FROM automation_runs WHERE rule_id = ? ORDER BY checked_at DESC LIMIT ?", (rule_id, limit)):
        found = json.loads(r[2])
        out.append({"period": r[0], "mode": r[1], "checked_at": r[3], "would_act": found.get("would_act_count", 0), "waiting": found.get("waiting_count", 0),
                    "saving_cents": found.get("saving_cents"), "complete": found.get("complete", False)})
    return out


def latest(conn, rule_id: str) -> dict | None:
    row = conn.execute("SELECT found, checked_at FROM automation_runs WHERE rule_id = ? ORDER BY checked_at DESC LIMIT 1", (rule_id,)).fetchone()
    return {**json.loads(row[0]), "checked_at": row[1]} if row else None


def needed(rules: list[dict], cloud: str = "aws") -> set[str]:
    return {CATALOG[r["kind"]]["reads"] for r in rules} | {e["reads"] for e in CATALOG.values() if e["waits"] and cloud_of(e) == cloud}


def check_all(conn, survey, resource_costs, now: datetime | None = None, only: str | None = None, cloud: str = "aws") -> dict:
    """One check of every rule of one cloud (or one rule): read once, note what is waiting, and record what each rule would do.

    `survey(kinds)` reads resources, read-only. Nothing here calls an operation that changes anything in AWS or Azure."""
    now = now or datetime.now(timezone.utc)
    rules = stored(conn, cloud)
    done = {"rules": 0, "would_act": 0}
    if not rules and only is None:
        inventory = survey(needed([], cloud))  # the clock for waiting starts before the first rule exists
        note_seen(conn, inventory, now)
        return done
    inventory = survey(needed(rules, cloud))
    note_seen(conn, inventory, now)
    seen = first_seen(conn)
    for rule in rules:
        if only is not None and rule["id"] != only:
            continue
        found = evaluate(rule, inventory, seen, now)
        price(rule, found, resource_costs)
        record(conn, rule, found, now)
        done["rules"] += 1
        done["would_act"] += min(len(found["would_act"]), rule["cap"])
    return done


def preview(conn, data, survey, resource_costs, now: datetime | None = None, cloud: str = "aws") -> dict:
    """What a rule that is not saved yet would do right now."""
    now, spec = now or datetime.now(timezone.utc), clean(data, cloud)
    inventory = survey({CATALOG[spec["kind"]]["reads"]})
    found = evaluate(spec, inventory, first_seen(conn), now)
    price(spec, found, resource_costs)
    return {**found, "would_act_count": len(found["would_act"]), "waiting_count": len(found["waiting"]), "would_act": found["would_act"][:MOST_SHOWN], "waiting": found["waiting"][:MOST_SHOWN]}


def catalog(cloud: str = "aws") -> list[dict]:
    return [{"kind": kind, "needs_tags": False, "default_tags": {}, **{k: v for k, v in entry.items() if k not in ("share", "reads", "cloud")}}
            for kind, entry in CATALOG.items() if cloud_of(entry) == cloud]


def azure_inventory(doc: dict | None, why: str | None, kinds: set[str]) -> dict:
    """The Azure resources the rules read, from the hourly Azure facts file (azure_facts), in the rows the rules compare."""
    wanted = {"azure_disk": "disk", "azure_public_ip": "public_ip", "azure_app_service_plan": "app_service_plan"}
    if doc is None:
        return {kind: {"records": [], "complete": False, "errors": [why or "The Azure resources have not been read yet. They are read every hour."]} for kind in kinds if kind in wanted}
    out = {}
    for kind in kinds:
        if kind not in wanted:
            continue
        records = []
        for r in doc.get("resources") or []:
            if r.get("kind") != wanted[kind]:
                continue
            f = r.get("facts") or {}
            row = {k: v for k, v in f.items() if k.startswith("tag_") and k != "tag_count"}
            row.update(resource_id=r["id"], account=r.get("subscription"), region=r.get("location"), tag_name=r.get("name") or "",
                       attached=f.get("attached"), associated=f.get("associated"), apps_running=f.get("apps_running"), apps=f.get("apps"),
                       sku=f.get("sku_name"), size_gib=f.get("disk_size_gb"), public_ip=f.get("ip_address"),
                       days_in_state=f.get("unattached_days") if kind == "azure_disk" and f.get("attached") is False else None)
            records.append(row)
        out[kind] = {"records": records, "complete": bool(doc.get("complete")), "errors": list(doc.get("errors") or [])[:3]}
    return out


def gcp_inventory(doc: dict | None, why: str | None, kinds: set[str], now: datetime | None = None) -> dict:
    """The Google Cloud resources the rules read, from Google's hourly resource list (ingest/gcp_resources), in the rows the rules compare.
    A label costlens-keep (Google labels cannot hold a colon) keeps a resource from every rule, as the costlens:keep tag does."""
    from ..query.gcp_topology import collection
    wanted = {"gcp_disk": "disks", "gcp_address": "addresses", "gcp_snapshot": "snapshots", "gcp_vm": "instances"}
    if doc is None:
        return {kind: {"records": [], "complete": False, "errors": [why or "Google Cloud's resources have not been read yet. They are read every hour."]} for kind in kinds if kind in wanted}
    now = now or datetime.now(timezone.utc)

    def days(stamp):
        try:
            return max(0, (now - datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))).days)
        except (TypeError, ValueError):
            return None
    out, complete = {}, not any("details could not be read" in e for e in doc.get("errors") or [])
    for kind in kinds:
        if kind not in wanted:
            continue
        records = []
        for r in doc.get("resources") or []:
            if collection(r.get("id") or "") != wanted[kind] or r.get("facts") is None:
                continue
            f, labels = r["facts"], r.get("labels") or {}
            row = {_tag(k): str(v) for k, v in labels.items()}
            if "costlens-keep" in labels:
                row[_tag(KEEP_TAG)] = labels["costlens-keep"]
            row.update(resource_id=r["id"], account=r["id"].split("/projects/", 1)[-1].split("/", 1)[0], region=r.get("location") or "", tag_name=r.get("name") or "",
                       status=str(f.get("state") or f.get("status") or "").upper() or None, users=f.get("users"), size_gib=f.get("size_gb"),
                       sku=f.get("disk_type") or f.get("machine_type"), public_ip=f.get("address"), parts=len(r.get("refs") or []) if kind == "gcp_vm" else None)
            row["days_in_state"] = (days(f.get("detached_at") or f.get("created")) if kind == "gcp_disk" else days(f.get("created")) if kind == "gcp_snapshot"
                                    else days(f.get("stopped_at")) if kind == "gcp_vm" else None)
            records.append(row)
        out[kind] = {"records": records, "complete": complete, "errors": list(doc.get("errors") or [])[:3]}
    return out


def next_run(schedule: str, now: datetime) -> str:
    """The day the next run starts, at the beginning of the next day, week or month."""
    day = now.date()
    if schedule == "weekly":
        return (day + timedelta(days=7 - day.weekday())).isoformat()
    if schedule == "monthly":
        return (day.replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()
    return (day + timedelta(days=1)).isoformat()
