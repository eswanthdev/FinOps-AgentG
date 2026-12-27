/* CostLens: Commitments in the Azure workspace. Savings plans and reservations, with the same pages as the AWS console:
   overview, inventory, recommendations, Purchase Analyzer, utilization and coverage. From Azure's own records through
   /api/commitments; nothing is bought here. Values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const K = () => window.CostLensCommitments.kit;
  const CACHE_MS = 5 * 60 * 1000;
  const st = { tab: "sp", page: { sp: "overview", ri: "overview" }, params: {}, cache: new Map(), seq: 0, analyzer: { term: "P1Y", lookback: "Last30Days", hourly: "", subscription: "", engine: "auto" } };
  const PAGES = {
    sp: [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["analyzer", "Purchase Analyzer"], ["buy", "Purchase savings plans"], ["util", "Utilization report"], ["cov", "Coverage report"]],  // as on AWS
    ri: [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["buy", "Purchase reservations"], ["util", "Utilization report"], ["cov", "Coverage report"]],
  };
  const OPTIONS = {
    period: [["7d", "Last 7 days"], ["30d", "Last 30 days"], ["90d", "Last 90 days"]],
    granularity: [["DAILY", "Daily"], ["MONTHLY", "Monthly"]],
    term: [["P1Y", "1 year"], ["P3Y", "3 years"]],
    lookback: [["Last7Days", "7 days"], ["Last30Days", "30 days"], ["Last60Days", "60 days"]],
  };
  const SELECTORS = {
    sp_util: [["period", "Time range"]], sp_cov: [["period", "Time range"], ["granularity", "Granularity"]],
    sp_recs: [["term", "Term"], ["lookback", "Based on the past"]],
    ri_util: [["period", "Time range"]], ri_cov: [["period", "Time range"], ["granularity", "Granularity"]],
    ri_recs: [["term", "Term"], ["lookback", "Based on the past"], ["resource_type", "Resource type"]],
  };
  const SYMBOLS = { USD: ["$", "en-US"], INR: ["₹", "en-IN"], EUR: ["€", "en-IE"], GBP: ["£", "en-GB"], JPY: ["¥", "ja-JP"] };

  const el = (...a) => U().h(...a);
  const key = () => st.tab + "_" + st.page[st.tab];
  function money(n, code, digits) {
    if (n === null || n === undefined) return "—";
    const [sym, loc] = SYMBOLS[code] || [(code || "") + " ", "en-US"];
    const d = digits !== undefined ? digits : Math.abs(n) >= 1000 ? 0 : 2;
    return (n < 0 ? "-" : "") + sym + Math.abs(n).toLocaleString(loc, { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  const hourly = (n, code) => n === null || n === undefined ? "—" : money(n, code, 3) + "/hr";
  const pct = n => K().pct(n);
  // the analyzer's amount is what the purchase form starts from
  const day = s => s ? U().fmtDate(String(s).slice(0, 10)) : "—";
  const label = (list, v) => { const hit = (OPTIONS[list] || []).find(([k]) => k === v); return hit ? hit[1] : v; };
  const termText = t => label("term", t) || "—";
  const portalLink = (href, text) => el("a", { href, target: "_blank", rel: "noopener noreferrer", class: "btn", text });

  async function load(page, params) {
    const qs = new URLSearchParams(Object.assign({ page }, params || {})).toString();
    const hit = st.cache.get(qs);
    if (hit && Date.now() - hit.at < CACHE_MS) return hit.data;
    const data = await U().api("/api/commitments?" + qs);
    st.cache.set(qs, { at: Date.now(), data });
    return data;
  }
  function go(tab, page) { st.tab = tab; if (page) st.page[tab] = page; render(); }
  function setParam(k, v) { const p = key(); st.params[p] = Object.assign({}, st.params[p], { [k]: v }); render(); }

  async function render() {
    const page = document.getElementById("commitmentsPage");
    const seq = ++st.seq;
    page.textContent = "";
    page.appendChild(el("div", { class: "page-head" }, el("h2", { text: "Commitments" }),
      el("p", { class: "muted", text: "Azure savings plans and reservations: what you hold, how well it is used, how much of your usage it covers, and what Azure recommends buying. CostLens changes nothing in Azure, except when an administrator buys a savings plan here." })));
    page.appendChild(el("div", { class: "summary-row" },
      el("div", { class: "tabs", role: "tablist", "aria-label": "Commitment type" }, [["sp", "Savings plans"], ["ri", "Reservations"]].map(([k, l]) =>
        el("button", { type: "button", role: "tab", class: st.tab === k ? "on" : "", "aria-selected": String(st.tab === k), text: l, onclick: () => go(k) })))));
    page.appendChild(el("nav", { class: "cm-subnav", "aria-label": st.tab === "sp" ? "Savings plans pages" : "Reservations pages" }, PAGES[st.tab].map(([k, l]) =>
      el("button", { type: "button", class: "cm-subnav-item" + (st.page[st.tab] === k ? " on" : ""), "aria-current": st.page[st.tab] === k ? "page" : null, text: l, onclick: () => go(st.tab, k) }))));
    const k = key();
    const page_ = k === "sp_analyzer" ? "sp_analyzer" : k === "sp_buy" || k === "ri_buy" ? (k === "sp_buy" ? "sp_recs" : "ri_recs") : k;
    const params = k === "sp_analyzer" ? Object.fromEntries(Object.entries(st.analyzer).filter(([, v]) => v)) : st.params[page_];
    const body = el("div", { class: "stack" }, el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading Azure's records…"));
    page.appendChild(body);
    let d;
    try { d = await load(page_, params); }
    catch (e) { if (seq !== st.seq) return; body.textContent = ""; body.appendChild(el("div", { class: "notice error", text: e.message })); return; }
    if (seq !== st.seq) return;
    if (k !== "sp_analyzer" && k !== "sp_buy" && k !== "ri_buy") st.params[k] = Object.assign({}, d.params);
    body.textContent = "";
    const controls = selectors(k, d);
    if (controls) body.appendChild(controls);
    ({ sp_overview: spOverview, sp_inventory: inventory, sp_recs: spRecs, sp_analyzer: analyzer, sp_buy: buy, sp_util: util, sp_cov: cov,
       ri_overview: riOverview, ri_inventory: inventory, ri_recs: riRecs, ri_buy: buy, ri_util: util, ri_cov: cov })[k](body, d);
    if (k !== "sp_buy") body.appendChild(footer(d));
  }

  function selectors(k, d) {
    const list = SELECTORS[k];
    if (!list) return null;
    const p = st.params[k] || d.params || {};
    return el("div", { class: "controls cm-controls" }, list.map(([name, text]) => {
      const opts = name === "resource_type" ? [["all", "All resource types"]].concat((d.resource_types || []).map(t => [t, t])) : OPTIONS[name];
      const sel = el("select", { "aria-label": text }, opts.map(([v, l]) => el("option", { value: v, text: l })));
      sel.value = p[name] || opts[0][0];
      sel.addEventListener("change", () => setParam(name, sel.value));
      return el("label", { class: "ctl" }, text, sel);
    }));
  }
  function footer(d) {
    return el("div", { class: "cm-foot" },
      (d.errors || []).length ? el("div", { class: "notice" }, el("ul", {}, d.errors.map(n => el("li", { text: n })))) : null,
      el("p", { class: "muted", text: `Source: ${d.source}. ${d.read_at ? "Read from Azure " + U().fmtTs(d.read_at) + "; read again every hour." : "Not read from Azure yet; the jobs function reads it every hour."}` }));
  }
  function why(text) { return text ? el("div", { class: "notice" }, el("p", { text })) : null; }
  function covKpi(c) {
    if (!c || c.state !== "ok") return ["Coverage (last 30 days)", "—", c && c.reason ? "The cost export cannot say" : ""];
    return ["Coverage (last 30 days)", pct(c.total.coverage_pct), `${money(c.total.on_demand, c.currency)} of eligible usage paid at pay-as-you-go prices`];
  }

  // ------------------------------------------------------------ savings plans
  function spOverview(body, d) {
    const rec = d.recommendation, r = rec && rec.recommended, exp = d.expiring || [];
    body.appendChild(K().card("Savings plans overview", "What you hold, and what Azure recommends", why(d.why), K().kpis([
      ["Active savings plans", d.why ? "—" : String(d.active), (d.hourly || []).map(h => hourly(h.hourly, h.currency) + " commitment").join(" · ")],
      ["Utilization (last 30 days)", pct(d.utilization_30d), "Azure's own figure, weighted by commitment"],
      covKpi(d.coverage),
      ["Expiring within 90 days", d.why ? "—" : String(exp.length), exp.length ? `first on ${day(exp[0].end)}` : ""],
      ["Recommended commitment", r ? hourly(r.hourly, rec.currency) : "—", r ? `1 year, from the last 30 days` : "Azure recommends none"],
      ["Estimated saving", r ? money(r.savings_month, rec.currency) + " a month" : "—", r ? `${pct(r.savings_pct)} of ${money(rec.cost_without_month, rec.currency)} eligible spend` : ""],
    ]), el("div", { class: "card-foot" },
      el("button", { type: "button", class: "btn", text: "View inventory", onclick: () => go("sp", "inventory") }),
      el("button", { type: "button", class: "btn primary", text: "Open Purchase Analyzer", onclick: () => go("sp", "analyzer") }))));
  }
  function inventory(body, d) {
    const sp = st.tab === "sp";
    const cols = sp ? [{ label: "Name", get: p => p.name }, { label: "Plan", get: p => p.plan }, { label: "Commitment", num: true, get: p => hourly(p.hourly, p.currency), raw: p => p.hourly }]
      : [{ label: "Name", get: p => p.name }, { label: "Resource type", get: p => p.resource_type }, { label: "SKU", get: p => p.sku }, { label: "Location", get: p => p.location },
         { label: "Quantity", num: true, get: p => p.quantity }];
    body.appendChild(K().card(sp ? "Savings plans" : "Reservations", "Active first, the next to expire first", why(d.why), d.why ? null : K().table(cols.concat([
      { label: "Status", get: p => K().statusPill(p.status) }, { label: "Term", get: p => termText(p.term) }, { label: "Billing", get: p => p.billing },
      { label: "Scope", get: p => [p.scope, p.scope_name].filter(Boolean).join(": ") },
      { label: "Utilization 7 / 30 days", num: true, get: p => `${pct(p.utilization_7d)} / ${pct(p.utilization_30d)}`, raw: p => p.utilization_30d },
      { label: "Ends", get: p => day(p.end), raw: p => p.end }, { label: "Days left", num: true, get: p => p.days_left }, { label: "Renews", get: p => p.renew ? "Yes" : "No" }]),
      d.items, { file: sp ? "azure-savings-plans" : "azure-reservations", empty: sp ? "You hold no savings plans." : "You hold no reservations.",
        emptySub: "Azure's recommendations show whether one would pay off." }),
      el("div", { class: "card-foot" }, portalLink(d.portal.manage, "Manage in the Azure portal"))));
  }
  function spRecs(body, d) {
    const recs = d.recommendations || [];
    body.appendChild(K().card("Savings plan recommendations", `Azure's own, for each subscription, ${termText(d.params.term).toLowerCase()}, from the last ${label("lookback", d.params.lookback)}`,
      K().table([{ label: "Subscription", get: r => r.subscription_name }, { label: "Plan", get: r => r.plan },
        { label: "Hourly commitment", num: true, get: r => hourly(r.recommended.hourly, r.currency), raw: r => r.recommended.hourly },
        { label: "Saving a month", num: true, get: r => money(r.recommended.savings_month, r.currency), raw: r => r.recommended.savings_month },
        { label: "Saving", num: true, get: r => pct(r.recommended.savings_pct), raw: r => r.recommended.savings_pct },
        { label: "Coverage", num: true, get: r => pct(r.recommended.coverage_pct), raw: r => r.recommended.coverage_pct },
        { label: "Utilization", num: true, get: r => pct(r.recommended.utilization_pct), raw: r => r.recommended.utilization_pct },
        { label: "Eligible spend a month", num: true, get: r => money(r.cost_without_month, r.currency), raw: r => r.cost_without_month },
        { label: "Usage looked at", get: r => `${day(r.first_day)} – ${day(r.last_day)}` },
        { label: "", get: r => el("button", { type: "button", class: "btn-ghost", text: "Analyze", onclick: () => { Object.assign(st.analyzer, { term: d.params.term, lookback: d.params.lookback, subscription: r.subscription, hourly: "" }); go("sp", "analyzer"); } }) }],
        recs, { file: "azure-savings-plan-recommendations", empty: "Azure recommends no savings plan for this term and period.",
          emptySub: "Azure recommends one only when a subscription has usage a savings plan could cover: virtual machines, App Service Premium v3 or Isolated v2, Functions Premium, Container Instances or Container Apps." }),
      d.advisor ? el("p", { class: "muted", text: `Azure Advisor shows ${d.advisor} savings plan recommendation${d.advisor === 1 ? "" : "s"} too; they are in Optimize.` }) : null));
  }

  function analyzer(body, d) {
    const a = st.analyzer, sel = (name, text) => {
      const s = el("select", { "aria-label": text }, OPTIONS[name].map(([v, l]) => el("option", { value: v, text: l })));
      s.value = a[name];
      s.addEventListener("change", () => { a[name] = s.value; a.hourly = ""; render(); });
      return el("label", { class: "ctl" }, text, s);
    };
    const amount = el("input", { type: "number", min: "0", step: "0.001", inputmode: "decimal", value: a.hourly || (d.chosen ? String(d.chosen.hourly) : ""), "aria-label": "Hourly commitment" });
    const run = () => { a.hourly = amount.value.trim(); render(); };
    amount.addEventListener("keydown", e => { if (e.key === "Enter") run(); });
    const own = d.engine === "costlens", who = own ? "CostLens" : "Azure";
    const engines = d.engines || [];
    const pickEngine = engines.length > 1 ? (() => { const s = el("select", { "aria-label": "Worked out by" }, [["azure", "Azure, hour by hour"], ["costlens", "CostLens, from your cost export"]].map(([v, l]) => el("option", { value: v, text: l })));
      s.value = d.engine; s.addEventListener("change", () => { a.engine = s.value; a.hourly = ""; render(); }); return el("label", { class: "ctl" }, "Worked out by", s); })() : null;
    const subs = d.subscriptions || [];
    const pickSub = subs.length > 1 ? (() => { const s = el("select", { "aria-label": "Subscription" }, subs.map(v => el("option", { value: v, text: v }))); s.value = d.subscription || subs[0]; s.addEventListener("change", () => { a.subscription = s.value; a.hourly = ""; render(); }); return el("label", { class: "ctl" }, "Subscription", s); })() : null;
    body.appendChild(K().card("Purchase Analyzer", own ? "Try an hourly commitment before buying. Azure made no simulation for this period, so CostLens applies the savings plan to each day of your cost export, with Microsoft's discount for each meter."
        : "Try an hourly commitment before buying. Azure simulated each hour of the period for many commitments; CostLens reads that curve.",
      el("div", { class: "controls cm-controls" }, pickEngine, sel("term", "Term"), sel("lookback", "Based on the past"), pickSub,
        el("label", { class: "ctl" }, `Hourly commitment (${d.currency || ""})`, amount), el("button", { type: "button", class: "btn primary", text: "Analyze", onclick: run })),
      own ? el("p", { class: "muted", text: "Leave the amount empty to see the commitment that would have saved the most." }) : null));
    const leftOut = () => [(d.not_covered || []).length ? el("p", { class: "muted", text: `A savings plan does not cover: ${d.not_covered.map(x => `${x.meter} (${money(x.on_demand, d.currency)})`).join(", ")}.` }) : null,
      (d.not_priced || []).length ? el("p", { class: "muted", text: `Not in this analysis, because Microsoft's price list gave no answer for them: ${d.not_priced.slice(0, 6).map(x => x.meter).join(", ")}${d.not_priced.length > 6 ? ` and ${d.not_priced.length - 6} more` : ""}.` }) : null].filter(Boolean);
    if (d.state !== "ok") { body.appendChild(K().empty("Nothing to analyze for this term and period.", d.reason)); leftOut().forEach(x => body.appendChild(x)); return; }
    const c = d.chosen, rec = d.recommended, cur = d.currency;
    if (!c && d.reason) body.appendChild(el("div", { class: "notice neutral", text: d.reason }));
    if (c) body.appendChild(K().card(`A commitment of ${hourly(c.hourly, cur)}`, own ? (c.how === "chosen" ? "Worked out by CostLens from your cost export" : "The amount that saves the most, worked out by CostLens")
        : c.how === "simulated by Azure" ? "Simulated by Azure" : `Estimated ${c.how}`, K().kpis([
      ["Saving a month", money(c.savings_month, cur), `${pct(c.savings_pct)} of ${money(d.cost_without_month, cur)}`, c.savings_month > 0 ? "down" : ""],
      ["Commitment a month", money(c.commitment_month, cur), `${termText(d.term).toLowerCase()} term`],
      ["Unused commitment a month", money(c.wastage_month, cur), `utilization ${pct(c.utilization_pct)}`],
      ["Still pay-as-you-go a month", money(c.on_demand_month, cur), `coverage ${pct(c.coverage_pct)}`],
      [`Recommended by ${who}`, rec.hourly ? hourly(rec.hourly, cur) : "None", rec.hourly ? `saves ${money(rec.savings_month, cur)} a month` : "no amount saves money"],
    ]), c.note ? el("p", { class: "muted", text: c.note }) : null));
    const curve = d.curve || [];
    body.appendChild(K().card("Saving for each hourly commitment", `Each bar is one amount ${who} worked out; past the best one, unused commitment eats the saving`,
      K().bars(curve.map(p => ({ ...p, saving: Math.max(0, p.savings_month || 0), loss: Math.max(0, -(p.savings_month || 0)) })),
        [{ key: "saving", label: "Saving a month", color: 1 }, { key: "loss", label: "Loss a month", color: 3 }],
        { labelOf: p => String(p.hourly), axis: v => money(v, cur, 0), value: v => money(v, cur), legend: true }),
      K().table([{ label: "Hourly commitment", num: true, get: p => hourly(p.hourly, cur), raw: p => p.hourly },
        { label: "Saving a month", num: true, get: p => money(p.savings_month, cur), raw: p => p.savings_month }, { label: "Saving", num: true, get: p => pct(p.savings_pct), raw: p => p.savings_pct },
        { label: "Coverage", num: true, get: p => pct(p.coverage_pct), raw: p => p.coverage_pct }, { label: "Utilization", num: true, get: p => pct(p.utilization_pct), raw: p => p.utilization_pct },
        { label: "Unused a month", num: true, get: p => money(p.wastage_month, cur), raw: p => p.wastage_month }], curve, { file: "azure-purchase-analyzer" }),
      el("div", { class: "card-foot" }, el("button", { type: "button", class: "btn", text: "Buy this commitment", onclick: () => { st.buy.form = null; st.buy.quote = null; go("sp", "buy"); } }))));
    if (own && (d.days || []).length) body.appendChild(K().card("Day by day", `${day(d.first_day)} to ${day(d.last_day)}, with ${c ? hourly(c.hourly, cur) : "this commitment"}`, K().table([
      { label: "Day", get: x => day(x.day), raw: x => x.day }, { label: "Commitment", num: true, get: x => money(x.commitment, cur), raw: x => x.commitment },
      { label: "Still pay-as-you-go", num: true, get: x => money(x.on_demand, cur), raw: x => x.on_demand }, { label: "Coverage now", num: true, get: x => pct(x.coverage_now_pct), raw: x => x.coverage_now_pct },
      { label: "Coverage with this plan", num: true, get: x => pct(x.coverage_pct), raw: x => x.coverage_pct }, { label: "Utilization", num: true, get: x => pct(x.utilization_pct), raw: x => x.utilization_pct }], d.days, { file: "azure-purchase-analyzer-by-day" })));
    leftOut().forEach(x => body.appendChild(x));
    if (own) { U().how && body.appendChild(U().how("How the Purchase Analyzer works", `CostLens took every day from ${day(d.first_day)} to ${day(d.last_day)} in your cost export, across all subscriptions, and applied the savings plan the way Microsoft does: each hour the commitment pays for eligible use at the savings plan price, the use with the largest discount first, until it is spent. The rest is paid at pay-as-you-go prices, and what is not spent is lost.`,
      ...(d.notes || []), "The monthly figures scale the period's totals to 730 hours. Nothing is bought.")); return; }
    U().how && body.appendChild(U().how("How the Purchase Analyzer works", `Azure looked at every hour from ${day(d.first_day)} to ${day(d.last_day)} in subscription ${d.subscription} and worked out, for each commitment, what you would have paid with the savings plan, how much of it would have gone unused, and what would still have been paid at pay-as-you-go prices.`,
      "The monthly figures scale Azure's totals for the period to 730 hours. An amount between two that Azure simulated is a straight-line estimate between them.",
      "A savings plan is billed every hour whether it is used or not, so the best commitment is usually a little below your lowest steady usage."));
  }

  // ------------------------------------------------------------ buying a savings plan: an administrator, Azure's check, a typed confirmation
  const STATUS = { bought: "Bought", pending: "Accepted, being set up by Azure", refused: "Not bought: Azure refused", failed: "Not bought: Azure says it failed",
                   asked: "Sent, no answer recorded", unknown: "Not known: check Inventory" };
  st.buy = { form: null, quote: null, done: null, error: "", token: "" };
  const subName = id => { const a = ((U().state.status || {}).accounts || []).find(x => x.id === id); return a ? `${a.name} (${id})` : id; };
  function orderLines(o, t) {
    return el("dl", { class: "cm-order" }, [["Savings plan", "Compute savings plan, billed monthly"], ["Billed to", subName(o.subscription)],
      ["Applies to", o.scope === "Shared" ? "Every subscription of the billing account" : "This subscription only"], ["Term", termText(o.term)],
      ["Hourly commitment", `${hourly(Number(o.hourly_commitment), o.currency)}`], ["Commitment over the whole term", `${money(Number(t.total), t.currency)} for ${t.hours.toLocaleString("en-US")} hours`],
      ["Each month", `about ${money(Number(t.monthly), t.currency)}`], ["Starts", "as soon as Azure accepts it"]].map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]));
  }
  async function spBuy(body, d) {
    const b = st.buy, seq = st.seq;
    let info;
    try { info = await U().api("/api/commitments/purchases"); } catch (e) { body.appendChild(el("div", { class: "notice error", text: e.message })); return; }
    if (seq !== st.seq) return;
    const subs = ((U().state.status || {}).accounts || []).map(a => a.id), top = (d.recommendations || [])[0];
    if (!b.form) b.form = { subscription: (top && top.subscription) || subs[0] || "", scope: "Shared", term: st.analyzer.term || "P1Y", hourly_commitment: st.analyzer.hourly || (top ? String(top.recommended.hourly) : ""), currency: info.currency || d.currency };
    const f = b.form, set = (k, v) => { f[k] = v; b.quote = null; b.error = ""; render(); };
    const pick = (text, k, opts) => { const sel = el("select", { "aria-label": text }, opts.map(([v, l]) => el("option", { value: v, text: l }))); sel.value = f[k]; sel.addEventListener("change", () => set(k, sel.value)); return el("label", { class: "ctl" }, text, sel); };
    const portal = el("div", { class: "card-foot" }, portalLink(d.portal.savings_plan, "Buy in the Azure portal instead"));
    if (!info.enabled) body.appendChild(el("div", { class: "notice neutral", text: "Buying is switched off in CostLens. You can still see what was ordered here." }));
    else if (!info.configured) body.appendChild(K().card("Purchase savings plans", "Not set up yet", el("p", { text: info.setup }),
      el("p", { class: "muted", text: "Until then, buy in the Azure portal: open the savings plan purchase and enter the commitment you settled on in the Purchase Analyzer." }), portal));
    else if (!info.can_buy) body.appendChild(el("div", { class: "notice neutral", text: "Only an administrator can buy a savings plan. You can see what was ordered here." }));
    else if (b.done) {
      body.appendChild(K().card(b.done.status === "bought" ? "The savings plan is bought" : "Azure accepted the order", `Order ${b.done.order_id ? b.done.order_id.split("/").pop() : "number not returned by Azure"}`, orderLines(b.done.order, b.done.totals),
        el("div", { class: "notice neutral", text: "Azure shows a new savings plan in Inventory within an hour or so, and in the utilization report from the next day." }),
        el("div", { class: "card-foot" }, el("button", { class: "btn", type: "button", text: "Order another", onclick: () => { b.done = null; b.form = null; render(); } }))));
    } else {
      const amount = el("input", { type: "text", "aria-label": `Hourly commitment (${f.currency})`, value: f.hourly_commitment, inputmode: "decimal", placeholder: "for example 0.250" });
      amount.addEventListener("input", () => { f.hourly_commitment = amount.value; });
      amount.addEventListener("change", () => { if (b.quote) set("hourly_commitment", amount.value); });
      const review = el("button", { class: "btn primary", type: "button", text: "Review the order" });
      review.addEventListener("click", async () => {
        review.disabled = true; b.error = "";
        try { b.quote = await U().api("/api/commitments/quote", { method: "POST", body: { order: { subscription: f.subscription, scope: f.scope, term: f.term, hourly_commitment: f.hourly_commitment.trim(), currency: f.currency } } }); b.token = crypto.randomUUID(); }
        catch (e) { b.quote = null; b.error = e.message; }
        render();
      });
      body.appendChild(K().card("Purchase savings plans", `A compute savings plan, billed monthly. Largest purchase here: ${hourly(Number(info.limit), f.currency)}.`,
        el("div", { class: "cm-form" }, pick("Billed to", "subscription", subs.map(x => [x, subName(x)])),
          pick("Applies to", "scope", [["Shared", "Every subscription of the billing account"], ["Single", "This subscription only"]]),
          pick("Term", "term", OPTIONS.term), el("label", { class: "ctl" }, `Hourly commitment (${f.currency})`, amount)),
        top ? el("p", { class: "muted", text: `Azure recommends ${hourly(top.recommended.hourly, top.currency)} for 1 year in ${subName(top.subscription)}. Try amounts in the Purchase Analyzer first.` }) : null,
        b.error ? el("div", { class: "notice error", text: b.error }) : null,
        b.quote ? null : el("div", { class: "card-foot" }, review, el("span", { class: "muted", text: "Nothing is bought yet. Azure checks the order first, and the next step shows the whole cost." }))));
      if (b.quote) {
        const q = b.quote, typed = el("input", { type: "text", "aria-label": "Type the hourly commitment to confirm", placeholder: q.order.hourly_commitment, inputmode: "decimal", autocomplete: "off" });
        const go_ = el("button", { class: "btn primary", type: "button", text: "Buy savings plan", disabled: true });
        typed.addEventListener("input", () => { go_.disabled = typed.value.trim() !== q.order.hourly_commitment; });
        go_.addEventListener("click", async () => {
          go_.disabled = true; typed.disabled = true;
          try { b.done = await U().api("/api/commitments/buy", { method: "POST", body: { order: q.order, token: b.token, confirm: typed.value.trim() } }); b.quote = null; b.error = ""; }
          catch (e) { b.quote = null; b.error = e.message; }
          render();
        });
        body.appendChild(K().card("Review the order", "Azure checked it and accepts it. This is what you commit to", orderLines(q.order, q.totals),
          el("div", { class: "notice cm-warn", text: "A savings plan cannot be cancelled. You pay this commitment every hour of the term, also in hours when you use less." }),
          el("div", { class: "cm-form" }, el("label", { class: "ctl" }, `Type the hourly commitment (${q.order.hourly_commitment}) to confirm`, typed)),
          el("div", { class: "card-foot" }, go_, el("button", { class: "btn", type: "button", text: "Change the order", onclick: () => { b.quote = null; render(); } }))));
      }
    }
    const rows = info.purchases || [];
    body.appendChild(K().card("Ordered through CostLens", rows.length ? `${rows.length} order${rows.length === 1 ? "" : "s"}` : "", rows.length ? K().table([
      { label: "When", get: r => U().fmtTs(r.created_at), raw: r => r.created_at }, { label: "By", get: r => r.user }, { label: "Billed to", get: r => subName(r.order.subscription) },
      { label: "Applies to", get: r => r.order.scope }, { label: "Term", get: r => termText(r.order.term) },
      { label: "Hourly commitment", num: true, get: r => hourly(Number(r.order.hourly_commitment), r.order.currency), raw: r => r.order.hourly_commitment },
      { label: "Whole term", num: true, get: r => money(Number(r.totals.total), r.totals.currency), raw: r => r.totals.total },
      { label: "Result", get: r => STATUS[r.status] || r.status }, { label: "Order", get: r => r.order_id ? r.order_id.split("/").pop() : (r.error ? r.error : "—") }], rows, { file: "azure-savings-plans-ordered" })
      : K().empty("Nothing was ordered through CostLens yet.")));
  }

  function buy(body, d) {
    if (st.tab === "sp") return spBuy(body, d);
    const sp = false, recs = d.recommendations || [], top = recs[0];
    body.appendChild(K().card(sp ? "Purchase savings plans" : "Purchase reservations", "Buying is done in the Azure portal; CostLens does not buy in Azure",
      el("p", { text: sp ? "Open the savings plan purchase in the Azure portal and enter the commitment you settled on in the Purchase Analyzer. Choose the billing subscription, the scope (one subscription, a resource group, or shared), the term and monthly or upfront billing."
        : "Open the reservation purchase in the Azure portal, choose the product, then the SKU, location, quantity, term and scope from the recommendation." }),
      top ? el("p", { class: "muted", text: sp ? `Azure recommends ${hourly(top.recommended.hourly, top.currency)} for 1 year in subscription ${top.subscription}, saving about ${money(top.recommended.savings_month, top.currency)} a month.`
        : `The largest recommendation: ${top.quantity} × ${top.sku} (${top.resource_type}) in ${top.location}, saving about ${money(top.savings_month, top.currency)} a month.` }) : null,
      el("div", { class: "card-foot" }, portalLink(sp ? d.portal.savings_plan : d.portal.reservation, sp ? "Buy a savings plan in the Azure portal" : "Buy a reservation in the Azure portal"),
        sp ? el("button", { type: "button", class: "btn-ghost", text: "Back to the Purchase Analyzer", onclick: () => go("sp", "analyzer") }) : null)));
  }

  // ------------------------------------------------------------ reservations
  function riOverview(body, d) {
    const exp = d.expiring || [];
    body.appendChild(K().card("Reservations overview", "What you hold, and what Azure recommends", why(d.why), K().kpis([
      ["Active reservations", d.why ? "—" : String(d.active), d.held ? `${d.held} in all` : ""],
      ["Utilization (last 30 days)", pct(d.utilization_30d), "Azure's own figure, weighted by quantity"],
      covKpi(d.coverage),
      ["Expiring within 90 days", d.why ? "—" : String(exp.length), exp.length ? `first on ${day(exp[0].end)}` : ""],
      ["Recommendations", String(d.recommendations), "1 year, from the last 30 days"],
      ["Estimated saving", (d.savings || []).length ? d.savings.map(s => money(s.savings_month, s.currency)).join(" + ") + " a month" : "—", ""],
    ]), el("div", { class: "card-foot" },
      el("button", { type: "button", class: "btn", text: "View inventory", onclick: () => go("ri", "inventory") }),
      el("button", { type: "button", class: "btn primary", text: "View recommendations", onclick: () => go("ri", "recs") }))));
  }
  function riRecs(body, d) {
    body.appendChild(K().card("Reservation recommendations", `Azure's own, ${termText(d.params.term).toLowerCase()}, from the last ${label("lookback", d.params.lookback)}; amounts a month`,
      K().table([{ label: "Resource type", get: r => r.resource_type }, { label: "SKU", get: r => r.sku }, { label: "Location", get: r => r.location },
        { label: "Quantity", num: true, get: r => r.quantity }, { label: "Subscription", get: r => r.subscription_name },
        { label: "Pay-as-you-go", num: true, get: r => money(r.cost_without_month, r.currency), raw: r => r.cost_without_month },
        { label: "With the reservation", num: true, get: r => money(r.cost_with_month, r.currency), raw: r => r.cost_with_month },
        { label: "Saving", num: true, get: r => money(r.savings_month, r.currency), raw: r => r.savings_month },
        { label: "Usage since", get: r => day(r.first_day) }], d.recommendations, { file: "azure-reservation-recommendations",
          empty: "Azure recommends no reservation for this term and period.", emptySub: "Azure recommends one only for steady usage of a product that has reservations." }),
      d.advisor ? el("p", { class: "muted", text: `Azure Advisor shows ${d.advisor} reservation recommendation${d.advisor === 1 ? "" : "s"} too; they are in Optimize.` }) : null));
  }

  // ------------------------------------------------------------ utilization and coverage
  function util(body, d) {
    const sp = st.tab === "sp", range = `${day(d.period.start)} – ${day(d.period.end)}`;
    if (d.why) { body.appendChild(K().card("Utilization", range, why(d.why))); return; }
    body.appendChild(K().card("Utilization", range, K().kpis([
      ["Average utilization", pct(d.average_30d), "last 30 days, Azure's own figure"],
      sp ? ["Unused commitment", d.unused === null ? "—" : money(d.unused, d.currency), "in the period, from the daily figures"] : null,
      [sp ? "Savings plans" : "Reservations", String(d.held), ""]]),
      K().bars(d.days || [], [{ key: "utilization_pct", label: "Utilization", color: 1 }], { labelOf: p => day(p.day), fmt: "pct", max: 100, title: "Daily utilization" })));
    body.appendChild(K().card(sp ? "By savings plan" : "By reservation", "The least used first", K().table([{ label: "Name", get: r => r.name },
      { label: "Average utilization", num: true, get: r => pct(r.utilization_pct), raw: r => r.utilization_pct }, { label: "Days", num: true, get: r => r.days }],
      d.each, { file: sp ? "azure-savings-plan-utilization" : "azure-reservation-utilization", empty: sp ? "No savings plan was in use in this period." : "No reservation was in use in this period." })));
  }
  function cov(body, d) {
    const sp = st.tab === "sp", range = `${day(d.period.start)} – ${day(d.period.end)}`;
    if (d.state !== "ok") { body.appendChild(K().card("Coverage", range, K().empty("Coverage cannot be worked out from your cost export.", d.reason))); return; }
    const c = d.currency, t = d.total;
    body.appendChild(K().card("Coverage", `${range} · eligible usage at pay-as-you-go prices`, K().kpis([
      ["Coverage", pct(t.coverage_pct), sp ? "of usage a savings plan could pay for" : "of usage a reservation could pay for"],
      ["Covered", money(t.covered, c), "at pay-as-you-go prices"], ["Not covered", money(t.on_demand, c), "paid at pay-as-you-go prices"]]),
      K().bars(d.periods, [{ key: "covered", label: sp ? "Covered by savings plans" : "Covered by reservations", color: 1 }, { key: "on_demand", label: "Pay-as-you-go", color: 3 }],
        { labelOf: p => d.params.granularity === "MONTHLY" ? p.key : day(p.key), axis: v => money(v, c, 0), value: v => money(v, c) })));
    body.appendChild(K().card("By service", "Eligible usage only", K().table([{ label: "Service", get: r => r.key },
      { label: "Coverage", num: true, get: r => pct(r.coverage_pct), raw: r => r.coverage_pct }, { label: "Covered", num: true, get: r => money(r.covered, c), raw: r => r.covered },
      { label: "Pay-as-you-go", num: true, get: r => money(r.on_demand, c), raw: r => r.on_demand }], d.services, { file: "azure-coverage", empty: "No eligible usage in this period." })));
  }

  window.CostLensAzureCommitments = { render };
})();
