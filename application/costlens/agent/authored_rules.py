"""Persist workspace guardrails and evaluate them against the current scoped report."""
import re
import json

from ..store import utc_now
from . import policy_facts, policy_language


MAX_LISTED = 500  # compliant resources named in one answer; the count is always complete


def compile_rule(text, compiler=None):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 1200:
        raise ValueError("Enter a guardrail of up to 1200 characters.")
    instruction = " ".join(text.lower().strip().rstrip(".!").split())
    match = re.fullmatch(
        r"(?:please )?(?:mark|flag|classify) (?:all |any |every )?(?:the )?(?:aws )?(?:ebs )?"
        r"(gp2|unattached) (?:ebs )?volumes? (?:as )?non[- ]?(?:compliant|complaint)", instruction)
    if match:
        return {"gp2": "gp2_rule", "unattached": "attachment_rule"}[match[1]]
    if compiler is None:
        from .investigator import make_client
        spec = policy_language.translate(text, make_client())
    else:
        spec = compiler(text)
    return policy_language.key_for(spec)


def remove(conn, key):
    """Takes one written policy away. False when it was not there."""
    return conn.execute("DELETE FROM gov_authored_rules WHERE rule_key = ?", (key,)).rowcount == 1


def save(conn, text, key):
    conn.execute("INSERT INTO gov_authored_rules VALUES (?, ?, ?) ON CONFLICT(rule_key) DO NOTHING",
                 (key, text.strip(), utc_now()))


def _facts(report):
    resources = {}
    for r in report.get("service_checks", []):
        service = r["service"].lower().replace(" ", "_")
        identity = (service, r["account"], r["region"], r["resource"])
        resources[identity] = dict(service=service, account=r["account"], region=r["region"], resource_id=r["resource"])
    inventory = report.get("volume_checks") or {}
    for v in inventory.get("volumes", []):
        identity = ("ebs", v.get("account", inventory.get("account")), v.get("region", inventory.get("region")), v["volume_id"])
        resources.setdefault(identity, {}).update(service="ebs", account=identity[1], region=identity[2],
            resource_id=identity[3], volume_type=v.get("volume_type"), state=v.get("state"),
            attached={"Pass": True, "Non-compliant": False}.get(v.get("attachment_rule")))
    for r in report.get("policy_observations", []):
        identity = (r["service"], r["account"], r["region"], r["resource_id"])
        resources.setdefault(identity, {}).update(r)
    return resources.values()


def results(conn, report):
    inventory = report.get("volume_checks")
    rules = []
    for saved in conn.execute("SELECT * FROM gov_authored_rules ORDER BY created_at, rule_key"):
        key = saved["rule_key"]
        if key.startswith("v1:"):
            spec = policy_language.validate(json.loads(key[3:]))
            live = (report.get("live_policy_inventory") or {}).get(spec["service"])
            rows = live["records"] if live else [r for r in _facts(report) if r["service"] == spec["service"]]
            failed, compliant, unknown = [], [], 0
            for r in rows:
                outcome = policy_language.matches(r, spec)
                if outcome is True:
                    failed.append(f"{r['resource_id']} ({r['account']}, {r['region']})")
                elif outcome is False:
                    compliant.append(f"{r['resource_id']} ({r['account']}, {r['region']})")
                unknown += outcome is None
            fields = sorted({a[k] for group in spec["any_of"] for a in group for k in ("field","other_field") if k in a})
            incomplete = bool(live and not live["complete"])
            scope_note = ("Only ELBv2 load balancers are included; Classic Load Balancers are excluded."
                          if spec["service"] == "elb" and live and live.get("covered") else "")
            if live and live.get("covered"):
                from .governance_inventory import where
                scope_note = " ".join(filter(None, [scope_note, where(live["covered"])]))
            known = {k for r in rows for k in r}
            missing = [f for f in sorted({a[k] for group in spec["any_of"] for a in group for k in ("field", "other_field") if k in a}) if rows and f not in known]
            if missing and unknown:
                scope_note += f" No resource has the fact {', '.join(missing)}, so this policy cannot be decided yet."
            rules.append(dict(saved, policy=spec, failed=failed, unknown=unknown, checked=len(rows), passed=len(compliant), compliant=compliant[:MAX_LISTED],
                              required_fields=fields, as_of=live["as_of"] if live else report.get("source_snapshot_as_of"),
                              source=live["source"] if live else inventory.get("source") if inventory and spec["service"] == "ebs" else None,
                              limitation=" ".join(filter(None, [scope_note] + live["errors"])) or None if live else inventory.get("limitation") if inventory and spec["service"] == "ebs" else None,
                              truncated=incomplete if live else inventory.get("truncated", False) if inventory and spec["service"] == "ebs" else False,
                              total_observed=inventory.get("total_observed") if inventory and spec["service"] == "ebs" else None,
                              status="awaiting_evidence" if (not rows and (not live or incomplete)) or (rows and unknown == len(rows)) else "evaluated"))
            continue
        volumes = inventory.get("volumes", []) if inventory else []
        live = (report.get("live_policy_inventory") or {}).get("ebs")
        failed = [f"{v['volume_id']} ({v.get('account', inventory.get('account'))}, {v.get('region', inventory.get('region'))})"
                  for v in volumes if v.get(key) == "Non-compliant"]
        unknown = sum(v.get(key) not in ("Non-compliant", "Pass") for v in volumes)
        compliant = [f"{v['volume_id']} ({v.get('account', inventory.get('account'))}, {v.get('region', inventory.get('region'))})" for v in volumes if v.get(key) == "Pass"]
        rules.append(dict(saved, failed=failed, checked=len(volumes), unknown=unknown, passed=len(compliant), compliant=compliant[:MAX_LISTED],
                          source=inventory.get("source") if inventory else None,
                          account=inventory.get("account") if inventory else None,
                          region=inventory.get("region") if inventory else None,
                          as_of=inventory.get("as_of") if inventory else None,
                          limitation=" ".join(live["errors"]) if live and live["errors"] else inventory.get("limitation") if inventory else None,
                          truncated=inventory.get("truncated", False) if inventory else False,
                          total_observed=inventory.get("total_observed") if inventory else None,
                          status="evaluated" if live and live["complete"] else "awaiting_evidence" if not volumes else "evaluated"))
    return rules
