"""Persist workspace guardrails and evaluate them against the current scoped report."""
import re
import json
from datetime import date, datetime, timedelta, timezone

from ..store import utc_now
from . import policy_language, policy_usage


MAX_LISTED = 500  # compliant resources named in one answer; the count is always complete
MAX_EXCEPTION_DAYS = 365
OUTCOME = {True: "non_compliant", False: "compliant", None: "unknown"}
AZURE = "az1:"  # the key of a policy written in the Azure workspace
GCP = "gcp1:"  # the key of a policy written in the Google Cloud workspace (gcp_policy)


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
    """Takes one written policy away, with its exceptions. False when it was not there."""
    conn.execute("DELETE FROM gov_rule_exceptions WHERE rule_key = ?", (key,))
    for table in ("gov_ledger_state", "gov_ledger_days"):  # what the ledger already wrote about fixed resources stays
        conn.execute(f"DELETE FROM {table} WHERE rule_key = ?", (key,))
    return conn.execute("DELETE FROM gov_authored_rules WHERE rule_key = ?", (key,)).rowcount == 1


def save(conn, text, key):
    conn.execute("INSERT INTO gov_authored_rules VALUES (?, ?, ?) ON CONFLICT(rule_key) DO NOTHING",
                 (key, text.strip(), utc_now()))


