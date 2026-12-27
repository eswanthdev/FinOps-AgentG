"""Who did what: changes in every account of the organisation, from the CloudTrail organisation trail.

Two tables: `audit_trail` is written by CloudTrail itself a few minutes after each change; `audit_history` holds the changes from before
the trail started, copied once from the 90-day event history of the payer account. The filters are typed here; no text becomes SQL
except as a quoted literal. Access keys, IP addresses and whole requests are never returned.
"""
from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from .athena import AthenaBackend, _literal
from .model import QueryError

KEPT_DAYS, MAX_EVENTS = 400, 400
KINDS = {"created": r"^(Create|Run|Allocate|Import|Launch|Restore|Request|Register|Copy)", "deleted": r"^(Delete|Terminate|Release|Deregister|Remove|Schedule.*Deletion|Disassociate|Detach)",
         "stopped": r"^(Stop|Pause|Suspend|Disable|Reboot|Terminate)", "deployed": r"(Stack|ChangeSet|FunctionCode|^PutImage$|^StartBuild$|AgentRuntime|^CreateDeployment|^UpdateService$|^RunInstances$)",
         "logins": r"^ConsoleLogin$", "changed": r""}
# What people call a thing -> the event names that concern it.
THINGS = {"server": r"Instance", "disk": r"Volume", "snapshot": r"Snapshot", "load balancer": r"LoadBalancer|TargetGroup|Listener", "public IP": r"Address", "NAT gateway": r"NatGateway", "bucket": r"Bucket",
          "database": r"DBInstance|DBCluster|Table", "function": r"Function", "role": r"Role", "user": r"User", "policy": r"Polic", "stack": r"Stack|ChangeSet", "trail": r"Trail|Logging", "key": r"Key",
          "firewall rule": r"SecurityGroup", "network": r"Vpc|Subnet|Route|Gateway", "alarm": r"Alarm", "image": r"Image|Repository", "agent": r"AgentRuntime|Gateway", "tag": r"Tag", "budget": r"Budget", "account": r"Account"}
# Routine work of programs: not changes a person would ask about.
NOISE = ("StartQueryExecution", "StopQueryExecution", "CreateLogStream", "UpdateInstanceInformation", "CallReadWriteTool", "InitiateLayerUpload", "CompleteLayerUpload", "UploadLayerPart", "CreateLineageNode",
         "Token_POST", "CognitoAuthentication", "PutLogEvents", "AssumeRole", "AssumeRoleWithWebIdentity", "Federate", "CredentialChallenge", "CredentialVerification", "UserAuthentication", "Authenticate", "GetSigninToken",
         "BatchCreatePartition", "CreateNetworkInterface", "DeleteNetworkInterface", "StartQuery", "CheckMfa", "UpdateInstanceCustomHealthStatus", "GenerateDataKey", "Decrypt", "CreateGrant", "RetireGrant", "RevokeGrant")
STACKS = ("CreateStack", "UpdateStack", "DeleteStack", "ExecuteChangeSet")
WORD = re.compile(r"[a-z0-9][a-z0-9_.:@/-]{1,199}")


def validate(raw, today: date) -> dict:
    """Filters with only the known parts."""
    if not isinstance(raw, dict) or set(raw) - {"kind", "thing", "names", "who", "start", "end", "accounts", "regions"}:
        raise QueryError("unknown activity filter")
    kind, thing = raw.get("kind") or "changed", raw.get("thing") or ""
    if kind not in KINDS or thing and thing not in THINGS:
        raise QueryError("Choose a known kind of change.")
    names, who = raw.get("names") or [], str(raw.get("who") or "").lower().strip()
    if not isinstance(names, list) or len(names) > 60 or not all(isinstance(n, str) and WORD.fullmatch(n.lower()) for n in names) or who and not WORD.fullmatch(who):
        raise QueryError("Give a resource name or a person as plain text.")
    lists = {}
    for field, pattern in (("accounts", r"\d{12}"), ("regions", r"[a-z]{2}(-[a-z]+)+-\d")):
        lists[field] = raw.get(field) or []
        if not isinstance(lists[field], list) or len(lists[field]) > 100 or not all(isinstance(v, str) and re.fullmatch(pattern, v) for v in lists[field]):
            raise QueryError("The account or Region is not valid.")
    first = today - timedelta(days=KEPT_DAYS)
    try:
        start, end = date.fromisoformat(raw.get("start") or first.isoformat()), date.fromisoformat(raw.get("end") or (today + timedelta(days=1)).isoformat())
    except (TypeError, ValueError) as exc:
        raise QueryError("The dates are not valid.") from exc
    start, end = max(start, first), min(end, today + timedelta(days=1))
    if start >= end:
        raise QueryError("The end date must be after the start date.")
    return {"kind": kind, "thing": thing, "names": [n.lower() for n in names], "who": who, "start": start.isoformat(), "end": end.isoformat(), **lists}


