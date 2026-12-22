"""Which resources may belong to the same application, for a bill whose tags do not say.

Three kinds of evidence are put side by side, and none of them is a conclusion:
- how resources are attached to each other in AWS now (a disk to its server, a network card to what uses it, everything in one
  CloudFormation stack), read with the operator's read-only role;
- what was created together: the same person or role, through the same tool, within an hour, from the CloudTrail organisation trail;
- what the bill itself says: an application tag, a Name tag, a stack tag.
Resources that these join become a candidate group, with the evidence listed and a word for how sure it is: "very likely" when the
links in AWS and the trail agree, "likely" for links in AWS alone, "possibly" when the only evidence is being created together.
A person decides. A check that could not be made is listed as unknown and never counts as "not related".
"""
from __future__ import annotations

import logging
import json
import re
from datetime import date, datetime, timedelta

from . import virtual_tags
from .group_clues import APP_KEYS, SKIP, STACK_KEYS, kind_of
from .model import CostQuery

log = logging.getLogger("costlens.belonging")
MAX_RESOURCES, MAX_REGIONS, MAX_STACKS, MAX_TARGET_GROUPS, MAX_PARTS, GAP_MINUTES = 500, 6, 40, 20, 40, 60
MODEL_CALLS = ("InvokeModel", "InvokeModelWithResponseStream", "Converse", "ConverseStream")
# A stack resource of this type is on the bill under an ID that ends like this.
PLACED = {"AWS::Lambda::Function": "function:{}", "AWS::Logs::LogGroup": "log-group:{}", "AWS::DynamoDB::Table": "table/{}", "AWS::ECR::Repository": "repository/{}",
          "AWS::SQS::Queue": None, "AWS::SNS::Topic": None, "AWS::Athena::WorkGroup": "workgroup/{}", "AWS::Kinesis::Stream": "stream/{}", "AWS::SecretsManager::Secret": None,
          "AWS::ApiGateway::RestApi": "/restapis/{}", "AWS::CodeBuild::Project": "project/{}", "AWS::Glue::Crawler": "crawler/{}", "AWS::Events::Rule": "rule/{}"}


# ------------------------------------------------------------------ the bill
def athena_resources(backend, start: date, end: date) -> dict:
    """The resources with the most cost in the period, each with its account, Region, service and the tags that are on the bill."""
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None, credits="exclude"))
    d, keys = backend._dimension, list(backend.scope.tag_keys)[:8]
    tags = "".join(f", {d('tag:' + k)} AS t{n}" for n, k in enumerate(keys))
    by = ", ".join(str(n) for n in range(1, len(keys) + 5))
    sql = (f"WITH r AS (SELECT coalesce({d('resource')}, '') AS resource, {d('account')} AS account, {d('region')} AS region, {d('service')} AS service{tags}, "
           f"SUM({backend._nanos('line_item_unblended_cost')}) AS n FROM {backend._table('cur')} WHERE {where} GROUP BY {by}) "
           "SELECT y.*, CAST(n AS VARCHAR) AS nanos, CAST(total AS VARCHAR) AS all_cost FROM (SELECT r.*, SUM(n) OVER () AS total FROM r) y "
           f"WHERE resource <> '' AND n > 0 ORDER BY n DESC, resource LIMIT {min(MAX_RESOURCES, backend.scope.max_rows)}")
    rows, _ = backend._execute("cur", sql, params)
    found: dict[str, dict] = {}
    for r in rows:
        one = found.setdefault(r["resource"].lower(), {"resource": r["resource"], "account": r.get("account") or "", "region": r.get("region") or "", "service": r.get("service") or "", "nanos": 0, "tags": {}})
        one["nanos"] += int(r["nanos"])
        for n, k in enumerate(keys):
            if r.get(f"t{n}"):
                one["tags"].setdefault(k, r[f"t{n}"])
    return {"resources": list(found.values()), "total": int(rows[0]["all_cost"]) if rows else 0, "tag_keys": keys}


