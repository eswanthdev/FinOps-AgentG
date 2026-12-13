/* CostLens: the investigator's chat card. Model text is inserted with textContent only. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  function el(...a) { return U().h(...a); }

  const ROLES = { visualize: "Spend, trends and billing coverage", optimize: "Savings recommendations", operate: "Governance and action plans" };
  const title = name => name.charAt(0).toUpperCase() + name.slice(1);
  const pillClass = status => status === "ok" ? "on_track" : status === "skipped" ? "dismissed" : status === "partial" ? "acknowledged" : "failed";
  const modelName = id => {
    const m = /claude-([a-z]+)-(\d+)(?:-(\d+))?/.exec(id || "");
    return m ? title(m[1]) + " " + m[2] + (m[3] ? "." + m[3] : "") : (id || "");
  };
  const money = v => v == null ? "" : v > 0 && v < 0.001 ? "< $0.001" : "$" + v.toFixed(3);
  window.CostLensModelName = modelName;

  function agentsPanel(resp) {
    const info = resp.coordinator;
    if (!info || !Array.isArray(resp.agents)) return null;
    const used = Object.fromEntries(resp.agents.map(a => [a.agent, a]));
    const byAgent = (resp.estimated_cost && resp.estimated_cost.by_agent) || {};
    const rows = info.available.map(name => {
      const a = used[name];
      const tokens = a ? (a.input_tokens || 0) + (a.output_tokens || 0) + (a.cache_read_tokens || 0) + (a.cache_write_tokens || 0) : 0;
      const scanned = a && a.athena_bytes ? (a.athena_bytes >= 1e6 ? (a.athena_bytes / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(a.athena_bytes / 1e3)) + " KB") : "";
      const route = !a ? "" : a.tier === "code" ? "No model: answered by code" :
        a.model ? `Model: ${modelName(a.model)} (${a.tier} tier: ${a.route_reason || ""})` : "";
      const escalated = a && a.escalated_from ? `Escalated from ${modelName(a.escalated_from.model)} after it ${a.escalated_from.reason === "rejected" ? "failed the money check" : "failed (" + a.escalated_from.reason + ")"}` : "";
      const cached = a && a.cache_read_tokens ? `${a.cache_read_tokens.toLocaleString()} cached` : "";
      const detail = !a ? "Not needed for this question" :
        [a.seconds != null ? a.seconds + " s" : "", a.tools && a.tools.length ? "tools: " + a.tools.join(", ") : "no tool calls",
         scanned ? "Athena " + scanned + " scanned" : "", tokens ? tokens.toLocaleString() + " tokens" + (cached ? " (" + cached + ")" : "") : "",
         byAgent[name] != null ? "est. " + money(byAgent[name]) : "", a.note || a.limitation || ""].filter(Boolean).join(" · ");
      return el("div", { class: "inv-agent", "data-agent": name },
        el("div", { class: "inv-agent-head" }, el("strong", { text: title(name) + " specialist" }),
          el("span", { class: "status-pill st-" + pillClass(a ? a.status : "skipped"), text: a ? a.status.replace("_", " ") : "skipped" }),
          a && a.model ? el("span", { class: "status-pill st-dismissed", text: modelName(a.model) }) : null),
        el("div", { class: "inv-agent-role", text: ROLES[name] || "" }),
        a && a.task ? el("div", { class: "inv-input", text: "Task: " + a.task }) : null,
        route ? el("div", { class: "inv-input", text: route }) : null,
        escalated ? el("div", { class: "inv-input", text: escalated }) : null,
        el("div", { class: "inv-input", text: detail }));
    });
    const total = (resp.input_tokens || 0) + (resp.output_tokens || 0) + (resp.cache_read_tokens || 0) + (resp.cache_write_tokens || 0);
    const cost = resp.estimated_cost;
    const costText = cost ? ` · est. ${cost.total_usd < 0.01 ? "< $0.01" : "$" + cost.total_usd.toFixed(3)}` : "";
    return el("details", { class: "calc panel inv-agents", open: true },
      el("summary", { text: `Agents: Coordinator → ${info.planned.map(title).join(" + ")}` }),
      el("div", { class: "calc-body" },
        el("div", { class: "inv-agent" }, el("div", { class: "inv-agent-head" }, el("strong", { text: "Coordinator" }),
          el("span", { class: "status-pill st-" + pillClass(resp.status), text: resp.status })),
          el("div", { class: "inv-agent-role", text: "Splits the question, routes each part to a specialist and assembles the checked answers" }),
          el("div", { class: "inv-input", text: `Routed to ${info.planned.length} of ${info.available.length} specialists` +
            (resp.seconds != null ? ` · ${resp.seconds} s total` : "") + (total ? ` · ${total.toLocaleString()} tokens total` : "") + costText })),
        el("div", { class: "inv-agent-list" }, rows)));
  }

  function steps(resp) {
    const groups = [];
    for (const t of resp.trace) {
      if (t.event === "handoff") { groups.push({ agent: t.agent, status: t.status, items: [] }); continue; }
      if (!t.tool) continue;
      if (!groups.length || (t.agent && groups[groups.length - 1].agent !== t.agent)) groups.push({ agent: t.agent, status: null, items: [] });
      groups[groups.length - 1].items.push(t);
    }
    const count = groups.reduce((n, g) => n + g.items.length, 0);
    return el("details", { class: "calc panel inv-trace" },
      el("summary", { text: `What the agents did (${count} tool call${count === 1 ? "" : "s"})` }),
      el("div", { class: "calc-body" }, groups.map(g => el("div", {},
        g.agent ? el("div", { class: "inv-agent-head" }, el("strong", { text: "Coordinator → " + title(g.agent) })) : null,
        g.items.length ? el("ol", {}, g.items.map(t => el("li", {},
          el("strong", { text: t.tool }), t.status === "ok" ? "" : " (" + t.status + ")", el("div", { class: "mono inv-input", text: t.input || "" }))))
          : el("p", { class: "inv-input", text: "Answered from evidence already provided; no tool calls." })))));
  }

  function render(body, resp) {
    body.appendChild(el("div", { class: "module-note", text: "Investigation · AI-assisted" }));
    body.appendChild(el("p", { class: "msg-text inv-answer", text: resp.message }));
    body.appendChild(el("p", { class: "muted", text: (resp.tokens===0 ? "Calculated from billing evidence. Nothing was changed." : "Written by a model. Every amount was checked against tool results. Nothing was changed.") + (resp.memories_used ? ` Used ${resp.memories_used} of your memories.` : "") }));
    if (resp.run_id) body.appendChild(window.CostLensAgent.runActions(resp));
    if (resp.evidence_queries.length) body.appendChild(el("div", { class: "followups" }, resp.evidence_queries.map(e =>
      el("button", { class: "followup", type: "button", text: "Open evidence: " + e.title, onclick: () => U().openQuery(e.query, "Evidence: " + e.title) }))));
    const panel = agentsPanel(resp);
    if (panel) body.appendChild(panel);
    body.appendChild(steps(resp));
  }

  window.CostLensInvestigate = { render };
})();
