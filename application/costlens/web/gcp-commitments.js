/* CostLens: Commitments in the Google Cloud workspace. Committed use discounts: what you hold, how much of your VM use they cover,
   what Google recommends, and buying a resource-based commitment (an administrator, a typed confirmation, a record before and after).
   From Google's own records through /api/commitments. Values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const K = () => window.CostLensCommitments.kit;
  const CACHE_MS = 5 * 60 * 1000;
  const st = { page: "overview", params: {}, cache: new Map(), seq: 0, buy: {}, an: { region: "", series: "", term: "1", lookback: "30d", vcpu: "", memory_gb: "" } };
  const PAGES = [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["analyzer", "Purchase Analyzer"], ["buy", "Purchase commitments"], ["cov", "Coverage report"]];
  const OPTIONS = { period: [["7d", "Last 7 days"], ["30d", "Last 30 days"], ["90d", "Last 90 days"]], granularity: [["DAILY", "Daily"], ["MONTHLY", "Monthly"]] };
  const SYMBOLS = { USD: ["$", "en-US"], INR: ["₹", "en-IN"], EUR: ["€", "en-IE"], GBP: ["£", "en-GB"], JPY: ["¥", "ja-JP"] };
  const STATUS = { bought: "Bought", pending: "Google is creating it", refused: "Refused by Google", failed: "Failed", unknown: "Not known: look at Inventory", asked: "Sent" };

  const el = (...a) => U().h(...a);
  function money(n, code, digits) {
    if (n === null || n === undefined) return "—";
    const [sym, loc] = SYMBOLS[code] || [(code || "") + " ", "en-US"];
    const d = digits !== undefined ? digits : Math.abs(n) >= 1000 ? 0 : 2;
    return (n < 0 ? "-" : "") + sym + Math.abs(n).toLocaleString(loc, { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  const pct = n => K().pct(n);
  const day = s => s ? U().fmtDate(String(s).slice(0, 10)) : "—";
  const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener noreferrer", class: "btn", text });

  async function load(page, params) {
    const qs = new URLSearchParams(Object.assign({ page }, params || {})).toString();
    const hit = st.cache.get(qs);
    if (hit && Date.now() - hit.at < CACHE_MS) return hit.data;
    const data = await U().api("/api/commitments?" + qs);
    st.cache.set(qs, { at: Date.now(), data });
    return data;
  }
  function go(page) { st.page = page; render(); }

  async function render() {
    const page = document.getElementById("commitmentsPage");
    const seq = ++st.seq;
    page.textContent = "";
    page.appendChild(el("div", { class: "page-head" }, el("h2", { text: "Commitments" }),
      el("p", { class: "muted", text: "Google Cloud committed use discounts: what you hold, how much of your VM use they cover, and what Google recommends buying. CostLens changes nothing in Google Cloud, except when an administrator buys a commitment here." })));
    page.appendChild(el("nav", { class: "cm-subnav", "aria-label": "Commitment pages" }, PAGES.map(([k, l]) =>
      el("button", { type: "button", class: "cm-subnav-item" + (st.page === k ? " on" : ""), "aria-current": st.page === k ? "page" : null, text: l, onclick: () => go(k) }))));
    const asked = st.page === "buy" ? "cud_recs" : "cud_" + st.page;
    const body = el("div", { class: "stack" }, el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading Google's records…"));
    page.appendChild(body);
    let d;
    try { d = await load(asked, asked === "cud_analyzer" ? Object.fromEntries(Object.entries(st.an).filter(([, v]) => v)) : st.params[asked]); }
    catch (e) { if (seq !== st.seq) return; body.textContent = ""; body.appendChild(el("div", { class: "notice error", text: e.message })); return; }
    if (seq !== st.seq) return;
    body.textContent = "";
    if (st.page === "cov") body.appendChild(selectors(d));
    ({ overview, inventory, recs, analyzer, buy, cov })[st.page](body, d);
    if (st.page !== "buy") body.appendChild(footer(d));
  }

  function selectors(d) {
    const p = Object.assign({}, d.params);
    return el("div", { class: "controls cm-controls" }, [["period", "Time range"], ["granularity", "Granularity"]].map(([name, text]) => {
      const sel = el("select", { "aria-label": text }, OPTIONS[name].map(([v, l]) => el("option", { value: v, text: l })));
      sel.value = p[name];
      sel.addEventListener("change", () => { st.params.cud_cov = Object.assign({}, p, { [name]: sel.value }); render(); });
      return el("label", { class: "ctl" }, text, sel);
    }));
  }
  function footer(d) {
    return el("div", { class: "cm-foot" },
      (d.errors || []).length ? el("div", { class: "notice" }, el("ul", {}, d.errors.map(n => el("li", { text: n })))) : null,
      el("p", { class: "muted", text: `Source: ${d.source}. ${d.read_at ? "Read from Google Cloud " + U().fmtTs(d.read_at) + "; read again every hour." : "Not read from Google Cloud yet; the jobs function reads it every hour."}` }));
  }
  const why = text => text ? el("div", { class: "notice" }, el("p", { text })) : null;
  function covKpi(c) {
    if (!c || c.state !== "ok" || !c.total || c.total.coverage_pct === null) return ["Coverage (last 30 days)", "—", "no VM use in the bill yet"];
    return ["Coverage (last 30 days)", pct(c.total.coverage_pct), `${money(c.total.on_demand, c.currency)} of VM use paid at on-demand prices`];
  }

  function overview(body, d) {
    const exp = d.expiring || [], best = d.best;
    body.appendChild(K().card("Committed use discounts", "What you hold, and what Google recommends", why(d.why), K().kpis([
      ["Active commitments", d.why ? "—" : String(d.active), d.vcpu ? `${d.vcpu} vCPUs committed` : ""],
      covKpi(d.coverage),
      ["Commitment fees (last 30 days)", d.coverage && d.coverage.total ? money(d.coverage.total.fees, d.currency) : "—", "what the commitments cost"],
      ["Expiring within 90 days", d.why ? "—" : String(exp.length), exp.length ? `first on ${day(exp[0].end)}` : ""],
      ["Recommendations", String(d.recommendations), "Google's own"],
      ["Best estimated saving", best && best.savings_month !== null ? money(best.savings_month, best.currency) + " a month" : "—", best ? best.region || "" : "Google recommends none"],
    ]), el("div", { class: "card-foot" },
      el("button", { type: "button", class: "btn", text: "View inventory", onclick: () => go("inventory") }),
      el("button", { type: "button", class: "btn primary", text: "View recommendations", onclick: () => go("recs") }))));
  }
  function inventory(body, d) {
    body.appendChild(K().card("Commitments", "Active first, the next to end first", why(d.why), d.why ? null : K().table([
      { label: "Name", get: c => c.name }, { label: "Region", get: c => c.region }, { label: "Status", get: c => K().statusPill(String(c.status || "").toLowerCase()) },
      { label: "Term", get: c => c.plan }, { label: "Type", get: c => c.type }, { label: "vCPUs", num: true, get: c => c.vcpu || "—" },
      { label: "Memory (GB)", num: true, get: c => c.memory_gb || "—" }, { label: "Ends", get: c => day(c.end), raw: c => c.end },
      { label: "Days left", num: true, get: c => c.days_left }, { label: "Renews", get: c => c.renews ? "Yes" : "No" }],
      d.items, { file: "gcp-commitments", empty: "You hold no committed use discounts.", emptySub: "Google's recommendations show whether one would pay off." }),
      el("div", { class: "card-foot" }, link(d.console.manage, "Manage in the Google Cloud console"))));
  }
  function recs(body, d) {
    body.appendChild(K().card("Recommendations", "Google's own, from your VM use; amounts a month", K().table([
      { label: "What Google recommends", get: r => r.description }, { label: "Region", get: r => r.region },
      { label: "Saving", num: true, get: r => r.savings_month === null ? "not counted" : money(r.savings_month, r.currency), raw: r => r.savings_month },
      { label: "Priority", get: r => r.priority }, { label: "Updated", get: r => day(r.refreshed) }], d.recommendations,
      { file: "gcp-commitment-recommendations", empty: d.read ? "Google recommends no commitment right now." : "Google's recommendations have not been read yet.",
        emptySub: "Google recommends one only for steady VM use over the last 30 days." }),
      el("div", { class: "card-foot" }, el("button", { type: "button", class: "btn primary", text: "Purchase a commitment", onclick: () => go("buy") }))));
  }
  function cov(body, d) {
    const range = `${day(d.period.start)} – ${day(d.period.end)}`, c = d.currency, t = d.total;
    body.appendChild(K().card("Coverage", `${range} · VM vCPU and memory use at on-demand prices`, K().kpis([
      ["Coverage", pct(t.coverage_pct), "of VM use a commitment paid for"], ["Covered", money(t.covered, c), "committed use credits"],
      ["Not covered", money(t.on_demand, c), "paid at on-demand prices"], ["Commitment fees", money(t.fees, c), "what commitments cost in the period"]]),
      K().bars(d.periods, [{ key: "covered", label: "Covered by commitments", color: 1 }, { key: "on_demand", label: "On-demand", color: 3 }],
        { labelOf: p => d.params.granularity === "MONTHLY" ? p.key : day(p.key), axis: v => money(v, c, 0), value: v => money(v, c) })));
    body.appendChild(K().card("By machine series", "VM use only", K().table([{ label: "Series", get: r => r.key },
      { label: "Coverage", num: true, get: r => pct(r.coverage_pct), raw: r => r.coverage_pct }, { label: "Covered", num: true, get: r => money(r.covered, c), raw: r => r.covered },
      { label: "On-demand", num: true, get: r => money(r.on_demand, c), raw: r => r.on_demand }, { label: "Fees", num: true, get: r => money(r.fees, c), raw: r => r.fees }],
      d.series, { file: "gcp-commitment-coverage", empty: "No VM use in this period." })));
  }

  // ------------------------------------------------------------ Purchase Analyzer: Google has none, so CostLens works it out from the bill
  function analyzer(body, d) {
    const a = st.an, cur = d.currency, parts = d.parts || {}, core = parts.core || {}, ram = parts.ram || {};
    const pick = (text, value, opts, on) => { const s = el("select", { "aria-label": text }, opts.map(([v, l]) => el("option", { value: v, text: l }))); s.value = value; s.addEventListener("change", () => on(s.value)); return el("label", { class: "ctl" }, text, s); };
    const options = d.options || [];
    const where = options.length ? pick("Machine series and region", `${d.region || options[0].region}|${d.series || options[0].series}`,
      options.map(o => [`${o.region}|${o.series}`, `${o.series} in ${o.region} (${money(o.on_demand, cur)} on demand)`]), v => { [a.region, a.series] = v.split("|"); a.vcpu = ""; a.memory_gb = ""; render(); }) : null;
    const vcpu = el("input", { type: "text", inputmode: "numeric", "aria-label": "vCPUs", value: a.vcpu || (core.state === "ok" ? String(core.amount) : ""), placeholder: "best" });
    const memory = el("input", { type: "text", inputmode: "decimal", "aria-label": "Memory (GB)", value: a.memory_gb || (ram.state === "ok" ? String(ram.amount) : ""), placeholder: "best" });
    const run = () => { a.vcpu = vcpu.value.trim(); a.memory_gb = memory.value.trim(); render(); };
    [vcpu, memory].forEach(x => x.addEventListener("keydown", e => { if (e.key === "Enter") run(); }));
    body.appendChild(K().card("Purchase Analyzer", "Try a resource-based commitment before buying. Google offers no analyzer, so CostLens applies the commitment to each day of your billing export, at Google's commitment price for the series.",
      el("div", { class: "controls cm-controls" }, where,
        pick("Term", a.term, [["1", "1 year"], ["3", "3 years"]], v => { a.term = v; a.vcpu = ""; a.memory_gb = ""; render(); }),
        pick("Based on the past", a.lookback, [["7d", "7 days"], ["30d", "30 days"], ["60d", "60 days"]], v => { a.lookback = v; render(); }),
        el("label", { class: "ctl" }, "vCPUs", vcpu), el("label", { class: "ctl" }, "Memory (GB)", memory),
        el("button", { type: "button", class: "btn primary", text: "Analyze", onclick: run })),
      el("p", { class: "muted", text: "Leave vCPUs or memory empty to see the amount that would have saved the most. Memory is bought in steps of 0.25 GB." })));
    if (d.state !== "ok") { body.appendChild(K().empty("Nothing to analyze for this series and period.", d.reason)); return; }
    const s = d.summary, unit = p => p.unit === "vCPU" ? "vCPUs" : "GB";
    body.appendChild(K().card(`${d.series} in ${d.region}, ${a.term === "3" ? "3 years" : "1 year"}`, [core, ram].filter(p => p.state === "ok").map(p => `${p.amount} ${unit(p)}`).join(" and "), K().kpis([
      ["Saving a month", money(s.savings_month, cur), `${pct(s.savings_pct)} less than on demand`, s.savings_month > 0 ? "down" : ""],
      ["Commitment a month", money(s.commitment_month, cur), "billed for the whole term, used or not"],
      ["Unused commitment a month", money(s.wastage_month, cur), `utilization ${pct(s.utilization_pct)}`],
      ["Still on demand a month", money(s.on_demand_month, cur), `coverage ${pct(s.coverage_pct)}`]]),
      K().table([{ label: "Resource", get: p => p.unit }, { label: "Amount", num: true, get: p => p.state === "ok" ? `${p.amount} ${unit(p)}` : "—" },
        { label: "Saves the most", num: true, get: p => p.state === "ok" ? `${p.recommended} ${unit(p)}` : "—" },
        { label: "Google's discount", num: true, get: p => p.state === "ok" ? pct(p.discount_pct) : "no price" },
        { label: "Price an hour, committed", num: true, get: p => p.state === "ok" ? money(p.price, cur, 4) : "—" }, { label: "On demand", num: true, get: p => p.state === "ok" ? money(p.on_demand_price, cur, 4) : "—" },
        { label: "Saving a month", num: true, get: p => p.state === "ok" ? money(p.result.savings_month, cur) : p.reason }, { label: "Coverage", num: true, get: p => p.state === "ok" ? pct(p.result.coverage_pct) : "—" },
        { label: "Utilization", num: true, get: p => p.state === "ok" ? pct(p.result.utilization_pct) : "—" }], [core, ram].filter(p => p.unit), { file: "gcp-purchase-analyzer" }),
      d.buyable && d.type ? el("div", { class: "card-foot" }, el("button", { type: "button", class: "btn", text: "Buy this commitment", onclick: () => {
        st.buy.form = { project: "", region: d.region, plan: a.term === "3" ? "THIRTY_SIX_MONTH" : "TWELVE_MONTH", type: d.type, vcpu: core.state === "ok" ? String(core.amount) : "", memory_gb: ram.state === "ok" ? String(ram.amount) : "" };
        st.buy.quote = null; st.buy.done = null; go("buy"); } })) : el("p", { class: "muted", text: `CostLens cannot buy a ${d.series} commitment; use the Google Cloud console.` })));
    if (core.state === "ok" && (core.curve || []).length > 1) body.appendChild(K().card("Saving for each number of vCPUs", "Past the best one, vCPUs paid for and not used eat the saving",
      K().bars(core.curve.map(p => ({ ...p, saving: Math.max(0, p.savings_month || 0), loss: Math.max(0, -(p.savings_month || 0)) })), [{ key: "saving", label: "Saving a month", color: 1 }, { key: "loss", label: "Loss a month", color: 3 }],
        { labelOf: p => String(p.amount), axis: v => money(v, cur, 0), value: v => money(v, cur), legend: true })));
    if ((d.days || []).length) body.appendChild(K().card("Day by day", `${day(d.first_day)} to ${day(d.last_day)}`, K().table([
      { label: "Day", get: x => day(x.day), raw: x => x.day }, { label: "Commitment", num: true, get: x => money(x.commitment, cur), raw: x => x.commitment },
      { label: "Still on demand", num: true, get: x => money(x.on_demand, cur), raw: x => x.on_demand }, { label: "Coverage now", num: true, get: x => pct(x.coverage_now_pct), raw: x => x.coverage_now_pct },
      { label: "Coverage with this commitment", num: true, get: x => pct(x.coverage_pct), raw: x => x.coverage_pct }, { label: "Utilization", num: true, get: x => pct(x.utilization_pct), raw: x => x.utilization_pct }], d.days, { file: "gcp-purchase-analyzer-by-day" })));
    U().how && body.appendChild(U().how("How the Purchase Analyzer works", `CostLens took the on-demand vCPU and memory use of ${d.series} in ${d.region} from your billing export, day by day from ${day(d.first_day)} to ${day(d.last_day)}, after the free tier and after any commitment you hold.`,
      "A resource-based commitment pays for that many vCPUs and that much memory every hour at the commitment price, whether they are used or not. Use above it is paid on demand. vCPUs and memory are worked out apart, as Google bills them.",
      "Google's discount is its commitment price against its on-demand price for this series and region, from its price catalogue. The on-demand price is the one your bill charged.",
      ...(d.notes || []), "Sustained use discounts that some series get on use without a commitment are not counted, so for those series the real saving is lower. Nothing is bought."));
  }

  function orderLines(o, s) {
    return el("dl", { class: "cm-order" }, [["Commitment", `Resource-based, ${s.series} machine series`], ["Project", o.project], ["Region", o.region], ["Term", s.term],
      ["vCPUs", String(s.vcpu)], ["Memory", `${s.memory_gb} GB`], ["Billing", "monthly, for the whole term"], ["Starts", "as soon as Google creates it"]]
      .map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]));
  }
  async function buy(body, d) {
    const b = st.buy, seq = st.seq;
    let info;
    try { info = await U().api("/api/commitments/purchases"); } catch (e) { body.appendChild(el("div", { class: "notice error", text: e.message })); return; }
    if (seq !== st.seq) return;
    const projects = info.projects || [];
    if (!b.form) b.form = { project: projects[0] || "", region: "", plan: "TWELVE_MONTH", type: "GENERAL_PURPOSE_E2", vcpu: "", memory_gb: "" };
    if (!b.form.project) b.form.project = projects[0] || "";  // a form from the Purchase Analyzer names no project
    const f = b.form, set = (k, v) => { f[k] = v; b.quote = null; b.error = ""; render(); };
    const pick = (text, k, opts) => { const sel = el("select", { "aria-label": text }, opts.map(([v, l]) => el("option", { value: v, text: l }))); sel.value = f[k]; sel.addEventListener("change", () => set(k, sel.value)); return el("label", { class: "ctl" }, text, sel); };
    const field = (text, k, placeholder, mode) => { const input = el("input", { type: "text", "aria-label": text, value: f[k], placeholder, inputmode: mode || "text", autocomplete: "off" });
      input.addEventListener("input", () => { f[k] = input.value; }); input.addEventListener("change", () => { if (b.quote) set(k, input.value); }); return el("label", { class: "ctl" }, text, input); };
    const console_ = el("div", { class: "card-foot" }, link(d.console.buy, "Buy in the Google Cloud console instead"), link(d.console.spend, "Spend-based commitments"));
    if (!info.enabled) body.appendChild(el("div", { class: "notice neutral", text: "Buying is switched off in CostLens. You can still see what was ordered here." }));
    else if (!info.configured) body.appendChild(K().card("Purchase commitments", "Not set up yet", el("p", { text: info.setup }), console_));
    else if (!info.can_buy) body.appendChild(el("div", { class: "notice neutral", text: "Only an administrator can buy a commitment. You can see what was ordered here." }));
    else if (b.done) {
      body.appendChild(K().card(b.done.status === "bought" ? "The commitment is bought" : "Google is creating the commitment", b.done.commitment, orderLines(b.done.order, b.done.summary),
        el("div", { class: "notice neutral", text: "Google lists a new commitment in Inventory within an hour, and its credits show in the bill from the next day." }),
        el("div", { class: "card-foot" }, el("button", { class: "btn", type: "button", text: "Order another", onclick: () => { b.done = null; b.form = null; render(); } }))));
    } else {
      const review = el("button", { class: "btn primary", type: "button", text: "Review the order" });
      review.addEventListener("click", async () => {
        review.disabled = true; b.error = "";
        try { b.quote = await U().api("/api/commitments/quote", { method: "POST", body: { order: { project: f.project, region: f.region.trim(), plan: f.plan, type: f.type, vcpu: f.vcpu.trim(), memory_gb: f.memory_gb.trim() } } }); b.token = crypto.randomUUID(); }
        catch (e) { b.quote = null; b.error = e.message; }
        render();
      });
      const top = (d.recommendations || [])[0];
      body.appendChild(K().card("Purchase commitments", info.limit_vcpu ? `A resource-based commitment. Largest purchase here: ${info.limit_vcpu} vCPUs.` : "A resource-based commitment for one machine series in one region.",
        el("div", { class: "cm-form" }, pick("Project", "project", projects.map(p => [p, p])), field("Region", "region", "for example asia-south1"),
          pick("Machine series", "type", Object.entries(info.types || {}).map(([k, v]) => [k, v])), pick("Term", "plan", Object.entries(info.plans || {}).map(([k, v]) => [k, v])),
          field("vCPUs", "vcpu", "for example 2", "numeric"), field("Memory (GB)", "memory_gb", "for example 8", "decimal")),
        top ? el("p", { class: "muted", text: `Google recommends: ${top.description}` }) : null,
        b.error ? el("div", { class: "notice error", text: b.error }) : null,
        b.quote ? null : el("div", { class: "card-foot" }, review, el("span", { class: "muted", text: "Nothing is bought yet. Google checks the region first, and the next step shows what you commit to." })),
        console_));
      if (b.quote) {
        const q = b.quote, typed = el("input", { type: "text", "aria-label": "Type the number of vCPUs to confirm", placeholder: q.order.vcpu, inputmode: "numeric", autocomplete: "off" });
        const go_ = el("button", { class: "btn primary", type: "button", text: "Buy commitment", disabled: true });
        typed.addEventListener("input", () => { go_.disabled = typed.value.trim() !== q.order.vcpu; });
        go_.addEventListener("click", async () => {
          go_.disabled = true; typed.disabled = true;
          try { b.done = await U().api("/api/commitments/buy", { method: "POST", body: { order: q.order, token: b.token, confirm: typed.value.trim() } }); b.quote = null; b.error = ""; }
          catch (e) { b.quote = null; b.error = e.message; }
          render();
        });
        const quotas = (q.checked_by_google || {}).quotas || [];
        body.appendChild(K().card("Review the order", `Google says ${q.order.region} is up. This is what you commit to`, orderLines(q.order, q.summary),
          quotas.length ? el("p", { class: "muted", text: "Commitment quotas in this region: " + quotas.map(x => `${x.metric} ${x.usage} of ${x.limit}`).join(", ") }) : null,
          el("div", { class: "notice cm-warn", text: q.summary.note }),
          el("div", { class: "cm-form" }, el("label", { class: "ctl" }, `Type the number of vCPUs (${q.order.vcpu}) to confirm`, typed)),
          el("div", { class: "card-foot" }, go_, el("button", { class: "btn", type: "button", text: "Change the order", onclick: () => { b.quote = null; render(); } }))));
      }
    }
    const rows = info.purchases || [];
    body.appendChild(K().card("Ordered through CostLens", rows.length ? `${rows.length} order${rows.length === 1 ? "" : "s"}` : "", rows.length ? K().table([
      { label: "When", get: r => U().fmtTs(r.created_at), raw: r => r.created_at }, { label: "By", get: r => r.user }, { label: "Project", get: r => r.order.project },
      { label: "Region", get: r => r.order.region }, { label: "Series", get: r => r.summary.series }, { label: "Term", get: r => r.summary.term },
      { label: "vCPUs", num: true, get: r => r.order.vcpu }, { label: "Memory (GB)", num: true, get: r => r.order.memory_gb },
      { label: "Result", get: r => STATUS[r.status] || r.status }, { label: "Commitment", get: r => r.commitment || r.error || "—" }], rows, { file: "gcp-commitments-ordered" })
      : K().empty("Nothing was ordered through CostLens yet.")));
  }

  window.CostLensGcpCommitments = { render };
})();
