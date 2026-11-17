from costlens.agent.volume_checks import evaluate


def test_independent_volume_violations():
    v = evaluate({"VolumeId": "example", "VolumeType": "gp2", "State": "available", "Attachments": []})
    assert v["gp2_rule"] == v["attachment_rule"] == "Non-compliant"


def test_missing_or_transitional_attachment_is_unknown():
    for fields in ({}, {"State": "available"}, {"State": "creating", "Attachments": []},
                   {"State": "in-use", "Attachments": [{"State": "attaching"}]}):
        assert evaluate({"VolumeId": "example", **fields})["attachment_rule"] == "Unknown"
