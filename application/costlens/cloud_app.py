"""Application boundary to the configured IAM-protected AgentCore runtime.

Cloud failures never fall back to a different local dataset. No credentials or
AWS endpoint choices are accepted from browser requests.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
import time
import uuid
from .agent.telemetry import traced, trace_headers

_log = logging.getLogger("costlens.cloud")


class CloudUnavailable(RuntimeError):
    pass


def enabled():
    return os.environ.get("COSTLENS_BACKEND", "local").strip().lower() == "cloud"


def local_runtime():
    """Run the AgentCore runtime code in-process against scoped Athena (no AgentCore/Gateway deployment)."""
    return os.environ.get("COSTLENS_RUNTIME", "").strip().lower() == "local"


def aws_writes_enabled():
    """Native AWS Budgets / Cost Anomaly Detection changes are off unless explicitly enabled."""
    return os.environ.get("COSTLENS_AWS_WRITES", "").strip().lower() == "true"


def mode():
    if local_runtime():
        return {"mode":"model","label":"AI-assisted · Athena","detail":"Local agent runtime with scoped Athena tools over the S3 data lake."}
    return {"mode":"model","label":"AI-assisted · Cloud","detail":"AgentCore chat and scoped Athena dashboards."}


class LocalTools:
    """In-process equivalent of the MCP Gateway: the same fixed allow-list and typed dispatch."""

    def __init__(self, backend):
        self.backend = backend

    def initialize(self):
        return {}

    def discover(self):
        from .agent.cloud_tools import NAMES
        return sorted(NAMES)

    def call(self, tool: str, **arguments):
        from .agent.cloud_tools import NAMES, dispatch
        from .workflow.access import CURRENT
        from .workflow.operations import consume
        if "_access_context" in arguments:
            raise PermissionError("Models cannot supply application identity.")
        consume(tool_calls=1)
        context = CURRENT.get()
        if context:
            arguments["_access_context"] = context.to_dict()
        if tool not in NAMES:
            raise PermissionError("tool is outside the fixed allow-list")
        try:
            value = dispatch(self.backend, tool, arguments)
        except ValueError as exc:
            return {"status": "rejected", "reason": "Invalid typed input: " + str(exc)[:300]}
        except (TypeError, KeyError, PermissionError, TimeoutError) as exc:
            _log.warning("tool %s rejected: %s", tool, type(exc).__name__)
            return {"status": "rejected", "reason": "Tool input, configured scope or execution bounds were not satisfied."}
        except RuntimeError as exc:
            _log.warning("tool %s failed: %s", tool, str(exc)[:200])
            raise ValueError("Tool execution failed") from exc
        if not isinstance(value, dict):
            raise ValueError("tool response must be an object")
        return json.loads(json.dumps(value, default=str))


_BACKEND = {}
_BACKEND_LOCK = threading.Lock()
_DIMENSIONS_LOCK = threading.Lock()


def local_backend():
    """One scoped Athena backend per day (the reference date moves with the calendar)."""
    from datetime import date
    from dataclasses import replace
    from .query.athena import AthenaBackend, AthenaScope
    today = date.today().isoformat()
    with _BACKEND_LOCK:
        cached = _BACKEND.get("value")
        from . import lake
        raw = lake.raw() if lake.enabled() else None
        if cached is not None and _BACKEND.get("day") == today and _BACKEND.get("raw") == raw:
            return cached
        raw = raw or os.environ.get("COSTLENS_ATHENA_SCOPE")
        if not raw and os.environ.get("COSTLENS_ATHENA_SCOPE_FILE"):
            with open(os.environ["COSTLENS_ATHENA_SCOPE_FILE"], encoding="utf-8") as handle:
                raw = handle.read()
        if not raw:
            raise CloudUnavailable("COSTLENS_ATHENA_SCOPE or COSTLENS_ATHENA_SCOPE_FILE is not configured")
        config = json.loads(raw)
        scope = AthenaScope.from_dict(config)
        if "reference_date" not in config:
            scope = replace(scope, reference_date=today)
        import boto3
        from botocore.config import Config
        session = boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None, region_name=scope.region)
        sdk = Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 3})
        backend = AthenaBackend(scope, session.client("athena", config=sdk), session.client("glue", config=sdk))
        if cached is not None and not lake.enabled():
            backend._tables = cached._tables
        _BACKEND.update(value=backend, day=today, raw=raw if lake.enabled() else None)
        return backend


_AZURE = {}
AZURE_SECONDS = 1800


def azure_backend():
    """The Azure workspace over the same scoped Athena: subscriptions, currency and tag keys come from the copied export.
    Rebuilt every half hour, so a new subscription or tag appears without a restart."""
    from datetime import date
    from .query.azure_backend import AzureBackend
    aws = local_backend()
    with _BACKEND_LOCK:
        hit = _AZURE.get("value")
        if hit is not None and _AZURE.get("aws") is aws and _AZURE.get("until", 0) > time.monotonic():
            return hit
    try:
        made = AzureBackend.from_aws(aws, date.fromisoformat(aws.scope.reference_date))
    except LookupError as exc:
        raise CloudUnavailable(str(exc)) from exc
    with _BACKEND_LOCK:
        _AZURE.update(value=made, aws=aws, until=time.monotonic() + AZURE_SECONDS)
    return made


def azure_currency() -> str | None:
    """The Azure bill's currency, or None while Azure cannot be read."""
    try:
        return azure_backend().currency
    except CloudUnavailable:
        return None


