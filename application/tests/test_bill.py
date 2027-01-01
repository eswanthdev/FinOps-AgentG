"""From usage to the bill: steps that add up to the amount billed, and AWS's invoices beside it. All amounts are invented."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

from costlens.query import bill, invoices
from costlens.query.athena import AthenaBackend
from costlens.query.azure_backend import AzureBackend
from costlens.query.gcp_backend import GcpBackend

from .test_server import call, server  # noqa: F401 - fixtures

TODAY = date(2026, 12, 30)
ACCOUNT = "111111111111"
AWS = ("line_item_line_item_type", "line_item_product_code", "bill_billing_entity", "bill_invoice_id", "bill_bill_type", "bill_payer_account_id", "line_item_currency_code",
       "reservation_reservation_a_r_n", "line_item_usage_account_id", "line_item_unblended_cost", "line_item_usage_start_date")
AZURE = ("day", "billing_period", "charge_type", "publisher_type", "cost", "currency")
GCP = ("day", "billing_period", "cost_type", "cost", "credits", "credit_commitment", "credit_sustained", "credit_promotion", "credit_other", "currency")


def lake(kind, table, columns, rows, typed=None):
    """A backend whose one table lives in DuckDB; Athena SQL is translated before it runs."""
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    from tests.test_azure_whatif import bind
    typed = typed or {}
    db = duckdb.connect()
    db.execute(f"CREATE TABLE {table} (" + ", ".join(f"{c} {typed.get(c, 'VARCHAR')}" for c in columns) + ")")
    if rows:
        db.executemany(f"INSERT INTO {table} VALUES (" + ", ".join("?" for _ in columns) + ")", [[r.get(c) for c in columns] for r in rows])
    made, asked = object.__new__(kind), []

    def execute(source, sql, params):
        asked.append((sql, params))
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {"query": len(asked)}
    made._table, made._execute, made.asked = (lambda source: table), execute, asked
    return made


def aws(rows, without=()):
    columns = tuple(c for c in (*AWS, "billing_period") if c not in without)
    made = lake(AthenaBackend, "cur", columns, rows, {"line_item_unblended_cost": "DOUBLE", "line_item_usage_start_date": "TIMESTAMP"})
    made.scope = SimpleNamespace(accounts=(ACCOUNT,), tables={"cur": "cur"}, workspace_id="w", reference_date=TODAY.isoformat())
    made._tables = {"cur": ({c: "string" for c in columns if c != "billing_period"}, ["billing_period"])}
    return made


def cur(kind, cost, day="2026-11-10", month=None, invoice="INV1", entity="AWS", product="AmazonEC2", arn="", bill_type="Anniversary", account=ACCOUNT):
    return {"line_item_line_item_type": kind, "line_item_product_code": product, "bill_billing_entity": entity, "bill_invoice_id": invoice, "bill_bill_type": bill_type,
            "bill_payer_account_id": ACCOUNT, "line_item_currency_code": "USD", "reservation_reservation_a_r_n": arn, "line_item_usage_account_id": account,
            "line_item_unblended_cost": cost, "line_item_usage_start_date": day + " 05:00:00", "billing_period": month or day[:7]}


def shown(backend, month="2026-11", today=TODAY):
    facts = json.loads(json.dumps(bill.athena_facts(backend, month)))  # as it crosses the runtime
    return bill.report(facts, month, today), facts


NOVEMBER = [cur("Usage", 100.0), cur("SavingsPlanCoveredUsage", 20.0), cur("SavingsPlanNegation", -20.0), cur("DiscountedUsage", 0.0), cur("SavingsPlanRecurringFee", 7.2),
            cur("RIFee", 3.0, arn="arn:aws:ec2:r"), cur("Fee", 50.0, arn="arn:aws:ec2:r"), cur("Fee", 4.0), cur("Usage", 30.0, entity="AWS Marketplace", product="abc123"),
            cur("Tax", 2.0, entity="AWS Marketplace"), cur("Fee", 29.0, product="AWSSupportBusiness"), cur("Usage", 1.0, product="AWSDeveloperSupport"),
            cur("EdpDiscount", -10.0), cur("PrivateRateDiscount", -2.5), cur("BundledDiscount", -0.5), cur("Credit", -40.0), cur("Credit", -1.0, product="AWSSupportBusiness"),
            cur("Refund", -6.0, entity="AWS Marketplace"), cur("Tax", 18.0),
            cur("SavingsPlanUpfrontFee", 87.6, invoice="INV2", bill_type="Purchase", day="2026-11-12"), cur("Refund", -5.0, invoice="INV3", bill_type="Refund"),
            cur("Usage", 0.004, invoice=None), cur("Usage", 999.0, account="222222222222"), cur("Usage", 55.0, day="2026-10-31", month="2026-10")]


def test_aws_steps_follow_the_rule_order_and_add_up_exactly():
    report, facts = shown(aws(NOVEMBER))
    steps = {s["key"]: s["cents"] for s in report["steps"]}
    assert steps == {"usage": 10000, "commitments": 14780, "marketplace": 3000, "support": 3000, "fees": 400, "discounts": -1300, "credits": -4100, "refunds": -1100, "tax": 2000}
    assert [s["key"] for s in report["steps"]] == [k for k, _ in bill.STEPS["aws"]]  # every step, in the order of the strip
    assert sum(int(s["nanos"]) for s in report["steps"]) == int(report["billed"]["nanos"]) == 266_804_000_000 and report["billed"]["cents"] == 26680
    assert report["status"] == "ok" and report["currency"] == "USD" and facts["lines"] == 22  # another account's line and another month's line are not counted
    assert report["month"] == {"key": "2026-11", "label": "November 2026", "so_far": False}
    assert [m["name"] for m in report["months"]] == ["This month", "Last month"] and [m["key"] for m in report["months"]] == ["2026-12", "2026-11"]
    backend = aws(NOVEMBER)
    bill.athena_facts(backend, "2026-11")
    assert len(backend.asked) == 1 and "billing_period = '2026-11'" in backend.asked[0][0] and backend.asked[0][1] == [f"'{ACCOUNT}'"]  # one query, in the fixed scope


def test_each_line_is_in_one_step_by_the_first_rule_it_meets():
    one = lambda **line: [s["key"] for s in shown(aws([cur(**line)]))[0]["steps"]]  # noqa: E731
    assert one(kind="Tax", cost=1, entity="AWS Marketplace") == ["tax"]  # tax before the seller
    assert one(kind="Credit", cost=-1, product="AWSSupportBusiness") == ["credits"] and one(kind="Refund", cost=-1, entity="AWS Marketplace") == ["refunds"]
    assert one(kind="SppDiscount", cost=-1, entity="AWS Marketplace") == ["discounts"] and one(kind="DiscountedUsage", cost=1) == ["usage"]  # covered usage is no discount
    assert one(kind="Fee", cost=1, entity="AWS Marketplace", product="AWSSupportBusiness", arn="arn") == ["marketplace"]
    assert one(kind="Fee", cost=1, product="AWSSupportEnterprise", arn="arn") == ["support"] and one(kind="Usage", cost=1, product="AWSEnterpriseOnRamp") == ["support"]
    assert one(kind="Fee", cost=1, arn="arn") == ["commitments"] and one(kind="Fee", cost=1) == ["fees"] and one(kind="RIFee", cost=1) == ["commitments"]
    assert "WHEN line_item_line_item_type = 'Tax' THEN 'tax' WHEN line_item_line_item_type = 'Credit'" in bill.aws_step(set(AWS))


def test_a_step_opens_in_ask_only_when_its_charge_types_show_it_exactly():
    report, _ = shown(aws(NOVEMBER))
    opens = {s["key"]: s["open"] for s in report["steps"]}
    assert opens["credits"] == {"line_item_type": ["Credit"], "start": "2026-11-01", "end": "2026-12-01"} and opens["discounts"]["line_item_type"] == ["BundledDiscount", "EdpDiscount", "PrivateRateDiscount"]
    assert opens["usage"] is None and opens["marketplace"] is None and opens["support"] is None  # told by more than the charge type
    assert opens["tax"]["line_item_type"] == ["Tax"] and opens["refunds"]["line_item_type"] == ["Refund"]  # Marketplace's tax and refunds are counted in these steps too
    assert opens["fees"] is None and opens["commitments"] is None  # a Fee line is a fee, a reservation's upfront fee or a support plan
    report, _ = shown(aws([cur("Tax", 5.0), cur("Fee", 4.0), cur("Fee", 9.0, arn="arn"), cur("Refund", -1.0), cur("Credit", -2.0, day="2026-12-01", month="2026-11")]))
    opens = {s["key"]: s["open"] for s in report["steps"]}
    assert opens["tax"]["line_item_type"] == ["Tax"] and opens["refunds"]["line_item_type"] == ["Refund"]
    assert opens["fees"] is None and opens["commitments"] is None  # the Fee type is in both steps
    assert opens["credits"] is None  # a credit dated outside the month would be missing from a view by usage date


def test_steps_with_nothing_are_hidden_and_a_tiny_total_shows_as_zero():
    report, _ = shown(aws([cur("Usage", 59.639802764), cur("Credit", -59.639802973), cur("Tax", 0.0)]))
    assert [(s["key"], s["cents"]) for s in report["steps"]] == [("usage", 5964), ("credits", -5964)] and report["billed"] == {"nanos": "-209", "cents": 0}
    assert shown(aws([cur("Usage", 5.0, month="2026-10", day="2026-10-02")]))[0]["status"] == "no_data"


def test_a_missing_column_is_said_and_never_guessed():
    report, facts = shown(aws(NOVEMBER, without=("bill_billing_entity", "bill_invoice_id")))
    assert facts["missing"] == ["seller", "invoice"] and "marketplace" not in {s["key"] for s in report["steps"]} and "bill_invoices" not in report
    how = " ".join(report["how"])
    assert "no seller column, so Marketplace charges cannot be told apart" in how and "no invoice number column" in how
    assert invoices.check(report, lambda: 1 / 0) == {"check": "off", "reason": "This export has no invoice number column, so the bill cannot be compared with AWS's invoices."}
    report, facts = shown(aws([cur("Fee", 50.0, arn="arn"), cur("Fee", 29.0, product="AWSSupportBusiness")], without=("reservation_reservation_a_r_n", "line_item_product_code")))
    assert facts["missing"] == ["product", "reservation"] and [(s["key"], s["cents"]) for s in report["steps"]] == [("fees", 7900)]
    made = aws(NOVEMBER)
    made._tables = {"cur": ({"line_item_line_item_type": "string"}, [])}
    assert shown(made)[0]["status"] == "unavailable" and "no billing period column" in shown(made)[0]["reason"] and made.asked == []
    two = shown(aws([cur("Usage", 1.0), {**cur("Usage", 1.0), "line_item_currency_code": "CNY"}]))[0]
    assert two["status"] == "unavailable" and "more than one currency (CNY, USD)" in two["reason"]


def test_the_bill_names_each_invoice_and_what_is_not_invoiced():
    report, _ = shown(aws(NOVEMBER))
    found = {i["id"]: (i["kind"], i["total"]["cents"], i["charges"]["cents"]) for i in report["bill_invoices"]}
    assert found == {"INV1": ("Monthly bill", 18420, 21820), "INV2": ("One-off purchase", 8760, 8760), "INV3": ("Refund", -500, -500)}
    assert report["not_invoiced"]["nanos"] == "4000000" and report["payers"] == [ACCOUNT]


class Invoicing:
    def __init__(self, pages, fail=None):
        self.pages, self.fail, self.asked = pages, fail, []

    def list_invoice_summaries(self, **kw):
        self.asked.append(kw)
        if self.fail:
            raise self.fail
        return self.pages[len(self.asked) - 1]


def summary(invoice, total, subtotal, kind="INVOICE", currency="USD", **more):
    return {"AccountId": ACCOUNT, "InvoiceId": invoice, "InvoiceType": kind, "IssuedDate": "2026-12-03T00:00:00Z",
            "BaseCurrencyAmount": {"TotalAmount": total, "CurrencyCode": currency, "AmountBreakdown": {"SubTotalAmount": subtotal}}, **more}


def test_invoices_match_are_close_or_differ(monkeypatch):
    monkeypatch.setattr(invoices, "_KEPT", {})
    report, _ = shown(aws(NOVEMBER))
    client = Invoicing([{"InvoiceSummaries": [summary("INV1", "184.20", "218.17"), summary("INV1", "184.20", "218.17", CommercialInvoiceId="TAX-COPY-1")], "NextToken": "more"},
                        {"InvoiceSummaries": [summary("INV2", "87.65", "87.60"), summary("INV9", "12.00", "12.00", kind="CREDIT_MEMO")]}])
    found = invoices.check(report, lambda: client)
    assert found["check"] == "on" and [i["id"] for i in found["invoices"]] == ["INV1", "INV2", "INV9", "INV3"]  # the tax authority copy is skipped
    by = {i["id"]: i for i in found["invoices"]}
    assert by["INV1"]["status"] == "match" and by["INV1"]["total"] == {"status": "match", "invoice_cents": 18420, "bill_cents": 18420, "gap_cents": 0}
    assert by["INV1"]["subtotal"] == {"status": "close", "invoice_cents": 21817, "bill_cents": 21820, "gap_cents": -3} and by["INV1"]["kind"] == "Monthly bill" and by["INV1"]["issued"] == "2026-12-03"
    assert by["INV2"]["status"] == "close" and by["INV2"]["total"]["gap_cents"] == 5 and by["INV2"]["subtotal"]["status"] == "match"
    assert by["INV9"]["status"] == "not_in_bill" and by["INV9"]["kind"] == "Credit memo" and by["INV9"]["total"]["invoice_cents"] == 1200
    assert by["INV3"]["status"] == "not_listed" and by["INV3"]["total"]["bill_cents"] == -500
    assert client.asked[0] == {"Selector": {"ResourceType": "ACCOUNT_ID", "Value": ACCOUNT}, "Filter": {"BillingPeriod": {"Year": 2026, "Month": 11}}} and client.asked[1]["NextToken"] == "more"
    invoices.check(report, lambda: client)
    assert len(client.asked) == 2  # kept for an hour: AWS is not asked again
    assert invoices.compare("100.00", 100_110_000_000)["status"] == "differs" and invoices.compare("100.00", 100_100_000_000)["status"] == "close"
    assert invoices.compare("1000000.00", 1_000_150_000_000_000)["status"] == "close" and invoices.compare("1000000.00", 1_000_250_000_000_000)["status"] == "differs"  # 0.02%
    assert invoices.compare("0.00", -209)["status"] == "match" and invoices.compare("", 5)["status"] == "not_stated" and invoices.compare("59.62", 59_639_802_764)["status"] == "close"
    other = invoices.check({**report, "month": {"key": "2026-10"}}, lambda: Invoicing([{"InvoiceSummaries": [summary("INV1", "1.00", "1.00", currency="EUR")]}]))
    assert other["invoices"][0]["status"] == "other_currency"


def test_without_the_permission_the_check_is_off_and_says_so(monkeypatch):
    monkeypatch.setattr(invoices, "_KEPT", {})
    report, _ = shown(aws(NOVEMBER))
    denied = type("ClientError", (Exception,), {"response": {"Error": {"Code": "AccessDeniedException"}}})()
    off = invoices.check(report, lambda: Invoicing([], fail=denied))
    assert off["check"] == "off" and "no permission to read this account's invoices (invoicing:ListInvoiceSummaries)" in off["reason"]
    assert "AWS did not give this month's invoices (TimeoutError)" in invoices.check(report, lambda: Invoicing([], fail=TimeoutError()))["reason"]
    assert "cannot reach AWS's invoice service (ZeroDivisionError)" in invoices.check(report, lambda: 1 / 0)["reason"]
    assert "more than one payer" in invoices.check({**report, "payers": ["1", "2"]}, lambda: 1 / 0)["reason"]


def azure(rows):
    made = lake(AzureBackend, "azure_cost", AZURE, rows)
    made.scope, made.currency = SimpleNamespace(accounts=("sub",), tables={"azure": "azure_cost"}), "INR"
    return made


def az(kind, publisher, cost, day="2026-12-05", currency="INR", month=None):
    return {"day": day, "billing_period": month or day[:7], "charge_type": kind, "publisher_type": publisher, "cost": str(cost), "currency": currency}


def test_azure_steps_use_the_charge_type_and_the_publisher():
    rows = [az("Usage", "Azure", "1000.50"), az("Usage", "Marketplace", "200"), az("Purchase", "Azure", "5000"), az("Purchase", "Marketplace", "300"), az("UnusedReservation", "Azure", "40"),
            az("UnusedSavingsPlan", "Azure", "10"), az("RoundingAdjustment", "Azure", "0.01"), az("Adjustment", "Azure", "-3"), az("Refund", "Marketplace", "-25"), az("Tax", "Azure", "180"),
            az("Credit", "Azure", "-7"), az("Usage", "Azure", "99", currency="USD"), az("Usage", "Azure", "77", day="2026-11-30")]
    report, facts = shown(azure(rows), "2026-12")
    assert {s["key"]: s["cents"] for s in report["steps"]} == {"usage": 100050, "marketplace": 50000, "purchases": 500000, "unused": 5000, "adjustments": -299, "other": -700, "refunds": -2500, "tax": 18000}
    assert [s["label"] for s in report["steps"]][:3] == ["Usage", "Marketplace", "Reservation and savings plan purchases"] and report["billed"]["cents"] == 669551 and report["currency"] == "INR"
    assert sum(int(s["nanos"]) for s in report["steps"]) == int(report["billed"]["nanos"]) and report["month"]["so_far"] and "bill_invoices" not in report
    opens = {s["key"]: s["open"] for s in report["steps"]}
    assert opens["tax"]["line_item_type"] == ["Tax"] and opens["unused"]["line_item_type"] == ["UnusedReservation", "UnusedSavingsPlan"] and opens["usage"] is None
    assert opens["purchases"] is None and opens["refunds"]["line_item_type"] == ["Refund"]  # Marketplace has purchases too, so the Purchase type is not exact
    assert facts["missing"] == [] and "first rule it meets: tax, refund, adjustment" in report["how"][0]


def test_an_azure_export_without_charge_types_is_one_step_and_says_so():
    report, facts = shown(azure([az("", "", "6680.10"), az("", "", "0.05")]), "2026-12")
    assert facts["missing"] == ["charge_type", "publisher_type"] and [(s["label"], s["cents"], s["open"]) for s in report["steps"]] == [("All charges", 668015, None)]
    how = " ".join(report["how"])
    assert "no charge type on its lines" in how and "Every line is shown as one step" in how and "no publisher type" in how
    not_connected = azure([])
    not_connected.scope = SimpleNamespace(accounts=(), tables={})
    assert shown(not_connected, "2026-12")[0]["status"] == "not_connected"


def gcp(rows):
    made = lake(GcpBackend, "gcp_cost", GCP, rows)
    made.scope, made.currency = SimpleNamespace(accounts=("p",), tables={"gcp": "gcp_cost"}), "INR"
    return made


def g(kind, cost, credits="0", commitment="0", sustained="0", promotion="0", other="0", day="2026-12-24", month=None):
    return {"day": day, "billing_period": month or day[:7], "cost_type": kind, "cost": str(cost), "credits": str(credits), "credit_commitment": str(commitment), "credit_sustained": str(sustained),
            "credit_promotion": str(promotion), "credit_other": str(other), "currency": "INR"}


def test_google_cloud_steps_are_cost_types_and_each_kind_of_credit():
    rows = [g("regular", "2769.25", "-1450.11", promotion="-1400.11", sustained="-50"), g("regular", "100", "-30", commitment="-20", other="-4"), g("tax", "250"), g("adjustment", "-12.5"),
            g("rounding_error", "0.004"), g("regular", "5", day="2026-12-31", month="2027-01"), g("", "1"), g("surcharge", "2")]
    report, _ = shown(gcp(rows), "2026-12")
    assert {s["key"]: s["cents"] for s in report["steps"]} == {"usage": 287025, "credit_commitment": -2000, "credit_sustained": -5000, "credit_promotion": -140011, "credit_other": -1000,
                                                              "adjustments": -1250, "rounding": 0, "other": 200, "tax": 25000}
    assert [s["key"] for s in report["steps"]] == [k for k, _ in bill.STEPS["gcp"]] and all(s["open"] is None for s in report["steps"])
    assert sum(int(s["nanos"]) for s in report["steps"]) == int(report["billed"]["nanos"]) == 1_629_644_000_000 and report["currency"] == "INR"
    assert "Each kind of credit is its own step" in report["how"][0]


def test_the_month_is_this_one_or_one_of_the_last_24():
    assert bill.check_month("", TODAY) == bill.check_month(None, TODAY) == "2026-12" and bill.check_month("2026-11", TODAY) == "2026-11" and bill.check_month("2024-12", TODAY) == "2024-12"
    for bad in ("2027-01", "2024-11", "2026-13", "2026-1", "last", 202611, "2026-11-01", "2026-11' OR '1'='1"):
        with pytest.raises(ValueError):
            bill.check_month(bad, TODAY)
    assert bill.previous("2026-01") == "2025-12" and bill.previous("2026-12") == "2026-11" and bill._next("2026-12") == "2027-01"
    with pytest.raises(ValueError):
        bill.athena_facts(aws([]), "2026-11' --")


def test_the_tool_and_the_runtime_operation_read_the_bill():
    from costlens.agent import cloud_runtime, cloud_tools, telemetry
    assert all("dashboard_bill" in names for names in (cloud_tools.NAMES, cloud_tools.AZURE_TOOLS, cloud_tools.GCP_TOOLS, telemetry._TOOLS))
    spec = next(t for t in cloud_tools.SPECS if t["name"] == "dashboard_bill")
    assert spec["input_schema"]["required"] == ["month"] and spec["input_schema"]["additionalProperties"] is False
    from costlens.cloud_app import LocalTools
    made = cloud_runtime.invoke({"operation": "bill", "month": "2026-11"}, tools=LocalTools(aws(NOVEMBER)))
    assert made["status"] == "ok" and made["result"]["status"] == "ok" and {s["key"] for s in made["result"]["facts"]["steps"]} == {k for k, _ in bill.STEPS["aws"]}
    with pytest.raises(ValueError):
        cloud_runtime.invoke({"operation": "bill", "month": "2026-11", "sql": "x"}, tools=LocalTools(aws(NOVEMBER)))


def test_the_route_gives_the_strip_and_a_limited_person_gets_none(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    from costlens.workflow.access import AccessContext
    assert call(server, "GET", "/api/bill")[1] == {"status": "not_connected"}  # no cloud data lake here
    assert call(server, "GET", "/api/bill?month=2031-01")[0] == 400 and call(server, "GET", "/api/bill?month=x")[0] == 400
    report, _ = shown(aws(NOVEMBER))
    monkeypatch.setattr(app, "_HOME", {})
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "bill_facts", lambda month: shown(aws(NOVEMBER))[1])
    monkeypatch.setattr(invoices, "client", lambda: Invoicing([{"InvoiceSummaries": [summary("INV1", "184.20", "200.00")]}]))
    monkeypatch.setattr(invoices, "_KEPT", {})
    status, found, _ = call(server, "GET", "/api/bill?month=2026-11")
    assert status == 200 and found["status"] == "ok" and found["steps"] == report["steps"] and found["invoices"]["check"] == "on" and found["invoices"]["invoices"][0]["status"] == "match"
    assert "/api/bill" in app.GCP_PATHS
    monkeypatch.setattr(app, "workflow_enabled", lambda: True)
    monkeypatch.setattr(app.workflow_access, "resolve", lambda headers: AccessContext("bob", role="viewer", accounts=(ACCOUNT,)))
    assert call(server, "GET", "/api/bill?month=2026-11")[0] == 403


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures


@needs_browser
def test_the_strip_sits_under_the_months_number_at_390_and_1440(page):  # noqa: F811
    import os
    days, cents = [f"2026-12-{d:02d}" for d in range(1, 17)], [100] * 15 + [40]
    month = lambda key, label, so_far: {"key": key, "label": label, "so_far": so_far}  # noqa: E731
    months = [{"key": "2026-12", "label": "December 2026", "name": "This month"}, {"key": "2026-11", "label": "November 2026", "name": "Last month"}]
    amount = lambda c: {"cents": c, "nanos": str(c * 10**7)}  # noqa: E731
    how = ["Each line of the Cost and Usage Report for this billing period is counted in exactly one step.", "The steps are added before rounding."]
    december = {"status": "ok", "cloud": "aws", "currency": "USD", "month": month("2026-12", "December 2026", True), "months": months, "how": how, "payers": ["1"],
                "steps": [{"key": "usage", "label": "Usage", **amount(7838), "open": None}, {"key": "commitments", "label": "Savings Plans and reservations", **amount(28), "open": {"line_item_type": ["SavingsPlanRecurringFee"], "start": "2026-12-01", "end": "2027-01-01"}},
                          {"key": "credits", "label": "Credits", **amount(-7867), "open": None}],
                "billed": {"cents": 0, "nanos": "-3755"}, "bill_invoices": [], "not_invoiced": {"cents": 0, "nanos": "-3755"}, "invoices": {"check": "on", "invoices": []}}
    november = {"status": "ok", "cloud": "aws", "currency": "USD", "month": month("2026-11", "November 2026", False), "months": months, "how": how, "payers": ["1"],
                "steps": [{"key": "usage", "label": "Usage", **amount(5964), "open": None, "parts": [
                              {"kind": "Usage", "label": "Usage at on-demand prices", **amount(5964)}, {"kind": "SavingsPlanCoveredUsage", "label": "Usage covered by a Savings Plan, at its on-demand price", **amount(2000)},
                              {"kind": "SavingsPlanNegation", "label": "Savings Plan offset", **amount(-2000)}]},
                          {"key": "discounts", "label": "Discounts", **amount(-1300), "open": None, "parts": [
                              {"kind": "EdpDiscount", "label": "Enterprise discount (EDP)", **amount(-1000)}, {"kind": "PrivateRateDiscount", "label": "Private rate discount", **amount(-250)},
                              {"kind": "BundledDiscount", "label": "Bundled discount", **amount(-50)}]},
                          {"key": "credits", "label": "Credits", **amount(-5964), "open": {"line_item_type": ["Credit"], "start": "2026-11-01", "end": "2026-12-01"}, "parts": [{"kind": "Credit", "label": "Credits", **amount(-5964)}]}],
                "billed": {"cents": 0, "nanos": "-209"}, "bill_invoices": [], "not_invoiced": None,
                "invoices": {"check": "on", "invoices": [
                    {"id": "2926592217", "kind": "Monthly bill", "issued": "2026-12-03", "currency": "USD", "status": "match", "total": {"status": "match", "invoice_cents": 0, "bill_cents": 0, "gap_cents": 0},
                     "subtotal": {"status": "close", "invoice_cents": 5962, "bill_cents": 5964, "gap_cents": -2}},
                    {"id": "777", "kind": "One-off purchase", "issued": "2026-11-12", "currency": "USD", "status": "differs", "total": {"status": "differs", "invoice_cents": 8760, "bill_cents": 8000, "gap_cents": 760},
                     "subtotal": {"status": "match", "invoice_cents": 8760, "bill_cents": 8760, "gap_cents": 0}}]}}
    state, asked, queries = {"off": False}, [], []

    def bill_route(route):
        asked.append(route.request.url.split("/api/bill")[1])
        found = november if "2026-11" in route.request.url else december
        if state["off"]:
            found = {**found, "invoices": {"check": "off", "reason": "CostLens has no permission to read this account's invoices (invoicing:ListInvoiceSummaries), so the bill is not compared with them."}}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(found))

    def query_route(route):
        q = json.loads(route.request.post_data)["query"]
        queries.append(q)
        one = {"key": "AmazonEC2", "name": "AmazonEC2", "total": "15.40", "total_display": "$15.40", "values_cents": cents}
        result = {"status": "ok", "query": q, "buckets": days, "series": [one], "bucket_totals_cents": cents, "bucket_totals_nanos": [str(c * 10**7) for c in cents], "total_display": "$15.40", "days_with_data": 16}
        if q["kind"] == "variance":
            result = {"status": "ok", "query": q, "delta_pct": "54.0", "current": {"total": "15.40", "total_display": "$15.40", "days": 16}, "baseline": {"total": "10.00", "total_display": "$10.00", "days": 16},
                      "rows": [{"key": "AmazonEC2", "name": "AmazonEC2", "delta_cents": 540, "delta_display": "$5.40"}]}
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"result": result}))
    page.route("**/api/query", query_route)
    page.route("**/api/bill**", bill_route)
    draw = """() => { const s = window.CostLensUI.state.status; s.reference_date = "2026-12-17"; s.data_through = "2026-12-16";
        document.getElementById("glance").hidden = false; return window.CostLensDashboard.glance(document.getElementById("glance"), window.CostLens.ask); }"""
    page.evaluate(draw)
    strip = page.locator("#glance .bill-strip")
    strip.get_by_text("From usage to the bill").wait_for()
    assert page.evaluate("document.querySelector('#glance .glance-top').nextElementSibling.classList.contains('bill-strip')")  # under the month's number, above the days
    text = strip.inner_text()
    assert "December 2026 so far: billed $0.00" in text and "$78.38" in text and "+$0.28" in text and "-$78.67" in text and "= $0.00" in text and "Billed so far" in text
    assert "AWS has issued no invoice for this month yet." in text and "Not invoiced yet" not in text and strip.locator("button.bill-step").count() == 1
    assert strip.get_by_role("button", name="This month").get_attribute("aria-pressed") == "true"
    strip.get_by_role("button", name="Last month").click()
    strip.get_by_text("Invoice 2926592217").wait_for()
    text = strip.inner_text()
    assert "November 2026: billed $0.00" in text and "$59.64" in text and "-$59.64" in text and "Invoice 2926592217, monthly bill, issued 3 December 2026" in text and "matches the bill" in text
    assert "Sub-total $59.62, charges in the bill $59.64: close to the bill (AWS rounds each invoice line)." in text and "differs from the bill: bill $80.00" in text
    assert strip.locator(".bill-invoice.flag").count() == 1 and asked == ["", "?month=2026-11"]
    kinds = strip.locator(".bill-kinds")  # every charge type, each discount by name; a step that is one type of its own name is not repeated
    assert [g.get_attribute("data-step") for g in kinds.locator(".bill-kind-group").all()] == ["usage", "discounts"]
    assert "Every charge type" in kinds.inner_text() and kinds.locator("[data-kind='EdpDiscount']").inner_text().split("\n") == ["Enterprise discount (EDP)", "-$10.00"]
    assert kinds.locator("[data-kind='PrivateRateDiscount'] .bill-amount").inner_text() == "-$2.50" and kinds.locator(".bill-kind").count() == 6
    for width, scheme in ((1440, "light"), (390, "dark"), (390, "light"), (1440, "dark")):
        page.set_viewport_size({"width": width, "height": 1200}); page.emulate_media(color_scheme=scheme)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        if os.environ.get("SHOTS"):
            page.locator("#glance").screenshot(path=f"{os.environ['SHOTS']}/bill-{width}-{scheme}.png")
    page.emulate_media(color_scheme="light")
    plans = []
    page.route("**/api/dashboard/plan", lambda route: (plans.append(json.loads(route.request.post_data)), route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "unavailable", "message": "Not in this test."})))[1])
    strip.get_by_role("button", name="Credits").click()  # an exact step opens in Ask
    page.wait_for_selector("[data-plan='unavailable']")
    opened = plans[0]["query"]
    assert opened["filters"] == {"line_item_type": ["Credit"]} and opened["start"] == "2026-11-01" and opened["end"] == "2026-12-01" and opened["credits"] == "include" and opened["metric"] == "unblended"
    page.evaluate("window.CostLensUI.showView('chat')")
    page.evaluate("document.getElementById('emptyState').hidden = false")
    strip.get_by_role("button", name="From usage to the bill").click()
    strip.locator(".bill-steps").wait_for(state="detached")
    assert "Show" in strip.inner_text() and "November 2026: billed $0.00" in strip.inner_text() and strip.locator(".bill-invoices").count() == 0  # one line when closed
    assert asked == ["", "?month=2026-11"]  # closing reads nothing again
    page.route("**/api/bill**", lambda route: route.fulfill(status=403, content_type="application/json", body=json.dumps({"error": "Use the scoped workspace views for this account-limited role."})))
    page.evaluate(draw)
    page.locator("#glance .glance-total").wait_for()
    page.wait_for_function("() => { const s = document.querySelector('#glance .bill-strip'); return s && s.hidden; }")  # a limited person gets no strip
    assert "undefined" not in page.locator("#glance").inner_text() and "NaN" not in page.locator("#glance").inner_text()
    assert [e for e in page.errors if "403" not in e] == []


@needs_browser
def test_engineers_get_one_line_and_the_strip_shows_without_the_invoice_check(page):  # noqa: F811
    found = {"status": "ok", "cloud": "aws", "currency": "USD", "month": {"key": "2026-12", "label": "December 2026", "so_far": True}, "how": ["Each line is counted once."], "payers": ["1"],
             "months": [{"key": "2026-12", "label": "December 2026", "name": "This month"}, {"key": "2026-11", "label": "November 2026", "name": "Last month"}],
             "steps": [{"key": "usage", "label": "Usage", "cents": 120000, "nanos": "1200000000000", "open": None}, {"key": "tax", "label": "Tax", "cents": 21600, "nanos": "216000000000", "open": None}],
             "billed": {"cents": 141600, "nanos": "1416000000000"}, "bill_invoices": [], "not_invoiced": {"cents": 141600, "nanos": "1416000000000"},
             "invoices": {"check": "off", "reason": "CostLens has no permission to read this account's invoices (invoicing:ListInvoiceSummaries), so the bill is not compared with them."}}
    empty = {"status": "no_data", "cloud": "aws", "reason": "No bill lines for November 2026 have arrived yet.", "month": {"key": "2026-11", "label": "November 2026", "so_far": False}, "months": found["months"]}
    page.route("**/api/bill**", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(empty if "2026-11" in route.request.url else found)))
    page.route("**/api/query", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"result": {"status": "ok", "query": json.loads(route.request.post_data)["query"], "buckets": ["2026-12-01"],
               "series": [{"key": "AmazonEC2", "name": "AmazonEC2", "total": "1.00", "total_display": "$1.00", "values_cents": [100]}], "bucket_totals_cents": [100], "bucket_totals_nanos": ["1000000000"], "total_display": "$1.00", "days_with_data": 1,
               "delta_pct": None, "current": {"total": "1.00", "total_display": "$1.00", "days": 1}, "baseline": {"total": "0.00", "total_display": "$0.00", "days": 1}, "rows": []}})))
    page.evaluate("""() => { const s = window.CostLensUI.state; s.role = "Engineering"; s.status.reference_date = "2026-12-17"; s.status.data_through = "2026-12-16";
        document.getElementById("glance").hidden = false; return window.CostLensDashboard.glance(document.getElementById("glance"), window.CostLens.ask); }""")
    strip = page.locator("#glance .bill-strip")
    strip.get_by_text("December 2026 so far: billed $1,416.00").wait_for()
    assert strip.locator(".bill-steps").count() == 0 and strip.get_by_role("button", name="From usage to the bill").get_attribute("aria-expanded") == "false"  # one line for engineers
    strip.get_by_role("button", name="From usage to the bill").click()
    strip.get_by_text("Invoice check is off.").wait_for()
    text = strip.inner_text()
    assert "no permission to read this account's invoices" in text and "$1,200.00" in text and "+$216.00" in text and "= $1,416.00" in text  # the strip shows without the check
    assert "Not invoiced yet" in text and "lines in the bill that carry no invoice number" in text
    strip.get_by_role("button", name="Last month").click()
    strip.get_by_text("No bill lines for November 2026 have arrived yet.").wait_for()
    assert strip.locator(".bill-steps").count() == 0 and strip.get_by_role("button", name="This month").count() == 1  # the switch stays, to go back
    page.set_viewport_size({"width": 390, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1") and not page.errors


def test_the_web_function_may_list_invoices_and_nothing_else_of_invoicing():
    import pathlib
    import re
    text = (pathlib.Path(__file__).resolve().parents[2] / "infrastructure/us-east-1/costlens-app.yaml").read_text()
    assert re.findall(r"invoicing:\w+", text) == ["invoicing:ListInvoiceSummaries"]  # read-only: one operation, in one place
    web = text[text.index("  WebRole:"):text.index("  JobsRole:")]
    assert '{Effect: Allow, Action: "invoicing:ListInvoiceSummaries", Resource: "*"}' in web


def test_every_charge_type_is_named_and_the_types_of_a_step_add_up_to_it():
    report, _ = shown(aws(NOVEMBER + [cur("SppDiscount", -1.0), cur("SomethingNew", 0.25), cur("DiscountedUsage", 0.0)]))
    steps = {s["key"]: s for s in report["steps"]}
    assert all(sum(int(p["nanos"]) for p in s["parts"]) == int(s["nanos"]) for s in report["steps"])  # nothing is left out and nothing is counted twice
    assert [(p["label"], p["cents"]) for p in steps["discounts"]["parts"]] == [("Enterprise discount (EDP)", -1000), ("Private rate discount", -250),
                                                                               ("Solution Provider Program discount", -100), ("Bundled discount", -50)]
    assert [(p["kind"], p["label"], p["cents"]) for p in steps["usage"]["parts"]] == [
        ("Usage", "Usage at on-demand prices", 10000), ("SavingsPlanCoveredUsage", "Usage covered by a Savings Plan, at its on-demand price", 2000),
        ("SavingsPlanNegation", "Savings Plan offset", -2000), ("SomethingNew", "SomethingNew", 25)]  # a type with no name keeps AWS's; a type of nothing is left out
    assert [(p["label"], p["cents"]) for p in steps["commitments"]["parts"]] == [("Savings Plan upfront fee", 8760), ("Reservation upfront fee", 5000),
                                                                                 ("Savings Plan monthly fee", 720), ("Reservation monthly fee", 300)]
    assert [(p["label"], p["cents"]) for p in steps["support"]["parts"]] == [("Support plan fee", 2900), ("Usage", 100)]
    assert [p["label"] for p in steps["credits"]["parts"]] == ["Credits"] and [p["label"] for p in steps["fees"]["parts"]] == ["Fees"]
    assert "Every charge type" in " ".join(report["how"])


def test_azure_charge_types_are_named_and_an_export_without_them_shows_none():
    rows = [az("Usage", "Azure", "10"), az("usage", "Azure", "5"), az("UnusedReservation", "Azure", "2"), az("UnusedSavingsPlan", "Azure", "1"),
            az("RoundingAdjustment", "Azure", "0.01"), az("Adjustment", "Azure", "-0.5")]
    steps = {s["key"]: s for s in shown(azure(rows), "2026-12")[0]["steps"]}
    assert [(p["label"], p["cents"]) for p in steps["unused"]["parts"]] == [("Unused reservation", 200), ("Unused savings plan", 100)]
    assert [(p["label"], p["cents"]) for p in steps["adjustments"]["parts"]] == [("Adjustments", -50), ("Rounding adjustment", 1)]
    assert [(p["label"], p["cents"]) for p in steps["usage"]["parts"]] == [("Usage", 1500)]  # the same type in two letter cases is one
    plain = shown(azure([az("", "", "10"), az("", "", "5")]), "2026-12")[0]
    assert [s["parts"] for s in plain["steps"]] == [[]]
