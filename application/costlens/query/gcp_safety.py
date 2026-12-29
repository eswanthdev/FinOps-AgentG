"""Is it safe to change a Google Cloud resource? The same answers as on AWS and Azure (query/safety.py), from Google's own records.

The check reads the hourly Google resource list (ingest/gcp_resources): whether the resource is still there, its state (a VM that is
TERMINATED is stopped), what uses it (a disk's VMs, an address's users) and since when it is free. It returns ok (go ahead), stop
(keep: something uses it now), gone, or care (check first). Nothing is changed in Google Cloud.

The billing export names a VM by its number and the resource list by its name, so a billed resource is found by the kind in its path
and its name; a tie is never guessed.
"""
from __future__ import annotations

from datetime import date, datetime

from .gcp_topology import collection

STOPPED = ("TERMINATED", "STOPPED", "SUSPENDED")
KINDS = {"instances": "VM", "disks": "disk", "addresses": "address", "snapshots": "snapshot", "images": "image"}


def _days_since(stamp: str | None, today: date) -> int | None:
    try:
        return (today - datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).date()).days
    except (TypeError, ValueError):
        return None


def find(doc: dict | None, resource: str, name: str = "") -> dict | None:
    """The resource of a billed ID or an asset ID: by ID first, then by kind and name when exactly one matches."""
    items = (doc or {}).get("resources") or []
    rid = (resource or "").lower()
    exact = next((r for r in items if (r.get("id") or "").lower() == rid), None)
    if exact or not rid:
        return exact
    kind, wanted = collection(rid), (name or "").lower()
    if not wanted:
        return None
    hits = [r for r in items if collection(r.get("id") or "") == kind and (r.get("name") or "").lower() == wanted]
    return hits[0] if len(hits) == 1 else None


def users_of(doc: dict, resource: dict) -> list[dict]:
    """What uses a resource: a VM uses its disks; an address and a disk name their users."""
    rid = resource["id"]
    by_id = {r["id"]: r for r in doc.get("resources") or [] if r.get("id")}
    named = [by_id[x] for x in resource.get("refs") or [] if x in by_id and collection(x) == "instances"] if collection(rid) in ("disks", "addresses") else []
    using = [r for r in by_id.values() if rid in (r.get("refs") or []) and collection(r["id"]) == "instances"]
    return list({r["id"]: r for r in named + using}.values())


def check(resource: str, name: str, action: str, doc: dict | None, today: date) -> dict:
    """{verdict, headline, facts, steps, unknown} for one change to one resource."""
    if doc is None:
        return {"verdict": "unknown", "headline": "The Google Cloud resource list has not been read yet, so nothing was checked.", "facts": [], "steps": [], "unknown": []}
    r = find(doc, resource, name)
    read = (doc.get("read_at") or "")[:16].replace("T", " ")
    if r is None:
        if not resource:
            return {"verdict": "unknown", "headline": "This is a kind of use, not one resource, so there is nothing to check in Google Cloud.", "facts": [], "steps": [], "unknown": []}
        return {"verdict": "gone", "headline": f"Google Cloud no longer lists it (read {read} UTC), or its name is used twice.", "facts": [], "steps": [], "unknown": []}
    f, kind = r.get("facts") or {}, collection(r["id"])
    users = users_of(doc, r)
    facts = []
    state = f.get("state") or f.get("status") or r.get("state")
    if state:
        facts.append(f"{r.get('name')} is {str(state).lower()} now.")
    for u in users[:4]:
        facts.append(f"VM {u.get('name')} uses it" + (f" and is {str((u.get('facts') or {}).get('state') or u.get('state') or '').lower()}" if (u.get("facts") or {}).get("state") or u.get("state") else "") + ".")
    for key in ("owner", "team"):
        if (r.get("labels") or {}).get(key):
            facts.append(f"Its {key} label names {r['labels'][key]}.")
            break
    made = lambda verdict, headline, steps=(): {"verdict": verdict, "headline": headline, "facts": facts[:8], "steps": list(steps)[:6],  # noqa: E731
                                                  "unknown": [] if f else ["Its details were not read, only that it exists."]}
    if kind == "instances":
        stopped = str(f.get("state") or r.get("state") or "").upper() in STOPPED
        if stopped and action in ("stop", "hours"):
            days = _days_since(f.get("stopped_at"), today)
            return made("ok", "The VM is already stopped" + (f", for {days} days" if days is not None else "") + ". Only its disks and static addresses cost money now.")
        if action == "delete":
            return made("care", "Deleting a VM cannot be undone. Its disks are deleted with it only if they are set to auto-delete.",
                        ["Take a snapshot of the disks if their data may be needed.", "Ask the owner first."])
        if action == "type":
            return made("care", "A new machine type needs the VM stopped and started, and not every type is offered in every zone.",
                        ["Pick a quiet hour.", "Check the new type has enough memory for what runs on it."])
        return made("care", f"The VM is {str(state or 'running').lower()}. Check what runs on it at the hours you would change it.")
    if users and action in ("delete", "stop"):
        u = users[0]
        live = str((u.get("facts") or {}).get("state") or u.get("state") or "").upper() not in STOPPED
        return made("stop" if live else "care", f"VM {u.get('name')} uses it" + (", and is running." if live else ", but is stopped. Delete or keep them together."))
    if kind == "disks" and action in ("delete", "stop"):
        days = _days_since(f.get("detached_at") or f.get("created"), today)
        return made("care", "No VM uses this disk" + (f" (free for {days} days)" if days is not None else "") + ". Deleting it cannot be undone: take a snapshot first if the data may be needed.",
                    ["Take a snapshot.", "Ask the owner, then delete the disk."])
    if kind == "addresses" and action in ("delete", "stop"):
        return made("ok" if str(f.get("status") or "").upper() == "RESERVED" else "care",
                    "The address is reserved and nothing uses it. Releasing it gives the address back to Google for good."
                    if str(f.get("status") or "").upper() == "RESERVED" else "Check that nothing points at this address, such as a DNS record.")
    if kind == "snapshots" and action in ("delete", "stop"):
        days = _days_since(f.get("created"), today)
        return made("care", "Deleting a snapshot cannot be undone" + (f"; it was taken {days} days ago" if days is not None else "") + ". Check no restore plan needs it.")
    if action in ("delete", "stop"):
        return made("care", "Nothing in Google's resource list uses it. Deleting cannot be undone, so check with its owner first.")
    return made("care", "Check with its owner before changing it.")


