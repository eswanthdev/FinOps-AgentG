"""Persistent application workflows. Agents propose; authenticated users decide."""
import os

STAGES = ("foundations", "actions", "savings", "resources", "governance", "economics", "commitments", "previews", "efficiency", "triage", "architecture")


def stages():
    selected = os.environ.get("COSTLENS_WORKFLOW_STAGES")
    values = tuple(v.strip() for v in selected.split(",")) if selected else STAGES
    if set(values)-set(STAGES):
        raise ValueError("Unknown workflow release stage.")
    return values


def enabled():
    hosted = os.environ.get("COSTLENS_BACKEND") == "cloud" or os.environ.get("COSTLENS_BEHIND_AUTH_PROXY") == "true"
    default = "false" if hosted else "true"
    return os.environ.get("COSTLENS_WORKFLOW_ENABLED", default).lower() == "true"
