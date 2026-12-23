"""Policies suggested from the account itself: what almost every resource of a kind does, and the few that do not.

Nothing here is guessed and no model is asked. For each kind of resource the code counts the values of a short list of facts. When at
least eight in ten resources share one value, and at least one does not, that habit is offered as a policy. The offered policy is an
ordinary written policy: its numbers are worked out by the same comparison that will check it once it is saved.

Two things keep the list sensible. A habit needs at least five resources that have the fact, so two of three is never called a rule.
And a habit is only offered in the direction that can be right: unencrypted disks are flagged where most are encrypted, never the
other way round, and a cheaper choice (gp3, arm64) is never flagged because most resources still use the older one.
"""
from __future__ import annotations

from . import policy_facts, policy_language

MIN_RESOURCES, SHARE, MAX_SUGGESTIONS, NAMED = 5, 0.8, 12, 5
WHAT = {"ebs": ("disk", "disks"), "ec2": ("server", "servers"), "rds": ("database", "databases"), "lambda": ("Lambda function", "Lambda functions"),
        "s3": ("bucket", "buckets"), "snapshot": ("disk snapshot", "disk snapshots"), "public_ip": ("fixed public IP address", "fixed public IP addresses"),
        "nat_gateway": ("NAT gateway", "NAT gateways"), "elb": ("load balancer", "load balancers"), "dynamodb": ("table", "tables")}
# kind -> facts worth a policy. good: the only value that can be the habit. fine: values that are never the problem.
# does / rule say it in words; {value} is the habit's value.
FACTS = {
    "ebs": [dict(field="volume_type", does="are of the type {value}", rule="that are not of the type {value}", fine=("gp3",)),
            dict(field="encrypted", good=True, does="are encrypted", rule="that are not encrypted"),
            dict(field="attached", good=True, does="are attached to a server", rule="that are not attached to a server")],
    "ec2": [dict(field="architecture", does="use the processor type {value}", rule="that do not use the processor type {value}", fine=("arm64",)),
            dict(field="instance_family", does="are of the family {value}", rule="that are not of the family {value}"),
            dict(field="metadata_options_http_tokens", good="required", does="require the safer way to read their metadata (IMDSv2)", rule="that do not require IMDSv2")],
    "rds": [dict(field="storage_encrypted", good=True, does="are encrypted", rule="that are not encrypted"),
            dict(field="storage_type", does="use the storage type {value}", rule="that do not use the storage type {value}", fine=("gp3",)),
            dict(field="deletion_protection", good=True, does="are protected from deletion", rule="that are not protected from deletion"),
            dict(field="publicly_accessible", good=False, does="cannot be reached from the internet", rule="that can be reached from the internet"),
            dict(field="engine", does="run the engine {value}", rule="that do not run the engine {value}")],
    "lambda": [dict(field="runtime", does="use the runtime {value}", rule="that do not use the runtime {value}"),
               dict(field="architecture", does="use the processor type {value}", rule="that do not use the processor type {value}", fine=("arm64",))],
    "s3": [dict(field="versioning", good="Enabled", does="keep old versions of their objects", rule="that do not keep old versions (versioning is not Enabled)")],
    "dynamodb": [dict(field="billing_mode", does="are billed in the mode {value}", rule="that are not billed in the mode {value}"),
                 dict(field="point_in_time_recovery", good="Enabled", does="can be restored to any moment of the last 35 days (point-in-time recovery)", rule="without point-in-time recovery"),
                 dict(field="deletion_protection_enabled", good=True, does="are protected from deletion", rule="that are not protected from deletion")],
    "snapshot": [dict(field="encrypted", good=True, does="are encrypted", rule="that are not encrypted")],
    "public_ip": [dict(field="associated", good=True, does="are attached to something", rule="that are not attached to anything")],
}


def _count(n: int, kind: str, what=None) -> str:
    return f"{n} {(what or WHAT)[kind][0 if n == 1 else 1]}"


def _offer(kind: str, rows: list[dict], atom: dict, known: int, rule: str, does: str, what=None, key_for=None) -> dict | None:
    """One habit as a policy, with the resources that break it; None when it is not a habit of at least eight in ten."""
    what = what or WHAT
    spec = {"service": kind, "any_of": [[atom]]}
    outliers = [r for r in rows if policy_language.matches(r, spec) is True]
    if known < MIN_RESOURCES or not outliers or (known - len(outliers)) / known < SHARE:
        return None
    return {"key": (key_for or policy_language.key_for)(spec), "instruction": f"Mark {what[kind][1]} {rule} as non-compliant", "policy": spec, "kind": kind,
            "evidence": f"{known - len(outliers)} of {_count(known, kind, what)} {does}. {'The other one is' if len(outliers) == 1 else f'The other {len(outliers)} are'} listed here.",
            "share": round(100 * (known - len(outliers)) / known), "outlier_count": len(outliers),
            "outliers": [dict(id=str(r["resource_id"]), account=str(r["account"]), region=str(r["region"]), **({"text": r["text"]} if r.get("text") else {})) for r in outliers]}


def find(inventory: dict, taken=(), covered=(), facts=None, what=None, tagged=None, key_for=None) -> list[dict]:
    """The habits of each kind of resource, strongest first.

    taken: the keys of policies that are saved or were turned down. covered: (kind, fact) pairs a saved policy already compares, so a
    habit about the same fact is not offered a second time in other words. facts, what, tagged and key_for are AWS's unless another
    cloud gives its own (azure_policy).
    """
    facts, what, tagged = facts or FACTS, what or WHAT, policy_facts.TAGGED if tagged is None else tagged
    taken, covered, offers = set(taken), set(covered), []
    for kind in sorted(inventory):
        rows = (inventory[kind] or {}).get("records") or []
        if kind not in what or len(rows) < MIN_RESOURCES:
            continue
        for fact in facts.get(kind, ()):
            values = [r[fact["field"]] for r in rows if r.get(fact["field"]) is not None and r.get(fact["field"]) != ""]
            if len(values) < MIN_RESOURCES:
                continue
            habit = max(sorted(set(values), key=str), key=values.count)
            if ("good" in fact and habit != fact["good"]) or {v for v in values if v != habit} & set(fact.get("fine", ())):
                continue
            if isinstance(habit, bool):
                atom = {"field": fact["field"], "op": "eq", "value": str(not habit).lower()}
            elif isinstance(habit, str) and len(habit) <= 128:
                atom = {"field": fact["field"], "op": "ne", "value": habit}
            else:
                continue
            offers.append(_offer(kind, rows, atom, len(values), fact["rule"].format(value=habit), fact["does"].format(value=habit), what, key_for))
        if kind in tagged:
            read = [r for r in rows if r.get("tags_read") is True]
            for tag in sorted({k for r in read for k in r if k.startswith("tag_") and not k.startswith("tag_aws_") and k != "tag_count" and policy_language.IDENT.fullmatch(k)}):
                offers.append(_offer(kind, read, {"field": tag, "op": "missing", "value": "true"}, len(read), f"without the tag {tag[4:]}", f"have the tag {tag[4:]}", what, key_for))
    found = [offer for offer in offers if offer and offer["key"] not in taken and (offer["kind"], offer["policy"]["any_of"][0][0]["field"]) not in covered]
    found.sort(key=lambda o: (-o["share"], -o["outlier_count"], o["instruction"]))
    return found[:MAX_SUGGESTIONS]