def what_if(items: list[dict], action: str, doc: dict | None, today: date | None = None) -> list[dict]:
    """One check per what-if item: {id, name, verdict, headline, facts, steps, unknown, chain}, like the AWS live check."""
    today = today or date.today()
    return [{"id": i["id"], "name": i.get("name") or "", "chain": [], **check(str(i.get("resource") or ""), str(i.get("name") or ""), action, doc, today)} for i in items]


def stopped_machines(doc: dict | None, cost: dict | None) -> list[dict]:
    """VMs that are stopped, and what of theirs is still billed in the last 30 days: their disks and static addresses."""
    if not doc:
        return []
    by_id = {r["id"]: r for r in doc.get("resources") or [] if r.get("id")}
    billed = {}
    for row in (cost or {}).get("resources") or []:
        billed.setdefault((collection(row.get("resource") or ""), row.get("name") or ""), []).append(row)
    out = []
    for r in by_id.values():
        f = r.get("facts") or {}
        if collection(r["id"]) != "instances" or str(f.get("state") or r.get("state") or "").upper() not in STOPPED:
            continue
        parts = []
        disks = [by_id[x] for x in r.get("refs") or [] if x in by_id]
        addresses = [a for a in by_id.values() if collection(a["id"]) == "addresses" and r["id"] in (a.get("refs") or [])]
        for kind, part in [("Disk", d) for d in disks] + [("Static IP address", a) for a in addresses]:
            rows = billed.get((collection(part["id"]), (part.get("name") or "").lower()), [])
            nanos = sum(x["nanos"] for x in rows) if len(rows) == 1 else 0
            parts.append({"id": part["id"], "kind": kind, "item": part.get("name") or part["id"].rsplit("/", 1)[-1], "nanos": nanos})
        out.append({"id": r["id"], "name": r.get("name") or "", "type": f.get("machine_type") or "", "region": r.get("location") or "",
                    "account": (r["id"].split("/projects/", 1)[-1].split("/", 1)[0]), "since": (f.get("stopped_at") or "")[:10] or None,
                    "disks": len(disks), "addresses": len(addresses), "nanos": sum(p["nanos"] for p in parts), "parts": parts})
    out.sort(key=lambda s: (-s["nanos"], s["name"]))
    return out


# Optimize: the change each finding asks for, so the same check answers "safe to do?"
_ACTION = {"gcp-disk-unattached": "delete", "gcp-ip-unused": "delete", "gcp-snapshot-old": "delete", "gcp-vm-stopped-disks": "delete",
           "gcp-vm-nonprod-hours": "stop"}
_RECOMMENDER_ACTION = (("MachineTypeRecommender", "type"), ("OverprovisionedRecommender", "type"), ("instance.IdleResourceRecommender", "stop"),
                       ("cloudsql.instance.IdleRecommender", "stop"), ("IdleResourceRecommender", "delete"))


# A finding of a general bill check (gcp_optimize.SKU_TYPES) rests on the bill alone, so a person always looks first.
BILL_CARE = {
    "always_on": "The bill shows it running through weekends. Stopping it then is undone by starting it. Check nobody uses it at weekends.",
    "non_prod_always_on": "The bill shows it running through weekends. Stopping it then is undone by starting it. Check nobody uses it at weekends.",
    "non_prod_present": "A lower tier or setting has less capacity and fewer features. Check that this environment does not depend on them.",
    "present": "The bill shows the charge, not why it is there. Ask the owner whether it is still needed.",
}


def checks(recs: list[dict], doc: dict | None, today: date | None = None) -> dict:
    """recommendation ID -> check, for safety.verdicts. A finding about a whole project or a commitment has no resource to check."""
    today = today or date.today()
    out = {}
    for r in recs:
        if r.get("bill_check") in BILL_CARE:
            out[r["id"]] = {"verdict": "care", "headline": BILL_CARE[r["bill_check"]], "facts": [], "steps": [], "unknown": []}
            continue
        action = _ACTION.get(r.get("rule_id") or "") or next((a for key, a in _RECOMMENDER_ACTION if key in str(r.get("type_id") or "")), "delete")
        if r.get("rule_id") == "gcp-vm-stopped-disks" and doc is not None:  # the question is the VM's disks and addresses, which only it uses
            found = check(str(r.get("resource_arn") or ""), str(r.get("resource_id") or ""), "stop", doc, today)
            if found["verdict"] == "ok":
                found = {**found, "verdict": "care", "headline": "The VM is stopped. Deleting it and its disks cannot be undone: keep a snapshot if the data may be needed.",
                         "steps": ["Take a snapshot of each disk.", "Ask the owner, then delete the VM and its disks."]}
        else:
            found = check(str(r.get("resource_arn") or ""), str(r.get("resource_id") or ""), action, doc, today)
        out[r["id"]] = found
    return out
