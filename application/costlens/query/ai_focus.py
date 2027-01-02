"""Every AI token charge under FOCUS 1.5 column names (owner's decision, 2 January 2027): AWS, Azure, Google Cloud and the providers
bought directly, in one shape, so one AI bill can be read across all of them.

A row is one day of one model and one kind of token at one source. The AI columns are FOCUS 1.5's own: ModelDeveloper, ModelFamily
and ModelId, TokenDirection (Input, Output) and TokenCacheAction (Uncached, Read, Write, Other) inside SkuPriceDetails, with the
tokens in ConsumedQuantity. Amounts stay in each bill's own currency (BillingCurrency) and are never added across currencies.
It is the FOCUS names on CostLens's own reading of each bill, not a conformant FOCUS dataset: BilledCost, the price columns and
PrincipalId are not in it, and charges that are not priced by the token (seats, agent runtimes) are left out and counted apart."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import json

from ..ingest import ai_providers as source
from . import aicost
from .ai_providers import family
from .money_text import money

VERSION = "1.5"
COLUMNS = ("BillingCurrency", "ChargeCategory", "ChargePeriodStart", "ChargePeriodEnd", "ServiceProviderName", "HostProviderName", "ServiceCategory", "ServiceName",
           "SubAccountId", "RegionId", "SkuId", "ConsumedQuantity", "ConsumedUnit", "EffectiveCost", "SkuPriceDetails")
CLOUDS = {"aws": ("Amazon Web Services", "Amazon Bedrock"), "azure": ("Microsoft", "Azure OpenAI and Foundry Models"), "gcp": ("Google Cloud", "Vertex AI")}
# kind of token as each reading names it -> (TokenDirection, TokenCacheAction, counted in tokens)
_KINDS = {"input": ("Input", "Uncached", True), "output": ("Output", None, True), "cacheread": ("Input", "Read", True), "cache_read": ("Input", "Read", True),
          "cachewrite": ("Input", "Write", True), "cache_write": ("Input", "Write", True), "cachestore": ("Input", "Other", False)}


def _row(currency, day, provider, host, service, model, kind, nanos, tokens, sub="", region="", sku=""):
    direction, cache, counted = _KINDS[kind]
    developer, fam = aicost.provider_of(model), family(model)
    details = {"ModelId": model, **({"ModelDeveloper": developer} if developer != "Other providers" else {}), **({"ModelFamily": fam} if fam not in ("Other models", "Not by model") else {}),
               "TokenDirection": direction, **({"TokenCacheAction": cache} if cache else {})}
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    return {"BillingCurrency": currency, "ChargeCategory": "Usage", "ChargePeriodStart": day + "T00:00:00Z", "ChargePeriodEnd": end + "T00:00:00Z",
            "ServiceProviderName": provider, "HostProviderName": host, "ServiceCategory": "AI and Machine Learning", "ServiceName": service, "SubAccountId": sub, "RegionId": region,
            "SkuId": sku, "ConsumedQuantity": tokens if counted else None, "ConsumedUnit": "Tokens" if counted and tokens is not None else None, "nanos": nanos, "SkuPriceDetails": details}


def cloud_rows(facts: dict) -> list[dict]:
    """The token lines of a cloud's AI bill (`aicost` facts), a row for each day."""
    cloud = facts.get("cloud") or "aws"
    line = {"azure": aicost.azure_token_line, "gcp": aicost.gcp_token_line}.get(cloud, aicost.token_line)
    name, service = CLOUDS[cloud]
    rows = []
    for u in facts.get("usage") or []:
        t = line(u["usage"])
        if not t or t["kind"] not in _KINDS:
            continue
        model, per = t["model"] or u.get("model") or "Model", aicost._per_unit(u.get("unit") or "")
        region = aicost.region_of(t["group"][0]) if cloud == "aws" else ""
        for day, cost, amount in u["series"]:
            rows.append(_row(facts.get("currency") or "USD", day, name, name, service, model, t["kind"], cost, int(Decimal(amount) * per),
                             region=region if "-" in region else "", sku=u["usage"]))
    return rows