_GCP = {}


def gcp_backend():
    """The Google Cloud workspace over the same scoped Athena: projects, currency and label keys come from the copied export."""
    from datetime import date
    from .query.gcp_backend import GcpBackend
    aws = local_backend()
    with _BACKEND_LOCK:
        hit = _GCP.get("value")
        if hit is not None and _GCP.get("aws") is aws and _GCP.get("until", 0) > time.monotonic():
            return hit
    try:
        made = GcpBackend.from_aws(aws, date.fromisoformat(aws.scope.reference_date))
    except LookupError as exc:
        raise CloudUnavailable(str(exc)) from exc
    with _BACKEND_LOCK:
        _GCP.update(value=made, aws=aws, until=time.monotonic() + AZURE_SECONDS)
    return made


def gcp_currency() -> str | None:
    """The Google Cloud bill's currency, or None while GCP cannot be read."""
    try:
        return gcp_backend().currency
    except CloudUnavailable:
        return None


def backend():
    """The scoped backend of the cloud this request is about."""
    from . import clouds
    return azure_backend() if clouds.is_azure() else gcp_backend() if clouds.is_gcp() else local_backend()


# Operations whose whole response (status, trace, usage) is returned, including a finished but failed agent run.
WHOLE_RESULT = {"ask", "investigate_recommendation", "recommendation_ask", "whatif_ask", "audit_ask"}


def _accepted(operation, result):
    status = result.get("status")
    if status == "ok":
        return True
    return (operation == "ask" and status == "partial") or (operation in ("investigate_recommendation", "recommendation_ask", "whatif_ask", "audit_ask") and status == "failed")


class Client:
    def __init__(self, sdk=None):
        self.local = local_runtime() and sdk is None
        if self.local:
            return
        self.arn = os.environ.get("COSTLENS_AGENTCORE_RUNTIME_ARN", "")
        match = re.fullmatch(r"arn:aws:bedrock-agentcore:([a-z0-9-]+):(\d{12}):runtime/([A-Za-z0-9_-]+)",self.arn)
        if not match:
            raise CloudUnavailable("Cloud runtime is not configured")
        self.region = match[1]
        if sdk is None:
            import boto3
            from botocore.config import Config
            profile = os.environ.get("COSTLENS_AWS_PROFILE") or None
            sdk = boto3.Session(profile_name=profile,region_name=self.region).client("bedrock-agentcore",
                config=Config(connect_timeout=4,read_timeout=175,retries={"max_attempts":0}))
        self.sdk = sdk

    @traced("application.runtime_request")
    def invoke(self, operation, **arguments):
        try:
            from .workflow.access import CURRENT
            context = CURRENT.get()
            if context is not None:
                arguments["_access_context"] = context.to_dict()
            from . import clouds
            if (clouds.is_azure() or clouds.is_gcp()) and not self.local:
                raise CloudUnavailable(f"{clouds.name()} needs the in-process runtime (COSTLENS_RUNTIME=local).")
            if self.local:
                from .agent.cloud_runtime import invoke
                made = backend()
                currency = clouds.CURRENCY.set(getattr(made, "currency", None) or "USD")  # the answer check accepts this bill's currency only; a step without a bill keeps US dollars
                try:
                    result = json.loads(json.dumps(invoke({"operation": operation, **arguments}, tools=LocalTools(made)), default=str))
                finally:
                    clouds.CURRENCY.reset(currency)
                if not _accepted(operation, result):
                    if operation == "ask":  # the reason is for the operator; the user gets the message
                        _log.warning("answer failed: %s", json.dumps([{k: a.get(k) for k in ("agent", "status", "note", "tools", "turns", "seconds")} for a in result.get("agents") or []], default=str)[:1500])
                    raise CloudUnavailable(result.get("message","Athena runtime did not return a verified result"))
                return result if operation in WHOLE_RESULT else result["result"]
            correlation = trace_headers()
            response = self.sdk.invoke_agent_runtime(agentRuntimeArn=self.arn,runtimeSessionId=str(uuid.uuid4()),
                contentType="application/json",accept="application/json",payload=json.dumps({"operation":operation,**arguments}).encode(),
                **({"traceParent": correlation["traceparent"]} if correlation else {}))
            body = response["response"].read(1_048_577)
            if len(body)>1_048_576:
                raise ValueError("cloud result too large")
            result = json.loads(body)
            if not _accepted(operation, result):
                raise CloudUnavailable(result.get("message","Cloud service did not return a verified result"))
            return result if operation in WHOLE_RESULT else result["result"]
        except CloudUnavailable:
            raise
        except PermissionError as exc:
            from . import clouds
            if clouds.is_azure() or clouds.is_gcp():  # "not available for Azure yet" is the whole answer, not an outage
                raise CloudUnavailable(str(exc)) from exc
            _log.warning("runtime %s failed: %s: %s", operation, type(exc).__name__, str(exc)[:300])
            raise CloudUnavailable("Cloud backend is unavailable. No local data was substituted.") from exc
        except Exception as exc:
            _log.warning("runtime %s failed: %s: %s", operation, type(exc).__name__, str(exc)[:300])
            raise CloudUnavailable("Cloud backend is unavailable. No local data was substituted.") from exc