class AuditBackend(AthenaBackend):
    """The scoped Athena backend with the two audit tables. Their place is checked against the one set by the operator."""

    def __init__(self, backend: AthenaBackend, location: str):
        if not re.fullmatch(r"s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/", location):
            raise ValueError("the audit location must be a bucket")
        tables = {**backend.scope.tables, "audit-trail": "audit_trail", "audit-history": "audit_history"}
        super().__init__(replace(backend.scope, tables=tables), backend.athena, backend.glue, clock=backend.clock, sleep=backend.sleep)
        self.place, self.accounts = location, ()
        self._tables = backend._tables

    def _check(self, source):
        if not source.startswith("audit-"):
            return super()._check(source)
        super()._check("cur")  # the limits of the workgroup
        database, name = self._parts(source)
        table = self.glue.get_table(CatalogId=self.scope.account_id, DatabaseName=database, Name=name)["Table"]
        options = table.get("Parameters", {})
        places = [table.get("StorageDescriptor", {}).get("Location", ""), options.get("storage.location.template", self.place)]
        if table.get("TableType") != "EXTERNAL_TABLE" or table.get("TargetTable") or table.get("ViewOriginalText") or not all(p.startswith(self.place) and "/../" not in p for p in places):
            raise PermissionError("registered table location changed")
        if source == "audit-trail":
            self.accounts = tuple(a for a in options.get("projection.account.values", "").split(",") if re.fullmatch(r"\d{12}", a))

    def _execute(self, source, sql, parameters):
        rows, evidence = AthenaBackend._execute(_Placed(self), source, sql, parameters)
        return rows, evidence


class _Placed:
    """Lets the shared runner name the audit tables in its evidence, whose locations are outside the billing scope."""
    def __init__(self, owner):
        self._owner = owner
        self.scope = replace(owner.scope, locations={**owner.scope.locations, "audit-trail": owner.place + "AWSLogs/", "audit-history": owner.place + "imported-history/"})

    def __getattr__(self, name):
        return getattr(self._owner, name)


