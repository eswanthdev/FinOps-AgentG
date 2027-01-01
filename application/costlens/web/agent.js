/* CostLens: conversations, memory, reports and agent runs. All data is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  function el(...a) { return U().h(...a); }
  function page(id, title, sub) {
    const p = document.getElementById(id);
    p.textContent = "";
    p.appendChild(el("div", { class: "page-head" }, el("h2", { text: title }), el("p", { class: "muted", text: sub })));
    return p;
  }
  function empty(text) { return el("div", { class: "empty-pins" }, el("p", { text })); }
  function failed(p, e) { p.appendChild(el("div", { class: "notice error", text: e.message })); }

  async function renderConversations() {
    const p = page("conversationsPage", "Conversations", "Your saved chats. They are removed after 90 days.");
    let d;
    try { d = await U().api("/api/conversations"); } catch (e) { return failed(p, e); }
    if (!d.conversations.length) return p.appendChild(empty("No conversations yet."));
    p.appendChild(el("div", { class: "stack" }, d.conversations.map(c => el("div", { class: "panel agent-row", "data-conversation": c.id },
      el("div", {}, el("strong", { text: c.title }), el("div", { class: "muted", text: U().fmtTs(c.updated_at) })),
      el("div", { class: "agent-actions" },
        el("button", { class: "btn", type: "button", text: "Continue", onclick: () => U().openConversation(c.id) }),
        el("button", { class: "btn danger", type: "button", text: "Delete", onclick: async () => {
          try { await U().api("/api/conversations/" + c.id, { method: "DELETE", body: {} }); renderConversations(); } catch (e) { U().toast(e.message); } } }))))));
  }

  // Memory. The shared part is what an administrator tells every agent about the environment: what each account is, who owns it,
  // and notes. It reaches Ask, Optimize and Show/chargeback. Each person's own notes stay below it.
  const memory = { search: "", all: false };
  async function renderMemory() {
    const cloud = (U().state || {}).cloud || "aws";
    const what = { azure: "subscription", gcp: "project" }[cloud] || "account";
    const p = document.getElementById("memoryPage");
    p.replaceChildren(U().memoryHead("memory"));
    let d, mine;
    try { [d, mine] = await Promise.all([U().api("/api/environment"), U().api("/api/memories")]); } catch (e) { return failed(p, e); }
    const post = async (path, body, done) => { try { await U().api(path, { method: "POST", body }); U().toast(done); renderMemory(); } catch (e) { U().toast(e.message); } };
    const envName = k => d.environments[k] || "";
    const said = f => [envName(f.environment), f.shared ? "Shared by every team" : "", f.owner ? `Owner: ${f.owner}` : "", f.product ? `Product: ${f.product}` : ""].filter(Boolean).join(" · ");
    const hint = h => [h.environment ? envName(h.environment).toLowerCase() : "", h.shared ? "shared by every team" : ""].filter(Boolean).join(" and ");

    const c = d.counts;
    p.appendChild(el("div", { class: "mem-top" }, el("div", null, el("span", { class: "glance-label", text: `${what}s described` }), el("div", { class: "mem-count", text: `${c.stated} of ${c.accounts}` })),
      el("p", { class: "muted", text: c.suggested ? `${c.suggested} more ${c.suggested === 1 ? "has a name that suggests" : "have names that suggest"} what ${c.suggested === 1 ? "it is" : "they are"}. A suggestion counts for nothing until ${d.can_edit ? "you confirm it" : "an administrator confirms it"}.`
        : d.can_edit ? "Nothing is guessed: an agent goes by what is stated here, and by the name only where nothing is stated." : "Only an administrator can change this." })));

    const row = a => {
      const f = a.stated || { environment: "", shared: false, owner: "", product: "" }, title = a.name && a.name !== a.account ? `${a.name} (${a.account})` : a.account;
      if (!d.can_edit) return el("div", { class: "panel mem-row", "data-account": a.account }, el("strong", { text: title }), el("span", { class: a.stated ? "" : "muted", text: a.stated ? said(f) : a.suggested ? `Not described. Its name suggests ${hint(a.suggested)}.` : "Not described." }));
      const env = el("select", { "aria-label": `Environment of ${title}` }, el("option", { value: "", text: "Not stated" }), Object.entries(d.environments).map(([k, v]) => el("option", { value: k, text: v })));
      env.value = f.environment;
      const shared = el("input", { type: "checkbox", "aria-label": `${title} is shared by every team` }); shared.checked = f.shared;
      const owner = el("input", { type: "text", maxlength: "80", value: f.owner, placeholder: "Owner", "aria-label": `Owner of ${title}` });
      const product = el("input", { type: "text", maxlength: "80", value: f.product, placeholder: "Product", "aria-label": `Product of ${title}` });
      const save = fact => post("/api/environment/account", { fact: Object.assign({ account: a.account }, fact) }, `Saved for ${title}`);
      return el("div", { class: "panel mem-row", "data-account": a.account },
        el("div", { class: "mem-name" }, el("strong", { text: title }), a.known ? null : el("span", { class: "muted", text: "Not in the bill now" })),
        el("div", { class: "mem-fields" }, env, el("label", { class: "mem-check" }, shared, el("span", { text: "Shared by every team" })), owner, product,
          el("button", { class: "btn", type: "button", text: "Save", onclick: () => save({ environment: env.value, shared: shared.checked, owner: owner.value, product: product.value }) })),
        a.suggested ? el("div", { class: "mem-hint" }, el("span", { class: "muted", text: `Its name suggests ${hint(a.suggested)}.` }),
          el("button", { class: "btn small", type: "button", text: "Confirm", onclick: () => save({ environment: a.suggested.environment || f.environment, shared: a.suggested.shared || f.shared, owner: f.owner, product: f.product }) })) : null,
        fromPage(a.account, title));
    };
    // What a page of the documentation says about an account: shown with its sentence, stated only when an administrator accepts.
    const pages = d.pages || { suggestions: {}, repositories: 0, confluence: { connected: false, spaces: [] }, read: null };
    const fromPage = (account, title) => {
      const s = pages.suggestions[account];
      if (!s) return null;
      const decide = accept => post("/api/environment/suggestions/decide", { id: s.id, accept }, accept ? `Saved for ${title}` : "Dismissed; it will not be suggested again");
      return el("div", { class: "mem-hint mem-page", "data-page-suggestion": account },
        el("span", { text: `A page says: ${said(s)}.` }), el("q", { class: "muted", text: s.evidence }),
        s.url ? el("a", { class: "muted", href: s.url, target: "_blank", rel: "noopener noreferrer", text: `${s.source}: ${s.title}` }) : el("span", { class: "muted", text: `${s.source}: ${s.title}` }),
        el("span", { class: "mem-page-do" }, el("button", { class: "btn small", type: "button", text: "Accept", onclick: () => decide(true) }), el("button", { class: "btn-ghost", type: "button", text: "Dismiss", onclick: () => decide(false) })));
    };
    const readPages = async button => {
      button.disabled = true; button.textContent = "Reading the pages…";
      try { const done = await U().api("/api/environment/suggestions/read", { method: "POST", body: {} }); U().toast(done.suggestions ? `${done.suggestions} suggestion${done.suggestions === 1 ? "" : "s"} from your documentation` : "The pages say nothing new about these " + what + "s"); }
      catch (e) { U().toast(e.message); }
      renderMemory();
    };
    const list = el("div", { class: "stack mem-list" });
    const draw = () => {
      const q = memory.search.trim().toLowerCase();
      const found = d.accounts.filter(a => !q || (a.name + " " + a.account).toLowerCase().includes(q));
      const shown = memory.all || q ? found : found.slice(0, 5);
      list.replaceChildren(...(shown.length ? shown.map(row) : [empty(d.accounts.length ? "No account matches." : `No ${what} is in the bill yet.`)]),
        found.length > shown.length ? el("button", { class: "btn-ghost", type: "button", text: `Show all ${found.length}`, onclick: () => { memory.all = true; draw(); } }) : "");
    };
    const search = el("input", { type: "search", value: memory.search, placeholder: `Search ${d.accounts.length} ${what}s`, "aria-label": `Search ${what}s`, oninput: e => { memory.search = e.target.value; draw(); } });
    p.appendChild(el("h3", { class: "mem-head", text: `What each ${what} is` }));
    const sources = pages.repositories || (pages.confluence.connected && pages.confluence.spaces.length);
    if (d.can_edit && sources) p.appendChild(el("div", { class: "mem-docs" },
      el("button", { class: "btn", type: "button", text: "Read the documentation now", onclick: e => readPages(e.currentTarget) }),
      el("span", { class: "muted", text: pages.read ? `Last read ${U().fmtTs(pages.read.at)}: ${pages.read.mentions} mention${pages.read.mentions === 1 ? "" : "s"} found. Read again every week.` : "Your connected repositories and Confluence spaces are read for what they say about each " + what + "; again every week." }),
      pages.read && pages.read.notes.length ? el("span", { class: "muted", text: pages.read.notes.join(" ") }) : null));
    if (d.accounts.length > 5) p.appendChild(el("div", { class: "agent-add" }, search));
    p.appendChild(list);
    draw();

    p.appendChild(el("h3", { class: "mem-head", text: "Notes for every agent" }));
    if (d.can_edit) {
      const note = el("input", { type: "text", maxlength: "300", placeholder: "e.g. The checkout product runs in the payments and orders accounts", "aria-label": "New note for every agent" });
      p.appendChild(el("div", { class: "create-box agent-add" }, note, el("button", { class: "btn primary", type: "button", text: "Tell every agent",
        onclick: () => { if (note.value.trim()) post("/api/environment/notes", { text: note.value }, "Every agent now knows this"); } })));
    }
    p.appendChild(d.notes.length ? el("div", { class: "stack agent-list" }, d.notes.map(n => el("div", { class: "panel agent-row", "data-note": n.id }, el("span", { text: n.text }),
      d.can_edit ? el("button", { class: "btn danger", type: "button", text: "Forget", onclick: async () => {
        try { await U().api("/api/environment/notes/" + n.id, { method: "DELETE", body: {} }); renderMemory(); } catch (e) { U().toast(e.message); } } }) : null)))
      : empty(d.can_edit ? "No notes yet. Describe your products, their components and anything an agent should know." : "An administrator has not added notes yet."));

    p.appendChild(el("h3", { class: "mem-head", text: "Your own notes" }));
    p.appendChild(el("p", { class: "muted", text: "Only for your questions in Ask, here or by saying “remember that …” in chat. Amounts are not kept, because they go stale." }));
    const input = el("input", { type: "text", maxlength: "300", placeholder: "e.g. I care about production accounts first", "aria-label": "New memory" });
    p.appendChild(el("div", { class: "create-box agent-add" }, input, el("button", { class: "btn primary", type: "button", text: "Remember",
      onclick: () => { if (input.value.trim()) post("/api/memories", { text: input.value }, "Remembered"); } })));
    p.appendChild(mine.memories.length ? el("div", { class: "stack agent-list" }, mine.memories.map(m => el("div", { class: "panel agent-row", "data-memory": m.id }, el("span", { text: m.text }),
      el("button", { class: "btn danger", type: "button", text: "Forget", onclick: async () => {
        try { await U().api("/api/memories/" + m.id, { method: "DELETE", body: {} }); renderMemory(); } catch (e) { U().toast(e.message); } } }))))
      : empty("Nothing remembered yet."));
    p.appendChild(U().how("How Memory is used", `Ask is given these facts and notes with every question. Optimize goes by the stated environment for its non-production rules and guesses from the name only where nothing is stated. Show/chargeback treats the cost of a ${what} marked shared as a shared cost. A note describes the environment and cannot change an agent's rules.`));
  }

  function markdown(r) {
    const lines = [`# ${r.title}`, "", `Saved: ${r.created_at}`, "", `Question: ${r.question}`, "", r.answer, "", "## Current figures"];
    r.current.forEach(c => lines.push(`- ${c.title}: ${c.summary}`));
    lines.push("", "## What the agent did");
    r.trace.filter(t => t.tool || t.event === "handoff").forEach(t => lines.push(t.event === "handoff" ? `- Coordinator → ${t.agent} (${t.status})` : `- ${t.agent ? t.agent + ": " : ""}${t.tool} (${t.status})`));
    return lines.join("\n");
  }

  async function openReport(id) {
    const p = page("reportsPage", "Report", (U().state || {}).cloud === "azure" ? "Saved answer, with current figures recalculated from the Azure cost export." : "Saved answer, with current figures recalculated from CUR.");
    let r;
    try { r = await U().api("/api/reports/" + id); } catch (e) { return failed(p, e); }
    const download = () => { const a = el("a", { href: URL.createObjectURL(new Blob([markdown(r)], { type: "text/markdown" })), download: `costlens-report-${r.id}.md` }); a.click(); URL.revokeObjectURL(a.href); };
    p.appendChild(el("div", { class: "card", "data-report-detail": r.id },
      el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: r.title }), el("div", { class: "card-range", text: "Saved " + U().fmtTs(r.created_at) }))),
      el("p", { class: "msg-text inv-answer gov-pad", text: r.answer }),
      el("div", { class: "notice neutral", text: r.note }),
      el("div", { class: "gov-pad" }, r.current.map(c => el("div", { class: "opt-section" }, el("h4", { text: c.title }), el("p", { text: c.summary }),
        el("button", { class: "btn", type: "button", text: "Open in Visualize", onclick: () => U().openQuery(c.query, r.title) })))),
      el("div", { class: "card-foot" },
        el("button", { class: "btn", type: "button", text: "Download Markdown", onclick: download }),
        el("button", { class: "btn", type: "button", text: "All reports", onclick: renderReports }),
        el("button", { class: "btn danger", type: "button", text: "Delete", onclick: async () => {
          try { await U().api("/api/reports/" + r.id, { method: "DELETE", body: {} }); renderReports(); } catch (e) { U().toast(e.message); } } }))));
  }

  async function renderReports() {
    const p = page("reportsPage", "Reports", "Saved investigations. Each one keeps its queries, so it can show current figures.");
    let d;
    try { d = await U().api("/api/reports"); } catch (e) { return failed(p, e); }
    if (!d.reports.length) return p.appendChild(empty("No reports yet. Save one from an agent answer."));
    p.appendChild(el("div", { class: "stack" }, d.reports.map(r => el("div", { class: "panel agent-row", "data-report": r.id },
      el("div", {}, el("strong", { text: r.title }), el("div", { class: "muted", text: U().fmtTs(r.created_at) })),
      el("button", { class: "btn", type: "button", text: "Open", onclick: () => openReport(r.id) })))));
  }

  async function renderRuns() {
    const p = page("runsPage", "Agent runs", "What the agent did, how long it took and how many tokens it used.");
    let d;
    try { d = await U().api("/api/agent/runs"); } catch (e) { return failed(p, e); }
    const t = d.last_30_days;
    const usd = v => v == null ? "—" : v < 0.01 && v > 0 ? "< $0.01" : "$" + v.toFixed(v < 1 ? 3 : 2);
    p.appendChild(el("div", { class: "card" }, el("div", { class: "kpis" },
      U().kpi("Runs, 30 days", String(t.runs), `${t.failed} failed`, t.failed ? "up" : ""),
      U().kpi("Median time", t.median_ms === null ? "—" : `${(t.median_ms / 1000).toFixed(1)} s`, `${t.repaired} needed a repair`),
      U().kpi("Tokens this month", d.tokens_this_month.toLocaleString(), `limit ${d.monthly_token_cap.toLocaleString()}`),
      U().kpi("Est. cost this month", d.cost_this_month_usd == null ? "Not configured" : usd(d.cost_this_month_usd),
        d.pricing ? "model tokens + Athena, at list prices" : "no price for this model yet"),
      U().kpi("Feedback", `${t.thumbs_up} up / ${t.thumbs_down} down`, "from users")),
      el("div", { class: "notice neutral", text: d.cost_note })));
    if (!d.runs.length) return p.appendChild(empty("No agent runs yet."));
    const tools = list => Object.entries(list.reduce((m, t) => (m[t] = (m[t] || 0) + 1, m), {}))
      .map(([t, n]) => n > 1 ? `${t} ×${n}` : t).join(", ") || "none";
    p.appendChild(el("div", { class: "tbl-wrap agent-table" }, el("table", { class: "tbl" },
      el("thead", {}, el("tr", {}, ["Time", "Status", "Est. cost", "Agents", "Tools", "Turns", "Tokens (in / out)", "Seconds"].map(x => el("th", { text: x })))),
      el("tbody", {}, d.runs.map(r => el("tr", { "data-run": r.id, title: r.note },
        el("td", { text: U().fmtTs(r.started_at) }), el("td", {}, U().statusPill(r.status === "ok" ? "active" : "failed")),
        el("td", { class: "num", text: r.cost ? usd(r.cost.total_usd) : "—",
          title: r.cost ? `Model ${usd(r.cost.model_usd)}${Object.keys(r.cost.by_model || {}).length ? " (" + Object.entries(r.cost.by_model).map(([m, v]) => m + " " + usd(v)).join(", ") + ")" : ""} · Athena ${usd(r.cost.athena_usd)} (${r.cost.athena_queries} queries, ${(r.cost.athena_bytes / 1e6).toFixed(1)} MB)` : "" }),
        el("td", { text: (r.routes && r.routes.length ? r.routes.map(x => {
            const name = x.agent.charAt(0).toUpperCase() + x.agent.slice(1);
            const model = x.tier === "code" ? "code" : x.model ? (window.CostLensModelName ? window.CostLensModelName(x.model) : x.model) : "";
            return model ? `${name} (${model}${x.escalated ? ", escalated" : ""})` : name;
          }) : (r.agents || []).map(a => a.charAt(0).toUpperCase() + a.slice(1))).join(", ") || "—" }),
        el("td", { text: tools(r.tools) }), el("td", { text: String(r.turns) }),
        el("td", { text: `${(r.input_tokens + r.output_tokens).toLocaleString()} (${r.input_tokens.toLocaleString()} / ${r.output_tokens.toLocaleString()})` }),
        el("td", { text: (r.duration_ms / 1000).toFixed(1) })))))));
  }

  function runActions(resp) {
    const rate = v => async () => {
      try { await U().api(`/api/agent/runs/${resp.run_id}/feedback`, { method: "POST", body: { rating: v } }); U().toast("Thanks for the feedback"); } catch (e) { U().toast(e.message); }
    };
    return el("div", { class: "followups agent-feedback" },
      el("button", { class: "followup", type: "button", text: "Save as report", onclick: async () => {
        try { await U().api("/api/reports", { method: "POST", body: { run_id: resp.run_id } }); U().toast("Saved to Reports"); } catch (e) { U().toast(e.message); } } }),
      el("button", { class: "followup", type: "button", text: "Good answer", onclick: rate(1) }),
      el("button", { class: "followup", type: "button", text: "Bad answer", onclick: rate(-1) }));
  }

  // Memory has two parts: what each account is, and the map of what is deployed, which an administrator can correct.
  U().memoryHead = active => {
    const cloud = (U().state || {}).cloud || "aws", what = { azure: "subscription", gcp: "project" }[cloud] || "account";
    const tab = (view, text) => el("button", { class: "mem-tab" + (view === active ? " active" : ""), type: "button", "aria-pressed": String(view === active), text, onclick: () => U().showView(view) });
    return el("div", { class: "page-head mem-page-head" }, el("h2", { text: "Memory" }),
      el("p", { class: "muted", text: `What every agent knows about this environment. Ask, Optimize and Show/chargeback go by it, so tell it what no bill says: which ${what}s are production, which are shared, who owns them, and what each application really is.` }),
      el("div", { class: "mem-tabs", role: "group", "aria-label": "Memory" }, tab("memory", "Environment"), tab("topology", "Topology")));
  };

  window.CostLensAgent = { renderConversations, renderMemory, renderReports, renderRuns, runActions };
})();
