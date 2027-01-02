"""Validate partial advanced-budget edits without replacing untouched AWS settings."""
import copy
from datetime import date, datetime, timezone
from decimal import Decimal
import re

TYPES = ('COST', 'USAGE', 'RI_UTILIZATION', 'RI_COVERAGE', 'SAVINGS_PLANS_UTILIZATION', 'SAVINGS_PLANS_COVERAGE')
PERIODS = ('DAILY', 'MONTHLY', 'QUARTERLY', 'ANNUALLY', 'CUSTOM')
COST_METRICS = ('UnblendedCost', 'BlendedCost', 'AmortizedCost', 'NetUnblendedCost', 'NetAmortizedCost')
USAGE_METRICS = ('UsageQuantity', 'NormalizedUsageAmount', 'Hours')
COST_TYPES = ('IncludeCredit', 'IncludeDiscount', 'IncludeOtherSubscription', 'IncludeRecurring',
              'IncludeRefund', 'IncludeSubscription', 'IncludeSupport', 'IncludeTax', 'IncludeUpfront',
              'UseAmortized', 'UseBlended')
DIMENSIONS = ('AZ INSTANCE_TYPE LINKED_ACCOUNT LINKED_ACCOUNT_NAME OPERATION PURCHASE_TYPE REGION SERVICE '
              'SERVICE_CODE USAGE_TYPE USAGE_TYPE_GROUP RECORD_TYPE OPERATING_SYSTEM TENANCY SCOPE PLATFORM '
              'SUBSCRIPTION_ID LEGAL_ENTITY_NAME INVOICING_ENTITY DEPLOYMENT_OPTION DATABASE_ENGINE CACHE_ENGINE '
              'INSTANCE_TYPE_FAMILY BILLING_ENTITY RESERVATION_ID RESOURCE_ID RIGHTSIZING_TYPE SAVINGS_PLANS_TYPE '
              'SAVINGS_PLAN_ARN PAYMENT_OPTION RESERVATION_MODIFIED TAG_KEY COST_CATEGORY_NAME').split()
MATCHES = ('EQUALS', 'ABSENT', 'STARTS_WITH', 'ENDS_WITH', 'CONTAINS', 'GREATER_THAN_OR_EQUAL', 'CASE_SENSITIVE', 'CASE_INSENSITIVE')


def writable(budget):
    result = copy.deepcopy({k: v for k, v in budget.items() if k not in ('CalculatedSpend', 'LastUpdatedTime', 'HealthStatus')})
    if result.get('PlannedBudgetLimits'):
        result.pop('BudgetLimit', None)  # Describe returns both; Update accepts only one.
    auto = result.get('AutoAdjustData')
    if auto:
        result.pop('BudgetLimit', None)  # The auto-calculated amount is response-only.
        auto.pop('LastAutoAdjustTime', None)
        auto.get('HistoricalOptions', {}).pop('LookBackAvailablePeriods', None)
    return result