def search(backend: AuditBackend, f: dict) -> dict:
    """Matching changes, newest first, and the stack operations of the same days so that each change can be traced to its deployment."""
    backend._check("audit-trail")
    accounts = f["accounts"] or list(backend.accounts)
    if not accounts or not set(accounts) <= set(backend.accounts):
        raise PermissionError("requested account is outside this organisation")
    quoted = lambda values: ", ".join(map(_literal, values))
    text = "lower(concat(coalesce(requestparameters, ''), ' ', coalesce(responseelements, '')))"
    test = [f"regexp_like(eventname, {_literal(KINDS[f['kind']])})"] if KINDS[f["kind"]] else ["eventname <> 'ConsoleLogin'"]
    if f["thing"]:
        test.append(f"regexp_like(eventname, {_literal(THINGS[f['thing']])})")
    if f["names"]:
        test.append("(" + " OR ".join(f"strpos({text}, {_literal(n)}) > 0" for n in f["names"]) + ")")
    if f["who"]:
        test.append(f"strpos(lower(concat(coalesce(useridentity.arn, ''), ' ', coalesce(useridentity.username, ''), ' ', coalesce(useridentity.type, ''))), {_literal(f['who'])}) > 0")
    match = " AND ".join(test)
    common = ("eventid, eventtime, eventsource, eventname, awsregion, recipientaccountid, errorcode, useragent, useridentity.type AS who_type, useridentity.arn AS who_arn, useridentity.username AS who_name, "
              f"useridentity.invokedby AS invoked, useridentity.sessioncontext.sessionissuer.username AS issuer, substr(requestparameters, 1, 6000) AS asked, substr(responseelements, 1, 6000) AS answered, ({match}) AS hit")
    noise = f"(readonly = 'false' OR eventname = 'ConsoleLogin') AND eventname NOT IN ({quoted(NOISE)})"
    keep = f"AND (({match}) OR eventname IN ({quoted(STACKS)}))"
    regions = f"AND awsregion IN ({quoted(f['regions'])})" if f["regions"] else ""
    days = [f["start"].replace("-", "/"), (date.fromisoformat(f["end"]) - timedelta(days=1)).isoformat().replace("-", "/")]
    sql = (f"WITH e AS (SELECT {common} FROM {backend._table('audit-trail')} WHERE account IN ({quoted(accounts)}) AND day BETWEEN {_literal(days[0])} AND {_literal(days[1])} AND {noise} {regions} {keep} "
           f"UNION ALL SELECT {common} FROM {backend._table('audit-history')} WHERE recipientaccountid IN ({quoted(accounts)}) AND substr(eventtime, 1, 10) >= {_literal(f['start'])} AND substr(eventtime, 1, 10) < {_literal(f['end'])} AND {noise} {regions} {keep}), "
           "u AS (SELECT *, row_number() OVER (PARTITION BY eventid ORDER BY eventtime) AS copy FROM e) "
           f"SELECT *, count_if(hit) OVER () AS hits FROM u WHERE copy = 1 ORDER BY hit DESC, eventtime DESC LIMIT {MAX_EVENTS}")
    rows, evidence = backend._execute(("audit-trail", "audit-history"), sql, [])
    events = [event(r) for r in rows]
    return {"events": [e for e in events if e["hit"]], "stacks": [e for e in events if e["name"] in STACKS], "hits": int(rows[0]["hits"]) if rows else 0, "evidence": [evidence], "accounts": list(backend.accounts)}


# ------------------------------------------------------------------ one event in plain words
_HIDE = re.compile(r"request|token|owner|principal|account|image|kms|subnet|vpc(?!id)|zone|policy(?!name)|launch|template|key(?!id$)|availability|reservation|parent|session|client|event|user(?!name)|display|type", re.I)
_FIRST = ("stackName", "stackId", "functionName", "bucketName", "instanceId", "volumeId", "allocationId", "loadBalancerName", "dBInstanceIdentifier", "tableName", "roleName", "userName", "trailName", "name", "resourceId", "resourceArn")


def _walk(value, found, depth=0):
    if depth > 8 or len(found) > 80:
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, str) and 1 < len(v) <= 300 and re.search(r"(Id|Name|Arn|Identifier|^name)$", k) and not _HIDE.search(k):
                found.append((k, v))
            else:
                _walk(v, found, depth + 1)
    elif isinstance(value, list):
        for v in value[:60]:
            _walk(v, found, depth + 1)


_STATE = re.compile(r'"\w*(?:[Ss]tate|[Ss]tatus)":\s*\{[^{}]*\}')  # instanceState holds {"name": "pending"}, which is no name of anything


def _load(text):
    text = _STATE.sub('"state":0', text) if text else text
    try:
        return json.loads(text) if text else None
    except ValueError:  # cut at 6,000 characters: the names at the start are still readable
        return {"cut": [{k: v} for k, v in re.findall(r'"(\w*(?:Id|Name|Arn|Identifier)|name)":\s*"([^"]{2,300})"', text)]}


