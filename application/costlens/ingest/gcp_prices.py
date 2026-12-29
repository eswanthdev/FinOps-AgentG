"""Google Cloud list prices for the pull-request check: Compute Engine's vCPU, memory, disk and static address prices, in US dollars.

Read once a day by the jobs function, as costlens-reader, from Google's public price catalogue (Cloud Billing Catalog API), for the
regions the project uses and a few common ones, and kept in the lake (gcp/prices/compute.json). The web function reads only that
file, so it never needs a Google identity for prices. Only on-demand prices are kept: committed use and Spot prices are left out, like
the AWS and Azure list prices the check uses. Resource-based commitment prices for vCPU and memory (1 and 3 years) are kept apart, for
the Purchase Analyzer: their share of the on-demand price is the commitment's discount. Nothing is written to Google.
"""
from __future__ import annotations

import json
import os
import re
import time
from decimal import Decimal

from .gcp_export import config, connect

KEY = "gcp/prices/compute.json"
CATALOG = "https://cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus"  # Compute Engine
COMMON = ("us-central1", "us-east1", "europe-west1", "asia-south1", "asia-southeast1")
MAX_PAGES, REFRESH_SECONDS, VERSION = 60, 23 * 3600, 3  # a new VERSION reads the catalogue again at the next run
# what a SKU is, from its description: (kind, series or disk type), on demand only
CORE = re.compile(r"^(?P<series>[A-Z][0-9A-Z]*) (?:Predefined |AMD |Arm |Intel )?Instance Core running in ", re.I)
RAM = re.compile(r"^(?P<series>[A-Z][0-9A-Z]*) (?:Predefined |AMD |Arm |Intel )?Instance Ram running in ", re.I)
# some regions' SKUs end "in <city>", others (us-central1) end with the name alone
DISKS = (("pd-balanced", re.compile(r"^Balanced PD Capacity( in |$)", re.I)), ("pd-ssd", re.compile(r"^SSD backed PD Capacity( in |$)", re.I)),
         ("pd-standard", re.compile(r"^Storage PD Capacity( in |$)", re.I)))
ADDRESS = re.compile(r"^Static Ip Charge( in |$)", re.I)
# "Commitment v1: E2 Cpu in Americas for 1 Year"; N1's commitments name no series: "Commitment v1: Cpu in Americas for 3 Year"
COMMIT = re.compile(r"^Commitment v\d+: (?:(?P<series>[A-Z][0-9A-Z]*) )?(?:AMD |Arm |Intel )?(?P<kind>Cpu|Ram) in ", re.I)
TERMS = {"Commit1Yr": "1", "Commit3Yr": "3"}


def _unit_price(sku: dict) -> Decimal | None:
    """The first tier's price per unit (hour, GiB-hour, GiB-month) of a SKU's latest pricing, in its currency."""
    info = (sku.get("pricingInfo") or [{}])[0].get("pricingExpression") or {}
    tiers = info.get("tieredRates") or []
    rate = next((t for t in reversed(tiers) if t.get("unitPrice")), None)
    if rate is None:
        return None
    money = rate["unitPrice"]
    found = Decimal(str(money.get("units") or 0)) + Decimal(int(money.get("nanos") or 0)).scaleb(-9)
    return found.normalize() if found else Decimal(0)


def unit_of(sku: dict) -> str:
    return str((((sku.get("pricingInfo") or [{}])[0].get("pricingExpression") or {}).get("usageUnit")) or "")


def pick(skus: list[dict], regions: set[str], out: dict | None = None) -> dict:
    """{region: {"core": {series: $/hour}, "ram": {series: $/GiB-hour}, "disk": {type: $/GiB-month}, "address": $/hour}}. out: add to it."""
    out = {} if out is None else out
    for sku in skus:
        category = sku.get("category") or {}
        text = str(sku.get("description") or "")
        commit = COMMIT.match(text) if category.get("usageType") in TERMS else None
        if category.get("usageType") != "OnDemand" and not commit:
            continue
        price = _unit_price(sku)
        if price is None:
            continue
        for region in sku.get("serviceRegions") or []:
            if region not in regions:
                continue
            place = out.setdefault(region, {"core": {}, "ram": {}, "disk": {}, "address": None})
            if commit:
                kind = "core" if commit["kind"].lower() == "cpu" else "ram"
                if (kind == "core" and unit_of(sku) == "h") or (kind == "ram" and unit_of(sku) in ("GiBy.h", "GBy.h")):
                    held = place.setdefault("commit", {}).setdefault(TERMS[category["usageType"]], {"core": {}, "ram": {}})
                    held[kind].setdefault((commit["series"] or "N1").upper(), str(price))
                continue
            core, ram = CORE.match(text), RAM.match(text)
            if core and "Sole Tenancy" not in text and "Custom" not in text and unit_of(sku) == "h":
                place["core"].setdefault(core["series"].upper(), str(price))
            elif ram and "Sole Tenancy" not in text and "Custom" not in text and unit_of(sku) in ("GiBy.h", "GBy.h"):
                place["ram"].setdefault(ram["series"].upper(), str(price))
            elif ADDRESS.match(text) and unit_of(sku) == "h":
                place["address"] = place["address"] or str(price)
            else:
                for name, pattern in DISKS:
                    if pattern.match(text) and unit_of(sku) in ("GiBy.mo", "GBy.mo"):
                        place["disk"].setdefault(name, str(price))
    return out


