"""Read-only governance request interpretation over a published, scoped report."""
import re
from uuid import uuid4

from .govern import answer_from_summary

REQUEST = re.compile(r"\b(governan\w*|polic(?:y|ies)|violations?|guardrails?|scps?|compliance|untagged|no owner|without an? owner|who owns)\b", re.I)


def reply(result, question):
    if result.get("status") != "ok":
        return {"status": "unavailable", "message": "Published governance evidence is unavailable"}
    report = result["summary"]
    accounts = set(re.findall(r"\b\d{12}\b", question))
    allowed = set(report["registered_accounts"])
    if not accounts <= allowed:
        raise PermissionError("Requested account is outside the registered governance scope")
    for account, name in report.get("accounts", {}).items():
        if re.search(r"\b"+re.escape(name)+r"\b", question, re.I):
            accounts.add(account)
    response = answer_from_summary(report, ["account "+a for a in sorted(accounts)],
                                   {"account": sorted(accounts)} if accounts else {}, question)
    budget = next((p for p in report.get("policies", []) if p.get("kind") == "budget_coverage"), None)
    if budget is None or budget.get("result") == "unknown":
        response["message"] = response["message"].replace("Budget gaps are listed but not added to that figure.", "Budget coverage is not assessed in this cloud report.")
    window = report["window"]
    response["message"] = (f"Live check: {window['start']} to {window['end']}. " + response["message"] +
                           " Configured workspace policies; CostLens does not apply guardrails or change AWS.")
    task_id = str(uuid4())
    return {**response, "answer": response["message"], "status": "ok", "worker": "operate", "task_id": task_id,
            "agents": [{"agent": "operate", "status": "ok"}], "workflow_read_only": True,
            "tokens": 0, "input_tokens": 0, "output_tokens": 0, "evidence_queries": [],
            "trace": [{"agent": "operate", "tool": "dashboard_governance", "status": "ok", "task_id": task_id}],
            "mode": {"mode": "deterministic", "label": "Cloud governance", "detail": "Published source-backed checks"}}
