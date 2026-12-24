"""Versioned detection policies and lifecycle-aware resource evaluations."""
import json
from datetime import date, timedelta
from uuid import uuid4
from . import storage, actions, resources as resource_evidence
from ..agent import authored_rules, policy_language
from ..store import utc_now


def compile_instruction(text, compiler=None):
    key = authored_rules.compile_rule(text, compiler)
    if key.startswith("v1:"):
        return policy_language.validate(json.loads(key[3:]))
    return {"service": "ebs", "any_of": [[{"field": "volume_type" if key == "gp2_rule" else "attached",
                                           "op": "eq", "value": "gp2" if key == "gp2_rule" else "false"}]]}


def save(conn, context, instruction, spec, *, identity=None, expected=0, activate=False, scope=None):
    context.require("admin")
    spec = policy_language.validate(spec)
    if not isinstance(instruction, str) or not 0 < len(instruction) <= 1200:
        raise ValueError("Enter a policy of up to 1,200 characters.")
    identity = identity or uuid4().hex
    old = storage.get(conn, "policy", identity)
    if old:
        context.check(old, "admin")
    row = dict(account_id=(scope or {}).get("account_id", ""), team=(scope or {}).get("team", ""),
               instruction=instruction, spec=spec, active=activate, activated_by=context.user_id if activate else None)
    if row["account_id"] and not context.permits(row["account_id"], row["team"]):
        raise PermissionError("Policy scope exceeds authorized accounts or teams.")
    # Editing an active rule creates a draft while its last activated revision remains effective.
    previous_active = (old or {}).get("effective") or ({"spec": old["spec"], "version": old["version"], "instruction": old["instruction"], "account_id": old["account_id"], "team": old["team"]} if old and old["active"] else None)
    row["effective"] = {"spec": spec, "version": expected+1, "instruction": instruction, "account_id": row["account_id"], "team": row["team"]} if activate else previous_active
    row["active"] = bool(row["effective"])
    row["has_draft"] = not activate
    return storage.put(conn, "policy", identity, row, context.user_id, expected)


def preview(spec, resources):
    policy_language.validate(spec)
    fields = sorted({atom[key] for group in spec["any_of"] for atom in group for key in ("field", "other_field") if key in atom})
    rows = []
    for resource in resources:
        if resource["service"] != spec["service"]:
            continue
        facts = resource.get("facts", {})
        unavailable = resource_evidence.missing_reason(resource, fields)
        outcome = None if unavailable else policy_language.matches(facts, spec)
        rows.append(dict(resource_id=resource["resource_id"], resource_key=resource["id"],
                         account_id=resource["account_id"], team=resource.get("team", ""),
                         result="non_compliant" if outcome is True else "compliant" if outcome is False else "unknown",
                         missing_fields=[f for f in fields if facts.get(f) is None], observed_at=resource.get("observed_at"), missing_reason=unavailable))
    return {"required_fields": fields, "results": rows}


def evaluate(conn, context, today=None):
    today = today or date.today()
    resources = storage.objects(conn, "resource", context)
    outcomes = []
    for policy in storage.objects(conn, "policy", context):
        if not policy["active"]:
            continue
        policy = {**policy, **policy.get("effective", {})}
        selected = [r for r in resources if (not policy["account_id"] or r["account_id"] == policy["account_id"])
                    and (not policy["team"] or r.get("team") == policy["team"])]
        for result in preview(policy["spec"], selected)["results"]:
            key = storage.digest([policy["id"], result["resource_key"]])[:32]
            previous = storage.get(conn, "violation", key)
            exception = storage.get(conn, "exception", key)
            effective = result["result"]
            if exception and exception.get("policy_version") == policy["version"] and date.fromisoformat(exception["expires_on"]) >= today and effective == "non_compliant":
                effective = "excepted"
                if date.fromisoformat(exception["expires_on"]) <= today+timedelta(days=7):
                    actions.notify(conn, result, "exception_expiry", "Policy exception expires soon", exception["owner"],
                                   f"{key}:{exception['version']}")
            recurring = bool(previous and previous["result"] in ("compliant", "excepted") and effective == "non_compliant")
            row = dict(result, result=effective, policy_id=policy["id"], policy_version=policy["version"],
                       recurrence_count=(previous or {}).get("recurrence_count", 0)+int(recurring),
                       first_seen=(previous or {}).get("first_seen", utc_now()))
            if previous and all(previous.get(k) == v for k, v in row.items()):
                outcomes.append(previous)
                continue
            saved = storage.put(conn, "violation", key, row, "policy-evaluator", previous["version"] if previous else 0)
            outcomes.append(saved)
            for action in storage.objects(conn, "action", context):
                if action["source"] == "govern" and action["source_id"] == key:
                    actions.refresh(conn, action, dict(saved, title=policy["instruction"], service=policy["spec"]["service"],
                        action="Review policy violation", action_plan="Review supporting configuration and choose an appropriate remediation.", counted=False))
            if recurring:
                actions.notify(conn, saved, "recurring_violation", "A policy violation has returned", "", f"{key}:{saved['version']}")
    return outcomes


def exception(conn, context, violation_id, owner, reason, expires_on, expected=0):
    violation = storage.get(conn, "violation", violation_id)
    context.check(violation, "approve")
    day = date.fromisoformat(expires_on)
    if day < date.today() or day > date.today()+timedelta(days=365):
        raise ValueError("Choose an expiry within the next year.")
    if not actions.text(owner, 128) or not actions.text(reason):
        raise ValueError("Exceptions need an owner and reason.")
    return storage.put(conn, "exception", violation_id,
                       dict(account_id=violation["account_id"], team=violation.get("team", ""),
                            owner=owner, reason=reason, expires_on=expires_on, policy_version=violation["policy_version"]), context.user_id, expected)


def migrate_legacy(conn, context):
    context.require("admin")
    count = 0
    for row in conn.execute("SELECT * FROM gov_authored_rules"):
        identity = storage.digest(["legacy", row["rule_key"]])[:32]
        if storage.get(conn, "policy", identity):
            continue
        key = row["rule_key"]
        if key.startswith(("az1:", "gcp1:")):
            continue  # an Azure or Google Cloud policy has no AWS form
        spec = json.loads(key[3:]) if key.startswith("v1:") else compile_instruction(row["instruction"])
        save(conn, context, row["instruction"], spec, identity=identity, activate=True)
        count += 1
    return count
