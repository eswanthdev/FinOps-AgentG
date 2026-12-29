"""Sample data for the AI providers workspace, so the pages can be tried before any provider is connected (owner's decision, 26 December 2026).

Everything here is made up, dated to the last 90 days, and kept in its own database file in the temporary folder: never in the
operator's state database, never mixed with real data, and shown only behind the page's "Sample data" switch. The patterns are chosen
so every view and recommendation has something to show:

  Anthropic  support (Opus, office hours, little caching), nightly (Sonnet, around the clock), search (Haiku, well cached),
             evals (Sonnet, already batch), two small workspaces, and a new agent workspace this week.
  OpenAI     chat (gpt-5), tagging (gpt-5-mini, around the clock), and a new agent project this week.
  GitHub     40 seats (15 Enterprise), 12 not used in 30 days, 4 of them by people who use only Cursor; daily active counts rising.
  Microsoft  120 licences bought, 100 given out, about 70 used; daily active counts falling.
  Cursor     25 members, 10 also on GitHub; 3 light users; 2 heavy on-demand spenders.
"""
from __future__ import annotations

import os
import random
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone

from ..store import connect
from . import ai_providers as source

M = 1_000_000
NANO = 10**9
PRICE = {  # US dollars per million tokens: input, output, cache read
    "claude-opus-4-5": (5, 25, 0.5), "claude-sonnet-4-5": (3, 15, 0.3), "claude-haiku-4-5": (1, 5, 0.1),
    "gpt-5": (1.25, 10, 0.125), "gpt-5-mini": (0.25, 2, 0.025)}
# what the sample's clouds would say for "buy through what you already have"
COMMIT_CONTEXT = {"aws": {"credits_nanos": 1500 * NANO}, "azure": {"connected": True}}

_lock = threading.Lock()


def _office(h, d):
    return (1.0 if 9 <= h <= 19 else 0.03) * (1.0 if d.weekday() < 5 else 0.15)


def _clock(h, d):
    return 1.1 if h < 6 else 1.0


def _nightly(h, d):
    return 1.0 if 1 <= h <= 4 else 0.0


def connection(today: date | None = None):
    """The sample database for today, built the first time it is asked for. A new connection each call."""
    today = today or datetime.now(timezone.utc).date()
    path = os.path.join(tempfile.gettempdir(), f"costlens-ai-sample-{today.isoformat()}.sqlite")
    with _lock:
        if not os.path.exists(path):
            building = path + f".{os.getpid()}.building"
            if os.path.exists(building):
                os.remove(building)
            conn = connect(building, local=True)  # its own file, never the shared application database
            try:
                build(conn, today)
            finally:
                conn.close()
            os.replace(building, path)
    return connect(path, local=True)


