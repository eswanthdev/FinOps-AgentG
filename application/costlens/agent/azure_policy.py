"""Written policies in the Azure workspace: English into a condition over Azure facts, and what it decides for every resource.

The condition is the same bounded data as on AWS (policy_language): a kind of resource and groups of comparisons, never code. Here the
kinds are Azure's (virtual_machine, storage_account, any other type as <provider>_<type>, or any_resource for all), and the facts are
those of the hourly facts file (ingest/azure_facts): every property Azure gives, and the facts worked out from it. The model that
turns English into a condition is told the kinds and the facts the workspace really has, so a policy works for any type of resource
that exists, including types created after CostLens was written.

A saved Azure policy has the key az1:<condition>. AWS code skips these keys, and Azure code reads only these, so the two workspaces
never check each other's policies. Exceptions and the ledger are kept by key, so they stay apart too.
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from datetime import datetime, timezone

from . import policy_language
from .authored_rules import AZURE as PREFIX, MAX_LISTED, OUTCOME, _exceptions, listed
from ..ingest.azure_facts import ANY, KEY, KINDS, USAGE, WORDS

FACTS_PER_KIND, KINDS_IN_GUIDE = 70, 40
_DOC: dict = {}
_DOC_SECONDS = 300

PROMPT = """Translate this user's FinOps or governance instruction about Azure resources into define_policy. Each item of any_of is an
AND group; the resource fails when any group is true. Use exactly one of value (a string literal, including numbers or booleans) or
other_field (another fact name). service is the kind of Azure resource, from the list below, or any_resource for every resource
whatever its type (tags, location, cost). Use the fact names listed for that kind. A property not listed can be used by its Azure path
in snake_case (properties.storageProfile.osDisk.osType is storage_profile_os_disk_os_type); sku.name is sku_name. A tag is tag_<key>
in snake_case. A resource without a tag: op missing with value true on tag_<key> (value false means the tag is there). A resource
without an owner, when no particular tag is named: has_owner eq false (owner is any of the owner, createdby, team or contact tags). A date fact
also has <name>_age_days; use days for durations. cost_30d is what the resource cost in the last 30 days in the bill's currency.
Usage over a period: <metric>_<average|maximum|minimum|total>_<N>d for N from 1 to 90 days, where metric is one of the metrics listed
for the kind (percentage_cpu_average_14d, requests_total_30d). For text the op can also be contains, not_contains, starts_with or
ends_with; these ignore upper and lower case. Compare words exactly as Azure writes them (the samples show how). Preserve every
qualifier, exception, threshold, period and unit. Never invent a threshold, value or resource. If the instruction is ambiguous,
unrelated, or cannot be represented faithfully, ask for a clarification in plain text and do not call the tool. Never write the
policy as text: call define_policy."""


def service_words(kind: str) -> str:
    """The kind of resource as the Govern page names it."""
    return WORDS.get(kind, kind.replace("_", " "))


def load(s3=None) -> tuple[dict | None, str | None]:
    """(the facts file, None) or (None, why it is missing). Read again after five minutes."""
    from ..query.azure_optimize import bucket
    hit = _DOC.get("value")
    if hit is not None and time.monotonic() - hit[0] < _DOC_SECONDS:
        return hit[1]
    name = bucket()
    if name is None:
        return None, "Azure facts are not configured here (no lake bucket)."
    try:
        if s3 is None:
            import boto3
            s3 = boto3.client("s3")
        found = (json.loads(s3.get_object(Bucket=name, Key=KEY, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])["Body"].read()), None)
    except Exception as exc:  # noqa: BLE001
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
        found = (None, "Azure resources have not been read for policies yet. The jobs function reads them every hour." if code in ("NoSuchKey", "404")
                 else f"The Azure facts could not be read from the lake ({code}).")
    _DOC["value"] = (time.monotonic(), found)
    return found


def forget() -> None:
    _DOC.pop("value", None)


def kinds(doc: dict | None) -> dict:
    """kind -> {"count", "types", "facts": [(name, resources that have it, a sample value)], "metrics": [names]}."""
    out: dict = {}
    for r in (doc or {}).get("resources") or []:
        k = out.setdefault(r["kind"], {"count": 0, "types": set(), "seen": Counter(), "sample": {}})
        k["count"] += 1
        k["types"].add(r["type"])
        for name, value in r["facts"].items():
            k["seen"][name] += 1
            k["sample"].setdefault(name, value)
    for kind, k in out.items():
        names = sorted(k["seen"], key=lambda n: (-k["seen"][n], n))[:FACTS_PER_KIND]
        k["facts"] = [(n, k["seen"][n], k["sample"][n]) for n in names]
        k["metrics"] = [m["fact"] for m in ((doc or {}).get("metrics") or {}).get(kind, [])][:60]
        k["types"] = sorted(k["types"])
        del k["seen"], k["sample"]
    return out


def guide(doc: dict | None) -> str:
    present = kinds(doc)
    lines = ["\nThe kinds of Azure resource in this workspace, with how many there are, and their facts with a sample value:"]
    for kind, k in sorted(present.items(), key=lambda kv: -kv[1]["count"])[:KINDS_IN_GUIDE]:
        facts = ", ".join(f"{n}={str(v)[:40]}" for n, _, v in k["facts"])
        lines.append(f"- {kind} ({WORDS.get(kind, kind.replace('_', ' '))}; {k['count']}; Azure type {', '.join(k['types'])}): {facts}")
        if k["metrics"]:
            lines.append(f"  usage metrics of {kind}: {', '.join(k['metrics'])}")
    others = sorted(set(KINDS.values()) | {"function_app"} - set(present))
    lines.append("Other kinds that can be named even before such a resource exists: " + ", ".join(others) + ". Every kind has the facts name, "
                 "location, resource_group, subscription_id, type, kind, sku_name, tags (tag_<key>), age_days, owner, environment and cost_30d.")
    lines.append("Worked-out facts: virtual_machine power_state (running, deallocated, stopped), deallocated_days, stopped_days, vm_size, os_type; "
                 "disk attached (true or false), unattached_days, disk_state; public_ip associated; app_service_plan apps, apps_running, apps_stopped; "
                 "storage_account has_lifecycle_policy; environment (production or non-production) and owner come from the tags.")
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
    raise ValueError(said[:350] or "Describe the kind of Azure resource and the condition that makes it non-compliant.")


def validate(spec: dict) -> dict:
    spec = policy_language.validate(spec)
    if spec["service"] not in set(KINDS.values()) | {"function_app", ANY} and not spec["service"].count("_"):
        raise ValueError("Name the kind of Azure resource, such as storage_account or virtual_machine, or any_resource.")
    return spec


def key_for(spec: dict) -> str:
    return PREFIX + policy_language.key_for(validate(spec))[3:]


def spec_of(key: str) -> dict:
    return validate(json.loads(key[len(PREFIX):]))


def saved(conn) -> list:
    return [r for r in conn.execute("SELECT * FROM gov_authored_rules WHERE rule_key LIKE 'az1:%' ORDER BY created_at, rule_key")]


def specs(conn) -> list[dict]:
    out = []
    for r in saved(conn):
        try:
            out.append(spec_of(r["rule_key"]))
        except (ValueError, json.JSONDecodeError):
            continue
    return out


def _row(r: dict) -> dict:
    """One resource as a policy compares it: its facts, and where it is."""
    return {**r["facts"], "resource_id": r["id"], "account": r["subscription"], "region": r["location"] or "global", "service": r["kind"],
            "tags_read": r["facts"].get("tags_read") is True}


def _text(r: dict) -> str:
    return f"{r['name']} ({r['facts'].get('resource_group') or '—'}, {r['location'] or 'global'})"


def results(conn, doc: dict | None, detail: bool = False, today=None, why: str | None = None) -> list[dict]:
    """Each saved Azure policy with what it decided, in the shape the Govern page reads (authored_rules.results)."""
    today = today or datetime.now(timezone.utc).date()
    active, over = _exceptions(conn, today)
    resources = (doc or {}).get("resources") or []
    read_at = (doc or {}).get("read_at")
    out = []
    for saved_row in saved(conn):
        key = saved_row["rule_key"]
        try:
            spec = spec_of(key)
        except (ValueError, json.JSONDecodeError):
            continue
        kind = spec["service"]
        mine = [r for r in resources if kind == ANY or r["kind"] == kind]
        rows = [(r, _row(r)) for r in mine]
        items = [dict(id=r["id"], account=row["account"], region=row["region"], text=_text(r), kind=kind if kind != ANY else r["kind"],
                      outcome=OUTCOME[policy_language.matches(row, spec)]) for r, row in rows]
        fields = sorted({a[k] for group in spec["any_of"] for a in group for k in ("field", "other_field") if k in a})
        known = {k for _, row in rows for k in row}
        usage = [f for f in fields if USAGE.fullmatch(f)]
        missing = [f for f in fields if rows and f not in known and f not in usage]
        unknown = sum(i["outcome"] == "unknown" for i in items)
        notes = []
        if doc is None:
            notes.append(why or "Azure resources have not been read for policies yet.")
        elif not mine:
            notes.append(f"There are no {WORDS.get(kind, kind.replace('_', ' '))} in the subscriptions yet. The policy checks them from the first hourly read after one is created.")
        if missing and unknown:
            notes.append(f"No resource has the fact {', '.join(missing)}, so this policy cannot be decided for it.")
        if usage and unknown:
            notes.append(f"{unknown} not known: usage over a period is read at the next hourly read after the policy is saved, and only for a resource at least as old as the period.")
        excepted, failed = [], []
        for item in items:
            place = (key, str(item["account"]), str(item["region"]), str(item["id"]))
            if item["outcome"] != "non_compliant":
                continue
            if place in active:
                item["outcome"] = "excepted"
                excepted.append(dict(id=item["id"], account=item["account"], region=item["region"], text=item["text"], kind=item["kind"], service=service_words(item["kind"]), **active[place]))
            else:
                failed.append(dict(id=item["id"], account=item["account"], region=item["region"], text=item["text"], kind=item["kind"], service=service_words(item["kind"]), **({"ended": over[place]} if place in over else {})))
        compliant = [i["text"] for i in items if i["outcome"] == "compliant"]
        rule = dict(saved_row, failed=[i["text"] for i in failed], failed_items=failed, excepted=excepted, checked=len(items), unknown=unknown,
                    passed=len(compliant), compliant=compliant[:MAX_LISTED], compliant_items=listed(items, kind, service_words),
                    kind=kind, service="resources of every kind" if kind == ANY else service_words(kind), policy=spec, required_fields=fields, as_of=read_at,
                    source="Azure Resource Graph and Azure Monitor, read every hour", limitation=" ".join(notes) or None,
                    truncated=bool(doc) and doc.get("complete") is not True, total_observed=None,
                    status="awaiting_evidence" if doc is None or (rows and unknown == len(rows)) else "evaluated")
        if detail:
            rule["resources"] = [dict(kind=kind if kind != ANY else r["kind"], id=i["id"], account=str(i["account"]), region=str(i["region"]), outcome=i["outcome"])
                                 for (r, _), i in zip(rows, items)]
        out.append(rule)
    return out


# ------------------------------------------------------------------ suggestions: the habits of the Azure resources (policy_suggestions)
SUGGEST = {  # kind -> facts worth a policy, in the direction that can be right (policy_suggestions.FACTS)
    "storage_account": [dict(field="minimum_tls_version", good="TLS1_2", does="require TLS 1.2", rule="that allow a TLS version older than 1.2"),
                        dict(field="supports_https_traffic_only", good=True, does="accept HTTPS only", rule="that accept plain HTTP"),
                        dict(field="allow_blob_public_access", good=False, does="do not allow public blob access", rule="that allow public blob access"),
                        dict(field="has_lifecycle_policy", good=True, does="have a lifecycle management policy", rule="without a lifecycle management policy"),
                        dict(field="sku_name", does="use the redundancy {value}", rule="that do not use the redundancy {value}", fine=("Standard_LRS",))],
    "disk": [dict(field="attached", good=True, does="are attached to a machine", rule="that are not attached to a machine"),
             dict(field="sku_name", does="are of the type {value}", rule="that are not of the type {value}", fine=("StandardSSD_LRS", "Standard_LRS"))],
    "public_ip": [dict(field="associated", good=True, does="are attached to something", rule="that are not attached to anything"),
                  dict(field="sku_name", does="use the SKU {value}", rule="that do not use the SKU {value}")],
    "key_vault": [dict(field="enable_soft_delete", good=True, does="keep deleted secrets for recovery (soft delete)", rule="without soft delete"),
                  dict(field="enable_purge_protection", good=True, does="are protected from purge", rule="without purge protection"),
                  dict(field="enable_rbac_authorization", does="use the access model rbac={value}", rule="whose access model is not rbac={value}")],
    "web_app": [dict(field="https_only", good=True, does="accept HTTPS only", rule="that accept plain HTTP"),
                dict(field="client_cert_enabled", does="have client certificates set to {value}", rule="whose client certificates are not set to {value}")],
    "function_app": [dict(field="https_only", good=True, does="accept HTTPS only", rule="that accept plain HTTP")],
    "container_registry": [dict(field="admin_user_enabled", good=False, does="have the admin user switched off", rule="with the admin user switched on"),
                           dict(field="sku_name", does="use the SKU {value}", rule="that do not use the SKU {value}", fine=("Basic",))],
    "virtual_machine": [dict(field="os_type", does="run {value}", rule="that do not run {value}"),
                        dict(field="storage_profile_os_disk_managed_disk_storage_account_type", does="have an OS disk of the type {value}",
                             rule="whose OS disk is not of the type {value}", fine=("StandardSSD_LRS", "Standard_LRS"))],
    "sql_database": [dict(field="zone_redundant", does="have zone redundancy set to {value}", rule="whose zone redundancy is not {value}")],
    "cosmos_db": [dict(field="enable_automatic_failover", does="have automatic failover set to {value}", rule="whose automatic failover is not {value}")],
    "log_analytics_workspace": [dict(field="sku_name", does="use the pricing tier {value}", rule="that do not use the pricing tier {value}")],
}


def _what() -> dict:
    words = {**{k: k.replace("_", " ") + "s" for k in set(KINDS.values())}, **WORDS}
    return {k: (v[:-1] if v.endswith("s") and not v.endswith("ss") else v, v) for k, v in words.items() if k != ANY}


def suggestions(conn, doc: dict | None) -> dict:
    """Policies the Azure resources' own habits suggest, without the ones saved or turned down (the AWS rules: policy_suggestions)."""
    from . import policy_suggestions as found
    if doc is None:
        return {"state": "unavailable", "reason": "Azure resources have not been read for policies yet.", "suggestions": []}
    inventory: dict = {}
    for r in doc.get("resources") or []:
        inventory.setdefault(r["kind"], {"records": []})["records"].append({**_row(r), "text": _text(r)})
    taken = [r["rule_key"] for r in conn.execute("SELECT rule_key FROM gov_authored_rules")] + [r["rule_key"] for r in conn.execute("SELECT rule_key FROM gov_suggestions_dismissed")]
    covered = [(s["service"], a[k]) for s in specs(conn) for group in s["any_of"] for a in group for k in ("field",) if k in a]
    what = _what()
    offers = found.find(inventory, taken, covered, facts=SUGGEST, what=what, tagged=set(what), key_for=key_for)
    counts = [f"{len(info['records'])} {what.get(kind, (kind, kind))[len(info['records']) != 1]}" for kind, info in sorted(inventory.items()) if info["records"] and kind in what]
    return {"state": "ok", "suggestions": offers, "read": counts, "notes": (doc.get("errors") or [])[:5],
            "rule": f"A habit needs at least {found.MIN_RESOURCES} resources of a kind, and {round(found.SHARE * 10)} in 10 of them doing the same."}


