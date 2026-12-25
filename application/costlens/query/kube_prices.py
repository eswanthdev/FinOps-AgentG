"""List prices for Kubernetes nodes, for a cluster whose cloud bill is not in CostLens (a customer who comes only for Kubernetes).

Each node type is priced at its public on-demand price for Linux in its region, in US dollars: the AWS price list, the Google Cloud
catalog CostLens keeps (gcp/prices/compute.json), or the Azure retail price list. A list price is not the customer's price: it is
before every discount, commitment and Spot, and the page says so beside each amount. A node type no list gives one price for is not
priced. When the cloud bill is connected, its cost replaces every list price.
"""
from __future__ import annotations

import threading
import time
from decimal import Decimal

HOURS_A_MONTH = Decimal(730)
CACHE_SECONDS = 6 * 3600
_CACHE: dict = {}
_LOCK = threading.Lock()


def _ask(cloud: str, size: str, region: str) -> dict | None:
    if not size or not region:
        return None
    return {"aws": {"what": "ec2", "region": region, "size": size}, "gcp": {"what": "gcp_vm", "region": region, "size": size},
            "azure": {"what": "azure_vm", "region": region.lower(), "size": size}}.get(cloud)


def _lookup(cloud: str, asks: list[dict]) -> list[str | None]:
    from .. import cloud_app
    if cloud == "aws":
        return cloud_app.code_prices(asks) if cloud_app.enabled() else [None] * len(asks)
    if cloud == "gcp":
        from ..ingest import gcp_prices
        return gcp_prices.prices(asks)
    from . import azure_prices
    return azure_prices.prices(asks)


def hourly(cloud: str, nodes: list[dict], lookup=None) -> dict:
    """{(instance type, region): Decimal per hour, in US dollars} for the server nodes asked, None where no single price is found."""
    wanted = {(n.get("instance_type") or "", n.get("region") or "") for n in nodes}
    wanted = {k for k in wanted if _ask(cloud, *k)}
    now, out, missing = time.monotonic(), {}, []
    with _LOCK:
        for k in wanted:
            hit = _CACHE.get((cloud, *k))
            if hit and hit[0] > now:
                out[k] = hit[1]
            else:
                missing.append(k)
    if missing:
        try:
            found = (lookup or _lookup)(cloud, [_ask(cloud, *k) for k in missing])
        except Exception:  # noqa: BLE001 - the price list did not answer: these nodes are not priced
            found = [None] * len(missing)
        with _LOCK:
            for k, price in zip(missing, found):
                value = Decimal(price) if price else None
                _CACHE[(cloud, *k)] = (now + CACHE_SECONDS, value)
                out[k] = value
    return out


def monthly_nanos(price: Decimal | None) -> int | None:
    """A month of one node at this hourly list price, in nano-dollars."""
    return None if price is None else int((price * HOURS_A_MONTH * 10**9).to_integral_value())
