"""The confirmed facts about the environment, for the report builders (see workflow/environment.py).

The facts live in the state database, which the report builders never read. The web and the jobs publish them here at the start of
each request or run, one set for each cloud, and a builder asks with the cloud of its backend. A process that was never told
(a runtime in another container) has none and falls back to what it did before: guessing from the account's name.
"""
from __future__ import annotations

import hashlib
import json
import threading

NON_PRODUCTION = frozenset({"staging", "test", "development", "sandbox"})
_LOCK = threading.Lock()
_FACTS: dict = {}


def put(cloud: str, facts: dict) -> None:
    kept = {"environment": dict(facts.get("environment") or {}), "shared": sorted(facts.get("shared") or [])}
    with _LOCK:
        _FACTS[cloud] = kept


def get(cloud: str) -> dict:
    with _LOCK:
        return _FACTS.get(cloud) or {"environment": {}, "shared": []}


def of(backend) -> dict:
    return get({"azure": "azure", "gcp": "gcp"}.get(getattr(backend, "source", "cur"), "aws"))


def digest(facts: dict) -> str:
    """Changes when a fact changes, so a cached report is rebuilt."""
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[:16]


def non_production(facts: dict, account: str, by_name: bool) -> bool:
    """Whether an account is non-production: what was stated wins; by_name (the guess from its name) counts only when nothing was stated."""
    said = facts["environment"].get(account)
    return said in NON_PRODUCTION if said else by_name


def stated(facts: dict, account: str) -> str | None:
    return facts["environment"].get(account)
