"""Written policies in the Google Cloud workspace: English into a condition over Google Cloud facts, and what it decides for each resource.

The condition is the same bounded data as on AWS and Azure (policy_language): a kind of resource and groups of comparisons, never code.
The kinds are Google's asset types in snake case (compute.googleapis.com/Instance is compute_instance, storage.googleapis.com/Bucket is
storage_bucket), or any_resource for all. The facts come from Google's hourly resource list (ingest/gcp_resources): what Cloud Asset
Inventory says of each resource, its labels, the VM, disk and address details, and its cost in the last 30 days of the billing export.

A saved Google Cloud policy has the key gcp1:<condition>. AWS and Azure code skip these keys, and this code reads only these, so the
workspaces never check each other's policies. Exceptions are kept by key, so they stay apart too. Nothing is changed in Google Cloud.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime, timezone

from . import policy_language
from .authored_rules import GCP as PREFIX, MAX_LISTED, OUTCOME, _exceptions, listed

ANY = "any_resource"
OWNER_LABELS = ("owner", "createdby", "created_by", "team", "contact")
ENV_LABELS = ("env", "environment", "stage", "tier")
NONPROD = re.compile(r"^(dev|devel|development|test|testing|qa|uat|stage|staging|sandbox|nonprod|non-prod|demo|lab)$", re.I)
GLUE = re.compile(r"^(iam_|serviceusage_|cloudresourcemanager_|compute_(route|instance_template|health_check|target_https?_proxy|ssl_certificate)$)")
FACTS_PER_KIND, KINDS_IN_GUIDE = 50, 30

PROMPT = """Translate this user's FinOps or governance instruction about Google Cloud resources into define_policy. Each item of any_of
is an AND group; the resource fails when any group is true. Use exactly one of value (a string literal, including numbers or booleans)
or other_field (another fact name). service is the kind of Google Cloud resource, from the list below, or any_resource for every resource
whatever its type (labels, location, cost). Use the fact names listed for that kind. A label is tag_<key> in snake_case. A resource
without a label: op missing with value true on tag_<key> (value false means the label is there). A resource without an owner, when no
particular label is named: has_owner eq false (owner is any of the owner, createdby, team or contact labels). age_days is the days since
the resource was created. cost_30d is what the resource cost in the last 30 days in the bill's currency. For text the op can also be
contains, not_contains, starts_with or ends_with; these ignore upper and lower case. Compare words exactly as Google writes them (the
samples show how). Preserve every qualifier, exception, threshold, period and unit. Never invent a threshold, value or resource. If the
instruction is ambiguous, unrelated, or cannot be represented faithfully, ask for a clarification in plain text and do not call the
tool. Never write the policy as text: call define_policy."""


def snake(name: str) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", str(name))
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:64]


def kind_of(asset_type: str) -> str:
    """compute.googleapis.com/Instance -> compute_instance; sqladmin.googleapis.com/Instance -> sqladmin_instance."""
    service, _, name = str(asset_type or "").partition("/")
    return snake(service.split(".")[0] + "_" + name) or "other"


def _days(stamp, today: date) -> int | None:
    try:
        return max(0, (today - datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).date()).days)
    except (TypeError, ValueError):
        return None


def facts(inventory: dict | None, cost: dict | None = None, today: date | None = None) -> dict | None:
    """The resource list as policies read it: {read_at, project, complete, errors, costs_read, resources: [{id, kind, type, name, location,
    project, facts, cost_nanos}]}. cost is gcp_topology.bill's answer (cost by project and name), or None when the bill cannot be read."""
    if inventory is None:
        return None
    from ..query.gcp_topology import collection
    today = today or datetime.now(timezone.utc).date()
    billed: dict = {}
    for row in (cost or {}).get("resources") or []:
        billed.setdefault((collection(row.get("resource") or ""), row.get("name") or ""), []).append(row["nanos"])
    out = []
    for r in inventory.get("resources") or []:
        if not r.get("id") or not r.get("type"):
            continue
        kind = kind_of(r["type"])
        if GLUE.match(kind):
            continue
        labels = {str(k): str(v) for k, v in (r.get("labels") or {}).items()}
        lower = {k.lower(): v for k, v in labels.items()}
        f = {"name": r.get("name") or "", "location": r.get("location") or "global", "project": (r["id"].split("/projects/", 1)[-1].split("/", 1)[0]),
             "type": r["type"], "state": r.get("state") or "", "created": r.get("created") or "", "age_days": _days(r.get("created"), today),
             "label_count": len(labels), "tags_read": True}
        for key, value in (r.get("attributes") or {}).items():
            f[snake(key)] = value
        for key, value in (r.get("facts") or {}).items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                f[snake(key)] = value
        for key, value in labels.items():
            f["tag_" + snake(key)] = value
        owner = next((lower[k] for k in OWNER_LABELS if lower.get(k)), "")
        env = next((lower[k] for k in ENV_LABELS if lower.get(k)), "")
        f.update(owner=owner, has_owner=bool(owner), environment=("non-production" if NONPROD.match(env) else "production") if env else "")
        if kind == "compute_instance":
            f["stopped_days"] = _days((r.get("facts") or {}).get("stopped_at"), today) if str(f.get("state") or "").upper() in ("TERMINATED", "STOPPED") else None
        if kind == "compute_disk":
            f["attached"] = (r.get("facts") or {}).get("users", 1) not in (0, None) if r.get("facts") is not None else None
            f["unattached_days"] = None if f["attached"] is not False else _days((r.get("facts") or {}).get("detached_at") or r.get("created"), today)
        nanos = billed.get((collection(r["id"]), (r.get("name") or "").lower()))
        cost_nanos = nanos[0] if nanos and len(nanos) == 1 else (0 if cost is not None and not nanos else None)
        if cost_nanos is not None:
            f["cost_30d"] = round(cost_nanos / 1e9, 2)
        out.append({"id": r["id"], "kind": kind, "type": r["type"], "name": r.get("name") or r["id"].rsplit("/", 1)[-1], "location": r.get("location") or "global",
                    "project": f["project"], "facts": f, "cost_nanos": cost_nanos})
    return {"read_at": inventory.get("read_at"), "project": inventory.get("project"), "errors": inventory.get("errors") or [],
            "complete": not any("could not be read" in e for e in inventory.get("errors") or []), "costs_read": cost is not None, "resources": out}


