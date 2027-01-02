"""The general Azure bill checks and the rule documents that carry them: what the cost export alone can show, never more."""
import json
from datetime import date, timedelta
from pathlib import Path

from costlens import rules_store
from costlens.query import azure_optimize as ao
from costlens.query import azure_safety

from tests.test_azure_optimize import SUB, FakeBackend, advisor_doc

DOCS = json.loads((Path(__file__).parent / "fixtures" / "rules" / "azure.json").read_text())
RULES = [d for d in DOCS if not d["id"].startswith("_")]
RG = f"/subscriptions/{SUB}/resourcegroups/data"
PG, PG_QUIET, FW, BLOB, BASTION = (f"{RG}/providers/{t}" for t in (
    "microsoft.dbforpostgresql/flexibleservers/orders-dev", "microsoft.dbforpostgresql/flexibleservers/batch-dev",
    "microsoft.network/azurefirewalls/hub-fw", "microsoft.storage/storageaccounts/archive1", "microsoft.network/bastionhosts/jump"))
DAYS = [(date(2026, 11, 21) + timedelta(days=n)).isoformat() for n in range(30)]  # from a Saturday: 10 weekend days, 20 working days


def row(rule, rid, total, working=0, weekends=0, days=0, sub_name="Sponsorship", meters="Compute vCore", service="Azure Database for PostgreSQL",
        last_day=None):
    return {"rule": rule, "subscription_id": SUB, "rid": rid, "sub_name": sub_name, "location": "centralindia", "service": service,
            "total": str(total), "working": str(working), "weekends": str(weekends), "days": str(days), "meters": meters, "last_day": last_day or DAYS[-1]}


def report(rows, inventory=None, days=DAYS):
    return ao.Report(FakeBackend(billed=rows, days=days), advisor_doc(), inventory=inventory).build()


def ours(result):
    return {(r["rule_id"], r["resource_arn"]): r for r in result["recommendations"] if r["source_type"] == "costlens_rule"}


def test_every_azure_rule_has_a_microsoft_source_and_a_place_on_the_rules_page():
    ids = [d["id"] for d in RULES]
    assert len(ids) == len(set(ids)) and len(ids) >= 110
    new = [d for d in RULES if d.get("added") == "2026-12-29"]
    assert len(new) >= 80 and all(d["sources"] and all(u.startswith("https://learn.microsoft.com/") for u in d["sources"]) for d in new)
    assert all(d["source_title"] and d["criteria"] and d["resource"] and d["why"] and d["enabled"] is True for d in new)
    assert all((d["quality"] == "bill_check") == bool(ao.bill_check(d.get("bill_check"))) for d in new)
    assert {"postgresql-flexible-server", "azure-firewall", "bastion-host", "databricks-workspace"} <= {rules_store.service_of("azure", d) for d in new}
    assert not {d["id"] for d in new} & ao.MEASURED and ao.MEASURED <= set(ids)


def test_only_rules_with_a_routine_or_a_bill_check_count_as_checked():
    by = {d["id"]: d for d in RULES}
    assert ao.checked(by["az-disk-unattached"]) and ao.checked(by["az-postgres-nonprod-always-on"]) and not ao.checked(by["az-redis-right-size"])
    on = ao.bill_checks_on()
    assert len(on) == sum(1 for d in RULES if d.get("bill_check")) >= 40 and all(c["type"] in ao.BILL_TYPES for _, c in on.values())
    result = report([])
    assert len(result["checks"]) == len(ao.MEASURED | set(ao.TOKEN_RULES.values()) | set(on)) < len(ao.RULES) == result["catalogue"]["rules"]


def test_bill_check_specs_accept_only_safe_patterns():
    assert ao.bill_check({"type": "present", "meter_like": ["%early delet%'; drop"]}) is None
    assert ao.bill_check({"type": "present"}) is None and ao.bill_check({"type": "nope", "meter_like": "%x%"}) is None
    assert ao.bill_check({"type": "present", "resource_like": ["%/Providers/Microsoft.Cache/%"]}) is None  # patterns are lower case, as the ids compared
    ok = ao.bill_check({"type": "present", "meter_like": "%traffic view%", "savings": "factor"})
    assert ok == {"type": "present", "resources": ["%"], "meters": ["%traffic view%"], "factor_pct": None, "gone": False, "savings": "none"}