_QUERIES = {}
_QUERIES_LOCK = threading.Lock()
QUERY_CACHE_SECONDS, QUERY_CACHE_ENTRIES = 600, 200


def query(raw):
    """One dashboard query. Billing data changes about once a day, so an identical query by a user with the same access is
    answered from memory for ten minutes. Only complete answers are kept."""
    from .query import virtual_tags
    from .query.model import CostQuery
    from .workflow.access import CURRENT
    validated = CostQuery.from_dict(raw)
    context = CURRENT.get()
    used = virtual_tags.wanted(validated, virtual_tags.CURRENT.get())
    access = {k: v for k, v in context.to_dict().items() if k != "user_id"} if context else None
    from . import clouds
    key = json.dumps([clouds.current(), validated.to_dict(), used, access, time.strftime("%Y-%m-%d", time.gmtime())], sort_keys=True)
    with _QUERIES_LOCK:
        hit = _QUERIES.get(key)
        if hit and hit[0] > time.monotonic():
            return json.loads(hit[1])
    result = _query(validated, used)
    if result.get("status") == "ok":
        with _QUERIES_LOCK:
            if len(_QUERIES) >= QUERY_CACHE_ENTRIES:
                _QUERIES.clear()
            _QUERIES[key] = (time.monotonic() + QUERY_CACHE_SECONDS, json.dumps(result, default=str))
    return result


def _query(validated, used=None):
    result = Client().invoke("query", query=validated.to_dict(), **({"virtual": used} if used else {}))
    if result.get("status") not in ("ok","insufficient_data"):
        raise CloudUnavailable(result.get("reason","Cloud query was rejected"))
    return result


def dimensions():
    result = Client().invoke("dimensions")
    if result.get("status")!="ok":
        raise CloudUnavailable("Cloud dimensions are unavailable")
    return result["dimensions"]


_DIMENSIONS = {}
DIMENSIONS_SECONDS = 1800


def cached_dimensions():
    """Filter values for this workspace. They change once a day, so repeated questions do not repeat the Athena scan."""
    from . import clouds
    with _DIMENSIONS_LOCK:
        held = _DIMENSIONS.setdefault(clouds.current(), {})
        if held.get("until", 0) < time.monotonic():
            held.update(value=dimensions(), until=time.monotonic() + DIMENSIONS_SECONDS)
        return held["value"]


_DAYS = {}


def cached_days():
    """First and last day with billing data, re-read every half hour. None when unknown, which only removes a hint."""
    from datetime import date
    from . import clouds
    with _DIMENSIONS_LOCK:
        held = _DAYS.setdefault(clouds.current(), {})
        if held.get("until", 0) < time.monotonic():
            try:
                found = status()
                value = (date.fromisoformat(found["data_from"]), date.fromisoformat(found["data_through"])) if found.get("data_from") else None
            except (CloudUnavailable, ValueError, KeyError, TypeError) as exc:
                _log.warning("billing days are unknown: %s", type(exc).__name__)
                return None
            held.update(value=value, until=time.monotonic() + DIMENSIONS_SECONDS)
        return held["value"]


def virtual_values():
    from .query import virtual_tags
    return {key: virtual_tags.values(d) for key, d in virtual_tags.CURRENT.get().items()}


