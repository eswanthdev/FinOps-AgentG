"""Each connected cloud's AI bill, read as itself and side by side: shared by the pages and the hourly jobs."""
from __future__ import annotations

import logging

from . import cloud_app, clouds

log = logging.getLogger("costlens.ai_bills")


def read_clouds(days: int, local=None) -> list[tuple]:
    """(cloud, facts or None) for each cloud that is connected, in its own currency. None: it could not be read, which is said and
    never guessed. local() gives the facts where CostLens runs without the live site (AWS only); without it, only the live site reads."""
    def read(cloud):
        with clouds.using(cloud):
            try:
                if cloud != "aws" and not cloud_app.enabled():
                    return None
                if (cloud_app.azure_currency() if cloud == "azure" else cloud_app.gcp_currency() if cloud == "gcp" else "USD") is None:
                    return None  # not connected
                if not cloud_app.enabled() and local is None:
                    return None
                facts = cloud_app.ai_cost_facts(days) if cloud_app.enabled() else local()
                return cloud, {**facts, "cloud": facts.get("cloud") or cloud}
            except Exception as exc:  # one cloud that does not answer must not hide the others
                log.warning("AI bill of %s could not be read: %s", cloud, type(exc).__name__)
                return cloud, None
    if cloud_app.enabled():
        import contextvars
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(len(clouds.CLOUDS)) as pool:
            answers = list(pool.map(lambda c: contextvars.copy_context().run(read, c), clouds.CLOUDS))
    else:
        answers = [read(c) for c in clouds.CLOUDS]
    return [a for a in answers if a]


def since(facts: dict, first: str) -> dict:
    """The same facts from one day on: each caller's and each token line's days before `first` left out, their totals made again."""
    who = [{**w, "series": [s for s in w["series"] if s[0] >= first]} for w in facts.get("who") or []]
    usage = [{**u, "series": [s for s in u["series"] if s[0] >= first]} for u in facts.get("usage") or []]
    return {**facts, "days": [d for d in facts.get("days") or [] if d["day"] >= first],
            "who": [{**w, "n": sum(s[1] for s in w["series"])} for w in who if w["series"]],
            "usage": [{**u, "n": sum(s[1] for s in u["series"])} for u in usage if u["series"]]}
