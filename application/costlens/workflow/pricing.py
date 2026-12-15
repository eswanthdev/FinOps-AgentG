"""Dated AWS Price List evidence for a deliberately bounded set of configurations."""
import json
from datetime import datetime, timezone
from decimal import Decimal
from . import plan_review, storage
from .economics import number


class PriceEvidence:
    def __init__(self, client):
        self.client = client
        self.memo = {}

    def rate(self, service, filters, unit):
        key = storage.digest([service, filters, unit])
        if key in self.memo:
            return self.memo[key]
        prices, token = [], None
        for _ in range(5):
            response = self.client.get_products(ServiceCode=service, FormatVersion="aws_v1", MaxResults=100,
                      Filters=[{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters.items()], **({"NextToken": token} if token else {}))
            for text in response.get("PriceList", []):
                product = json.loads(text)
                for offer in product.get("terms", {}).get("OnDemand", {}).values():
                    for dimension in offer.get("priceDimensions", {}).values():
                        if dimension.get("unit") == unit and dimension.get("beginRange") == "0" and dimension.get("endRange") == "Inf" and "USD" in dimension.get("pricePerUnit", {}):
                            prices.append((number(dimension["pricePerUnit"]["USD"]), offer.get("effectiveDate"), product.get("product", {}).get("sku")))
            token = response.get("NextToken")
            if not token:
                break
        if token or len(prices) != 1 or not prices[0][1]:
            raise ValueError("No unique untiered AWS USD rate matches the supported assumptions.")
        self.memo[key] = prices[0]
        return prices[0]

    def quote(self, kind, values, region):
        if values.get("unavailable_fields"):
            raise ValueError("Unknown or sensitive configuration cannot be priced.")
        components, assumptions = [], []
        attributes = {k: v for k, v in values.items() if k != "tags"}
        def rate(service, filters, unit, quantity=1):
            value, effective, sku = self.rate(service, {"regionCode": region, **filters}, unit)
            components.append(dict(usd=str(value*number(quantity)), rate_usd=str(value), quantity=str(quantity), unit=unit, effective_at=effective, sku=sku))
        if kind == "aws_instance":
            if not values.get("instance_type") or values.get("tenancy", "default") != "default":
                raise ValueError("EC2 preview requires a known instance type and default tenancy.")
            rate("AmazonEC2", {"instanceType": values["instance_type"], "operatingSystem": "Linux", "tenancy": "Shared", "preInstalledSw": "NA", "capacitystatus": "Used", "productFamily": "Compute Instance"}, "Hrs")
            unit = "hour"
            assumptions += ["Linux, shared tenancy, on-demand compute; EC2 root disks, licenses, CPU credits and transfer are excluded."]
        elif kind == "aws_ebs_volume":
            if values.get("type") not in ("gp2", "gp3") or not values.get("size"):
                raise ValueError("EBS preview currently supports known gp2/gp3 size, IOPS and throughput.")
            kind_name = values["type"]
            rate("AmazonEC2", {"volumeApiName": kind_name, "productFamily": "Storage"}, "GB-Mo", values["size"])
            if kind_name == "gp3":
                if "iops" not in values or "throughput" not in values:
                    raise ValueError("gp3 preview requires explicit IOPS and throughput values.")
                if number(values["iops"]) > 3000:
                    rate("AmazonEC2", {"volumeApiName": "gp3", "productFamily": "System Operation"}, "IOPS-Mo", number(values["iops"])-3000)
                if number(values["throughput"]) > 125:
                    rate("AmazonEC2", {"volumeApiName": "gp3", "productFamily": "Provisioned Throughput"}, "GiBps-mo", (number(values["throughput"])-125)/1024)
            unit = "month"
            assumptions += ["Provisioned capacity for a full month; snapshots and transfer are excluded."]
        elif kind == "aws_db_instance":
            engine = {"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}.get(values.get("engine"))
            if not engine or not values.get("instance_class") or type(values.get("multi_az")) is not bool or values.get("storage_type") != "gp2" or not values.get("allocated_storage"):
                raise ValueError("RDS preview supports explicit MySQL/PostgreSQL/MariaDB instance, AZ mode and gp2 storage; other configurations remain unpriced.")
            deployment = "Multi-AZ" if values["multi_az"] else "Single-AZ"
            rate("AmazonRDS", {"instanceType": values["instance_class"], "databaseEngine": engine, "deploymentOption": deployment, "licenseModel": "No license required", "productFamily": "Database Instance"}, "Hrs")
            rate("AmazonRDS", {"databaseEngine": engine, "deploymentOption": deployment, "volumeType": "General Purpose", "productFamily": "Database Storage"}, "GB-Mo", values["allocated_storage"])
            unit = "components"
            assumptions += ["On-demand database instance and provisioned gp2 storage; extended support, backup overage, I/O and transfer are excluded."]
        else:
            raise ValueError("Unsupported pricing configuration.")
        return dict(id=storage.digest([kind, region, attributes, components]), resource_type=kind, region=region,
                    attributes=attributes, as_of=datetime.now(timezone.utc).isoformat(), source="AWS Price List GetProducts", complete_configuration=True,
                    unit=unit, usd=str(sum(Decimal(c["usd"]) for c in components)), components=components, assumptions=assumptions)

    def for_plan(self, plan, region):
        # Only the allowlisted sanitized representation ever reaches the price API.
        sanitized = plan_review.review(plan, region=region, hours="730", rates=[])
        quotes, unavailable, seen = [], [], set()
        for row in sanitized["resources"]:
            for side in ("before", "after"):
                values = row.get(side)
                if values is None:
                    continue
                key = storage.digest([row["resource_type"], values])
                if key in seen:
                    continue
                seen.add(key)
                if len(seen) > 30:
                    unavailable.append("Automatic pricing is limited to 30 distinct configurations.")
                    return quotes, unavailable
                try:
                    quotes.append(self.quote(row["resource_type"], values, region))
                except ValueError as exc:
                    unavailable.append(str(exc))
        return quotes, sorted(set(unavailable))