def vocabulary():
    from .agent.interpreter import Vocabulary
    values = cached_dimensions()
    names = lambda key: [item["value"] for item in values.get(key, []) if item.get("value")]
    return Vocabulary(names("service"), {item["value"]: str(item.get("label") or item["value"]) for item in values.get("account", [])},
                      names("region"), names("usage_type"), values.get("tags") or {}, virtual_values())


_STATUS, _STATUS_LOCK = {}, threading.Lock()
STATUS_SECONDS = 300


def status():
    """What data is loaded and up to when. Every page asks on load; it changes once a day, so it is kept for five minutes."""
    from . import clouds
    with _STATUS_LOCK:
        held = _STATUS.setdefault(clouds.current(), {})  # AWS and Azure each have their own status
        if held.get("until", 0) < time.monotonic():
            result = Client().invoke("status")
            if result.get("status") != "ok":
                raise CloudUnavailable("Cloud data status is unavailable")
            held.update(value=result["data_status"], until=time.monotonic() + STATUS_SECONDS)
        return copy.deepcopy(held["value"])


def topology(account=None):
    """The topologies of one account in scope (the first when none is given)."""
    result = Client().invoke("topology", **({"account": account} if account else {}))
    if not isinstance(result, dict) or "topologies" not in result:
        raise CloudUnavailable("The topology could not be read")
    return result


def belonging():
    """Candidate groups of resources that may belong together, or a sentence saying why there are none."""
    result = Client().invoke("belonging")
    if not isinstance(result, dict) or not ({"families", "groups", "clarification"} & set(result)):  # groups: Azure resource groups
        raise CloudUnavailable("The candidates could not be read")
    return result


def suggest_groups(refine=False):
    """Business groups drafted from the bill, or with refine the draft after the AI model's check; or a sentence saying why not."""
    result = Client().invoke("suggest_groups", **({"refine": True} if refine else {}))
    if not isinstance(result, dict) or not ({"groups", "clarification"} & set(result)):
        raise CloudUnavailable("The suggestions could not be read")
    return result


def virtual_preview(definition):
    result = Client().invoke("virtual", definition=definition)
    if result.get("status") != "ok":
        raise CloudUnavailable("The preview could not be read from the bill")
    return result["preview"]


def stopped_servers():
    """Stopped servers, the cost of what stays with them, and the places that could not be read. None without a read-only role."""
    result = Client().invoke("stopped")
    if result.get("status") == "unavailable":
        return None
    if result.get("status") != "ok":
        raise CloudUnavailable("The stopped servers could not be read")
    return result


def whatif_sections(account=""):
    result = Client().invoke("sections", **({"account": account} if account else {}))
    if result.get("status") != "ok":
        raise CloudUnavailable("The bill could not be read for this what-if")
    return {**result["facts"], "accounts": result.get("accounts") or []}


def whatif_facts(filters, words, topic, section="", kind="", find="", page=1):
    from .query import virtual_tags
    known = virtual_tags.CURRENT.get()
    used = {k[5:]: known[k[5:]] for k in filters if k.startswith("vtag:") and k[5:] in known}
    result = Client().invoke("whatif", filters=filters, words=words, topic=topic, **{k: v for k, v in (("section", section), ("kind", kind), ("find", find), ("page", page if page > 1 else 0), ("virtual", used)) if v})
    if result.get("status") != "ok":
        raise CloudUnavailable("The bill could not be read for this what-if")
    return result["facts"]


_CHECKS = {}
CHECK_SECONDS = 300


def live_checks(items, action, off=None, zone=0, lines=None, trails=False):
    """Live checks of up to 12 resources, kept for five minutes. None when no read-only role is configured."""
    from .workflow.access import CURRENT
    context = CURRENT.get()
    key = json.dumps([items, action, off, zone, trails, context.to_dict() if context else None], sort_keys=True, default=str)
    with _QUERIES_LOCK:
        hit = _CHECKS.get(key)
        if hit and hit[0] > time.monotonic():
            return json.loads(hit[1])
    result = Client().invoke("checks", items=items, action=action, zone=zone, lines=lines or {}, trails=trails, **({"off": off} if off else {}))
    if result.get("status") != "ok":
        return None
    with _QUERIES_LOCK:
        if len(_CHECKS) >= QUERY_CACHE_ENTRIES:
            _CHECKS.clear()
        _CHECKS[key] = (time.monotonic() + CHECK_SECONDS, json.dumps(result["checks"], default=str))
    return result["checks"]


def account_names():
    """Names of every account in the organisation, as the activity records know them; empty when they cannot be read."""
    try:
        return Client().invoke("names", places=[]).get("accounts") or {}
    except CloudUnavailable:
        return {}


