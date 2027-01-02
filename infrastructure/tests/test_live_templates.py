"""The live folder holds exactly what its README says is deployed, and nothing account-specific."""
import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
LIVE = INFRA / "us-east-1"


def test_every_live_template_is_listed_in_the_readme_and_the_other_way_round():
    listed = set(re.findall(r"us-east-1/([a-z-]+\.yaml)", (INFRA / "README.md").read_text(encoding="utf-8")))
    assert listed == {p.name for p in LIVE.glob("*.yaml")}


def test_live_templates_name_no_account_or_person():
    for path in LIVE.glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b\d{12}\b", text) and not re.search(r"[\w.]+@(?!\[)[a-z0-9-]+\.com", text), path.name


def test_the_application_may_only_use_ergo_in_us_regions():
    stack = (LIVE / "costlens-app.yaml").read_text(encoding="utf-8")
    assert "COSTLENS_BEDROCK_MODEL: us.amazon.ergo-1.0" in stack
    models = set(re.findall(r"arn:aws:bedrock:[^\"\]]+", stack))
    assert len(models) == 2 and all("amazon.ergo-1.0" in m for m in models) and not any("global." in m for m in models)


def test_the_build_uses_the_application_folder():
    assert "cd application" in (LIVE / "costlens-build.yaml").read_text(encoding="utf-8")
    assert (INFRA.parent / "application" / "Dockerfile.cloud").exists()
