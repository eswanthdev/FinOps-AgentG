import copy
from datetime import datetime, timezone

import pytest

from costlens.aws_budgets import BudgetError, revision
from costlens.budget_settings import apply_settings, planned_dates
from tests.test_aws_budgets import api, ACCOUNT
from tests.test_server import server, call


def change(b, settings):
    b.settings({'name': 'Existing', 'revision': b.detail('Existing')['revision'], 'settings': settings})
    return b.client.budgets['Existing']


def plan(period='MONTHLY'):
    return [{'start': d.isoformat(), 'amount': str(10 + i)} for i, d in enumerate(planned_dates(period, {}))]


def test_planned_read_response_and_switches_preserve_scope():
    b = api()
    saved = change(b, {'limit': {'mode': 'PLANNED', 'periods': plan()}})
    assert len(saved['PlannedBudgetLimits']) == 12 and 'BudgetLimit' not in saved
    b.client.budgets['Existing']['BudgetLimit'] = {'Amount': '10', 'Unit': 'USD'}
    before = revision(b.client.budgets['Existing'])
    b.client.budgets['Existing']['BudgetLimit']['Amount'] = '11'
    assert revision(b.client.budgets['Existing']) == before
    saved = change(b, {'cost': {'types': {'UseAmortized': True, 'IncludeCredit': False}}})
    assert 'BudgetLimit' not in saved and len(saved['PlannedBudgetLimits']) == 12
    assert saved['CostFilters'] == {'Service': ['Amazon Simple Storage Service']}
    saved = change(b, {'limit': {'mode': 'FIXED', 'amount': '85'}})
    assert saved['BudgetLimit']['Amount'] == '85' and 'PlannedBudgetLimits' not in saved
    assert saved['CostTypes']['IncludeCredit'] is False


def test_auto_computed_fields_do_not_invalidate_revision_or_get_sent():
    b = api()
    saved = change(b, {'limit': {'mode': 'HISTORICAL', 'lookback': 3}})
    rev = revision(saved)
    saved['AutoAdjustData']['LastAutoAdjustTime'] = datetime.now(timezone.utc)
    saved['AutoAdjustData']['HistoricalOptions']['LookBackAvailablePeriods'] = 2
    saved['BudgetLimit'] = {'Amount': '20', 'Unit': 'USD'}
    assert revision(saved) == rev
    saved = change(b, {'cost': {'types': {'UseAmortized': True}}})
    assert 'BudgetLimit' not in saved
    assert saved['AutoAdjustData'] == {'AutoAdjustType': 'HISTORICAL', 'HistoricalOptions': {'BudgetAdjustmentPeriod': 3}}
    saved = change(b, {'limit': {'mode': 'FORECAST'}})
    assert saved['AutoAdjustData'] == {'AutoAdjustType': 'FORECAST'}
    saved = change(b, {'limit': {'mode': 'FIXED', 'amount': '50'}})
    assert 'AutoAdjustData' not in saved


@pytest.mark.parametrize('settings', [
    {'period': 'DAILY', 'limit': {'mode': 'PLANNED', 'periods': plan()}},
    {'limit': {'mode': 'HISTORICAL', 'lookback': 13}},
    {'limit': {'mode': 'PLANNED', 'periods': plan()[:-1]}},
    {'limit': {'mode': 'PLANNED', 'periods': plan() + [plan()[0]]}},
    {'limit': {'mode': 'FIXED', 'amount': 'NaN'}},
    {'scope': {'expression': {'Dimensions': {'Key': 'FAKE', 'Values': ['x']}}}},
    {'scope': {'expression': {'Not': {}}}},
    {'billing_view': 'arn:aws:billing::000000000000:billingview/unrelated'},
    {'AccountId': '000000000000'},
    {'dates': {'start': '2027-12-01', 'end': '2027-11-01'}},
    {'cost': {'metric': 'NetAmortizedCost'}},  # cannot silently discard legacy scope
])
def test_invalid_changes_do_not_mutate_budget(settings):
    b = api(); original = copy.deepcopy(b.client.budgets)
    with pytest.raises(BudgetError):
        change(b, settings)
    assert b.client.budgets == original