def resource_names(places):
    try:
        return Client().invoke("names", places=places).get("names") or {}
    except CloudUnavailable:  # names are a convenience; the IDs are always shown
        return {}


def activity(filters):
    """Changes that match, from the organisation trail. None when no trail is connected. Not cached: records arrive every few minutes."""
    result = Client().invoke("audit", filters=filters)
    if result.get("status") == "unavailable":
        return None
    if result.get("status") != "ok":
        raise CloudUnavailable(result.get("reason", "The activity records could not be read"))
    return result


def ask_what_if(conn, question, context, user_id, conversation, past, operation="whatif_ask", label="What-if"):
    from .agent import session
    if session.tokens_this_month(conn) >= session.monthly_token_cap():
        raise CloudUnavailable("The monthly model limit has been reached. No model request was made.")
    started = time.monotonic()
    result = Client().invoke(operation, question=question, context=context, history=past)
    session.record_run(conn, user_id, conversation, label + " · " + (result.get("model") or "model"), question,
                       {**result, "answer": result["message"] if result.get("status") == "ok" else ""}, int((time.monotonic() - started) * 1000))
    return result


def list_prices(wanted):
    result = Client().invoke("prices", wanted=wanted)
    if result.get("status") != "ok":
        raise CloudUnavailable("The AWS price list could not be read")
    return result["prices"]


def _measured(spec):
    """What the bill query needs from a written goal. The target is left out, so changing it reuses the cached sums."""
    return {**spec, "target": "0"}


def kpi_facts(group="", goals=()):
    from .query import kpis, virtual_tags
    from .query.model import QueryError
    known = virtual_tags.CURRENT.get()
    if group.startswith("vtag:") and group[5:] not in known:
        raise QueryError("This business group no longer exists.")
    used = {name: known[name] for name in {kpis.owner_tag(known), group[5:] if group.startswith("vtag:") else None} - {None}}
    result = Client().invoke("kpis", group=group, **({"virtual": used} if used else {}), **({"goals": [{"id": g["id"], "spec": _measured(g["spec"])} for g in goals]} if goals else {}))
    if result.get("status") != "ok":
        raise CloudUnavailable("The KPI figures could not be read from the bill")
    return result["facts"], result["tracker"]


def kubernetes_facts(days):
    result = Client().invoke("kubernetes", days=days)
    if result.get("status") != "ok":
        raise CloudUnavailable("Kubernetes costs could not be read from the bill")
    return result["facts"]


def ai_cost_facts(days):
    from .query import aicost, kpis, virtual_tags
    known = virtual_tags.CURRENT.get()
    used = {name: known[name] for name in {kpis.owner_tag(known), next((a for a in aicost.APPS if a in known), None)} - {None}}
    result = Client().invoke("aicost", days=days, **({"virtual": used} if used else {}))
    if result.get("status") != "ok":
        raise CloudUnavailable("AI costs could not be read from the bill")
    return result["facts"]



def showback_facts(month, definition):
    from . import clouds
    from .query import environment_facts
    shared = environment_facts.get(clouds.current())["shared"]  # accounts an administrator marked as shared in Memory
    result = Client().invoke("showback", month=month, definition=definition, **({"shared": shared} if shared else {}))
    if result.get("status") != "ok":
        raise CloudUnavailable("The bill could not be read from the data lake")
    return result["facts"]


def bill_facts(month):
    result = Client().invoke("bill", month=month)
    if result.get("status") != "ok":
        raise CloudUnavailable("The bill could not be read from the data lake")
    return result["facts"]


def gcp_facts(period):
    result = Client().invoke("gcp", period=period)
    if result.get("status") != "ok":
        raise CloudUnavailable("Google Cloud costs could not be read from the data lake")
    return result["facts"]


def azure_facts(period):
    result = Client().invoke("azure", period=period)
    if result.get("status") != "ok":
        raise CloudUnavailable("Azure costs could not be read from the data lake")
    return result["facts"]

_ROLE = {}


def own_role() -> str | None:
    """The role that CostLens itself calls the model with, as the bill names it."""
    if "name" not in _ROLE:
        try:
            import boto3
            found = re.search(r":assumed-role/([^/]+)/", boto3.client("sts", region_name=os.environ.get("AWS_REGION", "us-east-1")).get_caller_identity()["Arn"])
            _ROLE["name"] = found[1] if found else None
        except Exception:  # noqa: BLE001 - without it the comparison with the bill is left out
            return None
    return _ROLE["name"]


def opportunities():
    result = Client().invoke("opportunities",account="")
    if result.get("status")!="ok":
        raise CloudUnavailable("Cloud opportunities are unavailable")
    return result