def run(s3=None, google=None, now=time.time) -> dict:
    """The daily step: read the catalogue for the regions in use, keep the prices. Skipped when the file is less than a day old."""
    import boto3
    settings = config()
    s3 = s3 or boto3.client("s3")
    owner = os.environ["COSTLENS_ACCOUNT"]
    names = None  # Google's SKU names, kept in the same file by sku_names: carried over when the prices are read again
    try:
        held = s3.get_object(Bucket=settings["bucket"], Key=KEY, ExpectedBucketOwner=owner)
        doc = json.loads(held["Body"].read())
        names = doc.get("sku_names")
        if _age(doc.get("read_at"), now()) < REFRESH_SECONDS and doc.get("version") == VERSION:
            return {"skipped": "read less than a day ago"}
    except Exception:  # noqa: BLE001 - not there yet
        pass
    regions = set(COMMON)
    try:
        inventory = json.loads(s3.get_object(Bucket=settings["bucket"], Key="gcp/resources/inventory.json", ExpectedBucketOwner=owner)["Body"].read())
        for r in inventory.get("resources") or []:
            place = str(r.get("location") or "")
            if re.fullmatch(r"[a-z]+-[a-z]+\d{1,2}(-[a-z])?", place):
                regions.add(place.rsplit("-", 1)[0] if re.fullmatch(r".*\d-[a-z]", place) else place)
    except Exception:  # noqa: BLE001 - the common regions are still priced
        pass
    google = google or connect(settings)
    found, read, token = {}, 0, None
    for _ in range(MAX_PAGES):  # each page is picked over and dropped: the whole catalogue is never held at once
        page = google.get(CATALOG, currencyCode="USD", pageSize=5000, pageToken=token)
        read += len(page.get("skus") or [])
        pick(page.get("skus") or [], regions, found)
        token = page.get("nextPageToken")
        if not token:
            break
    s3.put_object(Bucket=settings["bucket"], Key=KEY, ExpectedBucketOwner=owner, ContentType="application/json", ServerSideEncryption="AES256",
                  Body=json.dumps({"version": VERSION, "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now())), "currency": "USD", "regions": found,
                                   **({"sku_names": names} if names else {})}, sort_keys=True).encode())
    return {"skus": read, "regions": sorted(found)}


# ------------------------------------------------------------------ Google's SKU names, for the bill checks
# A bill check names what it looks for in the billing export by service and SKU (gcp_optimize.sku_check). Google's own names for them
# are in the same public catalogue, so once a day the jobs function reads the SKUs of the services the checks name and keeps, in the
# prices file (under "sku_names"), how many SKUs each check's words match and, for words that match none, the SKU names that come
# closest (owner's decision, 30 December 2026). Names and units only, never prices; nothing is written to Google.
SERVICES = "https://cloudbilling.googleapis.com/v1/services"
SKUS_VERSION, MAX_SERVICES, SERVICE_PAGES, SMALL, NEAR, EXAMPLES, BUDGET_SECONDS = 1, 80, 5, 300, 40, 3, 240
_PLACE = re.compile(r"\s+(?:running )?(?:in|from) [A-Z(].*$")  # "... running in Virginia", "... from Americas to EMEA": one name for every place


def _like(pattern: str):
    """A SQL LIKE pattern of a bill check as a test of the whole text."""
    return re.compile(".*".join(map(re.escape, pattern.split("%"))), re.S)


