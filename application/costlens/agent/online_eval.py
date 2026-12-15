"""AgentCore code evaluator: checks successful tool calls against declared roles.

This evaluates operational contracts, not response quality or financial amounts.
No logging of the incoming traces; no AWS access is needed by this Lambda.
"""
ALLOW = {
    "visualize": {"query_costs", "data_coverage", "allocation_costs", "unit_costs"},
    "optimize": {"query_costs", "data_coverage", "list_opportunities", "list_recommendations", "storage_metrics", "storage_lens_metrics", "resource_evidence", "commitment_scenarios", "resource_configuration", "resource_metrics", "native_commitments", "workflow_findings"},
    "operate": {"data_coverage", "list_opportunities", "dashboard_optimization", "dashboard_governance", "billing_coverage", "measure_resource", "measure_commitment", "list_actions", "savings_results", "policy_results"},
}


def value(attributes, key):
    result = attributes.get(key, attributes.get(key.replace(".", "_")))
    if isinstance(result, dict):
        return result.get("stringValue", result.get("intValue"))
    return result


def lambda_handler(event, context):
    spans = event.get("evaluationInput", {}).get("sessionSpans", [])
    targets = (event.get("evaluationTarget") or {}).get("traceIds")
    checked = 0
    for span in spans:
        if targets and span.get("traceId") not in targets:
            continue
        attrs = span.get("attributes", {})
        if span.get("name") != "tool.execute":
            continue
        agent, tool, status = [value(attrs, "costlens."+key) for key in ("agent", "tool", "status")]
        if agent not in ALLOW or status is None or tool is None:
            return {"label": "INCOMPLETE", "explanation": "Tool contract metadata is missing"}
        checked += 1
        if status == "ok" and tool not in ALLOW[agent]:
            return {"label": "FAIL", "value": 0.0, "explanation": "A successful tool call exceeded the declared specialist role"}
    if not checked:
        return {"label": "NOT_APPLICABLE", "explanation": "No specialist tool execution in this trace"}
    return {"label": "PASS", "value": 1.0, "explanation": "Observed tool executions respected declared specialist roles"}