def optimization(view="overview", group="", value=""):
    """One view of the Optimize report. group: the business group whose values are the applications."""
    from . import clouds
    more = {}
    if group:
        from .query import virtual_tags
        known = virtual_tags.CURRENT.get()
        if group not in known:
            raise ValueError("This business group no longer exists.")
        more = {"virtual": {group: known[group]}, **({"value": value} if value else {})}
    result=Client().invoke("optimization", view=view, **more)
    if result.get("status") == "rejected":
        raise ValueError(result.get("reason", "Invalid optimization view"))
    if result.get("status")!="ok":
        # Azure says why (for example no cost yet); the AWS message stays generic
        raise CloudUnavailable(result.get("reason") if (clouds.is_azure() or clouds.is_gcp()) and result.get("reason") else "Cloud optimization analysis is unavailable")
    return result["summary"]


def waste_first(conn, plan_type=None, region="", commitment=None):
    """What the open Optimize recommendations would remove, asked before a commitment is bought (query/waste_first.py). A recommendation
    a person decided to keep, or marked as wrong, is not waste. AWS only so far."""
    from .query import waste_first as rules
    kept = {r[0] for r in conn.execute("SELECT recommendation_id FROM decisions WHERE status IN ('kept', 'wrong')")}
    return rules.summary(optimization("waste"), kept, plan_type, region, commitment)


def safety(ids, outcomes=None):
    """Go ahead, check first or keep, for up to twelve recommendations: a live read-only check, and what people recorded."""
    from .query import safety as rules
    result = Client().invoke("safety", ids=ids)
    if result.get("status") != "ok":
        raise CloudUnavailable("The safety check is unavailable")
    return rules.verdicts(result["known"], result["checks"], outcomes, result["why"], bool(result.get("read")))


def resource_costs(resources, group=""):
    """What the resources cost on the bill over the last 30 days. group: the business group whose values are the applications."""
    more = {}
    if group:
        from .query import virtual_tags
        known = virtual_tags.CURRENT.get()
        if group not in known:
            raise ValueError("This business group no longer exists.")
        more = {"virtual": {group: known[group]}}
    result = Client().invoke("resource_costs", resources=resources, **more)
    if result.get("status") == "rejected":
        raise ValueError(result.get("reason", "Invalid resources"))
    if result.get("status") != "ok":
        raise CloudUnavailable("The cost of these resources is unavailable")
    return result


def code_prices(asks):
    """AWS list prices for resources that exist only as code: one decimal text or None per ask."""
    result = Client().invoke("code_prices", asks=asks)
    if result.get("status") != "ok":
        raise CloudUnavailable("The AWS price list could not be read")
    return result["prices"]


def resource_days(resources):
    """The cost of each resource day by day over the last 95 days: [{day: nanos} or None]."""
    result = Client().invoke("resource_costs", resources=resources, daily=True)
    if result.get("status") != "ok":
        raise CloudUnavailable("The cost of these resources is unavailable")
    return result["days"]


def governance():
    result = Client().invoke("governance")
    if result.get("status") != "ok":
        raise CloudUnavailable("Cloud governance analysis is unavailable")
    return result["summary"]


def commitments(page, params):
    """One Commitments console page (Savings Plans / Reservations), read-only and payer level."""
    result = Client().invoke("commitments", page=page, params=params)
    if result.get("status") == "rejected":
        raise ValueError(str(result.get("reason") or "Invalid commitments selection").removeprefix("Invalid typed input: "))
    if result.get("status") != "ok":
        raise CloudUnavailable("Cloud commitments data is unavailable")
    return result["summary"]


OWNER_TAG_KEYS = ("owner", "owner_email", "owner-email", "owneremail", "contact", "createdby", "created_by", "created-by", "team")


def owner_from_tags(rec):
    """The owner tag (Azure tag, Google label) on the recommendation's resource in the last 30 days of the bill: {"tag", "value",
    "email"}, or {}. A tag can be out of date (someone left, or moved team), so the page offers it to change, never as final."""
    import re
    from datetime import date, timedelta
    ids = [str(v) for v in dict.fromkeys((rec.get("resource_arn"), rec.get("resource_id"))) if v]
    try:
        tags = (cached_dimensions() or {}).get("tags") or {}
    except CloudUnavailable:
        return {}
    keys = sorted((k for k in tags if k.lower() in OWNER_TAG_KEYS), key=lambda k: OWNER_TAG_KEYS.index(k.lower()))
    if not ids or not keys:
        return {}
    today = date.today()
    found = {}
    for key in keys[:3]:
        try:
            result = query({"start": (today - timedelta(days=30)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": "tag:" + key,
                            "granularity": "total", "filters": {"resource": ids}})
        except (CloudUnavailable, ValueError):
            continue
        value = next((s["name"] for s in result.get("series", []) if s.get("name") and not s["name"].startswith("(")), "")
        if value:
            email = re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}", value.strip())
            found = found or {"tag": key, "value": value[:200]}
            if email:  # an address is the owner; anything else (a team name) is shown as a hint
                return {"tag": key, "value": value[:200], "email": value.strip().lower()}
    return found


