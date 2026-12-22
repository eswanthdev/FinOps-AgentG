"""The shape of each application in one account: what comes in, what runs, where data is kept, and how they are connected.

Sources, all read-only: the resources of every CloudFormation stack and which of them refers to which in the stack's template; how
resources are attached in AWS now (query.belonging.aws_links); and the bill, for the cost of what is drawn. A template is read only
to find references between its resources. Its text is never kept or returned.

A stack has many resources that only glue others together (permissions, policies, roles). They are not drawn: what they connect is
drawn as connected. More than three of one kind are drawn as one box. The description is made by rules from the same boxes, so it
always matches the picture.
"""
from __future__ import annotations

import json
import logging
import re

from .belonging import MAX_STACKS, _Sets, endings

log = logging.getLogger("costlens.topology")
MAX_BOXES, SAME_KIND, MAX_TOPOLOGIES, MAX_MEMBERS, MAX_LINKS = 18, 3, 40, 400, 600
ENTRY, RUNS, DATA, SUPPORT = 0, 1, 2, 3
COLUMNS = ["Comes in", "Runs", "Keeps data", "Supports"]
KIND = {"AWS::ApiGateway::RestApi": ("API", ENTRY), "AWS::ApiGatewayV2::Api": ("API", ENTRY), "AWS::ElasticLoadBalancingV2::LoadBalancer": ("load balancer", ENTRY), "AWS::CloudFront::Distribution": ("content delivery", ENTRY),
        "AWS::Cognito::UserPool": ("sign-in", ENTRY), "AWS::Events::Rule": ("event rule", ENTRY), "AWS::Scheduler::Schedule": ("schedule", ENTRY), "AWS::SNS::Topic": ("topic", ENTRY), "AWS::SQS::Queue": ("queue", ENTRY),
        "AWS::ApiGateway::DomainName": ("web address", ENTRY), "AWS::Route53::RecordSet": ("DNS name", ENTRY), "AWS::EC2::EIP": ("public address", ENTRY), "AWS::EC2::NatGateway": ("NAT gateway", ENTRY),
        "AWS::Lambda::Function": ("function", RUNS), "AWS::EC2::Instance": ("server", RUNS), "AWS::ECS::Service": ("container service", RUNS), "AWS::ECS::Cluster": ("container cluster", RUNS), "AWS::CodeBuild::Project": ("build", RUNS),
        "AWS::AutoScaling::AutoScalingGroup": ("server group", RUNS), "AWS::StepFunctions::StateMachine": ("workflow", RUNS), "AWS::BedrockAgentCore::Runtime": ("agent", RUNS), "AWS::Glue::Crawler": ("crawler", RUNS), "AWS::Glue::Job": ("data job", RUNS),
        "AWS::S3::Bucket": ("bucket", DATA), "AWS::DynamoDB::Table": ("table", DATA), "AWS::RDS::DBInstance": ("database", DATA), "AWS::RDS::DBCluster": ("database", DATA), "AWS::Kinesis::Stream": ("stream", DATA),
        "AWS::Glue::Database": ("data catalog", DATA), "AWS::Glue::Table": ("catalog table", DATA), "AWS::Athena::WorkGroup": ("query workgroup", DATA), "AWS::ECR::Repository": ("image repository", DATA), "AWS::EC2::Volume": ("disk", DATA),
        "AWS::CloudTrail::Trail": ("activity trail", DATA), "AWS::BCMDataExports::Export": ("bill export", DATA), "AWS::ElastiCache::CacheCluster": ("cache", DATA), "AWS::OpenSearchService::Domain": ("search index", DATA),
        "AWS::KMS::Key": ("key", SUPPORT), "AWS::SecretsManager::Secret": ("secret", SUPPORT), "AWS::CloudWatch::Alarm": ("alarm", SUPPORT), "AWS::Budgets::Budget": ("budget", SUPPORT), "AWS::EC2::VPC": ("network", SUPPORT),
        "AWS::EC2::Subnet": ("subnet", SUPPORT), "AWS::EC2::SecurityGroup": ("firewall rule", SUPPORT), "AWS::S3::StorageLens": ("storage report", SUPPORT), "AWS::CertificateManager::Certificate": ("certificate", SUPPORT)}
