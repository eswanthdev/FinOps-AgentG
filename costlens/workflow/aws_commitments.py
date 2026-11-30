"""AWS Cost Explorer and inventory reports for Optimize > Commitments."""
from datetime import date, datetime, timedelta, timezone
import json
import os

from .economics import period

PLAN_TYPES = {
    "COMPUTE_SP": "Compute Savings Plans",
    "EC2_INSTANCE_SP": "EC2 Instance Savings Plans",
    "SAGEMAKER_SP": "SageMaker AI Savings Plans",
    "DATABASE_SP": "Database Savings Plans",
}
RESERVATION_SERVICES = {
    "Amazon Elastic Compute Cloud - Compute": "EC2",
    "Amazon Relational Database Service": "RDS",
    "Amazon ElastiCache": "ElastiCache",
    "Amazon MemoryDB": "MemoryDB",
    "Amazon Redshift": "Redshift",
    "Amazon OpenSearch Service": "OpenSearch Service",
}
VIEWS = {"recommendations", "coverage", "utilization", "inventory"}


def reports(context, query):
    if context.teams:
        raise PermissionError("AWS commitment reports require account-level billing access.")
    config = json.loads(os.environ.get("COSTLENS_COLLECTOR_CONFIG", "{}"))
    accounts = sorted(a for a in config.get("accounts", []) if context.permits(a))
    regions = sorted(config.get("regions", []))
    today = date.today()
    if "view" not in query:
        return dict(accounts=accounts, regions=regions, payer=context.unrestricted,
                    start=(today-timedelta(days=30)).isoformat(), through=(today-timedelta(days=1)).isoformat(),
                    plan_types=PLAN_TYPES, reservation_services=RESERVATION_SERVICES)

    if any(len(values) != 1 for values in query.values()):
        raise ValueError("Select one value per report filter.")
    params = {key: values[0] for key, values in query.items()}
    account, region = params.get("account"), params.get("region")
    if account not in accounts or region not in regions:
        raise PermissionError("Select a registered account and region you can access.")
    scope = params.get("scope", "LINKED")
    if scope not in ("LINKED", "PAYER"):
        raise ValueError("Choose linked account or payer scope.")
    if scope == "PAYER" and not context.unrestricted:
        raise PermissionError("Payer reports require workspace-wide account access.")
    family, view = params.get("family"), params["view"]
    if family not in ("savings_plans", "reservations") or view not in VIEWS:
        raise ValueError("Select a supported AWS commitment report.")
    service = params.get("service", next(iter(RESERVATION_SERVICES)))
    if family == "reservations" and service not in RESERVATION_SERVICES:
        raise ValueError("Choose a supported reservation service.")
    if view == "inventory" and family == "reservations" and service not in tuple(RESERVATION_SERVICES)[:2]:
        raise ValueError("Inventory is available for EC2 and RDS reservations.")
    import boto3
    from .collectors import configured
    collector = configured(boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None))
    result = report(collector, account, region, family, view, params)
    return dict(result, account_id=account, region=region, collected_at=datetime.now(timezone.utc).isoformat())


def report(collector, account, region, family, view, params):
    savings = family == "savings_plans"
    service = params.get("service", next(iter(RESERVATION_SERVICES)))
    if view == "inventory":
        if savings:
            return fetch(collector.client("savingsplans", account, region), "describe_savings_plans",
                         {"maxResults": 100}, "nextToken")
        if service == "Amazon Relational Database Service":
            return fetch(collector.client("rds", account, region), "describe_reserved_db_instances",
                         {"MaxRecords": 100}, "Marker")
        return fetch(collector.client("ec2", account, region), "describe_reserved_instances", {})

    scope = params.get("scope", "LINKED")
    account_filter = {"Dimensions": {"Key": "LINKED_ACCOUNT", "Values": [account]}}
    filters = [account_filter] if scope == "LINKED" else []
    ce = collector.client("ce", account, region)
    if view == "recommendations":
        term = params.get("term", "ONE_YEAR")
        payment = params.get("payment", "NO_UPFRONT")
        lookback = params.get("lookback", "THIRTY_DAYS")
        if term not in ("ONE_YEAR", "THREE_YEARS") or payment not in ("NO_UPFRONT", "PARTIAL_UPFRONT", "ALL_UPFRONT") or lookback not in ("SEVEN_DAYS", "THIRTY_DAYS", "SIXTY_DAYS"):
            raise ValueError("Choose valid AWS recommendation parameters.")
        args = dict(AccountScope=scope, TermInYears=term, PaymentOption=payment, LookbackPeriodInDays=lookback, PageSize=100)
        if savings:
            plan_type = params.get("plan_type", "COMPUTE_SP")
            if plan_type not in PLAN_TYPES:
                raise ValueError("Choose a supported Savings Plans type.")
            args["SavingsPlansType"] = plan_type
            if filters:
                args["Filter"] = account_filter
            return fetch(ce, "get_savings_plans_purchase_recommendation", args)
        args["Service"] = service
        if filters:
            args["AccountId"] = account
        return fetch(ce, "get_reservation_purchase_recommendation", args)

    start, through = params.get("start", ""), params.get("through", "")
    try:
        last = date.fromisoformat(through)
        if last >= date.today():
            raise ValueError
        end = (last+timedelta(days=1)).isoformat()
        period(start, end)
    except ValueError:
        raise ValueError("Select a completed date range of up to 400 days.") from None
    granularity = params.get("granularity", "DAILY")
    if granularity not in ("DAILY", "MONTHLY"):
        raise ValueError("Choose daily or monthly granularity.")
    args = dict(TimePeriod=dict(Start=start, End=end), Granularity=granularity)
    if not savings:
        filters.append({"Dimensions": {"Key": "SERVICE", "Values": [service]}})
    if filters:
        args["Filter"] = {"And": filters} if len(filters) > 1 else filters[0]
    operation = ("get_savings_plans_" if savings else "get_reservation_") + view
    token_key = "NextToken" if savings else "NextPageToken"
    return fetch(ce, operation, args, token_key)


def fetch(client, operation, args, token_key="NextPageToken"):
    from botocore.exceptions import BotoCoreError, ClientError
    pages = []
    token = None
    try:
        for _ in range(5):
            response = getattr(client, operation)(**args, **({token_key: token} if token else {}))
            pages.append({key: value for key, value in response.items() if key not in ("ResponseMetadata", token_key)})
            token = response.get(token_key)
            if not token:
                break
    except ClientError as exc:
        error = exc.response["Error"]
        return dict(status="unavailable", operation=operation, reason=error["Code"], message=error.get("Message", "AWS did not return the report."))
    except BotoCoreError:
        return dict(status="unavailable", operation=operation, reason="RequestFailed", message="Could not complete the request to AWS.")
    return dict(status="incomplete" if token else "ok", operation=operation, pages=pages)