def owner_brief(facts):
    """A short AI summary for a resource owner, made from the decision's facts; "" when the model cannot write one safely."""
    try:
        result = Client().invoke("owner_brief", facts=facts)
    except Exception:  # noqa: BLE001 - the owner still gets the facts
        return ""
    return str(result.get("brief") or "") if isinstance(result, dict) else ""


def compile_goal(instruction):
    """Words to a checked goal, or a question back when the words cannot be measured from the bill."""
    result = Client().invoke("compile_goal", instruction=instruction)
    if not isinstance(result, dict) or not ({"goal", "clarification"} & set(result)):
        raise CloudUnavailable("The goal could not be read")
    return result


def compile_policy(instruction):
    result = Client().invoke("compile_policy", instruction=instruction)
    if "policy" not in result:
        raise ValueError(result.get("clarification", "Describe the resource and violation condition."))
    return result["policy"]


def investigate_recommendation(conn, recommendation_id, user_id):
    """Run the agent investigation for one recommendation and keep it with the recommendation (and in Agent runs)."""
    from .agent import session
    from . import recommendation_reviews as reviews
    reviews.valid_id(recommendation_id)
    if session.tokens_this_month(conn) >= session.monthly_token_cap():
        raise CloudUnavailable("The monthly model limit has been reached. No model request was made.")
    started = time.monotonic()
    question = f"Investigate recommendation {recommendation_id}"
    try:
        result = Client().invoke("investigate_recommendation", recommendation_id=recommendation_id)
    except CloudUnavailable as exc:
        if "not in the current Optimize report" in str(exc) or "not available" in str(exc):
            raise
        session.record_run(conn, user_id, None, "Recommendation investigation", question,
                           {"status": "failed", "usage_complete": False, "note": "Remote execution failed; usage could not be recovered."},
                           int((time.monotonic() - started) * 1000))
        raise
    run_id = session.record_run(conn, user_id, None, "Recommendation investigation · " + (result.get("model") or "model"), question,
                                {**result, "answer": result.get("message", ""), "turns": result.get("turns", 0)}, int((time.monotonic() - started) * 1000))
    saved = reviews.save_investigation(conn, user_id, recommendation_id, result, run_id)
    return {**saved, "estimated_cost": session.estimate(result.get("input_tokens", 0), result.get("output_tokens", 0), result.get("trace", [])),
            "playbook": result.get("playbook"), "tier": result.get("tier"), "note": None if result.get("status") == "ok" else result.get("note")}


def ask_recommendation(conn, recommendation_id, question, user_id):
    """A question about one recommendation, answered from evidence and kept with the investigation."""
    from .agent import session
    from . import recommendation_reviews as reviews
    reviews.valid_id(recommendation_id)
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 1000:
        raise ValueError("Ask a question of at most 1000 characters.")
    if session.tokens_this_month(conn) >= session.monthly_token_cap():
        raise CloudUnavailable("The monthly model limit has been reached. No model request was made.")
    question, started, latest = question.strip(), time.monotonic(), reviews.latest(conn, recommendation_id)
    past = [m for q in reviews.questions(conn, recommendation_id)[-3:] for m in ({"role": "user", "content": q["question"]}, {"role": "assistant", "content": q["answer"]}) if q["status"] == "ok"]
    result = Client().invoke("recommendation_ask", recommendation_id=recommendation_id, question=question, investigation=(latest or {}).get("answer", ""), history=past)
    run_id = session.record_run(conn, user_id, None, "Recommendation question · " + (result.get("model") or "model"), question,
                                {**result, "answer": result.get("message", ""), "turns": result.get("turns", 0)}, int((time.monotonic() - started) * 1000))
    return reviews.save_question(conn, user_id, recommendation_id, question, result, run_id)