def load(backend=None) -> tuple[dict | None, str | None]:
    """The facts, from the hourly resource list and, when it can be read, the bill."""
    from ..query import gcp_topology
    inventory, why = gcp_topology.load()
    if inventory is None:
        return None, why
    cost = None
    if backend is not None:
        try:
            cost = gcp_topology.bill(backend, date.fromisoformat(backend.scope.reference_date))
        except Exception:  # noqa: BLE001 - policies on facts still work before the bill has rows
            cost = None
    return facts(inventory, cost), None


def kinds(doc: dict | None) -> dict:
    out: dict = {}
    for r in (doc or {}).get("resources") or []:
        k = out.setdefault(r["kind"], {"count": 0, "types": set(), "seen": Counter(), "sample": {}})
        k["count"] += 1
        k["types"].add(r["type"])
        for name, value in r["facts"].items():
            k["seen"][name] += 1
            k["sample"].setdefault(name, value)
    for k in out.values():
        names = sorted(k["seen"], key=lambda n: (-k["seen"][n], n))[:FACTS_PER_KIND]
        k["facts"] = [(n, k["seen"][n], k["sample"][n]) for n in names]
        k["types"] = sorted(k["types"])
        del k["seen"], k["sample"]
    return out


def words(kind: str) -> str:
    return {"compute_instance": "VMs", "compute_disk": "persistent disks", "compute_snapshot": "disk snapshots", "compute_address": "static IP addresses",
            "storage_bucket": "Cloud Storage buckets", "sqladmin_instance": "Cloud SQL instances", "compute_image": "disk images"}.get(kind, kind.replace("_", " ") + "s")


