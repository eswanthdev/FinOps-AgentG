"""Credit for developers: what a pull request avoided and fixed, and what that is worth a month at list price.

CostLens remembers the breaches it flagged on a pull request. A flagged breach that a later push removes was avoided. A breach
that was already on the base branch and that the pull request removes was fixed. The saving is the drop in the monthly list price
of that resource, counted once for each resource, however many policies it broke. It is an estimate from the code, never a figure
from the bill: measured savings are in the Govern ledger and the two are never added together. Credit counts once the pull
request is merged.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

MAX_FLAGGED, MAX_PULLS = 200, 50


def worked_out(found: dict, flagged_before: dict) -> dict:
    """What this pull request has avoided and fixed so far. flagged_before: what earlier checks of it flagged, by resource and policy."""
    flagged = dict(flagged_before)
    for b in found["new_breaches"]:
        key = b["place"] + "|" + b["key"]
        if key not in flagged and len(flagged) < MAX_FLAGGED:
            flagged[key] = {"id": b["id"], "text": b["text"], "place": b["place"], "nanos": b["nanos"]}  # its price when it was first flagged
    now, breaching, saved = found["head_costs"], set(found["head_breaches"]), {}
    avoided = [f for key, f in flagged.items() if key not in breaching]

    def drop(place, before, after):
        if before is not None and after is not None and before > after:
            saved[place] = max(saved.get(place, 0), before - after)  # one resource counts once

    for f in avoided:
        drop(f["place"], f["nanos"], now[f["place"]] if f["place"] in now else 0)
    for f in found["fixed"]:
        drop(f["place"], f["before"], f["after"])
    return {"flagged": flagged, "avoided": [{"id": f["id"], "text": f["text"]} for f in avoided], "fixed": len(found["fixed"]), "saved_nanos": sum(saved.values())}


def record(conn, repository: str, number: int, author: str, found: dict, now: datetime | None = None) -> dict:
    """Keep the result of one check of a pull request, and return its credit so far."""
    moment = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    row = conn.execute("SELECT flagged, author FROM code_pulls WHERE repository = ? AND number = ?", (repository, number)).fetchone()
    credit = worked_out(found, json.loads(row["flagged"]) if row else {})
    conn.execute("""INSERT INTO code_pulls(repository, number, author, state, first_at, last_at, result, new_breaches, avoided, fixed, saved_nanos, cost_nanos, flagged)
                    VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(repository, number) DO UPDATE SET author = excluded.author, last_at = excluded.last_at, result = excluded.result, new_breaches = excluded.new_breaches,
                    avoided = excluded.avoided, fixed = excluded.fixed, saved_nanos = excluded.saved_nanos, cost_nanos = excluded.cost_nanos, flagged = excluded.flagged,
                    state = CASE WHEN code_pulls.state = 'merged' THEN 'merged' ELSE 'open' END""",
                 (repository, number, author or (row["author"] if row else ""), moment, moment, found["result"], len(found["new_breaches"]), len(credit["avoided"]), credit["fixed"],
                  credit["saved_nanos"], found["cost"]["nanos"] if found["priced"] else None, json.dumps(credit["flagged"], sort_keys=True)))
    return credit


def close(conn, repository: str, number: int, merged: bool, now: datetime | None = None) -> bool:
    """Mark a checked pull request as merged or closed. A pull request CostLens never checked is not recorded."""
    moment = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return conn.execute("UPDATE code_pulls SET state = ?, last_at = ? WHERE repository = ? AND number = ? AND state != 'merged'",
                        ("merged" if merged else "closed", moment, repository, number)).rowcount == 1


def view(conn, money) -> dict:
    """Each developer's credit from merged pull requests, and the latest pull requests with where they stand."""
    people, pulls = {}, []
    for r in conn.execute("SELECT * FROM code_pulls ORDER BY last_at DESC, repository, number"):
        name = r["author"] or "not named"
        one = people.setdefault(name, {"developer": name, "merged": 0, "open": 0, "avoided": 0, "fixed": 0, "saved_nanos": 0})
        if r["state"] == "merged":
            one["merged"] += 1
            one["avoided"] += r["avoided"]
            one["fixed"] += r["fixed"]
            one["saved_nanos"] += r["saved_nanos"]
        elif r["state"] == "open":
            one["open"] += 1
        if len(pulls) < MAX_PULLS:
            pulls.append({"repository": r["repository"], "number": r["number"], "developer": name, "state": r["state"], "result": r["result"], "new_breaches": r["new_breaches"],
                          "avoided": r["avoided"], "fixed": r["fixed"], "saved_display": money(r["saved_nanos"]) if r["saved_nanos"] else None,
                          "cost_display": None if r["cost_nanos"] is None else ("+" if r["cost_nanos"] > 0 else "-" if r["cost_nanos"] < 0 else "") + money(abs(r["cost_nanos"])), "last_at": r["last_at"]})
    developers = sorted(people.values(), key=lambda d: (-d["saved_nanos"], -(d["avoided"] + d["fixed"]), -d["merged"], d["developer"]))
    for d in developers:
        d["saved_display"] = money(d["saved_nanos"])
    total = sum(d["saved_nanos"] for d in developers)
    return {"developers": developers, "pulls": pulls, "saved_display": money(total), "saved_nanos": total, "merged": sum(d["merged"] for d in developers), "open": sum(d["open"] for d in developers)}
