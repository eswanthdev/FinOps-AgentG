"""Why an AI bill changed: the parts add up to the change to the nano, and each cause moves only its own part. All data is made up."""
from fractions import Fraction

from costlens.query import ai_change

USD = 10**9


def line(model, kind, dollars, tokens=None):
    return {"model": model, "kind": kind, "nanos": int(Fraction(str(dollars)) * USD), "tokens": tokens}


def parts(found):
    return {p["id"]: p["nanos"] for p in found["parts"]}


def test_twice_the_text_is_volume_alone():
    before = [line("opus", "input", 10, 1_000_000), line("opus", "output", 30, 400_000)]
    now = [line("opus", "input", 20, 2_000_000), line("opus", "output", 60, 800_000)]
    found = ai_change.explain(before, now)
    assert parts(found) == {"volume": 40 * USD, "price": 0} and found["change"] == "+$40.00" and found["change_pct"] == "100%"
    assert found["main"] == {"id": "volume", "label": "Volume", "amount": "+$40.00"}


def test_a_dearer_model_for_the_same_text_is_model_mix():
    before = [line("haiku", "input", 1, 1_000_000), line("opus", "input", 15, 1_000_000)]
    now = [line("opus", "input", 30, 2_000_000)]
    found = ai_change.explain(before, now)
    assert parts(found) == {"volume": 0, "mix": 14 * USD, "price": 0}
    assert [(m["model"], m["amount"]) for m in found["models"]] == [("opus", "+$15.00"), ("haiku", "−$1.00")]


def test_reading_the_prompt_from_a_cache_is_caching_and_a_new_price_is_price():
    before = [line("sonnet", "input", 3, 1_000_000), line("sonnet", "output", 15, 1_000_000)]
    cached = [line("sonnet", "input", "1.5", 500_000), line("sonnet", "cache_read", "0.15", 500_000), line("sonnet", "output", 15, 1_000_000)]
    found = ai_change.explain(before, cached)
    # a kind that is new has no earlier price: it is counted at its own price, so the whole saving is caching
    assert parts(found) == {"volume": 0, "cache": int(Fraction("-1.35") * USD), "price": 0}
    cheaper = [line("sonnet", "input", "1.5", 1_000_000), line("sonnet", "output", 15, 1_000_000)]
    assert parts(ai_change.explain(before, cheaper)) == {"volume": 0, "price": int(Fraction("-1.5") * USD)}


def test_longer_answers_and_charges_that_are_not_tokens():
    before = [line("sonnet", "input", 3, 1_000_000), line("sonnet", "output", 15, 1_000_000), line("", "seats", 100)]
    now = [line("sonnet", "input", "1.5", 500_000), line("sonnet", "output", "22.5", 1_500_000), line("", "seats", 130), line("sonnet", "web_search", 2, 40)]
    found = ai_change.explain(before, now)
    assert parts(found) == {"volume": 0, "output": 6 * USD, "price": 0, "other": 32 * USD}
    assert found["before"] == "$118.00" and found["now"] == "$156.00" and sum(parts(found).values()) == found["change_nanos"]


def test_requests_split_the_volume_only_when_they_are_counted():
    before = [line("gpt", "input", 10, 1_000_000)]
    now = [line("gpt", "input", 30, 3_000_000)]
    found = ai_change.explain(before, now, (100, 150))
    assert parts(found) == {"requests": 5 * USD, "size": 15 * USD, "price": 0}
    assert found["not_measured"] == ["Retries: the reports do not say which requests were sent again."]
    assert len(ai_change.explain(before, now)["not_measured"]) == 2


def test_uneven_numbers_still_add_up_and_a_start_from_nothing_is_volume():
    before = [line("a", "input", "7.13", 1_234_567), line("a", "cache_read", "0.41", 777_777), line("a", "output", "19.99", 333_333), line("b", "input", "3.33", 999_999),
              line("b", "output", "1.01", 10_101), line("", "other", "4.44")]
    now = [line("a", "input", "9.17", 1_700_001), line("a", "cache_write", "1.23", 55_555), line("a", "output", "25.01", 400_003), line("c", "input", "8.88", 2_222_222),
           line("b", "input", "0.07", 20_000), line("", "other", "5.55")]
    found = ai_change.explain(before, now)
    assert sum(p["nanos"] for p in found["parts"]) == found["change_nanos"] == found["now_nanos"] - found["before_nanos"]
    assert max(p["level"] for p in found["parts"]) == 100
    started = ai_change.explain([line("", "seats", 50)], [line("", "seats", 50), line("opus", "input", 12, 800_000)])
    assert parts(started) == {"volume": 12 * USD, "price": 0}
    assert ai_change.explain([], [])["main"] is None


