"""Who did what in Azure and Google Cloud: the changes the hourly jobs copy from the Azure Activity Log and from Google's Admin
Activity audit log (ingest/azure_resources.activity, ingest/gcp_resources.activity), in the shape query/audit gives AWS changes.

Both logs are read with the read-only identity each cloud already gave CostLens. The copy holds the changes of the last 30 days, the
newest 2,000 at most. Azure's log names the operation, not whether a write made a new resource or changed one, so a write counts as
both. Sign-ins are not in either log. Only the caller, the operation, the resource and the time are kept: no request, no address.
"""
from __future__ import annotations

import re
from datetime import date

from . import audit
from .model import QueryError

KEPT_DAYS, MAX_EVENTS = 30, 400
# What people call a thing -> the words in the operation or the resource that concern it.
THINGS = {
    "azure": {"server": r"virtualmachine", "disk": r"/disks", "snapshot": r"snapshot", "load balancer": r"loadbalancer|applicationgateway", "public IP": r"publicipaddress", "NAT gateway": r"natgateway",
              "bucket": r"storageaccount|blobservice", "database": r"microsoft\.sql|documentdb|dbfor|/databases", "function": r"microsoft\.web/sites|functions", "role": r"roleassignment|roledefinition",
              "user": r"roleassignment", "policy": r"policy", "stack": r"deployments", "trail": r"diagnosticsetting", "key": r"keyvault|/keys", "firewall rule": r"networksecuritygroup|firewall",
              "network": r"virtualnetwork|subnet|routetable|networkinterface", "alarm": r"metricalert|activitylogalert", "image": r"containerregistry|/images", "agent": r"cognitiveservices|machinelearning",
              "tag": r"/tags", "budget": r"budget", "account": r"subscription"},
    "gcp": {"server": r"compute\.instances|/instances/", "disk": r"\.disks|/disks/", "snapshot": r"snapshot", "load balancer": r"forwardingrule|backendservice|urlmap|targethttp|targetpool", "public IP": r"\.addresses|/addresses/",
            "NAT gateway": r"routers", "bucket": r"storage\.buckets|/buckets/", "database": r"sql|spanner|bigtable|firestore|datastore", "function": r"cloudfunctions|run\.googleapis|functions", "role": r"setiampolicy|roles",
            "user": r"serviceaccount|setiampolicy", "policy": r"setiampolicy|orgpolicy|polic", "stack": r"deploymentmanager|deployments", "trail": r"sinks|logging", "key": r"cryptokey|keyring|serviceaccountkey",
            "firewall rule": r"firewall", "network": r"\.networks|subnetwork|\.routes", "alarm": r"alertpolic", "image": r"\.images|artifactregistry|repositories", "agent": r"aiplatform|reasoningengine|dialogflow",
            "tag": r"setlabels|labels|tagbindings", "budget": r"budget", "account": r"projects\.|billing"},
}
KINDS = {"created": ("created", "changed_or_created"), "deleted": ("deleted",), "stopped": ("stopped",), "deployed": ("deployed",), "logins": (), "changed": None}
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
# Actions that read or only check: listing keys, validating a deployment, Azure Policy's own audits, fetching a publish profile.
READS = re.compile(r"^(list|get|read|validate|check|generate|search|query|export|preview|test|audit|publishxml|whatif)", re.I)
_PAST = {"start": "started", "restart": "restarted", "deallocate": "stopped (deallocated)", "poweroff": "powered off", "stop": "stopped", "suspend": "suspended", "resume": "resumed", "redeploy": "redeployed",
         "swap": "swapped", "attach": "attached", "detach": "detached", "regeneratekey": "made a new key for", "failover": "failed over", "resize": "resized", "reset": "reset", "restore": "restored",
         "insert": "created", "create": "created", "delete": "deleted", "patch": "changed", "update": "changed", "add": "added", "remove": "removed", "enable": "enabled", "disable": "disabled", "undelete": "restored",
         "set": "set", "move": "moved", "import": "imported", "deploy": "deployed", "publish": "published", "upgrade": "upgraded", "rollback": "rolled back", "cancel": "cancelled", "run": "ran", "execute": "ran", "enroll": "enrolled", "assign": "assigned", "grant": "granted", "revoke": "revoked", "rotate": "rotated"}


