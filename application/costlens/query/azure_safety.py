"""Is it safe to do what an Azure recommendation says? The same three answers as on AWS (query/safety.py), from Azure's own records.

The check reads the hourly Azure resource list (azure_resources): whether the resource is still there and in the state the
finding saw, what uses it and in which state, what Azure Monitor counted in the last 14 days, and who changed it lately in the
Activity Log. It returns what safety.verdict reads: ok (go ahead), stop (keep: something uses it now), gone, or care (check first).
A setting change that depends on licences, plans or habits nobody records is always care. Nothing is changed in Azure.
"""
from __future__ import annotations

from datetime import date, datetime

from . import azure_load as load

RECENT = 14  # days: use within this window means something may still need it
NAMES = {"microsoft.web/sites": "app", "microsoft.compute/virtualmachines": "machine", "microsoft.network/networkinterfaces": "network card"}
# What each finding asks a person to verify, when it is a change of setting rather than taking away something unused.
SETTINGS = {
    "az-vm-hybrid-benefit": "Hybrid Benefit is right only if you hold enough Windows Server licences with Software Assurance. Count them first.",
    "az-vm-nonprod-hours": "Shutting it down at night is undone by starting it. Check nobody runs jobs on it at night or at weekends.",
    "az-storage-grs-nonprod": "Changing GRS to LRS drops the copy in the second region. Check no recovery plan relies on it.",
    "az-storage-no-lifecycle": "A lifecycle rule moves or deletes blobs by age. Check which containers it should leave alone.",
    "az-sql-serverless-nonprod": "Serverless pauses when idle and the first query after a pause waits for it to wake. Check the app tolerates that.",
    "az-sql-hybrid-benefit": "Hybrid Benefit is right only if you hold SQL Server licences with Software Assurance. Count them first.",
    "az-sql-backup-local-nonprod": "Locally redundant backups cannot be restored in another region. Check that is acceptable for this database.",
    "az-sql-elastic-pool": "A pool shares compute. Check the databases are not busy at the same times.",
    "az-sqlmi-stop-nonprod": "A stopped instance takes minutes to start. Check nobody needs it outside working hours.",
    "az-cosmos-regions-nonprod": "Removing a region removes its copy and its local reads. Check no app reads from it.",
    "az-la-retention": "Data older than the new retention is deleted. Check no audit needs it, or move it to long-term retention first.",
    "az-la-no-cap-nonprod": "Past the cap, new logs are dropped until the next day. Check no alert depends on them.",
    "az-la-commitment-tier": "A commitment tier is billed for its daily amount for at least 31 days. Check ingestion stays above it.",
    "az-plan-underused": "A smaller size has half the processor and memory. Check the busiest hours of the week, not only the average.",
    "az-plan-scale-in": "Fewer instances serve the same traffic. Autoscale rules keep the busiest hours covered.",
    "az-vm-underused": "Programs inside may need the machine at times the figures do not show. Ask its owner first.",
    "az-sql-underused": "Fewer vCores answer the same queries more slowly at the busiest times. Check the busiest hours first.",
    "az-cosmos-ru-low": "Lower throughput throttles requests above it. Autoscale avoids that.",
}


# A finding of a general bill check (azure_optimize.BILL_TYPES) rests on the bill alone, so a person always looks first.
BILL_CARE = {
    "always_on": "The bill shows it running through weekends. Stopping it then is undone by starting it. Check nobody uses it at weekends.",
    "non_prod_always_on": "The bill shows it running through weekends. Stopping it then is undone by starting it. Check nobody uses it at weekends.",
    "non_prod_present": "A lower tier has less capacity and fewer features. Check that this environment does not depend on them.",
    "present": "The bill shows the charge, not why it is there. Ask the owner whether it is still needed.",
}


def _bill_kind(rule) -> str | None:
    from .azure_optimize import bill_checks_on
    found = bill_checks_on().get(str(rule or ""))
    return found[1]["type"] if found else None


def _when(stamp: str) -> str:
    from .azure_evidence import when
    return when(stamp)


