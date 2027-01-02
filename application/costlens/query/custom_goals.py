"""Goals people write in their own words, such as "RDS should not run SQL Server" or "keep S3 under $50 a month".

A model turns the words into a goal of a fixed shape: what part of the bill it is about, as a share of another part or as
spend a month, and a target. Only the fields below exist, every value is a quoted literal, and the goal is checked here
before it is saved or measured. Model output is never executed; the test on each billing line is built from this module.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .athena import _literal
from .money_text import money

# field: (column of the KPI tracker's billing lines, what people call it)
FIELDS = {
    "service": ("product", "service, as its billing code: AmazonEC2, AmazonRDS, AmazonS3, AWSLambda, AmazonElastiCache, AmazonES, AmazonRedshift, AmazonDynamoDB, AmazonSageMaker, AmazonBedrock"),
    "engine": ("engine", "database engine: SQL Server, Oracle, MySQL, PostgreSQL, MariaDB, Aurora MySQL, Aurora PostgreSQL"),
    "licence": ("license", "licence model: License included, Bring your own license, No license required"),
    "processor": ("chip", "processor: Graviton, AMD, Other (Intel and the rest)"),
    "pricing": ("opt", "how it is paid: OnDemand, Spot, Reserved, SavingsPlan"),
    "instance_type": ("itype", "instance type: t3.micro, m5.large, db.m5.large, cache.t4g.small"),
    "usage_type": ("usage", "usage type on the bill: BoxUsage:t3.micro, TimedStorage-ByteHrs, NatGateway-Hours"),
    "operating_system": ("os", "operating system: Linux, Windows, RHEL, SUSE"),
    "disk_type": ("disk", "EBS volume type: gp2, gp3, io1, io2, st1, sc1, standard"),
    "storage_class": ("class", "S3 storage class: Standard, Standard - Infrequent Access, Intelligent-Tiering, Glacier"),
    "charge_type": ("charge", "charge type: Usage, SavingsPlanCoveredUsage, DiscountedUsage, Tax, Credit"),
    "operation": ("op", "operation on the bill: RunInstances, CreateDBInstance, NatGateway"),
    "region": ("region", "Region code: us-east-1, eu-central-1"),
    "account": ("account", "12-digit account ID"),
}
OPS = {"is": "is", "is_not": "is not", "contains": "contains", "not_contains": "does not contain"}
MEASURES = ("share", "spend")
BETTER = ("at_most", "at_least")
MAX_PART, MAX_GOALS = 8, 20
NAME = re.compile(r"[\w .,:;()&/+%$'-]{3,80}")


def _atoms(value, *, empty: bool) -> list[dict]:
    if not isinstance(value, list) or len(value) > MAX_PART or (not value and not empty):
        raise ValueError("A goal needs one to eight conditions on the bill.")
    out = []
    for atom in value:
        if not isinstance(atom, dict) or set(atom) != {"field", "op", "value"}:
            raise ValueError("Each condition needs a field, a comparison and a value.")
        if atom["field"] not in FIELDS or atom["op"] not in OPS:
            raise ValueError(f"Use only these fields: {', '.join(FIELDS)}.")
        text = atom["value"]
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 128 or any(ord(c) < 32 for c in text):
            raise ValueError("Each value is a short piece of text.")
        out.append({"field": atom["field"], "op": atom["op"], "value": text.strip()})
    return out


def validate(spec) -> dict:
    """The goal exactly as it will be measured, or ValueError with what to fix."""
    if not isinstance(spec, dict) or set(spec) - {"name", "measure", "part", "whole", "better", "target"} or not {"name", "measure", "part", "better", "target"} <= set(spec):
        raise ValueError("A goal has a name, a measure, the part of the bill it is about, a direction and a target.")
    name = spec["name"]
    if not isinstance(name, str) or not NAME.fullmatch(name.strip()):
        raise ValueError("Give the goal a short name of 3 to 80 characters.")
    if spec["measure"] not in MEASURES or spec["better"] not in BETTER:
        raise ValueError("The measure is share or spend, and the target is at_most or at_least.")
    part = _atoms(spec["part"], empty=False)
    whole = _atoms(spec.get("whole") or [], empty=True) if spec["measure"] == "share" else []
    if spec["measure"] == "spend" and spec.get("whole"):
        raise ValueError("A spend goal has no whole.")
    try:
        target = Decimal(str(spec["target"]).strip().rstrip("%").lstrip("$").replace(",", ""))
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("The target is a number.") from exc
    if isinstance(spec["target"], bool) or not target.is_finite() or target < 0 or target != target.quantize(Decimal("0.01")) or target > (100 if spec["measure"] == "share" else 10**9):
        raise ValueError("A share target is 0 to 100 percent; a spend target is dollars a month, with at most two decimals.")
    return {"name": name.strip(), "measure": spec["measure"], "part": part, "whole": whole, "better": spec["better"], "target": format(target.normalize(), "f")}


def _phrase(atoms: list[dict]) -> str:
    return " and ".join(f"{a['field'].replace('_', ' ')} {OPS[a['op']]} {a['value']}" for a in atoms)


def describe(spec: dict) -> str:
    """The goal in one plain sentence, from the checked goal itself, so people see exactly what will be measured."""
    aim = "at most" if spec["better"] == "at_most" else "at least"
    if spec["measure"] == "spend":
        return f"Spend where {_phrase(spec['part'])}: {aim} ${spec['target']} a month."
    whole = f"spend where {_phrase(spec['whole'])}" if spec["whole"] else "the whole bill"
    return f"Spend where {_phrase(spec['part'])}, as a share of {whole}: {aim} {spec['target']}%."


def _test(atoms: list[dict]) -> str:
    """One SQL test on a billing line of the tracker. Columns come from FIELDS; values are quoted literals."""
    parts = []
    for a in atoms:
        column, value = f"lower(coalesce(CAST({FIELDS[a['field']][0]} AS VARCHAR), ''))", _literal(a["value"].lower())
        parts.append({"is": f"{column} = {value}", "is_not": f"{column} <> {value}", "contains": f"strpos({column}, {value}) > 0",
                      "not_contains": f"strpos({column}, {value}) = 0"}[a["op"]])
    return "(" + " AND ".join(parts) + ")" if parts else "true"


def sums(goals: list[dict]) -> dict[str, str]:
    """name: test, for each saved goal: its part, and for a share its whole."""
    out = {}
    for g in goals[:MAX_GOALS]:
        out[f"g{g['id']}_part"] = _test(g["spec"]["part"])
        if g["spec"]["measure"] == "share":
            out[f"g{g['id']}_whole"] = _test(g["spec"]["whole"])
    return out


CENT = 10_000_000  # nano-USD


def cell(spec: dict, row: dict, gid: int, percent) -> dict:
    """What the tracker shows for one month: the value, and whether the goal is met. No saving is claimed for these goals."""
    part = row.get(f"g{gid}_part", 0)
    if spec["measure"] == "spend":
        value, goal = Decimal(part), Decimal(spec["target"]) * 10**9
        shown = money(part)
    else:
        whole = row.get(f"g{gid}_whole", 0)
        if whole < CENT:
            return {"value": None, "met": None, "saving": None, **({"note": "Costs less than 1 cent, too little for a percentage"} if whole else {})}
        value, goal = Decimal(part) / Decimal(whole), Decimal(spec["target"]) / 100
        shown = percent(value)
    met = value <= goal if spec["better"] == "at_most" else value >= goal
    return {"value": shown, "met": met, "saving": None}