def provider_rows(conn, days: int, today: date) -> list[dict]:
    """The token lines of the providers bought directly, from their own cost and usage reports. US dollars."""
    end = today + timedelta(days=1)
    span = ((end - timedelta(days=days)).isoformat(), end.isoformat())
    tokens = {(r["provider"], r["day"], r["model"], r["project"], r["kind"]): r["tokens"]
              for r in conn.execute("SELECT provider, day, model, project, kind, tokens FROM ai_provider_usage WHERE day >= ? AND day < ?", span)}
    rows = []
    for r in conn.execute("SELECT provider, day, model, project, kind, nanos FROM ai_provider_costs WHERE day >= ? AND day < ? ORDER BY provider, day, model, project, kind", span):
        if r["kind"] not in _KINDS or not r["model"]:
            continue
        name = source.PROVIDERS[r["provider"]]
        rows.append(_row("USD", r["day"], name, name, f"{name} API" if r["provider"] in ("anthropic", "openai") else name, r["model"], r["kind"], r["nanos"],
                         tokens.get((r["provider"], r["day"], r["model"], r["project"], r["kind"])), sub="" if r["project"] == "default" else r["project"]))
    return rows


def summary(rows: list[dict]) -> dict:
    """One AI bill by model family across every source. A family's cost is one amount for each currency: they are never added."""
    groups: dict = {}
    for r in rows:
        d = r["SkuPriceDetails"]
        g = groups.setdefault((d.get("ModelFamily") or d["ModelId"], d.get("ModelDeveloper") or ""), {"cost": {}, "input": 0, "output": 0, "cached": 0, "through": set()})
        g["cost"][r["BillingCurrency"]] = g["cost"].get(r["BillingCurrency"], 0) + r["nanos"]
        g["through"].add(r["ServiceProviderName"])
        if r["ConsumedQuantity"]:
            key = "output" if d["TokenDirection"] == "Output" else "cached" if d.get("TokenCacheAction") == "Read" else "input"
            g[key] += r["ConsumedQuantity"]
    totals: dict = {}
    for r in rows:
        totals[r["BillingCurrency"]] = totals.get(r["BillingCurrency"], 0) + r["nanos"]

    def written(by_currency):
        from .. import clouds
        out = []
        for currency, nanos in sorted(by_currency.items(), key=lambda p: (p[0] != "USD", p[0])):
            with clouds.bill(currency):
                out.append({"currency": currency, "nanos": nanos, "cost": money(nanos)})
        return out
    return {"families": [{"family": fam, "developer": developer, "through": sorted(g["through"]), "input": g["input"], "output": g["output"], "cached": g["cached"], "cost": written(g["cost"])}
                         for (fam, developer), g in sorted(groups.items(), key=lambda p: (-(p[1]["input"] + p[1]["output"] + p[1]["cached"]), -sum(p[1]["cost"].values()), p[0]))],
            "totals": written(totals), "rows": len(rows), "version": VERSION, "columns": list(COLUMNS)}


def csv(rows: list[dict]) -> str:
    from .showback import _cell
    plain = lambda nanos: format(Decimal(nanos) / Decimal(10**9), "f")  # noqa: E731
    lines = [list(COLUMNS)]
    for r in sorted(rows, key=lambda r: (r["ChargePeriodStart"], r["ServiceProviderName"], r["SkuPriceDetails"]["ModelId"], r["SkuId"])):
        lines.append([plain(r["nanos"]) if c == "EffectiveCost" else json.dumps(r[c], sort_keys=True) if c == "SkuPriceDetails" else "" if r[c] is None else r[c] for c in COLUMNS])
    return "\r\n".join(",".join(_cell(c) for c in line) for line in lines) + "\r\n"