def model_callers(backend, start: date, end: date) -> list[dict]:
    """Which role called which AI model, from the trail: the model's cost belongs with whatever runs under that role."""
    backend._check("audit-trail")
    names = ", ".join(virtual_tags.literal(n) for n in MODEL_CALLS)
    days = [start.isoformat().replace("-", "/"), (end - timedelta(days=1)).isoformat().replace("-", "/")]
    sql = ("SELECT useridentity.sessioncontext.sessionissuer.username AS role, json_extract_scalar(requestparameters, '$.modelId') AS model, CAST(count(*) AS VARCHAR) AS calls "
           f"FROM {backend._table('audit-trail')} WHERE account IN ({', '.join(virtual_tags.literal(a) for a in backend.accounts)}) AND day BETWEEN {virtual_tags.literal(days[0])} AND {virtual_tags.literal(days[1])} "
           f"AND eventsource = 'bedrock.amazonaws.com' AND eventname IN ({names}) AND errorcode IS NULL GROUP BY 1, 2 ORDER BY count(*) DESC LIMIT 50")
    rows, _ = backend._execute(("audit-trail",), sql, [])
    return [{"role": r["role"], "model": r["model"], "calls": int(r["calls"])} for r in rows if r.get("role") and r.get("model")]


# ------------------------------------------------------------------ what is attached to what, in AWS now
def aws_links(clients, account: str, regions: list[str]) -> dict:
    """Links between resources, read now with the read-only role. Each link is (one end, other end, why); an end is an ID or the end
    of an ID as the bill writes it. A call that fails is named in `unknown` and the rest goes on."""
    links, stacks, names, roles, unknown, laid, config = [], {}, {}, {}, [], {}, {}

    def each(service, region, operation, key, what, **arguments):
        try:
            client, out = clients(service, account, region), []
            for n, page in enumerate(client.get_paginator(operation).paginate(**arguments)):
                out += page.get(key, [])
                if n >= 9 or len(out) >= 2000:
                    break
            return out
        except Exception as exc:  # noqa: BLE001 - one unreadable list must not hide the others
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") if isinstance(getattr(exc, "response", None), dict) else type(exc).__name__
            log.warning("belonging %s.%s in %s: %s", service, operation, region, code)
            unknown.append(f"Could not read {what} in {region}{' (' + code + ')' if code else ''}.")
            return []

    tag = lambda tags, key: next((t.get("Value") for t in tags or [] if t.get("Key") == key), None)
    for region in regions[:MAX_REGIONS]:
        for reservation in each("ec2", region, "describe_instances", "Reservations", "servers"):
            for i in reservation.get("Instances", []):
                if tag(i.get("Tags"), "Name"):
                    names[i["InstanceId"]] = tag(i.get("Tags"), "Name")
                if tag(i.get("Tags"), "aws:cloudformation:stack-name"):
                    stacks.setdefault(tag(i.get("Tags"), "aws:cloudformation:stack-name"), []).append(i["InstanceId"])
        for v in each("ec2", region, "describe_volumes", "Volumes", "disks"):
            links += [(v["VolumeId"], a["InstanceId"], "disk attached to a server") for a in v.get("Attachments", []) if a.get("InstanceId")]
        for s in each("ec2", region, "describe_snapshots", "Snapshots", "snapshots", OwnerIds=["self"]):
            if s.get("VolumeId") and s["VolumeId"] != "vol-ffffffff":
                links.append((s["SnapshotId"], s["VolumeId"], "snapshot of a disk"))
            links += [(s["SnapshotId"], server, "snapshot taken from a server") for server in re.findall(r"\bi-[0-9a-f]{8,17}\b", s.get("Description") or "")[:1]]
        for e in each("ec2", region, "describe_network_interfaces", "NetworkInterfaces", "network cards"):
            eni, text = e["NetworkInterfaceId"], e.get("Description") or ""
            if (e.get("Attachment") or {}).get("InstanceId"):
                links.append((eni, e["Attachment"]["InstanceId"], "network card of a server"))
            for pattern, end, why in ((r"^ELB ((?:app|net|gwy)/[\w-]+/[0-9a-f]+)", "loadbalancer/{}", "network card of a load balancer"), (r"^AWS Lambda VPC ENI-(.+)-[0-9a-f]{8}-", "function:{}", "network card of a function"),
                                      (r"NAT Gateway (nat-[0-9a-f]+)", "{}", "network card of a NAT gateway")):
                m = re.search(pattern, text)
                if m:
                    links.append((eni, end.format(m[1]), why))
            if (e.get("Association") or {}).get("AllocationId"):
                links.append((e["Association"]["AllocationId"], eni, "public address on a network card"))
        for a in _plain(clients, account, region, "ec2", "describe_addresses", "Addresses", "public addresses", unknown):
            for other in (a.get("InstanceId"), a.get("NetworkInterfaceId")):
                if other and a.get("AllocationId"):
                    links.append((a["AllocationId"], other, "public address in use"))
        for n in each("ec2", region, "describe_nat_gateways", "NatGateways", "NAT gateways"):
            for a in n.get("NatGatewayAddresses", []):
                links += [(n["NatGatewayId"], x, "part of a NAT gateway") for x in (a.get("AllocationId"), a.get("NetworkInterfaceId")) if x]
        balancers = {b["LoadBalancerArn"]: b for b in each("elbv2", region, "describe_load_balancers", "LoadBalancers", "load balancers")}
        for group in each("elbv2", region, "describe_target_groups", "TargetGroups", "load balancer targets")[:MAX_TARGET_GROUPS] if balancers else []:
            healths = _plain(clients, account, region, "elbv2", "describe_target_health", "TargetHealthDescriptions", "load balancer targets", unknown, TargetGroupArn=group["TargetGroupArn"])
            for arn in group.get("LoadBalancerArns", []):
                links += [(arn, h["Target"]["Id"], "load balancer and its targets") for h in healths if (h.get("Target") or {}).get("Id")]
        for f in each("lambda", region, "list_functions", "Functions", "functions"):
            name = f["FunctionName"]
            links.append((f"log-group:/aws/lambda/{name}", f"function:{name}", "function and its log"))
            if f.get("Role"):
                roles[f["Role"].rsplit("/", 1)[-1]] = f"function:{name}"
        for m in each("lambda", region, "list_event_source_mappings", "EventSourceMappings", "what starts functions"):
            if m.get("EventSourceArn") and m.get("FunctionArn"):
                links.append((m["EventSourceArn"], m["FunctionArn"].split(":", 5)[-1], "queue, stream or table that starts a function"))
        live = [s for s in each("cloudformation", region, "describe_stacks", "Stacks", "CloudFormation stacks") if not s.get("ParentId")][:MAX_STACKS]
        for stack in live:
            for r in each("cloudformation", region, "list_stack_resources", "StackResourceSummaries", f"the stack {stack['StackName']}", StackName=stack["StackName"]):
                pid, shape = r.get("PhysicalResourceId"), PLACED.get(r.get("ResourceType"), "")
                if pid and not r.get("ResourceStatus", "").startswith("DELETE"):
                    stacks.setdefault(stack["StackName"], []).append(shape.format(pid) if shape else pid)
                    laid.setdefault(stack["StackName"], {"region": region, "resources": []})["resources"].append(
                        {"logical": r.get("LogicalResourceId") or pid, "type": r.get("ResourceType") or "", "end": shape.format(pid) if shape else pid})
        config[region] = config_links(clients, account, region, links)
    return {"links": links, "stacks": stacks, "names": names, "roles": roles, "unknown": list(dict.fromkeys(unknown)), "laid": laid, "config": config}


