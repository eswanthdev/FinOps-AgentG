"""Plain words to a KPI goal. The model may only call define_goal; its input is checked by custom_goals.validate.
Model output is never executed: the test on the bill is built from the checked goal, with quoted values."""
import json

from ..query.custom_goals import BETTER, FIELDS, MEASURES, OPS, validate

ATOM = {"type": "object", "additionalProperties": False, "properties": {
    "field": {"type": "string", "enum": list(FIELDS)}, "op": {"type": "string", "enum": list(OPS)}, "value": {"type": "string"}},
    "required": ["field", "op", "value"]}
SPEC = {"name": "define_goal", "description": "Define one goal measured on the AWS bill each month.",
        "input_schema": {"type": "object", "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "A short name people will recognise, 3 to 80 characters"},
            "measure": {"type": "string", "enum": list(MEASURES), "description": "share: part as a percent of whole. spend: dollars a month of part"},
            "part": {"type": "array", "items": ATOM, "description": "All conditions together select the spend the goal is about"},
            "whole": {"type": "array", "items": ATOM, "description": "For share only: the spend it is a share of. Empty means the whole bill"},
            "better": {"type": "string", "enum": list(BETTER)},
            "target": {"type": "string", "description": "A number: percent for share, US dollars a month for spend"}},
            "required": ["name", "measure", "part", "better", "target"]}}
PROMPT = ("Turn the person's FinOps goal into define_goal. The goal is measured on the AWS bill each month, from these fields only:\n"
          + "\n".join(f"- {name}: {text}" for name, (_, text) in FIELDS.items())
          + """
Comparisons: is, is_not, contains, not_contains. Values are matched without regard to case; use contains for part of a name.
Something that 'should not' exist or be used is a share goal of at_most 0: part is the thing, whole is the wider spend it belongs to.
'At least N% on X' is share at_least N. 'Keep X under $N a month' is spend at_most N.
Examples:
'RDS should not run SQL Server' -> share, part [service is AmazonRDS, engine contains SQL Server], whole [service is AmazonRDS], at_most 0.
'80% of EC2 on Graviton' -> share, part [service is AmazonEC2, processor is Graviton], whole [service is AmazonEC2], at_least 80.
'No gp2 disks' -> share, part [disk_type is gp2], whole [disk_type contains gp], at_most 0.
'Keep S3 under $50 a month' -> spend, part [service is AmazonS3], at_most 50.
Keep every qualifier the person gives (Region, account, instance type, engine). Never invent a target: if the person gives none
and 'should not' does not imply 0, ask. If the goal cannot be measured from these fields (for example CPU use, tags, or a team),
say so in one or two plain sentences and do not call the tool.
Whenever the goal can be measured, answer only by calling define_goal. Never write the goal out as text or JSON."""
          )


def translate(text, client):
    if not client:
        raise ValueError("Writing goals in plain words needs the AI model, which is not connected here.")
    turn = client.create(PROMPT, [{"role": "user", "content": text}], [SPEC])
    calls = [b for b in turn.content if b.get("type") == "tool_use"]
    if len(calls) == 1 and calls[0].get("name") == SPEC["name"]:
        return validate(calls[0]["input"])
    text = " ".join(b["text"] for b in turn.content if b.get("type") == "text")
    written = _written_out(text)
    if written is not None:  # the model wrote the goal as text instead of calling the tool: the same checks apply
        return validate(written)
    raise ValueError(text[:400] or "Say what part of the bill the goal is about, and the target.")


def _written_out(text):
    """A goal the model wrote as one JSON object in its text, or None. Read as data only."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start or len(text) > 8000:
        return None
    try:
        found = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return found if isinstance(found, dict) and "measure" in found and "part" in found else None
