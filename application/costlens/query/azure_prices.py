"""Azure list prices for resources that exist only as code, from the public Azure retail price list (prices.azure.com).

In US dollars, like the AWS list prices of the code check, so a pull request that has both never adds two currencies. Pay-as-you-go
retail prices, before discounts, reservations and savings plans. No sign-in is needed and nothing is sent but the filter. A price that
is not found is None, so the resource is shown as not priced, never as free.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from decimal import Decimal

URL = "https://prices.azure.com/api/retail/prices"
REGION = re.compile(r"[a-z0-9]{2,40}")
SIZE = re.compile(r"[A-Za-z0-9_. -]{1,60}")
MAX_ASKS, MAX_PAGES, TIMEOUT = 40, 3, 10
_CACHE: dict = {}
_CACHE_SECONDS = 6 * 3600
# The managed disk tier of a size: the smallest tier that holds it (GiB)
TIERS = [(4, "1"), (8, "2"), (16, "3"), (32, "4"), (64, "6"), (128, "10"), (256, "15"), (512, "20"), (1024, "30"), (2048, "40"), (4096, "50"),
         (8192, "60"), (16384, "70"), (32767, "80")]
DISK_LETTER = {"premium_lrs": "P", "premium_zrs": "P", "standardssd_lrs": "E", "standardssd_zrs": "E", "standard_lrs": "S"}


def disk_tier(sku: str, size_gb: int) -> str | None:
    """'P10 LRS' for a 128 GiB Premium_LRS disk; None for a type or size that has no fixed tier (Ultra, Premium v2)."""
    letter = DISK_LETTER.get(str(sku).lower())
    if not letter or not isinstance(size_gb, int) or size_gb <= 0:
        return None
    tiers = [(top, n) for top, n in TIERS if letter != "S" or int(n) >= 4]  # Standard HDD tiers start at S4 (32 GiB)
    number = next((n for top, n in tiers if size_gb <= top), None)
    redundancy = "ZRS" if str(sku).lower().endswith("zrs") else "LRS"
    return f"{letter}{number} {redundancy}" if number else None


# The bill writes billing locations (IN Central, kept as incentral); the price list wants the region (centralindia).
BILLING = {"incentral": "centralindia", "insouth": "southindia", "inwest": "westindia", "useast": "eastus", "useast2": "eastus2", "uswest": "westus", "uswest2": "westus2",
           "uswest3": "westus3", "uscentral": "centralus", "usnorthcentral": "northcentralus", "ussouthcentral": "southcentralus", "euwest": "westeurope",
           "eunorth": "northeurope", "uksouth": "uksouth", "ukwest": "ukwest", "frcentral": "francecentral", "decentral": "germanywestcentral",
           "apsoutheast": "southeastasia", "apeast": "eastasia", "jaeast": "japaneast", "jawest": "japanwest", "aueast": "australiaeast",
           "ausoutheast": "australiasoutheast", "cacentral": "canadacentral", "brsouth": "brazilsouth", "krcentral": "koreacentral", "aenorth": "uaenorth"}


def region(location: str) -> str:
    """The price list's region for a location as the bill or the resource list writes it."""
    return BILLING.get(str(location or "").lower(), str(location or "").lower())


def what_if_asks(wanted: list[dict]) -> list[dict | None]:
    """What-if price keys (service, usage_type = the bill's meter, operation = the meter's detail, region) as price asks, or None."""
    out = []
    for w in wanted:
        meter, detail, where = str(w.get("usage_type") or ""), str(w.get("operation") or "").lower(), region(w.get("region"))
        if w.get("service") == "Azure App Service":
            out.append({"what": "azure_plan", "region": where, "size": re.sub(r" App$", "", meter), "os": "linux" if "linux" in detail else "windows"})
        elif w.get("service") == "Virtual Machines" and re.fullmatch(r"[A-Z]+\d+[a-z]*( v\d+)?", meter):
            out.append({"what": "azure_vm", "region": where, "size": "Standard_" + meter.replace(" ", "_"), "os": "windows" if "windows" in detail else "linux"})
        else:
            out.append(None)
    return out


