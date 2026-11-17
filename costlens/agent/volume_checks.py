"""Detect EBS policy violations from point-in-time volume inventory."""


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


def synthetic_snapshot():
    volumes = [
        {"VolumeId": "vol-stg-pool", "VolumeType": "gp2", "State": "in-use",
         "Attachments": [{"State": "attached", "InstanceId": "i-example-staging"}]},
        {"VolumeId": "vol-example-unused", "VolumeType": "gp3", "State": "available", "Attachments": []},
    ]
    return {"source": "Synthetic EBS inventory", "as_of": "2026-11-03T00:00:00Z",
            "account": "410987654321", "region": "eu-west-1", "volumes": [evaluate(v) for v in volumes]}