def add_exception(conn, key, item, owner, reason, expires_on, user, today=None):
    """Lets one resource break one policy until a date, with a named owner and a reason. A newer exception replaces the older one."""
    today = today or datetime.now(timezone.utc).date()
    owner, reason = str(owner or "").strip(), str(reason or "").strip()
    if not 0 < len(owner) <= 120:
        raise ValueError("Name the owner of the exception (up to 120 characters).")
    if not 0 < len(reason) <= 500:
        raise ValueError("Give the reason for the exception (up to 500 characters).")
    try:
        expiry = date.fromisoformat(str(expires_on))
    except ValueError as exc:
        raise ValueError("Choose the date the exception ends.") from exc
    if not today < expiry <= today + timedelta(days=MAX_EXCEPTION_DAYS):
        raise ValueError(f"The exception must end after today and within {MAX_EXCEPTION_DAYS} days.")
    place = (key, str(item["account"]), str(item["region"]), str(item["id"]))
    conn.execute("UPDATE gov_rule_exceptions SET ended_at = ? WHERE rule_key = ? AND account = ? AND region = ? AND resource_id = ? AND ended_at IS NULL", (utc_now(), *place))
    conn.execute("INSERT INTO gov_rule_exceptions(rule_key, account, region, resource_id, owner, reason, expires_on, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 (*place, owner, reason, expiry.isoformat(), str(user), utc_now()))
    return expiry.isoformat()


def end_exception(conn, exception_id):
    """Ends one exception now. False when it was not there or had ended."""
    return conn.execute("UPDATE gov_rule_exceptions SET ended_at = ? WHERE id = ? AND ended_at IS NULL", (utc_now(), exception_id)).rowcount == 1


def _exceptions(conn, today):
    """Exceptions in force, and for each place the last one that ran out, so the page can say that it ended."""
    active, over = {}, {}
    for row in conn.execute("SELECT * FROM gov_rule_exceptions WHERE ended_at IS NULL ORDER BY id"):
        place = (row["rule_key"], row["account"], row["region"], row["resource_id"])
        if row["expires_on"] >= today.isoformat():
            active[place] = dict(exception_id=row["id"], owner=row["owner"], reason=row["reason"], expires_on=row["expires_on"])
        else:
            over[place] = dict(owner=row["owner"], expires_on=row["expires_on"])
    return active, over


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


def results(conn, report, detail=False, today=None):
    """Each saved policy with what it decided. detail adds every resource with its outcome, for the cost of the policies."""
    from .governance_inventory import where
    today = today or datetime.now(timezone.utc).date()
    active, over = _exceptions(conn, today)
    inventory = report.get("volume_checks")
    rules = []
    for saved in conn.execute("SELECT * FROM gov_authored_rules ORDER BY created_at, rule_key"):
        key = saved["rule_key"]
        if key.startswith((AZURE, GCP)):
            continue  # an Azure policy: checked in the Azure workspace only (azure_policy)
        if key.startswith("v1:"):
            spec = policy_language.validate(json.loads(key[3:]))
            kind = spec["service"]
            live = (report.get("live_policy_inventory") or {}).get(kind)
            rows = live["records"] if live else [r for r in _facts(report) if r["service"] == kind]
            items = [dict(id=r["resource_id"], account=r["account"], region=r["region"], outcome=OUTCOME[policy_language.matches(r, spec)]) for r in rows]
            unknown = sum(i["outcome"] == "unknown" for i in items)
            fields = sorted({a[k] for group in spec["any_of"] for a in group for k in ("field", "other_field") if k in a})
            incomplete = bool(live and not live["complete"])
            scope_note = ("Only ELBv2 load balancers are included; Classic Load Balancers are excluded."
                          if kind == "elb" and live and live.get("covered") else "")
            if live and live.get("covered"):
                scope_note = " ".join(filter(None, [scope_note, where(live["covered"])]))
            known = {k for r in rows for k in r}
            usage = [f for f in fields if policy_usage.wanted(kind, [f])]
            missing = [f for f in fields if rows and f not in known and f not in usage]
            if missing and unknown:
                scope_note += f" No resource has the fact {', '.join(missing)}, so this policy cannot be decided yet."
            if usage and unknown:
                scope_note += (f" {unknown} not known: usage over a period is known only for a resource that is at least as old as the period"
                               " and, for an average or a maximum, was measured in it.")
            ebs = bool(inventory and kind == "ebs")
            more = dict(policy=spec, required_fields=fields, as_of=live["as_of"] if live else report.get("source_snapshot_as_of"),
                        source=live["source"] if live else inventory.get("source") if ebs else None,
                        limitation=" ".join(filter(None, [scope_note] + live["errors"])) or None if live else inventory.get("limitation") if ebs else None,
                        truncated=incomplete if live else inventory.get("truncated", False) if ebs else False,
                        total_observed=inventory.get("total_observed") if ebs else None,
                        status="awaiting_evidence" if (not rows and (not live or incomplete)) or (rows and unknown == len(rows)) else "evaluated")
        else:
            kind = "ebs"
            volumes = inventory.get("volumes", []) if inventory else []
            live = (report.get("live_policy_inventory") or {}).get("ebs")
            items = [dict(id=v["volume_id"], account=v.get("account", inventory.get("account")), region=v.get("region", inventory.get("region")),
                          outcome={"Non-compliant": "non_compliant", "Pass": "compliant"}.get(v.get(key), "unknown")) for v in volumes]
            more = dict(source=inventory.get("source") if inventory else None,
                        account=inventory.get("account") if inventory else None,
                        region=inventory.get("region") if inventory else None,
                        as_of=inventory.get("as_of") if inventory else None,
                        limitation=" ".join(live["errors"]) if live and live["errors"] else inventory.get("limitation") if inventory else None,
                        truncated=inventory.get("truncated", False) if inventory else False,
                        total_observed=inventory.get("total_observed") if inventory else None,
                        status="evaluated" if live and live["complete"] else "awaiting_evidence" if not volumes else "evaluated")
        excepted, failed = [], []
        for item in items:
            place = (key, str(item["account"]), str(item["region"]), str(item["id"]))
            if item["outcome"] != "non_compliant":
                continue
            if place in active:
                item["outcome"] = "excepted"
                excepted.append(dict(id=item["id"], account=item["account"], region=item["region"], **active[place]))
            else:
                failed.append(dict(id=item["id"], account=item["account"], region=item["region"], **({"ended": over[place]} if place in over else {})))
        compliant = [_label(i) for i in items if i["outcome"] == "compliant"]
        for i in failed + excepted:
            i.update(kind=kind, service=service_words(kind))
        rule = dict(saved, failed=[_label(i) for i in failed], failed_items=failed, excepted=excepted, checked=len(items),
                    unknown=sum(i["outcome"] == "unknown" for i in items), passed=len(compliant), compliant=compliant[:MAX_LISTED],
                    compliant_items=listed(items, kind, service_words), kind=kind, service=service_words(kind), **more)
        if detail:
            rule["resources"] = [dict(kind=kind, id=str(i["id"]), account=str(i["account"]), region=str(i["region"]), outcome=i["outcome"]) for i in items]
        rules.append(rule)
    return rules


AWS_WORDS = {"ebs": "EBS volumes", "elb": "load balancers", "network_transfer": "data transfer", "cloudfront": "CloudFront distributions",
             "elasticache": "ElastiCache clusters", "ecs": "ECS services", "eks": "EKS clusters", "efs": "EFS file systems"}


def service_words(kind: str) -> str:
    """The kind of an AWS resource as the Govern page names it: EBS volumes, S3 buckets, servers (EC2 instances)."""
    from .policy_facts import KINDS
    return AWS_WORDS.get(kind) or (KINDS[kind]["what"] if kind in KINDS else kind.replace("_", " "))


def listed(items, kind, words, cap=MAX_LISTED) -> list[dict]:
    """The compliant resources of one policy, with their place and service, as the Compliant tab lists them; the count stays complete."""
    out = []
    for i in items:
        if i["outcome"] == "compliant" and len(out) < cap:
            k = i.get("kind") or kind
            out.append(dict(id=str(i["id"]), account=str(i["account"]), region=str(i["region"]), text=i.get("text") or _label(i), kind=k, service=words(k)))
    return out


def _label(item):
    return f"{item['id']} ({item['account']}, {item['region']})"