CONFIG_PAGES, CONFIG_LINKS = 50, 10000
CONFIG_QUERY = "SELECT resourceId, resourceType, relationships"
# Shared by many applications: a link through them would make one application of everything in a network or with one key.
SHARED_TYPES = re.compile(r"^AWS::(EC2::(VPC|Subnet|SecurityGroup|RouteTable|NetworkAcl|InternetGateway|EgressOnlyInternetGateway|DHCPOptions|VPCEndpoint|TransitGateway\w*)"
                          r"|IAM::\w+|KMS::\w+|Config::\w+|CloudTrail::\w+|CloudFormation::\w+)$")


def config_links(clients, account: str, region: str, links: list) -> str:
    """Links that AWS Config holds, where the account has a recorder: its own, or the optional map (infrastructure/customer/config-map.yaml),
    which keeps answering after it stopped recording. CostLens never switches Config on: it is paid per recorded change.
    Links through shared network pieces, roles and keys are left out. Returns what happened in this Region, in a few words."""
    try:
        recorders = clients("config", account, region).describe_configuration_recorder_status().get("ConfigurationRecordersStatus", [])
    except Exception as exc:  # noqa: BLE001
        log.warning("config status in %s: %s", region, type(exc).__name__)
        return "unknown"
    if not recorders:
        return "off"
    client, token, added = clients("config", account, region), None, 0
    try:
        for _ in range(CONFIG_PAGES):
            page = client.select_resource_config(Expression=CONFIG_QUERY, Limit=100, **({"NextToken": token} if token else {}))
            for row in page.get("Results", []):
                item = json.loads(row)
                if SHARED_TYPES.match(item.get("resourceType") or ""):
                    continue
                for rel in item.get("relationships") or []:
                    other = rel.get("resourceId") or rel.get("resourceName")
                    owner = re.match(r"arn:aws[\w-]*:[\w-]+:[\w-]*:(\d{12}):", other or "")
                    if owner and owner[1] != account:  # run by AWS or another account for this one (API Gateway's own load balancers): not this account's
                        continue
                    if other and item.get("resourceId") and added < CONFIG_LINKS and not SHARED_TYPES.match(rel.get("resourceType") or ""):
                        links.append((item["resourceId"], other, "AWS Config: " + str(rel.get("relationshipName") or rel.get("name") or "related").lower()[:60]))
                        added += 1
            token = page.get("NextToken")
            if not token:
                break
    except Exception as exc:  # noqa: BLE001 - Config on, but the read role may not query it: said, not hidden
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") if isinstance(getattr(exc, "response", None), dict) else type(exc).__name__
        log.warning("config query in %s: %s", region, code)
        return "on, but the read-only role may not query it (it needs config:SelectResourceConfig)" if "AccessDenied" in code else f"on, but it could not be read ({code})"
    return f"used: {added} links" + ("" if any(r.get("recording") for r in recorders) else ", recorded earlier")


