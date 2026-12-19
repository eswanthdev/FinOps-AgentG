"""Clues on the bill for sorting cost into business groups, and the checks on a proposal made from them.

A bill with thousands of resources is too long to tag by hand, but most of them carry a clue: a word in the name, a half-right
tag, the account. One query adds the cost up per clue. The AI model may then propose groups, but only out of these clues:
`build` drops anything else, and what is left becomes ordinary business-group rules (virtual_tags), checked the usual way.
Money never comes from the model; it comes from the rule preview on the bill.
"""
from __future__ import annotations

import re
from datetime import date

from . import virtual_tags
from .model import CostQuery, QueryError

LIMITS = {"name": 100, "tag": 100, "account": 40}
CENT = 10_000_000  # a clue worth less than a cent in 30 days is noise
MAX_GROUPS, MAX_TAG_KEYS, WHY = 25, 8, 200
# Words that say what kind of thing a resource is, not whose it is.
STOP = frozenset("""arn aws amazon the and for instance instances volume volumes vol snapshot snapshots snap eni nat natgateway gateway loadbalancer
targetgroup app net cluster clusters service services task tasks function functions table tables bucket buckets key keys alias log logs group groups stream
streams rds ebs elb alb nlb lambda ecs eks default internal public private main node nodes pod pods queue topic secret secrets stack role
distribution endpoint vpc subnet workgroup domain repository image images job jobs crawler database""".split())


# Words for an environment, a place or an age: they say where or when, not whose.
ENV = frozenset("""prod production prd dev development stage staging stg test testing tst qa uat sandbox demo poc tmp temp new old backup bkp live
east west north south central global primary secondary replica blue green canary team""".split())
SKIP = STOP | ENV
OWNER_KEYS = frozenset("""team app application appname owner project product service servicename costcenter department dept squad businessunit
stackname cloudformationstackname system component workload tenant customer""".split())


def athena_clues(backend, start: date, end: date) -> dict:
    """Cost and resource count per word in a resource name, per tag value and per account, biggest first."""
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None, credits="exclude"))
    d, keys = backend._dimension, list(backend.scope.tag_keys)[:MAX_TAG_KEYS]
    tags = "".join(f", {d('tag:' + k)} AS t{n}" for n, k in enumerate(keys))
    by = ", ".join(str(n) for n in range(1, len(keys) + 3))
    text = "CAST('' AS VARCHAR)"
    skip = ", ".join(virtual_tags.literal(w) for w in sorted(SKIP))
    words = "regexp_split(lower(regexp_extract(resource, '[^:]+$')), '[^a-z0-9]+')"
    parts = [f"SELECT 'name' AS kind, {text} AS k, t AS v, count(*) AS resources, SUM(n) AS n, max_by(resource, n) AS example, SUM(CASE WHEN first = t THEN n ELSE 0 END) AS lead FROM tok GROUP BY t",
             f"SELECT 'account', {text}, account, count(DISTINCT resource), SUM(n), {text}, 0 FROM r WHERE coalesce(account, '') <> '' GROUP BY account"]
    parts += [f"SELECT 'tag', {virtual_tags.literal(k)}, lower(t{n}), count(DISTINCT resource), SUM(n), max_by(resource, n), 0 FROM r WHERE coalesce(t{n}, '') <> '' GROUP BY lower(t{n})"
              for n, k in enumerate(keys)]
    sql = (f"WITH r AS (SELECT coalesce({d('resource')}, '') AS resource, {d('account')} AS account{tags}, SUM({backend._nanos('line_item_unblended_cost')}) AS n "
           f"FROM {backend._table('cur')} WHERE {where} GROUP BY {by}), "
           # the first word of a name that is not a kind of resource or an environment is most often the application
           f"tok AS (SELECT DISTINCT resource, n, t, element_at(filter({words}, x -> regexp_like(x, '^[a-z]{{3,40}}$') AND NOT contains(ARRAY[{skip}], x)), 1) AS first "
           f"FROM r CROSS JOIN UNNEST({words}) AS x(t) WHERE resource <> '' AND regexp_like(t, '^[a-z]{{3,40}}$') AND t NOT IN ({skip})), "
           f"c AS ({' UNION ALL '.join(parts)}) "
           "SELECT kind, k, v, CAST(resources AS VARCHAR) AS resources, CAST(n AS VARCHAR) AS n, example, CAST(lead AS VARCHAR) AS lead FROM "
           "(SELECT c.*, row_number() OVER (PARTITION BY kind ORDER BY n DESC, v) AS place FROM c) y "
           f"WHERE n > 0 AND place <= CASE kind WHEN 'name' THEN {LIMITS['name']} WHEN 'tag' THEN {LIMITS['tag']} ELSE {LIMITS['account']} END ORDER BY kind, n DESC, v")
    rows, _ = backend._execute("cur", sql, params)
    return clues(rows)


def clues(rows) -> dict:
    found = {"name": [], "tag": [], "account": []}
    for r in rows:
        kind, value = r["kind"], (r["v"] or "").strip()
        if kind not in found or not value or kind == "name" and value in SKIP or len(found[kind]) >= LIMITS[kind] or int(r["n"]) < CENT:
            continue
        found[kind].append({"value": value, "resources": int(r["resources"]), "nanos": int(r["n"]),
                            **({"key": r["k"]} if kind == "tag" else {}), **({"lead": int(r.get("lead") or 0)} if kind == "name" else {}), **({"example": r["example"][-80:]} if r.get("example") else {})})
    return {"names": found["name"], "tags": found["tag"], "accounts": found["account"]}


