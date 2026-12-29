"""What the agent keeps between questions: conversations, memory, run traces and reports.

Every read and write is scoped to one user, except the run summary, which is an operator view.
Rules:
  * Earlier turns reach the model as plain text. Numbers in them are not evidence, so the model
    must fetch them again, and the number check still applies to every answer.
  * Memory is written only by the person, never by the model. It holds preferences and facts, not
    money: amounts are refused, because a remembered number would go stale.
  * Memory and history are data. They are passed as quoted text, never as instructions.
  * Reports keep their queries, so opening one shows current figures beside the saved answer.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from ..query import engine
from ..query.model import CostQuery, QueryError
from ..store import utc_now
from .orchestrator import redact

MAX_HISTORY_MESSAGES = 16
MAX_HISTORY_CHARS = 12_000
MAX_MEMORIES = 50
MAX_MEMORY_CHARS = 300
MAX_REPORTS = 200
DEFAULT_MONTHLY_TOKENS = 20_000_000
DEFAULT_RETENTION_DAYS = 90
_REMEMBER_RE = re.compile(r"^\s*(?:please\s+)?remember(?:\s+that)?\s*[:,]?\s+(.+)$", re.I | re.S)
_MONEY_RE = re.compile(r"[$€£₹]|\b\d[\d,.]*\s*(?:usd|eur|inr|dollars?|rupees?)\b", re.I)
log = logging.getLogger("costlens.agent")


class SessionError(ValueError):
    pass


# ------------------------------------------------------------------ conversations

def _table():
    """The conversations table when the site has one (conversation_table.py); else conversations stay in the state file."""
    from . import conversation_table
    return conversation_table.table()


def ensure_conversation(conn, user_id: str, conversation_id: str | None, first_text: str) -> str:
    from .. import clouds
    chats = _table()
    if chats is not None:
        if conversation_id and chats.header(user_id, conversation_id) and clouds.owner(conn, "conversation", conversation_id) == clouds.current():
            return conversation_id
        now = utc_now()
        new_id = hashlib.sha256(f"{user_id}|{now}|{os.urandom(8).hex()}".encode()).hexdigest()[:16]
        chats.create(user_id, new_id, redact(first_text.strip())[:80] or "New conversation", now)
        clouds.mark(conn, "conversation", new_id)
        return new_id
    if conversation_id:
        row = conn.execute("SELECT id FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)).fetchone()
        if row and clouds.owner(conn, "conversation", row["id"]) == clouds.current():  # a chat stays in its own cloud
            return row["id"]
    now = utc_now()
    new_id = hashlib.sha256(f"{user_id}|{now}|{os.urandom(8).hex()}".encode()).hexdigest()[:16]
    conn.execute("INSERT INTO conversations(id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
                 (new_id, user_id, redact(first_text.strip())[:80] or "New conversation", now, now))
    clouds.mark(conn, "conversation", new_id)
    return new_id


def add_message(conn, conversation_id: str, role: str, text: str, run_id: int | None = None, user_id: str | None = None) -> None:
    now = utc_now()
    chats = _table()
    if chats is not None:
        chats.add(user_id, conversation_id, role, redact(text)[:8000], run_id, now)
        return
    conn.execute("INSERT INTO conversation_messages(conversation_id, role, text, run_id, created_at) VALUES (?,?,?,?,?)",
                 (conversation_id, role, redact(text)[:8000], run_id, now))
    conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id))


def history(conn, user_id: str, conversation_id: str | None) -> list[dict]:
    """The recent turns, oldest first, within the size limits. Always starts with a user turn."""
    if not conversation_id:
        return []
    chats = _table()
    if chats is not None:
        rows = list(reversed(chats.messages(conversation_id, MAX_HISTORY_MESSAGES))) if chats.header(user_id, conversation_id) else []
    else:
        rows = None
    rows = rows if rows is not None else conn.execute(
        "SELECT m.role, m.text FROM conversation_messages m JOIN conversations c ON c.id=m.conversation_id "
        "WHERE c.id=? AND c.user_id=? ORDER BY m.id DESC LIMIT ?", (conversation_id, user_id, MAX_HISTORY_MESSAGES)).fetchall()
    kept, size = [], 0
    for r in rows:
        size += len(r["text"])
        if size > MAX_HISTORY_CHARS:
            break
        kept.append({"role": r["role"], "content": r["text"]})
    kept.reverse()
    # A question that failed has no answer. Leaving it out keeps user and assistant turns alternating, which some Bedrock
    # models require, and keeps the model from answering the old question again.
    turns = []
    for message in kept:
        if not message["content"].strip():
            continue
        if turns and turns[-1]["role"] == message["role"]:
            turns.pop()
        turns.append(message)
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    if turns and turns[-1]["role"] == "user":
        turns.pop()
    return turns


def list_conversations(conn, user_id: str) -> list[dict]:
    from ..clouds import keep
    chats = _table()
    if chats is not None:
        return keep(conn, "conversation", chats.listing(user_id))[:100]
    return keep(conn, "conversation", [dict(r) for r in conn.execute(
        "SELECT id, title, created_at, updated_at FROM conversations WHERE user_id=? ORDER BY updated_at DESC, id LIMIT 400", (user_id,))])[:100]


def get_conversation(conn, user_id: str, conversation_id: str) -> dict | None:
    from .. import clouds
    chats = _table()
    if chats is not None:
        found = chats.header(user_id, conversation_id)
        if not found or clouds.owner(conn, "conversation", conversation_id) != clouds.current():
            return None
        return {**found, "messages": chats.messages(conversation_id)}
    c = conn.execute("SELECT id, title, created_at, updated_at FROM conversations WHERE id=? AND user_id=?",
                     (conversation_id, user_id)).fetchone()
    if not c or clouds.owner(conn, "conversation", conversation_id) != clouds.current():
        return None
    rows = conn.execute("SELECT role, text, run_id, created_at FROM conversation_messages WHERE conversation_id=? ORDER BY id", (conversation_id,))
    return {**dict(c), "messages": [dict(r) for r in rows]}


def delete_conversation(conn, user_id: str, conversation_id: str) -> bool:
    from .. import clouds
    if clouds.owner(conn, "conversation", conversation_id) != clouds.current():
        return False
    chats = _table()
    if chats is not None:
        if not chats.delete(user_id, conversation_id):
            return False
        clouds.forget(conn, "conversation", conversation_id)
        return True
    clouds.forget(conn, "conversation", conversation_id)
    return conn.execute("DELETE FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)).rowcount > 0


# ------------------------------------------------------------------ memory

def remember_request(text: str) -> str | None:
    m = _REMEMBER_RE.match(text)
    return m.group(1).strip() if m else None


def add_memory(conn, user_id: str, text: str) -> dict:
    text = " ".join(text.split())
    if not 0 < len(text) <= MAX_MEMORY_CHARS:
        raise SessionError(f"a memory must be 1-{MAX_MEMORY_CHARS} characters")
    if _MONEY_RE.search(text):
        raise SessionError("memory cannot hold amounts, because they go stale. Ask for the figure instead.")
    if redact(text) != text:
        raise SessionError("this looks like a secret, so it was not saved")
    if len(list_memories(conn, user_id)) >= MAX_MEMORIES:
        raise SessionError(f"the limit is {MAX_MEMORIES} memories. Delete one first.")
    cur = conn.execute("INSERT INTO memories(user_id, text, created_at) VALUES (?,?,?)", (user_id, text, utc_now()))
    from .. import clouds
    clouds.mark(conn, "memory", cur.lastrowid)  # a note made in the Azure workspace belongs to Azure
    return {"id": cur.lastrowid, "text": text}


def list_memories(conn, user_id: str) -> list[dict]:
    """The notes of the workspace being used: each workspace has its own (notes from before the split stay with AWS)."""
    from ..clouds import keep
    return keep(conn, "memory", [dict(r) for r in conn.execute("SELECT id, text, created_at FROM memories WHERE user_id=? ORDER BY id", (user_id,))])


def delete_memory(conn, user_id: str, memory_id: int) -> bool:
    from .. import clouds
    if memory_id not in {m["id"] for m in list_memories(conn, user_id)}:  # only a note of this workspace
        return False
    clouds.forget(conn, "memory", memory_id)
    return conn.execute("DELETE FROM memories WHERE id=? AND user_id=?", (memory_id, user_id)).rowcount > 0


# ------------------------------------------------------------------ run traces

def monthly_token_cap() -> int:
    value = os.environ.get("COSTLENS_AGENT_MONTHLY_TOKENS", "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else DEFAULT_MONTHLY_TOKENS


ATHENA_MIN_BYTES = 10 * 1024 * 1024  # Athena bills at least 10 MB per query


def _model_price(raw: dict) -> dict:
    price = {key: float(raw[key]) for key in ("input", "output")}
    price["cache_read"] = float(raw.get("cache_read", price["input"] * 0.1))
    price["cache_write"] = float(raw.get("cache_write", price["input"] * 1.25))
    if not all(0 <= v < 1000 for v in price.values()):
        raise ValueError("price out of range")
    price["label"] = str(raw.get("label") or "")[:60]
    return price


def prices() -> dict | None:
    """Configured list prices in USD per million tokens (per model) and per TB scanned by Athena.

    COSTLENS_MODEL_PRICES: JSON {model_id: {label, input, output, cache_read, cache_write}};
    COSTLENS_DEFAULT_PRICE_MODEL prices runs recorded without a per-model breakdown.
    COSTLENS_MODEL_PRICE="input,output" is the older single-model form.
    With none of them set, the AWS list price of the configured Bedrock model is used when it is in model_prices.json.
    """
    try:
        athena = float(os.environ.get("COSTLENS_ATHENA_PRICE_PER_TB", "5"))
        raw = os.environ.get("COSTLENS_MODEL_PRICES", "").strip()
        if raw:
            models = {model: _model_price(value) for model, value in json.loads(raw).items()}
            default = os.environ.get("COSTLENS_DEFAULT_PRICE_MODEL", "").strip()
            default = default if default in models else next(iter(models), None)
        elif not os.environ.get("COSTLENS_MODEL_PRICE", "").strip():
            # Nothing configured: AWS's list price for the model this site runs, when CostLens knows it (agent/model_prices.json).
            listed = json.loads((Path(__file__).parent / "model_prices.json").read_text(encoding="utf-8"))["models"]
            default = os.environ.get("COSTLENS_BEDROCK_MODEL", "").strip()
            if default not in listed:
                return None
            models = {model: _model_price(value) for model, value in listed.items()}
        else:
            model_in, model_out = (float(v) for v in os.environ.get("COSTLENS_MODEL_PRICE", "").split(","))
            label = os.environ.get("COSTLENS_PRICE_MODEL_LABEL", "configured model")
            models, default = {"default": _model_price({"input": model_in, "output": model_out, "label": label})}, "default"
    except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
        return None
    if not models or not 0 <= athena < 1000:
        return None
    return {"models": models, "default": default, "athena_per_tb": athena}


def _usage_cost(usage: dict, price: dict) -> float:
    return (usage.get("input_tokens", 0) * price["input"] + usage.get("output_tokens", 0) * price["output"]
            + usage.get("cache_read_tokens", 0) * price["cache_read"] + usage.get("cache_write_tokens", 0) * price["cache_write"]) / 1e6


def estimate(input_tokens: int, output_tokens: int, trace: list, price: dict | None = None) -> dict | None:
    price = price or prices()
    if price is None:
        return None
    by_model, by_agent, model = {}, {}, 0.0
    handoffs = [step for step in trace if step.get("event") in ("handoff", "usage") and step.get("model_usage")]
    if handoffs:
        for step in handoffs:
            for usage in step["model_usage"]:
                rate = price["models"].get(usage.get("model")) or price["models"][price["default"]]
                cost = _usage_cost(usage, rate)
                model += cost
                label = rate["label"] or usage.get("model") or "model"
                by_model[label] = round(by_model.get(label, 0) + cost, 5)
                if step.get("agent"):
                    by_agent[step["agent"]] = round(by_agent.get(step["agent"], 0) + cost, 5)
    else:
        rate = price["models"][price["default"]]
        model = _usage_cost({"input_tokens": input_tokens, "output_tokens": output_tokens}, rate)
        if input_tokens or output_tokens:
            by_model[rate["label"] or "model"] = round(model, 5)
    scans = {}
    for step in trace:
        for i, q in enumerate(step.get("athena_queries", [])):
            if isinstance(q, dict):
                scans[q.get("query_execution_id") or (id(step), i)] = q.get("bytes_scanned", 0) or 0
    scans = list(scans.values())
    athena = sum(max(b, ATHENA_MIN_BYTES) for b in scans) / 1024**4 * price["athena_per_tb"]
    return {"model_usd": round(model, 4), "athena_usd": round(athena, 5), "total_usd": round(model + athena, 4),
            "athena_queries": len(scans), "athena_bytes": sum(scans), "by_model": by_model, "by_agent": by_agent}


def tokens_this_month(conn) -> int:
    month = utc_now()[:7]
    row = conn.execute("SELECT COALESCE(SUM(input_tokens + output_tokens),0) AS t FROM agent_runs WHERE substr(started_at,1,7)=?", (month,)).fetchone()
    return row["t"]


def record_run(conn, user_id: str, conversation_id: str | None, model: str, question: str, result: dict, duration_ms: int) -> int:
    trace = result.get("trace", [])
    tool_calls = result.get("_budget_usage", {}).get("tool_calls", sum(bool(step.get("tool")) for step in trace))
    if result.get("model_usage") and not any(step.get("model_usage") for step in trace):  # what-if and activity answers: keep the kinds of tokens, so that each answer has an exact price
        trace = [*trace, {"event": "usage", "model_usage": result["model_usage"]}]
    evidence = list(result.get("evidence_queries", []))
    if result.get("usage_complete") is False:
        evidence.append({"accounting_unknown": True})
    status = "ok" if result["status"] == "ok" else result.get("reason", "failed")
    # Cached input is still input: count it so the monthly token cap keeps its meaning with prompt caching.
    input_tokens = result.get("input_tokens", 0) + result.get("cache_read_tokens", 0) + result.get("cache_write_tokens", 0)
    cur = conn.execute(
        "INSERT INTO agent_runs(user_id, conversation_id, started_at, duration_ms, status, note, model, turns, tool_calls, input_tokens, "
        "output_tokens, repaired, question, answer, trace_json, evidence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, conversation_id, utc_now(), duration_ms, status, result.get("note", ""), model, result.get("turns", 0), tool_calls,
         input_tokens, result.get("output_tokens", 0), 1 if result.get("repaired") else 0, redact(question)[:2000],
         result.get("answer", ""), json.dumps(trace), json.dumps(evidence)))
    log.info(json.dumps({"event": "agent_run", "run_id": cur.lastrowid, "status": status, "model": model, "turns": result.get("turns", 0),
                         "tool_calls": tool_calls, "input_tokens": input_tokens, "output_tokens": result.get("output_tokens", 0),
                         "duration_ms": duration_ms, "repaired": bool(result.get("repaired"))}))
    if status != "ok":
        log.warning("agent_run_failed %s", status)  # the CloudWatch alarm counts this word
    return cur.lastrowid


def set_feedback(conn, user_id: str, run_id: int, rating: int, note: str = "") -> None:
    if rating not in (1, -1):
        raise SessionError("rating must be 1 or -1")
    if conn.execute("UPDATE agent_runs SET rating=?, feedback=? WHERE id=? AND user_id=?", (rating, note[:500], run_id, user_id)).rowcount == 0:
        raise SessionError("run not found")


def runs_summary(conn, limit: int = 50) -> dict:
    """Operator view for the Agent runs page, for the workspace being used: a run belongs to the cloud of its conversation.
    It holds no answers from other users. The monthly token cap is one limit for the whole site."""
    from .. import clouds
    made, wanted = clouds.owners(conn, "conversation"), clouds.current()
    mine = lambda r: (made.get(str(r["conversation_id"]), "aws") if r["conversation_id"] else "aws") == wanted  # noqa: E731 - a run with no conversation is AWS's
    since = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat()
    window = [r for r in conn.execute("SELECT conversation_id, status, repaired, input_tokens, output_tokens, rating, duration_ms FROM agent_runs WHERE started_at >= ?", (since,)) if mine(r)]
    t = {"runs": len(window), "ok": sum(r["status"] == "ok" for r in window), "repaired": sum(r["repaired"] or 0 for r in window),
         "input_tokens": sum(r["input_tokens"] for r in window), "output_tokens": sum(r["output_tokens"] for r in window),
         "thumbs_up": sum(r["rating"] == 1 for r in window), "thumbs_down": sum(r["rating"] == -1 for r in window)}
    durations = sorted(r["duration_ms"] for r in window)
    runs = []
    for r in conn.execute("SELECT id, conversation_id, started_at, duration_ms, status, note, model, turns, tool_calls, input_tokens, output_tokens, repaired, rating, trace_json "
                          "FROM agent_runs ORDER BY id DESC LIMIT ?", (limit * 20,)):
        if mine(r):
            runs.append({k: r[k] for k in r.keys() if k != "conversation_id"})
            if len(runs) == limit:
                break
    price = prices()
    for r in runs:
        trace = json.loads(r.pop("trace_json"))
        r["tools"] = [s["tool"] for s in trace if s.get("tool")]
        r["agents"] = list(dict.fromkeys(s["agent"] for s in trace if s.get("event") == "handoff" and s.get("agent")))
        r["routes"] = [{"agent": s["agent"], "model": s.get("model"), "tier": s.get("tier"),
                        "escalated": bool(s.get("escalated_from"))} for s in trace if s.get("event") == "handoff" and s.get("agent")]
        r["cost"] = estimate(r["input_tokens"], r["output_tokens"], trace, price)
    month = utc_now()[:7]
    month_cost = None
    if price:
        month_cost = 0.0
        for row in conn.execute("SELECT conversation_id, input_tokens, output_tokens, trace_json FROM agent_runs WHERE substr(started_at,1,7)=?", (month,)):
            if mine(row):
                month_cost += estimate(row["input_tokens"], row["output_tokens"], json.loads(row["trace_json"]), price)["total_usd"]
    rates = "; ".join(f"{p['label'] or model} ${p['input']:g} / ${p['output']:g}" for model, p in price["models"].items()) if price else ""
    note = ("Estimated from measured tokens and Athena bytes at configured list prices per million input / output tokens "
            f"({rates}; cached input at the cache rates) and Athena ${price['athena_per_tb']:g} per TB with a 10 MB minimum per query. "
            "Not your AWS invoice: discounts, taxes and Lambda/AgentCore usage are not included." if price else
            "Tokens are measured. Dollar cost is not shown because CostLens has no price for this site's model. An operator can set COSTLENS_MODEL_PRICES.")
    return {"cloud": clouds.current(), "last_30_days": {**t, "failed": t["runs"] - t["ok"], "median_ms": durations[len(durations) // 2] if durations else None},
            "tokens_this_month": tokens_this_month(conn), "monthly_token_cap": monthly_token_cap(), "runs": runs,
            "cost_this_month_usd": round(month_cost, 2) if month_cost is not None else None, "pricing": price, "cost_note": note}


# ------------------------------------------------------------------ reports

def save_report(conn, user_id: str, run_id: int, title: str = "") -> int:
    run = conn.execute("SELECT * FROM agent_runs WHERE id=? AND user_id=? AND status='ok'", (run_id, user_id)).fetchone()
    if not run:
        raise SessionError("only a finished answer of yours can be saved as a report")
    if conn.execute("SELECT COUNT(*) FROM reports WHERE user_id=?", (user_id,)).fetchone()[0] >= MAX_REPORTS:
        raise SessionError(f"the limit is {MAX_REPORTS} reports")
    from .. import clouds
    name = (title.strip() or run["question"])[:120]
    made = conn.execute("INSERT INTO reports(user_id, title, question, answer, trace_json, evidence_json, created_at) VALUES (?,?,?,?,?,?,?)",
                        (user_id, name, run["question"], run["answer"], run["trace_json"], run["evidence_json"], utc_now())).lastrowid
    clouds.mark(conn, "report", made)
    return made


def list_reports(conn, user_id: str) -> list[dict]:
    from ..clouds import keep
    return keep(conn, "report", [dict(r) for r in conn.execute("SELECT id, title, question, created_at FROM reports WHERE user_id=? ORDER BY id DESC", (user_id,))])


def get_report(conn, user_id: str, report_id: int) -> dict | None:
    from .. import clouds
    row = conn.execute("SELECT * FROM reports WHERE id=? AND user_id=?", (report_id, user_id)).fetchone()
    if not row or clouds.owner(conn, "report", report_id) != clouds.current():  # its queries run against its own cloud
        return None
    current = []
    for e in json.loads(row["evidence_json"]):
        try:
            from .. import cloud_app
            result = cloud_app.query(e["query"]) if cloud_app.enabled() else engine.run(conn, CostQuery.from_dict(e["query"]))
            current.append({"title": e["title"], "query": e["query"], "status": result.get("status"),
                            "summary": result.get("summary") or result.get("reason", "")})
        except QueryError as exc:
            current.append({"title": e["title"], "query": e["query"], "status": "error", "summary": str(exc)})
    out = {k: row[k] for k in ("id", "title", "question", "answer", "created_at")}
    return {**out, "trace": json.loads(row["trace_json"]), "current": current,
            "note": "The saved answer is from the date shown. Current figures are recalculated from "
                    + ("the Azure cost export now." if clouds.is_azure() else "CUR now.")}


def delete_report(conn, user_id: str, report_id: int) -> bool:
    from .. import clouds
    if clouds.owner(conn, "report", report_id) != clouds.current():
        return False
    clouds.forget(conn, "report", report_id)
    return conn.execute("DELETE FROM reports WHERE id=? AND user_id=?", (report_id, user_id)).rowcount > 0


def purge(conn, days: int = DEFAULT_RETENTION_DAYS) -> int:
    """Delete chats and traces past the retention window. Reports are kept until a person deletes them."""
    if days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
    removed = conn.execute("DELETE FROM conversations WHERE updated_at < ?", (cutoff,)).rowcount
    return removed + conn.execute("DELETE FROM agent_runs WHERE started_at < ?", (cutoff,)).rowcount
