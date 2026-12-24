/* CostLens: Commitments in the Google Cloud workspace. Committed use discounts: what you hold, how much of your VM use they cover,
   what Google recommends, and buying a resource-based commitment (an administrator, a typed confirmation, a record before and after).
   From Google's own records through /api/commitments. Values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const K = () => window.CostLensCommitments.kit;
  const CACHE_MS = 5 * 60 * 1000;
  const st = { page: "overview", params: {}, cache: new Map(), seq: 0, buy: {} };
  const PAGES = [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["buy", "Purchase commitments"], ["cov", "Coverage report"]];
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
    try { d = await load(asked, st.params[asked]); }
    catch (e) { if (seq !== st.seq) return; body.textContent = ""; body.appendChild(el("div", { class: "notice error", text: e.message })); return; }
    if (seq !== st.seq) return;
    body.textContent = "";
    if (st.page === "cov") body.appendChild(selectors(d));
    ({ overview, inventory, recs, buy, cov })[st.page](body, d);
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