def utc_date(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def period_start(day, period):
    if period == 'DAILY' or period == 'CUSTOM':
        return day
    return date(day.year, 1 if period == 'ANNUALLY' else ((day.month - 1) // 3 * 3 + 1) if period == 'QUARTERLY' else day.month, 1)


def planned_dates(period, timeline, today=None):
    today = today or datetime.now(timezone.utc).date()
    start = period_start(max(today, utc_date(timeline.get('Start', today))), period)
    end = utc_date(timeline.get('End', '2087-06-15'))
    step, count = (1, 12) if period == 'MONTHLY' else (3, 4)
    dates = []
    for i in range(count):
        month = start.year * 12 + start.month - 1 + step * i
        item = date(month // 12, month % 12 + 1, 1)
        if item >= end:
            break
        dates.append(item)
    return dates


def expression(value, depth=0, count=None):
    from .aws_budgets import BudgetError
    count = count if count is not None else [0]
    count[0] += 1
    if depth > 8 or count[0] > 100 or not isinstance(value, dict) or len(value) != 1:
        raise BudgetError('Use one filter or group per rule, with at most 100 rules and 8 nested groups.')
    key, child = next(iter(value.items()))
    if key in ('And', 'Or'):
        if not isinstance(child, list) or not 1 <= len(child) <= 100:
            raise BudgetError('A filter group needs at least one condition.')
        return {key: [expression(v, depth + 1, count) for v in child]}
    if key == 'Not':
        return {key: expression(child, depth + 1, count)}
    if key not in ('Dimensions', 'Tags', 'CostCategories', 'ProductAttributes') or not isinstance(child, dict):
        raise BudgetError('Select a dimension, tag, cost category or product attribute.')
    if set(child) - {'Key', 'Values', 'MatchOptions'} or not isinstance(child.get('Key'), str) or not 1 <= len(child['Key']) <= 1024:
        raise BudgetError('Enter a valid filter key.')
    if key == 'Dimensions' and child['Key'] not in DIMENSIONS:
        raise BudgetError('Unsupported AWS budget dimension.')
    options = child.get('MatchOptions', [])
    if not isinstance(options, list) or len(options) > 1 or any(o not in MATCHES for o in options):
        raise BudgetError('Select one AWS filter match option.')
    values = child.get('Values', [])
    if not isinstance(values, list) or len(values) > 100 or any(not isinstance(v, str) or len(v) > 1024 for v in values) or (not values and options != ['ABSENT']):
        raise BudgetError('Enter up to 100 filter values; only an absent filter may have no values.')
    return copy.deepcopy(value)


def apply_settings(budget, changes, account, creating=False):
    from .aws_budgets import BudgetError, amount
    if not isinstance(changes, dict) or not changes or set(changes) - {'type', 'period', 'limit', 'dates', 'scope', 'cost', 'billing_view'}:
        raise BudgetError('Select valid budget settings to change.')
    b = writable(budget)
    for key, target, choices in [('type', 'BudgetType', TYPES), ('period', 'TimeUnit', PERIODS)]:
        if key in changes:
            if changes[key] not in choices:
                raise BudgetError('Select a supported budget type and period.')
            b[target] = changes[key]
    if b.get('BudgetType') not in TYPES or b.get('TimeUnit') not in PERIODS:
        raise BudgetError('Select the budget type and period.')
    kind, period = b['BudgetType'], b['TimeUnit']
    commitment = kind not in ('COST', 'USAGE')
    if not creating and kind != budget['BudgetType']:
        if 'limit' not in changes:
            raise BudgetError('Select limit settings when changing the budget type.')
        if kind != 'COST':
            b.pop('CostTypes', None)
        if 'Metrics' in b:
            b.pop('Metrics')
            if not commitment:
                b['Metrics'] = ['UnblendedCost' if kind == 'COST' else 'UsageQuantity']
    if 'dates' in changes:
        dates = changes['dates']
        if not isinstance(dates, dict) or set(dates) != {'start', 'end'}:
            raise BudgetError('Specify the start and end dates.')
        try:
            start = date.fromisoformat(dates['start']) if dates['start'] else period_start(datetime.now(timezone.utc).date(), period)
            end = date.fromisoformat(dates['end']) if dates['end'] else date(2087, 6, 15)
        except (TypeError, ValueError):
            raise BudgetError('Enter dates in YYYY-MM-DD format.')
        if not start < end <= date(2087, 6, 15) or end <= datetime.now(timezone.utc).date():
            raise BudgetError('End date must follow the start date, be in the future and be no later than 2087-06-15.')
        b['TimePeriod'] = {k: datetime.combine(v, datetime.min.time(), timezone.utc) for k, v in [('Start', start), ('End', end)]}
    if period == 'CUSTOM' and (not b.get('TimePeriod') or not b['TimePeriod'].get('End')):
        raise BudgetError('A custom budget requires a start and end date.')
    if 'limit' in changes:
        limit = changes['limit']
        if not isinstance(limit, dict) or set(limit) - {'mode', 'amount', 'unit', 'periods', 'lookback'}:
            raise BudgetError('Invalid limit settings.')
        mode = limit.get('mode')
        if mode not in ('FIXED', 'PLANNED', 'HISTORICAL', 'FORECAST') or (commitment and mode != 'FIXED'):
            raise BudgetError('Choose a supported limit method. Coverage and utilization use a fixed 100% base.')
        for key in ('BudgetLimit', 'PlannedBudgetLimits', 'AutoAdjustData'):
            b.pop(key, None)
        unit = 'USD' if kind == 'COST' else 'PERCENTAGE' if commitment else limit.get('unit')
        if mode in ('FIXED', 'PLANNED') and (not isinstance(unit, str) or not unit.strip() or len(unit) > 30):
            raise BudgetError('Enter the AWS usage unit, such as Hrs or GB.')
        if mode == 'PLANNED':
            if period not in ('MONTHLY', 'QUARTERLY'):
                raise BudgetError('Planned limits require monthly or quarterly periods.')
            rows = limit.get('periods')
            expected = [d.isoformat() for d in planned_dates(period, b.get('TimePeriod', {}))]
            if not isinstance(rows, list) or not expected or any(not isinstance(r, dict) or set(r) != {'start', 'amount'} for r in rows) or [r['start'] for r in rows] != expected:
                raise BudgetError('Provide one limit for each remaining month (up to 12) or quarter (up to 4), starting in the current or budget start period.')
            b['PlannedBudgetLimits'] = {str(int(datetime.combine(date.fromisoformat(r['start']), datetime.min.time(), timezone.utc).timestamp())):
                                       {'Amount': amount(r['amount']), 'Unit': unit} for r in rows}
        elif mode == 'FIXED':
            if commitment and Decimal(amount(limit.get('amount', '100'))) != 100:
                raise BudgetError('Coverage and utilization budgets use a 100% base; set your target in an alert threshold.')
            b['BudgetLimit'] = {'Amount': '100' if commitment else amount(limit.get('amount')), 'Unit': unit}
        else:
            if period == 'CUSTOM':
                raise BudgetError('Auto-adjusting budgets need a recurring period.')
            b['AutoAdjustData'] = {'AutoAdjustType': mode}
            if mode == 'HISTORICAL':
                maximum = {'DAILY': 60, 'MONTHLY': 12, 'QUARTERLY': 4, 'ANNUALLY': 1}[period]
                lookback = limit.get('lookback')
                if type(lookback) is not int or not 1 <= lookback <= maximum:
                    raise BudgetError(f'Choose between 1 and {maximum} historical periods.')
                b['AutoAdjustData']['HistoricalOptions'] = {'BudgetAdjustmentPeriod': lookback}
            # AWS derives both the amount and usage unit from the selected scope.
    if 'scope' in changes:
        scope = changes['scope']
        if not isinstance(scope, dict) or len(scope) != 1:
            raise BudgetError('Invalid budget scope.')
        if 'expression' in scope:
            if not isinstance(scope['expression'], dict):
                raise BudgetError('Invalid filter expression.')
            value = expression(scope['expression']) if scope['expression'] else {}
            b.pop('CostFilters', None)
            b['FilterExpression'] = value
        elif 'legacy' in scope:
            values = scope['legacy']
            if not isinstance(values, dict) or len(values) > 100 or any(not isinstance(k, str) or not k or not isinstance(v, list) or not v or len(v) > 100 or any(not isinstance(item, str) or len(item) > 1024 for item in v) for k, v in values.items()):
                raise BudgetError('Enter valid legacy filter keys and values.')
            b.pop('FilterExpression', None)
            b['CostFilters'] = copy.deepcopy(values)
        else:
            raise BudgetError('Select a valid scope format.')
    if 'cost' in changes:
        cost = changes['cost']
        if not isinstance(cost, dict) or len(cost) != 1:
            raise BudgetError('Invalid cost measurement.')
        if 'metric' in cost:
            metric = cost['metric']
            choices = COST_METRICS if kind == 'COST' else USAGE_METRICS
            if metric not in choices and not (commitment and metric == ''):
                raise BudgetError('Select a matching cost or usage metric.')
            b.pop('CostTypes', None)
            if metric:
                b['Metrics'] = [metric]
            else:
                b.pop('Metrics', None)
        elif 'types' in cost:
            values = cost['types']
            if not isinstance(values, dict) or (kind != 'COST' and values) or set(values) - set(COST_TYPES) or any(type(v) is not bool for v in values.values()):
                raise BudgetError('Cost inclusion options apply only to cost budgets.')
            if values.get('UseAmortized') and values.get('UseBlended'):
                raise BudgetError('Choose either blended or amortized cost.')
            b.pop('Metrics', None)
            if kind == 'COST':
                b['CostTypes'] = copy.deepcopy(values)
            else:
                b.pop('CostTypes', None)
        else:
            raise BudgetError('Select a cost measurement.')
    modern = 'Metrics' in b or 'FilterExpression' in b
    legacy = 'CostTypes' in b or 'CostFilters' in b
    if modern and legacy:
        raise BudgetError('Use the same scope and cost format. Update both when changing formats.')
    if creating and not modern and not legacy and not commitment:
        b['Metrics'] = ['UnblendedCost' if kind == 'COST' else 'UsageQuantity']
    if 'billing_view' in changes:
        arn = changes['billing_view']
        if not isinstance(arn, str) or (arn and not re.fullmatch(rf'arn:aws:billing::{account}:billingview/[a-zA-Z0-9/:_+=.@-]+', arn)):
            raise BudgetError('Enter a billing view ARN in this account, or leave blank for the primary view.')
        if arn:
            b['BillingViewArn'] = arn
        else:
            b.pop('BillingViewArn', None)
    if commitment and (b.get('AutoAdjustData') or b.get('PlannedBudgetLimits') or b.get('CostTypes') or Decimal(b.get('BudgetLimit', {}).get('Amount', '100')) != 100):
        raise BudgetError('Coverage and utilization budgets require a fixed 100% base and no cost inclusion options.')
    if b.get('PlannedBudgetLimits') and period not in ('MONTHLY', 'QUARTERLY'):
        raise BudgetError('Change the limit method when changing away from a monthly or quarterly plan.')
    if not commitment and not any(b.get(k) for k in ('BudgetLimit', 'PlannedBudgetLimits', 'AutoAdjustData')):
        raise BudgetError('Set a budget limit.')
    return b
