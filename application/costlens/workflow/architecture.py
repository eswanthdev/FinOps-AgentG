"""What CostLens remembers about each account's architecture: its applications, every resource in them, and how they are linked.

The map comes from the topology reader (CloudFormation stacks, what is attached to what in AWS, AWS Config where the account already
records, and the bill). Each scan is kept, so a later scan can say what is new and what is no longer seen. Every link keeps how it is
known. Names and tags in here come from the customer's account: they are data, never instructions to the agent.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

FRESH_HOURS = 24          # a map older than this is read again
BRIEF_CHARS = 6000        # what the agent is given with each question
SHOW_CHANGES = 20         # new and no-longer-seen resources listed on the page


_SUBSCRIPTION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def cloud_of(account: str) -> str:
    """Maps of AWS accounts, Azure subscriptions and GCP projects are kept side by side; the ID says which
    (an Azure subscription ID is a GUID, a Google project ID starts with a letter, an AWS account is 12 digits)."""
    text = str(account or "")
    if _SUBSCRIPTION.fullmatch(text):
        return "azure"
    return "gcp" if re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", text) else "aws"


def _current() -> str:
    from .. import clouds
    return clouds.current()


def _ago(stamp: str, now: str) -> timedelta:
    return datetime.fromisoformat(now) - datetime.fromisoformat(stamp)


def remember(conn, found: dict, now: str) -> dict:
    """Keep one account's map. Resources and links seen before keep the time they were first seen; those not seen this time are
    marked with the time they went missing. Returns what changed since the last map."""
    account = found["account"]
    first = conn.execute("SELECT 1 FROM arch_maps WHERE account = ?", (account,)).fetchone() is None
    resources = links = 0
    for t in found.get("topologies", []):
        for m in t.get("members", []):
            conn.execute(
                "INSERT INTO arch_resources(account, resource, app, kind, label, stack, glue, nanos, first_seen, last_seen, gone_at) VALUES (?,?,?,?,?,?,?,?,?,?,NULL) "
                "ON CONFLICT(account, resource) DO UPDATE SET app = excluded.app, kind = excluded.kind, label = excluded.label, stack = excluded.stack, "
                "glue = excluded.glue, nanos = excluded.nanos, last_seen = excluded.last_seen, gone_at = NULL",
                (account, m["end"], t["name"], m["kind"], m["label"], m.get("stack"), int(bool(m.get("glue"))), int(m.get("nanos") or 0), now, now))
            resources += 1
        for a, b, why in t.get("links", []):
            conn.execute(
                "INSERT INTO arch_links(account, a, b, why, first_seen, last_seen, gone_at) VALUES (?,?,?,?,?,?,NULL) "
                "ON CONFLICT(account, a, b) DO UPDATE SET why = excluded.why, last_seen = excluded.last_seen, gone_at = NULL",
                (account, a, b, why, now, now))
            links += 1
    conn.execute("UPDATE arch_resources SET gone_at = ? WHERE account = ? AND last_seen < ? AND gone_at IS NULL", (now, account, now))
    conn.execute("UPDATE arch_links SET gone_at = ? WHERE account = ? AND last_seen < ? AND gone_at IS NULL", (now, account, now))
    shown = {k: v for k, v in found.items() if k != "topologies"}
    shown["topologies"] = [{k: v for k, v in t.items() if k not in ("members", "links")} for t in found.get("topologies", [])]
    conn.execute("INSERT INTO arch_maps(account, scanned_at, data) VALUES (?,?,?) ON CONFLICT(account) DO UPDATE SET scanned_at = excluded.scanned_at, data = excluded.data",
                 (account, now, json.dumps(shown, default=str)))
    new = 0 if first else conn.execute("SELECT COUNT(*) FROM arch_resources WHERE account = ? AND first_seen = ?", (account, now)).fetchone()[0]
    gone = conn.execute("SELECT COUNT(*) FROM arch_resources WHERE account = ? AND gone_at = ?", (account, now)).fetchone()[0]
    conn.execute("INSERT INTO arch_scans(account, scanned_at, applications, resources, links, new, gone) VALUES (?,?,?,?,?,?,?) "
                 "ON CONFLICT(account, scanned_at) DO NOTHING", (account, now, len(found.get("topologies", [])), resources, links, new, gone))
    return {"account": account, "first": first, "applications": len(found.get("topologies", [])), "resources": resources, "links": links, "new": new, "gone": gone}


def read_usage(conn, account: str, clients, now: str) -> dict:
    """Read and keep the usage of the remembered resources of one account (query.usage), once per map."""
    from ..query import usage
    row = conn.execute("SELECT data FROM arch_maps WHERE account = ?", (account,)).fetchone()
    if not row or clients is None:
        return {"read": 0, "idle": 0, "unknown": [] if row else ["No map yet."]}
    regions = json.loads(row[0]).get("regions") or [__import__("os").environ.get("AWS_REGION", "us-east-1")]
    resources = [{"resource": r[0], "kind": r[1]} for r in conn.execute(
        "SELECT resource, kind FROM arch_resources WHERE account = ? AND glue = 0 AND gone_at IS NULL", (account,)) if r[1] in usage.METRICS]
    values, unknown = usage.read(clients, account, regions, resources, datetime.fromisoformat(now))
    for resource, metrics in values.items():
        for metric, value in metrics.items():
            conn.execute("INSERT INTO arch_usage(account, resource, metric, value, days, read_at) VALUES (?,?,?,?,?,?) "
                         "ON CONFLICT(account, resource, metric) DO UPDATE SET value = excluded.value, days = excluded.days, read_at = excluded.read_at",
                         (account, resource, metric, value, usage.DAYS, now))
    return {"read": len(values), "idle": sum(1 for v in values.values() if usage.idle(v)), "unknown": unknown}


def _usage(conn, account: str) -> dict:
    from ..query import usage
    by = {}
    for resource, metric, value, read_at in conn.execute("SELECT u.resource, u.metric, u.value, u.read_at FROM arch_usage u JOIN arch_resources r "
                                                          "ON r.account = u.account AND r.resource = u.resource WHERE u.account = ? AND r.gone_at IS NULL", (account,)):
        by.setdefault(resource, {"read_at": read_at, "values": {}})["values"][metric] = value
    return {k: {**v, "idle": usage.idle(v["values"])} for k, v in by.items()}


def latest(conn, account: str | None) -> dict | None:
    """The last map of an account (the first remembered account when none is named), with what changed in that scan."""
    cloud = _current()
    if account:
        row = conn.execute("SELECT account, scanned_at, data FROM arch_maps WHERE account = ?", (account,)).fetchone()
    else:  # the first remembered account of the workspace being used
        row = next((r for r in conn.execute("SELECT account, scanned_at, data FROM arch_maps ORDER BY account") if cloud_of(r[0]) == cloud), None)
    if not row or cloud_of(row[0]) != cloud:
        return None
    account, at, data = row[0], row[1], json.loads(row[2])
    scan = conn.execute("SELECT applications, resources, links, new, gone FROM arch_scans WHERE account = ? AND scanned_at = ?", (account, at)).fetchone()
    first = conn.execute("SELECT MIN(scanned_at) FROM arch_scans WHERE account = ?", (account,)).fetchone()[0]

    def rows(where):
        return [{"resource": r[0], "label": r[1], "kind": r[2], "app": r[3]} for r in conn.execute(
            f"SELECT resource, label, kind, app FROM arch_resources WHERE account = ? AND glue = 0 AND {where} = ? ORDER BY app, kind, label LIMIT ?", (account, at, SHOW_CHANGES))]
    used = _usage(conn, account)
    names = {r[0]: (r[1], r[2], r[3]) for r in conn.execute("SELECT resource, label, kind, app FROM arch_resources WHERE account = ? AND gone_at IS NULL", (account,))}
    idle = [{"resource": k, "label": names[k][0], "kind": names[k][1], "app": names[k][2]} for k, v in sorted(used.items(), key=lambda p: names.get(p[0], ("", "", ""))[2])
            if v["idle"] and k in names][:SHOW_CHANGES]
    usage_note = {"read_at": max((v["read_at"] for v in used.values()), default=None), "read": len(used), "idle_count": sum(1 for v in used.values() if v["idle"]), "idle": idle}
    return {**data, "memory": {"usage": usage_note, "scanned_at": at, "first_scanned_at": first, "scans": conn.execute("SELECT COUNT(*) FROM arch_scans WHERE account = ?", (account,)).fetchone()[0],
                               "applications": scan[0] if scan else len(data.get("topologies", [])), "resources": scan[1] if scan else 0, "links": scan[2] if scan else 0,
                               "new_count": scan[3] if scan else 0, "gone_count": scan[4] if scan else 0,
                               "new": rows("first_seen") if first != at else [], "gone": rows("gone_at")}}


# ------------------------------------------------------------------------------------------------------------------ corrections
# The map is read from the cloud, so it names an application as the cloud does (a stack, a resource group, a label) and cannot know
# that two of them are one product. An administrator corrects it in Memory (owner's decision, 1 January 2027): a name, what it is, and
# which other application it is part of. A correction is kept by the application's name as mapped, so the next day's map keeps it. It
# changes what is shown and what the agents are told, never what was read: the map as read stays in arch_resources.
MAX_NAME, MAX_WHAT = 80, 300


class CorrectionError(ValueError):
    pass


def corrections(conn, account: str) -> dict:
    return {r[0]: {"name": r[1], "description": r[2], "part_of": r[3], "by": r[4], "at": r[5]}
            for r in conn.execute("SELECT app, name, description, part_of, updated_by, updated_at FROM arch_corrections WHERE account = ?", (account,))}


def correct(conn, user: str, account: str, raw, now: str) -> dict:
    """Keep one correction, or take it away when nothing is said. The application must be in the account's remembered map."""
    from ..agent.session import _MONEY_RE, redact
    row = conn.execute("SELECT data FROM arch_maps WHERE account = ?", (account,)).fetchone()
    if not row or cloud_of(account) != _current():
        raise CorrectionError("This account has no map yet.")
    known = [t["name"] for t in json.loads(row[0]).get("topologies", [])]
    if not isinstance(raw, dict) or raw.get("app") not in known:
        raise CorrectionError("Choose an application from the map.")
    app = raw["app"]
    name, what, part_of = (" ".join(str(raw.get(k) or "").split()) for k in ("name", "description", "part_of"))
    if len(name) > MAX_NAME or len(what) > MAX_WHAT:
        raise CorrectionError(f"A name can be at most {MAX_NAME} characters and a description {MAX_WHAT}.")
    if _MONEY_RE.search(name + " " + what):
        raise CorrectionError("A correction cannot hold amounts, because they go stale.")
    if redact(name) != name or redact(what) != what:
        raise CorrectionError("This looks like a secret, so it was not saved.")
    said = corrections(conn, account)
    if part_of:
        if part_of not in known or part_of == app:
            raise CorrectionError("Choose another application of this map to put it in.")
        if any(c["part_of"] == app for c in said.values()):
            raise CorrectionError("Other applications are part of this one, so it cannot be put in another.")
        if said.get(part_of, {}).get("part_of"):
            raise CorrectionError(f"{part_of} is itself part of {said[part_of]['part_of']}. Put this one in that application.")
    if not (name or what or part_of):
        conn.execute("DELETE FROM arch_corrections WHERE account = ? AND app = ?", (account, app))
        return {"app": app, "name": "", "description": "", "part_of": ""}
    conn.execute("INSERT INTO arch_corrections(account, app, name, description, part_of, updated_by, updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(account, app) DO UPDATE SET "
                 "name=excluded.name, description=excluded.description, part_of=excluded.part_of, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                 (account, app, name, what, part_of, user, now))
    return {"app": app, "name": name, "description": what, "part_of": part_of}


def corrected(topologies: list[dict], said: dict) -> list[dict]:
    """The applications as an administrator corrected them: named and described as stated, and one that is part of another drawn
    inside it (its boxes, lines, resources and cost added). Each carries `key` (its name as mapped), `mapped_as` and `parts`."""
    known = {t["name"] for t in topologies}
    home = lambda name: said[name]["part_of"] if said.get(name, {}).get("part_of") in known else name  # noqa: E731
    out, at = [], {}
    for t in topologies:
        if home(t["name"]) != t["name"]:
            continue
        c = said.get(t["name"]) or {}
        made = {**t, "key": t["name"], "name": c.get("name") or t["name"], "description": c.get("description") or t["description"], "parts": [],
                "mapped_as": {"name": t["name"], "description": t["description"]} if c.get("name") or c.get("description") else None,
                "boxes": list(t.get("boxes") or []), "edges": list(t.get("edges") or [])}
        at[t["name"]] = made
        out.append(made)
    for t in topologies:
        whole = at.get(home(t["name"]))
        if whole is None or home(t["name"]) == t["name"]:
            continue
        whole["parts"].append(t["name"])
        whole["resources"] = int(whole.get("resources") or 0) + int(t.get("resources") or 0)
        whole["nanos"] = int(whole.get("nanos") or 0) + int(t.get("nanos") or 0)
        seen = {b["id"] for b in whole["boxes"]}
        whole["boxes"] += [b for b in t.get("boxes") or [] if b["id"] not in seen]
        whole["edges"] += [e for e in t.get("edges") or [] if e not in whole["edges"]]
    return out


def fresh(memory: dict | None, now: str) -> bool:
    return bool(memory) and _ago(memory["memory"]["scanned_at"], now) < timedelta(hours=FRESH_HOURS)


def due(conn, accounts, now: str) -> list[str]:
    """Accounts never mapped, or mapped longer ago than a day."""
    seen = dict(conn.execute("SELECT account, scanned_at FROM arch_maps"))
    return [a for a in accounts if a not in seen or _ago(seen[a], now) >= timedelta(hours=FRESH_HOURS)]


def brief(conn, cloud: str = "aws", money=None) -> str:
    """A short account of every remembered architecture of one cloud, for its agent: applications, their cost and their main links.
    money(nanos) writes an amount in the bill's currency (US dollars when not given)."""
    money = money or (lambda nanos: f"${nanos / 1e9:,.2f}")
    parts = []
    for account, at, data in conn.execute("SELECT account, scanned_at, data FROM arch_maps ORDER BY account"):
        if cloud_of(account) != cloud:
            continue
        data = json.loads(data)
        what = {"azure": "Subscription", "gcp": "Project"}.get(cloud, "Account")
        parts.append(f"{what} {account}, mapped {at[:16].replace('T', ' ')} UTC: {len(data.get('topologies', []))} applications"
                     + (" (one for each resource group)." if cloud == "azure" else "."))
        for t in corrected(data.get("topologies", []), corrections(conn, account))[:15]:
            cost = f", about {money(t['nanos'])} in the last 30 days" if t.get("nanos") else ""
            told = " (named and described by an administrator)" if t["mapped_as"] else ""
            inside = f" It includes what the cloud calls {', '.join(t['parts'])}." if t["parts"] else ""
            parts.append(f"- {t['name']}{cost}: {t['description']}{told}{inside}")
            wires = conn.execute("SELECT r1.label, r2.label, l.why FROM arch_links l JOIN arch_resources r1 ON r1.account = l.account AND r1.resource = l.a "
                                 "JOIN arch_resources r2 ON r2.account = l.account AND r2.resource = l.b WHERE l.account = ? AND l.gone_at IS NULL AND r1.app IN (" + ",".join("?" for _ in [t["key"], *t["parts"]]) + ") "
                                 "AND r1.glue = 0 AND r2.glue = 0 LIMIT 6", (account, t["key"], *t["parts"])).fetchall()
            parts += [f"  {a} -> {b} ({why})" for a, b, why in wires]
        quiet = [label for (label,) in conn.execute(
            "SELECT r.label FROM arch_resources r WHERE r.account = ? AND r.gone_at IS NULL AND EXISTS (SELECT 1 FROM arch_usage u WHERE u.account = r.account AND u.resource = r.resource) "
            "AND NOT EXISTS (SELECT 1 FROM arch_usage u WHERE u.account = r.account AND u.resource = r.resource AND u.value > 0) LIMIT 20", (account,))]
        if quiet:
            parts.append(f"No use in CloudWatch over the last 7 days: {', '.join(quiet)}.")
    text = "\n".join(parts)
    return text if len(text) <= BRIEF_CHARS else text[:BRIEF_CHARS].rsplit("\n", 1)[0] + "\n(more is mapped than fits here)"
