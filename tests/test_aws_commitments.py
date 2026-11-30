from botocore.session import Session
from botocore.stub import Stubber
import pytest

from costlens.workflow.aws_commitments import fetch, report


class Collector:
    def __init__(self, client):
        self.aws = client

    def client(self, service, account, region):
        assert account == "123456789012"
        return self.aws


def client(service="ce"):
    return Session().create_client(service, region_name="us-east-1",
                                   aws_access_key_id="test", aws_secret_access_key="test")


def test_coverage_follows_aws_next_token_and_converts_inclusive_end():
    aws = client()
    args = dict(TimePeriod={"Start": "2026-10-01", "End": "2026-11-01"}, Granularity="DAILY")
    with Stubber(aws) as stub:
        stub.add_response("get_savings_plans_coverage", {"SavingsPlansCoverages": [], "NextToken": "page2"}, args)
        stub.add_response("get_savings_plans_coverage", {"SavingsPlansCoverages": []}, dict(args, NextToken="page2"))
        result = report(Collector(aws), "123456789012", "eu-central-1", "savings_plans", "coverage",
                        {"scope": "PAYER", "start": "2026-10-01", "through": "2026-10-31"})
        stub.assert_no_pending_responses()
    assert result["status"] == "ok" and len(result["pages"]) == 2


def test_recommendations_use_selected_aws_parameters():
    aws = client()
    args = dict(AccountScope="LINKED", TermInYears="THREE_YEARS", PaymentOption="PARTIAL_UPFRONT",
                LookbackPeriodInDays="SIXTY_DAYS", PageSize=100, SavingsPlansType="EC2_INSTANCE_SP",
                Filter={"Dimensions": {"Key": "LINKED_ACCOUNT", "Values": ["123456789012"]}})
    with Stubber(aws) as stub:
        stub.add_response("get_savings_plans_purchase_recommendation", {}, args)
        result = report(Collector(aws), "123456789012", "eu-central-1", "savings_plans", "recommendations",
                        {"term": "THREE_YEARS", "payment": "PARTIAL_UPFRONT", "lookback": "SIXTY_DAYS",
                         "plan_type": "EC2_INSTANCE_SP"})
        stub.assert_no_pending_responses()
    assert result["status"] == "ok"


def test_aws_data_unavailable_message_is_preserved():
    aws = client()
    args = {"TimePeriod": {"Start": "2026-10-01", "End": "2026-11-01"}}
    with Stubber(aws) as stub:
        stub.add_client_error("get_savings_plans_utilization", "DataUnavailableException", "No Savings Plans data.", expected_params=args)
        result = fetch(aws, "get_savings_plans_utilization", args)
    assert result["status"] == "unavailable"
    assert result["message"] == "No Savings Plans data."


def test_reservation_service_is_applied_to_report():
    aws = client()
    args = dict(TimePeriod={"Start": "2026-10-01", "End": "2026-11-01"}, Granularity="DAILY",
                Filter={"And": [
                    {"Dimensions": {"Key": "LINKED_ACCOUNT", "Values": ["123456789012"]}},
                    {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon Relational Database Service"]}},
                ]})
    with Stubber(aws) as stub:
        stub.add_response("get_reservation_utilization", {"UtilizationsByTime": []}, args)
        result = report(Collector(aws), "123456789012", "eu-central-1", "reservations", "utilization",
                        {"start": "2026-10-01", "through": "2026-10-31", "service": "Amazon Relational Database Service"})
        stub.assert_no_pending_responses()
    assert result["status"] == "ok"
