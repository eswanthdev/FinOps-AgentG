"""Action lifecycle. Financial claims originate in evidence, never form fields."""
from datetime import date
from uuid import uuid4

from . import storage
from ..store import utc_now

TRANSITIONS = {
    "identified": {"in_review", "deferred", "dismissed"},
    "in_review": {"identified", "approved", "deferred", "dismissed"},
    "approved": {"in_review", "implemented", "deferred", "dismissed"},
    "implemented": {"measuring"}, "measuring": {"closed"},
    "closed": {"measuring"}, "deferred": {"identified"}, "dismissed": {"identified"},
}


def text(value, limit=2000):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"Text must be at most {limit} characters.")
    return value.strip()


def evidence_hash(evidence):
    return storage.digest({k: evidence.get(k) for k in
                          ("account_id", "resource_id", "service", "action", "recommended", "savings_nanos",
                           "counted", "overlaps", "action_plan", "risks", "blockers", "evidence_version", "change", "policy_version", "result")})


def create(conn, context, evidence, source="optimize"):
    context.check(evidence, "write")
    if not evidence.get("id") or not evidence.get("account_id"):
        raise ValueError("The finding needs an identified resource account and source ID.")
    identity = storage.digest([context.workspace_id, source, evidence["id"]])[:32]
    existing = storage.get(conn, "action", identity)
    if existing:
        context.check(existing)
        return existing
    amount = evidence.get("savings_nanos")
    reference = retain_evidence(conn, evidence)
    if type(amount) is not int or amount < 0 or not evidence.get("counted"):
        amount = None
    row = dict(source=source, source_id=evidence["id"], title=text(evidence.get("title", "Review finding"), 300),
               account_id=evidence["account_id"], resource_id=evidence.get("resource_id", ""),
               service=evidence.get("service", ""), region=evidence.get("region", ""),
               team=evidence.get("team", ""), owner="", due_date="", priority="normal",
               status="identified", estimate_nanos=amount, action=evidence.get("action", ""),
               recommended=evidence.get("recommended") or evidence.get("change", "").split(" → ")[-1], plan=evidence.get("action_plan"),
               risks=evidence.get("risks", []), blockers=evidence.get("blockers", []),
               conflict_group=evidence.get("conflict_group") or f"{evidence['account_id']}:{evidence.get('resource_id', '')}",
               evidence_hash=evidence_hash(evidence), evidence_ref=reference,
               approval=None, implementation=None, verification=None, comments=[], created_by=context.user_id)
    return storage.put(conn, "action", identity, row, context.user_id)


def update(conn, context, identity, expected, changes):
    row = storage.get(conn, "action", identity)
    context.check(row, "write")
    if type(expected) is not int or row["version"] != expected:
        raise storage.Conflict("This action changed. Refresh before saving.")
    if set(changes) - {"owner", "team", "due_date", "priority", "status", "comment", "reason", "implemented_on", "plan"}:
        raise ValueError("Unsupported action fields.")
    for field in ("owner", "team"):
        if field in changes:
            row[field] = text(changes[field], 128)
    context.check(row, "write")
    if "due_date" in changes:
        value = changes["due_date"]
        if value:
            date.fromisoformat(value)
        row["due_date"] = value
    if "priority" in changes:
        if changes["priority"] not in ("low", "normal", "high", "urgent"):
            raise ValueError("Invalid priority.")
        row["priority"] = changes["priority"]
    if "plan" in changes:
        if row["status"] in ("implemented", "measuring", "closed"):
            raise ValueError("Record a new action for a change to an implemented plan.")
        if changes.get("status") == "approved":
            raise ValueError("Save the revised plan and review it before approving.")
        row["plan"] = text(changes["plan"], 10000)
        row["approval"] = None
        row["status"] = "in_review"
    target = changes.get("status", row["status"])
    if target != row["status"]:
        if target not in TRANSITIONS[row["status"]]:
            raise ValueError("This workflow transition is not allowed.")
        reason = text(changes.get("reason", ""))
        if target in ("deferred", "dismissed", "closed") and not reason:
            raise ValueError("Record a reason for this decision.")
        if target == "approved":
            context.require("approve")
            if not row["plan"] or row["blockers"]:
                raise ValueError("Approval needs a reviewed plan with no unresolved blockers.")
            row["approval"] = dict(actor=context.user_id, at=utc_now(), evidence_hash=row["evidence_hash"],
                                   plan_hash=storage.digest(row["plan"]))
        if target == "implemented":
            if not row["approval"] or row["approval"]["evidence_hash"] != row["evidence_hash"]:
                raise ValueError("The current evidence and plan need approval first.")
            day = date.fromisoformat(changes.get("implemented_on", ""))
            if day > date.today():
                raise ValueError("Implementation cannot be in the future.")
            if not reason:
                raise ValueError("Describe the change performed by the engineer.")
            row["implementation"] = dict(actor=context.user_id, date=day.isoformat(), note=reason,
                                         plan_hash=storage.digest(row["plan"]), recorded_at=utc_now())
        row["status"] = target
        storage.event(conn, "action.transition", identity, row, context.user_id,
                      {"status": target, "reason": reason})
    if changes.get("comment"):
        row["comments"] = row["comments"] + [dict(id=uuid4().hex, actor=context.user_id,
                                                  text=text(changes["comment"]), at=utc_now())]
        if len(row["comments"]) > 200:
            raise ValueError("This action has reached its comment limit.")
    result = storage.put(conn, "action", identity, row, context.user_id, expected)
    if "owner" in changes and row["owner"]:
        notify(conn, row, "assignment", "Action assigned", row["owner"], f"{identity}:{expected+1}")
    return result


