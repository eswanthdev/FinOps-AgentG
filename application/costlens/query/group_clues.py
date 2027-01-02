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

LIMITS = {"name": 100, "tag": 100, "account": 40, "group": 40}
CENT = 10_000_000  # a clue worth less than a cent in 30 days is noise
MAX_GROUPS, MAX_TAG_KEYS, WHY = 25, 8, 200
# Words that say what kind of thing a resource is, not whose it is.
STOP = frozenset("""arn aws amazon the and for instance instances volume volumes vol snapshot snapshots snap eni nat natgateway gateway loadbalancer
targetgroup app net cluster clusters service services task tasks function functions table tables bucket buckets key keys alias log logs group groups stream
streams rds ebs elb alb nlb lambda ecs eks default internal public private main node nodes pod pods queue topic secret secrets stack role
distribution endpoint vpc subnet workgroup domain repository image images job jobs crawler database runtime elastic network interface
inference profile eipalloc mrk restapis stages listener rule rules certificate identity user users assumed session layer version""".split())


# Words for an environment, a place or an age: they say where or when, not whose.
ENV = frozenset("""prod production prd dev development stage staging stg test testing tst qa uat sandbox demo poc tmp temp new old backup bkp live
east west north south central global primary secondary replica blue green canary team""".split())
SKIP = STOP | ENV
# Azure resource IDs: /subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.<namespace>/<type>/<name>. These words say where, not whose.
AZURE_SKIP = frozenset("""subscriptions resourcegroups providers microsoft compute network storage web serverfarms sites virtualmachines disks snapshots
publicipaddresses networkinterfaces networksecuritygroups virtualnetworks storageaccounts cognitiveservices accounts searchservices containerregistry
registries insights components operationalinsights workspaces keyvault vaults sql servers databases documentdb databaseaccounts cache redis containerapps
managedenvironments containerservice managedclusters recoveryservices dbforpostgresql dbformysql flexibleservers loadbalancers applicationgateways
natgateways bastionhosts machinelearningservices search""".split())
# Tag keys, most telling first: what the resource is part of, then who owns it. A stack can hold several applications.
APP_KEYS = frozenset("app application appname name project product service servicename system component workload".split())
TEAM_KEYS = frozenset("team owner squad department dept businessunit costcenter tenant customer".split())
STACK_KEYS = frozenset("stackname cloudformationstackname".split())
kind_of = lambda key: re.sub(r"^(user|aws)[:_]|[^a-z0-9]", "", key.lower())


def athena_clues(backend, start: date, end: date) -> dict:
    """Cost and resource count per word in a resource name, per tag value and per account, biggest first. For Azure also per
    resource group, from the Azure cost export."""
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None, credits="exclude"))
    azure = getattr(backend, "source", "cur") == "azure"
    source, cost = ("azure", "cost") if azure else ("cur", "line_item_unblended_cost")
    if azure:
        where += f" AND currency = {virtual_tags.literal(backend.currency)}"
    d, keys = backend._dimension, list(backend.scope.tag_keys)[:MAX_TAG_KEYS]
    tags = "".join(f", {d('tag:' + k)} AS t{n}" for n, k in enumerate(keys)) + (f", {d('resource_group')} AS rg" if azure else "")
    by = ", ".join(str(n) for n in range(1, len(keys) + 3 + azure))
    text = "CAST('' AS VARCHAR)"
    skip = ", ".join(virtual_tags.literal(w) for w in sorted(SKIP | AZURE_SKIP if azure else SKIP))
    words = "regexp_split(lower(regexp_extract(resource, '[^:]+$')), '[^a-z0-9]+')"
    last = "regexp_split(lower(regexp_extract(resource, '[^:/]+$')), '[^a-z0-9]+')"  # after the last slash: the name itself, not the kind of resource before it
    parts = [f"SELECT 'name' AS kind, {text} AS k, t AS v, count(*) AS resources, SUM(n) AS n, max_by(resource, n) AS example, SUM(CASE WHEN first = t THEN n ELSE 0 END) AS lead FROM tok GROUP BY t",
             f"SELECT 'account', {text}, account, count(DISTINCT resource), SUM(n), {text}, 0 FROM r WHERE coalesce(account, '') <> '' GROUP BY account"]
    parts += [f"SELECT 'tag', {virtual_tags.literal(k)}, lower(t{n}), count(DISTINCT resource), SUM(n), max_by(resource, n), 0 FROM r WHERE coalesce(t{n}, '') <> '' GROUP BY lower(t{n})"
              for n, k in enumerate(keys)]
    if azure:
        parts.append(f"SELECT 'group', {text}, rg, count(DISTINCT resource), SUM(n), max_by(resource, n), 0 FROM r WHERE coalesce(rg, '') <> '' GROUP BY rg")
    sql = (f"WITH r AS (SELECT coalesce({d('resource')}, '') AS resource, {d('account')} AS account{tags}, SUM({backend._nanos(cost)}) AS n "
           f"FROM {backend._table(source)} WHERE {where} GROUP BY {by}), "
           # the first word of the name itself that is not a kind of resource or an environment is most often the application
           f"tok AS (SELECT DISTINCT resource, n, t, element_at(filter({last}, x -> regexp_like(x, '^[a-z]{{3,40}}$') AND NOT contains(ARRAY[{skip}], x)), 1) AS first "
           f"FROM r CROSS JOIN UNNEST({words}) AS x(t) WHERE resource <> '' AND regexp_like(t, '^[a-z]{{3,40}}$') AND t NOT IN ({skip})), "
           f"c AS ({' UNION ALL '.join(parts)}) "
           "SELECT kind, k, v, CAST(resources AS VARCHAR) AS resources, CAST(n AS VARCHAR) AS n, example, CAST(lead AS VARCHAR) AS lead FROM "
           "(SELECT c.*, row_number() OVER (PARTITION BY kind ORDER BY n DESC, v) AS place FROM c) y "
           f"WHERE n > 0 AND place <= CASE kind WHEN 'name' THEN {LIMITS['name']} WHEN 'tag' THEN {LIMITS['tag']} WHEN 'group' THEN {LIMITS['group']} ELSE {LIMITS['account']} END ORDER BY kind, n DESC, v")
    rows, _ = backend._execute(source, sql, params)
    found = clues(rows, AZURE_SKIP if azure else frozenset())
    if azure:  # names keep their case: a resource group rule compares in lower case anyway
        found["groups"] = [{"value": (r["v"] or "").strip(), "resources": int(r["resources"]), "nanos": int(r["n"])} for r in rows
                           if r["kind"] == "group" and (r["v"] or "").strip() and int(r["n"]) >= CENT][:LIMITS["group"]]
    return found


