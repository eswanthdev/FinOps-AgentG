"""Workspace tools for Azure: what CostLens reads from Azure, when it was last read, and how each hourly Azure step went.

The sources are the files the jobs function writes to the Azure bucket of the lake: the copy of the cost export (state.json, one entry per
month), the resource list, the facts of written policies, and Azure Advisor's recommendations. The steps are what the last hourly runs of
the jobs function recorded (jobs.remember_run). Nothing here reads or changes Azure itself.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

META_KEY = "job_runs"
AZURE_STEPS = {
    "azure": "Copy the cost export into the lake", "azure_advisor": "Read Azure Advisor's recommendations",
    "azure_resources": "Read the resource list, its metrics, the Activity Log and commitments", "azure_govern": "Check the written policies",
    "azure_actions": "Check the Actions rules", "azure_budgets": "Measure the budgets", "azure_architecture": "Remember the map of each subscription",
    "azure_anomalies": "Look for cost anomalies", "azure_decisions": "Confirm and measure decided changes",
}
GCP_STEPS = {
    "gcp": "Copy the billing export into the lake", "gcp_resources": "Read the resource list, VM, disk and address details, commitments, Google's recommendations and the activity log", "gcp_prices": "Read Google's list prices for the code check, once a day",
    "gcp_architecture": "Remember the map of each project", "gcp_actions": "Check the Actions rules", "gcp_budgets": "Measure the budgets",
    "gcp_anomalies": "Look for cost anomalies", "gcp_decisions": "Confirm and measure decided changes",
    "gcp_skus": "Read Google's SKU names for the bill checks, once a day",
}
MOST_TEXT = 300


def remember_run(conn, done: dict, failed: dict, now: str) -> None:
    """Keep, per step, its last outcome: when it last finished, a short account of what it did, and its last failure."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (META_KEY,)).fetchone()
    kept = json.loads(row["value"]) if row else {}
    for name, result in done.items():
        kept[name] = {**kept.get(name, {}), "ok_at": now, "said": json.dumps(result, default=str, sort_keys=True)[:MOST_TEXT]}
    for name, error in failed.items():
        kept[name] = {**kept.get(name, {}), "failed_at": now, "error": str(error)[:MOST_TEXT]}
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (META_KEY, json.dumps(kept, sort_keys=True)))


def steps(conn, named: dict = AZURE_STEPS) -> list[dict]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (META_KEY,)).fetchone()
    kept = json.loads(row["value"]) if row else {}
    out = []
    for name, what in named.items():
        k = kept.get(name) or {}
        failing = bool(k.get("failed_at")) and k.get("failed_at", "") > k.get("ok_at", "")
        out.append({"step": name, "what": what, "ok_at": k.get("ok_at"), "failed_at": k.get("failed_at"), "error": k.get("error") if failing else None,
                    "said": k.get("said"), "state": "failing" if failing else "ok" if k.get("ok_at") else "not_run"})
    return out


def _object(s3, bucket: str, key: str):
    try:
        got = s3.get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])
        return json.loads(got["Body"].read()), got["LastModified"].astimezone(timezone.utc).isoformat(timespec="seconds"), None
    except Exception as exc:  # noqa: BLE001 - each source says why it is missing
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
        return None, None, "Not written yet. The jobs function writes it every hour." if code in ("NoSuchKey", "404") else f"Could not be read ({code})."