def _age(stamp, now) -> float:
    try:
        import calendar
        return now - calendar.timegm(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return float("inf")


def sku_names(s3=None, google=None, now=time.time, checks=None) -> dict:
    """The daily step: for each bill check, how many of Google's SKUs its words match, with the closest names where they match none.
    Skipped when it was read less than a day ago and the checks' words have not changed. Stops starting new services after
    BUDGET_SECONDS and names the ones left; the next run reads only those, so a slow catalogue never holds up the other steps."""
    import boto3
    settings = config()
    s3 = s3 or boto3.client("s3")
    owner = os.environ["COSTLENS_ACCOUNT"]
    if checks is None:
        from ..query.gcp_optimize import sku_checks_on
        checks = {rule: check["skus"] for rule, (_, check) in sku_checks_on().items()}
    asked = sorted({p for patterns in checks.values() for p in patterns})
    try:
        whole = json.loads(s3.get_object(Bucket=settings["bucket"], Key=KEY, ExpectedBucketOwner=owner)["Body"].read())
    except Exception:  # noqa: BLE001 - the prices file is not there yet
        whole = {}
    before = whole.get("sku_names") if isinstance(whole.get("sku_names"), dict) else None
    if before and before.get("version") == SKUS_VERSION and before.get("asked") == asked and _age(before.get("read_at"), now()) < REFRESH_SECONDS:
        if not before.get("not_read"):
            return {"skipped": "read less than a day ago"}
    else:
        before = None  # read everything again; a run that ran out of time is carried on instead
    google = google or connect(settings)
    started = now()
    # a pattern is "<service> | <SKU>"; one with no service part is tried on every service that is read
    part = lambda p: p.split(" | ", 1)[0] if " | " in p else "%"  # noqa: E731
    words = lambda p: set(re.findall(r"[a-z0-9]{3,}", p.split("| ", 1)[-1]))  # noqa: E731
    named = [_like(part(p)) for p in asked if part(p).strip("% ")]
    services, token = {}, None
    for _ in range(SERVICE_PAGES):
        page = google.get(SERVICES, pageSize=5000, pageToken=token)
        for item in page.get("services") or []:
            name, sid = str(item.get("displayName") or ""), str(item.get("serviceId") or "")
            if re.fullmatch(r"[0-9A-F-]{6,40}", sid) and any(test.fullmatch(name.lower()) for test in named):
                services[name] = sid
        token = page.get("nextPageToken")
        if not token:
            break
    tests = [(rule, p, _like(part(p)), _like(p), words(p)) for rule, patterns in sorted(checks.items()) for p in patterns]
    found = {rule: {p: {"matched": 0, "examples": []} for p in patterns} for rule, patterns in checks.items()}
    close = {(rule, p): {} for rule, patterns in checks.items() for p in patterns}  # SKU name -> how many of the pattern's words it has
    read, kept, left = 0, {}, []
    if before:
        kept = {name: v for name, v in (before.get("services") or {}).items() if name in services}
        for rule, patterns in found.items():
            for p in patterns:
                was = ((before.get("rules") or {}).get(rule) or {}).get(p) or {}
                patterns[p] = {"matched": int(was.get("matched") or 0), "examples": list(was.get("examples") or [])[:EXAMPLES]}
                close[(rule, p)] = dict.fromkeys(list(was.get("near") or [])[:NEAR], 1)
    for name in [n for n in sorted(services)[:MAX_SERVICES] if n not in kept]:
        if now() - started > BUDGET_SECONDS and (kept or left):  # the first service of a run is always read, so every run gets further
            left.append(name)
            continue
        mine = [(rule, p, test, has) for rule, p, service, test, has in tests if service.fullmatch(name.lower())]
        names, count, token = set(), 0, None
        for _ in range(MAX_PAGES):
            page = google.get(f"{SERVICES}/{services[name]}/skus", pageSize=5000, pageToken=token)
            for sku in page.get("skus") or []:
                text = str(sku.get("description") or "")[:200]
                if not text:
                    continue
                count += 1
                line, plain = f"{name} | {text}".lower(), f"{_PLACE.sub('', text)} [{unit_of(sku)}]"
                for rule, p, test, has in mine:
                    hit = found[rule][p]
                    if test.fullmatch(line):
                        hit["matched"] += 1
                        if len(hit["examples"]) < EXAMPLES:
                            hit["examples"].append(text)
                    elif not hit["matched"] and len(close[(rule, p)]) < 2000:
                        shared = sum(1 for w in has if w in line)
                        if shared:
                            close[(rule, p)][plain] = shared
                if len(names) <= SMALL:
                    names.add(plain)
            token = page.get("nextPageToken")
            if not token:
                break
        read += count
        kept[name] = {"skus": count, **({"names": sorted(names)} if len(names) <= SMALL else {})}  # a small service's names are kept whole
    for (rule, p), near in close.items():
        if not found[rule][p]["matched"] and near:  # words that match nothing: the names that share most of them, to correct the words by
            found[rule][p]["near"] = [n for n, _ in sorted(near.items(), key=lambda x: (-x[1], x[0]))[:NEAR]]
    unmatched = sorted(rule for rule, patterns in found.items() if not any(h["matched"] for h in patterns.values()))
    whole["sku_names"] = {"version": SKUS_VERSION, "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now())), "asked": asked, "services": kept,
                          "rules": found, "unmatched": unmatched, "not_read": left}
    s3.put_object(Bucket=settings["bucket"], Key=KEY, ExpectedBucketOwner=owner, ContentType="application/json", ServerSideEncryption="AES256",
                  Body=json.dumps(whole, sort_keys=True).encode())
    return {"services": len(kept), "skus": read, "rules": len(found), "unmatched": len(unmatched), "not_read": len(left)}


# ------------------------------------------------------------------ reading the prices (the web function)
_DOC: dict = {}
# memory per vCPU in GiB of a predefined machine type, by series and family (Google's machine type tables)
MEMORY = {"standard": {"N1": 3.75, "default": 4}, "highmem": {"N1": 6.5, "default": 8}, "highcpu": {"N1": 0.9, "N4": 2, "C3": 2, "C3D": 2, "default": 1}}
SHARED = {"e2-micro": (Decimal("0.25"), Decimal(1)), "e2-small": (Decimal("0.5"), Decimal(2)), "e2-medium": (Decimal(1), Decimal(4))}


def shape(machine_type: str) -> tuple[str, Decimal, Decimal] | None:
    """(series, vCPUs, GiB) of a machine type, from its name: e2-standard-4, n2-highmem-8, n2-custom-4-16384, e2-micro. None when unknown."""
    name = str(machine_type or "").lower().rsplit("/", 1)[-1]
    if name in SHARED:
        return ("E2", *SHARED[name])
    custom = re.fullmatch(r"(?:(?P<series>[a-z][0-9a-z]*)-)?custom-(?P<cpu>\d{1,3})-(?P<mb>\d{3,7})(?:-ext)?", name)
    if custom:
        return ((custom["series"] or "n1").upper(), Decimal(int(custom["cpu"])), Decimal(int(custom["mb"])) / 1024)
    found = re.fullmatch(r"(?P<series>[a-z][0-9a-z]*)-(?P<family>standard|highmem|highcpu)-(?P<cpu>\d{1,3})", name)
    if not found:
        return None
    series, cpu = found["series"].upper(), Decimal(int(found["cpu"]))
    per = MEMORY[found["family"]].get(series, MEMORY[found["family"]]["default"])
    return series, cpu, cpu * Decimal(str(per))


def load(s3=None) -> dict | None:
    """The prices file, read again after an hour. None when it is not there."""
    hit = _DOC.get("value")
    if hit is not None and time.time() - hit[0] < 3600:
        return hit[1]
    from ..query.gcp_topology import bucket
    name = bucket()
    found = None
    if name:
        try:
            s3 = s3 or __import__("boto3").client("s3")
            found = json.loads(s3.get_object(Bucket=name, Key=KEY, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])["Body"].read())
        except Exception:  # noqa: BLE001 - not read yet: Google resources are not priced
            found = None
    _DOC["value"] = (time.time(), found)
    return found


def prices(asks: list[dict], doc: dict | None = None) -> list[str | None]:
    """The unit price of each ask, as decimal text, or None. Asks: {"what": "gcp_vm", "region", "size": machine type},
    {"what": "gcp_disk", "region", "size": disk type} a GiB-month, {"what": "gcp_ip", "region"} an hour."""
    doc = doc if doc is not None else load()
    regions = (doc or {}).get("regions") or {}
    out = []
    for ask in asks:
        place = regions.get(str(ask.get("region") or ""))
        price = None
        if place and ask.get("what") == "gcp_vm":
            found = shape(ask.get("size"))
            if found and found[0] in place["core"] and found[0] in place["ram"]:
                price = Decimal(place["core"][found[0]]) * found[1] + Decimal(place["ram"][found[0]]) * found[2]
        elif place and ask.get("what") == "gcp_disk" and ask.get("size") in place["disk"]:
            price = Decimal(place["disk"][ask["size"]])
        elif place and ask.get("what") == "gcp_ip" and place.get("address"):
            price = Decimal(place["address"])
        out.append(None if price is None else str(price.normalize()))
    return out
