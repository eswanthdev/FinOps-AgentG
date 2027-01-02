"""Compile English into a bounded data predicate. Model output is never executed."""
import json
import operator
import re

IDENT = re.compile(r"[a-z][a-z0-9_]{0,63}")
OPS = {"eq": operator.eq, "ne": operator.ne, "gt": operator.gt,
       "ge": operator.ge, "lt": operator.lt, "le": operator.le}
# Comparisons of text only. Upper and lower case count as the same, because names in AWS are written both ways.
TEXT_OPS = {"contains": lambda text, part: part in text, "not_contains": lambda text, part: part not in text,
            "starts_with": str.startswith, "ends_with": str.endswith}
OPS.update(TEXT_OPS)
OPS["missing"] = None  # a tag that is not on the resource; decided only where the tags were read
ATOM = {"type": "object", "properties": {
    "field": {"type": "string"}, "op": {"type": "string", "enum": list(OPS)},
    "value": {"type": "string"}, "other_field": {"type": "string"}},
    "required": ["field", "op"]}
SPEC = {"name": "define_policy", "description": "Define the exact condition under which one resource fails.",
        "input_schema": {"type": "object", "properties": {"service": {"type": "string"},
        "any_of": {"type": "array", "items": {"type": "array", "items": ATOM}}},
        "required": ["service", "any_of"]}}
PROMPT = """Translate this user's FinOps instruction into define_policy. Each item of any_of is an AND group.
Use exactly one of value (string literal, including numbers or booleans) or other_field (another field name).
Write snake_case identifiers. Use ebs with volume_type and attached; public_ip with associated (false means
unassociated); network_transfer with source_region, destination_region, transferred_bytes; ec2, rds, s3,
lambda and other AWS services use their ordinary lower-case names. Common fields include resource_id, account,
region. window_amortized_usage_usd covers only the displayed billing window. Invent descriptive field names for required evidence outside this vocabulary. Preserve every qualifier,
exception, threshold, period and unit. Use explicit field names for durations and measured intervals.
Only define detection policies. If ambiguous, unrelated, or impossible to represent faithfully, ask for a
clarification in plain text and do not call the tool. Never invent a threshold, observed value or resource."""

PROMPT += """
Follow this field dictionary when those concepts occur. Load balancers without target groups means elb,
attached_target_group_count eq 0. Unused public IP addresses means public_ip,
associated eq false. Inter-region transfer means network_transfer, source_region ne other_field
destination_region. Comparing either region to an empty string is incorrect: two populated equal regions pass.
Example tool inputs:
{"service":"public_ip","any_of":[[{"field":"associated","op":"eq","value":"false"}]]}
{"service":"network_transfer","any_of":[[{"field":"source_region","op":"ne","other_field":"destination_region"}]]}
For 'gp2 volumes in eu-west-1' use one AND group with volume_type eq gp2 and region eq eu-west-1.
Apply the same principles to other services and fields. Before submitting, mentally check a resource that
should pass and one that should fail. Never drop a restriction to fit an example."""


def _guide():
    from . import policy_facts, policy_usage
    return ("\nThese kinds of resource are read live from AWS. Use the service name before the bracket, and these fact names:\n" + policy_facts.guide() +
            "\nFor these kinds, any other attribute AWS returns for the resource can be used under its AWS name in snake_case (InstanceType is instance_type), "
            "and a tag is tag_<key> in lower case (the Name tag is tag_name). A date has <name>_age_days. Use days for durations." + policy_usage.guide() +
            "\nFor text, the op can also be contains, not_contains, starts_with or ends_with; these ignore upper and lower case. "
            "A resource without a tag: op missing with value true on tag_<key> (value false means the tag is there). "
            "This works for ec2, ebs, snapshot, public_ip, nat_gateway, rds and dynamodb. "
            "Never write the policy as text: call define_policy.")