def test_the_providers_reports_give_the_change_of_the_period(tmp_path):
    from datetime import date, datetime, timezone
    from costlens import store
    from costlens.ingest import ai_providers as src
    from costlens.query import ai_providers as view
    conn = store.connect(tmp_path / "t.sqlite")
    now, today = datetime(2026, 12, 26, 12, tzinfo=timezone.utc), date(2026, 12, 26)
    cost = lambda day, model, kind, usd: {"day": day, "model": model, "project": "default", "kind": kind, "nanos": usd * USD}  # noqa: E731
    use = lambda day, model, kind, n: {"day": day, "model": model, "project": "default", "kind": kind, "tokens": n}  # noqa: E731
    src.save(conn, "anthropic", date(2026, 10, 1), date(2026, 12, 27), {
        "costs": [cost("2026-11-20", "claude-sonnet", "input", 30), cost("2026-12-20", "claude-sonnet", "input", 60)],
        "usage": [use("2026-11-20", "claude-sonnet", "input", 10_000_000), use("2026-12-20", "claude-sonnet", "input", 20_000_000)]}, now)
    found = view.change(conn, 30, today)
    assert (found["before"], found["now"], found["change"]) == ("$30.00", "$60.00", "+$30.00") and parts(found) == {"volume": 30 * USD, "price": 0}
    assert found["models"] == [{"model": "Anthropic claude-sonnet", "nanos": 30 * USD, "amount": "+$30.00"}] and len(found["not_measured"]) == 2  # Anthropic counts no requests
    assert view.change(conn, 30, today, "openai") is None and view.change(conn, 7, today) is None  # nothing to compare with
    src.save(conn, "openai", date(2026, 10, 1), date(2026, 12, 27), {
        "costs": [cost("2026-11-21", "gpt-5", "input", 10), cost("2026-12-21", "gpt-5", "input", 40)],
        "usage": [use("2026-11-21", "gpt-5", "input", 1_000_000), use("2026-12-21", "gpt-5", "input", 4_000_000), use("2026-11-21", "gpt-5", "requests", 100), use("2026-12-21", "gpt-5", "requests", 200)]}, now)
    only = view.change(conn, 30, today, "openai")
    assert parts(only) == {"requests": 10 * USD, "size": 20 * USD, "price": 0} and only["models"][0]["model"] == "gpt-5"
    assert "requests" not in parts(view.change(conn, 30, today))  # Anthropic counts none, so the two together are not split by requests


def test_a_clouds_bill_gives_the_change_of_its_last_thirty_days():
    from costlens.query import aicost
    use = lambda kind, unit, series: {"usage": f"USE1-demo-{kind}-tokens", "unit": unit, "model": "", "n": sum(s[1] for s in series), "q": "0", "series": series}  # noqa: E731
    day = lambda d, kind, n: {"day": d, "kind": kind, "idle": False, "n": n}  # noqa: E731
    facts = {"cloud": "aws", "days": [day("2026-10-01", "tokens", 999 * USD), day("2026-11-10", "tokens", 10 * USD), day("2026-11-10", "memory", 5 * USD),
                                      day("2026-12-20", "tokens", 12 * USD), day("2026-12-20", "memory", 9 * USD), day("2026-12-26", "tools", USD)],
             "usage": [use("input", "1K tokens", [["2026-10-01", 999 * USD, "5"], ["2026-11-10", 10 * USD, "1000"], ["2026-12-20", 8 * USD, "1000"]]),
                       use("cache-read", "1M tokens", [["2026-12-20", 4 * USD, "1"]])]}
    found = aicost.change(facts)
    assert (found["before"], found["now"], found["start"], found["before_start"]) == ("$15.00", "$22.00", "2026-11-27", "2026-10-28")  # the day before the 60 days is left out
    # twice the text (a million tokens, then two), half of the prompt now from a cache at its own price, the input price lower, and the agents' runtime apart
    assert parts(found) == {"volume": 10 * USD, "cache": -6 * USD, "price": -2 * USD, "other": 5 * USD}
    assert aicost.change({"cloud": "aws", "days": [day("2026-12-20", "tokens", USD)], "usage": []}) is None