def _facts(r: dict, users: list[dict], events: list[dict]) -> list[str]:
    f, out = r.get("facts") or {}, []
    state = f.get("power") or f.get("state")
    if state:
        out.append(f"{r['name']} is {state.lower()} now.")
    for u in users[:4]:
        uf = u.get("facts") or {}
        out.append(f"{NAMES.get(u['type'], u['type'].rsplit('/', 1)[-1])} {u['name']} uses it" + (f" and is {(uf.get('state') or uf.get('power')).lower()}" if uf.get("state") or uf.get("power") else "") + ".")
    if f.get("owner"):
        out.append(f"Its owner tag names {f['owner']}.")
    if events:
        e = events[0]
        out.append(f"Last change: {e['caller'] or 'someone not recorded'} on {_when(e['time'])} ({e['operation'].rsplit('/', 1)[-1]}).")
    return out


def check(rec: dict, doc: dict | None, today: date) -> dict:
    """The check for one recommendation: verdict (ok, stop, gone, care), headline, facts, steps and what could not be read."""
    if doc is None:
        return {"verdict": "unknown", "headline": "The Azure resource list has not been read yet, so nothing was checked.", "facts": [], "steps": [], "unknown": []}
    rid, rule = str(rec.get("resource_key") or rec.get("resource_arn") or "").lower(), rec.get("rule_id") or _advisor_rule(rec)
    by_id = {x["id"]: x for x in doc.get("resources") or []}
    read = (doc.get("read_at") or "")[:16].replace("T", " ")
    if not rid.startswith("/subscriptions/"):
        return {"verdict": "unknown", "headline": "This is about a subscription or a kind of use, not one resource, so there is nothing to check in Azure.", "facts": [], "steps": [], "unknown": []}
    events = [e for e in doc.get("activity") or [] if e.get("resource") == rid]
    r = by_id.get(rid)
    if r is None:
        gone = next((e for e in events if e.get("kind") == "deleted"), None)
        return {"verdict": "gone", "headline": "Azure no longer lists it" + (f": {gone['caller']} deleted it on {_when(gone['time'])}." if gone else f" (read {read} UTC)."),
                "facts": [], "steps": [], "unknown": []}
    users = [x for x in by_id.values() if rid in (x.get("refs") or [])]
    f, facts, cut = r.get("facts") or {}, _facts(r, [x for x in by_id.values() if rid in (x.get("refs") or [])], events), load.since(today, RECENT)
    unknown = [] if r.get("metrics") or r["type"] not in _MEASURED else ["Azure Monitor figures for it were not read, so its use is not known."]
    made = lambda verdict, headline, steps=(): {"verdict": verdict, "headline": headline, "facts": facts[:8], "steps": list(steps)[:6], "unknown": unknown}  # noqa: E731

    if rule in ("az-plan-empty", "az-plan-stopped"):
        apps = [x for x in users if x["type"] == "microsoft.web/sites"]
        running = [x for x in apps if (x.get("facts") or {}).get("state") == "Running"]
        if running:
            return made("stop", f"{running[0]['name']} on this plan is running now, so the plan is in use.")
        served = [(x["name"], load.total(x, "Requests", cut) or 0, load.last_used(x, "Requests")) for x in apps]
        busy = [s for s in served if s[1] > 0]
        stopped = [e for x in apps for e in doc.get("activity") or [] if e.get("resource") == x["id"] and e["operation"].lower().endswith("/stop/action")
                   and e["time"][:10] >= cut.isoformat()]
        if busy:
            name, n, last = busy[0]
            return made("care", f"{name} served {n:,.0f} requests in the last {RECENT} days, the last on {last}. It may still be needed.",
                        ["Ask who stopped it whether it will be started again.", "Delete the apps first, then the plan."])
        if stopped:
            e = stopped[0]
            return made("care", f"{e['caller'] or 'Someone'} stopped an app on it on {_when(e['time'])}, less than {RECENT} days ago.", ["Ask them whether it will be started again."])
        if any(load.measured(x, "Requests") == 0 for x in apps):
            unknown.append("Requests of its apps were not read.")
            return made("care", "Its apps are stopped, but their requests were not read.")
        return made("ok", "Its apps are stopped and served no requests in the last 30 days." if apps else "No app is on it.",
                    ["Delete the apps on it first, then the plan."] if apps else [])
    if rule == "az-disk-unattached":
        if f.get("state") != "Unattached":
            return made("stop", f"The disk is {str(f.get('state') or 'in use').lower()} now, so it is in use.")
        return made("ok", "The disk is attached to nothing.", ["Take a snapshot first if its data may be needed."])
    if rule == "az-ip-unattached":
        if f.get("attached"):
            return made("stop", "The address is attached now.")
        used = load.total(r, "ByteCount", cut)
        return made("care", f"Attached to nothing, but it carried traffic in the last {RECENT} days.") if used else made("ok", "Attached to nothing and no traffic.")
    if rule in ("az-lb-empty", "az-appgw-empty", "az-nat-unused"):
        empty = f.get("subnets") == 0 if rule == "az-nat-unused" else f.get("backends") == 0
        if not empty:
            return made("stop", "It has backends or subnets now, so it is in use.")
        used = load.total(r, "ByteCount" if rule != "az-appgw-empty" else "Throughput", cut)
        return made("care", f"Empty, but traffic went through it in the last {RECENT} days.") if used else made("ok", "Empty, with no traffic.")
    if rule == "az-vm-stopped":
        if f.get("power") != "stopped":
            return made("stop" if f.get("power") == "running" else "ok", f"The machine is {f.get('power') or 'in another state'} now.")
        return made("ok", "Stopped but not deallocated. Deallocating is undone by starting it.", ["Deallocate it from the Azure portal or with az vm deallocate."])
    if rule == "az-registry-unused":
        pulls = load.total(r, "TotalPullCount", cut)
        if pulls:
            return made("stop", f"Images were pulled {pulls:,.0f} times in the last {RECENT} days.")
        return made("care", "No image was pulled or pushed in 30 days. Deleting it deletes its images, which cannot be undone.",
                    ["Export or copy any image you may need.", "Check no pipeline or app refers to the registry."])
    if rule == "az-vm-underused":
        if f.get("power") and f.get("power") != "running":
            return made("ok", f"The machine is {f['power']} now.")
        return made("care", SETTINGS[rule])
    if rule == "az-snapshot-old":
        return made("care", "A snapshot is a backup. Deleting it cannot be undone.", ["Check no restore plan or audit needs it."])
    if rule == "az-vm-deallocated-disks":
        return made("care", "The machine is deallocated, but deleting its disks cannot be undone.", ["Take a snapshot of the disks first if the data may be needed."])
    if rule in SETTINGS:
        return made("care", SETTINGS[rule])
    # Azure Advisor's recommendations: the facts, and a person's look
    kind = _bill_kind(rule)
    if kind:
        return made("care", BILL_CARE[kind])
    return made("care", "CostLens has no Azure check for this kind of change. Look at the resource in Azure before acting.")


