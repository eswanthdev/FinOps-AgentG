"""The three checks of a cloud's AI token lines: caching, batch and a premium model giving short answers."""
from decimal import Decimal

from costlens.query import ai_token_checks as tc
from costlens.query import aicost

B = 10**9


def line(meter, n_usd, tokens, key="acct-1", days=30, weekend=8, working=22):
    """One meter of one resource: cost, tokens, and the share of it on weekend days and working days."""
    n = n_usd * B
    return {"key": key, "account": "sub-1", "region": "eastus", "service": "Foundry Models", "meter": meter, "n": n, "q": Decimal(tokens),
            "days": days, "weekend": n * weekend // 30, "working": n * working // 30}


def checks(rows, cloud="azure", days=30, weekend_days=8):
    parse = aicost.azure_token_line if cloud == "azure" else aicost.gcp_token_line
    return {(f["check"], f["model"]) for f in tc.findings(rows, parse, cloud, days, weekend_days)}


def test_a_model_with_no_cache_steady_use_and_short_answers_gets_all_three():
    rows = [line("gpt 4o 1120 Inp regnl Tokens", 400, 200_000_000), line("gpt 4o 1120 Outp regnl Tokens", 100, 10_000_000)]
    assert checks(rows) == {("caching", "gpt 4o 1120"), ("batch", "gpt 4o 1120"), ("premium", "gpt 4o 1120")}


def test_each_check_holds_back_when_the_bill_shows_the_better_way_already():
    cached = [line("gpt 4o 1120 Inp regnl Tokens", 300, 100_000_000), line("gpt 4o 1120 cached Inp regnl Tokens", 60, 100_000_000),
              line("gpt 4o 1120 Outp regnl Tokens", 300, 60_000_000), line("gpt 4o 1120 Inp batch regnl Tokens", 10, 5_000_000)]
    assert checks(cached) == set()  # half the prompt read from a cache, some batch use, long answers


def test_quiet_weekends_small_models_and_small_amounts_make_no_finding():
    weekday = [line("gpt 4o mini Inp glbl Tokens", 400, 200_000_000, weekend=1, working=29), line("gpt 4o mini Outp glbl Tokens", 10, 1_000_000, weekend=1, working=29)]
    assert ("batch", "gpt 4o mini") not in checks(weekday) and not any(c == "premium" for c, _ in checks(weekday))
    assert checks([line("gpt 4o 1120 Inp regnl Tokens", 20, 10_000_000)]) == set()  # under the smallest amount checked


def test_google_pro_is_premium_and_flash_is_not():
    rows = [line("Gemini 2.5 Pro Text Input - Predictions", 300, 100_000_000, key="proj"), line("Gemini 2.5 Pro Text Output - Predictions", 60, 2_000_000, key="proj"),
            line("Gemini 2.5 Flash Text Input - Predictions", 300, 900_000_000, key="proj"), line("Gemini 2.5 Flash Text Output - Predictions", 20, 5_000_000, key="proj")]
    found = checks(rows, "gcp")
    assert ("premium", "Gemini 2.5 Pro") in found and not any(c == "premium" and "Flash" in m for c, m in found)


def test_thresholds_come_from_the_rule_and_stay_in_range():
    rows = [line("gpt 4o 1120 Inp regnl Tokens", 400, 200_000_000), line("gpt 4o 1120 Outp regnl Tokens", 100, 10_000_000)]
    strict = lambda check, name, default: {"max_output_pct": 1, "min_cost": 10**9}.get(name, default)  # noqa: E731
    assert tc.findings(rows, aicost.azure_token_line, "azure", 30, 8, strict) == []
    assert tc.value(lambda n, d: "-5", "max_output_pct") == 1 and tc.value(lambda n, d: "nonsense", "min_cost") == 50
