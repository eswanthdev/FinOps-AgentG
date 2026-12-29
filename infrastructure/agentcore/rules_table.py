"""Superseded on 29 December 2026: the rules live in the costlens-rules table of the costlens stack (application/costlens/rules_store.py),
keyed by cloud. This older AgentCore tool was never deployed and its seed file no longer ships with the code.

Create and fill the CostLens optimization rules table: DynamoDB, one item per rule, keyed by service.

    python infrastructure/agentcore/rules_table.py --config var/finops-lake.json plan     # print the table and its rules, change nothing
    python infrastructure/agentcore/rules_table.py --config var/finops-lake.json create   # create the table (on-demand, PITR, deletion protection)
    python infrastructure/agentcore/rules_table.py --config var/finops-lake.json fill     # add missing rules and refresh the code-owned fields
    python infrastructure/agentcore/rules_table.py --config var/finops-lake.json check    # table settings, rules per service, invalid edits

The seed is costlens/query/optimization_catalogue.json. A refill never overwrites the PDF text, "enabled" or
"parameters" in the table, so edits made there are kept. The table name is "rules_table" in the config
(default costlens-optimization-rules). The table is tagged Project=CostLens, Component=FinOpsAgent.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "application"))
TAGS = {"Project": "CostLens", "Component": "FinOpsAgent"}


def table_name(config):
    from costlens.query.optimization_rules import TABLE_DEFAULT
    return config.get("rules_table") or TABLE_DEFAULT


def by_service(rules):
    counts = Counter(r["service"] for r in rules)
    return f"{len(rules)} rules in {len(counts)} services: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))


def plan(config, session):
    from costlens.query.optimization_rules import CHECKS, bundled, defaults
    rules = bundled()
    print(f"DynamoDB table {table_name(config)} in {config['region']} (account {config['account_id']})")
    print("  keys: service (partition), rule_id (sort); on-demand billing; AWS owned encryption key;")
    print(f"  point-in-time recovery and deletion protection on; tags {TAGS}")
    print("  " + by_service(rules))
    print(f"  {sum(r['id'] in CHECKS for r in rules)} rules have a CostLens check; their thresholds go into 'parameters':")
    for rule_id, check in CHECKS.items():
        print(f"    {check['service']:10} {rule_id}: {json.dumps(defaults(rule_id))}")


def create(config, session):
    client, name = session.client("dynamodb"), table_name(config)
    try:
        table = client.describe_table(TableName=name)["Table"]
        tags = {t["Key"]: t["Value"] for t in client.list_tags_of_resource(ResourceArn=table["TableArn"])["Tags"]}
        if tags.get("Component") != TAGS["Component"]:
            sys.exit(f"table {name} exists and is not owned by this deployment")
        print(f"table {name} already exists")
    except client.exceptions.ResourceNotFoundException:
        client.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", DeletionProtectionEnabled=True,
                            AttributeDefinitions=[{"AttributeName": "service", "AttributeType": "S"},
                                                  {"AttributeName": "rule_id", "AttributeType": "S"}],
                            KeySchema=[{"AttributeName": "service", "KeyType": "HASH"}, {"AttributeName": "rule_id", "KeyType": "RANGE"}],
                            Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()])
        client.get_waiter("table_exists").wait(TableName=name)
        print(f"created table {name}")
    for attempt in range(12):  # continuous backups become available shortly after the table is active
        try:
            client.update_continuous_backups(TableName=name, PointInTimeRecoverySpecification={"PointInTimeRecoveryEnabled": True})
            print("point-in-time recovery enabled")
            return
        except client.exceptions.ContinuousBackupsUnavailableException:
            time.sleep(5)
    sys.exit("point-in-time recovery could not be enabled yet; run create again in a minute")


def fill(config, session):
    from costlens.query.optimization_rules import RulesTable
    counts = RulesTable(session.client("dynamodb"), table_name(config)).fill()
    print(f"inserted {counts['inserted']} rules, refreshed {counts['updated']}, added {counts['parameters_added']} new parameters")


def check(config, session):
    from costlens.query.optimization_rules import RulesTable, bundled
    client, name = session.client("dynamodb"), table_name(config)
    table = client.describe_table(TableName=name)["Table"]
    pitr = client.describe_continuous_backups(TableName=name)["ContinuousBackupsDescription"].get(
        "PointInTimeRecoveryDescription", {}).get("PointInTimeRecoveryStatus", "UNKNOWN")
    print(f"table {name}: {table['TableStatus']}, billing {table.get('BillingModeSummary', {}).get('BillingMode', 'PROVISIONED')}, "
          f"deletion protection {table.get('DeletionProtectionEnabled')}, point-in-time recovery {pitr}")
    rules = RulesTable(client, name).load()
    if rules.source["type"] != "dynamodb":
        sys.exit(rules.notes[0])
    print(by_service(rules.rules))
    seed = {r["id"] for r in bundled()}
    missing, extra = sorted(seed - set(rules.by_id)), sorted(set(rules.by_id) - seed)
    disabled = sorted(r["id"] for r in rules.rules if not r["enabled"])
    print(f"missing from the table (run fill): {missing or 'none'}")
    print(f"added in the table, not in the seed (listed as not evaluated unless CostLens has a check): {extra or 'none'}")
    print(f"disabled: {disabled or 'none'}")
    for note in rules.notes:
        print("note:", note)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True)
    parser.add_argument("action", choices=("plan", "create", "fill", "check"))
    args = parser.parse_args()
    import boto3
    config = json.loads(Path(args.config).read_text())
    session = boto3.Session(profile_name=config.get("profile"), region_name=config["region"])
    if session.client("sts").get_caller_identity()["Account"] != config["account_id"]:
        sys.exit("AWS credentials do not belong to the configured account")
    {"plan": plan, "create": create, "fill": fill, "check": check}[args.action](config, session)


if __name__ == "__main__":
    main()
