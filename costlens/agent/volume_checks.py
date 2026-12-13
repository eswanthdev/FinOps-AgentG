"""Detect EBS policy violations from point-in-time volume inventory."""

import re
from collections import defaultdict

STORAGE_TYPE = re.compile(r"(?:[A-Za-z0-9]+-)?EBS:VolumeUsage\.(gp2|gp3|io1|io2|sc1|st1)$", re.I)


def evaluate(volume):
    volume_type = volume.get("VolumeType")
    state = volume.get("State")
    attachments = volume.get("Attachments")
    type_status = "Unknown" if not volume_type else "Non-compliant" if volume_type == "gp2" else "Pass"
    attachment_status = "Unknown"
    if state == "available" and attachments == []:
        attachment_status = "Non-compliant"
    elif state == "in-use" and isinstance(attachments, list) and any(
        a.get("State") == "attached" and a.get("InstanceId") for a in attachments
    ):
        attachment_status = "Pass"
    return {"volume_id": volume["VolumeId"], "volume_type": volume_type, "state": state,
            "gp2_rule": type_status, "attachment_rule": attachment_status}


def billing_volume_checks(rows, as_of, total=None):
    """Evaluate the latest observed storage usage per volume; CUR is not live inventory."""
    volumes = []
    for row in rows:
        usage_types = row["usage_types"]
        types = {match.group(1).lower() if (match := STORAGE_TYPE.fullmatch(usage)) else None
                 for usage in usage_types}
        volume_type = next(iter(types)) if len(types) == 1 and None not in types else None
        volume = evaluate({"VolumeId": row["volume_id"], "VolumeType": volume_type})
        volume.update(account=row["account"], region=row["region"], observed_at=row["observed_at"],
                      usage_types=usage_types)
        volumes.append(volume)
    observed_total = len(volumes) if total is None else total
    return {"source": "CUR storage usage", "as_of": as_of, "volumes": volumes,
            "total_observed": observed_total, "truncated": observed_total > len(volumes),
            "limitation": "Billing observations are not a complete or current volume inventory; unbilled and later-changed volumes may be absent."}


def local_billing_volume_checks(conn, window):
    """Read the latest billed storage usage per scoped volume from the local CUR database."""
    if not window:
        return None
    grouped = defaultdict(list)
    for row in conn.execute("""
        SELECT account_id, region, resource_id, usage_date, usage_type
        FROM line_items
        WHERE usage_date BETWEEN ? AND ? AND service = 'AmazonEC2'
          AND resource_id LIKE '%vol-%' AND usage_type LIKE '%EBS:VolumeUsage%'
          AND line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')
        ORDER BY account_id, region, resource_id, usage_date DESC
    """, (window["start"], window["end"])):
        grouped[(row["account_id"], row["region"], row["resource_id"])].append(row)
    rows = []
    for (account, region, volume_id), observations in grouped.items():
        latest = observations[0]["usage_date"]
        rows.append(dict(account=account, region=region, volume_id=volume_id, observed_at=latest,
                         usage_types=sorted({r["usage_type"] for r in observations if r["usage_date"] == latest})))
    return billing_volume_checks(rows, window["end"])