# Glue between other resources: not drawn, but what it connects is drawn as connected.
GLUE = re.compile(r"Polic(y|ies)$|Permission$|::IAM::|Attachment$|Association$|::ApiGateway::(?!RestApi$|DomainName$)|::ApiGatewayV2::(?!Api$)|::Lambda::(?!Function$)|::Cognito::(?!UserPool$)|Route(Table)?$|::Logs::"
                  r"|SecurityGroup(Ingress|Egress)$|Subscription$|LaunchTemplate$|::KMS::Alias$|WaitCondition|::CloudFormation::|InstanceProfile$|TargetGroup$|Listener(Rule)?$|InternetGateway$")
BY_ID = ((r"^i-", "server", RUNS), (r"^vol-", "disk", DATA), (r"^snap-", "snapshot", DATA), (r"^eni-", "network card", SUPPORT), (r"^eipalloc-", "public address", ENTRY), (r"^nat-", "NAT gateway", ENTRY),
         (r"^function:", "function", RUNS), (r"^log-group:", "log", SUPPORT), (r"loadbalancer/", "load balancer", ENTRY))
PLURAL = {"API": "APIs", "sign-in": "sign-ins", "DNS name": "DNS names", "public address": "public addresses", "web address": "web addresses", "search index": "search indexes", "data catalog": "data catalogs",
          "image repository": "image repositories", "content delivery": "content deliveries"}


def kind_of(kind: str) -> tuple[str, int]:
    """A CloudFormation type in plain words, and the column it is drawn in."""
    if kind in KIND:
        return KIND[kind]
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", kind.rsplit("::", 1)[-1]).lower() or "resource", SUPPORT


def references(template, logicals: list[str]) -> list[tuple[str, str]]:
    """(a, b) for each resource a of the template that refers to resource b. Only names are read; nothing of the text is returned."""
    known, out = set(logicals), []
    if isinstance(template, dict):  # a JSON template arrives parsed
        blocks = {name: json.dumps(body) for name, body in (template.get("Resources") or {}).items() if name in known and isinstance(body, (dict, list))}
    elif isinstance(template, str) and len(template) <= 1_100_000:
        blocks, lines = {}, template.splitlines()
        starts = [(n, m[1], len(m[0]) - len(m[0].lstrip())) for n, line in enumerate(lines) for m in [re.match(r"\s*[\"']?([A-Za-z0-9]+)[\"']?:\s*(#.*)?$", line)] if m and m[1] in known]
        for n, name, indent in starts:
            end = next((k for k in range(n + 1, len(lines)) if lines[k].strip() and not lines[k].lstrip().startswith("#") and len(lines[k]) - len(lines[k].lstrip()) <= indent), len(lines))
            blocks.setdefault(name, "\n".join(lines[n + 1:end]))
    else:
        return []
    for name, text in blocks.items():
        seen = set(re.findall(r"(?:!Ref\s+|\"?Ref\"?\s*:\s*|!GetAtt\s+|GetAtt\"?\s*:\s*\[?\s*|DependsOn\"?\s*:\s*\[?\s*|^\s*-\s+|\$\{)[\"']?([A-Za-z0-9]+)", text, re.M))
        out += [(name, other) for other in sorted(seen & known) if other != name]
    return out


def read(clients, account: str, laid: dict) -> tuple[dict, list[str]]:
    """stack -> references between its resources, from each stack's template."""
    found, unknown = {}, []
    for stack, info in list(laid.items())[:MAX_STACKS]:
        try:
            body = clients("cloudformation", account, info["region"]).get_template(StackName=stack, TemplateStage="Original").get("TemplateBody")
            found[stack] = references(body, [r["logical"] for r in info["resources"]])
        except Exception as exc:  # noqa: BLE001 - the stack is still listed, without lines between its resources
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") if isinstance(getattr(exc, "response", None), dict) else type(exc).__name__
            log.warning("topology template of %s: %s", stack[:80], code)
            unknown.append(f"Could not read how the resources of the stack {stack} refer to each other{' (' + code + ')' if code else ''}.")
    return found, unknown