def test_expression_scope_roundtrip_and_stale_edits():
    b = api()
    filters = {'And': [{'Tags': {'Key': 'user:team', 'Values': ['finops,platform']}},
        {'Not': {'Dimensions': {'Key': 'RECORD_TYPE', 'Values': ['Tax', 'Credit']}}},
        {'CostCategories': {'Key': 'Department', 'Values': ['Engineering']}}]}
    saved = change(b, {'scope': {'expression': filters}, 'cost': {'metric': 'NetAmortizedCost'}})
    assert saved['FilterExpression'] == filters and 'CostFilters' not in saved and 'CostTypes' not in saved
    old = revision(saved)
    saved = change(b, {'limit': {'mode': 'FIXED', 'amount': '72'}})
    assert saved['FilterExpression'] == filters
    with pytest.raises(BudgetError, match='changed'):
        b.settings({'name': 'Existing', 'revision': old, 'settings': {'limit': {'mode': 'FIXED', 'amount': '5'}}})


def test_advanced_create_types_and_sdk_request_shapes():
    from botocore.session import get_session
    from botocore.validate import validate_parameters
    service = get_session().get_service_model('budgets')
    b = api()
    for kind in ['COST', 'USAGE', 'RI_UTILIZATION', 'RI_COVERAGE', 'SAVINGS_PLANS_UTILIZATION', 'SAVINGS_PLANS_COVERAGE']:
        settings = {'type': kind, 'period': 'MONTHLY', 'limit': {'mode': 'FIXED', 'amount': '100', 'unit': 'Hrs'}}
        b.create({'name': kind, 'settings': settings})
        spec = b.client.budgets[kind]
        validate_parameters({'AccountId': ACCOUNT, 'Budget': spec}, service.operation_model('CreateBudget').input_shape)
        assert spec['BudgetLimit']['Unit'] == ('USD' if kind == 'COST' else 'Hrs' if kind == 'USAGE' else 'PERCENTAGE')
    for settings in [{'limit': {'mode': 'PLANNED', 'periods': plan()}}, {'limit': {'mode': 'HISTORICAL', 'lookback': 2}}, {'limit': {'mode': 'FORECAST'}}]:
        spec = change(b, settings)
        validate_parameters({'AccountId': ACCOUNT, 'NewBudget': spec}, service.operation_model('UpdateBudget').input_shape)


def test_settings_http_route_and_preservation(server, monkeypatch):
    b = api()
    monkeypatch.setenv('COSTLENS_BACKEND', 'cloud')
    monkeypatch.setenv('COSTLENS_AWS_WRITES', 'true')
    monkeypatch.setattr('costlens.aws_budgets.backend', lambda: b)
    payload = {'name': 'Existing', 'revision': b.detail('Existing')['revision'], 'settings': {'limit': {'mode': 'HISTORICAL', 'lookback': 2}}}
    status, result, _ = call(server, 'POST', '/api/budgets/settings', payload)
    assert status == 200 and result['saved'] == 'Existing'
    assert b.client.budgets['Existing']['CostTypes']['UseAmortized'] is True
    assert call(server, 'POST', '/api/budgets/settings', payload)[0] == 400


def test_recipients_use_individual_aws_calls_and_reject_stale_or_empty():
    b = api()
    n = {'NotificationType': 'ACTUAL', 'ComparisonOperator': 'GREATER_THAN', 'Threshold': 80, 'ThresholdType': 'PERCENTAGE'}
    original = {'Address': 'owner@example.com', 'SubscriptionType': 'EMAIL'}
    b.alert({'name': 'Existing', 'action': 'create', 'notification': n, 'subscribers': [original]})
    calls = []
    def update(**kwargs):
        calls.append(kwargs)
        assert kwargs['OldSubscriber'] == original and kwargs['Notification'] == n
        b.client.alerts[0]['Subscribers'] = [kwargs['NewSubscriber']]
        return {}
    b.client.update_subscriber = update
    def payload(action, who):
        return {'name': 'Existing', 'action': action, 'notification': n, 'subscriber': who, 'revision': b.detail('Existing')['alerts'][0]['revision']}
    with pytest.raises(BudgetError, match='at least one'):
        b.subscribers(payload('delete', original))
    new = dict(original, Address='new@example.com')
    request = dict(payload('update', new), old=original)
    b.subscribers(request)
    assert len(calls) == 1 and b.detail('Existing')['alerts'][0]['subscribers'] == [new]
    with pytest.raises(BudgetError, match='changed'):
        b.subscribers(request)