def clues(rows, more_skip=frozenset()) -> dict:
    found = {"name": [], "tag": [], "account": []}
    for r in rows:
        kind, value = r["kind"], (r["v"] or "").strip()
        if kind not in found or not value or kind == "name" and (value in SKIP or value in more_skip) or len(found[kind]) >= LIMITS[kind] or int(r["n"]) < CENT:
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
    # The first rule that matches wins. So the most telling kind of clue goes first (an application tag before a name word, before
    # a team tag, before a stack that may hold several applications), and within one kind the narrowest: a small application keeps
    # its resources even when a broad clue of a bigger group also matches them.
    cost = {("resource", c["value"]): c["nanos"] for c in found["names"]} | {("account", c["value"]): c["nanos"] for c in found["accounts"]} | {("tag:" + c["key"], c["value"]): c["nanos"] for c in found["tags"]}

    def place(rule):
        field = rule["when"][0]["field"]
        kind = kind_of(field[4:]) if field.startswith("tag:") else ""
        return (0 if kind in APP_KEYS else 1 if field == "resource" else 3 if kind in STACK_KEYS else 2, sum(cost.get((field, v), 0) for v in rule["when"][0]["values"]))
    rules.sort(key=place)
    title = proposal.get("title") if isinstance(proposal.get("title"), str) and re.search(r"[A-Za-z0-9]", proposal.get("title") or "") else "Application"
    definition = virtual_tags.validate({"default": virtual_tags.DEFAULT, "rules": rules})
    first = next((part.strip() for part in re.split(r"[^A-Za-z0-9 ]+", title) if part.strip()), "Application")  # 'Application / Team' is Application
    return re.sub(r" +", " ", first)[:40], definition, groups


def resource_groups(found: dict) -> tuple[str, dict, list[dict]]:
    """Azure: one group per resource group with cost, biggest first. Azure keeps every resource in exactly one resource group."""
    groups, seen = [], set()
    for c in found.get("groups") or []:
        name = re.sub(r"[\x00-\x1f\x7f]", " ", c["value"]).strip()[:60]
        if not name or name.lower() in seen or len(groups) >= min(MAX_GROUPS, virtual_tags.MAX_RULES):
            continue
        seen.add(name.lower())
        groups.append({"name": name, "why": f"Resource group {name}: {c['resources']} resource{'' if c['resources'] == 1 else 's'} with cost.",
                       "rules": [{"value": name, "when": [{"field": "resource_group", "op": "is", "values": [c["value"][:200]]}]}]})
    if not groups:
        raise QueryError("No resource group has cost in the last 30 days.")
    return "Application", virtual_tags.validate({"default": virtual_tags.DEFAULT, "rules": [r for g in groups for r in g["rules"]]}), groups