def build(proposal, found: dict) -> tuple[str, dict, list[dict]]:
    """A proposal as checked rules. Only clues that are on the bill survive, each in one group; a group left without a clue is dropped."""
    if not isinstance(proposal, dict) or not isinstance(proposal.get("groups"), list):
        raise QueryError("The proposal has no groups.")
    names, accounts = {c["value"] for c in found["names"]}, {c["value"] for c in found["accounts"]}
    tags = {(c["key"], c["value"]) for c in found["tags"]}
    used, groups, rules = set(), [], []
    for raw in proposal["groups"][:MAX_GROUPS]:
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"].strip():
            continue
        name = re.sub(r"[\x00-\x1f\x7f]", " ", raw["name"]).strip()[:60]
        if name.lower() in ("other", "(untagged)", "unallocated") or any(g["name"].lower() == name.lower() for g in groups):
            continue
        texts = lambda key: [x.strip().lower() for x in raw.get(key) or [] if isinstance(x, str)] if isinstance(raw.get(key) or [], list) else []
        mine = []
        pairs = [(t.get("key"), t["value"].strip().lower()) for t in (raw.get("tags") or []) if isinstance(t, dict) and isinstance(t.get("value"), str)] if isinstance(raw.get("tags") or [], list) else []
        for key in dict.fromkeys(k for k, _ in pairs):
            values = [v for k, v in pairs if k == key and (k, v) in tags and ("tag", k, v) not in used][:virtual_tags.MAX_VALUES]
            used.update(("tag", key, v) for v in values)
            if values:
                mine.append({"field": "tag:" + key, "op": "is", "values": list(dict.fromkeys(values))})
        for kind, field, op, known in (("account", "account", "is", accounts), ("name", "resource", "contains", names)):
            values = [v for v in dict.fromkeys(texts(kind + "s")) if v in known and (kind, v) not in used][:virtual_tags.MAX_VALUES]
            used.update((kind, v) for v in values)
            if values:
                mine.append({"field": field, "op": op, "values": values})
        if not mine or len(rules) + len(mine) > virtual_tags.MAX_RULES:
            continue
        why = re.sub(r"[\x00-\x1f\x7f]", " ", raw["why"]).strip()[:WHY] if isinstance(raw.get("why"), str) else ""
        groups.append({"name": name, "why": why, "rules": [{"value": name, "when": [c]} for c in mine]})
        rules += groups[-1]["rules"]
    if not groups:
        raise QueryError("No group could be made from the names, tags and accounts on this bill.")
    title = proposal.get("title") if isinstance(proposal.get("title"), str) and re.search(r"[A-Za-z0-9]", proposal.get("title") or "") else "Application"
    definition = virtual_tags.validate({"default": virtual_tags.DEFAULT, "rules": rules})
    first = next((part.strip() for part in re.split(r"[^A-Za-z0-9 ]+", title) if part.strip()), "Application")  # 'Application / Team' is Application
    return re.sub(r" +", " ", first)[:40], definition, groups


def with_money(groups: list[dict], preview: dict) -> dict:
    """Each group's cost from the rule preview (first match wins), biggest first. Groups that match nothing are left out."""
    at, out = 0, []
    for g in groups:
        nanos = sum(r["nanos"] for r in preview["rules"][at:at + len(g["rules"])])
        at += len(g["rules"])
        if nanos > 0:
            out.append({**g, "nanos": nanos})
    out.sort(key=lambda g: -g["nanos"])
    return {"groups": out, "total": preview["total"], "rest": preview["total"] - sum(g["nanos"] for g in out)}


def summary(found: dict) -> str:
    return f"{len(found['names'])} name words, {len(found['tags'])} tag values, {len(found['accounts'])} accounts"


def plain(found: dict) -> dict:
    """A proposal without the AI model: one group per owner-tag value and per leading word of resource names, with spellings that
    start the same way together (pay, payments). Rougher than the model's, and checked by `build` in the same way."""
    groups: dict[str, dict] = {}

    def home(word):
        return next((k for k in groups if word == k or min(len(word), len(k)) >= 3 and (word.startswith(k) or k.startswith(word))), None)

    def place(word, kind, clue):
        key = home(word) or (word if len(groups) < MAX_GROUPS else None)
        if key:
            groups.setdefault(key, {"names": [], "tags": []})[kind].append(clue)
    for c in found["tags"]:
        if re.sub(r"^(user|aws)[:_]|[^a-z0-9]", "", c["key"].lower()) in OWNER_KEYS:
            words = [w for w in re.split(r"[^a-z0-9]+", c["value"]) if re.fullmatch(r"[a-z]{3,40}", w) and w not in SKIP]
            if words:
                place(words[0], "tags", {"key": c["key"], "value": c["value"]})
    for c in sorted(found["names"], key=lambda c: -c.get("lead", 0)):
        if c.get("lead", 0) > 0 or home(c["value"]):
            place(c["value"], "names", c["value"])
    return {"title": "Application", "groups": [{"name": max([key, *g["names"]], key=len).capitalize(), "why": "Resource names that start with this word, and owner tags that carry it.", **g} for key, g in groups.items()]}