def _plain(clients, account, region, service, operation, key, what, unknown, **arguments):
    """A list that AWS does not page."""
    try:
        return getattr(clients(service, account, region), operation)(**arguments).get(key, [])
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") if isinstance(getattr(exc, "response", None), dict) else type(exc).__name__
        log.warning("belonging %s.%s in %s: %s", service, operation, region, code)
        unknown.append(f"Could not read {what} in {region}{' (' + code + ')' if code else ''}.")
        return []


# ------------------------------------------------------------------ what was created together
def sessions(events: list[dict]) -> list[dict]:
    """Creations by the same person or role through the same tool with no gap longer than an hour. A CloudFormation deployment counts:
    for a stack that no longer exists it is the only record of what belonged to it. What AWS services create on their own does not."""
    made = sorted((e for e in events if not e.get("failed") and not e.get("who", "").startswith("AWS (") and e.get("ids")),
                  key=lambda e: (e["who"], e["how"], e["time"]))
    out, last = [], None
    for e in made:
        at = datetime.fromisoformat(e["time"].replace("Z", "+00:00"))
        if not out or (out[-1]["who"], out[-1]["how"]) != (e["who"], e["how"]) or (at - last).total_seconds() > GAP_MINUTES * 60:
            out.append({"who": e["who"], "how": e["how"], "person": bool(e.get("person")), "start": e["time"], "ids": []})
        out[-1]["ids"] += [i for i in e["ids"] if i not in out[-1]["ids"]]
        last = at
    return out


# ------------------------------------------------------------------ candidates
class _Sets:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[b] = a


def _word(name: str) -> str | None:
    return next((w for w in re.split(r"[^a-z0-9]+", name.lower()) if re.fullmatch(r"[a-z]{3,40}", w) and w not in SKIP), None)


def _from_role(who: str) -> str | None:
    """CloudFormation names a role <stack>-<logical name>-<random letters>: the stack is what the role belongs to."""
    m = re.fullmatch(r"role (.+)-[A-Za-z0-9]+-[A-Za-z0-9]{8,}", who or "")
    return m[1] if m else None


def _same(a: str, b: str) -> bool:
    """Two words for the same thing: equal, or one starts with the other (costle, costlens)."""
    return a == b or min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a))


def _short(resource: str) -> str:
    tail = resource.split(":", 5)[-1] if resource.startswith("arn:") else resource
    return tail[-60:]


def endings(resources) -> dict[str, list[str]]:
    """Bill IDs by every ending after a slash or a colon: an end of a link matches a bill ID that equals it or ends with it."""
    ends: dict[str, list[str]] = {}
    for rid in resources:
        for at in [0, *(m.end() for m in re.finditer(r"[/:]", rid))]:
            ends.setdefault(rid[at:], []).append(rid)
    return ends


