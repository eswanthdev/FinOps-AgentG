"""Service-scoped presentation of an already validated optimization report."""
import copy

from .agent.optimize import _totals
from .agent.verify import _totals as verification_totals
from .query.model import QueryError
from .optimization_catalog import SERVICES, service_key as canonical_service

LABELS={s["billing_service"]:s["label"] for s in SERVICES.values()}


def service_key(finding):
    key=canonical_service(finding.get("service", ""), finding.get("resource_type", ""), finding.get("resource_arn", ""))
    return SERVICES[key]["billing_service"] if key in SERVICES else finding["service"]


def for_service(report, service="all"):
    result=copy.deepcopy(report)
    counts={s["billing_service"]:0 for s in SERVICES.values()}
    for finding in report.get("opportunities", []):
        key=service_key(finding)
        counts.setdefault(key,0)
        if finding["status"]!="dismissed": counts[key]+=1
    if service!="all" and service not in counts:
        raise QueryError("unsupported optimization service")
    result["available_services"]=[{"key":"all","label":"All services","count":sum(counts.values())}]+[
        {"key":key,"label":LABELS.get(key,key),"count":value} for key,value in counts.items()]
    result["service_filter"]=service
    result["service_label"]="All services" if service=="all" else LABELS.get(service,service)
    if report.get("state")!="ok": return result
    if service=="all": return result
    result["opportunities"]=[finding for finding in result["opportunities"] if service_key(finding)==service]
    result["totals"]=_totals(result["opportunities"])
    ids={finding["id"] for finding in result["opportunities"]}
    changes=[change for change in result["verification"]["results"] if change["finding_id"] in ids]
    result["verification"]["results"]=changes
    measured=verification_totals(changes)
    result["verification"]["totals"]=measured
    if changes:
        result["totals"]["realised_display"]=measured["final_display"]
        result["totals"]["realised_sub"]=f"final billing, {measured['provisional_display']} provisional"
    result["data_quality"]=report["data_quality"]+[{
        "check":"Selected service","state":"ok","detail":f"Showing {result['service_label']} recommendations. Data-source checks above describe the full snapshot."}]
    return result
