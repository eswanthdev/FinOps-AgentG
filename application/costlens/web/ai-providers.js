/* CostLens AI providers workspace: Anthropic and OpenAI API spend, read from each provider's organisation cost and usage reports.
   Amounts are US dollars, as both providers bill. Everything from the server is inserted as text. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const NAMES = { anthropic: "Anthropic", openai: "OpenAI", github_copilot: "GitHub Copilot", m365_copilot: "Microsoft 365 Copilot", cursor: "Cursor" };
  const TOOLS = ["github_copilot", "m365_copilot", "cursor"];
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

  // Seats: who holds one, who used it in the last 30 days, and what the idle ones cost a month
  const priced = t => t.seat_price ? `${t.seat_price} a seat a month${t.price_source === "list" ? " at list price" : t.price_source === "bill" ? ", from the bill" : ""}` : "Seat price not known: set it to price idle seats";
  function seatsOverview(tools) {
    const tbl = table([["Tool"], ["Seats", true], ["Used in 30 days", true], ["Idle", true], ["Idle seats a month", true]]);
    const rows = tools.map(t => ({ text: t.name, row: el("tr", {}, el("td", {}, el("button", { class: "link", type: "button", text: t.name, onclick: () => window.CostLensWorkspaces.aiTab(t.provider) })),
      el("td", { class: "ai-num", text: String(t.seats) }), el("td", { class: "ai-num", text: `${t.used}${t.used_share ? ` (${t.used_share}%)` : ""}` }),
      el("td", { class: "ai-num", text: String(t.idle + t.unassigned) }), el("td", { class: "ai-num", text: t.idle_monthly || (t.idle + t.unassigned ? "price not known" : "") })) }));
    return section("Seats", "AI tools paid per person: seats nobody used in 30 days are the money to win back.", folded(tbl, rows));
  }
  function seatsDetail(t) {
    const kpis = [U().kpi("Seats", String(t.seats), t.bought ? `${t.bought} licences bought` : t.plan || ""),
      U().kpi("Used in 30 days", String(t.used), t.used_share ? `${t.used_share}% of the seats${t.new ? `, ${t.new} new` : ""}` : ""),
      U().kpi("Idle seats", String(t.idle + t.unassigned), t.unassigned ? `${t.idle} not used, ${t.unassigned} bought but not given to anyone` : "No use in 30 days"),
      U().kpi("Idle seats cost", t.idle_monthly || "Not priced", t.idle_monthly
        ? `a month, at ${t.seat_price} a seat${t.price_source === "list" ? " (list price)" : t.price_source === "bill" ? " (from the bill)" : ""}` : priced(t))];
    const tbl = table([["Person"], ["Plan"], ["Last used"], ["Seat since"], ["Ends"]]);
    const rows = t.idle_people.map(x => ({ text: x.user, row: el("tr", {}, el("td", { text: x.user }), el("td", { text: x.plan || "" }),
      el("td", { text: x.last_active ? U().fmtDate(x.last_active.slice(0, 10)) : "Never" }), el("td", { text: x.assigned_at ? U().fmtDate(x.assigned_at.slice(0, 10)) : "" }),
      el("td", { text: x.ending ? U().fmtDate(x.ending.slice(0, 10)) : "" })) }));
    return [el("div", { class: "kpis azure-kpis" }, kpis),
      t.note ? el("div", { class: "notice neutral", text: t.note }) : null,
      section("Idle seats", `${t.idle} seat${t.idle === 1 ? "" : "s"} with no use in the last 30 days${t.more_idle ? `; the first ${t.idle_people.length} are listed` : ""}.`,
        rows.length ? folded(tbl, rows, "Find a person") : el("p", { class: "muted", text: "Every seat was used in the last 30 days." }))];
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
    const tools = r.tools || [], tool = provider && tools.find(t => t.provider === provider);
    if (!v.has_data && (tool || (!provider && tools.length))) {  // seats without a bill in this period (Microsoft 365 Copilot has none)
      holder.replaceChildren(...[periods(redraw), statusLine(shown), ...(tool ? seatsDetail(tool) : [seatsOverview(tools)])].filter(Boolean));
      return;
    }
    if (!v.has_data) {
      const none = shown.every(p => p.state === "not_connected");
      holder.replaceChildren(periods(redraw), statusLine(shown), el("div", { class: "azure-empty" },
        el("p", { class: "azure-state", text: none ? `${provider ? NAMES[provider] : "No AI provider"} is not connected yet` : `No spend in the last ${days} days` }),
        el("p", { class: "muted", text: none ? "Connect an organisation with an admin key: CostLens reads its cost and usage reports, never prompts or answers."
          : "The provider reported no cost for this period. Pick a longer period, or check the key reads the right organisation." }),
        none && TOOLS.includes(provider) ? el("p", { class: "muted", text: "CostLens reads who holds a seat and when they last used it; never what they asked." }) : null,
        none ? el("button", { class: "btn", type: "button", text: "Connect a provider", onclick: () => window.CostLensWorkspaces.aiTab("connect") }) : null));
      return;
    }
    window.CostCharts.setCurrency("USD");
    const chart = el("div", { class: "aip-chart" });
    const t = v.tokens;
    const kpis = [U().kpi("Spend", v.total, change(v.change_pct))];
    if (!provider) v.by_provider.forEach(p => kpis.push(U().kpi(p.name, p.cost, `${pct(p.share)} of the spend`)));
    const tokens = t.input + t.output + t.cache_read + t.cache_write;
    if (tokens) {  // a tool billed in seats and credits reports no tokens: no empty token figures
      kpis.push(U().kpi("Tokens", count(tokens), `${count(t.input)} in, ${count(t.output)} out${t.requests ? `, ${count(t.requests)} requests` : ""}`));
      kpis.push(U().kpi("Read from cache", t.cached_share == null ? "No data" : pct(t.cached_share), "Share of input tokens served from the prompt cache"));
    }
    const models = table([["Model"], ["Provider"], ["Cost", true], ["Share", true], ...(tokens ? [["Input", true], ["Output", true], ["Cache reads", true]] : [])]);
    const modelRows = v.by_model.map(m => ({ text: `${m.model} ${m.name}`, row: el("tr", {}, el("td", { text: m.model }), el("td", { text: m.name }),
      el("td", { class: "ai-num", text: m.cost }), el("td", { class: "ai-num muted", text: pct(m.share) }),
      ...(tokens ? [el("td", { class: "ai-num", text: count(m.input) }), el("td", { class: "ai-num", text: count(m.output) }), el("td", { class: "ai-num", text: count(m.cache_read) })] : [])) }));
    const projects = table([[provider === "anthropic" ? "Workspace" : provider === "openai" ? "Project" : "Workspace or project"], ["Provider"], ["Cost", true], ["Share", true]]);
    const projectRows = v.by_project.map(p => ({ text: `${p.project} ${p.name}`, row: el("tr", {}, el("td", { text: p.project === "default" ? "Default" : p.project }), el("td", { text: p.name }),
      el("td", { class: "ai-num", text: p.cost }), el("td", { class: "ai-num muted", text: pct(p.share) })) }));
    const kinds = table([["Charge"], ["Cost", true], ["Share", true]]);
    const kindRows = v.by_kind.map(k => ({ text: k.label, row: el("tr", {}, el("td", { text: k.label }), el("td", { class: "ai-num", text: k.cost }), el("td", { class: "ai-num muted", text: pct(k.share) })) }));

    holder.replaceChildren(...[
      periods(redraw),
      statusLine(shown),
      ...(tool ? seatsDetail(tool) : []),
      el("div", { class: "kpis azure-kpis" }, kpis),
      section("Spend by day", provider ? null : "Every provider, stacked. They all bill in US dollars.", chart),
      section("By model", "What each model cost, with the tokens behind it.", folded(models, modelRows, "Find a model")),
      section(provider === "openai" ? "By project" : provider === "anthropic" ? "By workspace" : "By workspace or project", "Who spent it: Anthropic workspaces, OpenAI projects, the GitHub organisation or the Cursor team.", folded(projects, projectRows, "Find a workspace or project")),
      section("By kind of charge", null, folded(kinds, kindRows)),
      !provider && tools.length ? seatsOverview(tools) : null,
      U().how("How this page is made",
        "CostLens reads each provider's organisation cost report and usage report with an admin key, once an hour. It keeps one line per day, model, workspace or project, and kind of charge, for 90 days.",
        "Costs are what the provider reports, in US dollars. Tokens come from the usage report and are shown beside the cost, not used to price it.",
        "No prompt or answer is read. For the tools paid per seat, CostLens keeps who holds a seat and the day they last used it, to find idle seats. A day the provider has not reported yet is missing, not zero.")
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
      github_copilot: ["In GitHub, create a fine-grained token for the organisation with read access to Administration and to GitHub Copilot Business. An organisation owner must create it.",
        "Store it in AWS Secrets Manager as costlens/github-copilot with the value {\"org\": \"your-org\", \"token\": \"…\"}. Paste it there yourself.",
        "CostLens reads seats, last activity and the organisation's Copilot charges (seats and AI credits by model) once the site is told the secret's name (COSTLENS_GITHUB_COPILOT_ADMIN_SECRET)."],
      m365_copilot: ["In Microsoft Entra, register an app and give it the Microsoft Graph application permissions Organization.Read.All and Reports.Read.All, with admin consent. Create a client secret.",
        "Store it in AWS Secrets Manager as costlens/m365-copilot with the value {\"tenant_id\": \"…\", \"client_id\": \"…\", \"client_secret\": \"…\"}. Paste it there yourself.",
        "CostLens reads licences bought and assigned, and each licensed person's last Copilot use, once the site is told the secret's name (COSTLENS_M365_COPILOT_ADMIN_SECRET). Seats are priced at $30 a month list price unless you set your own."],
      cursor: ["In the Cursor dashboard, open Settings, then the admin API keys, and create a read-only team key.",
        "Store it in AWS Secrets Manager as costlens/cursor with the value {\"key\": \"…\"}. Paste it there yourself.",
        "CostLens reads team members, who was active, and what usage was charged by model, once the site is told the secret's name (COSTLENS_CURSOR_ADMIN_SECRET)."],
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
