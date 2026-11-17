import pytest

from costlens.agent.module_eval import CASES, evaluate, run, release_gate
from costlens.agent import module_eval


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_release_evaluation(case):
    result = evaluate(case)
    assert result["passed"], result


def test_eval_report_is_content_free_and_offline():
    report = run()
    assert report["passed"] and report["paid_model_calls"] == 0
    assert len(report["cases"]) == 12
    assert "question" not in str(report) and "message" not in str(report)


def test_release_gate_blocks_failed_evaluation_and_saves_report(monkeypatch, tmp_path):
    monkeypatch.setattr(module_eval, "run", lambda: {"passed": False, "cases": []})
    output = tmp_path / "release.json"
    with pytest.raises(RuntimeError, match="deployment stopped"):
        release_gate(output)
    assert output.exists()
