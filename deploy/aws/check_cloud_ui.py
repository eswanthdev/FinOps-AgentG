"""Check the deployed app on its private host. --model opts into a paid chat check."""
import argparse
import json
from pathlib import Path

import boto3


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",default="costlens-demo")
    parser.add_argument("--model",action="store_true")
    parser.add_argument("--anomalies",action="store_true",help="Read the native AWS anomaly API through the hosted app")
    parser.add_argument("--budgets",action="store_true",help="Verify AWS budgets and the native Cost Explorer forecast")
    parser.add_argument("--budget-lifecycle",action="store_true",help="Create, update and delete a temporary budget without alerts")
    parser.add_argument("--advanced-budgets",action="store_true",help="Verify advanced settings using temporary budgets without alerts, then delete them")
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[2]
    state=json.loads((root/"var/cloud-ui-release.json").read_text())
    source="""import json,urllib.request
base='http://127.0.0.1:8765'
headers={'Host':'costlens.cloudaip.com','x-amzn-oidc-identity':'deployment-check'}
def call(path,payload=None,method=None):
    request=urllib.request.Request(base+path,headers={**headers,'Content-Type':'application/json'},data=json.dumps(payload).encode() if payload is not None else None,method=method)
    try:
        with urllib.request.urlopen(request,timeout=175) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code==400:
            raise ValueError(f"{path}: {error.read(600).decode()}") from error
        raise
status=call('/api/status')
assert status['backend']=='cloud' and status['synthetic'] is True
query={'start':'2026-10-01','end':'2026-11-01','granularity':'total','group_by':'service'}
chart=call('/api/query',{'query':query})['result']
assert chart['total_display']=='$18,561.93' and len(chart['series'])==8
opportunities=call('/api/opportunities')
assert len(opportunities['opportunities'])==29
optimization=call('/api/optimize')
assert optimization['state']=='ok' and optimization['totals']['counted_display']=='$3,272.06'
assert optimization['source_snapshot_as_of'] and optimization['workflow_read_only'] is True
assert optimization['service_filter']=='all'
rds=call('/api/optimize?service=AmazonRDS')
assert len(rds['opportunities'])==1 and rds['service_label']=='RDS'
s3=call('/api/optimize?service=AmazonS3')
assert s3['opportunities']==[] and s3['totals']['counted_nanos']==0
report={'backend':status['backend'],'synthetic':status['synthetic'],'chart_total':chart['total_display'],'chart_series':len(chart['series']),'opportunities':len(opportunities['opportunities'])}
report.update(optimization_estimate=optimization['totals']['counted_display'],optimization_findings=len(optimization['opportunities']))
report.update(service_tabs_verified=True,rds_recommendations=len(rds['opportunities']),s3_recommendations=len(s3['opportunities']))
if __ANOMALIES__:
    anomalies=call('/api/anomalies?days=30')
    assert anomalies['source']=='aws_cost_anomaly_detection' and anomalies['synthetic'] is False
    assert anomalies['account']=='207423186978'
    report['aws_anomalies']={'monitors':len(anomalies['monitors']),'subscriptions':len(anomalies['subscriptions']),
                             'findings':len(anomalies['anomalies']),'interval':anomalies['interval']}
if __BUDGETS__:
    from datetime import datetime,timedelta,timezone
    native=call('/api/budgets')
    assert native['source']=='aws_budgets' and native['synthetic'] is False
    assert native['account']=='207423186978'
    end=(datetime.now(timezone.utc).date()+timedelta(days=30)).isoformat()
    forecast=call('/api/budgets/forecast',{'end':end,'metric':'UnblendedCost','granularity':'DAILY','confidence':80,'filters':{}})
    assert forecast['status'] in ('ok','unavailable')
    report['aws_budgets']={'count':len(native['budgets']),'forecast_status':forecast['status'],'total':forecast.get('Total')}
if __LIFECYCLE__:
    import uuid
    test_name='costlens-verify-'+uuid.uuid4().hex[:12]
    assert all(r['budget']['BudgetName']!=test_name for r in call('/api/budgets')['budgets'])
    print(json.dumps({'temporary_budget':test_name}),flush=True)
    try:
        call('/api/budgets/create',{'name':test_name,'amount':'1','type':'COST','period':'MONTHLY','metric':'UnblendedCost','unit':'USD','filters':{}})
        detail=call('/api/budgets/detail?name='+test_name)
        assert detail['alerts']==[]
        call('/api/budgets/update',{'name':test_name,'amount':'2','revision':detail['revision']})
        detail=call('/api/budgets/detail?name='+test_name)
        assert float(detail['budget']['BudgetLimit']['Amount'])==2
        report['budget_lifecycle']='create and update verified'
    finally:
        remaining=call('/api/budgets')['budgets']
        if any(r['budget']['BudgetName']==test_name for r in remaining):
            detail=call('/api/budgets/detail?name='+test_name)
            call('/api/budgets/aws',{'name':test_name,'revision':detail['revision'],'confirmation':test_name},method='DELETE')
            assert all(r['budget']['BudgetName']!=test_name for r in call('/api/budgets')['budgets'])
            report['budget_cleanup']='verified'
if __ADVANCED_BUDGETS__:
    import uuid
    from datetime import datetime,timedelta,timezone
    from costlens.budget_settings import planned_dates
    prefix='costlens-advanced-'+uuid.uuid4().hex[:10]
    names=[prefix+'-'+suffix for suffix in ('cost','usage','ri-util','ri-cover','sp-util','sp-cover')]
    before={r['budget']['BudgetName']:r['revision'] for r in call('/api/budgets')['budgets']}
    assert not set(names)&set(before)
    print(json.dumps({'temporary_advanced_budgets':names}),flush=True)
    checked=[]
    def advanced_change(budget_name,settings):
        detail=call('/api/budgets/detail?name='+budget_name)
        call('/api/budgets/settings',{'name':budget_name,'revision':detail['revision'],'settings':settings})
        return call('/api/budgets/detail?name='+budget_name)['budget']
    try:
        budget_name=names[0]
        scope={'Dimensions':{'Key':'SERVICE','Values':['Amazon Simple Storage Service']}}
        call('/api/budgets/create',{'name':budget_name,'settings':{'type':'COST','period':'MONTHLY',
            'limit':{'mode':'FIXED','amount':'1'},'scope':{'expression':scope},'cost':{'metric':'UnblendedCost'}}})
        for period in ('MONTHLY','QUARTERLY'):
            rows=[{'start':d.isoformat(),'amount':str(i+1)} for i,d in enumerate(planned_dates(period,{}))]
            saved=advanced_change(budget_name,{'period':period,'limit':{'mode':'PLANNED','periods':rows}})
            assert len(saved['PlannedBudgetLimits'])==len(rows) and saved['FilterExpression']==scope
            advanced_change(budget_name,{'cost':{'metric':'AmortizedCost'}})
            checked.append(period+' plan')
        advanced_change(budget_name,{'period':'MONTHLY','limit':{'mode':'FIXED','amount':'2'}})
        for mode in ('HISTORICAL','FORECAST'):
            saved=advanced_change(budget_name,{'limit':{'mode':mode,**({'lookback':2} if mode=='HISTORICAL' else {})},'scope':{'expression':{}}})
            assert saved['AutoAdjustData']['AutoAdjustType']==mode
            checked.append(mode)
        today=datetime.now(timezone.utc).date()
        saved=advanced_change(budget_name,{'period':'CUSTOM','dates':{'start':today.isoformat(),'end':(today+timedelta(days=30)).isoformat()},'limit':{'mode':'FIXED','amount':'3'}})
        assert saved['TimeUnit']=='CUSTOM' and not saved.get('AutoAdjustData') and not saved.get('PlannedBudgetLimits')
        checked.append('custom dates and fixed conversion')
        for budget_name,kind in zip(names[1:],('USAGE','RI_UTILIZATION','RI_COVERAGE','SAVINGS_PLANS_UTILIZATION','SAVINGS_PLANS_COVERAGE')):
            settings={'type':kind,'period':'MONTHLY','limit':{'mode':'FIXED','amount':'100','unit':'Hrs'},
                      'cost':{'metric':''},'scope':{'expression':{}},'dates':{'start':'','end':''},'billing_view':''}
            if kind=='USAGE':
                settings.update(cost={'metric':'UsageQuantity'},scope={'expression':{'Dimensions':{'Key':'USAGE_TYPE_GROUP','Values':['EC2: Running Hours']}}})
            elif kind.startswith('RI_'):
                settings['scope']={'expression':{'Dimensions':{'Key':'SERVICE','Values':['Amazon Elastic Compute Cloud - Compute']}}}
            call('/api/budgets/create',{'name':budget_name,'settings':settings})
            detail=call('/api/budgets/detail?name='+budget_name)
            assert detail['budget']['BudgetType']==kind and detail['alerts']==[]
            checked.append(kind)
        report['advanced_budget_settings']=checked
    finally:
        remaining={r['budget']['BudgetName'] for r in call('/api/budgets')['budgets']}
        for budget_name in names:
            if budget_name in remaining:
                detail=call('/api/budgets/detail?name='+budget_name)
                call('/api/budgets/aws',{'name':budget_name,'revision':detail['revision'],'confirmation':budget_name},method='DELETE')
        after={r['budget']['BudgetName']:r['revision'] for r in call('/api/budgets')['budgets']}
        assert not set(names)&set(after)
        assert all(after.get(k)==v for k,v in before.items()), 'A pre-existing budget changed during verification'
        report['advanced_budget_cleanup']='verified; existing settings unchanged'
        print(json.dumps({'advanced_budget_cleanup':report['advanced_budget_cleanup'],'checked':checked}),flush=True)
if __MODEL__:
    answer=call('/api/ask',{'question':'What was our total unblended AWS cost in October 2026? Use query_costs for start 2026-10-01, exclusive end 2026-11-01, total granularity, service grouping, and top_n 8. State that it is synthetic.'})
    assert '$18,561.93' in answer['message'], answer['message']
    assert answer['backend']=='cloud' and answer['evidence_queries']
    evidence=call('/api/query',{'query':answer['evidence_queries'][0]['query']})['result']
    assert evidence['total_display']=='$18,561.93'
    report.update(chat_answer=answer['message'],evidence_chart_total=evidence['total_display'],run_id=answer['run_id'])
print(json.dumps(report))
""".replace("__MODEL__",str(args.model)).replace("__ANOMALIES__",str(args.anomalies)).replace("__BUDGETS__",str(args.budgets)).replace("__LIFECYCLE__",str(args.budget_lifecycle)).replace("__ADVANCED_BUDGETS__",str(args.advanced_budgets))
    script="docker exec -i costlens python - <<'PY'\n"+source+"\nPY\n"
    command=boto3.Session(profile_name=args.profile,region_name="eu-central-1").client("ssm").send_command(
        InstanceIds=[state["instance_id"]],DocumentName="AWS-RunShellScript",Parameters={"commands":[script],"executionTimeout":["600"]},
        Comment="Verify hosted cloud chart/common opportunities"+(" and one paid chat investigation" if args.model else ""))
    record={"command_id":command["Command"]["CommandId"],"instance_id":state["instance_id"],"model_check":args.model}
    (root/"var/cloud-ui-check.json").write_text(json.dumps(record,indent=2)+"\n")
    print(json.dumps(record,indent=2))


if __name__=="__main__":main()