def _written_out(text):
    """A policy the model wrote as one JSON object in its text, or None. Read as data only, and checked like any other."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start or len(text) > 8000:
        return None
    try:
        found = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return found if isinstance(found, dict) and set(found) == {"service", "any_of"} else None


def validate(spec):
    if not isinstance(spec, dict) or set(spec) != {"service", "any_of"} or not _ident(spec["service"]):
        raise ValueError("The policy needs an unambiguous service.")
    groups = spec["any_of"]
    if not isinstance(groups, list) or not 1 <= len(groups) <= 8:
        raise ValueError("The policy needs one to eight alternatives.")
    for group in groups:
        if not isinstance(group, list) or not 1 <= len(group) <= 12:
            raise ValueError("Each alternative needs one to twelve comparisons.")
        for atom in group:
            if not isinstance(atom, dict) or set(atom) not in ({"field","op","value"}, {"field","op","other_field"}):
                raise ValueError("Each comparison needs exactly one operand.")
            if not _ident(atom["field"]) or not isinstance(atom["op"], str) or atom["op"] not in OPS:
                raise ValueError("Invalid comparison field or operator.")
            if "other_field" in atom and not _ident(atom["other_field"]):
                raise ValueError("Invalid comparison field.")
            if "value" in atom and (not isinstance(atom["value"], str) or len(atom["value"]) > 128):
                raise ValueError("Invalid comparison value.")
    return spec


def _ident(value):
    return isinstance(value, str) and IDENT.fullmatch(value)


def translate(text, client):
    if not client:
        raise ValueError("Dynamic guardrails require the configured policy language model.")
    turn = client.create(PROMPT + _guide(), [{"role": "user", "content": text}], [SPEC])
    calls = [b for b in turn.content if b.get("type") == "tool_use"]
    if len(calls) == 1 and calls[0].get("name") == SPEC["name"]:
        return validate(calls[0]["input"])
    explanation = " ".join(b["text"] for b in turn.content if b.get("type") == "text")[:350]
    written = _written_out(" ".join(b["text"] for b in turn.content if b.get("type") == "text"))
    if written is not None:
        return validate(written)
    raise ValueError(explanation or "Describe the service and the condition that makes it non-compliant.")


def compare(row, atom):
    if atom["op"] == "missing":
        if "value" not in atom or atom["value"].lower() not in ("true", "false") or not atom["field"].startswith("tag_") or row.get("tags_read") is not True:
            return None
        return (row.get(atom["field"]) in (None, "")) == (atom["value"].lower() == "true")
    left = row.get(atom["field"])
    right = row.get(atom["other_field"]) if "other_field" in atom else atom["value"]
    if left is None or right is None:
        return None
    if "value" in atom:
        if isinstance(left, bool):
            if right.lower() not in {"true", "false"}:
                return None
            right = right.lower() == "true"
        elif isinstance(left, (int, float)):
            try:
                right = float(right)
            except ValueError:
                return None
    if atom["op"] in TEXT_OPS:
        return TEXT_OPS[atom["op"]](left.lower(), right.lower()) if isinstance(left, str) and isinstance(right, str) else None
    if isinstance(left, str) and atom["op"] not in {"eq", "ne"}:
        return None
    if type(left) is not type(right) and not (type(left) in (int, float) and type(right) in (int, float)):
        return None
    try:
        return OPS[atom["op"]](left, right)
    except TypeError:
        return None


def matches(row, policy):
    alternatives = []
    for group in policy["any_of"]:
        values = [compare(row, atom) for atom in group]
        alternatives.append(False if False in values else None if None in values else True)
    return True if True in alternatives else None if None in alternatives else False


def key_for(policy):
    validate(policy)
    groups = [sorted(group, key=lambda a: json.dumps(a, sort_keys=True)) for group in policy["any_of"]]
    normalized = dict(policy, any_of=sorted(groups, key=lambda g: json.dumps(g, sort_keys=True)))
    return "v1:" + json.dumps(normalized, sort_keys=True, separators=(",", ":"))