# ------------------------------------------------------------------ "Ask about governance": answered from the facts and the policy results
QUESTIONS = ["Which resources have no owner?", "Which resources break a policy?", "What do non-compliant resources cost?"]


def ask(question: str, conn, doc: dict | None, money) -> dict:
    """A plain answer to the common governance questions, from the same evidence as the page. No model; nothing is applied."""
    words = " ".join(str(question or "").lower().split())[:500]
    out = {"kind": "govern", "state": "ok", "message": "", "items": [], "suggestions": QUESTIONS}
    if doc is None:
        return {**out, "state": "unavailable", "message": "Azure resources have not been read for policies yet. The jobs function reads them every hour."}
    resources = doc.get("resources") or []
    priced = lambda rows: sum(r["cost_nanos"] if isinstance(r.get("cost_nanos"), int) else int(round(float(r["facts"].get("cost_30d") or 0) * 1e9))  # noqa: E731
                              for r in rows)  # the export's 30 days, per resource, exact (files written before cost_nanos fall back to cost_30d)
    if "owner" in words:
        none = sorted((r for r in resources if not r["facts"].get("owner")), key=lambda r: -float(r["facts"].get("cost_30d") or 0))
        cost = f", costing {money(priced(none))} in the last 30 days" if doc.get("costs_read") else ""
        return {**out, "message": f"{len(none)} of {len(resources)} Azure resources have no owner tag{cost}. An owner tag is owner, createdby, team or contact.",
                "items": [f"{_text(r)}{' · ' + money(priced([r])) if doc.get('costs_read') else ''}" for r in none[:12]]}
    found = results(conn, doc)
    broken = [(r, i) for r in found for i in r["failed_items"]]
    many = lambda n, one, more: f"{n} {one if n == 1 else more}"  # noqa: E731
    if any(w in words for w in ("cost", "spend", "worth", "money")):
        ids = {i["id"] for _, i in broken}
        rows = [r for r in resources if r["id"] in ids]
        return {**out, "message": f"The {many(len(rows), 'resource that breaks', 'resources that break')} a written policy cost {money(priced(rows))} in the last 30 days, each counted once." if rows
                else "No resource breaks a written policy, so nothing is spent on non-compliant resources.",
                "items": [f"{_text(r)} · {money(priced([r]))}" for r in sorted(rows, key=lambda r: -float(r["facts"].get("cost_30d") or 0))[:12]]}
    if any(w in words for w in ("break", "violat", "non-compliant", "noncompliant", "complian", "fail", "policy", "policies")):
        if not found:
            return {**out, "message": "No policy is written for Azure yet. Write one above, or accept a suggestion."}
        return {**out, "message": f"{many(len({i['id'] for _, i in broken}), 'resource breaks', 'resources break')} at least one of the {many(len(found), 'written policy', 'written policies')}.",
                "items": [f"{r['instruction']}: {len(r['failed_items'])} non-compliant, {r['passed']} compliant, {r['unknown']} not known" for r in found][:12]}
    return {**out, "state": "other", "message": "That is not a governance question I can answer here. Ask about owners, policies or what non-compliant resources cost, or ask in Visualize."}