def with_money(groups: list[dict], preview: dict) -> dict:
    """Each group's cost from the rule preview (first match wins), biggest first. Groups that match nothing are left out."""
    by: dict[str, int] = {}
    for r in preview["rules"]:
        by[r["value"]] = by.get(r["value"], 0) + r["nanos"]
    out = sorted(({**g, "nanos": by[g["name"]]} for g in groups if by.get(g["name"], 0) > 0), key=lambda g: -g["nanos"])
    return {"groups": out, "total": preview["total"], "rest": preview["total"] - sum(g["nanos"] for g in out)}


def summary(found: dict) -> str:
    return f"{len(found['names'])} name words, {len(found['tags'])} tag values, {len(found['accounts'])} accounts"


def plain(found: dict) -> dict:
    """A proposal without the AI model: one application per value of an application tag (or Name tag) and per leading word of
    resource names, with spellings that start the same way together (pay, payments). Team tags and stack names only join a group that exists,
    unless the bill has no application clue at all. Rougher than the model's; `build` checks it the same way."""
    groups: dict[str, dict] = {}

    def home(word):
        return next((k for k in groups if word == k or min(len(word), len(k)) >= 3 and (word.startswith(k) or k.startswith(word))), None)

    def place(word, kind, clue, new=True):
        key = home(word) or (word if new and len(groups) < MAX_GROUPS else None)
        if key:
            groups.setdefault(key, {"names": [], "tags": []})[kind].append(clue)

    def first(value):
        return next((w for w in re.split(r"[^a-z0-9]+", value) if re.fullmatch(r"[a-z]{3,40}", w) and w not in SKIP), None)

    def tags(keys, new=True):
        for c in found["tags"]:
            if kind_of(c["key"]) in keys and first(c["value"]):
                place(first(c["value"]), "tags", {"key": c["key"], "value": c["value"]}, new)
    tags(APP_KEYS)
    for c in sorted(found["names"], key=lambda c: -c.get("lead", 0)):
        if c.get("lead", 0) > 0 or home(c["value"]):
            place(c["value"], "names", c["value"])
    tags(TEAM_KEYS, new=not groups)  # a team tag joins the application with the same word; teams make groups only when nothing else does
    tags(STACK_KEYS, new=not groups)
    return {"title": "Application", "groups": [{"name": max([key, *g["names"]], key=len).capitalize(), "why": "Application and Name tags with this word, and resource names that start with it.", **g} for key, g in groups.items()]}


def revise(draft: dict, review) -> tuple[dict, dict]:
    """The draft after the model's check, and what changed. Only drops, merges and renames of groups that are in the draft count;
    anything else in the review is ignored, so a clue or a group can never be added this way."""
    if not isinstance(review, dict):
        raise QueryError("The review could not be read.")
    groups = {g["name"].lower(): {**g, "names": list(g.get("names") or []), "tags": list(g.get("tags") or [])} for g in draft["groups"]}
    texts = lambda value: [x.strip().lower() for x in value if isinstance(x, str)] if isinstance(value, list) else []
    items = lambda key: [x for x in review.get(key) or [] if isinstance(x, dict)] if isinstance(review.get(key) or [], list) else []
    done = {"dropped": [], "merged": [], "renamed": []}
    for name in texts(review.get("drop")):
        if name in groups and len(groups) > 1:
            done["dropped"].append(groups.pop(name)["name"])
    for m in items("merge"):
        into = m["into"].strip().lower() if isinstance(m.get("into"), str) else ""
        for name in texts(m.get("from")):
            if into in groups and name in groups and name != into:
                gone = groups.pop(name)
                groups[into]["names"] += gone["names"]
                groups[into]["tags"] += gone["tags"]
                done["merged"].append(gone["name"])
    for r in items("rename"):
        old, new = (r["from"].strip().lower(), re.sub(r"[\x00-\x1f\x7f]", " ", r["to"]).strip()[:60]) if isinstance(r.get("from"), str) and isinstance(r.get("to"), str) else ("", "")
        if old in groups and re.search(r"[A-Za-z0-9]", new) and new.lower() not in ("other", "unallocated") and (new.lower() == old or new.lower() not in groups):
            if groups[old]["name"] != new:
                done["renamed"].append(new)
            groups[new.lower()] = {**groups.pop(old), "name": new}
    return {"title": draft.get("title", "Application"), "groups": list(groups.values())}, done