def _advisor_rule(rec: dict) -> str:
    """Azure Advisor's findings that ask for the same change as a CostLens check get that check."""
    title, rid = str(rec.get("title") or "").lower(), str(rec.get("resource_key") or "").lower()
    if "unattached" in title and "/microsoft.compute/disks/" in rid:
        return "az-disk-unattached"
    if ("unassociated" in title or "unattached" in title or "idle" in title) and "/microsoft.network/publicipaddresses/" in rid:
        return "az-ip-unattached"
    if ("right-size" in title or "shutdown" in title or "shut down" in title) and "/microsoft.compute/virtualmachines/" in rid:
        return "az-vm-underused"
    return ""


_MEASURED = {"microsoft.web/serverfarms", "microsoft.web/sites", "microsoft.compute/virtualmachines", "microsoft.containerregistry/registries",
             "microsoft.storage/storageaccounts", "microsoft.sql/servers/databases", "microsoft.documentdb/databaseaccounts"}


def checks(recs: list[dict], doc: dict | None, today: date | None = None) -> dict:
    """recommendation ID -> check, for safety.verdicts."""
    today = today or datetime.utcnow().date()
    return {r["id"]: check(r, doc, today) for r in recs}


# What-if: the change a person is weighing, on the resource it would touch, checked with the same records. Nothing is changed in Azure.
_WHAT_IF = {  # (Azure type, what-if action) -> the check above that asks the same question
    ("microsoft.compute/disks", "delete"): "az-disk-unattached",
    ("microsoft.network/publicipaddresses", "delete"): "az-ip-unattached",
    ("microsoft.web/serverfarms", "delete"): "az-plan-empty", ("microsoft.web/serverfarms", "stop"): "az-plan-empty",
    ("microsoft.containerregistry/registries", "delete"): "az-registry-unused",
    ("microsoft.compute/snapshots", "delete"): "az-snapshot-old",
    ("microsoft.network/loadbalancers", "delete"): "az-lb-empty", ("microsoft.network/applicationgateways", "delete"): "az-appgw-empty",
    ("microsoft.network/natgateways", "delete"): "az-nat-unused",
}
_ACTS = {"stop": "stop", "hours": "switch off for some hours", "delete": "delete", "percent": "use less of", "type": "change the size of", "region": "move", "none": "change"}


