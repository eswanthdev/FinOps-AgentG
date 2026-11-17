"""Persist workspace guardrails and evaluate them against the current scoped report."""
import re
import json

from ..store import utc_now
from . import policy_language


def compile_rule(text, compiler=None):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 1200:
        raise ValueError("Enter a guardrail of up to 1200 characters.")
    instruction = " ".join(text.lower().strip().rstrip(".!").split())
    match = re.fullmatch(
        r"(?:please )?(?:mark|flag|classify) (?:all |any |every )?(?:aws )?(?:ebs )?"
        r"(gp2|unattached) (?:ebs )?volumes? (?:as )?non[- ]?compliant", instruction)
    if match:
        return {"gp2": "gp2_rule", "unattached": "attachment_rule"}[match[1]]
    if compiler is None:
        from .investigator import make_client
        spec = policy_language.translate(text, make_client())
    else:
        spec = compiler(text)
    return policy_language.key_for(spec)


def save(conn, text, key):
    conn.execute("INSERT INTO gov_authored_rules VALUES (?, ?, ?) ON CONFLICT(rule_key) DO NOTHING",
                 (key, text.strip(), utc_now()))


def _facts(report):
    resources = {}
    for r in report.get("service_checks", []):
        service = r["service"].lower().replace(" ", "_")
        identity = (service, r["account"], r["region"], r["resource"])
        resources[identity] = dict(service=service, account=r["account"], region=r["region"], resource_id=r["resource"])
    for r in report.get("policy_observations", []):
        identity = (r["service"], r["account"], r["region"], r["resource_id"])
        resources.setdefault(identity, {}).update(r)
    inventory = report.get("volume_checks") or {}
    for v in inventory.get("volumes", []):
        identity = ("ebs", inventory["account"], inventory["region"], v["volume_id"])
        resources.setdefault(identity, {}).update(service="ebs", account=identity[1], region=identity[2],
            resource_id=identity[3], volume_type=v.get("volume_type"), state=v.get("state"),
            attached={"Pass": True, "Non-compliant": False}.get(v.get("attachment_rule")))
    return resources.values()


def results(conn, report):
    inventory = report.get("volume_checks")
    rules = []
    for saved in conn.execute("SELECT * FROM gov_authored_rules ORDER BY created_at, rule_key"):
        key = saved["rule_key"]
        if key.startswith("v1:"):
            spec = policy_language.validate(json.loads(key[3:]))
            rows = [r for r in _facts(report) if r["service"] == spec["service"]]
            failed, unknown = [], 0
            for r in rows:
                outcome = policy_language.matches(r, spec)
                if outcome is True:
                    failed.append(f"{r['resource_id']} ({r['account']}, {r['region']})")
                unknown += outcome is None
            fields = sorted({a[k] for group in spec["any_of"] for a in group for k in ("field","other_field") if k in a})
            rules.append(dict(saved, policy=spec, failed=failed, unknown=unknown, checked=len(rows),
                              required_fields=fields, as_of=report.get("source_snapshot_as_of"),
                              status="awaiting_evidence" if not rows or unknown == len(rows) else "evaluated"))
            continue
        volumes = inventory.get("volumes", []) if inventory else []
        failed = [v["volume_id"] for v in volumes if v.get(key) == "Non-compliant"]
        unknown = sum(v.get(key) not in ("Non-compliant", "Pass") for v in volumes)
        rules.append(dict(saved, failed=failed, checked=len(volumes), unknown=unknown,
                          source=inventory.get("source") if inventory else None,
                          account=inventory.get("account") if inventory else None,
                          region=inventory.get("region") if inventory else None,
                          as_of=inventory.get("as_of") if inventory else None))
    return rules