def _filter(ask: dict) -> str | None:
    region, size = ask.get("region"), ask.get("size")
    if not isinstance(region, str) or not REGION.fullmatch(region) or not isinstance(size, str) or not SIZE.fullmatch(size):
        return None
    q = lambda v: v.replace("'", "''")  # noqa: E731
    base = f"armRegionName eq '{region}' and priceType eq 'Consumption'"
    what = ask.get("what")
    if what == "azure_vm":
        return f"serviceName eq 'Virtual Machines' and armSkuName eq '{q(size)}' and {base}"
    if what == "azure_disk":
        return f"serviceName eq 'Storage' and skuName eq '{q(size)}' and {base}"
    if what == "azure_plan":
        plan = re.sub(r"^([A-Za-z]+\d+)(v\d|mv\d)$", r"\1 \2", size)  # P1v3 is written P1 v3 in the price list
        return f"serviceName eq 'Azure App Service' and skuName eq '{q(plan)}' and {base}"
    if what == "azure_ip":
        return f"serviceName eq 'Virtual Network' and productName eq 'IP Addresses' and {base}"
    if what == "azure_registry":
        return f"serviceName eq 'Container Registry' and skuName eq '{q(size)}' and {base}"
    return None


def _pick(ask: dict, items: list[dict]) -> Decimal | None:
    """The one price that fits: per hour (or per month for a disk tier, per day for a registry), pay-as-you-go, not Spot."""
    what, size = ask["what"], ask["size"]
    fits = []
    for i in items:
        sku, product, meter, unit = (str(i.get(k) or "") for k in ("skuName", "productName", "meterName", "unitOfMeasure"))
        if "spot" in sku.lower() or "low priority" in sku.lower() or i.get("type") not in (None, "Consumption"):
            continue
        if what == "azure_vm" and unit == "1 Hour" and ("windows" in product.lower()) == (ask.get("os") == "windows"):
            fits.append(i)
        elif what == "azure_disk" and unit == "1/Month" and meter.lower() == f"{size.lower()} disk":
            fits.append(i)
        elif what == "azure_plan" and unit == "1 Hour" and ("linux" in product.lower()) == (ask.get("os") == "linux"):
            fits.append(i)
        elif what == "azure_ip" and unit == "1 Hour" and meter.lower() == f"{size.lower()} ipv4 static public ip":
            fits.append(i)
        elif what == "azure_registry" and unit == "1/Day" and meter.lower() == f"{size.lower()} registry unit":
            fits.append(i)
    prices = {Decimal(str(i["retailPrice"])) for i in fits if isinstance(i.get("retailPrice"), (int, float))}
    if len(prices) != 1:
        return None  # none, or several that do not agree: not priced rather than guessed
    return prices.pop()


def _get(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=TIMEOUT) as response:  # noqa: S310 - fixed public price list
        return json.loads(response.read())


def prices(asks: list[dict], get=None) -> list[str | None]:
    """One unit price as decimal text, or None, per ask: per hour for machines, plans and addresses, per month for a disk tier
    (the code check counts 1 unit a month), per day for a registry."""
    get = get or _get
    out = []
    for ask in asks[:MAX_ASKS]:
        flt = _filter(ask)
        key = json.dumps(ask, sort_keys=True)
        hit = _CACHE.get(key)
        if hit and time.monotonic() - hit[0] < _CACHE_SECONDS:
            out.append(hit[1])
            continue
        found = None
        if flt:
            url, items = f"{URL}?{urllib.parse.urlencode({'currencyCode': 'USD', '$filter': flt})}", []
            try:
                for _ in range(MAX_PAGES):
                    page = get(url)
                    items += page.get("Items") or []
                    url = page.get("NextPageLink")
                    if not url or not str(url).startswith(URL):
                        break
                price = _pick(ask, items)
                found = str(price) if price is not None else None
            except Exception:  # noqa: BLE001 - the price list did not answer: not priced
                found = None
            _CACHE[key] = (time.monotonic(), found)
        out.append(found)
    return out + [None] * (len(asks) - len(out))
