/* CostLens: the investigator's chat card. Model text is inserted with textContent only. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  function el(...a) { return U().h(...a); }

  const title = name => name.charAt(0).toUpperCase() + name.slice(1);
  const modelName = id => {
    const m = /claude-([a-z]+)-(\d+)(?:-(\d+))?/.exec(id || "");
    return m ? title(m[1]) + " " + m[2] + (m[3] ? "." + m[3] : "") : (id || "");
  };
  window.CostLensModelName = modelName;

  // The model marks key figures with **bold**. Everything stays text: no HTML is ever read from it.
  const marked = text => String(text || "").split(/\*\*([^*\n]+)\*\*/).map((part, i) => i % 2 ? el("strong", { text: part }) : document.createTextNode(part));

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
    body.appendChild(el("p", { class: "msg-text inv-answer" }, marked(resp.message)));
    body.appendChild(el("p", { class: "muted", text: (resp.tokens===0 ? "Calculated from billing evidence. Nothing was changed." : "Written by a model. Every amount was checked against tool results. Nothing was changed.") + (resp.memories_used ? ` Used ${resp.memories_used} of your memories.` : "") }));
    if (resp.run_id) body.appendChild(window.CostLensAgent.runActions(resp));
    if (resp.evidence_queries.length) body.appendChild(el("div", { class: "followups" }, resp.evidence_queries.map(e =>
      el("button", { class: "followup", type: "button", text: "Open evidence: " + e.title, onclick: () => U().openQuery(e.query, "Evidence: " + e.title) }))));
    body.appendChild(steps(resp));
  }

  window.CostLensInvestigate = { render };
})();