def candidates(bill: dict, aws: dict, made: list[dict], callers: list[dict] = ()) -> dict:
    """Candidate groups from the three kinds of evidence. Nothing here is saved or decided."""
    resources = {r["resource"].lower(): r for r in bill["resources"]}
    ends = endings(resources)

    def place(end: str) -> str:
        found = ends.get(end.lower(), [])
        return found[0] if len(found) == 1 else "?" + end.lower()  # not on the bill (or not clear which): still a stepping stone between two that are

    sets, why, stack_of, drawn = _Sets(), {}, {}, set()
    def link(a, b, text):
        a, b = place(a), place(b)
        sets.join(a, b)
        rid = a if a in resources else b if b in resources else None
        if rid and (a, b, text) not in drawn:  # counted once, at one end
            drawn.add((a, b, text))
            why.setdefault(rid, {})[text] = why.get(rid, {}).get(text, 0) + 1
    for a, b, text in aws["links"]:
        link(a, b, text)
    for name, members in aws["stacks"].items():
        for end in members:
            rid = place(end)
            sets.join("stack:" + name.lower(), rid)
            if rid in resources:
                stack_of.setdefault(rid, name)
    stack_key = next((k for k in bill["tag_keys"] if kind_of(k) in STACK_KEYS), None)
    for rid, r in resources.items():
        for key, value in r["tags"].items():
            if kind_of(key) in STACK_KEYS:
                sets.join("stack:" + value.lower(), rid)
                stack_of.setdefault(rid, value)
            elif kind_of(key) in APP_KEYS - {"name"}:
                sets.join("app:" + value.lower(), rid)
                why.setdefault(rid, {})[f"tag {key.split(':')[-1].replace('user_', '')} = {value}"] = 1
    for c in callers:  # the model, the role that calls it, and the function that runs under that role
        model = c["model"].split("/")[-1] if c["model"].startswith("arn:") else c["model"]
        target = next((e for e in (f"inference-profile/{model}", f"foundation-model/{model}", model) if len(ends.get(e.lower(), [])) == 1), None)
        if target and c["role"] in aws.get("roles", {}):
            link(target, aws["roles"][c["role"]], f"AI model called by the role {c['role']}")
    strong = {rid: sets.find(rid) for rid in resources if rid in sets.parent}

    # created together: agreement inside a group, and the only evidence for resources nothing else links
    told, loose, makers = {}, _Sets(), {}
    for s in made:
        hit = list(dict.fromkeys(rid for i in s["ids"] for rid in [place(i)] if rid in resources))
        if len(hit) < 2:
            continue
        text = f"{'deployed' if s['how'] == 'CloudFormation' else 'created'} together by {s['who']} through {s['how']} on {s['start'][:10]}: {{n}}"
        by = {}
        for rid in hit:
            by.setdefault(strong.get(rid), []).append(rid)
        for root, members in by.items():
            if root is None:
                for rid in members[1:]:
                    loose.join("made:" + members[0], "made:" + rid)
                for rid in members:
                    loose.find("made:" + rid)
                    told.setdefault("made:" + rid, []).append(text.format(n=len(members)))
                    makers.setdefault("made:" + rid, []).append(s)
            elif len(members) >= 2:
                told.setdefault(root, []).append(text.format(n=len(members)))
    groups: dict[str, list[str]] = {}
    for rid, root in strong.items():
        groups.setdefault(root, []).append(rid)
    for key in list(loose.parent):
        groups.setdefault("loose:" + loose.find(key), []).append(key[5:])

    parts = []
    for root, members in groups.items():
        only_made = root.startswith("loose:")
        if only_made and len(members) < 2:
            continue
        members.sort(key=lambda rid: -resources[rid]["nanos"])
        nanos, top = sum(resources[rid]["nanos"] for rid in members), resources[members[0]]
        stack_names = sorted({stack_of[rid] for rid in members if rid in stack_of}, key=lambda s: -sum(resources[rid]["nanos"] for rid in members if stack_of.get(rid) == s))
        by_who = [m for rid in members for m in makers.get("made:" + rid, [])] if only_made else []
        apps: dict[str, int] = {}
        for rid in members:
            for k, v in resources[rid]["tags"].items():
                if kind_of(k) in APP_KEYS - {"name"}:
                    apps[v] = apps.get(v, 0) + resources[rid]["nanos"]
        # several stacks in one group: the word their names share names it (costlens-lake, costlens-audit), else the biggest application tag
        common = {_word(n) for n in stack_names}
        shared = (common.pop() if len(common) == 1 and None not in common else max(apps, key=apps.get) if apps else None) if len(stack_names) > 1 else None
        name = (shared or (stack_names[0] if stack_names else None) or next((v for k, v in top["tags"].items() if kind_of(k) in APP_KEYS), None) or aws["names"].get(top["resource"])
                or next((n for n in map(_from_role, (m["who"] for m in by_who)) if n), None) or _word(_short(top["resource"])) or _short(top["resource"]))
        counts: dict[str, int] = {}
        for rid in members:
            for text, n in why.get(rid, {}).items():
                counts[text] = counts.get(text, 0) + n
        evidence = [f"in the CloudFormation stack {s}: {len([r for r in members if stack_of.get(r) == s])}" for s in stack_names[:3]]
        evidence += [f"{text}: {n}" for text, n in sorted(counts.items(), key=lambda p: (-p[1], p[0]))[:6]]
        agreed = list(dict.fromkeys(t for rid in ([root] if not only_made else ["made:" + m for m in members]) for t in told.get(rid, [])))[:2]
        sure = ("likely" if any(m["how"] == "CloudFormation" for m in by_who) else "possibly") if only_made else "very likely" if agreed else "likely"
        tagged = sorted({resources[rid]["tags"][stack_key] for rid in members if stack_key and resources[rid]["tags"].get(stack_key)})
        listed = [resources[rid]["resource"] for rid in members if not (stack_key and resources[rid]["tags"].get(stack_key))][:virtual_tags.MAX_RESOURCE_VALUES]
        rules = ([{"field": "tag:" + stack_key, "op": "is", "values": tagged[:virtual_tags.MAX_VALUES]}] if tagged else []) + ([{"field": "resource", "op": "is", "values": listed}] if listed else [])
        parts.append({"name": str(name)[:60], "nanos": nanos, "count": len(members), "sure": sure, "evidence": evidence + agreed, "when": rules,
                      "examples": [{"name": aws["names"].get(resources[rid]["resource"]) or _short(resources[rid]["resource"]), "nanos": resources[rid]["nanos"]} for rid in members[:5]]})
    # the name as a last vote: what nothing links, but whose name starts with the word of a group above (or of other loners)
    held = {rid for members in groups.values() for rid in members if not (len(members) < 2 and rid not in strong)}
    words = {w for w in (_word(p["name"]) for p in parts) if w}
    lone: dict[str, list[str]] = {}
    for rid, r in resources.items():
        if rid not in held:
            word = _word(_short(r["resource"]).rsplit("/", 1)[-1]) or _word(_short(r["resource"]))
            if word:
                lone.setdefault(next((w for w in [*words, *lone] if _same(w, word)), word), []).append(rid)
    for word, members in lone.items():
        if word in words or len(members) >= 2:
            members.sort(key=lambda rid: -resources[rid]["nanos"])
            parts.append({"name": f"{word} (by name)", "nanos": sum(resources[rid]["nanos"] for rid in members), "count": len(members), "sure": "possibly", "evidence": [f"name starts with {word}: {len(members)}"],
                          "when": [{"field": "resource", "op": "is", "values": [resources[rid]["resource"] for rid in members][:virtual_tags.MAX_RESOURCE_VALUES]}],
                          "examples": [{"name": _short(resources[rid]["resource"]), "nanos": resources[rid]["nanos"]} for rid in members[:5]]})
    parts.sort(key=lambda p: -p["nanos"])
    parts = parts[:MAX_PARTS]
    taken = set()
    for p in parts:  # one name, one part
        base, n = p["name"], 2
        while p["name"].lower() in taken:
            p["name"], n = f"{base} {n}", n + 1
        taken.add(p["name"].lower())
    grouped = sum(p["nanos"] for p in parts)
    listed_cost = sum(r["nanos"] for r in resources.values())
    return {"parts": parts, "total": bill["total"], "alone": {"nanos": listed_cost - grouped, "count": len(resources) - sum(p["count"] for p in parts)},
            "unknown": aws["unknown"], "looked": {"resources": len(resources), "links": len(aws["links"]), "stacks": len(aws["stacks"]), "sessions": len(made)}}


def families(parts: list[dict]) -> list[dict]:
    """Parts whose names start with the same word, side by side: one application is often several stacks."""
    by: dict[str, list[dict]] = {}
    for p in parts:
        word = _word(p["name"]) or p["name"].lower()
        by.setdefault(next((w for w in by if _same(w, word)), word), []).append(p)
    out = [{"name": (max([word, *(_word(p["name"]) or "" for p in group)], key=len).capitalize() if len(group) > 1 else group[0]["name"]), "nanos": sum(p["nanos"] for p in group), "parts": group} for word, group in by.items()]
    return sorted(out, key=lambda f: -f["nanos"])
