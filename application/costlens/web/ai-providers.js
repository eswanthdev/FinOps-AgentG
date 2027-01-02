/* CostLens AI providers workspace: Anthropic and OpenAI API spend, read from each provider's organisation cost and usage reports.
   Amounts are US dollars, as both providers bill. Everything from the server is inserted as text. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  // sample data: made up, from its own database on the server, shown only while this switch is on
  const SAMPLE_KEY = "costlens-ai-sample";
  const sampleOn = () => { try { return sessionStorage.getItem(SAMPLE_KEY) === "1"; } catch (e) { return false; } };
  function setSample(on) {
    try { if (on) sessionStorage.setItem(SAMPLE_KEY, "1"); else sessionStorage.removeItem(SAMPLE_KEY); } catch (e) { /* the switch lasts this page only */ }
    window.CostLensWorkspaces.ai();
  }
  const withSample = path => sampleOn() ? `${path}${path.includes("?") ? "&" : "?"}sample=1` : path;
  const trySample = () => el("button", { class: "btn-ghost", type: "button", text: "Look at sample data", onclick: () => setSample(true) });
  function sampleBar() {
    if (!sampleOn()) return null;
    return el("div", { class: "aip-sample", role: "status" },
      el("p", {}, el("strong", { text: "Sample data. " }), "Made up to show what these pages do: none of it is your company's."),
      el("button", { class: "btn-ghost", type: "button", text: "Leave sample data", onclick: () => setSample(false) }));
  }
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

  // Why it changed: the difference between this period and the one before, split into causes that add up to it (query/ai_change.py).
  // c: the report's `change`; span: how the two periods are named; currency: a cloud's amounts come written in its own.
  function whyChanged(c, span) {
    if (!c || !c.parts) return null;
    const row = p => el("li", { class: "aic-row" + (p.nanos < 0 ? " aic-down" : p.nanos > 0 ? " aic-up" : ""), "data-part": p.id },
      el("div", { class: "aic-name" }, el("strong", { text: p.label }), el("span", { class: "muted", text: p.about })),
      el("div", { class: "aic-bar", "aria-hidden": "true" }, el("i", { style: `width:${Math.max(p.nanos ? 2 : 0, p.level)}%` })),
      el("div", { class: "aic-amount ai-num", text: p.nanos ? p.amount : "No change" }));
    const lead = `${c.now} ${span[0]}, against ${c.before} ${span[1]}: ${c.change_nanos ? c.change : "no change"}${c.change_pct && c.change_nanos ? ` (${c.change_pct})` : ""}.`
      + (c.main ? ` Most of it is ${c.main.label.toLowerCase()}.` : "");
    const box = section("Why it changed", lead, el("ul", { class: "aic-rows" }, c.parts.map(row)),
      c.models.length ? el("p", { class: "aic-models muted", text: "By model: " + c.models.map(m => `${m.model} ${m.amount}`).join(", ") + "." }) : null,
      U().how("How the change is split",
        "The token lines of both periods are walked from the earlier one to the later one, a cause at a time: the amount of text, which models it went to, how much of the prompt came from a cache, how long the answers were, and last the price of the same model and kind of token. The parts add up to the change exactly.",
        "A model or a kind of token that is new has no earlier price, so it is counted at its own price and never shows as a price change.",
        ...c.not_measured.map(t => "Not measured. " + t)));
    box.setAttribute("data-section", "change");
    return box;
  }

  async function page(holder, provider) {
    holder.classList.remove("aip-overview");
    const token = holder._a = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading AI provider spend…" }));
    let r;
    try { r = await U().api(withSample(`/api/ai-providers?days=${days}${provider ? "&provider=" + provider : ""}`)); }
    catch (e) {
      if (holder._a === token) holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => page(holder, provider) })));
      return;
    }
    if (holder._a !== token) return;
    const v = r.view, shown = r.providers.filter(p => !provider || p.provider === provider);
    const redraw = () => page(holder, provider);
    const tools = r.tools || [], tool = provider && tools.find(t => t.provider === provider);
    if (!provider && (v.has_data || tools.length)) return overview(holder, r, redraw);
    if (!v.has_data && (tool || (!provider && tools.length))) {  // seats without a bill in this period (Microsoft 365 Copilot has none)
      holder.replaceChildren(...[periods(redraw), statusLine(shown), ...(tool ? seatsDetail(tool) : [seatsOverview(tools)])].filter(Boolean));
      return;
    }
    if (!v.has_data) {
      const none = shown.every(p => p.state === "not_connected");
      holder.replaceChildren(periods(redraw), statusLine(shown), el("div", { class: "azure-empty" },
        el("p", { class: "azure-state", text: none ? (provider ? `${NAMES[provider]} is not connected yet` : "No AI provider is connected yet") : `No spend in the last ${days} days` }),
        el("p", { class: "muted", text: none ? "Connect an organisation with an admin key: CostLens reads its cost and usage reports, never prompts or answers."
          : "The provider reported no cost for this period. Pick a longer period, or check the key reads the right organisation." }),
        none && TOOLS.includes(provider) ? el("p", { class: "muted", text: "CostLens reads who holds a seat and when they last used it; never what they asked." }) : null,
        none ? el("div", { class: "aip-actions" }, el("button", { class: "btn", type: "button", text: "Connect a provider", onclick: () => window.CostLensWorkspaces.aiTab("connect") }), trySample()) : null));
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
      whyChanged(r.change, [`in the last ${days} days`, `in the ${days} days before`]),
      section("By model", "What each model cost, with the tokens behind it.", folded(models, modelRows, "Find a model")),
      section(provider === "openai" ? "By project" : provider === "anthropic" ? "By workspace" : "By workspace or project", "Who spent it: Anthropic workspaces, OpenAI projects, the GitHub organisation or the Cursor team.", folded(projects, projectRows, "Find a workspace or project")),
      section("By kind of charge", null, folded(kinds, kindRows)),
      U().how("How this page is made",
        "CostLens reads each provider's organisation cost report and usage report with an admin key, once an hour. It keeps one line per day, model, workspace or project, and kind of charge, for 90 days.",
        "Costs are what the provider reports, in US dollars. Tokens come from the usage report and are shown beside the cost, not used to price it.",
        "No prompt or answer is read. For the tools paid per seat, CostLens keeps who holds a seat and the day they last used it, to find idle seats. A day the provider has not reported yet is missing, not zero.")
    ].filter(Boolean));
    window.CostCharts.render(chart, v.chart, "stacked");
  }

  // ------------------------------------------------------------ the overview: one AI bill, models, adoption, what moved
  const CLOUD_NAMES = { aws: "AWS (Bedrock and AI services)", azure: "Azure (OpenAI and AI services)", gcp: "Google Cloud (Vertex AI and Gemini)" };
  function sourcesTable(v, ins) {
    const tbl = table([["Source"], ["Kind"], ["Cost", true], ["Share", true]]);
    const body = tbl.querySelector("tbody");
    v.by_provider.forEach(p => body.appendChild(el("tr", {}, el("td", {}, el("button", { class: "link", type: "button", text: p.name, onclick: () => window.CostLensWorkspaces.aiTab(p.provider) })),
      el("td", { text: TOOLS.includes(p.provider) ? "Tool, billed" : "API" }), el("td", { class: "ai-num", text: p.cost }), el("td", { class: "ai-num muted", text: pct(p.share) }))));
    ins.seat_estimates.forEach(e => body.appendChild(el("tr", {}, el("td", { text: e.name }), el("td", { text: "Tool, seats" }),
      el("td", { class: "ai-num", text: e.monthly }), el("td", { class: "ai-num muted", text: e.price_source === "list" ? "a month, at list price" : "a month, estimate" }))));
    const cloudDays = days < 30 ? 30 : days;
    (sampleOn() ? [] : ["aws", "azure", "gcp"]).forEach(c => {  // each cloud's own AI bill, in its own currency: read from the cloud workspace, never added here
      const row = el("tr", { "data-cloud": c }, el("td", {}, el("button", { class: "link", type: "button", text: CLOUD_NAMES[c], onclick: () => window.CostLensWorkspaces.aiCloudPage(c, "costs") })), el("td", { text: "Cloud bill" }), el("td", { class: "ai-num muted", text: "Reading…" }), el("td", { class: "ai-num muted" }));
      body.appendChild(row);
      U().api(`/api/ai-costs?days=${cloudDays}`, { headers: { "X-CostLens-Cloud": c } }).then(f => {
        if (f.status !== "ok") { row.remove(); return; }
        row.children[2].textContent = f.total; row.children[2].classList.remove("muted");
        row.children[3].textContent = `${f.currency}${cloudDays !== days ? `, last ${cloudDays} days` : ""}`;
      }).catch(() => row.remove());
    });
    return section("Every source", "APIs and tools add up in US dollars. Seats not billed here are a monthly estimate. Each cloud's AI is from its own bill, in its own currency, and is not added to them: it is already in that cloud's total. Open a cloud to see its AI bill and what to change.", tbl);
  }
  // One AI bill by model, across the providers bought directly and every connected cloud, under FOCUS 1.5 names (query/ai_focus.py).
  // It fills in by itself: each cloud's bill is read for it. Amounts of different currencies stand side by side and are never added.
  function focusSection() {
    const body = el("div", { class: "aif-body" }, el("p", { class: "muted", text: "Reading every source…" }));
    const box = section("One AI bill, by model", "Every token charge, bought directly or through a cloud, in one shape.", body);
    box.setAttribute("data-section", "focus");
    const asked = days;
    U().api(withSample(`/api/ai-providers/focus?days=${asked}`)).then(f => {
      if (!f.families.length) { box.remove(); return; }
      const money = list => list.map(c => c.cost).join(" and ");
      const tbl = table([["Model"], ["Made by"], ["Bought through"], ["Input tokens", true], ["Output tokens", true], ["From cache", true], ["Cost", true]]);
      const rows = f.families.map(m => ({ text: `${m.family} ${m.developer} ${m.through.join(" ")}`, row: el("tr", {}, el("td", { text: m.family }), el("td", { class: "muted", text: m.developer }),
        el("td", { text: m.through.join(", ") }), el("td", { class: "ai-num", text: m.input ? count(m.input) : "" }), el("td", { class: "ai-num", text: m.output ? count(m.output) : "" }),
        el("td", { class: "ai-num", text: m.cached ? count(m.cached) : "" }), el("td", { class: "ai-num", text: money(m.cost) })) }));
      const down = f.sources.filter(s => s.state === "unavailable").map(s => s.name);
      const link = el("a", { class: "btn-ghost aif-csv", href: withSample(`/api/ai-providers/focus.csv?days=${asked}`), download: `ai-bill-focus-${f.version}-${asked}-days.csv`, text: `Download as FOCUS ${f.version} (CSV)` });
      body.replaceChildren(...[el("p", { class: "aif-total", text: `Token charges in the last ${asked} days: ${money(f.totals)}.${f.totals.length > 1 ? " Each currency is its own bill; they are not added." : ""}` }),
        down.length ? el("p", { class: "muted", text: `${down.join(" and ")} could not be read just now and ${down.length === 1 ? "is" : "are"} not in this table.` }) : null,
        folded(tbl, rows, "Find a model"), link,
        U().how("How this table is made",
          "Each source's token charges are written under the column names of FOCUS 1.5, the FinOps Foundation's common format: the model, who made it, the direction of the tokens and whether they were read from or written to a cache.",
          "A model bought through two sources is one line; its cost is shown once for each currency and never added across currencies.",
          "Charges that are not priced by the token, such as seats and agent runtimes, are not in it. The download has one row for each day, model and kind of token.",
          "These are FOCUS names on CostLens's own reading of each bill, not a certified FOCUS export: the billed cost, the price columns and the caller are not in it yet.")].filter(Boolean));
    }).catch(() => box.remove());
    return box;
  }

  function overview(holder, r, redraw) {
    const v = r.view, ins = r.insights, shown = r.providers;
    const kpis = [U().kpi("AI spend", v.total || "No spend", v.total ? change(v.change_pct) : `in the last ${days} days`),
      U().kpi("Paid per use", ins.per_use || "None", "Tokens, credits and usage beyond a plan"),
      U().kpi("Paid per seat", ins.per_seat || (ins.seat_estimates.length ? "Not billed here" : "None"), ins.seat_estimates.length ? "Plus seats priced below as estimates" : "Seat charges on the bills"),
      U().kpi("This month, forecast", ins.forecast || "No data", ins.so_far ? `${ins.so_far} so far; the last 7 days' pace for the rest` : "")];
    const chart = el("div", { class: "aip-chart" });
    const fam = table([["Model family"], ["Cost", true], ["Share", true]]);
    const famRows = ins.families.map(f => ({ text: f.family, row: el("tr", {}, el("td", { text: f.family }), el("td", { class: "ai-num", text: f.cost }), el("td", { class: "ai-num muted", text: pct(f.share) })) }));
    const adopt = table([["Tool"], ["Bought", true], ["Given out", true], ["Used in 30 days", true], ["Used in 7 days", true], ["Regular users", true], ["Cost a month", true], ["Per person who used it", true]]);
    const adoptRows = ins.adoption.map(t => ({ text: t.name, row: el("tr", {}, el("td", {}, el("button", { class: "link", type: "button", text: t.name, onclick: () => window.CostLensWorkspaces.aiTab(t.provider) })),
      el("td", { class: "ai-num", text: t.bought == null ? "" : String(t.bought) }), el("td", { class: "ai-num", text: String(t.seats) }),
      el("td", { class: "ai-num", text: `${t.used}${t.used_share ? ` (${t.used_share}%)` : ""}` }), el("td", { class: "ai-num", text: String(t.used_week) }),
      el("td", { class: "ai-num", text: t.regular == null ? "" : String(t.regular) }),
      el("td", { class: "ai-num", text: t.monthly || "Not priced" }), el("td", { class: "ai-num", text: t.per_active ? `${t.per_active} (a seat ${t.per_seat})` : "" })) }));
    holder.classList.add("aip-overview");
    holder.replaceChildren(...[
      periods(redraw), statusLine(shown.filter(p => p.state !== "not_connected")),
      el("div", { class: "kpis azure-kpis" }, kpis),
      sourcesTable(v, ins),
      focusSection(),
      v.has_data ? section("Spend by day", "Every provider and tool, stacked.", chart) : null,
      whyChanged(r.change, [`in the last ${days} days`, `in the ${days} days before`]),
      ins.movers.length ? section("What moved this week", null, el("ul", { class: "aip-movers" }, ins.movers.map(m => el("li", { text: m.text })))) : null,
      famRows.length ? section("Models", ins.top_tier ? `${ins.top_tier} (${pct(ins.top_tier_share)}) went to top-tier models such as Opus and GPT-5. Seat charges are not by model.` : "Seat charges are not by model.", folded(fam, famRows)) : null,
      adoptRows.length ? section("Adoption", "Seats bought, given out and used. Regular users were active on at least half the weekdays of the last four weeks, where the tool says who was active each day. The cost per person who used it is what the tool really costs.", folded(adopt, adoptRows)) : null,
      (ins.heatmap || []).length ? section("Use over eight weeks", "People active each day, as a share of the seats held. Weeks run left to right.", el("div", { class: "aip-heats" }, ins.heatmap.map(heat)), heatKey()) : null,
      spread(ins.concentration),
      U().how("How this page is made",
        "Spend is what each provider and tool billed, in US dollars, for the days chosen. Seats a tool does not bill here (Microsoft 365 Copilot) are priced at the seat price as an estimate and kept apart.",
        "The forecast is this month so far plus the last 7 days' daily average for the days left.",
        "Model families gather the same models bought through different providers. A model counts as top tier by its name (Opus, GPT-5, o3, Gemini Pro, Grok 4).",
        "A seat counts as used when the tool reports activity in the period. Cost per person who used it is the tool's monthly cost divided by them.",
        "Use over eight weeks comes from each tool's daily count of active people (GitHub's Copilot metrics, Microsoft's user count trend) or from who was active each day (Cursor).",
        "Who drives the spend shows the top tenth of projects or people, once there are at least five.")
    ].filter(Boolean));
    if (v.has_data) { window.CostCharts.setCurrency("USD"); window.CostCharts.render(chart, v.chart, "stacked"); }
  }

  const DAYS = ["Mon", "", "Wed", "", "Fri", "", "Sun"];
  function heat(h) {  // weeks across, Monday to Sunday down; the numbers are in each cell's label and in the adoption table
    const grid = el("div", { class: "aip-heat", role: "img", "aria-label": `${h.name}: people active each day over eight weeks. ${h.trend || ""}` });
    DAYS.forEach((label, row) => {
      grid.appendChild(el("span", { class: "aip-heat-day", text: label }));
      h.weeks.forEach(w => {
        const c = w.days[row];
        grid.appendChild(el("span", { class: "aip-cell", "data-level": c ? String(c.level) : "none",
          title: c ? `${U().fmtDate(c.day)}: ${c.active} of ${h.seats} people${c.share ? ` (${c.share}%)` : ""}` : "" }));
      });
    });
    return el("div", { class: "aip-heat-block" }, el("h4", { text: h.name }), h.trend ? el("p", { class: "ai-sub", text: h.trend }) : null, grid);
  }
  const heatKey = () => el("div", { class: "aip-heat-key", "aria-hidden": "true" }, el("span", { text: "Fewer" }),
    ...[0, 1, 2, 3, 4].map(l => el("span", { class: "aip-cell", "data-level": String(l) })), el("span", { text: "More" }));
  function spread(c) {
    if (!c || (!c.projects && !c.people)) return null;
    const line = (x, what, of) => el("p", {}, `The top ${x.top} of ${x.count} ${what} made ${pct(x.share)} of ${of} (${x.spend}): `,
      el("b", { text: x.names.map(n => n.name).join(", ") }), ".");
    return section("Who drives the spend", null, c.projects ? line(c.projects, "projects", "the spend paid per use") : null,
      c.people ? line(c.people, "people", "the on-demand spend in the tools") : null);
  }

  // ------------------------------------------------------------ people: every AI seat a person holds
  // ------------------------------------------------------------ workloads: the register, and AI spend by workload
  // CostLens proposes what it finds on the bills; nothing is a workload until an administrator confirms it. A source is in one workload at most.
  async function workloadsPage(holder, opening) {
    holder.classList.remove("aip-overview");
    const token = holder._w = {};
    if (!opening) holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading what spends on AI…" }));
    let r;
    try { r = await U().api(withSample("/api/ai-providers/workloads")); } catch (e) { if (holder._w === token) holder.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (holder._w !== token) return;
    const again = () => workloadsPage(holder, true);
    const money = list => list.length ? list.map(c => c.cost).join(" and ") : "Nothing";
    const formSlot = el("div");
    const field = (label, control) => el("label", { class: "aiw-field" }, el("span", { text: label }), control);
    function form(w, sources) {  // w: the workload being changed, or null for a new one; sources: [{source, label, where}]
      const name = el("input", { type: "text", maxlength: "80", value: w ? w.name : sources[0].suggested || "", "aria-label": "Name" });
      const owner = el("input", { type: "text", maxlength: "120", value: w ? w.owner : "", placeholder: "A person or a team", "aria-label": "Owner" });
      const purpose = el("input", { type: "text", maxlength: "300", value: w ? w.purpose : "", placeholder: "What it does", "aria-label": "Purpose" });
      const serves = el("select", { "aria-label": "Serves" }, [["", "Not said"], ["customers", "Customers"], ["staff", "Staff"]].map(([v, t]) => el("option", { value: v, text: t, selected: (w ? w.serves : "") === v ? "" : null })));
      // around it: the cloud applications of the bill, the people as a typed amount, and the tickets it handled
      const free = r.apps.filter(a => !a.taken || (w && w.apps.some(x => x.app === a.app)));
      const apps = free.map(a => { const box = el("input", { type: "checkbox", value: a.app, checked: w && w.apps.some(x => x.app === a.app) ? "" : null });
        return el("label", { class: "aiw-check" }, box, el("span", {}, el("b", { text: a.label }), el("small", { class: "muted", text: ` ${a.where}, ${a.cost}` }))); });
      const amount = el("input", { type: "text", inputmode: "decimal", value: w ? w.people_amount : "", placeholder: "0.00", "aria-label": "People and other cost a month" });
      const currency = el("select", { "aria-label": "Currency of that cost" }, r.currencies.map(c => el("option", { value: c, text: c, selected: (w ? w.people_currency : "USD") === c ? "" : null })));
      const tickets = el("input", { type: "text", inputmode: "numeric", value: w && w.tickets_typed ? String(w.tickets_typed) : "", placeholder: "A number", "aria-label": "Tickets in the last 30 days" });
      const days = el("textarea", { rows: "3", placeholder: "2026-12-01,412\n2026-12-02,398", "aria-label": "Tickets for each day" });
      const file = el("input", { type: "file", accept: ".csv,text/csv,text/plain", "aria-label": "A file with the tickets for each day" });
      file.addEventListener("change", async () => { if (file.files[0]) days.value = (await file.files[0].text()).slice(0, 20000); });
      let kept = sources.slice();
      const list = el("ul", { class: "aiw-sources" });
      const drawList = () => list.replaceChildren(...kept.map(s => el("li", {}, el("span", {}, el("b", { text: s.label }), el("small", { class: "muted", text: " " + s.where })),
        kept.length > 1 ? el("button", { class: "btn-ghost", type: "button", text: "Take out", "aria-label": `Take ${s.label} out`, onclick: () => { kept = kept.filter(k => k !== s); drawList(); } }) : null)));
      drawList();
      const error = el("p", { class: "aiw-error", role: "alert", hidden: "" });
      const save = el("button", { class: "btn", type: "button", text: w ? "Save" : "Confirm the workload", onclick: async () => {
        save.disabled = true; error.hidden = true;
        try {
          const count = tickets.value.trim();
          if (count && !/^\d+$/.test(count)) throw new Error("Enter the number of tickets as a whole number.");
          await U().api("/api/ai-providers/workloads", { method: "POST", body: { ...(w ? { id: w.id } : {}), name: name.value, owner: owner.value, purpose: purpose.value, serves: serves.value, sources: kept.map(s => s.source),
            apps: apps.map(a => a.querySelector("input")).filter(b => b.checked).map(b => b.value), people_amount: amount.value, people_currency: currency.value,
            tickets: count ? Number(count) : null, ...(days.value.trim() ? { tickets_csv: days.value } : {}) } });
          U().toast(w ? "Saved." : "Confirmed."); again();
        } catch (e) { error.textContent = e.message; error.hidden = false; save.disabled = false; }
      } });
      formSlot.replaceChildren(el("div", { class: "aiw-form card", "data-form": w ? w.id : "new" }, el("h3", { text: w ? `Change ${w.name}` : "A new workload" }),
        el("div", { class: "aiw-fields" }, field("Name", name), field("Owner", owner), field("What it is for", purpose), field("It serves", serves)),
        el("p", { class: "aiw-label", text: "Made of" }), list,
        el("p", { class: "aiw-label", text: "Its whole cost: what runs around it" }),
        apps.length ? el("div", { class: "aiw-checks" }, apps) : el("p", { class: "muted aiw-none", text: "No cloud application with an application tag was found around the AI bills." }),
        el("div", { class: "aiw-fields" }, field("People and other cost a month", amount), field("In", currency)),
        el("p", { class: "aiw-label", text: "Cost per support ticket" }),
        el("div", { class: "aiw-fields" }, field("Tickets in the last 30 days", tickets), field(w && w.ticket_days ? `Or a count for each day (a file with ${w.ticket_days} days is kept; a new one replaces it)` : "Or a count for each day: day, number", days)),
        file, error,
        el("div", { class: "aip-actions" }, save, el("button", { class: "btn-ghost", type: "button", text: "Cancel", onclick: () => formSlot.replaceChildren() }))));
      formSlot.scrollIntoView({ block: "nearest" }); name.focus();
    }
    const each = list => list.map(c => c.cost).join(" and ");
    const mine = table([["Workload"], ["Owner"], ["Serves"], ["AI cost, 30 days", true], ["Whole cost", true], ["A ticket", true], ...(r.can_edit ? [[""]] : [])]);
    const mineRows = r.workloads.map(w => ({ text: `${w.name} ${w.owner} ${w.sources.map(s => s.label).join(" ")}`, row: el("tr", { "data-workload": w.id },
      el("td", {}, el("b", { text: w.name }), el("small", { class: "muted aiw-purpose", text: [w.purpose, "Made of " + w.sources.map(s => s.label).join(", ")].filter(Boolean).join(". ") })),
      el("td", { text: w.owner || "No owner" }), el("td", { text: w.serves_label }),
      el("td", { class: "ai-num", text: w.cost.length ? money(w.cost) : "No spend" }),
      el("td", { class: "ai-num", "data-cell": "whole" }, w.total.length ? [el("span", { text: each(w.total) }), el("small", { class: "muted aiw-purpose", text: w.ai_share ? `AI is ${w.ai_share} of it` : "AI, cloud and people" })] : el("span", { class: "muted", text: "Not stated" })),
      el("td", { class: "ai-num", "data-cell": "ticket" }, w.per_ticket.length ? [el("span", { text: each(w.per_ticket_total.length ? w.per_ticket_total : w.per_ticket) }),
        el("small", { class: "muted aiw-purpose", text: `${w.tickets.toLocaleString("en-US")} tickets${w.per_ticket_total.length ? `; AI alone ${each(w.per_ticket)}` : ""}` })] : el("span", { class: "muted", text: w.tickets_basis || "No tickets given" })),
      r.can_edit ? el("td", { class: "aiw-acts" }, el("button", { class: "btn-ghost", type: "button", text: "Change", onclick: () => form(w, w.sources) }),
        el("button", { class: "btn-ghost", type: "button", text: "Remove", onclick: async e => {
          if (e.target.dataset.sure !== "1") { e.target.dataset.sure = "1"; e.target.textContent = "Remove it?"; return; }  // a second press, not a dialog
          try { await U().api("/api/ai-providers/workloads/remove", { method: "POST", body: { id: w.id } }); U().toast("Removed. Its sources are listed below again."); again(); } catch (err) { U().toast(err.message); }
        } })) : null) }));
    const loose = table([["Found on the bills"], ["Where"], ["Cost, 30 days", true], ...(r.can_edit ? [[""]] : [])]);
    const looseRows = r.found.map(f => ({ text: `${f.label} ${f.where}`, row: el("tr", { "data-source": f.source }, el("td", {}, el("b", { text: f.label })), el("td", { class: "muted", text: f.where }), el("td", { class: "ai-num", text: f.cost }),
      r.can_edit ? el("td", { class: "aiw-acts" }, el("button", { class: "btn-ghost", type: "button", text: "Make a workload", onclick: () => form(null, [f]) }),
        r.workloads.length ? (() => { const pick = el("select", { "aria-label": `Add ${f.label} to a workload` }, el("option", { value: "", text: "Add to…" }), r.workloads.map(w => el("option", { value: w.id, text: w.name })));
          pick.addEventListener("change", () => { const w = r.workloads.find(x => x.id === pick.value); if (w) form(w, [...w.sources, f]); }); return pick; })() : null) : null) }));
    holder.replaceChildren(...[
      el("div", { class: "kpis azure-kpis" }, [U().kpi("In a workload", money(r.in_workloads), `${r.workloads.length} workload${r.workloads.length === 1 ? "" : "s"} confirmed`),
        U().kpi("In no workload yet", money(r.not_in_workloads), `${r.found.length} source${r.found.length === 1 ? "" : "s"} found on the bills, last 30 days`)]),
      r.down.length ? el("div", { class: "notice neutral", text: `${r.down.join(" and ")} could not be read just now, so ${r.down.length === 1 ? "its" : "their"} sources are missing below.` }) : null,
      formSlot,
      section("Workloads", r.workloads.length ? "Each agent, feature or tool that spends on AI, as an administrator confirmed it." : r.can_edit ? "None yet. Make the first one from what was found below." : "None yet. An administrator confirms them.",
        r.workloads.length ? folded(mine, mineRows, "Find a workload") : null),
      teamsSection(r, again),
      r.found.length ? section("In no workload yet", "What the bills name: a workspace or project at a provider, and a caller, an agent or a resource on a cloud's AI bill.", folded(loose, looseRows, "Find a source")) : null,
      U().how("How workloads are made",
        "CostLens only proposes: it lists what each bill names and reads a name from it. Nothing is a workload until an administrator confirms it with a name, an owner, what it is for and whom it serves.",
        "A source belongs to one workload at most, so no spend is counted in two. Spend in no workload is shown as it is and never spread over the others.",
        "A cost is one amount for each bill's currency; currencies are never added. On AWS a caller is named only when IAM principal data is switched on in the bill's export.",
        "The whole cost adds what an administrator states: the cloud applications around it, at their cost on the bill for the same 30 days, and what its people and other costs come to in a month, as typed.",
        "A ticket's cost is the cost of the last 30 days divided by the tickets of those days: a count for each day from a file, or else one typed number.",
        "Asking the likely owner in Slack to confirm is not built yet.")].filter(Boolean));
  }

  // ------------------------------------------------------------ budgets: a monthly limit for a person, a workload or a team
  // Notify only: an email at each alert level, once a month. Where the month is heading is an estimate at the month's pace.
  async function budgetsPage(holder, opening) {
    holder.classList.remove("aip-overview");
    const token = holder._b = {};
    if (!opening) holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading this month's AI spend…" }));
    let r;
    try { r = await U().api(withSample("/api/ai-providers/budgets")); } catch (e) { if (holder._b === token) holder.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (holder._b !== token) return;
    if (r.sample) { holder.replaceChildren(el("div", { class: "notice neutral", text: "Budgets are set on your own AI spend, not on the sample. Switch the sample off to set one." })); return; }
    const again = () => budgetsPage(holder, true);
    const formSlot = el("div");
    const field = (label, control) => el("label", { class: "aiw-field" }, el("span", { text: label }), control);
    const LEVELS = [[50, "actual", "50% spent"], [80, "actual", "80% spent"], [100, "actual", "100% spent"], [100, "forecast", "Heading over the limit"]];
    function form(b) {
      const name = el("input", { type: "text", maxlength: "100", value: b ? b.name : "", "aria-label": "Name" });
      const kind = el("select", { "aria-label": "For" }, [["person", "A person"], ["workload", "A workload"], ["team", "A team"]].map(([v, t]) => el("option", { value: v, text: t, selected: (b ? b.kind : "workload") === v ? "" : null })));
      const target = el("select", { "aria-label": "Which" });
      const fill = () => {
        const list = kind.value === "workload" ? r.choices.workload.map(w => [w.id, w.name]) : (r.choices[kind.value] || []).map(x => [x, x]);
        target.replaceChildren(...(list.length ? list.map(([v, t]) => el("option", { value: v, text: t, selected: b && b.target === v ? "" : null }))
          : [el("option", { value: "", text: kind.value === "workload" ? "No workload yet: confirm one on the Workloads page" : kind.value === "team" ? "No team yet: say who is in which team on the Workloads page" : "Nobody with a seat or in a team yet" })]));
      };
      kind.addEventListener("change", fill); fill();
      const limit = el("input", { type: "text", inputmode: "decimal", value: b ? b.limit_amount : "", placeholder: "500", "aria-label": "Monthly limit" });
      const currency = el("select", { "aria-label": "Currency" }, r.currencies.map(c => el("option", { value: c, text: c, selected: (b ? b.currency : "USD") === c ? "" : null })));
      const had = b ? b.alerts : r.defaults;
      const levels = LEVELS.map(([p, on, t]) => { const box = el("input", { type: "checkbox", checked: had.some(a => a.percent === p && a.on === on) ? "" : null }); box.dataset.p = p; box.dataset.on = on;
        return el("label", { class: "aiw-check" }, box, el("span", { text: t })); });
      const emails = el("textarea", { rows: "2", placeholder: "name@company.com, one a line", "aria-label": "Email to" });
      emails.value = b ? b.emails.join("\n") : "";
      const error = el("p", { class: "aiw-error", role: "alert", hidden: "" });
      const save = el("button", { class: "btn", type: "button", text: b ? "Save" : "Set the budget", onclick: async () => {
        save.disabled = true; error.hidden = true;
        try {
          await U().api("/api/ai-providers/budgets", { method: "POST", body: { ...(b ? { id: b.id } : {}), name: name.value, kind: kind.value, target: target.value, limit: limit.value, currency: currency.value,
            alerts: levels.map(l => l.querySelector("input")).filter(x => x.checked).map(x => ({ percent: Number(x.dataset.p), on: x.dataset.on })),
            emails: emails.value.split(/[\s,;]+/).filter(Boolean) } });
          U().toast(b ? "Saved." : "Budget set."); again();
        } catch (e) { error.textContent = e.message; error.hidden = false; save.disabled = false; }
      } });
      formSlot.replaceChildren(el("div", { class: "aiw-form card", "data-form": b ? b.id : "new" }, el("h3", { text: b ? `Change ${b.name}` : "A new AI budget" }),
        el("div", { class: "aiw-fields" }, field("Name", name), field("For", kind), field("Which", target), field("Monthly limit", limit), field("Currency", currency)),
        el("p", { class: "aiw-label", text: "Tell by email when" }), el("div", { class: "aiw-checks" }, levels), field("Email to", emails), error,
        el("div", { class: "aip-actions" }, save, el("button", { class: "btn-ghost", type: "button", text: "Cancel", onclick: () => formSlot.replaceChildren() }))));
      formSlot.scrollIntoView({ block: "nearest" }); name.focus();
    }
    const card = b => {
      const m = b.measured, over = m.actual >= m.limit, heading = m.expected > m.limit;
      const bar = el("div", { class: "aib-bar", role: "img", "aria-label": `${b.pct}% of the limit spent, heading for ${b.expected_pct}%` },
        el("i", { class: "aib-spent" + (over ? " aib-over" : "") }), el("i", { class: "aib-heading" }), el("b", { class: "aib-limit" }));
      bar.children[0].style.width = Math.min(100, b.pct) + "%";
      bar.children[1].style.width = Math.max(0, Math.min(100, b.expected_pct) - Math.min(100, b.pct)) + "%";
      const note = [heading && !over ? `At this pace it passes the limit${m.reaches ? " on " + U().fmtDate(m.reaches) : ""}.` : over ? "The limit is passed." : "Within the limit at this pace.",
        m.fixed ? `Seats ${b.written.fixed} of it.` : null, b.other.length ? `Also ${b.other.join(" and ")} in another currency, not counted here.` : null,
        b.emails.length ? `Tells ${b.emails.length === 1 ? b.emails[0] : b.emails.length + " people"} at ${b.alerts.map(a => a.on === "actual" ? a.percent + "%" : "heading over " + a.percent + "%").join(", ")}.` : "Tells nobody: no email address is set."].filter(Boolean).join(" ");
      return el("div", { class: "card aib-card", "data-budget": b.id },
        el("div", { class: "aib-head" }, el("div", {}, el("b", { text: b.name }), el("small", { class: "muted", text: ` ${b.kind_label.toLowerCase()}: ${b.label}` })),
          r.can_edit ? el("div", { class: "aiw-acts" }, el("button", { class: "btn-ghost", type: "button", text: "Change", onclick: () => form(b) }),
            el("button", { class: "btn-ghost", type: "button", text: "Remove", onclick: async e => {
              if (e.target.dataset.sure !== "1") { e.target.dataset.sure = "1"; e.target.textContent = "Remove it?"; return; }
              try { await U().api("/api/ai-providers/budgets/remove", { method: "POST", body: { id: b.id } }); U().toast("Removed."); again(); } catch (err) { U().toast(err.message); }
            } })) : null),
        el("div", { class: "aib-figures" }, el("span", {}, el("strong", { text: b.written.actual }), el("small", { class: "muted", text: ` of ${b.written.limit} this month` })),
          el("span", { class: "muted", text: `Heading for ${b.written.expected}` })), bar, el("p", { class: "muted aib-note", text: note }));
    };
    const over = r.budgets.filter(b => b.measured.actual >= b.measured.limit).length, heading = r.budgets.filter(b => b.measured.expected > b.measured.limit && b.measured.actual < b.measured.limit).length;
    holder.replaceChildren(...[
      el("div", { class: "kpis azure-kpis" }, [U().kpi("AI budgets", String(r.budgets.length), `${U().fmtDate(r.today)}, day ${r.budgets[0] ? r.budgets[0].measured.elapsed : new Date(r.today).getUTCDate()} of the month`),
        U().kpi("Over the limit", String(over), over ? "the month's spend has passed it" : "none"), U().kpi("Heading over", String(heading), "at the pace of the month so far")]),
      r.down.length ? el("div", { class: "notice neutral", text: `${r.down.join(" and ")} could not be read just now, so ${r.down.length === 1 ? "its" : "their"} spend is missing from the workloads and teams below.` }) : null,
      r.can_edit ? el("div", { class: "aip-actions" }, el("button", { class: "btn", type: "button", text: "Set a budget", onclick: () => form(null) })) : null,
      formSlot,
      r.budgets.length ? el("div", { class: "aib-list" }, r.budgets.map(card)) : el("p", { class: "muted", text: r.can_edit ? "No AI budget yet. Set one for a person, a workload or a team." : "No AI budget yet. An administrator sets them." }),
      U().how("How AI budgets work",
        "A budget is a monthly limit (UTC) for a person, a workload or a team. A person counts their AI seats, a month at the seat price, and what the tools report they spent beyond the seat. A workload counts what its sources cost this month. A team counts its people and the workloads owned by one of them or by the team's name.",
        "Where the month is heading is CostLens's estimate: the seats, plus the rest of the spend at the pace of the month so far. The bills arrive about a day late, so early in the month it moves.",
        "Each alert level is told once a month, by email, and the check runs once an hour. Nothing is stopped or capped: this is a notice only.",
        "A budget is in one currency and counts only the spend in it; spend in another currency is shown beside it and never converted.")].filter(Boolean));
  }

  // AI spend by team and by cost centre, from one map of people to teams that an administrator pastes.
  let teamKey = "teams";
  function teamsSection(r, again) {
    const t = r.teams;
    if (!t) return null;
    const box = el("div");
    const draw = () => {
      const rows = t[teamKey], label = teamKey === "teams" ? "Team" : "Cost centre";
      const tbl = table([[label], ["People with a seat", true], ["Seats, a month", true], ["Beyond the seat, 30 days", true], ["Workloads"], ["Total", true]]);
      const lines = rows.map(g => ({ text: g.name || "", row: el("tr", { "data-team": g.name || "" }, el("td", {}, g.name ? el("b", { text: g.name }) : el("span", { class: "muted", text: teamKey === "teams" ? "In no team" : "No cost centre" })),
        el("td", { class: "ai-num", text: String(g.people) }), el("td", { class: "ai-num", text: g.seats || "" }), el("td", { class: "ai-num", text: g.usage || "" }),
        el("td", { class: "muted", text: g.workloads.join(", ") }), el("td", { class: "ai-num", text: g.total.length ? g.total.map(c => c.cost).join(" and ") : "Nothing" })) }));
      const picks = el("div", { class: "ai-periods", role: "group", "aria-label": "Group by" }, [["teams", "Team"], ["cost_centres", "Cost centre"]].map(([k, name]) => el("button", { class: "ai-period" + (k === teamKey ? " active" : ""), type: "button",
        "aria-pressed": String(k === teamKey), "data-by": k, text: name, onclick: () => { teamKey = k; draw(); } })));
      const paste = el("textarea", { rows: "5", "aria-label": "People and their teams", placeholder: "email,team,cost centre\npriya@example.com,Support,CC-10" });
      paste.value = t.map.length ? "email,team,cost centre\n" + t.map.map(m => [m.person, m.team, m.cost_centre].join(",")).join("\n") : "";
      const error = el("p", { class: "aiw-error", role: "alert", hidden: "" });
      const save = el("button", { class: "btn", type: "button", text: "Save the list", onclick: async () => {
        save.disabled = true; error.hidden = true;
        try { const done = await U().api("/api/ai-providers/workloads/people", { method: "POST", body: { people: paste.value } }); U().toast(`${done.people} people saved.`); again(); }
        catch (e) { error.textContent = e.message; error.hidden = false; save.disabled = false; }
      } });
      const editor = r.can_edit ? el("details", { class: "aiw-map" }, el("summary", { text: t.mapped ? `Who is in which team (${t.mapped} people)` : "Say who is in which team" }),
        el("p", { class: "muted", text: "A line for each person: the email, the team and, if there is one, the cost centre. The list replaces the one before." }), paste, error, el("div", { class: "aip-actions" }, save)) : null;
      box.replaceChildren(...[picks, t.people || t.mapped || rows.some(g => g.workloads.length) ? folded(tbl, lines, `Find a ${label.toLowerCase()}`) : null,
        t.unmapped.length ? el("p", { class: "muted aiw-none", text: `${t.unmapped.length} ${t.unmapped.length === 1 ? "person holds" : "people hold"} a seat and ${t.unmapped.length === 1 ? "is" : "are"} in no team: ${t.unmapped.slice(0, 5).join(", ")}${t.unmapped.length > 5 ? " and more" : ""}.` }) : null,
        editor].filter(Boolean));
    };
    const made = section("By team", "Each person's seats, what the tools say they spent beyond the seat, and the workloads a team owns.", box);
    made.setAttribute("data-section", "teams");
    draw();
    return made;
  }

  async function peoplePage(holder) {
    holder.classList.remove("aip-overview");
    const token = holder._p = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading who holds which seat…" }));
    let r;
    try { r = await U().api(withSample("/api/ai-providers/people")); } catch (e) { if (holder._p === token) holder.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (holder._p !== token) return;
    if (!r.people.length) {
      holder.replaceChildren(el("div", { class: "azure-empty" }, el("p", { class: "azure-state", text: "No seats read yet" }),
        el("p", { class: "muted", text: "Connect GitHub Copilot, Microsoft 365 Copilot or Cursor to see who holds which seat and uses it." }),
        el("div", { class: "aip-actions" }, el("button", { class: "btn", type: "button", text: "Connect a provider", onclick: () => window.CostLensWorkspaces.aiTab("connect") }), trySample())));
      return;
    }
    const several = r.people.filter(p => p.tools.length > 1).length;
    const line = x => `${x.name}: ${x.last_active ? "used " + U().fmtDate(x.last_active.slice(0, 10)) : "never used"}`;
    let only = several > 0;
    const slot = el("div");
    const draw = () => {
      const tbl = table([["Person"], ["Seats", true], ["Tools and last use"]]);
      const rows = r.people.filter(p => !only || p.tools.length > 1).map(p => ({ text: p.person, row: el("tr", {}, el("td", { text: p.person }),
        el("td", { class: "ai-num", text: String(p.tools.length) }), el("td", {}, ...p.tools.map(x => el("div", { class: "aip-tool", "data-idle": String(!x.last_active), text: line(x) })))) }));
      slot.replaceChildren(folded(tbl, rows, "Find a person"));
    };
    const pick = el("div", { class: "ai-periods", role: "group", "aria-label": "Who to show" }, [[true, `Several tools (${several})`], [false, `Everyone (${r.people.length})`]].map(([v, label]) =>
      el("button", { class: "ai-period" + (v === only ? " active" : ""), type: "button", "aria-pressed": String(v === only), text: label,
        onclick: e => { only = v; pick.querySelectorAll("button").forEach(b => { b.classList.toggle("active", b === e.currentTarget); b.setAttribute("aria-pressed", String(b === e.currentTarget)); }); draw(); } })));
    holder.replaceChildren(el("p", { class: "ai-sub", text: "One line per person, matched by email across tools. A GitHub login matches only when it is the person's email." }), pick, slot);
    draw();
  }

  // What each cloud's own Optimize found for its AI services (owner's decision, 2 January 2027: they are shown here, no longer in the cloud's
  // Optimize). One line per cloud, in that bill's currency, never added to the providers' money or to each other; the cloud's page has the cards.
  const CURRENCY = { USD: ["$", "en-US"], INR: ["₹", "en-IN"], EUR: ["€", "en-IE"], GBP: ["£", "en-GB"], JPY: ["¥", "ja-JP"] };
  function amount(n, currency) {
    const [sign, locale] = CURRENCY[currency || "USD"] || [(currency || "USD") + " ", "en-US"], d = Math.abs(n) >= 1000 ? 0 : 2;
    return sign + Math.abs(n).toLocaleString(locale, { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  // ------------------------------------------------------------ optimize: what to change, with money counted once
  async function optimizePage(holder) {
    holder.classList.remove("aip-overview");
    const token = holder._o = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Working out what to change…" }));
    let r;
    try { r = await U().api(withSample("/api/ai-providers/optimize")); } catch (e) { if (holder._o === token) holder.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (holder._o !== token) return;
    if (!r.cards.length) {
      holder.replaceChildren(...[el("div", { class: "azure-empty" }, el("p", { class: "azure-state", text: "Nothing to change yet" }),
        el("p", { class: "muted", text: "Recommendations appear once providers and tools are connected and have a few days of data: idle and light seats, plans, people with two coding assistants, spend limits, prompt caching, smaller models, batch, and buying through the clouds." }),
        el("div", { class: "aip-actions" }, trySample()))].filter(Boolean));
      return;
    }
    const SEATS = ["idle_seats", "two_tools", "light_users", "plan_down"];
    const estimates = r.cards.filter(c => !c.counted && c.kind !== "two_tools").length;
    const amount = c => c.monthly ? `${c.monthly} a month` : c.kind === "two_tools" ? "Counted in idle seats" : "Not priced";
    const label = c => c.counted ? "counted" : c.kind === "two_tools" ? "no money added" : "estimate, test first";
    const card = c => el("article", { class: "k8s-card aip-rec", "data-kind": c.kind },
      el("div", { class: "k8s-head" }, el("div", {}, el("h4", { text: c.title }), el("small", { text: c.name })),
        el("div", { class: "k8s-money" }, el("strong", { text: amount(c) }), el("small", { text: label(c) }))),
      el("p", { class: "k8s-action", text: c.action }),
      el("p", { class: "ai-sub", text: `${c.why} ${c.basis}` }),
      c.people && c.people.length ? el("p", { class: "ai-sub", text: `${c.people_label || "People"}: ` + c.people.join(", ") + (c.people.length === 20 ? ", and more" : "") }) : null,
      c.pairs ? el("p", { class: "ai-sub", text: c.pairs.slice(0, 10).map(x => `${x.person} uses ${x.keep}, not ${x.drop}`).join("; ") + (c.pairs.length > 10 ? `; and ${c.pairs.length - 10} more` : "") }) : null);
    holder.replaceChildren(...[
      el("div", { class: "kpis azure-kpis" },
        U().kpi("Money to win back", r.counted ? `${r.counted} a month` : "None priced", "Idle seats, counted once"),
        U().kpi("Changes to test", String(estimates), r.possible_top ? `The largest saves ${r.possible_top} a month; they overlap, so they are not added` : "Plans, limits, caching, smaller models, batch")),
      r.cards.some(c => SEATS.includes(c.kind)) ? section("Seats", null, el("div", { class: "k8s-cards" }, r.cards.filter(c => SEATS.includes(c.kind)).map(card))) : null,
      r.cards.some(c => !SEATS.includes(c.kind)) ? section("Usage", "Each estimate lowers the same spend as the others, so they are shown apart and never added up. Test on real requests before changing.",
        el("div", { class: "k8s-cards" }, r.cards.filter(c => !SEATS.includes(c.kind)).map(card))) : null,
      U().how("How these are worked out",
        "Idle seats: seats with no use in 30 days, and Microsoft licences bought but given to no one, at the seat price. A seat given out in the last 30 days is new, not idle.",
        "Two coding assistants: the same email holds GitHub Copilot and Cursor and used only one in 30 days. The unused seat is already in idle seats.",
        "Caching: models with at least $10 of input in 30 days that read under a fifth of it from the cache. Priced with the cache price on your own bill.",
        "Smaller models: top-tier models with at least $50 in 30 days, priced with the input price of the most used smaller model of the same family on your bill. Never promises the same quality.",
        "Light users: people active on 1 to 3 days in 30, where the tool says who was active each day. Plan: GitHub Copilot Enterprise seats in use, at the difference between the Enterprise and Business prices.",
        "Spend limits: people whose on-demand spend in 30 days was more than three times the middle person's (and at least $20). CostLens does not set the limit; the tool does.",
        "Batch: a project and model in use in at least 80% of the hours CostLens keeps (up to 14 days), with no quiet hours. Batch answers cost half.",
        "Buy through the clouds: Claude bought directly while the AWS bill uses credits, and OpenAI bought directly while Azure is connected.",
        "AI bought through a cloud is not here: its recommendations are under Through your clouds, on that cloud's Optimize tab.")
    ].filter(Boolean));
  }

  async function connect(holder) {
    holder.classList.remove("aip-overview");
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
        "CostLens reads seats, last activity and the organisation's Copilot charges (seats and AI credits by model) once the site is told the secret's name (COSTLENS_GITHUB_COPILOT_ADMIN_SECRET).",
        "For daily use over time, turn on the Copilot metrics API access policy in the organisation's Copilot settings. Enterprise and Business plan prices default to the list prices ($39 and $19); set COSTLENS_GITHUB_COPILOT_ENTERPRISE_USD and COSTLENS_GITHUB_COPILOT_BUSINESS_USD if yours differ."],
      m365_copilot: ["In Microsoft Entra, register an app and give it the Microsoft Graph application permissions Organization.Read.All and Reports.Read.All, with admin consent. Create a client secret.",
        "Store it in AWS Secrets Manager as costlens/m365-copilot with the value {\"tenant_id\": \"…\", \"client_id\": \"…\", \"client_secret\": \"…\"}. Paste it there yourself.",
        "CostLens reads licences bought and assigned, and each licensed person's last Copilot use, once the site is told the secret's name (COSTLENS_M365_COPILOT_ADMIN_SECRET). Seats are priced at $30 a month list price unless you set your own. The same permission gives how many people used Copilot each day."],
      cursor: ["In the Cursor dashboard, open Settings, then the admin API keys, and create a read-only team key.",
        "Store it in AWS Secrets Manager as costlens/cursor with the value {\"key\": \"…\"}. Paste it there yourself.",
        "CostLens reads team members, who was active each day, and what usage was charged by model and by person, once the site is told the secret's name (COSTLENS_CURSOR_ADMIN_SECRET)."],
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
      el("div", { class: "aip-actions" }, el("p", { class: "muted", text: "Not ready to connect? Sample data shows what every page does, with made-up figures." }), trySample()),
    ]);
  }

  window.CostLensAIProviders = { page, connect, people: peoplePage, workloads: workloadsPage, budgets: budgetsPage, optimize: optimizePage, sampleBar, sampleOn, whyChanged };
})();