def test_a_non_production_server_running_through_weekends_saves_only_its_weekend_cost():
    rule = "az-postgres-nonprod-always-on"
    rows = [row(rule, PG, 300_000_000_000, working=200_000_000_000, weekends=100_000_000_000, days=30, sub_name="Data Dev"),
            # weekends cost a tenth of a working day: it is already stopped then
            row(rule, PG_QUIET, 300_000_000_000, working=290_000_000_000, weekends=10_000_000_000, days=30, sub_name="Data Dev"),
            # the same server in a subscription not named as non-production
            row(rule, PG + "-prod", 300_000_000_000, working=200_000_000_000, weekends=100_000_000_000, days=30, sub_name="Production")]
    found = ours(report(rows))
    assert set(found) == {(rule, PG)}
    rec = found[(rule, PG)]
    assert rec["monthly_savings_usd"] == 100.0 and rec["current_monthly_cost_usd"] == 300.0 and rec["counted"]
    assert "30 of 30 days" in rec["logic"] and "named as non-production (Data Dev)" in rec["logic"] and "Meters billed: Compute vCore." in rec["logic"]
    assert "Nights are not visible" in rec["savings_note"] and rec["evidence_source"] == ["Azure cost export"]
    assert rec["id"].startswith("azrule-") and rec["resource_id"] == "orders-dev" and rec["resource_type"] == "PostgreSQL flexible server"
    assert rec["learn_more"].startswith("https://learn.microsoft.com/")
    from costlens.query import environment_facts
    try:  # what Memory states about the subscription wins over its name
        environment_facts.put("azure", {"environment": {SUB: "production"}})
        assert ours(report(rows)) == {}
        environment_facts.put("azure", {"environment": {SUB: "staging"}})
        told = ours(report(rows))
        assert set(told) == {(rule, PG), (rule, PG + "-prod")} and "marked as non-production in Memory (Production)" in told[(rule, PG + "-prod")]["logic"]
    finally:
        environment_facts.put("azure", {})


def test_a_short_window_or_a_production_tag_makes_no_finding():
    rule = "az-postgres-nonprod-always-on"
    rows = [row(rule, PG, 300_000_000_000, working=200_000_000_000, weekends=100_000_000_000, days=30, sub_name="Data Dev")]
    assert not ours(report(rows, days=DAYS[2:7]))  # five working days and no weekend: nothing to compare
    tagged = {"read_at": "2026-12-21T01:00:00+00:00", "resources": [{"id": PG, "name": "orders-dev", "type": "microsoft.dbforpostgresql/flexibleservers",
                                                                    "subscription": SUB, "facts": {"env": "prod"}}]}
    assert not ours(report(rows, inventory=tagged))  # the resource's own tag says production, whatever the subscription is called
    tagged["resources"][0]["facts"]["env"] = "nonprod"
    prod_name = [dict(rows[0], sub_name="Production")]
    assert "Tagged as non-production." in ours(report(prod_name, inventory=tagged))[(rule, PG)]["logic"]


def test_charges_that_name_themselves_and_tiers_in_non_production():
    rows = [row("az-blob-early-delete", BLOB, 40_000_000_000, meters="Cool LRS Early Delete", service="Storage"),
            row("az-bastion-nonprod", BASTION, 9_000_000_000_000, sub_name="Sandbox", meters="Standard Gateway", service="Azure Bastion"),
            row("az-bastion-nonprod", BASTION + "-prod", 9_000_000_000_000, sub_name="Platform", meters="Standard Gateway", service="Azure Bastion"),
            row("az-firewall-premium-nonprod", FW, 60_000_000_000_000, sub_name="uat-network", meters="Premium Deployment", service="Azure Firewall"),
            row("az-blob-early-delete", BLOB + "2", 1_000, meters="Archive Early Delete", service="Storage")]  # below one paisa
    found = ours(report(rows))
    assert set(found) == {("az-blob-early-delete", BLOB), ("az-bastion-nonprod", BASTION), ("az-firewall-premium-nonprod", FW)}
    assert found[("az-blob-early-delete", BLOB)]["monthly_savings_usd"] == 40.0 and found[("az-blob-early-delete", BLOB)]["confidence"] == "high"
    assert found[("az-bastion-nonprod", BASTION)]["monthly_savings_usd"] == 9000.0
    premium = found[("az-firewall-premium-nonprod", FW)]
    assert premium["monthly_savings_usd"] is None and premium["savings_note"].startswith("Not estimated") and premium["section"] == "network"