def _type(rid: str) -> str:
    parts = rid.split("/providers/", 1)[-1].split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 else ""


def what_if(items: list[dict], action: str, doc: dict | None, today: date) -> list[dict]:
    """One check per what-if item: {id, name, verdict, headline, facts, steps, unknown, chain}, like the AWS live check."""
    out = []
    by_id = {x["id"]: x for x in (doc or {}).get("resources") or []}
    for item in items:
        rid = str(item.get("resource") or "").lower()
        kind = _type(rid)
        rule = _WHAT_IF.get((kind, action), "")
        found = check({"resource_key": rid, "rule_id": rule}, doc, today)
        r = by_id.get(rid)
        if found["verdict"] not in ("gone", "unknown") and r is not None and not rule:
            f, users = r.get("facts") or {}, [x for x in by_id.values() if rid in (x.get("refs") or [])]
            if kind == "microsoft.compute/virtualmachines":
                power = str(f.get("power") or "").lower()
                if power in ("deallocated",) and action in ("stop", "hours"):
                    found = {**found, "verdict": "ok", "headline": "The machine is already deallocated. Only its disks and public address cost money now."}
                elif action == "delete":
                    found = {**found, "verdict": "care", "headline": "Deleting a machine cannot be undone, and its disks stay and keep costing until deleted too.",
                             "steps": ["Take a snapshot of the disks if their data may be needed.", "Ask the owner first."]}
                elif action == "type":
                    found = {**found, "verdict": "care", "headline": "A new size needs the machine restarted, and not every size is offered in every location.",
                             "steps": ["Pick a quiet hour.", "Check the new size has enough memory for what runs on it."]}
                else:
                    cpu = load.busiest(r, "Percentage CPU", load.since(today, RECENT))
                    busy = cpu is not None and cpu >= 40
                    found = {**found, "verdict": "stop" if busy and action in ("stop", "hours") else "care",
                             "headline": (f"The machine is {power or 'running'}, and its processor reached {cpu:.0f}% in the last {RECENT} days. Something uses it."
                                          if busy else f"The machine is {power or 'running'}. Check what runs on it at the hours you would {_ACTS.get(action, 'change')} it.")}
            elif users and action in ("delete", "stop"):
                u = users[0]
                found = {**found, "verdict": "stop", "headline": f"{NAMES.get(u['type'], u['type'].rsplit('/', 1)[-1])} {u['name']} uses it, so it cannot go on its own."}
            elif action in ("delete", "stop"):
                found = {**found, "verdict": "care", "headline": "Nothing in Azure's resource list uses it. Deleting cannot be undone, so check with its owner first."}
        out.append({"id": item["id"], "name": item.get("name") or (r or {}).get("name") or rid.rsplit("/", 1)[-1], "chain": [], **found})
    return out


def stopped_machines(doc: dict | None) -> list[dict]:
    """Machines that are off (deallocated or stopped) and what of theirs is still billed: their disks, and the public addresses of their
    network cards. {id, name, region, account, power, since, disks: [id], addresses: [id]}. The cost comes from the bill (the caller)."""
    if not doc:
        return []
    by_id = {x["id"]: x for x in doc.get("resources") or []}
    out = []
    for r in by_id.values():
        power = str((r.get("facts") or {}).get("power") or "").lower()
        if r.get("type") != "microsoft.compute/virtualmachines" or power not in ("deallocated", "stopped"):
            continue
        refs = r.get("refs") or []
        disks = [x for x in refs if x in by_id and by_id[x]["type"] == "microsoft.compute/disks"]
        cards = [x for x in refs if x in by_id and by_id[x]["type"] == "microsoft.network/networkinterfaces"]
        addresses = [a for c in cards for a in by_id[c].get("refs") or [] if a in by_id and by_id[a]["type"] == "microsoft.network/publicipaddresses"]
        off = [e for e in doc.get("activity") or [] if e.get("resource") == r["id"] and e.get("operation", "").lower().endswith(("/deallocate/action", "/poweroff/action"))]
        out.append({"id": r["id"], "name": r["name"], "region": r.get("location") or "", "account": r.get("subscription") or "", "power": power,
                    "since": max(e["time"] for e in off)[:10] if off else None, "disks": disks, "addresses": list(dict.fromkeys(addresses))})
    return out
