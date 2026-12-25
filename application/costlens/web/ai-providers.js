/* CostLens AI providers workspace: Anthropic and OpenAI API spend, read from each provider's organisation cost and usage reports.
   Amounts are US dollars, as both providers bill. Everything from the server is inserted as text. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const NAMES = { anthropic: "Anthropic", openai: "OpenAI" };
  let days = 30;

  const count = n => n == null ? "" : n >= 1e9 ? (n / 1e9).toFixed(1) + "B" : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n);
  const pct = p => p == null ? "" : `${p}%`;
  const change = p => p == null ? "No days before to compare" : `${String(p).startsWith("-") ? "" : "+"}${p}% on the ${days} days before`;
  const when = t => t ? U().fmtTs(t) : "never";

  function folded(table, rows, search) {  // five lines first, then all of them; a search when there are many
    const body = table.querySelector("tbody");
    let all = false, term = "";
    const draw = () => {
      const shown = rows.filter(r => !term || r.text.toLowerCase().includes(term));
      body.replaceChildren(...(all || term ? shown : shown.slice(0, 5)).map(r => r.row));
      more.hidden = all || term || shown.length <= 5;
      more.textContent = `Show all ${shown.length}`;
    };
    const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = true; draw(); } });
    const find = search && rows.length > 5 ? el("input", { class: "ai-search", type: "search", placeholder: search, "aria-label": search,
      oninput: e => { term = e.target.value.trim().toLowerCase(); draw(); } }) : null;
    draw();
    return el("div", { class: "aip-block" }, find, el("div", { class: "k8s-scroll" }, table), more);
  }
  function table(heads) {
    return el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, heads.map(([t, num]) => el("th", { class: num ? "ai-num" : null, text: t })))), el("tbody"));
  }
  function section(title, sub, ...body) {
    return el("section", { class: "aip-section" }, el("h3", { text: title }), sub ? el("p", { class: "ai-sub", text: sub }) : null, ...body);
  }
  function periods(redraw) {
    return el("div", { class: "ai-periods", role: "group", "aria-label": "Period" }, [7, 30, 60, 90].map(d =>
      el("button", { class: "ai-period" + (d === days ? " active" : ""), type: "button", "aria-pressed": String(d === days), text: `${d} days`,
        onclick: () => { days = d; redraw(); } })));
  }

  function statusLine(providers) {
    return el("div", { class: "aip-status" }, providers.map(p => el("span", { class: "aip-pill", "data-state": p.state },
      el("b", { text: p.name + " " }),
      p.state === "ok" ? `read ${when(p.refreshed_at)}` : p.state === "error" ? `could not be read: ${p.error}` : p.state === "waiting" ? "key set up, first read within the hour" : "not connected")));
  }

  async function page(holder, provider) {
    const token = holder._a = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading AI provider spend…" }));
    let r;
    try { r = await U().api(`/api/ai-providers?days=${days}${provider ? "&provider=" + provider : ""}`); }
    catch (e) {
      if (holder._a === token) holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => page(holder, provider) })));
      return;
    }
    if (holder._a !== token) return;
    const v = r.view, shown = r.providers.filter(p => !provider || p.provider === provider);
    const redraw = () => page(holder, provider);
    if (!v.has_data) {
      const none = shown.every(p => p.state === "not_connected");
      holder.replaceChildren(periods(redraw), statusLine(shown), el("div", { class: "azure-empty" },
        el("p", { class: "azure-state", text: none ? `${provider ? NAMES[provider] : "No AI provider"} is not connected yet` : `No spend in the last ${days} days` }),
        el("p", { class: "muted", text: none ? "Connect an organisation with an admin key: CostLens reads its cost and usage reports, never prompts or answers."
          : "The provider reported no cost for this period. Pick a longer period, or check the key reads the right organisation." }),
        none ? el("button", { class: "btn", type: "button", text: "Connect a provider", onclick: () => window.CostLensWorkspaces.aiTab("connect") }) : null));
      return;
    }
    window.CostCharts.setCurrency("USD");
    const chart = el("div", { class: "aip-chart" });
    const t = v.tokens;
    const kpis = [U().kpi("Spend", v.total, change(v.change_pct))];
    if (!provider) v.by_provider.forEach(p => kpis.push(U().kpi(p.name, p.cost, `${pct(p.share)} of the spend`)));
    kpis.push(U().kpi("Tokens", count(t.input + t.output + t.cache_read + t.cache_write), `${count(t.input)} in, ${count(t.output)} out${t.requests ? `, ${count(t.requests)} requests` : ""}`));
    kpis.push(U().kpi("Read from cache", t.cached_share == null ? "No data" : pct(t.cached_share), "Share of input tokens served from the prompt cache"));

    const models = table([["Model"], ["Provider"], ["Cost", true], ["Share", true], ["Input", true], ["Output", true], ["Cache reads", true]]);
    const modelRows = v.by_model.map(m => ({ text: `${m.model} ${m.name}`, row: el("tr", {}, el("td", { text: m.model }), el("td", { text: m.name }),
      el("td", { class: "ai-num", text: m.cost }), el("td", { class: "ai-num muted", text: pct(m.share) }),
      el("td", { class: "ai-num", text: count(m.input) }), el("td", { class: "ai-num", text: count(m.output) }), el("td", { class: "ai-num", text: count(m.cache_read) })) }));
    const projects = table([[provider === "anthropic" ? "Workspace" : provider === "openai" ? "Project" : "Workspace or project"], ["Provider"], ["Cost", true], ["Share", true]]);
    const projectRows = v.by_project.map(p => ({ text: `${p.project} ${p.name}`, row: el("tr", {}, el("td", { text: p.project === "default" ? "Default" : p.project }), el("td", { text: p.name }),
      el("td", { class: "ai-num", text: p.cost }), el("td", { class: "ai-num muted", text: pct(p.share) })) }));
    const kinds = table([["Charge"], ["Cost", true], ["Share", true]]);
    const kindRows = v.by_kind.map(k => ({ text: k.label, row: el("tr", {}, el("td", { text: k.label }), el("td", { class: "ai-num", text: k.cost }), el("td", { class: "ai-num muted", text: pct(k.share) })) }));

    holder.replaceChildren(...[
      periods(redraw),
      statusLine(shown),
      el("div", { class: "kpis azure-kpis" }, kpis),
      section("Spend by day", provider ? null : "Anthropic and OpenAI, stacked. Both bill in US dollars.", chart),
      section("By model", "What each model cost, with the tokens behind it.", folded(models, modelRows, "Find a model")),
      section(provider === "openai" ? "By project" : provider === "anthropic" ? "By workspace" : "By workspace or project", "Who spent it: Anthropic workspaces and OpenAI projects.", folded(projects, projectRows, "Find a workspace or project")),
      section("By kind of charge", null, folded(kinds, kindRows)),
      U().how("How this page is made",
        "CostLens reads each provider's organisation cost report and usage report with an admin key, once an hour. It keeps one line per day, model, workspace or project, and kind of charge, for 90 days.",
        "Costs are what the provider reports, in US dollars. Tokens come from the usage report and are shown beside the cost, not used to price it.",
        "No prompt, answer or user name is read. A day the provider has not reported yet is missing, not zero: reports arrive within about an hour.")
    ].filter(Boolean));
    window.CostCharts.render(chart, v.chart, "stacked");
  }

  async function connect(holder) {
    const token = holder._c = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading what is connected…" }));
    let r;
    try { r = await U().api("/api/ai-providers?days=7"); } catch (e) { r = { providers: [] }; }
    if (holder._c !== token) return;
    const steps = {
      anthropic: ["In the Claude Console, open Settings, then Admin keys, and create an admin key (it starts with sk-ant-admin).",
        "Store it in AWS Secrets Manager in CostLens's account, as a secret named costlens/anthropic-admin-key with the value {\"key\": \"…\"}. Paste it there yourself; never in a chat or a ticket.",
        "CostLens reads it once the site is told the secret's name (COSTLENS_ANTHROPIC_ADMIN_SECRET) and may read that one secret."],
      openai: ["In the OpenAI platform, open Organization settings, then Admin keys, and create an admin key with read access to usage.",
        "Store it in AWS Secrets Manager in CostLens's account, as a secret named costlens/openai-admin-key with the value {\"key\": \"…\"}. Paste it there yourself; never in a chat or a ticket.",
        "CostLens reads it once the site is told the secret's name (COSTLENS_OPENAI_ADMIN_SECRET) and may read that one secret."],
    };
    const cards = r.providers.map(p => el("article", { class: "aip-connect", "data-provider": p.provider },
      el("div", { class: "aip-connect-head" }, el("h3", { text: p.name }),
        el("span", { class: "aip-pill", "data-state": p.state, text: { ok: `Connected, read ${when(p.refreshed_at)}`, error: "Could not be read", waiting: "Key set up", not_connected: "Not connected" }[p.state] })),
      p.error ? el("div", { class: "notice error", text: p.error }) : null,
      el("ol", { class: "aip-steps" }, steps[p.provider].map(s => el("li", { text: s }))),
      p.configured ? el("button", { class: "btn-ghost", type: "button", text: "Read now", onclick: async e => {
        e.currentTarget.disabled = true;
        try { await U().api("/api/ai-providers/refresh", { method: "POST", body: {} }); U().toast("Read."); connect(holder); }
        catch (err) { U().toast(err.message); e.currentTarget.disabled = false; }
      } }) : null));
    holder.replaceChildren(...[
      el("p", { class: "ai-sub", text: "CostLens reads only the organisation's cost and usage reports. It never sees prompts, answers or who asked." }),
      el("div", { class: "aip-connect-list" }, cards),
    ]);
  }

  window.CostLensAIProviders = { page, connect };
})();