def refresh(conn, row, evidence):
    new_hash = evidence_hash(evidence)
    if new_hash == row["evidence_hash"]:
        return row
    row = dict(row)
    row.pop("source_evidence", None)
    row.update(evidence_hash=new_hash, evidence_ref=retain_evidence(conn, evidence),
               blockers=evidence.get("blockers", []), risks=evidence.get("risks", []))
    if row["status"] not in ("implemented", "measuring", "closed"):
        row["approval"] = None
        row["recommended"] = evidence.get("recommended") or evidence.get("change", "").split(" → ")[-1]
        row["estimate_nanos"] = evidence.get("savings_nanos") if evidence.get("counted") else None
        if row["status"] == "approved":
            row["status"] = "in_review"
    return storage.put(conn, "action", row["id"], row, "evidence-refresh", row["version"])


def retain_evidence(conn, evidence):
    identity = storage.digest(evidence)
    if not storage.get(conn, "evidence", identity):
        storage.put(conn, "evidence", identity, evidence, "evidence-store")
    return identity


def migrate_legacy(conn, context, optimization):
    """Preserve original decisions and implementation notes without inventing approval."""
    findings = {f["id"]: f for f in optimization.get("opportunities", [])}
    decisions = {r["finding_id"]: dict(r) for r in conn.execute("SELECT * FROM opt_states")}
    changes = {r["finding_id"]: dict(r) for r in conn.execute("SELECT * FROM opt_changes")}
    for key in sorted(decisions.keys() | changes.keys()):
        if storage.get(conn, "legacy_migration", key):
            continue
        legacy = changes.get(key)
        finding = findings.get(key) or (dict(legacy, id=key, counted=True, savings_nanos=legacy["estimate_nanos"], action_plan="Legacy engineer change; historical review was not recorded.") if legacy else None)
        if not finding or not context.permits(finding["account_id"], finding.get("team", "")):
            continue
        row = create(conn, context, finding)
        row["legacy_history"] = {"decision": decisions.get(key), "change": legacy}
        if legacy:
            row.update(status="implemented", implementation=dict(actor="legacy-import", date=legacy["implemented_on"], note=legacy["note"], recorded_at=legacy["created_at"], approval_unavailable=True))
        elif decisions[key]["status"] in ("planned", "accepted"):
            row["status"] = "in_review"
        elif decisions[key]["status"] == "dismissed":
            row["status"] = "dismissed"
        storage.put(conn, "action", row["id"], row, "legacy-import", row["version"])
        storage.put(conn, "legacy_migration", key, {"account_id": row["account_id"], "team": row["team"], "action_id": row["id"]}, "legacy-import")


def notify(conn, scope, kind, title, recipient, key):
    identity = storage.digest([kind, key])[:32]
    if not storage.get(conn, "notification", identity):
        storage.put(conn, "notification", identity, dict(account_id=scope.get("account_id", ""),
                    team=scope.get("team", ""), kind=kind, title=title, recipient=recipient, read=False,
                    action_id=scope.get("id")), "system")


def summary(rows):
    groups, potential, approved, provisional, verified = set(), 0, 0, 0, 0
    for row in sorted(rows, key=lambda r: (not bool(r.get("approval")), r["id"])):
        if row["status"] in ("dismissed", "deferred"):
            continue
        group = row["conflict_group"] or row["id"]
        if group in groups or row.get("estimate_nanos") is None:
            continue
        groups.add(group)
        potential += row.get("estimate_nanos") or 0
        if row.get("approval"):
            approved += row.get("estimate_nanos") or 0
    measured = {}
    for row in sorted(rows, key=lambda r: r["id"]):
        assessment = row.get("verification") or {}
        window = assessment.get("measured")
        if not window:
            continue
        key = (row["account_id"], row["resource_id"])
        windows = measured.setdefault(key, [])
        if any(window["start"] < w["end"] and window["end"] > w["start"] for w in windows):
            continue
        windows.append(window)
        if assessment.get("state") == "provisional":
            provisional += assessment.get("realised_nanos") or 0
        elif assessment.get("state") in ("verified", "partly_realised", "not_realised"):
            verified += assessment.get("realised_nanos") or 0
    return dict(count=len(rows), potential_monthly_nanos=potential, approved_monthly_nanos=approved,
                provisional_measured_nanos=provisional, verified_measured_nanos=verified,
                note="Monthly estimates and savings measured over billing windows are different measures.")