def _split(name: str) -> str:
    """virtualMachines -> virtual machine; forwardingRules -> forwarding rule."""
    words = " ".join(p.lower() for p in re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", name))
    words = re.sub(r"(?<=[a-z]{3})service$", "", words) or words  # tableservice.insert is about a table
    return re.sub(r"ies$", "y", words) if words.endswith("ies") else re.sub(r"sses$", "ss", words) if words.endswith("sses") else re.sub(r"(?<=[a-z])(?<!s)s$", "", words)


def _azure(e: dict, n: int) -> dict | None:
    op, resource = str(e.get("operation") or ""), str(e.get("resource") or "")
    parts = op.split("/")
    if len(parts) < 3:
        return None
    last = parts[-1].lower()
    action = parts[-2] if last == "action" else ""
    if action and READS.match(action):
        return None
    noun = _split(parts[-2] if not action else parts[-3] if len(parts) > 3 else parts[1])
    low = op.lower()
    if low.startswith("microsoft.resources/deployments/") and last == "write":
        verb, did = "deployed", "ran the deployment"
    elif last == "delete":
        verb, did = "deleted", f"deleted the {noun}"
    elif last == "write":
        verb, did = "changed_or_created", f"created or changed the {noun}"
    else:
        word = action.lower()
        verb = "stopped" if re.match(r"deallocate|poweroff|stop|pause|suspend|restart", word) else "deployed" if re.match(r"publish|deploy|slotsswap|swap", word) else "changed"
        did = f"{_PAST.get(word) or _split(action)} the {noun}"
    caller = str(e.get("caller") or "")
    person = "@" in caller
    who = caller if person else f"an application ({caller[:8]})" if GUID.fullmatch(caller) else caller or "Azure"
    group = re.search(r"/resourcegroups/([^/]+)", resource, re.I)
    sub = re.search(r"/subscriptions/([^/]+)", resource, re.I)
    name = resource.rstrip("/").rsplit("/", 1)[-1]
    return {"id": f"az{n}", "time": str(e.get("time") or "")[:19], "name": op, "service": parts[0].replace("Microsoft.", ""), "account": sub[1].lower() if sub else "", "region": f"resource group {group[1]}" if group else "",
            "who": who, "person": person, "how": "Azure Resource Manager", "what": [name], "ids": [resource.lower(), name.lower()], "failed": "", "hit": True, "verb": verb, "did": did, "text": (op + " " + resource).lower()}


_AGENTS = ((r"terraform|opentofu", "Terraform"), (r"gcloud|google-cloud-sdk", "the gcloud command line"), (r"mozilla|cloud console|pantheon", "the Google Cloud console"), (r"pulumi", "Pulumi"),
           (r"kube|gke|container-engine", "GKE"), (r"google-api-|googleapis|gl-python|gl-go|gl-java|grpc|gccl", "a script"))


# Google records these in the same log, and they change nothing: running a query, and a program acting as a service account.
GCP_NOISE = re.compile(r"(?i)jobservice\.insert(job)?$|\.actas$|operations\.\w*operation$")


def _gcp(e: dict, n: int) -> dict | None:
    method, resource = str(e.get("operation") or ""), str(e.get("resource") or "")
    parts = method.split(".")
    last = parts[-1]
    if not last or READS.match(last) or GCP_NOISE.search(method):
        return None
    if last[0].isupper():  # CreateServiceAccount, SetIamPolicy
        words = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", last)
        word, noun = words[0].lower(), " ".join(w.lower() if not (w.isupper() and len(w) > 1) else w for w in words[1:]) or _split(parts[-2] if len(parts) > 1 else "")
    else:  # compute.instances.insert, storage.buckets.create, compute.instances.setLabels
        words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+|\d+", last)
        words = words[1:] if words[0].lower() == "bulk" and len(words) > 1 else words  # bulkInsert makes several at once
        word, extra = words[0].lower(), " ".join(w.lower() for w in words[1:])
        noun = (extra + " of the " if extra else "") + _split(parts[-2] if len(parts) > 1 else "")
    verb = ("created" if word in ("insert", "create") else "deleted" if word == "delete" else "stopped" if word in ("stop", "suspend") else
            "deployed" if word in ("deploy", "rollout") or "deploymentmanager" in method.lower() else "changed")
    did = f"{_PAST.get(word, word)} the {noun}".replace("the of the", "the").strip()
    caller = str(e.get("caller") or "")
    robot = caller.endswith("gserviceaccount.com") or not caller
    who = f"service account {caller.split('@')[0]}" if caller and robot else caller or "Google Cloud"
    agent = str(e.get("agent") or "")
    how = next((words for pattern, words in _AGENTS if re.search(pattern, agent, re.I)), "the Google Cloud API")
    name = resource.rstrip("/").rsplit("/", 1)[-1]
    project = re.search(r"projects/([^/]+)", resource)
    return {"id": str(e.get("id") or f"gcp{n}"), "time": str(e.get("time") or "")[:19], "name": method, "service": str(e.get("service") or "").split(".")[0], "account": project[1] if project else "",
            "region": str(e.get("location") or ""), "who": who, "person": not robot, "how": how, "what": [name] if name else [], "ids": [resource.lower(), name.lower()], "failed": str(e.get("failed") or "")[:200],
            "hit": True, "verb": verb, "did": did, "text": (method + " " + resource).lower()}


def events(doc: dict | None, cloud: str) -> list[dict]:
    """Every copied change, newest first, in the shape of audit.event with its own words (did)."""
    turn = _azure if cloud == "azure" else _gcp
    found = [x for n, e in enumerate((doc or {}).get("activity") or []) if isinstance(e, dict) for x in [turn(e, n)] if x and x["time"]]
    return sorted(found, key=lambda x: x["time"], reverse=True)


def validate(raw, today: date) -> dict:
    """The AWS filters without accounts and Regions: the clouds' copies hold one workspace."""
    if not isinstance(raw, dict):
        raise QueryError("unknown activity filter")
    return audit.validate({**{k: v for k, v in raw.items() if k not in ("accounts", "regions")}}, today)


# Words for the cloud itself and its containers: every resource ID holds them, so they name no resource.
PLACES = frozenset("azure microsoft google gcp aws cloud clouds subscription subscriptions project projects resource resources group groups tenant portal console account accounts provider providers zone zones region regions global".split())


def known_names(doc: dict | None, cloud: str, names: list[str]) -> list[str]:
    """The words of a question that can name a resource here: one that appears in the log, or one that looks like a name (web-1, files2).
    A plain word that names nothing in the log (azure, subscription, expensive) is not a name."""
    ids = [i for e in events(doc, cloud) for i in e["ids"]]
    return [n for n in names if n not in PLACES and (any(n in i for i in ids) or re.search(r"[\d._-]", n))]


def search(doc: dict | None, cloud: str, filters: dict, today: date) -> dict:
    f = validate(filters, today)
    wanted, thing = KINDS[f["kind"]], THINGS[cloud].get(f["thing"]) if f["thing"] else None
    hits = []
    for e in events(doc, cloud):
        if not f["start"] <= e["time"][:10] < f["end"] or (wanted is not None and e["verb"] not in wanted):
            continue
        if thing and not re.search(thing, e["text"]) or f["who"] and f["who"] not in e["who"].lower():
            continue
        if f["names"] and not any(n in i for n in f["names"] for i in e["ids"]):
            continue
        hits.append(e)
    return {"events": hits[:MAX_EVENTS], "stacks": [], "hits": len(hits), "accounts": sorted({e["account"] for e in hits if e["account"]})}
