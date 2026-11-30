"""Authenticated workflow API, kept separate from legacy dashboard mutations."""
import json
import os
from datetime import date
from uuid import uuid4

from . import storage, actions, resources, governance, savings, economics, commitments, plan_review, normalization
from .. import cloud_app
from ..agent import optimize, govern
from ..store import transaction


def reports(conn):
    native = conn.execute("SELECT 1 FROM wf_objects WHERE kind='delivery' AND json_extract(payload,'$.source_kind')='cur' AND json_extract(payload,'$.status')='active' LIMIT 1").fetchone()
    if native:
        return optimize.summary(conn), govern.summary(conn)
    return (cloud_app.optimization(), cloud_app.governance()) if cloud_app.enabled() else (optimize.summary(conn), govern.summary(conn))


def synchronize(conn, context):
    optimization, governance_report = reports(conn)
    resources.synchronize(conn, context, optimization, governance_report)
    with transaction(conn):
        if context.role == "administrator":
            governance.migrate_legacy(conn, context)
            actions.migrate_legacy(conn, context, optimization)
        normalization.synchronize(conn, context)
        governance.evaluate(conn, context)
    return optimization, governance_report


def _activity(conn, context):
    return [{**dict(row), "detail": json.loads(row["detail"])} for row in
            conn.execute("SELECT * FROM wf_events ORDER BY id DESC LIMIT 2000")
            if context.permits(row["account_id"], row["team"])][:200]