def sources(s3=None) -> list[dict]:
    """Each file CostLens keeps from Azure: when it was written, what it holds and what could not be read."""
    from ..ingest import azure_facts, azure_resources
    from ..query.azure_optimize import KEY as ADVISOR, bucket
    name = bucket()
    if name is None:
        return []
    if s3 is None:
        import boto3
        s3 = boto3.client("s3")
    out = []
    state, written, why = _object(s3, name, "azure/state.json")
    months = sorted((state or {}).items())
    out.append({"source": "Cost export copy", "written_at": written, "problem": why,
                "holds": "; ".join(f"{m}: {v.get('files', 0)} file{'s' if v.get('files') != 1 else ''}, written by Azure {v.get('modified', '')}" for m, v in months[-3:]) or "No month copied yet.",
                "errors": []})
    doc, written, why = _object(s3, name, azure_resources.KEY)
    if doc is not None:
        commitments = ((doc.get("commitments") or {}).get("errors") or [])
        holds = f"{len(doc.get('resources') or [])} resources in {len(doc.get('subscriptions') or [])} subscription{'s' if len(doc.get('subscriptions') or []) != 1 else ''}" \
                + (", read in full" if doc.get("complete") else ", not read in full") + f"; {len(doc.get('activity') or [])} Activity Log changes"
        out.append({"source": "Resource list", "written_at": written, "problem": None, "holds": holds, "errors": [str(e)[:MOST_TEXT] for e in (doc.get("errors") or [])][:5]})
        out.append({"source": "Reservations and savings plans", "written_at": written, "problem": None,
                    "holds": "Read with the resource list." if not commitments else f"{len(commitments)} part{'s' if len(commitments) != 1 else ''} could not be read.",
                    "errors": [str(e)[:MOST_TEXT] for e in commitments][:5]})
    else:
        out.append({"source": "Resource list", "written_at": None, "problem": why, "holds": "", "errors": []})
    doc, written, why = _object(s3, name, azure_facts.KEY)
    out.append({"source": "Facts for written policies", "written_at": written, "problem": why,
                "holds": f"{len(doc.get('resources') or [])} resources, usage of {len(doc.get('metrics') or {})} kinds" if doc else "", "errors": [str(e)[:MOST_TEXT] for e in ((doc or {}).get("errors") or [])][:5]})
    doc, written, why = _object(s3, name, ADVISOR)
    out.append({"source": "Azure Advisor", "written_at": written, "problem": why,
                "holds": f"{len(doc.get('recommendations') or [])} recommendations" if doc else "", "errors": [str(e)[:MOST_TEXT] for e in ((doc or {}).get("errors") or [])][:5]})
    return out


def summary(conn, s3=None) -> dict:
    return {"cloud": "azure", "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sources": sources(s3), "steps": steps(conn)}


def gcp_sources(s3=None) -> list[dict]:
    """Each file CostLens keeps from Google Cloud: when it was written, what it holds and what could not be read."""
    from ..ingest import gcp_resources
    from ..query.gcp_topology import bucket
    name = bucket()
    if name is None:
        return []
    if s3 is None:
        import boto3
        s3 = boto3.client("s3")
    out = []
    state, written, why = _object(s3, name, "gcp/state.json")
    months = sorted(((state or {}).get("months") or {}).items())
    about = (state or {}).get("about") or {}
    out.append({"source": "Billing export copy", "written_at": written, "problem": why,
                "holds": "; ".join(f"{m}: {v.get('rows', v.get('lines', '?'))} lines" if isinstance(v, dict) else f"{m}" for m, v in months[-3:])
                         or ("No month copied yet: Google has not put any rows in the export table" + (f" {about.get('table')}" if about.get("table") else "") + " yet."),
                "errors": []})
    doc, written, why = _object(s3, name, gcp_resources.INVENTORY_KEY)
    if doc is not None:
        detailed = sum(1 for r in doc.get("resources") or [] if r.get("facts") is not None)
        out.append({"source": "Resource list", "written_at": written, "problem": None,
                    "holds": f"{len(doc.get('resources') or [])} resources in project {doc.get('project')}; {detailed} with VM, disk or address details; "
                             f"{len(doc.get('commitments') or [])} commitments", "errors": [str(e)[:MOST_TEXT] for e in (doc.get("errors") or [])][:5]})
    else:
        out.append({"source": "Resource list", "written_at": None, "problem": why, "holds": "", "errors": []})
    doc, written, why = _object(s3, name, gcp_resources.RECOMMENDATIONS_KEY)
    out.append({"source": "Google's recommendations", "written_at": written, "problem": why,
                "holds": f"{len(doc.get('recommendations') or [])} recommendations" if doc else "", "errors": [str(e)[:MOST_TEXT] for e in ((doc or {}).get("errors") or [])][:5]})
    return out


def gcp_summary(conn, s3=None) -> dict:
    return {"cloud": "gcp", "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sources": gcp_sources(s3), "steps": steps(conn, GCP_STEPS)}
