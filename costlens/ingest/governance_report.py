"""Published governance over verified synthetic S3 evidence and explicit example policies."""
import hashlib
import json
from pathlib import Path
import tempfile

from .optimization_report import _build
from .governance import load_governance
from .. import fixtures
from ..agent import govern
from ..agent.service_checks import policy_observations
from ..agent.volume_checks import synthetic_snapshot
from ..query.engine import account_names


def evaluate(conn):
    organization = fixtures.organization()
    policies = fixtures.policies()
    policies["policies"] = [p for p in policies["policies"] if p["kind"] != "budget_coverage"]
    with tempfile.TemporaryDirectory(prefix="costlens-governance-policy-") as folder:
        root = Path(folder)
        (root/"organization.json").write_text(json.dumps(organization), encoding="utf-8")
        (root/"policies.json").write_text(json.dumps(policies), encoding="utf-8")
        outcomes = load_governance(conn, root)
        if any(o.status not in {"active", "duplicate"} for o in outcomes):
            raise ValueError("Example governance configuration was rejected")
    report = govern.summary(conn)
    if report["state"] == "ok":
        report["policy_observations"] = policy_observations(conn, report)
    report["accounts"] = account_names(conn)
    report["registered_accounts"] = sorted(report["accounts"])
    inventory = synthetic_snapshot()
    if inventory["account"] in report["registered_accounts"]:
        report["volume_checks"] = inventory
    report["policy_origin"] = "Synthetic example organization and policies; not read from AWS Organizations"
    report["policy_sha256"] = hashlib.sha256(json.dumps([organization, policies], sort_keys=True).encode()).hexdigest()
    report["unsupported_checks"] = ["Budget coverage: no cloud budget evidence is connected", "Live resource compliance and AWS Organizations enforcement are not inspected"]
    report["method"]["Approved"] = "Cloud review-state changes are unavailable. No guardrail is applied to AWS."
    for g in report["guardrails"]:
        g["next_statuses"] = []
        if any(t["id"] == "root" for t in g["targets"]):
            g["targets"] = [{"id": account, "name": name, "scope": "Registered synthetic account"}
                            for account, name in sorted(report["accounts"].items())]
            g["limitations"].append("The example organization-root template is limited to the registered synthetic accounts in this report.")
    return report


def build(root):
    return _build(root, evaluate)