def guide(doc: dict | None) -> str:
    lines = ["\nThe kinds of Google Cloud resource in this workspace, with how many there are, and their facts with a sample value:"]
    for kind, k in sorted(kinds(doc).items(), key=lambda kv: -kv[1]["count"])[:KINDS_IN_GUIDE]:
        lines.append(f"- {kind} ({words(kind)}; {k['count']}; asset type {', '.join(k['types'])}): " + ", ".join(f"{n}={str(v)[:40]}" for n, _, v in k["facts"]))
    lines.append("Every kind has name, location, project, type, state, age_days, labels (tag_<key>), owner, has_owner, environment and cost_30d. "
                 "compute_instance has state (RUNNING, TERMINATED) and stopped_days; compute_disk has attached (true or false) and unattached_days.")
    return "\n".join(lines)


def translate(text: str, client, doc: dict | None) -> dict:
    if not client:
        raise ValueError("Written policies need the configured policy language model.")
    turn = client.create(PROMPT + guide(doc), [{"role": "user", "content": text}], [policy_language.SPEC])
    calls = [b for b in turn.content if b.get("type") == "tool_use"]
    if len(calls) == 1 and calls[0].get("name") == policy_language.SPEC["name"]:
        return validate(calls[0]["input"])
    said = " ".join(b["text"] for b in turn.content if b.get("type") == "text")
    written = policy_language._written_out(said)
    if written is not None:
        return validate(written)
    raise ValueError(said[:350] or "Describe the kind of Google Cloud resource and the condition that makes it non-compliant.")


def validate(spec: dict) -> dict:
    spec = policy_language.validate(spec)
    if spec["service"] != ANY and not re.fullmatch(r"[a-z][a-z0-9]*_[a-z0-9_]+", spec["service"]):
        raise ValueError("Name the kind of Google Cloud resource, such as compute_instance or storage_bucket, or any_resource.")
    return spec


def key_for(spec: dict) -> str:
    return PREFIX + policy_language.key_for(validate(spec))[3:]


def spec_of(key: str) -> dict:
    return validate(json.loads(key[len(PREFIX):]))


def saved(conn) -> list:
    return [r for r in conn.execute("SELECT * FROM gov_authored_rules WHERE rule_key LIKE 'gcp1:%' ORDER BY created_at, rule_key")]


def _row(r: dict) -> dict:
    return {**r["facts"], "resource_id": r["id"], "account": r["project"], "region": r["location"] or "global", "service": r["kind"]}


def _text(r: dict) -> str:
    return f"{r['name']} ({r['project']}, {r['location'] or 'global'})"


