"""Putting back records that a bad save removed, without touching anything written since.

A shrink is a pair of saved copies: the last good one and the one that lost records. Its victims are the records the good copy held
and the bad copy did not. Records a person deleted on purpose before the shrink are not in the good copy, and nobody could delete a
victim afterwards because it was gone, so only the lost records come back.

Victims go into the current state like this:
  * a record whose key is free goes back as it was;
  * a record already there (a person made it again) is left as it is now;
  * a record with a counted id that a newer record took goes back under a new id, and records naming it follow.
"""
from __future__ import annotations

import json
import sqlite3

from . import records


def victims(good: sqlite3.Connection, bad: sqlite3.Connection, tables=records.RECORDS) -> dict[str, list[dict]]:
    have_good, have_bad = records.present(good), records.present(bad)
    lost = {}
    for table in tables:
        if table not in have_good:
            continue
        before = records.rows(good, table)
        after = records.rows(bad, table) if table in have_bad else {}
        gone = [row for key, row in before.items() if key not in after]
        if gone:
            lost[table] = gone
    return lost


def _same(a: dict, b: dict, skip=()) -> bool:
    return all(a.get(k) == b.get(k) for k in set(a) | set(b) if k not in skip)


def _order(conn, tables):
    """Parents before the records that point at them (foreign keys and REFERENCES)."""
    needs = {t: {r[2] for r in conn.execute(f"PRAGMA foreign_key_list({t})")} | {p for (c, _), p in records.REFERENCES.items() if c == t}
             for t in tables}
    done: list[str] = []
    def visit(t, path=()):
        if t in done or t in path:
            return
        for parent in sorted(needs.get(t, ())):
            if parent in needs:
                visit(parent, path + (t,))
        done.append(t)
    for t in sorted(tables):
        visit(t)
    return done


def merge(target, found: list[dict[str, list[dict]]], apply: bool) -> dict:
    """Put the victims of each shrink back into the target. ``found`` is newest shrink first: a record lost twice comes back as it
    was last seen. With apply=False nothing is written and the report says what would happen."""
    report: dict[str, dict] = {}
    plan: list[tuple[str, dict]] = []
    remap: dict[str, dict] = {}
    queued: dict[str, set] = {}
    have = records.present(target)
    combined: dict[str, list[dict]] = {}
    for lost in found:
        for table, rows in lost.items():
            combined.setdefault(table, []).extend(rows)
    for table in _order(target, [t for t in combined if t in have]):
        if table not in have:
            continue
        keys = records.primary_key(target, table)
        counted = records.counted(target, table)
        current = records.rows(target, table)
        entry = report.setdefault(table, {"back": 0, "new_id": 0, "already_there": 0, "examples": []})
        seen = queued.setdefault(table, set())
        for row in combined[table]:
            row = dict(row)
            key = records.sort_key([row[k] for k in keys] if keys else [row])
            if key in seen:
                continue  # an older shrink lost the same record: the newest copy of it wins
            seen.add(key)
            if key in current:
                if counted and not _same(current[key], row, skip=keys) and not any(_same(r, row, skip=keys) for r in current.values()):
                    entry["new_id"] += 1
                    plan.append((table, row | {"__new_id__": True}))
                else:
                    entry["already_there"] += 1
                continue
            if counted and any(_same(r, row, skip=keys) for r in current.values()):
                entry["already_there"] += 1
                continue
            entry["back"] += 1
            plan.append((table, row))
            if len(entry["examples"]) < 5:
                entry["examples"].append(_label(row))
    report = {t: v for t, v in report.items() if v["back"] or v["new_id"] or v["already_there"]}
    if not apply:
        return {"applied": False, "tables": report}
    from .store import transaction
    skipped: dict[str, int] = {}
    order = {t: i for i, t in enumerate(dict.fromkeys(t for t, _ in plan))}
    # Records keeping their id go in before those given a new one: a new id must never take an id another lost record still needs.
    plan.sort(key=lambda item: (order[item[0]], bool(item[1].get("__new_id__"))))
    with transaction(target):
        for n, (table, row) in enumerate(plan):
            fresh = row.pop("__new_id__", False)
            keys = records.primary_key(target, table)
            for (child, column), parent in records.REFERENCES.items():
                if child == table and column in row and str(row[column]) in remap.get(parent, {}):
                    old = row[column]
                    row[column] = remap[parent][str(old)] if isinstance(old, int) else str(remap[parent][str(old)])
            old = row.pop(keys[0]) if fresh else None
            target.execute(f"SAVEPOINT r{n}")
            try:  # one record that no longer fits (a constraint changed since) is skipped and counted, never the whole recovery
                cursor = target.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
            except sqlite3.IntegrityError:
                target.execute(f"ROLLBACK TO r{n}")
                skipped[table] = skipped.get(table, 0) + 1
            else:
                if fresh and cursor.rowcount == 1:
                    remap.setdefault(table, {})[str(old)] = cursor.lastrowid
                elif cursor.rowcount == 0:
                    skipped[table] = skipped.get(table, 0) + 1
            target.execute(f"RELEASE r{n}")
    return {"applied": True, "tables": report, "renumbered": {t: len(m) for t, m in remap.items()}, "skipped": skipped}


def _label(row: dict) -> str:
    for name in ("title", "name", "recommendation_id", "rule_key", "id", "key"):
        if row.get(name) not in (None, ""):
            return str(row[name])[:80]
    return json.dumps(row, default=str)[:80]
