from types import SimpleNamespace

import pytest

from costlens.agent import authored_rules as rules
from costlens.agent import policy_language as language
from costlens.store import connect


def test_model_compiles_custom_compound_policy_and_rechecks_new_evidence():
    conn = connect(":memory:")
    spec = {"service": "network_transfer", "any_of": [[
        {"field": "source_region", "op": "ne", "other_field": "destination_region"},
        {"field": "transferred_bytes", "op": "gt", "value": "500"}]]}
    client = SimpleNamespace(create=lambda *_: SimpleNamespace(content=[
        {"type": "tool_use", "name": "define_policy", "input": spec}]))
    instruction = "Flag transfers across regions above 500 bytes"
    key = rules.compile_rule(instruction, lambda text: language.translate(text, client))
    rules.save(conn, instruction, key)
    assert rules.results(conn, {})[0]["status"] == "awaiting_evidence"
    row = dict(service="network_transfer", account="1", region="a", resource_id="flow", source_region="a",
               destination_region="b", transferred_bytes=501)
    result = rules.results(conn, {"policy_observations": [row]})[0]
    assert result["failed"] == ["flow (1, a)"] and result["unknown"] == 0
    assert language.matches(dict(row, destination_region="a"), spec) is False
    assert language.matches(dict(row, transferred_bytes=None), spec) is None
    assert language.matches(dict(row, destination_region="a", transferred_bytes=None), spec) is False


def test_public_ip_boolean_and_unknown():
    policy = {"service": "public_ip", "any_of": [[{"field":"associated","op":"eq","value":"false"}]]}
    assert language.matches({"associated":False}, policy) is True
    assert language.matches({"associated":True}, policy) is False
    assert language.matches({}, policy) is None
    with pytest.raises(ValueError):
        language.validate(dict(policy, any_of=[[{"field":"associated","op":"execute","value":"false"}]]))