def dispatch(conn, context, method, path, data=None, query=None):
    data, query = data or {}, query or {}
    context.require("read")
    part = path.removeprefix("/api/workflow/").strip("/").split("/")
    name = part[0]
    if name == "onboarding":
        from . import onboarding
        return onboarding.dispatch(conn, context, method, part[1:], data)
    from . import stages
    stage = {"overview": "actions", "actions": "actions", "activity": "actions", "savings": "savings", "verify-savings": "savings",
             "resources": "resources", "policies": "governance", "violations": "governance", "exceptions": "governance", "evaluate": "governance",
             "allocation": "economics", "allocation-rules": "economics", "metrics": "economics", "scenarios": "commitments", "native-commitments": "commitments", "commitment-reports": "commitments",
             "commitment-evidence": "commitments", "change-previews": "previews", "efficiency": "efficiency", "triage": "triage", "architecture": "architecture", "context": "architecture"}.get(name, "foundations")
    if stage not in stages():
        raise PermissionError("This workflow stage has not been enabled for this installation.")
    if name == "triage":
        from . import triage
        return triage.dispatch(conn, context, method, part[1:], data, query)
    if name == "architecture":
        from . import architecture
        return architecture.dispatch(conn, context, method, part[1:], data)
    if name == "context":
        from . import context as product_context
        return product_context.dispatch(conn, context, method, part[1:], data, query)
    if method == "GET":
        if name == "optimization" and len(part) == 1:
            from . import optimization as coverage
            values = query.get("service", ["all"])
            if len(values) != 1:
                raise ValueError("Select one optimization service.")
            if context.unrestricted:
                optimization_report, governance_report = reports(conn)
                resources.synchronize(conn, context, optimization_report, governance_report)
            return coverage.report(conn, context, values[0])
        if name == "commitment-reports" and len(part) == 1:
            from .aws_commitments import reports as commitment_reports
            return commitment_reports(context, query)
        if name == "jobs":
            context.require("admin")
            return {"records": [dict(row) for row in conn.execute("SELECT id,kind,status,attempts,available_at,lease_until,last_error,updated_at FROM wf_jobs ORDER BY updated_at DESC LIMIT 100")]}
        if name == "resources" and len(part) == 3 and part[2] == "spend":
            resource = storage.get(conn, "resource", part[1])
            context.check(resource)
            start, end = query.get("start", [""])[0], query.get("end", [""])[0]
            a, b = economics.period(start, end)
            if context.teams:
                raise PermissionError("Resource billing queries require account-scoped access until billing team attribution is configured.")
            if cloud_app.enabled():
                return cloud_app.Client().invoke("workflow", tool="measure_resource", arguments=dict(account=resource["account_id"], resource=resource["resource_id"], start=start, end=end))
            result = savings.LocalEvidence(conn).measure(resource["account_id"], resource["resource_id"], a, b)
            return dict(result, usage=str(result["usage"]), status="ok", start=start, end=end)
        if name == "overview":
            rows = storage.objects(conn, "action", context)
            return dict(summary=actions.summary(rows), actions=rows, access=context.to_dict(),
                        teams=[dict(team=team or "Unallocated", **actions.summary([r for r in rows if r["team"] == team])) for team in sorted({r["team"] for r in rows})],
                        notifications=[n for n in storage.objects(conn, "notification", context) if not n.get("read") and (not n["recipient"] or n["recipient"] == context.user_id)])
        if name == "findings":
            native = storage.objects(conn, "finding", context)
            if not context.unrestricted:
                return {"findings": native+[f for r in storage.objects(conn, "resource", context) for f in r.get("opportunities", [])]}
            optimization, _ = synchronize(conn, context)
            return {"findings": native+[f for f in optimization.get("opportunities", []) if context.permits(f["account_id"], f.get("team", ""))]}
        kinds = {"actions": "action", "resources": "resource", "policies": "policy", "violations": "violation",
                 "scenarios": "scenario", "change-previews": "plan_review", "sources": "delivery", "rates": "price", "metrics": "business_metric", "commitment-evidence": "commitment_evidence", "native-commitments": "native_commitments"}
        if name in kinds:
            if len(part) == 2:
                row = storage.get(conn, kinds[name], part[1])
                context.check(row)
                if name == "actions" and row.get("source") == "optimization":
                    from . import optimization as coverage
                    latest = coverage.resolve_finding(conn, context, row["source_id"])
                    if latest is None:
                        retained = storage.get(conn, "evidence", row["evidence_ref"])
                        latest = dict(retained, blockers=["The source finding is no longer supported by the available evidence."],
                                      evidence_version="unavailable")
                    with transaction(conn):
                        row = actions.refresh(conn, row, latest)
                history = [dict(r) for r in conn.execute("SELECT version,actor,created_at FROM wf_revisions WHERE kind=? AND id=? ORDER BY version DESC",
                                                         (kinds[name], part[1]))]
                if name == "resources":
                    linked_actions = [a for a in storage.objects(conn, "action", context) if (a["account_id"], a["resource_id"]) == (row["account_id"], row["resource_id"])]
                    row = dict(row, actions=linked_actions, policies=[v for v in storage.objects(conn, "violation", context) if v["resource_key"] == row["id"]],
                               telemetry=[m for m in storage.objects(conn, "resource_telemetry", context) if m.get("resource_id") == row["resource_id"] and m["account_id"] == row["account_id"]])
                if name == "actions" and row.get("evidence_ref"):
                    supporting = storage.get(conn, "evidence", row["evidence_ref"])
                    row = dict(row, supporting_evidence=supporting)
                result = {"record": row, "history": history}
                if name == "actions":
                    transitions = actions.TRANSITIONS[row["status"]]
                    if context.role == "viewer":
                        transitions = set()
                    elif context.role == "operator":
                        transitions = transitions - {"approved"}
                    result["allowed_transitions"] = sorted(transitions)
                return result
            return {"records": storage.objects(conn, kinds[name], context)}
        if name == "activity":
            return {"events": _activity(conn, context)}
        if name == "savings":
            rows = storage.objects(conn, "action", context)
            return {"summary": actions.summary(rows), "assessments": storage.objects(conn, "assessment", context),
                    "teams": [dict(team=team or "Unallocated", **actions.summary([r for r in rows if r["team"] == team])) for team in sorted({r["team"] for r in rows})]}
        if name == "allocation":
            start, end = query.get("start", [""])[0], query.get("end", [""])[0]
            economics.period(start, end)
            if cloud_app.enabled():
                from .operations import cached
                deliveries = storage.objects(conn, "delivery", context)
                generation = storage.digest(deliveries) if deliveries else None
                result = cached(conn, context, ["allocation_costs", start, end], generation,
                                lambda: cloud_app.Client().invoke("workflow", tool="allocation_costs", arguments={"start": start, "end": end}))
                if result.get("status") != "ok":
                    raise ValueError(result.get("reason", "Allocation evidence is unavailable."))
                rows = result["rows"]
            else:
                rows = economics.local_cost_rows(conn, start, end, context)
            from .operations import cached
            metric = query.get("metric", [""])[0]
            generation = storage.digest([rows, storage.get(conn, "allocation", "current"), storage.objects(conn, "business_metric", context)])
            result = cached(conn, context, ["allocation", start, end, metric], generation, lambda: economics.allocate(conn, context, rows, start, end, metric))
            # Publish a reproducible derived assessment for the Visualize agent.
            # Multi-account aggregates remain visible only to unrestricted users.
            if context.unrestricted and not context.teams:
                identity = storage.digest([start, end, metric])[:32]
                old = storage.get(conn, "allocation_result", identity)
                if not old or old.get("generation") != generation:
                    with transaction(conn):
                        storage.put(conn, "allocation_result", identity, dict(result, generation=generation),
                                    "allocation-evaluator", old["version"] if old else 0)
            return result
        if name == "allocation-rules":
            context.require("admin")
            return storage.get(conn, "allocation", "current") or {"rules": [], "version": 0}
        if name == "efficiency":
            from .operations import efficiency
            return efficiency(conn, context)
        raise ValueError("Unknown workflow view.")
    if method != "POST":
        raise ValueError("Workflow changes use POST.")
    context.require("write")
    # Fetch external evidence before opening a SQLite write transaction.
    evidence = None
    if name == "optimization" and part[1:] == ["refresh"]:
        from . import optimization as coverage
        evidence = coverage.prepare_refresh(context, data)
    if name == "actions" and len(part) == 1:
        source = data.get("source", "optimize")
        if source == "optimize":
            optimization = reports(conn)[0] if context.unrestricted else {"opportunities": [f for r in storage.objects(conn, "resource", context) for f in r.get("opportunities", [])]}
            evidence = next((f for f in optimization.get("opportunities", []) if f["id"] == data.get("finding_id")), None)
            evidence = evidence or storage.get(conn, "finding", data.get("finding_id", ""))
        elif source == "optimization":
            from . import optimization as coverage
            evidence = coverage.resolve_finding(conn, context, data.get("finding_id", ""))
        elif source == "govern":
            violation = storage.get(conn, "violation", data.get("finding_id", ""))
            context.check(violation)
            policy = storage.get(conn, "policy", violation["policy_id"])
            policy = {**policy, **(policy.get("effective") or {})}
            evidence = dict(violation, title=policy["instruction"], service=policy["spec"]["service"], action="Review policy violation",
                            action_plan="Review supporting configuration and choose an appropriate remediation.", counted=False)
        elif source == "scenario":
            scenario = storage.get(conn, "scenario", data.get("finding_id", ""))
            context.check(scenario)
            evidence = dict(scenario, title=scenario.get("name", "Review commitment proposal"), service="Savings Plans",
                            action="Purchase proposal", counted=False, action_plan="Review eligible demand, coverage and term before purchasing externally.")
        elif source == "preview":
            preview = storage.get(conn, "plan_review", data.get("finding_id", ""))
            context.check(preview)
            evidence = dict(preview, title="Review proposed infrastructure change", service="Terraform", action="Change preview", counted=False,
                            action_plan="Review the sanitized cost preview, unknown charges and policy findings before applying externally.", evidence_version=preview["version"])
        if evidence is None:
            raise ValueError("Select an existing supported finding.")
    if name == "policies" and data.get("instruction"):
        spec = governance.compile_instruction(data["instruction"], cloud_app.compile_policy if cloud_app.enabled() else None)
    else:
        spec = None
    if name == "policies" and len(part) == 2 and part[1] == "preview":
        return governance.preview(spec, storage.objects(conn, "resource", context))
    if name == "resources" and len(part) == 3 and part[2] in ("refresh", "metrics"):
        resource = storage.get(conn, "resource", part[1])
        context.check(resource, "write")
        if resource.get("synthetic"):
            raise ValueError("Synthetic resource identifiers cannot be sent to AWS configuration APIs.")
        arguments = dict(service=resource["service"], account=resource["account_id"], region=resource["region"], resource=resource["resource_id"])
        tool = "storage_lens_metrics" if part[2] == "metrics" and resource["service"] == "s3" else "resource_metrics" if part[2] == "metrics" else "resource_configuration"
        if tool == "storage_lens_metrics":
            arguments.pop("service")
        result = cloud_app.Client().invoke("workflow", tool=tool, arguments=arguments) if cloud_app.enabled() else None
        if result is None:
            from .collectors import configured
            collector = configured()
            if tool == "storage_lens_metrics":
                definitions = json.loads(os.environ.get("COSTLENS_COLLECTOR_CONFIG", "{}")).get("storage_lens", {}).get(resource["resource_id"], [])
                result = dict(status="ok", evidence=collector.storage_lens(arguments["account"], arguments["region"], arguments["resource"], definitions))
            else:
                result = dict(status="ok", evidence=getattr(collector, "metrics" if part[2] == "metrics" else "configuration")(**arguments))
        if result.get("status") != "ok":
            raise ValueError(result.get("reason", "Configuration evidence is unavailable."))
        evidence = result["evidence"]
    if name == "native-commitments":
        context.check({"account_id": data.get("account_id", "")})
        arguments = dict(account=data["account_id"], region=data["region"], start=data["start"], end=data["end"])
        economics.period(arguments["start"], arguments["end"])
        if cloud_app.enabled():
            response = cloud_app.Client().invoke("workflow", tool="native_commitments", arguments=arguments)
            if response.get("status") != "ok":
                raise ValueError(response.get("reason", "AWS commitment evidence is unavailable."))
            evidence = response["evidence"]
        else:
            from .collectors import configured
            evidence = configured().commitments(**arguments)
    rates = None
    price_warnings = []
    if name == "change-previews":
        context.check({"account_id": data.get("account_id", "")})
        rates = storage.objects(conn, "price", context)
        if os.environ.get("COSTLENS_NATIVE_PRICING") == "true":
            from .pricing import PriceEvidence
            import boto3
            try:
                rates, price_warnings = PriceEvidence(boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None).client("pricing", region_name="us-east-1")).for_plan(data.get("plan"), data.get("region", ""))
            except Exception as exc:
                price_warnings = ["AWS pricing is unavailable ("+type(exc).__name__+"). Only existing dated quotes can be used."]

    def operation():
        if name == "optimization" and part[1:] == ["refresh"]:
            return coverage.save_refresh(conn, context, data, evidence)
        if name == "native-commitments":
            identity = storage.digest(arguments)[:32]
            old = storage.get(conn, "native_commitments", identity)
            return storage.put(conn, "native_commitments", identity, evidence, context.user_id, old["version"] if old else 0)
        if name == "resources" and len(part) == 3 and part[2] == "metrics":
            old = storage.get(conn, "resource_telemetry", resource["id"])
            return storage.put(conn, "resource_telemetry", resource["id"], dict(evidence, team=resource.get("team", "")), context.user_id, old["version"] if old else 0)
        if name == "resources" and len(part) == 3 and part[2] == "refresh":
            row = resources.record(conn, context, evidence)
            governance.evaluate(conn, context)
            return row
        if name == "actions":
            if len(part) == 1:
                return actions.create(conn, context, evidence, data.get("source", "optimize"))
            if part[1] != "bulk":
                current = storage.get(conn, "action", part[1])
                context.check(current, "write")
                if current.get("source") == "optimization" and data.get("changes", {}).get("status") in ("approved", "implemented"):
                    from . import optimization as coverage
                    latest = coverage.resolve_finding(conn, context, current["source_id"])
                    if latest is None or actions.evidence_hash(latest) != current["evidence_hash"] or latest.get("blockers"):
                        raise ValueError("The source evidence changed or is unavailable. Reopen the action and review it again.")
            if part[1] == "bulk":
                if not isinstance(data.get("items"), list) or not 1 <= len(data["items"]) <= 100:
                    raise ValueError("Select between 1 and 100 actions.")
                if data.get("changes", {}).get("status") in ("approved", "implemented"):
                    from . import optimization as coverage
                    for item in data["items"]:
                        current = storage.get(conn, "action", item["id"])
                        context.check(current, "write")
                        if current.get("source") == "optimization":
                            latest = coverage.resolve_finding(conn, context, current["source_id"])
                            if latest is None or actions.evidence_hash(latest) != current["evidence_hash"] or latest.get("blockers"):
                                raise ValueError("The source evidence changed or is unavailable. Reopen the action and review it again.")
                return {"records": [actions.update(conn, context, item["id"], item["version"], data["changes"]) for item in data["items"]]}
            return actions.update(conn, context, part[1], data.get("version"), data.get("changes", {}))
        if name == "policies":
            identity = part[1] if len(part) == 2 else None
            return governance.save(conn, context, data["instruction"], spec, identity=identity,
                                   expected=data.get("version", 0), activate=data.get("active") is True, scope=data.get("scope"))
        if name == "exceptions" and len(part) == 2:
            return governance.exception(conn, context, part[1], data.get("owner", ""), data.get("reason", ""),
                                         data.get("expires_on", ""), data.get("version", 0))
        if name == "evaluate":
            context.require("admin")
            return {"results": governance.evaluate(conn, context)}
        if name == "allocation-rules":
            context.require("admin")
            return storage.put(conn, "allocation", "current", {"rules": economics.validate_rules(data["rules"])}, context.user_id, data.get("version", 0))
        if name == "metrics":
            return economics.import_metrics(conn, context, data.get("csv", ""))
        if name == "scenarios":
            account = data.get("account_id", "")
            context.check({"account_id": account})
            source = storage.get(conn, "commitment_evidence", data.get("evidence_id", ""))
            if source:
                context.check(source)
                if source["account_id"] != account:
                    raise ValueError("Scenario account must match its evidence.")
            selected = data.get("action_ids", [])
            if not isinstance(selected, list) or len(selected) > 100 or len(set(selected)) != len(selected):
                raise ValueError("Select up to 100 distinct optimization actions.")
            changes = []
            for action_id in selected:
                action = storage.get(conn, "action", action_id)
                context.check(action)
                if action["account_id"] != account:
                    raise ValueError("Selected actions must belong to the scenario account.")
                change = (source or {}).get("optimization_changes", {}).get(action_id)
                if not change or change.get("evidence_hash") != action["evidence_hash"]:
                    changes = None
                    break
                changes.append(dict(change, conflict_group=action["conflict_group"]))
            result = commitments.simulate(source or {}, data.get("demand_change_pct", 0),
                                           data.get("hourly_commitment_usd", "0"), data.get("discount_pct", "0"), changes) if changes is not None else {
                                               "status": "insufficient_data", "reason": "Selected changes lack matching validated hourly demand reductions. Monthly savings cannot be substituted."}
            return storage.put(conn, "scenario", uuid4().hex, dict(account_id=account, team="", name=actions.text(data.get("name", "Commitment scenario"), 128),
                               evidence_id=data.get("evidence_id"), action_ids=selected, result=result), context.user_id)
        if name == "change-previews":
            account = data.get("account_id", "")
            context.check({"account_id": account})
            result = plan_review.review(data.get("plan"), region=data.get("region", ""), hours=data.get("hours", "730"),
                                       rates=rates or [], policies=[{**p, **(p.get("effective") or {})} for p in storage.objects(conn, "policy", context) if p["active"]])
            result["pricing_warnings"] = price_warnings
            return storage.put(conn, "plan_review", uuid4().hex, dict(account_id=account, team="", result=result), context.user_id)
        if name == "notifications" and len(part) == 2:
            row = storage.get(conn, "notification", part[1])
            context.check(row)
            if row["recipient"] and row["recipient"] != context.user_id:
                raise PermissionError("This notification belongs to another user.")
            return storage.put(conn, "notification", part[1], dict(row, read=True), context.user_id, data["version"])
        raise ValueError("Unknown workflow operation.")
    if name == "refresh":
        context.require("admin")
        synchronize(conn, context)
        return {"status": "refreshed"}
    if name == "verify-savings":
        context.require("approve")
        provider = savings.RemoteEvidence(lambda tool, **args: cloud_app.Client().invoke("workflow", tool=tool, arguments=args)) if cloud_app.enabled() else savings.LocalEvidence(conn)
        return {"results": savings.refresh(conn, context, provider)}
    # Hash only sanitized fields for raw Terraform uploads; do not retain input plans.
    request = {"path": path, "data": data}
    return storage.mutate(conn, context, data.get("request_key", ""), request, operation)