def build(conn, today: date) -> None:
    r = random.Random(2026)
    days = [today - timedelta(days=89 - i) for i in range(90)]
    start, end = days[0], today + timedelta(days=1)
    now = min(datetime.now(timezone.utc), datetime(today.year, today.month, today.day, 23, tzinfo=timezone.utc))

    def api(series):
        costs, usage, hours = [], [], []
        for project, model, pattern, (inp, outp), cached, batch, first in series:
            p = PRICE[model]
            for d in days:
                if d < first:
                    continue
                growth = 1 + 0.4 * (d - start).days / 90
                weights = [pattern(h, d) for h in range(24)]
                total = sum(weights) or 1
                day_in = inp * M * growth * r.uniform(0.8, 1.2) * (1 if d.weekday() < 5 or pattern is _clock else 0.6)
                day_out = outp * M * growth * r.uniform(0.8, 1.2)
                t_in, t_read, t_out = int(day_in * (1 - cached)), int(day_in * cached), int(day_out)
                half = 0.5 if batch else 1
                for kind, tokens, price in (("input", t_in, p[0]), ("output", t_out, p[1]), ("cache_read", t_read, p[2])):
                    if tokens:
                        costs.append({"day": d.isoformat(), "model": model, "project": project, "kind": kind, "nanos": int(tokens * price * half / M * NANO)})
                        usage.append({"day": d.isoformat(), "model": model, "project": project, "kind": kind, "tokens": tokens})
                if d > today - timedelta(days=14):
                    for h, w in enumerate(weights):
                        if w:
                            hours.append({"hour": f"{d.isoformat()}T{h:02d}", "model": model, "project": project, "batch": batch,
                                          "tokens": int((day_in + day_out) * w / total)})
        return {"costs": costs, "usage": usage, "hours": hours, "covers": {"hours": (today - timedelta(days=13)).isoformat() + "T00"}}

    anthropic = api([
        ("support", "claude-opus-4-5", _office, (14, 1.2), 0.02, False, start),
        ("nightly-jobs", "claude-sonnet-4-5", _clock, (40, 3.0), 0.05, False, start),
        ("search", "claude-haiku-4-5", _office, (30, 2.0), 0.60, False, start),
        ("evals", "claude-sonnet-4-5", _nightly, (20, 2.0), 0.10, True, start),
        ("docs", "claude-sonnet-4-5", _office, (2, 0.3), 0.30, False, start),
        ("sandbox", "claude-haiku-4-5", _office, (1, 0.1), 0.0, False, start),
        ("agent", "claude-sonnet-4-5", _office, (25, 2.5), 0.0, False, today - timedelta(days=5)),
    ])
    openai = api([
        ("chat", "gpt-5", _office, (20, 2.5), 0.25, False, start),
        ("tagging", "gpt-5-mini", _clock, (60, 4.0), 0.02, False, start),
        ("agent", "gpt-5", _office, (18, 2.0), 0.0, False, today - timedelta(days=4)),
    ])

    devs = [f"dev{i:02d}@example.com" for i in range(30)]
    both = devs[:10]
    gh_seats = devs + [f"lead{i}@example.com" for i in range(10)]
    idle = set(gh_seats[30:38])
    enterprise = set(gh_seats[:15])

    def ago(lo, hi):
        return (today - timedelta(days=r.randint(lo, hi))).isoformat() + "T10:00:00Z"

    gh_last = {u: ago(40, 120) if u in idle else ago(45, 80) if u in both[:4] else ago(0, 6) for u in gh_seats}
    per_day = (len(enterprise) * 39 + (len(gh_seats) - len(enterprise)) * 19) / 30
    gh_costs = [{"day": d.isoformat(), "model": "", "project": "", "kind": "seats", "nanos": int(per_day * NANO)} for d in days]
    for d in days:
        gh_costs += [{"day": d.isoformat(), "model": "claude-sonnet-4-5", "project": "", "kind": "ai_credits", "nanos": int(r.uniform(3, 6) * NANO)},
                     {"day": d.isoformat(), "model": "gpt-5", "project": "", "kind": "ai_credits", "nanos": int(r.uniform(1, 3) * NANO)}]
    github = {"costs": gh_costs, "usage": [],
              "seats": [{"user": u, "plan": "enterprise" if u in enterprise else "business", "assigned_at": "2026-03-01", "last_active": gh_last[u]} for u in gh_seats],
              "summary": {"plan": "business", "seats": len(gh_seats), "bought": None, "seat_price_nanos": 19 * NANO, "price_source": "bill"},
              "daily": [{"day": d.isoformat(), "active": (14 + i // 6 if d.weekday() < 5 else 4) + r.randint(-2, 2)} for i, d in enumerate(days[:-1])]}

    staff = [f"staff{i:03d}@example.com" for i in range(100)]
    m365 = {"costs": [], "usage": [],
            "seats": [{"user": u, "plan": "Microsoft 365 Copilot", "last_active": (today - timedelta(days=r.randint(0, 20))).isoformat() if i < 70
                       else (today - timedelta(days=r.randint(45, 90))).isoformat() if i < 85 else None} for i, u in enumerate(staff)],
            "summary": {"plan": "Microsoft 365 Copilot", "seats": 100, "bought": 120, "seat_price_nanos": 30 * NANO, "price_source": "list"},
            "daily": [{"day": d.isoformat(), "active": (60 - i // 2 if d.weekday() < 5 else 12) + r.randint(-3, 3)} for i, d in enumerate(days[-31:-1])]}

    members = both + [f"eng{i:02d}@example.com" for i in range(15)]
    light = {"eng12@example.com": 2, "eng13@example.com": 3, "eng14@example.com": 1}
    active = {}
    for u in members:
        if u in light:
            active[u] = sorted(r.sample(days[-30:], light[u]))
        else:
            rate = 0.85 if u in both else r.choice([0.5, 0.7, 0.9])
            active[u] = [d for d in days if d.weekday() < 5 and r.random() < rate]
    spend = {u: 95 if u == "eng00@example.com" else 70 if u == "eng01@example.com" else r.uniform(4, 14) for u in members}
    cur_costs, user_spend = [], []
    for u, ds in active.items():
        recent = [d for d in ds if d >= today - timedelta(days=29)]
        for d in recent:
            n = int(spend[u] / len(recent) * NANO)
            cur_costs.append({"day": d.isoformat(), "model": r.choice(["claude-sonnet-4-5", "claude-opus-4-5", "gpt-5"]), "project": "team", "kind": "usage", "nanos": n})
            user_spend.append({"day": d.isoformat(), "user": u, "nanos": n})
    cursor = {"costs": cur_costs, "usage": [],
              "seats": [{"user": u, "plan": "Teams", "last_active": max(active[u]).isoformat() if active[u] else None} for u in members],
              "summary": {"plan": "Teams", "seats": len(members), "bought": None, "seat_price_nanos": None, "price_source": None},
              "activity": [{"day": d.isoformat(), "user": u} for u, ds in active.items() for d in ds],
              "user_spend": user_spend, "covers": {"activity": start.isoformat(), "user_spend": start.isoformat()}}

    for provider, found in (("anthropic", anthropic), ("openai", openai), ("github_copilot", github), ("m365_copilot", m365), ("cursor", cursor)):
        source.save(conn, provider, start, end, found, now)
        conn.execute("INSERT OR REPLACE INTO ai_provider_status (provider, refreshed_at, error, error_at) VALUES (?, ?, NULL, NULL)",
                     (provider, now.isoformat()))
    conn.commit()
