"""AWS list prices for resources that exist only as code: what one unit costs, asked in a fixed, typed way.

An ask names a kind of price from a short list and a few checked words (Region, size, engine). The filters sent to the AWS Price
List are built here, never taken from the caller. A price that AWS does not give as one unique figure is None: the caller says
"not priced" and never guesses. Prices are on-demand list prices before discounts, Savings Plans and the free tier.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

MAX_ASKS, HOURS_PER_MONTH = 80, 730
REGION, SIZE = re.compile(r"[a-z]{2}(-[a-z]+){1,3}-\d"), re.compile(r"[a-z0-9]{1,12}(\.[a-z0-9-]{1,20}){1,2}")
DISKS = {"gp2", "gp3", "io1", "io2", "st1", "sc1", "standard"}
ENGINES = {"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}
DB_DISKS = {"gp2": "General Purpose", "gp3": "General Purpose-GP3", "io1": "Provisioned IOPS", "standard": "Magnetic"}
# kind of price -> the unit it comes in
UNIT = {"ec2": "hour", "ebs": "gib_month", "rds": "hour", "rds_storage": "gib_month", "nat": "hour", "ip": "hour", "alb": "hour", "nlb": "hour",
        "ddb_read": "unit_hour", "ddb_write": "unit_hour"}
KEYS = {"what", "region", "size", "engine", "multi_az"}


def validate(asks) -> list[dict]:
    if not isinstance(asks, list) or len(asks) > MAX_ASKS:
        raise ValueError("invalid price request")
    for ask in asks:
        if (not isinstance(ask, dict) or set(ask) - KEYS or ask.get("what") not in UNIT or not isinstance(ask.get("region"), str) or not REGION.fullmatch(ask["region"])
                or not all(isinstance(ask.get(k, ""), str) and len(ask.get(k, "")) <= 40 for k in ("size", "engine")) or not isinstance(ask.get("multi_az", False), bool)):
            raise ValueError("invalid price request")
    return asks


def _filters(ask: dict):
    """(AWS price service, filters, past the free allowance) for one ask, or None when this cannot be priced."""
    what, region, size = ask["what"], {"regionCode": ask["region"]}, ask.get("size", "")
    spread = "Multi-AZ" if ask.get("multi_az") else "Single-AZ"
    if what == "ec2" and SIZE.fullmatch(size):  # Linux, shared tenancy: the code does not say which system the image runs
        return "AmazonEC2", {**region, "instanceType": size, "operatingSystem": "Linux", "tenancy": "Shared", "preInstalledSw": "NA", "capacitystatus": "Used", "marketoption": "OnDemand"}, False
    if what == "ebs" and size in DISKS:
        return "AmazonEC2", {**region, "productFamily": "Storage", "volumeApiName": size, "ebsAzConfiguration": "single-az"}, False
    if what == "rds" and SIZE.fullmatch(size) and ask.get("engine") in ENGINES:
        return "AmazonRDS", {**region, "productFamily": "Database Instance", "instanceType": size, "databaseEngine": ENGINES[ask["engine"]], "deploymentOption": spread}, False
    if what == "rds_storage" and size in DB_DISKS:
        return "AmazonRDS", {**region, "productFamily": "Database Storage", "volumeType": DB_DISKS[size], "deploymentOption": spread, "databaseEngine": "Any"}, False
    if what == "nat":
        return "AmazonEC2", {**region, "productFamily": "NAT Gateway", "groupDescription": "Hourly charge for NAT Gateways"}, False
    if what == "ip":
        return "AmazonVPC", {**region, "group": "VPCPublicIPv4Address", "groupDescription": "Hourly charge for In-use Public IPv4 Addresses"}, False
    if what in ("alb", "nlb"):
        name = "Application" if what == "alb" else "Network"
        return "AWSELB", {**region, "productFamily": "Load Balancer-" + name, "groupDescription": f"LoadBalancer hourly usage by {name} Load Balancer"}, False
    if what in ("ddb_read", "ddb_write"):
        return "AmazonDynamoDB", {**region, "group": "DDB-ReadUnits" if what == "ddb_read" else "DDB-WriteUnits", "operation": "CommittedThroughput"}, True
    return None


def lookup(prices, asks) -> list[str | None]:
    """The unit price of each ask as a decimal text, in the order asked. None: AWS gives no single price for it."""
    def one(ask):
        found = _filters(ask)
        price = prices.unit_price(found[0], found[1], top=found[2]) if found else None
        return None if price is None else str(Decimal(str(price)))
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, validate(asks)))