def test_the_query_names_each_check_once_and_a_failure_is_said_not_hidden():
    backend = FakeBackend(billed=[], days=DAYS)
    ao.Report(backend, advisor_doc()).build()
    sql = next(s for s in backend.sql if "UNNEST(ARRAY[" in s)
    assert sql.count("'az-postgres-nonprod-always-on'") == 1 and "lower(resource_id) LIKE '%/providers/microsoft.dbforpostgresql/flexibleservers/%'" in sql
    assert "LIKE '%hour%'" in sql and "day_of_week" in sql and f"rn <= {ao.PER_RULE}" in sql

    class Broken(FakeBackend):
        def _execute(self, source, sql, parameters):
            if "UNNEST(ARRAY[" in sql:
                raise RuntimeError("athena")
            return super()._execute(source, sql, parameters)
    result = ao.Report(Broken(), advisor_doc()).build()
    assert result["state"] == "ok" and "The bill checks could not be run this time, so their findings are missing." in result["notes"]


def test_a_bill_finding_is_always_checked_by_a_person_first():
    doc = {"read_at": "2026-12-21T01:00:00+00:00", "activity": [],
           "resources": [{"id": PG, "name": "orders-dev", "type": "microsoft.dbforpostgresql/flexibleservers", "subscription": SUB, "facts": {}}]}
    answer = azure_safety.check({"resource_key": PG, "rule_id": "az-postgres-nonprod-always-on"}, doc, date(2026, 12, 21))
    assert answer["verdict"] == "care" and "weekends" in answer["headline"]
    tier = azure_safety.check({"resource_key": PG, "rule_id": "az-postgres-tier-nonprod"}, doc, date(2026, 12, 21))
    assert tier["verdict"] == "care" and "lower tier" in tier["headline"]


def test_a_deleted_resource_that_is_still_billed_is_found_only_with_a_complete_resource_list():
    hsm, kept = (f"{RG}/providers/microsoft.keyvault/managedhsms/{n}" for n in ("old-hsm", "live-hsm"))
    rows = [row("az-managedhsm-deleted-billed", hsm, 90_000_000_000_000, meters="Standard B1 Instance", service="Key Vault"),
            row("az-managedhsm-deleted-billed", kept, 90_000_000_000_000, meters="Standard B1 Instance", service="Key Vault"),
            row("az-managedhsm-deleted-billed", hsm + "-earlier", 9_000_000_000_000, meters="Standard B1 Instance", service="Key Vault", last_day=DAYS[10])]
    listing = {"read_at": "2026-12-21T01:00:00+00:00", "complete": True, "subscriptions": [{"id": SUB}],
               "resources": [{"id": kept, "name": "live-hsm", "type": "microsoft.keyvault/managedhsms", "subscription": SUB, "facts": {}}]}
    found = ours(report(rows, inventory=listing))
    assert set(found) == {("az-managedhsm-deleted-billed", hsm)}  # the live one is listed; the third stopped being billed days ago
    rec = found[("az-managedhsm-deleted-billed", hsm)]
    assert rec["monthly_savings_usd"] is None and "billed until it is purged" in rec["savings_note"] and f"Billed on {DAYS[-1]}" in rec["logic"]
    assert not ours(report(rows, inventory={**listing, "complete": False})) and not ours(report(rows))  # a partial list, or none, cannot say it is gone
    assert not ours(report(rows, inventory={**listing, "read_at": "2026-12-10T01:00:00+00:00"}))  # a list read before the bill's latest day
    assert not ours(report(rows, inventory={**listing, "subscriptions": [{"id": "another"}]}))  # its subscription was not listed


def test_time_billed_cost_is_told_from_the_unit_or_the_word_hour_in_the_meter():
    backend = FakeBackend(billed=[], days=DAYS)
    ao.Report(backend, advisor_doc()).build()
    sql = next(s for s in backend.sql if "UNNEST(ARRAY[" in s)
    assert all(w in sql for w in ("LIKE '%hour%'", "LIKE '%second%'", "LIKE '%/day%'", "max(d) AS last_day"))
    assert "'storage |%ssh file transfer protocol%'" in sql and "'azure monitor |%alerts system log monitored at 1 minute frequency%'" in sql


def test_every_meter_word_was_found_in_microsofts_price_list():
    # the words were checked against prices.azure.com on 29 December 2026; a rule whose words could not be confirmed carries no check
    by = {d["id"]: d for d in RULES}
    assert not by["az-frontdoor-premium-nonprod"].get("bill_check") and by["az-frontdoor-premium-nonprod"]["quality"] == "advice_only"
    assert by["az-aks-paid-tier-nonprod"]["bill_check"]["meter_like"] == ["%uptime sla%", "%long term support%"]
    assert by["az-vpngw-basic-nonprod"]["bill_check"]["meter_like"] == ["vpn gateway |%vpngw%"]
