"""Decisions on Optimize recommendations: a choice that fits the resource, its approval, whether it was done, and what it saved.

A decision is kept in CostLens only. Nothing here changes anything in AWS (owner's decisions of 21 December 2026: one-off
changes live in Optimize; CostLens may later make reversible ones itself, but not without the owner's word and a permission
change). What this module does on its own is read: the account, to confirm a change was made and to notice one that came back,
and the bill, to measure what a change saved.

The life of a decision:  decided -> (owner confirmed) -> approved -> implemented -> saving measured.
Implemented is seen, not claimed (owner's decision, 29 December 2026): the hourly look finds the change in the account and moves an
approved decision on by itself (status 'confirmed'). Only a change CostLens cannot see is marked by a person (status 'done').
Keep, snooze, hand off and "the finding is wrong" end there, with a reason and, for keep and snooze, a date to look again.

Money is integer nano-USD. A saving is estimated only where there is a ground for it: the recommendation's own figure for the
change it recommends, or a known share of what the resource costs now. Otherwise it is "not estimated", never a guess.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

NANOS = 1_000_000_000
SERVICE = re.compile(r"[a-z0-9_]{1,40}")
REC_ID = re.compile(r"[\w:/.@+=,#%\-]{1,200}")
EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}")
MAX_NOTE, MAX_TEXT = 1000, 120
OVERDUE_DAYS = 14          # approved but not done for this long is flagged, and its owner hears about it weekly
MEASURE_DAYS = 30          # a saving is measured once the change has been in place for a whole 30-day window
NIGHTS = Decimal(108) / Decimal(168)  # off 20:00 to 08:00 on working days and all weekend, as the Actions rule does

FAMILIES = {"ec2": "EC2 instances", "ebs": "EBS volumes", "snapshot": "EBS snapshots", "public_ip": "Elastic IP addresses",
            "rds": "RDS databases", "s3": "S3 buckets", "other": "Other resources",
            # Azure: an Azure recommendation's resource is a full resource ID (azure_optimize). Kept apart from AWS by the az_ prefix.
            "az_vm": "Virtual machines", "az_disk": "Managed disks", "az_snapshot": "Disk snapshots", "az_ip": "Public IP addresses",
            "az_plan": "App Service plans", "az_sql": "SQL databases", "az_storage": "Storage accounts", "az_other": "Other Azure resources",
            # Google Cloud: a recommendation's resource is a Google resource path (gcp_optimize). Kept apart by the gcp_ prefix.
            "gcp_vm": "VMs", "gcp_disk": "Persistent disks", "gcp_snapshot": "Disk snapshots", "gcp_ip": "Static IP addresses",
            "gcp_sql": "Cloud SQL instances", "gcp_other": "Other Google Cloud resources",
            # Kubernetes, in every cloud: CostLens's own checks on what its collector measured (query/kubernetes_rules). The k8s_ prefix keeps
            # them apart; the decision keeps the cloud it was made in.
            "k8s_workload": "Kubernetes workloads", "k8s_volume": "Kubernetes volumes", "k8s_cluster": "Kubernetes clusters"}
ONE = {"ec2": "EC2 instance", "ebs": "EBS volume", "snapshot": "EBS snapshot", "public_ip": "Elastic IP address", "rds": "RDS database",
       "s3": "S3 bucket", "other": "resource", "az_vm": "virtual machine", "az_disk": "managed disk", "az_snapshot": "disk snapshot",
       "az_ip": "public IP address", "az_plan": "App Service plan", "az_sql": "SQL database", "az_storage": "storage account", "az_other": "Azure resource",
       "gcp_vm": "VM", "gcp_disk": "persistent disk", "gcp_snapshot": "disk snapshot", "gcp_ip": "static IP address", "gcp_sql": "Cloud SQL instance",
       "gcp_other": "Google Cloud resource", "k8s_workload": "Kubernetes workload", "k8s_volume": "Kubernetes volume", "k8s_cluster": "Kubernetes cluster"}
AZURE_MARKS = [("az_vm", "/providers/microsoft.compute/virtualmachines/"), ("az_disk", "/providers/microsoft.compute/disks/"),
               ("az_snapshot", "/providers/microsoft.compute/snapshots/"), ("az_ip", "/providers/microsoft.network/publicipaddresses/"),
               ("az_plan", "/providers/microsoft.web/serverfarms/"), ("az_sql", "/providers/microsoft.sql/"), ("az_storage", "/providers/microsoft.storage/")]
AZURE_IDS = ("advisor-", "azrule-")  # the ids azure_optimize gives Azure recommendations
GCP_IDS = ("gcprec-", "gcprule-")  # the ids gcp_optimize gives Google Cloud recommendations
K8S_IDS = ("k8srule-",)  # the ids kubernetes_rules gives its cards
K8S_FAMILY = {"k8s-rightsize": "k8s_workload", "k8s-requests-unset": "k8s_workload", "k8s-oom": "k8s_workload", "k8s-hpa-floor": "k8s_workload",
              "k8s-volume-unused": "k8s_volume", "k8s-fewer-nodes": "k8s_cluster", "k8s-spot": "k8s_cluster", "k8s-graviton": "k8s_cluster",
              "k8s-node-size": "k8s_cluster", "k8s-commitment": "k8s_cluster"}
CLOUDS = ("aws", "azure", "gcp")
GCP_MARKS = [("gcp_vm", "/instances/"), ("gcp_disk", "/disks/"), ("gcp_snapshot", "/snapshots/"), ("gcp_ip", "/addresses/"), ("gcp_sql", "sqladmin.googleapis.com/")]
_MARKS = [("ec2", re.compile(r"(^|[/:])i-[0-9a-f]{8,17}$")), ("ebs", re.compile(r"(^|[/:])vol-[0-9a-f]{8,17}$")),
          ("snapshot", re.compile(r"(^|[/:])snap-[0-9a-f]{8,17}$")), ("public_ip", re.compile(r"(^|[/:])eipalloc-[0-9a-f]{8,17}$")),
          ("rds", re.compile(r":rds:[^:]+:\d{12}:db:"))]


def _c(key, label, does, undo, risky=False, saving=None, words=(), check=None, note=""):
    """One choice. saving: "recommended" (the recommendation's figure, when this is the change it recommends), a Decimal share
    of what the resource costs now, or None. words: what in a recommendation makes this choice the recommended one."""
    return dict(key=key, label=label, does=does, undo=undo, risky=risky, saving=saving, words=words, check=check, note=note)


COMMON = [
    _c("keep", "Keep as it is", "Nothing changes. Needs a reason and a date to look at it again.", "", check=None),
    _c("snooze", "Snooze", "Hide it until a date, then it comes back.", ""),
    _c("hand_off", "Not ours, hand it on", "Name the owner who should decide.", ""),
    _c("wrong", "The finding is wrong", "Say why. CostLens counts these per check, so poor checks are seen and fixed.", ""),
]
CHOICES = {
    "ec2": [
        _c("rightsize", "Rightsize", "Change to the suggested instance type.", "Change the type back.", saving="recommended",
           words=("rightsiz", "modify", "downsize", "→", "upgrade"), check="type_changed"),
        _c("graviton", "Move to Graviton", "Change to the Arm-based (Graviton) type of the same size, after testing the software on Arm.", "Change the type back.",
           saving="recommended", words=("graviton", "arm"), check="type_changed"),
        _c("nightly_shutdown", "Enable nightly shutdown", "Tag the server nightly-shutdown: true, so the Actions rule stops it at night and at weekends.",
           "Remove the tag.", saving=NIGHTS, words=("nightly", "off-hours", "schedule"), check="tagged",
           note="The figure is the share of the week the server would be off. Its disks are still billed."),
        _c("stop", "Stop", "Stop the server. Its disks stay and are still billed.", "Start it again.", saving=Decimal(1),
           words=("idle", "stop"), check="stopped", note="The figure is what the server itself costs."),
        _c("terminate", "Terminate", "Create an image or snapshot first, then terminate the server and delete its unused disks.",
           "Cannot be undone; launch a new server from the image.", risky=True, saving=Decimal(1), words=("terminate",), check="gone"),
        _c("savings_plan", "Cover with a Savings Plan", "Keep it running and cover it with a commitment. Decided in Commitments.", "",
           words=("savings plan", "commitment", "reserved")),
    ],
    "ebs": [
        _c("snapshot_delete", "Snapshot, then delete", "Take a snapshot, then delete the volume.", "Restore a volume from the snapshot.",
           saving=Decimal(1), words=("unattached", "delete", "idle"), check="gone", note="The snapshot that is kept costs a little; the measured figure shows the net."),
        _c("gp3", "Change gp2 to gp3", "Change the volume type to gp3, without downtime.", "Change the type back.", saving=Decimal("0.20"),
           words=("gp3", "gp2", "upgrade", "generation"), check="gp3", note="gp3 storage is priced up to a fifth below gp2."),
        _c("lower_iops", "Lower IOPS or throughput", "Lower the provisioned IOPS or throughput to what is used.", "Raise it again.",
           saving="recommended", words=("iops", "throughput", "provisioned")),
        _c("delete", "Delete without a snapshot", "Delete the volume and its data.", "Cannot be undone.", risky=True, saving=Decimal(1), check="gone"),
    ],
    "snapshot": [
        _c("archive", "Move to the archive tier", "Move the snapshot to EBS Snapshots Archive. Restoring takes hours.", "Restore it to the standard tier.",
           saving=Decimal("0.75"), words=("archive",), check="archived", note="Archive storage is priced about a quarter of standard; restores are charged."),
        _c("delete", "Delete", "Delete the snapshot.", "Cannot be undone.", risky=True, saving=Decimal(1), words=("old", "delete", "orphan"), check="gone"),
    ],
    "public_ip": [
        _c("release", "Release", "Release the address.", "Cannot be had back; a new address is a different one.", risky=True, saving=Decimal(1),
           words=("unused", "release", "unattached", "idle"), check="gone"),
    ],
    "rds": [
        _c("rightsize", "Rightsize", "Change to the suggested instance class.", "Change the class back.", saving="recommended",
           words=("rightsiz", "modify", "downsize", "→", "idle"), check="class_changed"),
        _c("graviton", "Move to Graviton", "Change to the Graviton class of the same size.", "Change the class back.", saving="recommended",
           words=("graviton",), check="class_changed"),
        _c("stop_nightly", "Stop at night", "Stop the database outside working hours. AWS starts a stopped database again after 7 days, so a nightly stop keeps working.",
           "Stop stopping it.", saving=NIGHTS, words=("nightly", "dev", "non-prod"), note="Counts the instance; storage is still billed."),
        _c("storage_gp3", "Change storage to gp3", "Change the storage type to gp3.", "Change it back.", saving="recommended", words=("gp3", "storage"), check="storage_gp3"),
        _c("delete_final_snapshot", "Delete, with a final snapshot", "Take a final snapshot, then delete the database.", "Restore a new database from the snapshot.",
           risky=True, saving=Decimal(1), words=("delete", "unused"), check="gone"),
        _c("reserved", "Cover with a reservation", "Keep it and buy a reserved instance. Decided in Commitments.", "", words=("reserved", "reservation")),
    ],
    "s3": [
        _c("intelligent_tiering", "Intelligent-Tiering", "Move objects to S3 Intelligent-Tiering, which moves them between tiers by use.", "Change the class back.",
           saving="recommended", words=("intelligent",)),
        _c("lifecycle", "Lifecycle to a colder class", "Add a lifecycle rule that moves older objects to a colder class.", "Remove the rule.",
           saving="recommended", words=("lifecycle", "glacier", "infrequent", "archive", "transition"), check="lifecycle"),
        _c("expire_versions", "Expire old versions", "Add a lifecycle rule that deletes noncurrent versions after a number of days.", "Cannot get deleted versions back.",
           risky=True, saving="recommended", words=("noncurrent", "version"), check="lifecycle"),
        _c("abort_uploads", "Delete unfinished uploads", "Add a lifecycle rule that removes incomplete multipart uploads.", "Nothing to undo; they were unfinished.",
           saving="recommended", words=("multipart", "incomplete"), check="lifecycle"),
    ],
    "other": [
        _c("recommended", "Make the recommended change", "Do what the recommendation says.", "Depends on the change.", saving="recommended", words=("",)),
    ],
    "az_vm": [
        _c("rightsize", "Resize", "Change to the suggested size.", "Change the size back.", saving="recommended", words=("right-size", "rightsiz", "resize", "sku", "smaller size")),
        _c("hybrid_benefit", "Apply Azure Hybrid Benefit", "Set the machine's licence type to Windows Server, using a licence with Software Assurance you hold.",
           "Set it back to pay-as-you-go licensing.", words=("hybrid benefit",)),
        _c("auto_shutdown", "Shut down at night", "Turn on auto-shutdown for the machine, or a schedule in Azure Automation, outside working hours.", "Turn it off.",
           saving=NIGHTS, words=("nightly", "auto-shutdown", "schedule", "working hours"), note="The figure is the share of the week the machine would be off. Its disks are still billed."),
        _c("deallocate", "Deallocate", "Stop it from the Azure portal or with az vm deallocate, so compute is no longer billed. Its disks stay and are still billed.",
           "Start it again.", saving=Decimal(1), words=("deallocat", "stopped", "shut down", "shutdown"), check="deallocated",
           note="The figure is what the machine itself costs."),
        _c("delete", "Delete with its disks", "Keep a snapshot of the disks if the data may be needed, then delete the machine and its disks.",
           "Cannot be undone; create a new machine from the snapshot.", risky=True, saving=Decimal(1), words=("delete", "paying for its disks"), check="gone"),
        _c("reservation", "Cover with a reservation or savings plan", "Keep it and cover it with a commitment. Decided in Commitments.", "",
           words=("reserved", "reservation", "savings plan")),
    ],
    "az_disk": [
        _c("snapshot_delete", "Snapshot, then delete", "Take a snapshot, then delete the disk.", "Create a disk from the snapshot.", saving=Decimal(1),
           words=("unattached", "attached to nothing", "delete"), check="gone", note="The snapshot that is kept costs a little."),
        _c("change_tier", "Change the disk type", "Change to the suggested type, for example Premium SSD to Standard SSD.", "Change the type back.",
           saving="recommended", words=("standard", "tier", "sku", "premium")),
        _c("delete", "Delete without a snapshot", "Delete the disk and its data.", "Cannot be undone.", risky=True, saving=Decimal(1), check="gone"),
    ],
    "az_snapshot": [
        _c("delete", "Delete", "Delete the snapshot.", "Cannot be undone.", risky=True, saving=Decimal(1), words=("snapshot", "delete", "old"), check="gone"),
    ],
    "az_ip": [
        _c("delete", "Delete", "Delete the public IP address.", "Cannot be had back; a new address is a different one.", risky=True, saving=Decimal(1),
           words=("attached to nothing", "unattached", "unused", "delete"), check="gone"),
    ],
    "az_plan": [
        _c("delete", "Delete the plan", "Move or delete the apps on it, then delete the App Service plan.", "Create a new plan.", risky=True, saving=Decimal(1),
           words=("no apps", "all stopped", "delete"), check="gone"),
        _c("scale_down", "Scale down", "Change the plan to the suggested, smaller tier.", "Scale it up again.", saving="recommended", words=("scale", "tier", "right-size", "sku", "instance", "autoscale")),
        _c("move_free", "Move the apps to a Free plan", "Move the apps to a Free plan, then delete this one.", "Move them back.", saving=Decimal(1), words=("free",)),
    ],
    "az_sql": [
        _c("rightsize", "Scale down", "Change to the suggested tier or number of vCores.", "Scale it up again.", saving="recommended", words=("right-size", "scale", "tier", "vcore", "sku")),
        _c("serverless", "Move to serverless", "Change the database to the serverless tier, which pauses when idle.", "Change it back.", saving="recommended", words=("serverless",)),
        _c("hybrid_benefit", "Apply Azure Hybrid Benefit", "Change the licence to Azure Hybrid Benefit, using SQL Server licences with Software Assurance you hold.",
           "Change it back to licence included.", words=("hybrid benefit",)),
        _c("stop_schedule", "Stop outside working hours", "Add a start and stop schedule to the managed instance.", "Remove the schedule.", saving=NIGHTS,
           words=("stop it outside", "start and stop"), note="The figure is the share of the week it would be stopped. Storage is still billed."),
        _c("elastic_pool", "Move into an elastic pool", "Create an elastic pool on the server and move the databases into it.", "Move them out again.",
           words=("elastic pool",)),
        _c("backup_local", "Use locally redundant backups", "Change the backup storage redundancy to locally redundant.", "Change it back.",
           words=("backup storage redundancy",)),
        _c("reservation", "Cover with a reservation", "Keep it and buy reserved capacity. Decided in Commitments.", "", words=("reserved", "reservation")),
    ],
    "az_storage": [
        _c("lifecycle", "Lifecycle to a cooler tier", "Add a lifecycle rule that moves older blobs to Cool, Cold or Archive.", "Remove the rule.",
           saving="recommended", words=("lifecycle", "cool", "cold", "archive", "tier")),
        _c("redundancy", "Lower the redundancy", "Change GRS to LRS or ZRS where a second region is not needed.", "Change it back.", saving="recommended",
           words=("redundan", "grs", "lrs")),
    ],
    "az_other": [
        _c("recommended", "Make the recommended change", "Do what the recommendation says.", "Depends on the change.", saving="recommended", words=("",)),
    ],
    "gcp_vm": [
        _c("rightsize", "Change the machine type", "Stop the VM, change it to the suggested machine type, and start it.", "Change the type back.", saving="recommended",
           words=("larger than its load", "machine type", "resize", "smaller")),
        _c("schedule", "Stop outside working hours", "Attach an instance schedule that stops the VM in the evening and starts it in the morning.", "Remove the schedule.",
           saving=NIGHTS, words=("non-production", "all week", "schedule"), note="The figure is the share of the week the VM would be stopped. Its disks are still billed."),
        _c("stop", "Stop", "Stop the VM, so its processor and memory are no longer billed. Its disks and static addresses stay and are still billed.",
           "Start it again.", saving="recommended", words=("idle vm", "stop")),
        _c("delete", "Delete with its disks", "Take a snapshot of the disks if the data may be needed, then delete the VM and its disks.",
           "Cannot be undone; create a new VM from the snapshots.", risky=True, saving=Decimal(1), words=("delete", "paying for its disks")),
        _c("commitment", "Cover with a committed use discount", "Keep it and cover it with a commitment. Decided in Commitments.", "", words=("commitment",)),
    ],
    "gcp_disk": [
        _c("snapshot_delete", "Snapshot, then delete", "Take a snapshot, then delete the disk.", "Create a disk from the snapshot.", saving=Decimal(1),
           words=("attached to no vm", "idle persistent disk", "delete"), note="The snapshot that is kept costs a little."),
        _c("delete", "Delete without a snapshot", "Delete the disk and its data.", "Cannot be undone.", risky=True, saving=Decimal(1)),
    ],
    "gcp_snapshot": [
        _c("delete", "Delete", "Delete the snapshot.", "Cannot be undone.", risky=True, saving=Decimal(1), words=("snapshot", "delete", "old")),
    ],
    "gcp_ip": [
        _c("release", "Release", "Release the static address.", "Cannot be had back; a new address is a different one.", risky=True, saving=Decimal(1),
           words=("no one uses", "idle ip", "release", "unused")),
    ],
    "gcp_sql": [
        _c("rightsize", "Change the machine type", "Change the instance to the suggested machine type.", "Change it back.", saving="recommended", words=("larger than its load", "machine type")),
        _c("stop", "Stop", "Stop the instance. Its storage is still billed.", "Start it again.", saving="recommended", words=("idle", "stop")),
    ],
    "gcp_other": [
        _c("recommended", "Make the recommended change", "Do what the recommendation says.", "Depends on the change.", saving="recommended", words=("",)),
    ],
    # Kubernetes: the change is made where the workload is defined; the collector shows it was made (workflow/kube_decisions)
    "k8s_workload": [
        _c("rightsize", "Lower the requests", "Set the proposed requests in the workload's manifest, Helm values or GitOps repository.",
           "Set the old requests back.", words=("k8s-rightsize",), check="requests"),
        _c("set_requests", "Set the requests", "Add the proposed requests to the containers that have none.", "Remove them.",
           words=("k8s-requests-unset",), check="requests"),
        _c("raise_memory", "Raise the memory limit", "Raise the memory limit and request to the proposed values.", "Set the old values back.",
           words=("k8s-oom",), check="memory"),
        _c("lower_min", "Lower the autoscaler's minimum", "Set the autoscaler's minReplicas to the proposed number.", "Set the old minimum back.",
           words=("k8s-hpa-floor",), check="min_replicas"),
        _c("change", "Make the change", "Make the change the card describes, where the workload is defined.", "Undo the change.", words=("k8s-",), check="card_gone"),
    ],
    "k8s_volume": [
        _c("snapshot_delete", "Snapshot, then delete", "Take a snapshot of the disk, then delete the claim.", "Create a claim from the snapshot.",
           risky=True, words=("k8s-volume-unused",), check="gone", note="With the Delete reclaim policy, deleting the claim deletes the disk."),
        _c("change", "Make the change", "Make the change the card describes.", "Undo the change.", risky=True, words=("k8s-",), check="card_gone"),
    ],
    "k8s_cluster": [
        _c("fewer_nodes", "Run on fewer nodes", "After the workload changes, let the autoscaler remove nodes, or lower the node pool's size.",
           "Raise the size again.", risky=True, saving="recommended", words=("k8s-fewer-nodes",), check="nodes"),
        _c("use_spot", "Add a Spot node pool", "Add a Spot node pool and move the workloads that run two or more pods to it.",
           "Move them back and remove the Spot pool.", risky=True, words=("k8s-spot",), check="spot",
           note="A Spot node can be taken back at two minutes' notice: each moved workload needs a PodDisruptionBudget."),
        _c("use_arm", "Move to Graviton", "Move the nodes to the Graviton type of the same size, after checking every image runs on arm64.",
           "Move them back to the x86 type.", risky=True, words=("k8s-graviton",), check="arm"),
        _c("larger_nodes", "Use larger nodes", "Run on half as many nodes of twice the size.", "Move back to the old node pool.",
           risky=True, words=("k8s-node-size",), check="size"),
        _c("commit", "Cover with a commitment", "Buy the commitment on the Commitments page, where it is sized from all compute.",
           "A commitment cannot be undone once bought.", words=("k8s-commitment",)),
        _c("change", "Make the change", "Make the change the card describes, where the cluster is defined.", "Undo the change.", risky=True, words=("k8s-",), check="card_gone"),
    ],
}
ENDS = {"keep": "kept", "snooze": "snoozed", "hand_off": "handed_off", "wrong": "wrong"}
STATES = ("waiting_owner", "awaiting_approval", "approved", "done", "confirmed", "measured") + tuple(ENDS.values())
MAX_OWNERS = 2            # owners asked together; each must say yes
OWNER_LINK_DAYS = 14      # an owner's link works once, for this long
OWNER_REMINDERS = (3, 7)  # days after asking when the owner is asked again, with a new link


def is_azure(rec: dict) -> bool:
    return str(rec.get("id") or rec.get("recommendation_id") or "").startswith(AZURE_IDS)


def is_gcp(rec: dict) -> bool:
    return str(rec.get("id") or rec.get("recommendation_id") or "").startswith(GCP_IDS)


def is_k8s(rec: dict) -> bool:
    return str(rec.get("id") or rec.get("recommendation_id") or "").startswith(K8S_IDS)


def family(rec: dict) -> str:
    """Which kind of resource a recommendation is about, from its ARN or id, else its service."""
    if is_k8s(rec):
        own = K8S_FAMILY.get(str(rec.get("rule_id") or ""))  # a general collector check says its family on the card
        return own or (rec["family"] if rec.get("family") in ("k8s_workload", "k8s_volume", "k8s_cluster") else "k8s_workload")
    if is_gcp(rec):
        path = str(rec.get("resource_arn") or "").lower()
        if "cloudsql" in str(rec.get("type_id") or ""):
            return "gcp_sql"
        return next((name for name, mark in GCP_MARKS if mark in path), "gcp_other")
    if is_azure(rec):
        path = str(rec.get("resource_arn") or "").lower()
        return next((name for name, mark in AZURE_MARKS if mark in path), "az_other")
    for text in (rec.get("resource_arn") or "", rec.get("resource_id") or ""):
        for name, mark in _MARKS:
            if text and mark.search(text):
                return name
    service = rec.get("service") or ""
    return "rds" if service == "rds" else "s3" if service == "s3" else "other"


def resource_id(rec: dict) -> str:
    """The id AWS lists the resource by: the end of an ARN or a "account:region:id" key."""
    raw = str(rec.get("resource_id") or rec.get("resource_arn") or "")
    if is_k8s(rec):
        return raw[:300]
    return re.split(r"[/:]", raw)[-1] if family(rec) != "s3" else raw.split(":::")[-1]


def _primary(rec: dict, fam: str) -> str | None:
    text = " ".join(str(rec.get(k) or "") for k in ("rule_id", "action", "title")).lower()
    for choice in CHOICES[fam]:
        if any(w and w in text for w in choice["words"]):
            return choice["key"]
    return CHOICES[fam][0]["key"] if fam in ("other", "az_other", "gcp_other") else None


def _nanos(usd) -> int | None:
    if usd is None:
        return None
    return int((Decimal(str(usd)) * NANOS).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def options(rec: dict) -> dict:
    """The choices for one recommendation, the recommended one first, each with its saving a month or None."""
    fam, primary = family(rec), None
    primary = _primary(rec, fam)
    recommended, cost = _nanos(rec.get("monthly_savings_usd")), _nanos(rec.get("current_monthly_cost_usd"))
    out = []
    own = [c for c in CHOICES[fam] if not is_k8s(rec) or c["key"] == primary]  # a Kubernetes card offers its own change only
    for choice in own + COMMON:
        saving, basis = None, "Not estimated"
        if choice["saving"] == "recommended":
            if choice["key"] == primary and recommended is not None:
                saving, basis = recommended, "The recommendation's own estimate"
        elif isinstance(choice["saving"], Decimal):
            if cost is not None:
                saving = int((Decimal(cost) * choice["saving"]).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
                basis = "What the resource costs now" if choice["saving"] == 1 else f"{(choice['saving'] * 100).quantize(Decimal(1))}% of what the resource costs now"
            elif choice["key"] == primary and recommended is not None:
                saving, basis = recommended, "The recommendation's own estimate"
        out.append({k: choice[k] for k in ("key", "label", "does", "undo", "risky", "note")} | {"saving_nanos": saving, "basis": basis, "primary": choice["key"] == primary,
                                                                                         "seen": seen_by_costlens(fam, choice["key"])})
    out.sort(key=lambda c: (not c["primary"], c["key"] in ENDS))
    return {"family": fam, "family_label": FAMILIES[fam], "family_one": ONE[fam], "choices": out, "recommended_choice": primary,
            "cloud": (rec.get("cloud") if rec.get("cloud") in CLOUDS else "aws") if is_k8s(rec) else cloud_of({"family": fam})}


def _text(value, limit, what):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError(f"{what} is text of at most {limit} characters.")
    return value.strip()


def _day(value, what, after: date | None = None, before: date | None = None):
    if value in (None, ""):
        return None
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} is a date written like 2027-01-31.") from None
    if after and day <= after:
        raise ValueError(f"{what} must be after {after.isoformat()}.")
    if before and day > before:
        raise ValueError(f"{what} cannot be after {before.isoformat()}.")
    return day.isoformat()


def _row(conn, rec_id):
    row = conn.execute("SELECT data FROM decisions WHERE recommendation_id = ?", (rec_id,)).fetchone()
    return json.loads(row[0]) if row else None


def _put(conn, d: dict) -> dict:
    conn.execute("INSERT INTO decisions (recommendation_id, service, family, account, choice, status, data, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                 "ON CONFLICT(recommendation_id) DO UPDATE SET service = excluded.service, family = excluded.family, account = excluded.account, "
                 "choice = excluded.choice, status = excluded.status, data = excluded.data, updated_at = excluded.updated_at",
                 (d["recommendation_id"], d["service"], d["family"], d["account"], d["choice"], d["status"], json.dumps(d, sort_keys=True), d["updated_at"]))
    return d


def _event(d: dict, what: str, user: str, now: str) -> None:
    d.setdefault("history", []).append({"what": what, "by": user, "at": now})
    d["history"] = d["history"][-40:]


def decide(conn, rec: dict, data: dict, user: str, may_approve: bool, today: date, now: str) -> dict:
    """Record or replace a decision. rec is the recommendation as the current report has it, never as the page sent it."""
    if not isinstance(data, dict) or set(data) - {"recommendation_id", "service", "choice", "note", "owner", "team", "planned_on", "review_on", "snooze_until", "recommendation", "ask_owner"}:
        raise ValueError("A decision has a choice, a note, an owner, a team and dates.")
    rec_id = rec.get("id") or ""
    if not REC_ID.fullmatch(rec_id) or not SERVICE.fullmatch(rec.get("service") or ""):
        raise ValueError("This recommendation is not in the current report.")
    offered = options(rec)
    choice = next((c for c in offered["choices"] if c["key"] == data.get("choice")), None)
    if choice is None:
        raise ValueError("Choose one of the choices offered for this " + offered["family_one"] + ".")
    note, owner, team = _text(data.get("note"), MAX_NOTE, "The note"), _text(data.get("owner"), 600, "The owner"), _text(data.get("team"), MAX_TEXT, "The team")
    owners = list(dict.fromkeys(o.lower() for o in re.split(r"[\s,;]+", owner) if o))  # one or two owners, each of whom must say yes
    if any(not EMAIL.fullmatch(o) for o in owners):
        raise ValueError("The owner is an email address, so they can be told about it.")
    if len(owners) > MAX_OWNERS:
        raise ValueError(f"Name at most {MAX_OWNERS} owners.")
    owner = owners[0] if owners else ""
    key = choice["key"]
    if key in ("keep", "wrong") and not note:
        raise ValueError("Say why. A " + ("kept resource" if key == "keep" else "wrong finding") + " needs a reason.")
    if key == "hand_off" and not owner:
        raise ValueError("Name the owner who should decide, by email address.")
    asking = data.get("ask_owner") is True and key not in ENDS and bool(owner)
    if choice["risky"] and not note and not asking:  # asking the owner is the check instead (owner's decision, 29 December 2026)
        raise ValueError("This change cannot be undone or puts the service at risk. Ask its owner to confirm, or say why it is safe.")
    review_on = _day(data.get("review_on"), "The review date", after=today) if key == "keep" else None
    if key == "keep" and not review_on:
        review_on = (today + timedelta(days=90)).isoformat()
    snooze_until = _day(data.get("snooze_until"), "The snooze date", after=today) if key == "snooze" else None
    if key == "snooze" and not snooze_until:
        raise ValueError("Snooze until which date?")
    planned_on = _day(data.get("planned_on"), "The planned date") if key not in ENDS else None
    ask_owner = data.get("ask_owner", False)
    if not isinstance(ask_owner, bool):
        raise ValueError("Asking the owner is yes or no.")
    ask_owner = ask_owner and key not in ENDS
    if ask_owner and not owner:
        raise ValueError("Name the owner to ask, by email address.")
    old = _row(conn, rec_id)
    status = ENDS.get(key) or ("waiting_owner" if ask_owner else "approved" if not choice["risky"] or may_approve else "awaiting_approval")
    d = {"recommendation_id": rec_id, "service": rec["service"], "family": offered["family"], "family_label": offered["family_label"],
         "resource_id": resource_id(rec), "resource_arn": str(rec.get("resource_arn") or "")[:400], "account": str(rec.get("account_id") or "")[:40],
         "region": str(rec.get("region") or "")[:30], "title": str(rec.get("title") or "")[:200], "rule_id": str(rec.get("rule_id") or "")[:120],
         "recommended_action": str(rec.get("action") or "")[:200], "choice": key, "choice_label": choice["label"], "risky": choice["risky"],
         "saving_nanos": choice["saving_nanos"] if key not in ENDS else None, "saving_basis": choice["basis"] if key not in ENDS else "",
         "cost_before_nanos": _nanos(rec.get("current_monthly_cost_usd")), "note": note, "owner": owner, "owners": owners, "team": team,
         "planned_on": planned_on, "review_on": review_on, "snooze_until": snooze_until, "status": status,
         "decided_by": user, "decided_at": now, "approved_by": user if status == "approved" else None, "approved_at": now if status == "approved" else None,
         "approval_note": ("Needs no approval" if not choice["risky"] else "Approved when decided by an approver") if status == "approved" else "",
         "done_by": None, "done_on": None, "confirmed_at": None, "confirm_note": "", "came_back_at": None, "measured_nanos": None, "measured_at": None,
         "from_state": (old or {}).get("from_state") if old and old.get("resource_id") == resource_id(rec) else None,
         "ask_owner": ask_owner, "owner_state": "to_ask" if ask_owner else None, "owner_asked_at": None, "owner_asked_by": None, "owner_reminders": 0,
         "owner_answer_at": None, "owner_note": "", "owner_token_hash": None, "owner_token_expires": None, "approver_needed": bool(choice["risky"] and not may_approve),
         "history": (old or {}).get("history", []), "updated_at": now,
         # what the owner is told: what the change does, whether it can be undone, and why it was found, from the report
         "does": str(choice.get("does") or "")[:400], "undo": str(choice.get("undo") or "")[:300],
         "evidence": str(rec.get("logic") or rec.get("detail") or rec.get("reason") or "")[:800],
         "current_setup": str(rec.get("current") or "")[:120], "target": str(rec.get("recommended") or "")[:120], "brief": ""}
    if is_k8s(rec):  # the cloud of the workspace it was decided in, and what the change is, for the collector to confirm it
        d["cloud"] = rec.get("cloud") if rec.get("cloud") in CLOUDS else "aws"
        d["k8s"] = {"cluster": str(rec.get("cluster") or "")[:100], "namespace": str(rec.get("namespace") or "")[:100], "kind": str(rec.get("kind") or "")[:40],
                    "workload": str(rec.get("workload") or "")[:253], "containers": rec.get("containers") or [], "nodes": rec.get("nodes"), "hpa": rec.get("hpa"),
                    "graviton": rec.get("graviton"), "change": str(rec.get("change") or "")[:4000], "rule": str(rec.get("rule_id") or "")[:80]}
    _event(d, f"decided: {choice['label']}" + (" (asks the owner first)" if ask_owner else " (needs approval)" if status == "awaiting_approval" else ""), user, now)
    return _put(conn, d)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def owners_of(d: dict) -> list[str]:
    """Everyone who must say yes: one or two owners (owner's decision, 29 December 2026). Older decisions have one."""
    return list(d.get("owners") or ([d["owner"]] if d.get("owner") else []))


def _asks(d: dict) -> dict:
    """Each owner's answer and link: {email: {"state": "asked" | "confirmed", "hash", "expires", "at", "note"}}.
    An older decision kept one link in owner_token_hash; it is read as its first owner's."""
    asks = dict(d.get("owner_asks") or {})
    if not asks and d.get("owner_token_hash") and d.get("owner"):
        asks[d["owner"]] = {"state": "asked", "hash": d["owner_token_hash"], "expires": d.get("owner_token_expires")}
    return asks


def ask(conn, rec_id: str, user: str, now: str, reminder: bool = False) -> tuple[dict, dict]:
    """Make a new one-time link for each owner who has not said yes, and note that they were asked. Earlier links stop working.
    Returns the decision and {email: link token}; the caller sends the emails. Only the links' hashes are kept."""
    d = _row(conn, rec_id)
    if not d or d["status"] not in ("waiting_owner", "awaiting_approval", "approved") or not d.get("owner"):
        raise ValueError("Only a decision with an owner, not yet done, can be sent to the owner.")
    at = datetime.fromisoformat(now)
    asks, tokens = _asks(d), {}
    for email in owners_of(d):
        if (asks.get(email) or {}).get("state") == "confirmed" and d["status"] == "waiting_owner":
            continue  # a yes already given stands while the others are asked again
        tokens[email] = secrets.token_urlsafe(32)
        asks[email] = {"state": "asked", "hash": _hash(tokens[email]), "expires": (at + timedelta(days=OWNER_LINK_DAYS)).isoformat(timespec="seconds"),
                       "at": None, "note": ""}
    d.update(status="waiting_owner", ask_owner=True, owner_state="asked", owner_asks=asks, owner_token_hash=None, owner_token_expires=None, updated_at=now)
    if reminder:
        d["owner_reminders"] = d.get("owner_reminders", 0) + 1
    else:
        d.update(owner_asked_at=now, owner_asked_by=user, owner_reminders=0)
    if d.get("approved_by") and not d.get("approver_needed"):  # the owners' word now comes before the change goes ahead
        d.update(approved_by=None, approved_at=None, approval_note="")
    _event(d, ("reminded" if reminder else "asked") + " " + " and ".join(tokens), user, now)
    return _put(conn, d), tokens


def by_token(conn, token) -> tuple[dict | None, str, str]:
    """The decision a link belongs to, the owner it was sent to, and "ok"; or None, "" and why the link no longer works."""
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        return None, "", "unknown"
    digest = _hash(token)
    for row in conn.execute("SELECT data FROM decisions WHERE status = 'waiting_owner'"):
        d = json.loads(row[0])
        for email, a in _asks(d).items():
            if a.get("state") == "asked" and a.get("hash") and secrets.compare_digest(a["hash"], digest):
                if datetime.fromisoformat(a["expires"]) < datetime.now(timezone.utc):
                    return None, "", "expired"
                return d, email, "ok"
    return None, "", "unknown"


def answer(conn, token, yes, note, now: str) -> dict:
    """An owner's answer from their link: go ahead, or keep it. The link works once. With two owners, both must say yes;
    either one saying keep keeps it."""
    d, email, why = by_token(conn, token)
    if d is None:
        raise ValueError("This link has expired or was already used." if why == "expired" else "This link does not work any more. It may have been used, or a newer email replaced it.")
    if not isinstance(yes, bool):
        raise ValueError("Choose go ahead or keep it.")
    note = _text(note, MAX_NOTE, "The reason")
    if not yes and not note:
        raise ValueError("Say why it should stay, so the team knows.")
    asks = _asks(d)
    asks[email] = {"state": "confirmed" if yes else "declined", "hash": None, "expires": None, "at": now, "note": note}
    d.update(owner_asks=asks, owner_answer_at=now, owner_note=note, owner_token_hash=None, owner_token_expires=None, updated_at=now)
    if yes:
        waiting = [e for e in owners_of(d) if asks.get(e, {}).get("state") != "confirmed"]
        _event(d, f"{email} confirmed: go ahead" + (f"; waiting for {' and '.join(waiting)}" if waiting else ""), email, now)
        if not waiting:
            d["owner_state"] = "confirmed"
            if d.get("approver_needed"):
                d["status"] = "awaiting_approval"
            else:
                everyone = " and ".join(owners_of(d))
                d.update(status="approved", approved_by=everyone, approved_at=now,
                         approval_note=("Owners" if len(owners_of(d)) > 1 else "Owner") + " confirmed; needs no other approval")
    else:
        for other in asks.values():  # the other owner's link stops working: the decision is settled
            other["hash"] = None
        today = datetime.fromisoformat(now).date()
        d.update(status="kept", choice="keep", choice_label="Keep as it is", saving_nanos=None, saving_basis="", risky=False, owner_state="declined",
                 note=f"The owner, {email}, said keep it: {note}", review_on=(today + timedelta(days=90)).isoformat())
        _event(d, f"{email} said keep it", email, now)
    return _put(conn, d)


MAX_HANDOVERS = 3  # how often a decision can be passed on by people who say it is not theirs


def hand_over(conn, token, new_owner, now: str) -> tuple[dict, str, str]:
    """The person a link was sent to is not the owner (left the company, a stale tag, the wrong team) and names who is.
    Their link stops working, the named person takes their place and gets a new link. Returns the decision, the new owner and their link."""
    d, email, why = by_token(conn, token)
    if d is None:
        raise ValueError("This link has expired or was already used." if why == "expired" else "This link does not work any more. It may have been used, or a newer email replaced it.")
    new_owner = _text(new_owner, 254, "The owner").lower()
    if not EMAIL.fullmatch(new_owner):
        raise ValueError("Give the owner's email address.")
    if new_owner in owners_of(d):
        raise ValueError(f"{new_owner} is already asked.")
    if d.get("handovers", 0) >= MAX_HANDOVERS:
        raise ValueError("This has been passed on too often. Tell the person who asked you, so they can choose the owner.")
    owners = [new_owner if e == email else e for e in owners_of(d)]
    asks = _asks(d)
    asks.pop(email, None)
    token = secrets.token_urlsafe(32)
    asks[new_owner] = {"state": "asked", "hash": _hash(token),
                       "expires": (datetime.fromisoformat(now) + timedelta(days=OWNER_LINK_DAYS)).isoformat(timespec="seconds"), "at": None, "note": ""}
    d.update(owners=owners, owner=owners[0], owner_asks=asks, handovers=d.get("handovers", 0) + 1, updated_at=now)
    _event(d, f"{email} said they are not the owner and named {new_owner}", email, now)
    return _put(conn, d), new_owner, token


def reminders_due(conn, now: datetime) -> list[str]:
    """Decisions whose owner has not answered 3 and 7 days after the first email."""
    due = []
    for row in conn.execute("SELECT data FROM decisions WHERE status = 'waiting_owner'"):
        d = json.loads(row[0])
        if d.get("owner_state") != "asked" or not d.get("owner_asked_at"):
            continue
        sent = d.get("owner_reminders", 0)
        if sent < len(OWNER_REMINDERS) and now - datetime.fromisoformat(d["owner_asked_at"]) >= timedelta(days=OWNER_REMINDERS[sent]):
            due.append(d["recommendation_id"])
    return due


def facts(d: dict) -> list[tuple[str, str]]:
    """What the owner needs to decide, from the report: the resource, the change, its cost and saving, whether it can be undone, and why
    it was found. The email, the owner's page and the AI summary are all made from these."""
    usd = lambda n: f"${Decimal(n) / NANOS:,.2f} a month"  # noqa: E731
    rows = [("Resource", f"{ONE.get(d['family'], 'resource')} {d['resource_id']}"), ("Account and Region", f"{d['account'] or '–'}, {d['region'] or '–'}"),
            ("Change", d["choice_label"] + (f" ({d['current_setup']} to {d['target']})" if d.get("current_setup") and d.get("target") else ""))]
    rows += [("What it does", d["does"])] if d.get("does") else []
    rows += [("Costs now", usd(d["cost_before_nanos"]))] if d.get("cost_before_nanos") else []
    rows.append(("Expected saving", "About " + usd(d["saving_nanos"]) if d.get("saving_nanos") else "Not estimated"))
    rows.append(("Can it be undone", "No. It cannot be undone." if d.get("risky") else d.get("undo") or "Yes"))
    rows += [("Why it was found", d["evidence"])] if d.get("evidence") else []
    rows += [("Finding", d["title"])] if d.get("title") else []
    rows += [("Their note", d["note"])] if d.get("note") else []
    return rows


def with_brief(conn, rec_id: str, brief: str) -> dict:
    """Keep the AI summary for the owner, so reminders and the owner's page say the same."""
    d = _row(conn, rec_id)
    d["brief"] = str(brief or "")[:900]
    return _put(conn, d)


def owner_email(d: dict, link: str, asked_by: str, reminder: bool, to: str = "") -> tuple[str, str]:
    """The email to one owner. Plain text: a short summary, then the facts it was made from, and the one link to answer."""
    what = ONE.get(d["family"], "resource")
    others = [o for o in owners_of(d) if o != (to or d.get("owner"))]
    lines = [("A reminder: " if reminder else "") + f"{asked_by} would like to make a change to a resource you own, and asks you first."
             + (f" {' and '.join(others)} is asked too; the change goes ahead only if you both say yes." if others else ""), ""]
    if d.get("brief"):
        lines += [d["brief"], "(Summary written by CostLens's AI from the facts below.)", ""]
    lines += [f"{k}: {v}" for k, v in facts(d)]
    lines += ["", "Answer here, with one click and an optional reason:", link, "",
              f"The link works once and for {OWNER_LINK_DAYS} days. Nothing changes until you answer.",
              "Not the owner? Open the link and name who is; they are asked instead.", "Sent by CostLens."]
    return (("Reminder: " if reminder else "") + f"Can {what} {d['resource_id']} change? ({d['choice_label']})")[:100], "\n".join(lines)


def approve(conn, rec_id: str, user: str, now: str) -> dict:
    d = _row(conn, rec_id)
    if not d or d["status"] != "awaiting_approval":
        raise ValueError("This decision is not waiting for approval.")
    d.update(status="approved", approved_by=user, approved_at=now, approval_note="Approved by an approver", updated_at=now)
    _event(d, "approved", user, now)
    return _put(conn, d)


def done(conn, rec_id: str, user: str, done_on, today: date, now: str) -> dict:
    d = _row(conn, rec_id)
    if d and d["status"] == "waiting_owner":
        raise ValueError("The owner has not answered yet.")
    if not d or d["status"] != "approved":
        raise ValueError("Only an approved decision can be marked done.")
    d.update(status="done", done_by=user, done_on=_day(done_on or today.isoformat(), "The day it was done", before=today), updated_at=now)
    _event(d, "marked done", user, now)
    return _put(conn, d)


def clear(conn, rec_id: str, user: str, now: str) -> None:
    if not REC_ID.fullmatch(rec_id or "") or not _row(conn, rec_id):
        raise ValueError("There is no decision to clear.")
    conn.execute("DELETE FROM decisions WHERE recommendation_id = ?", (rec_id,))


def get(conn, rec_id: str) -> dict | None:
    return _row(conn, rec_id) if REC_ID.fullmatch(rec_id or "") else None


def attention(d: dict, today: date) -> list[str]:
    """What a person should look at: a review that is due, a snooze that ended, a change not done in time, one that came back."""
    flags = []
    if d["status"] == "kept" and d.get("review_on") and d["review_on"] <= today.isoformat():
        flags.append("review_due")
    if d["status"] == "snoozed" and d.get("snooze_until") and d["snooze_until"] <= today.isoformat():
        flags.append("snooze_ended")
    if d["status"] in ("approved", "awaiting_approval"):
        since = (d.get("planned_on") or (d.get("approved_at") or d["decided_at"])[:10])
        if d.get("planned_on"):
            late = d["planned_on"] < today.isoformat()
        else:
            late = date.fromisoformat(since) + timedelta(days=OVERDUE_DAYS) < today
        if late:
            flags.append("not_done")
    if d.get("came_back_at"):
        flags.append("came_back")
    if d["status"] == "waiting_owner":
        flags.append("waiting_owner")
    return flags


def cloud_of(d: dict) -> str:
    if d.get("cloud") in CLOUDS:
        return d["cloud"]
    fam = str(d.get("family") or "")
    return "azure" if fam.startswith("az_") else "gcp" if fam.startswith("gcp_") else "aws"


def listing(conn, today: date, cloud: str = "aws") -> list[dict]:
    """The decisions of one workspace: AWS and Azure are kept apart, as everything else is."""
    rows = [json.loads(r[0]) for r in conn.execute("SELECT data FROM decisions ORDER BY updated_at DESC")]
    return [{**d, "attention": attention(d, today)} for d in rows if cloud_of(d) == cloud]


def families(cloud: str = "aws") -> dict:
    return {k: v for k, v in FAMILIES.items() if k.startswith("k8s_") or cloud_of({"family": k}) == cloud}


def as_outcome(d: dict | None) -> dict | None:
    """What the safety verdict needs from a decision: a person kept it, or said the finding is wrong, and why."""
    if d and d["status"] in ("kept", "wrong"):
        return {"outcome": "keep_justified", "note": d["note"]}
    if d and d["status"] in ("approved", "done", "confirmed", "measured") and d["choice"] not in ("savings_plan", "reserved"):
        return {"outcome": "confirmed_waste", "note": d["note"]}  # a person approved the change; what AWS shows now still counts more
    return None


def wrong_by_rule(rows: list[dict]) -> list[dict]:
    """How often each check was marked wrong, with the reasons, so poor checks are seen."""
    found = {}
    for d in rows:
        if d["status"] == "wrong":
            key = d.get("rule_id") or d.get("recommended_action") or "Unnamed check"
            found.setdefault(key, []).append(d["note"])
    return sorted(({"check": k, "times": len(v), "reasons": v[:5]} for k, v in found.items()), key=lambda x: (-x["times"], x["check"]))


def planned(conn, cloud: str = "aws") -> dict:
    """Decided savings that are not yet on the bill: approved or done, not yet measured. For the forecast of one cloud's bill."""
    rows = [json.loads(r[0]) for r in conn.execute("SELECT data FROM decisions WHERE status IN ('approved', 'done', 'confirmed')")]
    rows = [d for d in rows if cloud_of(d) == cloud]
    priced = [d for d in rows if d.get("saving_nanos")]
    return {"monthly_nanos": sum(d["saving_nanos"] for d in priced), "count": len(priced), "unpriced": len(rows) - len(priced),
            "items": [{"on": d.get("done_on") or d.get("planned_on"), "monthly_nanos": d["saving_nanos"]} for d in priced]}


# ---------------------------------------------------------------- confirming in the account, and measuring on the bill

INVENTORY = {"ec2": "ec2", "ebs": "ebs", "snapshot": "snapshot", "public_ip": "public_ip", "rds": "rds", "s3": "s3"}


def _state(fam: str, row: dict | None) -> dict | None:
    if row is None:
        return None
    keep = {"ec2": ("state", "instance_type", "tag_nightly_shutdown"), "ebs": ("state", "volume_type"), "snapshot": ("state", "storage_tier"),
            "public_ip": ("associated",), "rds": ("db_instance_class", "storage_type", "db_instance_status"), "s3": ("lifecycle_rule_count",)}[fam]
    return {k: row.get(k) for k in keep}


def _confirmed(check: str, before: dict | None, now: dict | None) -> tuple[bool, bool]:
    """(the change is seen in the account, the old state is back). Unknown checks are neither."""
    if check == "gone":
        return now is None or now.get("state") in ("terminated", "shutting-down", "deleting", "deleted"), False
    if now is None:
        return False, False
    if check == "stopped":
        return now.get("state") in ("stopped", "stopping"), False
    if check == "tagged":
        return str(now.get("tag_nightly_shutdown") or "").lower() == "true", False
    if check in ("type_changed", "class_changed"):
        field = "instance_type" if check == "type_changed" else "db_instance_class"
        if not before or not before.get(field):
            return False, False
        return now.get(field) != before[field], False
    if check == "gp3":
        return now.get("volume_type") == "gp3", False
    if check == "storage_gp3":
        return now.get("storage_type") == "gp3", False
    if check == "archived":
        return str(now.get("storage_tier") or "").lower() == "archive", False
    if check == "lifecycle":
        return (now.get("lifecycle_rule_count") or 0) > 0, False
    return False, False


def _came_back(check: str, before: dict | None, now: dict | None) -> bool:
    if now is None or check in (None, "gone"):
        return False
    if check == "stopped":
        return now.get("state") == "running"
    if check == "tagged":
        return str(now.get("tag_nightly_shutdown") or "").lower() != "true"
    if check in ("type_changed", "class_changed"):
        field = "instance_type" if check == "type_changed" else "db_instance_class"
        return bool(before and before.get(field)) and now.get(field) == before[field]
    if check == "gp3":
        return now.get("volume_type") == "gp2"
    if check == "storage_gp3":
        return now.get("storage_type") == "gp2"
    return False


KUBE_SEEN = frozenset({"rightsize", "set_requests", "raise_memory", "snapshot_delete", "lower_min", "use_spot", "use_arm", "larger_nodes", "fewer_nodes", "change"})


def seen_by_costlens(fam: str, choice: str) -> bool:
    """True when the hourly look can see this change in the cloud by itself, so nobody marks it done."""
    if fam.startswith("k8s_"):
        return choice in KUBE_SEEN
    if fam.startswith("az_"):
        from .azure_decisions import CHECKS
        return (fam, choice) in CHECKS
    if fam.startswith("gcp_"):
        from .gcp_decisions import CHECKS
        return (fam, choice) in CHECKS
    return fam in INVENTORY and bool(next((c["check"] for c in CHOICES.get(fam, []) if c["key"] == choice), None))


def implemented(d: dict, now: str, where: str) -> None:
    """The change was seen: an approved decision is implemented from today, a marked one is confirmed. Measured 30 days later."""
    if d["status"] == "approved":
        d.update(done_on=now[:10], done_by="CostLens")
    d.update(status="confirmed", confirmed_at=now, confirm_note=f"Seen in {where}")
    _event(d, f"implemented: seen in {where}", "CostLens", now)


def _check_of(d: dict) -> str | None:
    return next((c["check"] for c in CHOICES.get(d["family"], []) if c["key"] == d["choice"]), None)


def check_all(conn, survey, resource_costs, today: date, now: str) -> dict:
    """The hourly look: note each resource's state before a change, confirm changes that were made, notice ones that came back,
    and measure a saving once a change has had 30 whole days on the bill. Reads only."""
    rows = [json.loads(r[0]) for r in conn.execute("SELECT data FROM decisions WHERE status IN ('approved', 'done', 'confirmed', 'measured', 'awaiting_approval', 'waiting_owner')")]
    kinds = {INVENTORY[d["family"]] for d in rows if d["family"] in INVENTORY}
    done_count = {"confirmed": 0, "came_back": 0, "measured": 0}
    inventory = survey(kinds) if kinds else {}
    for d in rows:
        kind, check = INVENTORY.get(d["family"]), _check_of(d)
        info = inventory.get(kind) if kind else None
        if info is None:
            continue
        found = next((r for r in info["records"] if r.get("resource_id") == d["resource_id"] and (not d["account"] or r.get("account") == d["account"])), None)
        state = _state(d["family"], found)
        changed = False
        seen = d["status"] in ("approved", "done") and check and (found is not None or info.get("complete")) and _confirmed(check, d.get("from_state"), state)[0]
        if seen:  # looked at before the state is noted again, so the change itself is never taken for the state before it
            implemented(d, now, "the account")
            done_count["confirmed"] += 1
            changed = True
        elif d["status"] in ("waiting_owner", "awaiting_approval", "approved") and state is not None:  # the state before the change, for comparing later
            if d.get("from_state") != state:
                d["from_state"], changed = state, True
        elif d["status"] in ("confirmed", "measured") and not d.get("came_back_at") and _came_back(check, d.get("from_state"), state):
            d["came_back_at"] = now
            _event(d, "the change came back", "CostLens", now)
            done_count["came_back"] += 1
            changed = True
        if changed:
            d["updated_at"] = now
            _put(conn, d)
    due = [d for d in rows if cloud_of(d) == "aws" and d["status"] in ("done", "confirmed") and d.get("done_on") and d.get("cost_before_nanos") is not None
           and date.fromisoformat(d["done_on"]) + timedelta(days=MEASURE_DAYS) <= today]
    if due and resource_costs is not None:
        try:
            costs = resource_costs([{"kind": INVENTORY.get(d["family"], "ec2"), "account": d["account"], "id": d["resource_arn"] or d["resource_id"]} for d in due])["costs"]
        except Exception:  # noqa: BLE001 - measured at a later check
            costs = []
        for d, cost in zip(due, costs):
            after = 0 if cost is None else int(cost["nanos"])  # a resource the bill no longer names costs nothing
            d.update(status="measured", measured_nanos=d["cost_before_nanos"] - after, measured_at=now, updated_at=now)
            _event(d, "saving measured on the bill", "CostLens", now)
            _put(conn, d)
            done_count["measured"] += 1
    return done_count


def digest(rows: list[dict], today: date, site: str) -> dict[str, tuple[str, str]]:
    """One weekly email per owner: their decisions that are late, and kept resources due for review."""
    mine = {}
    for d in rows:
        flags = [f for f in d["attention"] if f in ("not_done", "review_due", "came_back")]
        for owner in owners_of(d) if flags else []:
            mine.setdefault(owner, []).append((d, flags))
    words = {"not_done": "decided but not done", "review_due": "kept, review due", "came_back": "changed, but it came back"}
    out = {}
    for owner, items in sorted(mine.items()):
        lines = [f"CostLens savings logbook: what needs you, {today.isoformat()}", ""]
        for d, flags in items[:50]:
            lines.append(f"- {ONE.get(d['family'], 'resource')} {d['resource_id']} ({d['account']}, {d['region']}): {d['choice_label']}, {', '.join(words[f] for f in flags)}")
        lines += ["", f"Open Optimize, then Savings logbook: {site}", "You get this once a week while something needs you."]
        out[owner] = (f"Savings logbook: {len(items)} item{'s' if len(items) != 1 else ''} need{'' if len(items) != 1 else 's'} you", "\n".join(lines))
    return out


def migrate(conn, now: str) -> int:
    """Carry the three earlier outcomes over once: confirmed waste, keep (justified) and needs owner."""
    moved = 0
    for r in conn.execute("SELECT recommendation_id, service, outcome, note, user_id, updated_at FROM rec_outcomes").fetchall():
        if _row(conn, r[0]):
            continue
        key = {"confirmed_waste": "recommended", "keep_justified": "keep", "needs_owner": "hand_off"}.get(r[2])
        if not key:
            continue
        status = ENDS.get(key, "approved")
        d = {"recommendation_id": r[0], "service": r[1] or "other", "family": "other", "family_label": FAMILIES["other"], "resource_id": r[0].split("-")[-1][:120],
             "resource_arn": "", "account": "", "region": "", "title": "", "rule_id": "", "recommended_action": "", "choice": key,
             "choice_label": {"recommended": "Make the recommended change", "keep": "Keep as it is", "hand_off": "Not ours, hand it on"}[key], "risky": False,
             "saving_nanos": None, "saving_basis": "Not estimated", "cost_before_nanos": None, "note": r[3] or "Carried over from an earlier decision.", "owner": "",
             "team": "", "planned_on": None, "review_on": (date.fromisoformat(r[5][:10]) + timedelta(days=90)).isoformat() if key == "keep" else None,
             "snooze_until": None, "status": status, "decided_by": r[4], "decided_at": r[5], "approved_by": r[4] if status == "approved" else None,
             "approved_at": r[5] if status == "approved" else None, "approval_note": "Carried over" if status == "approved" else "", "done_by": None, "done_on": None,
             "confirmed_at": None, "confirm_note": "", "came_back_at": None, "measured_nanos": None, "measured_at": None, "from_state": None,
             "history": [{"what": "carried over from the earlier outcome", "by": r[4], "at": now}], "updated_at": r[5]}
        _put(conn, d)
        moved += 1
    return moved


def today_utc() -> date:
    return datetime.now(timezone.utc).date()