def results(conn, doc: dict | None, detail: bool = False, today=None, why: str | None = None) -> list[dict]:
    """Each saved Google Cloud policy with what it decided, in the shape the Govern page reads (authored_rules.results)."""
    today = today or datetime.now(timezone.utc).date()
    active, over = _exceptions(conn, today)
    resources = (doc or {}).get("resources") or []
    out = []
    for saved_row in saved(conn):
        key = saved_row["rule_key"]
        try:
            spec = spec_of(key)
        except (ValueError, json.JSONDecodeError):
            continue
        kind = spec["service"]
        rows = [(r, _row(r)) for r in resources if kind == ANY or r["kind"] == kind]
        items = [dict(id=r["id"], account=row["account"], region=row["region"], text=_text(r), kind=kind if kind != ANY else r["kind"],
                      outcome=OUTCOME[policy_language.matches(row, spec)]) for r, row in rows]
        fields = sorted({a[k] for group in spec["any_of"] for a in group for k in ("field", "other_field") if k in a})
        known = {k for _, row in rows for k in row}
        missing = [f for f in fields if rows and f not in known]
        unknown = sum(i["outcome"] == "unknown" for i in items)
        notes = []
        if doc is None:
            notes.append(why or "Google Cloud's resources have not been read yet.")
        elif not rows:
            notes.append(f"There are no {words(kind)} in the projects yet. The policy checks them from the first hourly read after one is created.")
        if missing and unknown:
            notes.append(f"No resource has the fact {', '.join(missing)}, so this policy cannot be decided for it.")
        if "cost_30d" in fields and doc is not None and not doc.get("costs_read"):
            notes.append("The bill has no Google Cloud rows yet, so cost is not known.")
        excepted, failed = [], []
        for item in items:
            place = (key, str(item["account"]), str(item["region"]), str(item["id"]))
            if item["outcome"] != "non_compliant":
                continue
            if place in active:
                item["outcome"] = "excepted"
                excepted.append(dict(id=item["id"], account=item["account"], region=item["region"], text=item["text"], kind=item["kind"], service=words(item["kind"]), **active[place]))
            else:
                failed.append(dict(id=item["id"], account=item["account"], region=item["region"], text=item["text"], kind=item["kind"], service=words(item["kind"]), **({"ended": over[place]} if place in over else {})))
        compliant = [i["text"] for i in items if i["outcome"] == "compliant"]
        rule = dict(saved_row, failed=[i["text"] for i in failed], failed_items=failed, excepted=excepted, checked=len(items), unknown=unknown,
                    passed=len(compliant), compliant=compliant[:MAX_LISTED], compliant_items=listed(items, kind, words),
                    kind=kind, service="resources of every kind" if kind == ANY else words(kind), policy=spec, required_fields=fields, as_of=(doc or {}).get("read_at"),
                    source="Google Cloud Asset Inventory and Compute Engine, read every hour", limitation=" ".join(notes) or None,
                    truncated=bool(doc) and doc.get("complete") is not True, total_observed=None,
                    status="awaiting_evidence" if doc is None or (rows and unknown == len(rows)) else "evaluated")
        if detail:
            rule["resources"] = [dict(kind=kind if kind != ANY else r["kind"], id=i["id"], account=str(i["account"]), region=str(i["region"]), outcome=i["outcome"])
                                 for (r, _), i in zip(rows, items)]
        out.append(rule)
    return out


# kind -> facts worth a policy, in the direction that can be right (policy_suggestions.FACTS). From Google's own guidance: a static
# address that is only reserved, and a disk no VM uses, are paid for and unused; the rest are habits of this workspace's resources.
SUGGEST = {
    "compute_disk": [dict(field="attached", good=True, does="are attached to a VM", rule="that are not attached to a VM")],
    "compute_address": [dict(field="status", good="IN_USE", does="are in use", rule="that are reserved and not in use")],
    "compute_instance": [dict(field="machine_type", does="use the machine type {value}", rule="that do not use the machine type {value}"),
                         dict(field="has_owner", good=True, does="have an owner label", rule="without an owner label")],
    "storage_bucket": [dict(field="storage_class", does="use the storage class {value}", rule="that do not use the storage class {value}", fine=("STANDARD",)),
                       dict(field="has_owner", good=True, does="have an owner label", rule="without an owner label")],
    "sqladmin_instance": [dict(field="database_version", does="run {value}", rule="that do not run {value}"),
                          dict(field="tier", does="use the tier {value}", rule="that do not use the tier {value}")],
}


def specs(conn) -> list[dict]:
    out = []
    for r in saved(conn):
        try:
            out.append(spec_of(r["rule_key"]))
        except (ValueError, json.JSONDecodeError):
            continue
    return out