def short(value: str) -> str:
    m = re.search(r":stack/([^/]+)/", value)
    return m[1] if m else value.split(":")[-1].split("/", 1)[-1] if value.startswith("arn:") else value


def _who(r) -> tuple[str, bool]:
    """(who, is it a person or a named login)."""
    kind, arn, issuer = r.get("who_type") or "", r.get("who_arn") or "", r.get("issuer") or ""
    if kind == "Root":
        return "the root user", True
    if kind == "IAMUser":
        return "user " + (r.get("who_name") or arn.rsplit("/", 1)[-1]), True
    if issuer.startswith("AWSReservedSSO_"):
        return arn.rsplit("/", 1)[-1], True
    if issuer.startswith("AWSServiceRoleFor") or kind == "AWSService" or not kind:
        return f"AWS ({(r.get('invoked') or issuer or 'a service').split('.')[0]})", False
    if kind == "AssumedRole":
        return f"role {issuer or arn}", False
    if kind == "IdentityCenterUser":
        return r.get("who_name") or "a person signed in through the access portal", True
    service = re.match(r"([a-z0-9-]+)\.amazonaws\.com$", r.get("invoked") or "")
    return r.get("who_name") or (f"AWS ({service[1]})" if service else "an unknown login"), False


def _how(r) -> str:
    invoked, agent = r.get("invoked") or "", r.get("useragent") or ""
    both = invoked + " " + agent
    for pattern, words in ((r"aws-mcp", "an AI assistant connected to AWS"), (r"cloudformation", "CloudFormation"), (r"terraform|opentofu", "Terraform"), (r"aws-cdk", "CDK"), (r"aws-cli", "the command line"),
                           (r"Mozilla|console\.amazonaws|signin\.amazonaws|AWS Internal", "the AWS console"), (r"Boto3|aws-sdk|Botocore", "a script")):
        if re.search(pattern, both, re.I):
            return words
    return invoked.split(".")[0] if invoked else "the AWS API"


def event(r: dict) -> dict:
    found = []
    _walk(_load(r.get("asked")), found)
    _walk(_load(r.get("answered")), found)
    rank = {k.lower(): n for n, k in enumerate(_FIRST)}
    ids = [i for i in dict.fromkeys(short(v) for _, v in sorted(found, key=lambda p: rank.get(p[0].lower(), 99))) if not re.fullmatch(r"\d{12}|HIDDEN_DUE_TO\w*", i)]
    who, person = _who(r)
    service = (r.get("eventsource") or "").split(".")[0]
    name = re.sub(r"\d{8}(v\d+)?$", "", r["eventname"])  # CreateFunction20150331 -> CreateFunction
    return {"id": r["eventid"], "time": r["eventtime"], "name": name, "service": service, "account": r.get("recipientaccountid") or "", "region": r.get("awsregion") or "", "who": who, "person": person, "how": _how(r),
            "what": ids[:6], "ids": [i.lower() for i in ids[:60]], "failed": r.get("errorcode") or "", "hit": str(r.get("hit")).lower() == "true"}


_VERBS = (("RunInstances", "started a new server"), ("ConsoleLogin", "signed in to the AWS console"), ("ExecuteChangeSet", "deployed the stack"), ("CreateStack", "created the stack"), ("UpdateStack", "updated the stack"), ("DeleteStack", "deleted the stack"),
          ("AuthorizeSecurityGroupIngress", "opened a firewall rule on"), ("RevokeSecurityGroupIngress", "closed a firewall rule on"), ("PutImage", "uploaded the image"), ("StartBuild", "started the build"), ("UpdateFunctionCode", "released new code for"),
          ("AllocateAddress", "reserved a public IP"), ("ReleaseAddress", "released the public IP"), ("CreateTags", "tagged"), ("CreateTable", "created the table"))