def _norm(end: str) -> str:
    """An ARN without its account and Region, so that a stack's resource and the end of a link meet."""
    return end.split(":", 5)[-1] if end.startswith("arn:") and end.count(":") >= 5 else end


def _count(n: int, kind: str) -> str:
    if n == 1:
        return ("an " if kind[0].lower() in "aeio" else "a ") + kind
    return f"{n} {PLURAL.get(kind) or kind + ('es' if kind.endswith(('s', 'x', 'ch')) else 's')}"


def _first(text: str) -> str:  # str.capitalize() would also lower the rest ("AI service")
    return text[:1].upper() + text[1:]


def _list(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def describe(counts: dict[tuple[str, int], int]) -> str:
    """One sentence from what is in the picture: what runs, what is in front of it, what data it keeps."""
    said = lambda column: [_count(n, kind) for (kind, col), n in sorted(counts.items(), key=lambda p: (-p[1], p[0][0])) if col == column][:4]
    entry, runs, data, support = said(ENTRY), said(RUNS), said(DATA), said(SUPPORT)
    if runs:
        text = _first(_list(runs)) + (" behind " + _list(entry) if entry else "") + (", using " + _list(data) if data else "")
    elif data:
        text = _first(_list(data)) + (", reached through " + _list(entry) if entry else "")
    elif entry:
        text = _first(_list(entry))
    else:
        text = _first(_list(support)) if support else "Nothing that can be drawn"
    return text + "."


def build(account: str, aws: dict, refs: dict, bill: dict | None = None, origin: str = "CloudFormation stack", glue: str = "permissions and other glue") -> list[dict]:
    """The topologies of one account: every stack, and what is attached to its resources or to each other outside any stack.
    A resource may bring its own kind, column and label (Terraform code does); `origin` is what a stack is called in the description."""
    nodes, sets, wires, why = {}, _Sets(), set(), {}  # node id -> {label, type kind, column, hidden, stack}; why: how each wire is known

    def node(end, label, kind, column, hidden=False, stack=None):
        key = end.lower()
        nodes.setdefault(key, {"end": end, "label": label, "kind": kind, "column": column, "hidden": hidden, "stack": stack})
        return key
    for stack, info in aws.get("laid", {}).items():
        by_logical = {}
        for r in info["resources"]:
            kind, column = (r["kind"], r["column"]) if "kind" in r else kind_of(r["type"])
            by_logical[r["logical"]] = node(_norm(r["end"]), r.get("label") or r["logical"], kind, column, r["hidden"] if "hidden" in r else bool(GLUE.search(r["type"])), stack)
            sets.join("stack:" + stack.lower(), by_logical[r["logical"]])
        for a, b in refs.get(stack, []):
            if a in by_logical and b in by_logical:
                wires.add((by_logical[a], by_logical[b]))
                why.setdefault((by_logical[a], by_logical[b]), f"named in the template of the {origin} {stack}")
    names = {k.lower(): v for k, v in aws.get("names", {}).items()}
    for a, b, reason in aws.get("links", []):
        keys = []
        for end in (a, b):
            short = _norm(end)
            kind, column = next(((k, c) for pattern, k, c in BY_ID if re.search(pattern, short)), ("resource", SUPPORT))
            keys.append(node(short, names.get(short.lower()) or re.sub(r"^(function|log-group):", "", short).rsplit("/", 1)[-1][-28:], kind, column))
        sets.join(*keys)
        wires.add(tuple(keys))
        why.setdefault(tuple(keys), reason)
    cost = {}
    if bill:
        mine = {r["resource"].lower(): r for r in bill["resources"] if r["account"] == account}
        ends = endings(mine)
        for key in nodes:
            hit = ends.get(key, [])
            if len(hit) == 1:
                cost[key] = mine[hit[0]]["nanos"]

    groups: dict[str, list[str]] = {}
    for key in nodes:
        groups.setdefault(sets.find(key), []).append(key)
    out = []
    for members in groups.values():
        shown = [k for k in members if not nodes[k]["hidden"]]
        if not shown:
            continue
        near: dict[str, set[str]] = {}
        for a, b in wires:
            if a in nodes and b in nodes and sets.find(a) == sets.find(members[0]):
                near.setdefault(a, set()).add(b)
                near.setdefault(b, set()).add(a)
        lines = set()
        for start in shown:  # through glue only, to the next resources that are drawn
            seen, front = {start}, [start]
            for _ in range(4):
                front = [n for k in front for n in near.get(k, ()) if n not in seen and not seen.add(n)]
                for n in front:
                    if not nodes[n]["hidden"] and nodes[n]["kind"] != nodes[start]["kind"]:
                        lines.add(tuple(sorted((start, n))))
                front = [n for n in front if nodes[n]["hidden"]]
        # more than a few of one kind are one box
        counts: dict[tuple[str, int], list[str]] = {}
        for k in shown:
            counts.setdefault((nodes[k]["kind"], nodes[k]["column"]), []).append(k)
        limit = SAME_KIND if len(shown) <= MAX_BOXES else 1
        box_of, boxes = {}, []
        for (kind, column), keys in sorted(counts.items(), key=lambda p: (p[0][1], -len(p[1]), p[0][0])):
            if len(keys) > limit:
                box = f"{kind}:{column}"
                boxes.append({"id": box, "label": _count(len(keys), kind), "kind": kind, "column": column, "count": len(keys)})
                box_of.update({k: box for k in keys})
            else:
                for k in sorted(keys, key=lambda k: nodes[k]["label"].lower()):
                    boxes.append({"id": k, "label": nodes[k]["label"][:40], "kind": kind, "column": column, "count": 1})
                    box_of[k] = k
        # no lines to what only supports (alarms, logs, keys): they would cross the whole picture and say little
        edges = sorted({tuple(sorted((box_of[a], box_of[b]))) for a, b in lines if box_of[a] != box_of[b] and SUPPORT not in (nodes[a]["column"], nodes[b]["column"])})
        stacks = sorted({nodes[k]["stack"] for k in members if nodes[k]["stack"]})
        top = max(shown, key=lambda k: (cost.get(k, 0), nodes[k]["column"] == RUNS))
        name = " + ".join(stacks[:3]) if stacks else nodes[top]["label"]
        many = f"{len(members)} resource{'' if len(members) == 1 else 's'}"
        where = (f"{many} in the {origin}{'s' if len(stacks) > 1 else ''} {_list(stacks[:3])}" if stacks else f"{many}, in no {origin}") \
            + (f", {len(members) - len(shown)} of them {glue} that is not drawn." if len(members) > len(shown) else ".")
        inside = set(members)
        out.append({"name": name[:80], "stacks": stacks, "description": describe({key: len(keys) for key, keys in counts.items()}) + " " + where, "resources": len(members),
                    "nanos": sum(cost.get(k, 0) for k in members), "boxes": boxes[:60], "edges": [list(e) for e in edges][:200],
                    # what is remembered: every resource, drawn or not, and every link with how it is known
                    "members": [{"end": nodes[k]["end"], "label": nodes[k]["label"][:80], "kind": nodes[k]["kind"], "column": nodes[k]["column"], "glue": nodes[k]["hidden"],
                                 "stack": nodes[k]["stack"], "nanos": cost.get(k, 0)} for k in sorted(members, key=lambda k: (nodes[k]["hidden"], -cost.get(k, 0), k))][:MAX_MEMBERS],
                    "links": [[nodes[a]["end"], nodes[b]["end"], why.get((a, b)) or "linked"] for a, b in sorted(wires) if a in inside and b in inside][:MAX_LINKS]})
    out.sort(key=lambda t: (-t["nanos"], -t["resources"], t["name"]))
    return out[:MAX_TOPOLOGIES]