def suggestions(conn, doc: dict | None) -> dict:
    """Policies the Google Cloud resources' own habits suggest, without the ones saved or turned down (the AWS rules: policy_suggestions)."""
    from . import policy_suggestions as found
    if doc is None:
        return {"state": "unavailable", "reason": "Google Cloud resources have not been read for policies yet.", "suggestions": []}
    inventory: dict = {}
    for r in doc.get("resources") or []:
        inventory.setdefault(r["kind"], {"records": []})["records"].append({**_row(r), "text": _text(r)})
    taken = [r["rule_key"] for r in conn.execute("SELECT rule_key FROM gov_authored_rules")] + [r["rule_key"] for r in conn.execute("SELECT rule_key FROM gov_suggestions_dismissed")]
    covered = [(s["service"], a["field"]) for s in specs(conn) for group in s["any_of"] for a in group if "field" in a]
    plural = lambda kind: words(kind)  # noqa: E731
    what = {kind: (plural(kind)[:-1] if plural(kind).endswith("s") and not plural(kind).endswith("ss") else plural(kind), plural(kind)) for kind in inventory if kind != ANY}
    offers = found.find(inventory, taken, covered, facts=SUGGEST, what=what, tagged=set(what), key_for=key_for)
    for offer in offers:  # Google calls them labels
        for field in ("instruction", "evidence"):
            offer[field] = offer[field].replace("without the tag ", "without the label ").replace("have the tag ", "have the label ")
    counts = [f"{len(info['records'])} {what[kind][len(info['records']) != 1]}" for kind, info in sorted(inventory.items()) if info["records"] and kind in what]
    return {"state": "ok", "suggestions": offers, "read": counts, "notes": (doc.get("errors") or [])[:5],
            "rule": f"A habit needs at least {found.MIN_RESOURCES} resources of a kind, and {round(found.SHARE * 10)} in 10 of them doing the same."}


QUESTIONS = ["Which resources have no owner?", "Which resources break a policy?", "What do non-compliant resources cost?"]


def ask(question: str, conn, doc: dict | None, money) -> dict:
    """A plain answer to the common governance questions, from the same evidence as the page. No model; nothing is applied."""
    text = " ".join(str(question or "").lower().split())[:500]
    out = {"kind": "govern", "state": "ok", "message": "", "items": [], "suggestions": QUESTIONS}
    if doc is None:
        return {**out, "state": "unavailable", "message": "Google Cloud's resources have not been read yet. The jobs function reads them every hour."}
    resources = doc.get("resources") or []
    priced = lambda rows: sum(r["cost_nanos"] or 0 for r in rows)  # noqa: E731
    if "owner" in text:
        none = [r for r in resources if not r["facts"].get("has_owner")]
        cost = f", costing {money(priced(none))} in the last 30 days" if doc.get("costs_read") else ""
        return {**out, "message": f"{len(none)} of {len(resources)} Google Cloud resources have no owner label{cost}. An owner label is owner, createdby, team or contact.",
                "items": [_text(r) for r in none[:12]]}
    found = results(conn, doc)
    broken = {i["id"] for r in found for i in r["failed_items"]}
    if any(w in text for w in ("cost", "spend", "worth", "money")):
        rows = [r for r in resources if r["id"] in broken]
        return {**out, "message": f"The resources that break a written policy cost {money(priced(rows))} in the last 30 days, each counted once." if rows
                else "No resource breaks a written policy, so nothing is spent on non-compliant resources.", "items": [_text(r) for r in rows[:12]]}
    if any(w in text for w in ("break", "violat", "complian", "fail", "policy", "policies")):
        if not found:
            return {**out, "message": "No policy is written for Google Cloud yet. Write one above."}
        return {**out, "message": f"{len(broken)} resource{'s' if len(broken) != 1 else ''} break at least one of the {len(found)} written polic{'ies' if len(found) != 1 else 'y'}.",
                "items": [f"{r['instruction']}: {len(r['failed_items'])} non-compliant, {r['passed']} compliant, {r['unknown']} not known" for r in found][:12]}
    return {**out, "state": "other", "message": "That is not a governance question I can answer here. Ask about owners, policies or what non-compliant resources cost."}
