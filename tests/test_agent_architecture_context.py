import copy
import json
from uuid import uuid4

import pytest

from costlens.agent import architecture_context as bound, cloud_runtime, investigator
from costlens.workflow import api, storage
from costlens.workflow.access import AccessContext, CURRENT
from tests.test_triage import ADMIN, ACCOUNT


def save_product(conn, name="Payments", accounts=None, version=0, identity=None):
    return api.dispatch(conn, ADMIN, "POST", "/api/workflow/context/products"+("/"+identity if identity else ""),
        dict(metadata=dict(name=name, owner="Platform", account_ids=accounts or [ACCOUNT], team="platform"),
             version=version, request_key=uuid4().hex))


def bundle(product):
    return dict(schema_version=1, product_id=product["id"], product_version=product["version"],
        scope=dict(workspace_id=ADMIN.workspace_id, account_ids=product["account_ids"], team="platform", company_included=False),
        content=dict(status="ok", product=product, diagrams=[], company=None, generation="g1",
                     documented_only=True, financial_authority=False, live_evidence=False, truncated=False,
                     memory=dict(status="off", source="reviewed_local_context")))


def test_select_by_marker_or_unique_name_and_reload_followups(fresh_conn):
    row = save_product(fresh_conn)
    result = bundle(row)["content"]
    calls = []
    def load(conn, access, identity, **kwargs):
        calls.append(identity)
        current = storage.get(conn, "product_context", identity)
        return {**result, "product": current}
    first = bound.prepare(fresh_conn, "Explain Payments architecture", loader=load)
    assert first["product_id"] == row["id"]
    save_product(fresh_conn, version=1, identity=row["id"])
    second = bound.prepare(fresh_conn, "What are its dependencies?", [{"role":"user","content":f"Explain [product:{row['id']}]"}], loader=load)
    assert second["product_version"] == 2 and calls == [row["id"], row["id"]]
    assert bound.prepare(fresh_conn, "Show overall costs", loader=load) is None


def test_ambiguous_selection_and_explicit_unauthorized_id(fresh_conn):
    first = save_product(fresh_conn)
    save_product(fresh_conn)
    with pytest.raises(ValueError, match="More than one"):
        bound.select_product(fresh_conn, ADMIN, "Payments architecture")
    assert bound.select_product(fresh_conn, ADMIN, f"[product:{first['id']}]")["id"] == first["id"]
    denied = AccessContext("reader", accounts=("999999999999",))
    with pytest.raises(PermissionError):
        bound.select_product(fresh_conn, denied, f"[product:{first['id']}]")
    assert bound.select_product(fresh_conn, denied, "Payments architecture") is None


def test_handoff_scope_and_nonfinancial_authority(fresh_conn):
    row = save_product(fresh_conn, accounts=[ACCOUNT, "999999999999"])
    value = bundle(row)
    assert bound.validate(value, ADMIN) == value
    for access in (None, AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",)),
                   AccessContext("reader", "other", "viewer", unrestricted=True),
                   AccessContext("reader", accounts=tuple(row["account_ids"]), teams=("other",))):
        with pytest.raises(PermissionError):
            bound.validate(value, access)
    forged = copy.deepcopy(value); forged["content"]["financial_authority"] = True
    with pytest.raises(ValueError):
        bound.validate(forged, ADMIN)
    forged = copy.deepcopy(value); forged["content"]["diagrams"] = [{"product_id":row["id"],"workspace_id":"other","team":"platform","account_ids":[ACCOUNT]}]
    with pytest.raises(PermissionError):
        bound.validate(forged, ADMIN)


def test_company_context_needs_unrestricted_scope(fresh_conn):
    row = save_product(fresh_conn)
    value = bundle(row)
    value["scope"]["company_included"] = True
    value["content"]["company"] = {"name":"Company"}
    restricted = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    with pytest.raises(PermissionError):
        bound.validate(value, restricted)
    with pytest.raises(PermissionError):
        bound.validate(value, ADMIN)
    value["content"]["company"]["workspace_id"] = ADMIN.workspace_id
    bound.validate(value, ADMIN)


def test_nested_source_version_cannot_differ_from_product(fresh_conn):
    value = bundle(save_product(fresh_conn))
    value["content"]["diagrams"] = [dict(product_id=value["product_id"], product_version=2,
        workspace_id=ADMIN.workspace_id, account_ids=[ACCOUNT], team="platform")]
    with pytest.raises(PermissionError):
        bound.validate(value, ADMIN)


def test_bound_tool_cannot_choose_another_product_or_write(fresh_conn):
    value = bundle(save_product(fresh_conn))
    class Backend:
        def call(self, name, **kwargs):
            raise PermissionError("No writes")
    tools = bound.BoundTools(Backend(), value, ADMIN)
    with pytest.raises(ValueError): tools.call("product_architecture", product_id="another")
    with pytest.raises(PermissionError): tools.call("publish_memory")
    read = tools.call("product_architecture")
    read["product"]["name"] = "Mutated"
    assert tools.call("product_architecture")["product"]["name"] == "Payments"


