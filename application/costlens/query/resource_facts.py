"""What AWS itself shows about one resource: does it exist, how busy was it, who made it, and would another size cope.

Used by recommendation investigations and the questions people ask afterwards. Everything here is read live and read-only, and every
percentage and size that an answer may quote is worked out here, not by the model. CloudWatch keeps its figures for months after a
server is deleted, so a deleted server can still be judged. What could not be read is listed as unknown.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import dependencies as live
from .dependencies import Look

DAYS = 30
SERVER_TYPE = re.compile(r"\b(?:[a-z][a-z0-9-]*\.(?:nano|micro|small|medium|large|\d*xlarge|metal(?:-\w+)?))\b")
DISK_TYPE = re.compile(r"\b(gp2|gp3|io1|io2|st1|sc1|standard)\b")
COMPARE = re.compile(r"|[a-z][a-z0-9-]*\.[a-z0-9-]{2,20}|gp2|gp3|io1|io2|st1|sc1|standard")
# CPU that a burstable server can use all the time, per vCPU (AWS: "Key concepts for burstable performance instances").
BASELINE = {**{f"{f}.{s}": v for f in ("t3", "t3a", "t4g") for s, v in (("nano", 5), ("micro", 10), ("small", 20), ("medium", 20), ("large", 30), ("xlarge", 40), ("2xlarge", 40))},
            "t2.nano": 5, "t2.micro": 10, "t2.small": 20, "t2.medium": 20, "t2.large": 30, "t2.xlarge": 22.5, "t2.2xlarge": 17}
HOURS_A_MONTH = 730
OWNER_TAGS = ("owner", "team", "created-by", "createdby", "contact")


def short_id(resource: str) -> str:
    """The part CloudTrail and CloudWatch know: i-0abc from its ARN, a bucket or function name."""
    return resource.split(":")[-1].split("/")[-1] if resource.startswith("arn:") and not re.search(r":loadbalancer/|:log-group:", resource) else resource


def record_name(resource: str) -> str:
    """The same in the activity records, where a load balancer is app/name/id."""
    return resource.split(":loadbalancer/")[1] if ":loadbalancer/" in resource else short_id(resource)


def _pct(value: float) -> str:
    return f"{value:.1f}%"


def _day(t: datetime) -> str:
    return f"{t.day} {t:%B}"


def _usd(value: Decimal) -> str:
    return f"${value:,.2f}"


def _gb(mib: float) -> str:
    return f"{mib / 1024:g} GB"


def _owner_tag(tags) -> str:
    return next((str(t["Value"])[:120] for key in OWNER_TAGS for t in tags or [] if t["Key"].lower() == key and t.get("Value")), "")


def _types(look: Look, names: list[str]) -> dict:
    found = look.call("ec2", "describe_instance_types", "InstanceTypes", [], "server sizes", InstanceTypes=sorted(set(names))) if names else []
    out = {}
    for t in found or []:
        cards = t.get("NetworkInfo", {}).get("NetworkCards") or [{}]
        out[t["InstanceType"]] = {"name": t["InstanceType"], "vcpus": t["VCpuInfo"]["DefaultVCpus"], "memory_mib": t["MemoryInfo"]["SizeInMiB"],
                                  "architectures": t["ProcessorInfo"]["SupportedArchitectures"], "burstable": bool(t.get("BurstablePerformanceSupported")), "baseline": BASELINE.get(t["InstanceType"]),
                                  "network_gbps": cards[0].get("BaselineBandwidthInGbps"), "disk_mbps": (t.get("EbsInfo", {}).get("EbsOptimizedInfo") or {}).get("BaselineThroughputInMBps")}
    return out


def _memory(look: Look, instance_id: str) -> list | None:
    """Memory in use, in percent per hour. Only the CloudWatch agent inside the server can report it. None when it does not."""
    for space, names in (("CWAgent", ("mem_used_percent", "Memory % Committed Bytes In Use")),):
        listed = look.call("cloudwatch", "list_metrics", "Metrics", [], "memory figures", Namespace=space, Dimensions=[{"Name": "InstanceId", "Value": instance_id}]) or []
        hit = next((m for m in listed if m["MetricName"] in names), None)
        if hit:
            dims = {d["Name"]: d["Value"] for d in hit["Dimensions"]}
            return look.metrics(("mem", space, hit["MetricName"], dims, "Maximum"))["mem"] or None
    return None


def _load(look: Look, instance_id: str) -> dict:
    """How busy the server was, hour by hour."""
    d = {"InstanceId": instance_id}
    names = (("avg", "CPUUtilization", "Average"), ("top", "CPUUtilization", "Maximum"), ("credits", "CPUCreditBalance", "Minimum"), ("extra", "CPUSurplusCreditsCharged", "Sum"), ("in", "NetworkIn", "Sum"),
             ("out", "NetworkOut", "Sum"), ("read", "EBSReadBytes", "Sum"), ("write", "EBSWriteBytes", "Sum"), ("failed", "StatusCheckFailed", "Maximum"))
    return look.metrics(*[(label, "AWS/EC2", name, d, stat) for label, name, stat in names])


def _by_hour(*series) -> list[float]:
    total = {}
    for s in series:
        for t, v in s or []:
            total[t] = total.get(t, 0) + v
    return list(total.values())


def _busy(load: dict, memory: list | None) -> dict:
    """The load in words, and per day for a chart."""
    average, top = load["avg"] or [], load["top"] or []
    if not average:
        return {"known": False, "text": "CloudWatch has no processor readings for it in the last 30 days."}
    days = {}
    for t, v in average:
        days.setdefault(t.astimezone(timezone.utc).date().isoformat(), [[], 0])[0].append(v)
    for t, v in top:
        key = t.astimezone(timezone.utc).date().isoformat()
        if key in days:
            days[key][1] = max(days[key][1], v)
    peaks = sorted(v for _, v in top)
    moment = max(top, key=lambda p: p[1])
    out = {"known": True, "measured_from": min(t for t, _ in average).strftime("%d %B %Y"), "measured_to": max(t for t, _ in average).strftime("%d %B %Y, %H:00 UTC"), "hours_measured": len(average),
           "cpu_average": _pct(sum(v for _, v in average) / len(average)), "cpu_busiest_hour_average": _pct(max(v for _, v in average)),
           "cpu_busiest_5_minutes": f"{_pct(moment[1])} on {_day(moment[0])}", "cpu_normal_peak": f"{_pct(peaks[int(len(peaks) * .95)] if len(peaks) > 1 else peaks[0])} (95 of 100 hours stayed below this)",
           "daily_cpu": [[k, round(sum(v[0]) / len(v[0]), 1), round(v[1], 1)] for k, v in sorted(days.items())]}
    if load["credits"]:
        low = min(v for _, v in load["credits"])
        out["cpu_credits"] = f"The saved-up CPU credits never fell below {low:,.0f}." + (" It used extra credits that AWS charges for." if sum(v for _, v in load["extra"] or []) > 0 else " It never had to pay for extra credits.")
    network, disk = _by_hour(load["in"], load["out"]), _by_hour(load["read"], load["write"])
    if network:
        out["network"] = f"{live._size(sum(network) / len(network) * 24)} a day; the busiest hour moved {live._size(max(network))}."
    if disk:
        out["disk"] = f"The busiest hour read and wrote {live._size(max(disk))}."
    if load["failed"]:
        bad = sum(v > 0 for _, v in load["failed"])
        out["health"] = "All AWS health checks passed." if not bad else f"AWS health checks failed in {bad} hours."
    out["memory"] = f"Memory in use: highest {_pct(max(v for _, v in memory))}." if memory else "Not measured. AWS sees memory only when the CloudWatch agent runs on the server, and it does not."
    return out


def compare(now: dict, new: dict, load: dict, memory: list | None) -> dict:
    """Would the observed load fit on another server size? Assumes one new vCPU does the work of one old vCPU."""
    checks, worst = [], "fits"

    def add(what, result, text):
        nonlocal worst
        checks.append({"what": what, "result": result, "text": text})
        order = ("fits", "check", "too small")
        worst = max(worst, result, key=order.index)
    ratio = now["vcpus"] / new["vcpus"]
    average, top = [v * ratio for _, v in load["avg"] or []], [v * ratio for _, v in load["top"] or []]
    if average:
        mean, peak, limit = sum(average) / len(average), max(top or average), new["baseline"] if new["burstable"] else None
        hours = sum(v > 90 for v in top)
        if limit:
            above = sum(v > limit for v in average)
            result = "too small" if mean > limit else "check" if mean > limit * .8 else "fits"
            add("Processor, all day", result, f"The load would be {_pct(mean)} on average. {new['name']} can run at {_pct(limit)} all the time, and higher for short periods. The load was above that level in {above} of {len(average)} hours.")
        else:
            add("Processor, all day", "too small" if mean > 80 else "check" if mean > 60 else "fits", f"The load would be {_pct(mean)} on average.")
        add("Processor, busiest moment", "too small" if hours > 5 else "check" if peak > 90 else "fits", f"The busiest 5 minutes would reach {_pct(min(peak, 100))}." + (f" It would be at its limit in {hours} of {len(top)} hours." if hours else ""))
    else:
        add("Processor", "check", "There are no processor readings, so this cannot be judged.")
    sizes = f"{_gb(now['memory_mib'])} now, {_gb(new['memory_mib'])} after."
    if memory:
        use = max(v for _, v in memory) * now["memory_mib"] / new["memory_mib"]
        add("Memory", "too small" if use > 95 else "check" if use > 80 else "fits", f"{sizes} The highest use would fill {_pct(use)} of it.")
    elif new["memory_mib"] >= now["memory_mib"]:
        add("Memory", "fits", f"{sizes} It is not less, so memory does not get tighter.")
    else:
        add("Memory", "check", f"{sizes} Memory use is not measured, so nobody knows yet if the smaller amount is enough.")
    moved, disk = _by_hour(load["in"], load["out"]), _by_hour(load["read"], load["write"])
    if moved and new["network_gbps"]:
        rate = max(moved) * 8 / 3600 / 1e9
        add("Network", "too small" if rate > new["network_gbps"] else "check" if rate > new["network_gbps"] * .7 else "fits", f"The busiest hour used {rate * 1000:.2f} Mbit/s on average; {new['name']} has {new['network_gbps'] * 1000:g} Mbit/s all the time.")
    if disk and new["disk_mbps"]:
        rate = max(disk) / 3600 / 1e6
        add("Disk speed", "too small" if rate > new["disk_mbps"] else "check" if rate > new["disk_mbps"] * .7 else "fits", f"The busiest hour used {rate:.2f} MB/s on average; {new['name']} allows {new['disk_mbps']:g} MB/s all the time.")
    other_chip = not set(now["architectures"]) & set(new["architectures"])
    words = {"fits": f"The measured load fits on {new['name']}.", "check": f"{new['name']} may be enough, but one point has to be checked first.", "too small": f"{new['name']} is too small for the measured load."}
    return {"from": now["name"], "to": new["name"], "result": worst, "summary": words[worst], "checks": checks, "same_vcpus": now["vcpus"] == new["vcpus"],
            "other_processor": f"{now['name']} uses an Intel or AMD processor ({'/'.join(now['architectures'])}) and {new['name']} an ARM one ({'/'.join(new['architectures'])}). A copy of the disk does not start on it: the server needs an ARM image, and every program on it an ARM version."
            if other_chip and "arm64" in new["architectures"] else "The processor family changes back from ARM, so the server needs an x86 image." if other_chip else "Both use the same kind of processor, so programs and images keep working.",
            "assumption": "One new vCPU is counted as one old vCPU. Graviton is often faster per vCPU, but only a test with the real program shows it."}


def server(look: Look, billed, compare_to: str, price=None) -> dict:
    instance_id = short_id(look.resource)
    try:
        i = live._server(look, instance_id, "")
    except LookupError:
        i = None
    state = i["State"]["Name"] if i else "deleted"
    exists = state not in ("deleted", "terminated", "shutting-down")
    last = billed() if billed and not exists else {}  # a deleted server: its last size is in the bill
    kind = (i or {}).get("InstanceType") or last.get("type", "")
    load, memory = _load(look, instance_id), _memory(look, instance_id)
    out = {"kind": "server", "exists": exists, "state": state if exists else "deleted", "type": kind or "not known", "load": _busy(load, memory)}
    if last.get("until"):
        out["bill_ends"] = last["until"]
    if i:
        out.update(name=live._tag(i.get("Tags")) or instance_id, owner=_owner_tag(i.get("Tags")), platform=i.get("PlatformDetails") or "Linux", architecture=i.get("Architecture", ""), started=i["LaunchTime"].strftime("%d %B %Y, %H:%M UTC"))
    if exists:
        served = live._served(look, i)
        live._owner(look, i.get("Tags"))
        out["uses"] = [*look.facts, f"Traffic comes to it from {', '.join(served)}." if served else "No load balancer sends traffic to it."]
        out["how_to_change"] = look.steps + ["The server has to be stopped for a few minutes to change its size."]
    types = _types(look, [t for t in (kind, compare_to) if SERVER_TYPE.fullmatch(t or "")])
    if kind in types:
        t = types[kind]
        out["size"] = f"{t['vcpus']} vCPU, {_gb(t['memory_mib'])} memory"
        if t["burstable"] and t["baseline"]:
            out["size"] += f", can run at {_pct(t['baseline'])} processor load all the time"
    if compare_to and compare_to != kind:
        if kind in types and compare_to in types:
            out["comparison"] = compare(types[kind], types[compare_to], load, memory)
            prices = [price(t) if price else None for t in (kind, compare_to)]
            if all(prices):
                out["comparison"]["list_price_a_month"] = f"{_usd(prices[0] * HOURS_A_MONTH)} now, {_usd(prices[1] * HOURS_A_MONTH)} after, for a Linux server that runs all month, without the disk."
        else:
            look.unknown.append(f"The size {compare_to} is not offered in {look.region}, or the present size is not known.")
    return out


def disk(look: Look, compare_to: str) -> dict:
    volume_id = short_id(look.resource)
    try:
        v = (look.call("ec2", "describe_volumes", "Volumes", [], VolumeIds=[volume_id]) or [None])[0]
    except LookupError:
        v = None
    d = {"VolumeId": volume_id}
    m = look.metrics(("ro", "AWS/EBS", "VolumeReadOps", d, "Sum"), ("wo", "AWS/EBS", "VolumeWriteOps", d, "Sum"), ("rb", "AWS/EBS", "VolumeReadBytes", d, "Sum"), ("wb", "AWS/EBS", "VolumeWriteBytes", d, "Sum"))
    ops, moved = _by_hour(m["ro"], m["wo"]), _by_hour(m["rb"], m["wb"])
    out = {"kind": "disk", "exists": bool(v), "state": v["State"] if v else "deleted"}
    if ops:
        out["load"] = {"known": True, "hours_measured": len(ops), "operations": f"{max(ops) / 3600:,.1f} a second in the busiest hour", "speed": f"{max(moved or [0]) / 3600 / 1e6:,.2f} MB/s in the busiest hour"}
    else:
        out["load"] = {"known": False, "text": "Nothing read or wrote it in the last 30 days." if m["ro"] is not None else "Its use could not be read."}
    if v:
        out.update(name=live._tag(v.get("Tags")) or volume_id, owner=_owner_tag(v.get("Tags")), type=f"{v['Size']} GB {v['VolumeType']}", created=v["CreateTime"].strftime("%d %B %Y"), size=f"{v.get('Iops') or 'no fixed'} operations a second" + (f", {v['Throughput']} MB/s" if v.get("Throughput") else ""))
        live._owner(look, v.get("Tags"))
        server_id = v["Attachments"][0]["InstanceId"] if v["Attachments"] else ""
        out["uses"] = [*look.facts, f"It is attached to the server {server_id}." if server_id else "It is attached to no server."]
        out["how_to_change"] = look.steps + ["The type can be changed while the server runs."]
        if compare_to == "gp3" and v["VolumeType"] != "gp3" and ops:
            rate, speed = max(ops) / 3600, max(moved or [0]) / 3600 / 1e6
            fits = rate <= 3000 and speed <= 125
            out["comparison"] = {"from": v["VolumeType"], "to": "gp3", "result": "fits" if fits else "check", "summary": "The measured use fits in what gp3 includes." if fits else "The busiest hour needs more than gp3 includes, so add operations or speed.",
                                 "checks": [{"what": "Operations", "result": "fits" if rate <= 3000 else "check", "text": f"{rate:,.1f} a second in the busiest hour; gp3 includes 3,000."},
                                            {"what": "Speed", "result": "fits" if speed <= 125 else "check", "text": f"{speed:,.2f} MB/s in the busiest hour; gp3 includes 125 MB/s."}]}
    return out


def read(clients, account: str, region: str, resource: str, *, billed=None, compare_to="", price=None, now=None) -> dict:
    """Live facts of one resource. Servers and disks get their load and a size comparison; other types the checks of the What-if page."""
    if not isinstance(compare_to, str) or not COMPARE.fullmatch(compare_to):
        raise ValueError("compare_to must be a server size such as t4g.small, a disk type such as gp3, or empty")
    name = short_id(resource)
    if re.match(r"(i|vol)-", name):
        look = Look(clients, {"account": account, "region": region, "resource": name}, "type", now=now, days=DAYS)
        out = server(look, billed, compare_to, price) if name.startswith("i-") else disk(look, compare_to)
        return {"status": "ok", "resource": name, **out, "not_known": list(dict.fromkeys(look.unknown))}
    code = "AmazonS3" if resource.startswith("arn:aws:s3:::") else ""
    found = live.check(clients, {"id": resource, "name": name, "resource": resource, "account": account, "region": region, "code": code}, "delete")
    gone = found["verdict"] == "gone"
    return {"status": "ok", "resource": name, "kind": "other", "exists": None if found["verdict"] == "unknown" else not gone, "state": "deleted" if gone else "", "if_it_were_deleted": found["headline"],
            "uses": found["facts"], "how_to_change": found["steps"], "connected_to": [f"{n['kind']}: {n['name']}" + (f" ({n['state']})" if n["state"] else "") for n in found["chain"]], "not_known": found["unknown"]}


_SETTING_UP = ("CreateTags", "CreateSnapshot", "CreateSnapshots", "RegisterTargets", "CreateImage", "DeleteTags", "CreateNetworkInterfacePermission")


def history(found: dict, name: str) -> dict:
    """Who made it, who deleted it and who changed it last, from the CloudTrail records."""
    from . import audit
    name = name.lower()
    events = sorted((e for e in found["events"] if name in e["ids"] and e["name"] not in _SETTING_UP and not e["failed"]), key=lambda e: e["time"])
    stacks = sorted(found["stacks"], key=lambda e: e["time"])

    def told(e):
        parent = next((s for s in reversed(stacks) if e["how"] == "CloudFormation" and s["account"] == e["account"] and s["region"] == e["region"] and timedelta(0) <= audit._time(e["time"]) - audit._time(s["time"]) <= timedelta(minutes=60)), None)
        how = f", as part of the CloudFormation stack {parent['what'][0]}" if parent and parent["what"] else f", through {e['how']}" if e["how"] != "the AWS API" else ""
        return f"{e['who']} on {audit.when(e['time'])}{how}"
    made = next((e for e in events if re.match(audit.KINDS["created"], e["name"])), None)
    ended = next((e for e in reversed(events) if re.match(r"(Delete|Terminate)", e["name"])), None)
    out = {"created_by": told(made) if made else "Not in the records. They go back 90 days before 16 December 2026 for the main account, and to 16 December 2026 for the others.",
           "changes": [f"{audit.when(e['time'])}: {e['who']} {audit.words(e)}" for e in events[-8:] if e is not made]}
    if ended:
        out["deleted_by"] = told(ended)
    if "the root user" in out["created_by"] + out.get("deleted_by", ""):
        out["note"] = "The root user is a shared login, so the records cannot show which person used it."
    return out