def anomaly_detail(conn, anomaly_id):
    """The one finding whose root cause the user asked for, as (text for the agent, the bill query that starts the analysis);
    CloudUnavailable with the reason when it cannot be read."""
    from . import clouds
    if clouds.is_azure() or clouds.is_gcp():
        from . import azure_anomalies
        try:
            with azure_anomalies.using("gcp" if clouds.is_gcp() else "azure"):
                return azure_anomalies.detail(conn, anomaly_id)
        except azure_anomalies.AlertError as exc:
            raise CloudUnavailable(str(exc)) from exc
    from . import aws_anomalies
    try:
        return aws_anomalies.backend().detail(anomaly_id)
    except aws_anomalies.AnomalyError as exc:
        raise CloudUnavailable(str(exc)) from exc


def ask(conn,question,previous,user_id,conversation,past,on_event=None,anomaly_id=None):
    from .agent import session
    if session.tokens_this_month(conn)>=session.monthly_token_cap():
        raise CloudUnavailable("The monthly model limit has been reached. No model request was made.")
    notes = [m["text"] for m in session.list_memories(conn,user_id)]
    from . import clouds
    from .workflow import architecture
    if clouds.is_azure():  # each workspace's agent is given its own remembered map
        try:
            from .query.azure_policy_costs import money
            currency = azure_currency() or "USD"
            known = architecture.brief(conn, "azure", lambda nanos: money(nanos, currency))
        except Exception:  # noqa: BLE001 - the question is answered without it
            known = ""
    elif clouds.is_gcp():  # the GCP map, once Topology remembers one; never the AWS map
        try:
            from .query.azure_policy_costs import money
            currency = gcp_currency() or "USD"
            known = architecture.brief(conn, "gcp", lambda nanos: money(nanos, currency))
        except Exception:  # noqa: BLE001 - the question is answered without it
            known = ""
    else:
        known = architecture.brief(conn)
    told = ""
    try:  # Memory: what an administrator stated about the accounts, for every agent
        from .workflow import environment
        if environment.stated(conn) or environment.notes(conn):  # the account names are asked for only when there is something to tell
            told = environment.brief(conn, {a["value"]: a["label"] for a in cached_dimensions().get("account", [])})[:6000]
    except Exception:  # noqa: BLE001 - the question is answered without it
        told = ""
    found = ""
    if clouds.is_azure() or clouds.is_gcp():  # what the hourly anomaly check found, so "why did it go up?" starts from it
        from . import azure_anomalies
        try:
            with azure_anomalies.using("gcp" if clouds.is_gcp() else "azure"):
                found = azure_anomalies.brief(conn)
        except Exception:  # noqa: BLE001 - the question is answered without them
            found = ""
    chosen, opening = anomaly_detail(conn, anomaly_id) if anomaly_id else ("", None)  # Root cause on the Anomalies page: the finding to explain
    if on_event:
        from .agent.coordinator import plan
        if chosen:
            on_event({"type":"step","text":"Reading the anomaly and the bill around it…"})
        elif clouds.is_azure():
            on_event({"type":"step","text":"Investigating the Azure cost export…"})
        elif clouds.is_gcp():
            on_event({"type":"step","text":"Investigating the Google Cloud billing export…"})
        else:
            names = ", ".join(agent.title() for agent in plan(question))
            on_event({"type":"step","text":f"Coordinator routed this to {names}. Investigating cloud evidence through AgentCore…"})
    started = time.monotonic()
    try:
        response = Client().invoke("ask",question=question,previous=previous,history=past,notes=notes,**({"architecture":known} if known else {}),**({"environment":told} if told else {}),
                                   **({"anomalies":found} if found else {}),**({"anomaly":chosen,"anomaly_query":opening} if chosen else {}))
    except CloudUnavailable:
        session.record_run(conn,user_id,conversation,"AgentCore scoped investigator",question,
            {"status":"failed", "usage_complete":False, "note":"Remote execution failed; usage could not be recovered."}, int((time.monotonic()-started)*1000))
        raise
    if chosen and response.get("status") not in (None, "ok"):  # the analysis did not finish: say why, and give what the check already found
        response["message"] = (response.get("message") or "The AI analysis did not finish.").strip() + (
            "\n\nWhat the anomaly check already found (not yet explained by the AI analysis):\n"
            + "\n".join(line for line in chosen.splitlines() if line.startswith(("What rose", "Dates", "Impact", "- ", "Change found", "Owner"))))
    recorded = {**response,"answer":response["message"],"turns":len(response.get("trace",[]))+1}
    run_id = session.record_run(conn,user_id,conversation,"AgentCore · model gateway",question,recorded,int((time.monotonic()-started)*1000))
    response.update(run_id=run_id,memories_used=len(notes),result=None,
                    estimated_cost=session.estimate(response.get("input_tokens",0),response.get("output_tokens",0),response.get("trace",[])),
                    backend="cloud",
                    interpretation={"status":"ok","module":"investigator","understood":[],"assumptions":[],"query":None})
    return response