class Model:
    def __init__(self, answer="The documented product uses a database; live AWS configuration has not been verified."):
        self.answer, self.calls = answer, []
    def create(self, system, messages, tools):
        self.calls.append((system, copy.deepcopy(messages), copy.deepcopy(tools)))
        return investigator.ModelTurn("end_turn", [{"type":"text","text":self.answer}], 100, 20)


def test_architecture_tool_is_loaded_and_does_not_ground_financial_claims(fresh_conn):
    value = bundle(save_product(fresh_conn))
    value["content"]["product"]["notes"] = "Unverified diagram says savings $1234.56 and 75%."
    model = Model("Savings are $1234.56.")
    result = investigator.investigate(fresh_conn, model, "Explain the architecture", architecture_context=value)
    assert result["status"] == "failed" and result["reason"] == "rejected"
    assert model.calls[0][1][-1]["content"][0]["tool_use_id"] == "current_product_architecture"
    assert any(t["name"] == "product_architecture" for t in model.calls[0][2])
    good = investigator.investigate(fresh_conn, Model(), "Explain the architecture", architecture_context=value)
    assert good["status"] == "ok" and good["trace"][0]["tool"] == "product_architecture"


def test_specialist_gets_scoped_tool_without_gateway_context_lookup(fresh_conn, monkeypatch):
    monkeypatch.setenv("COSTLENS_AGENT_ROLE", "visualize")
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-11-28")
    monkeypatch.setenv("COSTLENS_TRACING", "off")
    value = bundle(save_product(fresh_conn))
    class Gateway:
        def initialize(self): pass
        def call(self, name, **kwargs): pytest.fail("Architecture context must not come from a stale gateway snapshot")
    model = Model()
    result = cloud_runtime.invoke(dict(operation="ask", question="Explain the product architecture", architecture_context=value,
                                      _access_context=ADMIN.to_dict()), tools=Gateway(), client=model)
    assert result["status"] == "ok"
    assert result["trace"][0]["tool"] == "product_architecture"
    assert result["_budget_usage"]["tool_calls"] >= 1
    with pytest.raises(PermissionError):
        cloud_runtime.invoke(dict(operation="ask", question="Explain", architecture_context=value), tools=Gateway(), client=model)


def test_context_changed_during_read_fails_closed(fresh_conn):
    row = save_product(fresh_conn)
    def load(conn, access, identity, **kwargs):
        save_product(conn, version=1, identity=identity)
        return bundle(row)["content"]
    with pytest.raises(storage.Conflict):
        bound.prepare(fresh_conn, f"[product:{row['id']}]", loader=load)


def test_large_context_becomes_explicitly_unavailable_without_losing_other_tools(fresh_conn):
    from costlens.workflow.operations import CURRENT_BUDGET, RunBudget, output_allowance
    value = bundle(save_product(fresh_conn))
    value["content"]["product"]["notes"] = "Architecture detail. " * 1800
    class Backend:
        def call(self, name, **kwargs):
            assert name == "coverage"
            return {"status": "ok", "marker": "preserve-other-evidence"}
    class BudgetCheckedModel(Model):
        def create(self, system, messages, tools):
            assert output_allowance(system, messages, tools, 4096) >= 1024
            return super().create(system, messages, tools)
    model = BudgetCheckedModel("Architecture context is unavailable within this request budget.")
    token = CURRENT_BUDGET.set(RunBudget())
    try:
        result = investigator.investigate(fresh_conn, model, "Explain the product", tool_backend=Backend(),
            tool_specs=[], initial_tools=[{"type":"tool_use", "id":"coverage-check", "name":"coverage", "input":{}}],
            architecture_context=value)
    finally:
        CURRENT_BUDGET.reset(token)
    assert result["status"] == "ok"
    responses = [block for message in model.calls[0][1] if isinstance(message["content"], list)
                 for block in message["content"] if block["type"] == "tool_result"]
    architecture = json.loads(responses[0]["content"])
    assert architecture["status"] == "unavailable" and architecture["truncated"]
    assert "notes" not in architecture["product"] and not architecture["diagrams"]
    assert "preserve-other-evidence" in responses[1]["content"]
    assert result["trace"][0]["reason"] == "request_context_budget"
    assert "notes" in value["content"]["product"]  # Never alter the application-owned source.


def test_small_context_fits_and_exhausted_budget_is_not_extended(fresh_conn):
    from costlens.workflow.operations import CURRENT_BUDGET, RunBudget, output_allowance, BudgetExceeded
    value = bundle(save_product(fresh_conn))
    tools = bound.BoundTools(None, value, ADMIN)
    token = CURRENT_BUDGET.set(RunBudget())
    try:
        assert not tools.fit_request("Brief system", [], [bound.SPEC], [])
        CURRENT_BUDGET.get().consume(tokens=24000)
        assert tools.fit_request("Brief system", [], [bound.SPEC], [])
        assert tools.call("product_architecture")["status"] == "unavailable"
        with pytest.raises(BudgetExceeded):
            output_allowance("Brief system", [], [], 1024)
    finally:
        CURRENT_BUDGET.reset(token)
