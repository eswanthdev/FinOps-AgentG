"""The AWS rule documents: every service in the catalogue, each rule cited, each billing check one the lake query can run."""
import json
import re
from pathlib import Path

from costlens import rules_store
from costlens.query import optimization_rules as rules_mod
from costlens.query.optimization_rules import Rules
from costlens.query.optimize_lake import SERVICE_SQL

from tests.test_optimization_rules import WINDOW, report

DOCS = json.loads((Path(__file__).parent / "fixtures" / "rules" / "aws.json").read_text())
SERVICE_KEYS = set(re.findall(r"THEN '([a-z0-9_:]+)'", SERVICE_SQL))


def test_every_rule_is_cited_and_unique():
    ids = [d["id"] for d in DOCS]
    assert len(ids) == len(set(ids)) and len(ids) >= 850
    assert all(d["cloud"] == "aws" and d.get("source_url", "https://").startswith("https://") for d in DOCS)
    assert all(d.get("source_url") or d.get("source") or d.get("pdf_section") for d in DOCS)
    assert all(d["definition"].get("id", d["id"]) == d["id"] for d in DOCS)


def test_services_beyond_the_first_catalogue_are_covered():
    services = {d["service"] for d in DOCS}
    for name in ("sagemaker", "bedrock", "cloudfront", "docdb", "neptune", "lightsail", "globalaccelerator", "transfer", "appstream",
                 "dms", "stepfunctions", "codebuild", "comprehend", "gamelift", "mwaa", "privateca", "cloudwan"):
        assert name in services, name


def test_every_billing_check_runs_against_a_service_the_lake_names():
    checked = [d for d in DOCS if (d["definition"] or {}).get("cur_check") and d["definition"]["category"] == "cost"]
    for d in checked:
        assert rules_mod._cur_check(d["definition"]["cur_check"]), d["id"]
    new = [d for d in checked if d["service"] not in ("ec2", "ec2_other", "vpc")]
    missing = sorted({d["service"] for d in new} - SERVICE_KEYS - {d["service"] for d in new if d["service"].startswith("amazon")})
    assert not missing, missing


def test_rules_without_a_check_say_why():
    for d in DOCS:
        df = d["definition"]
        if df.get("measurable") == "none":
            assert not df.get("cur_check") and df["not_evaluated_reason"] and d["quality"] == "advice_only", d["id"]


def test_service_index_key_for_new_rules():
    by = {d["id"]: d for d in DOCS}
    assert rules_store.service_of("aws", by["sagemaker-notebook-always-on"]) == "sagemaker"
    assert rules_store.service_of("aws", by["ecs-eks-extended-support"]) == "ecs"


def test_always_on_check_needs_every_hour_of_the_window():
    rule = "sagemaker-notebook-always-on"
    assert rules_mod.CHECKS[rule]["cur_check"]["type"] == "always_on"
    rep = report(Rules([{"id": rule, "service": "sagemaker"}], {}), {"111111111111": "Production"})
    row = lambda hours, gkey: {"rule": rule, "account_id": "111111111111", "gkey": gkey, "region": "us-east-1", "regions": "1",
                               "billed_usd": "200", "used_total": "0", "on_demand_usd": "200", "hours": str(hours)}
    recs = []
    rep.generic_recs([row(720, "nb-1"), row(300, "nb-2")], 720, WINDOW, lambda r, s, **f: recs.append(f), rep.catalogue.p)
    assert [r["resource_id"] for r in recs] == ["nb-1"]
    assert recs[0]["monthly_savings_usd"] == round(200 * (1 - 50 / 168), 2) and "720 of 720 hours" in recs[0]["logic"]
