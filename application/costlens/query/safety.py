"""Is it safe to do what a recommendation says? One of three answers, with the reason in plain words.

go: a read-only check in AWS, made now, found nothing that uses the resource, or a person confirmed that it is waste.
keep: something uses it now, or a person said it is needed.
check: everything else. A check that could not be made, or was made only in part, is always "check": never "go" without evidence.
The check itself is the one What-if uses (query/dependencies.py). Nothing is changed in AWS.
"""
from __future__ import annotations

import re

LABELS = {"go": "Go ahead", "check": "Check first", "keep": "Keep as it is", "gone": "Already gone"}
MAX_IDS = 12
# What a recommendation asks for, read from its action alone: a look, taking the resource away, or changing its size or type.
LOOK = re.compile(r"^\s*(review|investigate|validate|evaluate|plan|prioriti[sz]e|map|refresh)\b", re.I)
REMOVE = re.compile(r"\b(idle|stop|terminat|delet|releas|remov|unattached|unused|not attached)", re.I)
CHANGE = re.compile(r"\b(rightsiz|right-siz|downsiz|upgrad|graviton|gp3|arm64|current-generation|over[-_ ]?provisioned|not[-_ ]?optimized)|migratetograviton", re.I)
RESOURCE = re.compile(r"[\w.:/+=@,-]{3,512}")
REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d")
CODES = {"s3": "AmazonS3", "ec2": "AmazonEC2", "ec2_other": "AmazonEC2", "rds": "AmazonRDS", "lambda": "AWSLambda", "dynamodb": "AmazonDynamoDB", "kms": "awskms", "elb": "AWSELB"}
NO_RESOURCE = "This is about an account or a kind of usage, not one resource, so there is nothing to check in AWS."
NO_CHECK = "CostLens has no live check for this kind of change yet."
A_LOOK = "This asks for a closer look, not for a change yet."
NOT_READ = "CostLens could not read this account, so nothing was checked."


def action(rec: dict) -> str | None:
    """The What-if check that fits: delete (does anything use it?) or type (can it be changed while it runs?). None: no check fits."""
    words = str(rec.get("action") or "")
    if LOOK.search(words):
        return None
    return "delete" if REMOVE.search(words) else "type" if CHANGE.search(words) else None


def item(rec: dict) -> dict | None:
    """The resource of a recommendation as the live check wants it, or None when it is not about one resource."""
    account, region = str(rec.get("account_id") or ""), str(rec.get("region") or "")
    resource = str(rec.get("resource_arn") or rec.get("resource_id") or "")
    if not re.fullmatch(r"\d{12}", account) or not REGION.fullmatch(region) or not RESOURCE.fullmatch(resource) or resource.startswith(account + ":"):
        return None
    short = re.search(r":(?:instance|volume)/([\w-]+)$", resource)
    return {"id": rec["id"], "name": str(rec.get("resource_id") or resource).rsplit("/", 1)[-1], "account": account, "region": region,
            "resource": short[1] if short else resource, "code": CODES.get(rec.get("service") or "", "")}


def plan(recs: list[dict]) -> dict:
    """Which recommendations get which live check: {"delete": [items], "type": [items]}, and why the others get none."""
    wanted, why = {"delete": [], "type": []}, {}
    for r in recs:
        what, one = action(r), item(r)
        if one is None:
            why[r["id"]] = A_LOOK if LOOK.search(str(r.get("action") or "")) else NO_RESOURCE
        elif what is None:
            why[r["id"]] = A_LOOK if LOOK.search(str(r.get("action") or "")) else NO_CHECK
        else:
            wanted[what].append(one)
    return {"wanted": wanted, "why": why}


def _made(verdict: str, reason: str, check: dict | None = None, by: str = "check") -> dict:
    check = check or {}
    return {"verdict": verdict, "label": LABELS[verdict], "reason": reason, "by": by, "facts": list(check.get("facts") or [])[:8],
            "steps": list(check.get("steps") or [])[:6], "unknown": list(check.get("unknown") or [])[:6]}


def verdict(rec: dict, check: dict | None = None, outcome: dict | None = None, why: str = "") -> dict:
    """The answer for one recommendation. check is the live check's result, outcome what a person recorded."""
    said, note = (outcome or {}).get("outcome"), str((outcome or {}).get("note") or "").strip()
    words = f" They wrote: {note[:200]}" if note else ""
    if said == "keep_justified":
        return _made("keep", "A person marked this as needed." + words, check, "person")
    found = (check or {}).get("verdict")
    if found == "gone":
        return _made("gone", check.get("headline") or "It no longer exists in AWS.", check)
    if found == "stop":
        return _made("keep", check["headline"], check)
    if found == "ok" and check.get("unknown"):
        return _made("check", "Part of the check could not be made: " + check["unknown"][0], check)
    if found == "ok" and str(rec.get("rollback_possible")).lower() == "false":
        return _made("check", "AWS says this change cannot be undone. " + check["headline"], check)
    if found == "ok":
        return _made("go", check["headline"], check)
    if said == "confirmed_waste":
        return _made("go", "A person confirmed this is waste." + words, check, "person")
    if found in ("care", "unknown"):
        return _made("check", check.get("headline") or NO_CHECK, check)
    return _made("check", why or NO_CHECK, None, "none")


def verdicts(recs: list[dict], checks: dict, outcomes: dict | None = None, why: dict | None = None, read: bool = True) -> dict:
    """recommendation ID -> answer. checks: recommendation ID -> the live check's result."""
    return {r["id"]: verdict(r, checks.get(r["id"]), (outcomes or {}).get(r["id"]), (why or {}).get(r["id"]) or ("" if read else NOT_READ)) for r in recs}