def words(e: dict) -> str:
    """CreateNatGateway -> created NAT gateway. A change from another cloud's log brings its own words (cloud_activity)."""
    if e.get("did"):
        return e["did"]
    special = next((text for name, text in _VERBS if e["name"] == name), None)
    if special:
        return special
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", e["name"])
    verb = parts[0].lower()
    past = {"create": "created", "delete": "deleted", "update": "updated", "put": "set", "stop": "stopped", "start": "started", "terminate": "terminated", "modify": "changed", "tag": "tagged", "untag": "untagged", "attach": "attached",
            "detach": "detached", "add": "added", "remove": "removed", "enable": "enabled", "disable": "disabled", "associate": "connected", "disassociate": "disconnected", "register": "registered", "deregister": "deregistered", "invite": "invited",
            "set": "set", "run": "ran", "release": "released", "allocate": "reserved", "execute": "ran", "schedule": "scheduled", "publish": "published", "import": "imported", "change": "changed", "request": "requested"}.get(verb, verb)
    return (past + " " + " ".join(p if p.isupper() and len(p) > 1 else p.lower() for p in parts[1:])).strip()


def _time(text: str) -> datetime:
    return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def group(found: dict, titles: dict | None = None, names: dict | None = None) -> list[dict]:
    """Changes as people think of them: what CloudFormation did belongs to the deployment that asked for it."""
    titles, names, out, parents = titles or {}, names or {}, [], {}
    stacks = sorted(found["stacks"], key=lambda e: e["time"])
    show = lambda i: f"{titles[i]} ({i})" if i in titles and titles[i] != i else i

    def line(e):
        return {"id": e["id"], "time": e["time"], "who": e["who"], "person": e["person"], "how": e["how"], "did": words(e), "what": ", ".join(show(i) for i in e["what"][:1 if e["name"] in STACKS else 2]), "account": names.get(e["account"], e["account"]), "region": e["region"],
                "event": e["name"], "service": e["service"], "failed": e["failed"], "parts": [], "ids": e["ids"]}
    for e in found["events"]:
        parent = None
        if e["how"] == "CloudFormation" and e["name"] not in STACKS:
            parent = next((s for s in reversed(stacks) if s["account"] == e["account"] and s["region"] == e["region"] and timedelta(0) <= _time(e["time"]) - _time(s["time"]) <= timedelta(minutes=60)), None)
        if parent is None:
            if e["id"] not in parents:
                parents[e["id"]] = line(e)
                out.append(parents[e["id"]])
            continue
        if parent["id"] not in parents:
            parents[parent["id"]] = line(parent)
            out.append(parents[parent["id"]])
        parents[parent["id"]]["parts"].append(f"{words(e)} {', '.join(show(i) for i in e['what'][:2])}".strip())
        parents[parent["id"]]["ids"] = [*parents[parent["id"]]["ids"], *e["ids"]]
    return sorted(out, key=lambda x: x["time"], reverse=True)


def when(text: str) -> str:
    t = _time(text)
    return f"{t.day} {t:%B} at {t:%H:%M} UTC"


def answer(x: dict, names: list[str], kind: str) -> str:
    """The same, starting with the thing that was asked about when it was one part of a deployment."""
    part = next((p for p in reversed(x["parts"]) if any(n in p.lower() for n in names)), None)
    if not part or kind not in ("created", "deleted"):
        return sentence(x)
    asked = lambda text: any(n in text.lower() for n in names)
    label = next((m[1] for m in re.finditer(r"(\S+) \([\w:/.-]+\)", part) if asked(m[0])), None) or next(w.strip(",()") for w in part.split(" ") if asked(w))
    how = f", through {x['how']}" if x["how"] not in ("the AWS API", "CloudFormation") else ""
    return f"{label} was {kind} on {when(x['time'])}, when {x['who']} {x['did']} {x['what']}{how}"


def sentence(x: dict) -> str:
    """One change in words."""
    how = f", through {x['how']}" if x["how"] not in ("the AWS API", "CloudFormation") and x["person"] else " with CloudFormation" if x["how"] == "CloudFormation" else ""
    return f"{x['who'][0].upper() + x['who'][1:]} {x['did']} {x['what']}".rstrip() + f" on {when(x['time'])}{how}" + (f". It failed: {x['failed']}" if x["failed"] else "")
