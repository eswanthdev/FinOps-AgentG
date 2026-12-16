"""Model gateway: route each specialist task to the cheapest Claude tier that fits it.

    summary        totals, breakdowns, lists, coverage, top-N          -> Haiku   (cheapest)
    variance       comparisons, why spend changed, trends, anomalies   -> Sonnet
    investigation  root cause, multi-step plans, governance, long asks -> Opus    (most capable)

Routing is a fixed, explainable rule on the specialist's assigned task; the model never chooses
its own tier. If an answer fails for a quality reason (for example the money check rejects it),
the task is retried once on the next tier up. Configure tiers with COSTLENS_MODEL_TIERS (JSON);
without it every tier uses COSTLENS_BEDROCK_MODEL, as before. COSTLENS_VISUALIZE_MODEL, when set, is the
model Visualize starts on for every question; a failed answer still moves up the tiers.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

TIERS = ("summary", "variance", "investigation")
LABELS = {"summary": "Summary", "variance": "Variance", "investigation": "Investigation"}
# Failures where a stronger model can plausibly succeed. Refusals and exhausted budgets never escalate.
ESCALATE_REASONS = {"rejected", "empty", "stopped", "limit", "model_error"}

_INVESTIGATION = re.compile(
    r"\b(investigat\w*|root[- ]cause|deep[- ]dive|diagnos\w*|end[- ]to[- ]end|strateg\w*|roadmap|action plan|"
    r"remediat\w*|implementation plan|prepare (?:a |an )?plan|step[- ]by[- ]step|what should we do|governan\w*|"
    r"polic(?:y|ies)|guardrails?|compliance)\b", re.I)
_VARIANCE = re.compile(
    r"\b(why|compar\w*|vs\.?|versus|increas\w*|decreas\w*|ris(?:e|en|ing)|rose|drop\w*|fell|fall\w*|chang\w*|"
    r"spik\w*|jump\w*|grow\w*|growth|trend\w*|variance|anomal\w*|unusual|month[- ]over[- ]month|year[- ]over[- ]year|"
    r"mom|yoy|forecast\w*|driv(?:e|er|ers|ing)|caus\w*)\b", re.I)
LONG_TASK = 600


@dataclass(frozen=True)
class Route:
    tier: str
    model: str
    reason: str


def tiers_from_env() -> dict:
    default = os.environ.get("COSTLENS_BEDROCK_MODEL", "").strip()
    raw = os.environ.get("COSTLENS_MODEL_TIERS", "").strip()
    configured = json.loads(raw) if raw else {}
    if set(configured) - set(TIERS) or not all(isinstance(v, str) and re.fullmatch(r"[a-z0-9.:-]{3,120}", v) for v in configured.values()):
        raise ValueError("COSTLENS_MODEL_TIERS must map summary/variance/investigation to Bedrock model IDs")
    return {tier: configured.get(tier) or default for tier in TIERS}


def classify(agent: str, task: str, planned: tuple[str, ...] = ()) -> tuple[str, str]:
    """The tier for one specialist task, with a short human-readable reason."""
    text = task or ""
    if agent == "operate":
        return "investigation", "Operate prepares plans and governance reviews"
    if _INVESTIGATION.search(text):
        return "investigation", "asks for an investigation, plan or root cause"
    if len(text) > LONG_TASK or len(planned) >= 3:
        return "investigation", "long or multi-part request"
    if _VARIANCE.search(text):
        return "variance", "compares periods or explains a change"
    return "summary", "summary, breakdown or list"


class ModelGateway:
    def __init__(self, tiers: dict, factory):
        self.tiers, self.factory, self.clients = tiers, factory, {}

    @classmethod
    def from_env(cls):
        from .investigator import make_client_for
        return cls(tiers_from_env(), make_client_for)

    @property
    def enabled(self):
        return any(self.tiers.values())

    def route(self, agent, task, planned=()) -> Route:
        tier, reason = classify(agent, task, planned)
        visualize = os.environ.get("COSTLENS_VISUALIZE_MODEL", "").strip()
        if agent == "visualize" and re.fullmatch(r"[a-z0-9.:-]{3,120}", visualize):
            return Route(tier, visualize, "Visualize model")
        return Route(tier, self.tiers[tier], reason)

    def client(self, route: Route):
        if route.model not in self.clients:
            self.clients[route.model] = self.factory(route.model)
        return self.clients[route.model]

    def escalation(self, route: Route, reason: str = "") -> Route | None:
        if reason == "model_error":
            # The model could not be reached (e.g. access not yet enabled): fall back to the most capable tier.
            top = self.tiers["investigation"]
            return Route("investigation", top, "fallback: " + LABELS[route.tier].lower() + " model unavailable") if top and top != route.model else None
        for tier in TIERS[TIERS.index(route.tier) + 1:]:
            if self.tiers[tier] and self.tiers[tier] != route.model:
                return Route(tier, self.tiers[tier], f"escalated after {LABELS[route.tier].lower()} tier failed")
        return None


def run(gateway: ModelGateway, route: Route, attempt):
    """Run attempt(client) on the routed tier; retry once on the next tier for quality failures.

    The returned result carries the model and tier that produced it, and token usage of every attempt,
    so cost accounting stays complete.
    """
    result = attempt(gateway.client(route))
    used = [_usage(route, result)]
    if result.get("status") != "ok" and result.get("reason") in ESCALATE_REASONS:
        upper = gateway.escalation(route, result.get("reason"))
        if upper is not None:
            retry = attempt(gateway.client(upper))
            used.append(_usage(upper, retry))
            for key in ("tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "turns"):
                retry[key] = retry.get(key, 0) + result.get(key, 0)
            retry["escalated_from"] = {"tier": route.tier, "model": route.model, "reason": result.get("reason")}
            result, route = retry, upper
    result.update(model=route.model, tier=route.tier, route_reason=route.reason, model_usage=used)
    return result


def _usage(route, result):
    return {"model": route.model, "tier": route.tier, "status": result.get("status"),
            **{key: result.get(key, 0) for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}}
