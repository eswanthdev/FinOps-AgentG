"""The one answer every door draws from: the Ask tab's own plan and query results, shaped for a small space.

The fixed planner (agent/dashboard_plan.py) turns the question into validated queries and the query engine answers them, exactly
as the Ask tab does. Every amount here is a display string the engine wrote; nothing is added up or rounded again. A question the
planner cannot chart is answered in words: by the planner's own sentence, or by the read-only investigator when a model is on.
"""
from __future__ import annotations

from urllib.parse import quote

MAX_ROWS, MAX_FOLLOW_UPS, MAX_POINTS, MAX_SERIES = 5, 3, 62, 5
PAGES = {"activity": "the Activity page", "aicost": "AI costs, in the AI providers workspace", "whatif": "What-if, under Optimize"}


def link(site: str, cloud: str, question: str) -> str:
    """The address that opens this question in CostLens. Sign-in keeps an address of up to 200 characters, so a long question is cut."""
    if not site:
        return ""
    words = " ".join(question.split())
    while len(quote(words, safe="")) > 180:  # "/?ask=azure&q=" and the question stay within what sign-in keeps
        words = words[:-1]
    return f"{site.rstrip('/')}/?ask={cloud}&q={quote(words, safe='')}"


def _words(status: str, sentence: str, cloud: str, site: str, question: str, **more) -> dict:
    return {"status": status, "cloud": cloud, "title": "", "sentence": " ".join(str(sentence or "").split())[:1500], "number": None, "rows": [], "moved": [],
            "chart": None, "as_of": None, "notes": [], "follow_ups": [], "link": link(site, cloud, question), "query": None, **more}


def _number(result: dict) -> dict:
    if result["kind"] == "variance":
        up = not str(result["delta_display"]).startswith("-")
        return {"value": result["current"]["total_display"], "label": result["current"]["label"],
                "change": f"{result['delta_display']} ({'+' if up else ''}{result['delta_pct']}%)" if result.get("delta_pct") is not None else result["delta_display"],
                "compared": result["baseline"]["label"], "direction": "up" if up else "down"}
    compared = result.get("comparison") or {}
    change = compared.get("change_pct")
    up = change is not None and not str(change).startswith("-")
    return {"value": result["total_display"], "label": result.get("range_label") or "",
            "change": f"{'+' if up else ''}{change}%" if change is not None else "", "compared": compared.get("label") or "",
            "direction": "" if change is None else "up" if up else "down"}


def _chart(result: dict) -> dict | None:
    """The engine's own series, in cents as it gave them. More than one day: lines over time. One total: a bar per group."""
    series = [s for s in result.get("series") or [] if s.get("values_cents")][:MAX_SERIES]
    buckets = result.get("buckets") or []
    if not series or not buckets:
        return None
    if len(buckets) > 1:
        keep = slice(-MAX_POINTS, None)
        return {"kind": "line", "title": result.get("title") or "", "axis": result.get("metric_label") or "", "x": [str(b) for b in buckets[keep]],
                "series": [{"name": str(s["name"])[:60], "cents": [int(c) for c in s["values_cents"][keep]]} for s in series]}
    return {"kind": "bars", "title": result.get("title") or "", "axis": result.get("metric_label") or "",
            "x": [str(s["name"])[:60] for s in series], "series": [{"name": result.get("group_label") or "", "cents": [int(s["values_cents"][0]) for s in series]}]}


def build(plan: dict, results: dict[str, dict], cloud: str, site: str, question: str) -> dict:
    """The answer from a plan and the results of its queries (by widget id). Pure: no query runs here."""
    asked = [w for w in plan.get("widgets") or [] if w.get("query") and results.get(w["id"], {}).get("status") == "ok"]
    if not asked:
        failed = next((r for r in results.values() if r.get("reason")), {})
        return _words("no_data", failed.get("reason") or "There is no data for this question yet.", cloud, site, question)
    lead = results[asked[0]["id"]]
    trend = next((results[w["id"]] for w in asked if results[w["id"]]["kind"] != "variance"), None)
    change = next((results[w["id"]] for w in asked if results[w["id"]]["kind"] == "variance"), None)
    rows = ([{"name": str(s["name"])[:80], "value": s["total_display"], "share": f"{s['share_pct']}%" if s.get("share_pct") is not None else ""}
             for s in (trend.get("series") or [])[:MAX_ROWS]] if trend else [])
    moved = ([{"name": str(r["name"])[:80], "value": ("" if str(r["delta_display"]).startswith("-") else "+") + r["delta_display"],
               "share": f"{'' if str(r['change_pct']).startswith('-') else '+'}{r['change_pct']}%" if r.get("change_pct") is not None else ""}
              for r in (change.get("rows") or [])[:3] if r.get("delta_cents")] if change else [])
    coverage = lead.get("coverage") or {}
    notes = [str(n)[:300] for n in [*(plan.get("notes") or []), *(lead.get("warnings") or [])]][:3]
    return {"status": "ok", "cloud": cloud, "title": str(plan.get("title") or lead.get("title") or "")[:120], "sentence": str(lead.get("summary") or "")[:1500],
            "number": _number(lead), "rows": rows, "moved": moved, "chart": _chart(trend) if trend else None, "as_of": coverage.get("data_through"),
            "notes": notes, "follow_ups": [], "link": link(site, cloud, question), "query": plan.get("query")}


def answer(orch, question: str, user_id: str, cloud: str, site: str = "", previous: dict | None = None, conversation_id: str | None = None) -> dict:
    """Answer one question the way the Ask tab does. At most two queries run: the view asked for, and what changed."""
    from ..agent.orchestrator import model_mode
    question = " ".join(str(question or "").split())[:500]
    plan = orch.plan_dashboard({"question": question, **({"previous": previous} if previous else {}), **({"conversation_id": conversation_id} if conversation_id else {})}, user_id)
    status = plan.get("status")
    if status in PAGES:
        return _words("page", f"This is answered on {PAGES[status]} in CostLens. Open it there to see the full view.", cloud, site, question, conversation_id=plan.get("conversation_id"))
    if status != "ok":
        if status in ("clarify", "module") and question and model_mode().get("mode") == "model":  # words from the read-only investigator, with its own evidence
            said = orch.ask(question, previous, user_id=user_id, conversation_id=conversation_id)
            return _words("words", said.get("message") or plan.get("message"), cloud, site, question, conversation_id=said.get("conversation_id"),
                          follow_ups=[str(s)[:120] for s in said.get("suggestions") or []][:MAX_FOLLOW_UPS])
        return _words(status or "clarify", plan.get("message") or "I could not answer that.", cloud, site, question, conversation_id=plan.get("conversation_id"),
                      follow_ups=[str(s)[:120] for s in plan.get("suggestions") or []][:MAX_FOLLOW_UPS])
    results, ideas = {}, []
    for widget in [w for w in plan["widgets"] if w.get("query")][:2]:
        ran = orch.run_query(widget["query"])
        results[widget["id"]] = ran["result"]
        ideas += [s for s in ran.get("suggestions") or [] if s not in ideas]
    found = build(plan, results, cloud, site, question)
    found["follow_ups"] = [str(s)[:120] for s in [*(plan.get("suggestions") or []), *ideas]][:MAX_FOLLOW_UPS]
    found["conversation_id"] = plan.get("conversation_id")
    return found
