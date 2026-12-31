/* CostLens: Commitments module (Savings Plans and Reservations), modelled on the AWS Billing and Cost Management console.
   Read-only: data comes from Cost Explorer through /api/commitments. All values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const SVG = "http://www.w3.org/2000/svg";
  const CACHE_MS = 5 * 60 * 1000;
  const st = { tab: "sp", page: { sp: "overview", ri: "overview" }, params: {}, cache: new Map(), seq: 0 };

  const PAGES = {
    sp: [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["analyzer", "Purchase Analyzer"], ["buy", "Purchase Savings Plans"], ["policy", "Coverage policy"], ["util", "Utilization report"], ["cov", "Coverage report"]],
    ri: [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["util", "Utilization report"], ["cov", "Coverage report"]],
  };
  const PERIOD = [["7d", "Last 7 days"], ["30d", "Last 30 days"], ["90d", "Last 90 days"], ["mtd", "Month to date"], ["last_month", "Last month"],
                  ["6m", "Last 6 months"], ["12m", "Last 12 months"], ["custom", "Custom dates…"]];
  const RI_SERVICES = [["ec2", "Amazon EC2"], ["rds", "Amazon RDS"], ["elasticache", "Amazon ElastiCache"], ["opensearch", "Amazon OpenSearch Service"],
                       ["redshift", "Amazon Redshift"], ["memorydb", "Amazon MemoryDB"]];
  const OPTIONS = {
    period: PERIOD,
    granularity: [["DAILY", "Daily"], ["MONTHLY", "Monthly"]],
    plan_type: [["COMPUTE_SP", "Compute Savings Plans"], ["EC2_INSTANCE_SP", "EC2 Instance Savings Plans"], ["SAGEMAKER_SP", "SageMaker AI Savings Plans"], ["DATABASE_SP", "Database Savings Plans"]],
    term: [["ONE_YEAR", "1 year"], ["THREE_YEARS", "3 years"]],
    payment: [["NO_UPFRONT", "No upfront"], ["PARTIAL_UPFRONT", "Partial upfront"], ["ALL_UPFRONT", "All upfront"]],
    lookback: [["SEVEN_DAYS", "7 days"], ["THIRTY_DAYS", "30 days"], ["SIXTY_DAYS", "60 days"]],
    scope: [["PAYER", "Payer (all accounts)"], ["LINKED", "Linked accounts"]],
    offering_class: [["STANDARD", "Standard"], ["CONVERTIBLE", "Convertible"]],
    sp_group_by: [["SERVICE", "Service"], ["INSTANCE_TYPE_FAMILY", "Instance family"], ["REGION", "Region"]],
    ri_group_by: [["INSTANCE_TYPE", "Instance type"], ["REGION", "Region"], ["LINKED_ACCOUNT", "Linked account"], ["PLATFORM", "Platform"],
                  ["DATABASE_ENGINE", "Database engine"], ["TENANCY", "Tenancy"]],
    ri_service: RI_SERVICES,
    ri_service_all: [["all", "All services"]].concat(RI_SERVICES),
  };
  const SELECTORS = {
    sp_overview: [], sp_inventory: [["period", "Time range"]],
    sp_recs: [["plan_type", "Savings Plans type"], ["term", "Term"], ["payment", "Payment option"], ["lookback", "Based on the past"], ["scope", "Recommendation level"]],
    sp_util: [["period", "Time range"], ["granularity", "Granularity"]],
    sp_cov: [["period", "Time range"], ["granularity", "Granularity"], ["group_by", "Group by", "sp_group_by"]],
    ri_overview: [], ri_inventory: [["period", "Time range"]],
    ri_util: [["period", "Time range"], ["granularity", "Granularity"], ["service", "Service", "ri_service_all"]],
    ri_cov: [["period", "Time range"], ["granularity", "Granularity"], ["service", "Service", "ri_service"], ["group_by", "Group by", "ri_group_by"]],
    ri_recs: [["service", "Service", "ri_service"], ["term", "Term"], ["payment", "Payment option"], ["lookback", "Based on the past"],
              ["scope", "Recommendation level"], ["offering_class", "Offering class (EC2)"]],
  };

  function el(...a) { return U().h(...a); }
  function key() { return st.tab + "_" + st.page[st.tab]; }
  function usd(n, digits) {
    if (n === null || n === undefined) return "—";
    const d = digits !== undefined ? digits : Math.abs(n) >= 1000 ? 0 : 2;
    return (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function hourly(n) { return n === null || n === undefined ? "—" : usd(n, 3) + "/hr"; }
  function pct(n) { return n === null || n === undefined ? "—" : `${(+n).toFixed(1)}%`; }
  function num(n, d) { return n === null || n === undefined ? "—" : (+n).toLocaleString("en-US", { maximumFractionDigits: d === undefined ? 1 : d }); }
  function day(s) { return s ? U().fmtDate(String(s)) : "—"; }
  function label(list, v) { const hit = (OPTIONS[list] || []).find(([k]) => k === v); return hit ? hit[1] : v; }
  function kpis(items) { return el("div", { class: "kpis" }, items.filter(Boolean).map(([l, v, sub, cls]) => U().kpi(l, v, sub, cls))); }
  function card(title, sub, ...body) {
    return el("div", { class: "card cm-card" },
      el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: title }), sub ? el("div", { class: "card-range", text: sub }) : null)),
      ...body);
  }
  function empty(text, sub) { return el("div", { class: "empty-pins cm-empty" }, el("p", { text }), sub ? el("p", { class: "muted", text: sub }) : null); }
  function statusPill(s) {
    const v = String(s || "unknown").toLowerCase();
    const cls = v === "active" ? "on_track" : /queued|pending/.test(v) ? "acknowledged" : /retired|returned|failed|expired/.test(v) ? "open" : "waiting";
    return el("span", { class: "status-pill st-" + cls, text: s || "—" });
  }
  function rangeText(p) { return p ? `${day(p.Start)} – ${day(addDays(p.End, -1))}` : ""; }
  function addDays(iso, n) { const d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
  function periodLabel(r, granularity) {
    if (granularity === "MONTHLY" || (r.start && r.end && r.start.slice(8) === "01" && (r.end > addDays(r.start, 20)))) {
      const [y, m] = r.start.split("-");
      return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][+m - 1] + " " + y;
    }
    return day(r.start);
  }

  // ------------------------------------------------------------ table with CSV download
  function table(cols, rows, opts) {
    const o = opts || {};
    if (!rows || !rows.length) return empty(o.empty || "No data for this selection.", o.emptySub);
    const head = el("tr", {}, cols.map(c => el("th", { class: c.num ? "num" : "", text: c.label })));
    const body = rows.map(r => el("tr", {}, cols.map(c => {
      const v = c.get(r);
      const td = el("td", { class: c.num ? "num" : "" });
      if (v instanceof Node) td.appendChild(v); else td.textContent = v === null || v === undefined || v === "" ? "—" : String(v);
      return td;
    })));
    const csv = () => {
      const esc = v => { let s = v === null || v === undefined ? "" : String(v); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
      const lines = [cols.map(c => esc(c.label)).join(",")].concat(rows.map(r => cols.map(c => esc(c.raw ? c.raw(r) : (c.get(r) instanceof Node ? c.get(r).textContent : c.get(r)))).join(",")));
      const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
      const a = el("a", { href: url, download: (o.file || "commitments") + ".csv" });
      document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    return el("div", {},
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl cm-tbl" }, el("thead", {}, head), el("tbody", {}, body))),
      el("div", { class: "card-foot" }, el("span", { class: "muted", text: `${rows.length} row${rows.length === 1 ? "" : "s"}` + (o.truncated ? " (list truncated)" : "") }),
        el("button", { type: "button", class: "btn-ghost", text: "Download CSV", onclick: csv })));
  }

  // ------------------------------------------------------------ SVG bar chart (stacked series, optional fixed max)
  function svg(tag, attrs, parent) {
    const n = document.createElementNS(SVG, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function bars(points, series, opts) {
    const o = opts || {};
    if (!points.length) return empty("No data for this period.");
    const W = o.width || 760, H = o.width ? 260 : 220, m = { l: 62, r: 10, t: 12, b: 34 };
    const totals = points.map(p => series.reduce((a, s) => a + (+p[s.key] || 0), 0));
    const max = o.max || Math.max(1, ...totals) * 1.08;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "cm-chart-svg", role: "img", "aria-label": o.title || "chart" });
    const y = v => m.t + (H - m.t - m.b) * (1 - v / max);
    for (let i = 0; i <= 4; i++) {
      const v = max * i / 4;
      svg("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: "cm-grid" }, root);
      const t = svg("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "cm-axis" }, root);
      t.textContent = o.fmt === "pct" ? `${Math.round(v)}%` : o.axis ? o.axis(v) : usdShort(v, o.fmt);
    }
    const bw = (W - m.l - m.r) / points.length;
    const every = Math.max(1, Math.ceil(points.length / 12));
    points.forEach((p, i) => {
      let base = 0;
      const x = m.l + i * bw + bw * 0.15;
      series.forEach((s, si) => {
        const v = +p[s.key] || 0;
        if (v > 0) {
          const r = svg("rect", { x, width: Math.max(1, bw * 0.7), y: y(base + v), height: Math.max(0, y(base) - y(base + v)), class: "cm-s" + (s.color === undefined ? si : s.color), rx: 2 }, root);
          const tip = svg("title", {}, r);
          tip.textContent = `${o.labelOf(p)} · ${s.label}: ${o.fmt === "pct" ? pct(v) : o.fmt === "hours" ? num(v) + " h" : o.value ? o.value(v) : usd(v)}`;
        }
        base += v;
      });
      if (i % every === 0) {
        const t = svg("text", { x: x + bw * 0.35, y: H - m.b + 16, "text-anchor": "middle", class: "cm-axis" }, root);
        t.textContent = o.labelOf(p);
      }
    });
    const legend = series.length > 1 || o.legend ? el("div", { class: "cm-legend" }, series.map((s, si) =>
      el("span", {}, el("i", { class: "cm-swatch cm-s" + (s.color === undefined ? si : s.color) }), s.label))) : null;
    return el("div", { class: "cm-chart" }, root, legend);
  }
  function usdShort(v, fmt) {
    if (fmt === "hours") return v >= 1000 ? `${(v / 1000).toFixed(v >= 10000 ? 0 : 1)}k h` : `${Math.round(v)} h`;
    return v >= 1000 ? `$${(v / 1000).toFixed(v >= 10000 ? 0 : 1)}k` : `$${Math.round(v)}`;
  }

  // ------------------------------------------------------------ data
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

  // ------------------------------------------------------------ layout
  async function render() {
    const page = document.getElementById("commitmentsPage");
    const seq = ++st.seq;
    page.textContent = "";
    page.appendChild(el("div", { class: "page-head" }, el("h2", { text: "Commitments" }),
      el("p", { class: "muted", text: "Savings Plans and Reservations as in the AWS Billing and Cost Management console, from the same Cost Explorer APIs at payer level. CostLens changes nothing in AWS, except when an administrator buys a Savings Plan here or lets the coverage policy buy." })));
    page.appendChild(el("div", { class: "summary-row" },
      el("div", { class: "tabs", role: "tablist", "aria-label": "Commitment type" }, [["sp", "Savings Plans"], ["ri", "Reservations"]].map(([k, l]) =>
        el("button", { type: "button", role: "tab", class: st.tab === k ? "on" : "", "aria-selected": String(st.tab === k), text: l, onclick: () => go(k) })))));
    page.appendChild(el("nav", { class: "cm-subnav", "aria-label": st.tab === "sp" ? "Savings Plans pages" : "Reservations pages" }, PAGES[st.tab].map(([k, l]) =>
      el("button", { type: "button", class: "cm-subnav-item" + (st.page[st.tab] === k ? " on" : ""), "aria-current": st.page[st.tab] === k ? "page" : null,
                     text: l, onclick: () => go(st.tab, k) }))));
    const k = key();
    if (k === "sp_analyzer") { analyzer(page, seq); return; }
    if (k === "sp_buy") { buyPage(page, seq); return; }
    if (k === "sp_policy") { policyPage(page, seq); return; }
    const controls = selectors(k);
    if (controls) page.appendChild(controls);
    const body = el("div", { class: "stack" }, el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Loading from AWS Cost Explorer…"));
    page.appendChild(body);
    let data;
    try { data = await load(k, st.params[k]); }
    catch (e) { if (seq !== st.seq) return; body.textContent = ""; body.appendChild(el("div", { class: "notice error", text: e.message })); return; }
    if (seq !== st.seq) return;
    st.params[k] = Object.assign({}, data.params);
    if (controls) syncSelectors(controls, data.params);
    body.textContent = "";
    const views = { sp_overview: spOverview, sp_inventory: spInventory, sp_recs: spRecs, sp_util: spUtil, sp_cov: spCov,
                    ri_overview: riOverview, ri_inventory: riInventory, ri_util: riUtil, ri_cov: riCov, ri_recs: riRecs };
    views[k](body, data);
    body.appendChild(footer(data));
  }

  function selectors(k) {
    const list = SELECTORS[k];
    if (!list.length) return null;
    const p = st.params[k] || {};
    return el("div", { class: "card cm-controls" }, el("div", { class: "controls" }, list.map(([name, text, opt]) => {
      const id = "cm-" + name;
      const day = U().state.status && U().state.status.reference_date || new Date().toISOString().slice(0, 10);
      const sel = el("select", { id, "data-param": name, onchange: e => setParam(name, name === "period" && e.target.value === "custom" ? `${U().addDays(day, -30)}..${U().addDays(day, -1)}` : e.target.value) },
        OPTIONS[opt || name].map(([v, t]) => el("option", { value: v, text: t })));
      if (p[name]) sel.value = p[name];
      if (name !== "period") return el("div", { class: "ctl" }, el("label", { for: id, text }), sel);
      // custom dates travel as "first..last"; the menu shows them as one choice
      const own = String(p.period || "").split("..");
      if (own.length === 2) sel.value = "custom";
      return [el("div", { class: "ctl" }, el("label", { for: id, text }), sel),
        own.length === 2 ? el("div", { class: "ctl ctl-dates" }, U().datePair(own[0], own[1], (from, to) => setParam("period", `${from}..${to}`), { max: U().addDays(day, -1), min: U().addDays(day, -395) })) : null];
    })));
  }
  function syncSelectors(controls, params) {
    controls.querySelectorAll("select[data-param]").forEach(s => { const v = params[s.dataset.param]; if (v) s.value = String(v).includes("..") ? "custom" : v; });
  }
  function footer(d) {
    const c = d.cost_explorer || {};
    return el("div", { class: "cm-foot" },
      (d.notes || []).length ? el("div", { class: "notice" }, el("ul", {}, d.notes.map(n => el("li", { text: n })))) : null,
      el("p", { class: "muted", text: `Source: ${d.source} (${(d.apis || []).join(", ")}) · data fetched ${U().fmtTs(d.fetched)} · cached ${c.cache_hours} h · ` +
        `Cost Explorer calls this month: ${c.calls_this_month} of ${c.monthly_call_cap} ($${c.monthly_cap_usd} cap, $0.01 per call)` }));
  }

  // ------------------------------------------------------------ Savings Plans pages
  function spOverview(body, d) {
    const mtd = d.month_to_date || {}, last = d.last_month || {};
    const days = d.next_expiry ? Math.round((Date.parse(d.next_expiry) - Date.now()) / 864e5) : null;
    body.appendChild(card("Savings Plans overview", `Month to date · ${rangeText(d.period)} for the trend`, kpis([
      ["Month-to-date net savings", usd(mtd.net_savings_usd), `vs ${usd(mtd.on_demand_equivalent_usd)} on-demand equivalent`, "down"],
      ["Last month net savings", usd(last.net_savings_usd), last.start ? periodLabel(last, "MONTHLY") : ""],
      ["Utilization (month to date)", pct(mtd.utilization_pct), `${usd(mtd.unused_commitment_usd)} unused commitment`],
      ["Coverage (month to date)", pct(mtd.coverage_pct), `${usd(mtd.on_demand_spend_usd)} on-demand spend not covered`],
      ["Active Savings Plans", String(d.active_plans), hourly(d.active_hourly_commitment_usd) + " commitment"],
      ["Next expiry", day(d.next_expiry), days !== null ? `in ${days} days` : ""],
    ]), el("div", { class: "card-foot" },
      el("button", { type: "button", class: "btn", text: "View inventory", onclick: () => go("sp", "inventory") }),
      el("button", { type: "button", class: "btn primary", text: "View recommendations", onclick: () => go("sp", "recs") }))));
    const trend = d.trend || [];
    const lbl = r => periodLabel(r, "MONTHLY");
    body.appendChild(el("div", { class: "cm-grid2" },
      card("Net savings by month", "Savings Plans net savings vs on-demand", bars(trend, [{ key: "net_savings_usd", label: "Net savings", color: 1 }], { labelOf: lbl, width: 460 })),
      card("Coverage by month", "Spend covered by Savings Plans vs on-demand", bars(trend, [{ key: "covered_spend_usd", label: "Covered by Savings Plans", color: 1 },
        { key: "on_demand_spend_usd", label: "On-demand", color: 3 }], { labelOf: lbl, width: 460 }))));
    body.appendChild(card("Monthly summary", rangeText(d.period), table([
      { label: "Month", get: lbl }, { label: "Commitment", num: true, get: r => usd(r.total_commitment_usd), raw: r => r.total_commitment_usd },
      { label: "Used", num: true, get: r => usd(r.used_commitment_usd), raw: r => r.used_commitment_usd },
      { label: "Unused", num: true, get: r => usd(r.unused_commitment_usd), raw: r => r.unused_commitment_usd },
      { label: "Utilization", num: true, get: r => pct(r.utilization_pct), raw: r => r.utilization_pct },
      { label: "Net savings", num: true, get: r => usd(r.net_savings_usd), raw: r => r.net_savings_usd },
      { label: "On-demand equivalent", num: true, get: r => usd(r.on_demand_equivalent_usd), raw: r => r.on_demand_equivalent_usd },
      { label: "Covered spend", num: true, get: r => usd(r.covered_spend_usd), raw: r => r.covered_spend_usd },
      { label: "On-demand spend", num: true, get: r => usd(r.on_demand_spend_usd), raw: r => r.on_demand_spend_usd },
      { label: "Coverage", num: true, get: r => pct(r.coverage_pct), raw: r => r.coverage_pct }], trend.slice().reverse(), { file: "savings-plans-monthly" })));
  }

  function planColumns(withUsage) {
    const cols = [
      { label: "Savings Plan ID", get: p => p.id }, { label: "Account", get: p => p.account_name ? `${p.account_name} (${p.account_id})` : p.account_id },
      { label: "Type", get: p => p.type }, { label: "Region", get: p => p.region }, { label: "Instance family", get: p => p.instance_family },
      { label: "Term", get: p => p.term }, { label: "Payment option", get: p => p.payment_option },
      { label: "Start", get: p => day(p.start), raw: p => p.start }, { label: "End", get: p => day(p.end), raw: p => p.end },
      { label: "Days left", num: true, get: p => p.days_remaining }, { label: "Status", get: p => statusPill(p.status), raw: p => p.status },
      { label: "Commitment", num: true, get: p => hourly(p.hourly_commitment_usd), raw: p => p.hourly_commitment_usd },
      { label: "Upfront fee", num: true, get: p => usd(p.upfront_fee_usd), raw: p => p.upfront_fee_usd },
      { label: "Recurring fee", num: true, get: p => hourly(p.recurring_hourly_fee_usd), raw: p => p.recurring_hourly_fee_usd }];
    if (withUsage) cols.push(
      { label: "Utilization", num: true, get: p => pct(p.utilization_pct), raw: p => p.utilization_pct },
      { label: "Used commitment", num: true, get: p => usd(p.used_commitment_usd), raw: p => p.used_commitment_usd },
      { label: "Net savings", num: true, get: p => usd(p.net_savings_usd), raw: p => p.net_savings_usd },
      { label: "Data source", get: p => p.source === "CUR" ? el("span", { class: "muted", title: p.note || "", text: "CUR (Cost Explorer pending)" })
          : p.source === "DescribeSavingsPlans" ? "Savings Plans API" : "Cost Explorer", raw: p => p.source });
    return cols;
  }
  function spInventory(body, d) {
    const t = d.totals || {};
    body.appendChild(card("Savings Plans inventory", `Plans active in ${rangeText(d.period)} and since`, kpis([
      ["Savings Plans", String(t.plans || 0), `${t.active || 0} active`], ["Active hourly commitment", hourly(t.hourly_commitment_usd), "sum of active plans"]]),
      (d.plans || []).some(p => p.source === "CUR") ? el("div", { class: "notice neutral", text: "Plans marked CUR are billed in your Cost and Usage Report but not yet in Cost Explorer, which usually adds a new plan's utilization one to two days after purchase." }) : null,
      table(planColumns(true), d.plans, { file: "savings-plans-inventory", truncated: d.truncated, empty: "No Savings Plans in this period." })));
  }

  function spRecs(body, d) {
    const s = d.summary;
    const p = d.params;
    if (!s) { body.appendChild(card("Savings Plans recommendations", "", empty("AWS has no recommendation for this selection.", "Try another term, payment option or look-back period."))); return; }
    body.appendChild(card(`Recommended: ${label("plan_type", p.plan_type)}`,
      `${label("term", p.term)} · ${label("payment", p.payment)} · based on the past ${label("lookback", p.lookback)} · ${label("scope", p.scope)} · generated ${U().fmtTs(d.generated)}`,
      kpis([
        ["Estimated monthly savings", usd(s.estimated_monthly_savings_usd), `${pct(s.estimated_savings_pct)} vs on-demand`, "down"],
        ["Hourly commitment to purchase", hourly(s.hourly_commitment_usd), `≈ ${usd(s.monthly_commitment_usd)} a month`],
        ["Upfront cost", usd(s.upfront_cost_usd), label("payment", p.payment)],
        ["Estimated ROI", pct(s.estimated_roi_pct), "AWS estimate"],
        ["Current on-demand spend", usd(s.current_on_demand_spend_usd), "in the look-back period"],
        ["Estimated cost with Savings Plan", usd(s.estimated_total_cost_usd), "Savings Plan plus remaining on-demand"]]),
      el("div", { class: "notice neutral", text: "AWS recommendation from Cost Explorer; CostLens does not recompute it. Recommendations of different types overlap: choose one plan per workload. To buy, add it to the cart in the AWS console." }),
      p.plan_type === "EC2_INSTANCE_SP" ? null : el("div", { class: "card-foot" }, el("button", { class: "btn", type: "button", text: "Try other amounts in Purchase Analyzer",
        onclick: () => { st.an.form = Object.assign(blankAnalysis(), { plan_type: p.plan_type, term: p.term, payment: p.payment }); st.an.run = null; go("sp", "analyzer"); } }))));
    body.appendChild(card("Recommendation details", `${s.recommendation_count} recommendation${s.recommendation_count === 1 ? "" : "s"}`, table([
      { label: "Account", get: r => r.account_id }, { label: "Instance family", get: r => r.instance_family || "Any" }, { label: "Region", get: r => r.region || "Any" },
      { label: "Hourly commitment", num: true, get: r => hourly(r.hourly_commitment_usd), raw: r => r.hourly_commitment_usd },
      { label: "Upfront cost", num: true, get: r => usd(r.upfront_cost_usd), raw: r => r.upfront_cost_usd },
      { label: "Est. monthly savings", num: true, get: r => usd(r.estimated_monthly_savings_usd), raw: r => r.estimated_monthly_savings_usd },
      { label: "Est. savings %", num: true, get: r => pct(r.estimated_savings_pct), raw: r => r.estimated_savings_pct },
      { label: "Est. ROI", num: true, get: r => pct(r.estimated_roi_pct), raw: r => r.estimated_roi_pct },
      { label: "Est. utilization", num: true, get: r => pct(r.estimated_utilization_pct), raw: r => r.estimated_utilization_pct },
      { label: "Avg on-demand/hr", num: true, get: r => hourly(r.current_average_hourly_on_demand_usd), raw: r => r.current_average_hourly_on_demand_usd },
      { label: "Min on-demand/hr", num: true, get: r => hourly(r.current_minimum_hourly_on_demand_usd), raw: r => r.current_minimum_hourly_on_demand_usd },
      { label: "Max on-demand/hr", num: true, get: r => hourly(r.current_maximum_hourly_on_demand_usd), raw: r => r.current_maximum_hourly_on_demand_usd }],
      d.recommendations, { file: "savings-plans-recommendations", truncated: d.truncated })));
  }

  function spUtil(body, d) {
    const t = d.total || {};
    const g = d.params.granularity;
    const lbl = r => periodLabel(r, g);
    body.appendChild(card("Savings Plans utilization", rangeText(d.period), kpis([
      ["Utilization", pct(t.utilization_pct), "used / total commitment"], ["Total commitment", usd(t.total_commitment_usd)],
      ["Used commitment", usd(t.used_commitment_usd)], ["Unused commitment", usd(t.unused_commitment_usd), "", t.unused_commitment_usd > 0 ? "up" : ""],
      ["Net savings", usd(t.net_savings_usd), "", "down"], ["On-demand equivalent", usd(t.on_demand_equivalent_usd)]]),
      bars(d.series, [{ key: "used_commitment_usd", label: "Used commitment", color: 1 }, { key: "unused_commitment_usd", label: "Unused commitment", color: 7 }], { labelOf: lbl })));
    body.appendChild(card("Utilization by period", "", table([
      { label: "Period", get: lbl, raw: r => r.start }, { label: "Utilization", num: true, get: r => pct(r.utilization_pct), raw: r => r.utilization_pct },
      { label: "Commitment", num: true, get: r => usd(r.total_commitment_usd), raw: r => r.total_commitment_usd },
      { label: "Used", num: true, get: r => usd(r.used_commitment_usd), raw: r => r.used_commitment_usd },
      { label: "Unused", num: true, get: r => usd(r.unused_commitment_usd), raw: r => r.unused_commitment_usd },
      { label: "Net savings", num: true, get: r => usd(r.net_savings_usd), raw: r => r.net_savings_usd },
      { label: "On-demand equivalent", num: true, get: r => usd(r.on_demand_equivalent_usd), raw: r => r.on_demand_equivalent_usd }],
      (d.series || []).slice().reverse(), { file: "savings-plans-utilization" })));
    body.appendChild(card("Utilization by Savings Plan", rangeText(d.period), table(planColumns(true), d.plans, { file: "savings-plans-utilization-details", empty: "No Savings Plans in this period." })));
  }

  function spCov(body, d) {
    const t = d.total || {};
    const lbl = r => periodLabel(r, d.params.granularity);
    body.appendChild(card("Savings Plans coverage", rangeText(d.period), kpis([
      ["Coverage", pct(t.coverage_pct), "eligible spend covered by Savings Plans"], ["Spend covered by Savings Plans", usd(t.covered_spend_usd), "", "down"],
      ["On-demand spend (not covered)", usd(t.on_demand_spend_usd), "", t.on_demand_spend_usd > 0 ? "up" : ""],
      ["Total eligible spend", usd((t.covered_spend_usd || 0) + (t.on_demand_spend_usd || 0))]]),
      bars(d.series, [{ key: "covered_spend_usd", label: "Covered by Savings Plans", color: 1 }, { key: "on_demand_spend_usd", label: "On-demand", color: 3 }], { labelOf: lbl })));
    body.appendChild(card(`Coverage by ${label("sp_group_by", d.params.group_by).toLowerCase()}`, rangeText(d.period), table([
      { label: label("sp_group_by", d.params.group_by), get: r => r.group }, { label: "Coverage", num: true, get: r => pct(r.coverage_pct), raw: r => r.coverage_pct },
      { label: "Covered spend", num: true, get: r => usd(r.covered_spend_usd), raw: r => r.covered_spend_usd },
      { label: "On-demand spend", num: true, get: r => usd(r.on_demand_spend_usd), raw: r => r.on_demand_spend_usd },
      { label: "Total spend", num: true, get: r => usd(r.total_spend_usd), raw: r => r.total_spend_usd }],
      d.groups, { file: "savings-plans-coverage", truncated: d.truncated })));
  }

  // ------------------------------------------------------------ Reservations pages
  // ------------------------------------------------------------ Purchase Analyzer: what one planned Savings Plan would have done
  const today = () => new Date().toISOString().slice(0, 10);
  function blankAnalysis() {
    return { plan_type: "COMPUTE_SP", region: "", instance_family: "", scope: "PAYER", account_id: "", term: "ONE_YEAR", payment: "NO_UPFRONT", start: addDays(today(), -30), end: today(),
             exclude: [], mode: "recommended", target_coverage: "80", hourly_commitment: "" };
  }
  st.an = { form: blankAnalysis(), run: null, error: "", expiring: null };
  const MODES = [["recommended", "Recommended", "The commitment that saves the most"], ["coverage", "Target coverage (%)", "The commitment that reaches a share of covered use"], ["custom", "Custom", "An hourly amount you choose"]];
  function lines(points, series, opts) {
    // Hourly figures as lines: one path per series, the hours left to right.
    const W = 920, H = 250, L = 56, R = 12, T = 12, B = 26, top = Math.max(opts.top || 0, ...points.flatMap(p => series.map(x => p[x.key] || 0))) || 1;
    const x = i => L + (points.length > 1 ? i / (points.length - 1) : 0.5) * (W - L - R), y = v => T + (1 - v / top) * (H - T - B);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "cm-lines", role: "img", "aria-label": opts.label });
    [0, 0.5, 1].forEach(f => {
      svg("line", { x1: L, x2: W - R, y1: y(top * f), y2: y(top * f), class: "cm-grid" }, root);
      svg("text", { x: L - 8, y: y(top * f) + 4, "text-anchor": "end", class: "cm-tick" }, root).textContent = opts.fmt(top * f);
    });
    const days = points.map((p, i) => [String(p.start || "").slice(0, 10), i]).filter(([d], i, all) => i === 0 || d !== all[i - 1][0]);
    days.filter((_, i) => i % Math.max(1, Math.ceil(days.length / 8)) === 0).forEach(([d, i]) => { svg("text", { x: x(i), y: H - 8, "text-anchor": "middle", class: "cm-tick" }, root).textContent = U().fmtDate(d).replace(/,? \d{4}$/, ""); });
    series.forEach(sr => {
      const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p[sr.key] || 0).toFixed(1)}`).join(" ");
      const line = svg("path", { d: path, fill: "none", "stroke-width": sr.flat ? 1.5 : 1.6, class: "cm-line" }, root);
      line.style.stroke = `var(--c${sr.color})`;
      if (sr.flat) line.setAttribute("stroke-dasharray", "5 4");
    });
    return el("div", { class: "cm-chart" }, root, el("div", { class: "cm-legend" }, series.map(sr => { const dot = el("i"); dot.style.background = `var(--c${sr.color})`; return el("span", {}, dot, sr.label); })));
  }
  function analysisResult(r) {
    if (r.status === "FAILED") return card("The analysis did not finish", "", el("div", { class: "notice error", text: r.error }));
    const s = r.summary, c = r.chosen, hours = r.series || [], view = st.an.view || "cost";
    const points = hours.map(h => Object.assign({}, h, { commitment: s.hourly_commitment_usd }));
    const charts = { cost: ["Cost", lines(points, [{ key: "on_demand_usd", label: "On-demand cost left, each hour", color: 3 }, { key: "commitment", label: "New hourly commitment", color: 1, flat: true }], { fmt: v => usd(v, 2), label: "Cost each hour" })],
                     coverage: ["Coverage", lines(points, [{ key: "current_coverage_pct", label: "Coverage now", color: 7 }, { key: "estimated_coverage_pct", label: "Coverage with this plan", color: 1 }], { fmt: v => v.toFixed(0) + "%", top: 100, label: "Coverage each hour" })],
                     utilization: ["Utilization", lines(points, [{ key: "utilization_pct", label: "Use of the new commitment", color: 1 }], { fmt: v => v.toFixed(0) + "%", top: 100, label: "Utilization each hour" })] };
    const byDay = new Map();
    hours.forEach(h => { const d = String(h.start).slice(0, 10), row = byDay.get(d) || { day: d, n: 0, cost: 0, now: 0, then: 0, use: 0 }; row.n += 1; row.cost += h.on_demand_usd || 0; row.now += h.current_coverage_pct || 0; row.then += h.estimated_coverage_pct || 0; row.use += h.utilization_pct || 0; byDay.set(d, row); });
    const gain = s.estimated_coverage_pct !== null && s.current_coverage_pct !== null ? s.estimated_coverage_pct - s.current_coverage_pct : null;
    return [card("Analysis", `${label("plan_type", c.plan_type)} · ${label("term", c.term)} · ${label("payment", c.payment)} · ${day(c.start)} – ${day(c.end)}${c.excluded ? ` · ${c.excluded} expiring plan${c.excluded === 1 ? "" : "s"} left out` : ""}`,
        kpis([["Estimated monthly savings", usd(s.estimated_monthly_savings_usd), `${pct(s.estimated_savings_pct)} less than on-demand`, "down"],
              ["Average hourly coverage increase", gain === null ? "—" : `${gain >= 0 ? "+" : ""}${gain.toFixed(1)} points`, `${pct(s.current_coverage_pct)} now, ${pct(s.estimated_coverage_pct)} with this plan`],
              ["Average hourly utilization", pct(s.estimated_utilization_pct), "of the new commitment"],
              ["Hourly commitment", hourly(s.hourly_commitment_usd), s.existing_hourly_commitment_usd ? `on top of ${hourly(s.existing_hourly_commitment_usd)} you have` : "you have none of this kind yet"],
              ["Upfront cost", usd(s.upfront_cost_usd), label("payment", c.payment)], ["Estimated return", pct(s.estimated_roi_pct), "savings as a share of the cost"]]),
        hours.length ? [el("div", { class: "tabs", role: "tablist", "aria-label": "Chart" }, Object.entries(charts).map(([k, [name]]) => el("button", { type: "button", role: "tab", class: view === k ? "on" : "", "aria-selected": String(view === k), text: name,
            onclick: () => { st.an.view = k; drawAnalysis(); } }))), charts[view][1]] : empty("AWS gave no hourly figures for this analysis."),
        c.mode === "recommended" && !s.hourly_commitment_usd ? el("div", { class: "notice neutral", text: `AWS recommends no commitment of this kind: the use it would cover is too small or too uneven (${usd(s.current_on_demand_spend_usd)} on-demand in the look-back period). Try a custom amount to see what a small commitment would do.` }) : null,
        el("div", { class: "notice neutral", text: "These are AWS's figures: the planned Savings Plan applied to every hour of the look-back period, together with the plans you already have. Nothing was bought." }),
        s.hourly_commitment_usd ? el("div", { class: "card-foot" }, el("button", { class: "btn", type: "button", text: "Go to purchase with this commitment",
          onclick: () => { st.buy.form = Object.assign(blankOrder(), { plan_type: c.plan_type, term: c.term, payment: c.payment, region: c.region || "", instance_family: c.instance_family || "", hourly_commitment: s.hourly_commitment_usd.toFixed(3) }); st.buy.quote = null; st.buy.done = null; go("sp", "buy"); } })) : null),
      hours.length ? card("Day by day", `${num(s.lookback_hours, 0)} hours analysed`, table([
        { label: "Day", get: d => day(d.day), raw: d => d.day }, { label: "On-demand cost left", num: true, get: d => usd(d.cost), raw: d => d.cost.toFixed(4) },
        { label: "Coverage now", num: true, get: d => pct(d.now / d.n), raw: d => (d.now / d.n).toFixed(2) }, { label: "Coverage with this plan", num: true, get: d => pct(d.then / d.n), raw: d => (d.then / d.n).toFixed(2) },
        { label: "Utilization", num: true, get: d => pct(d.use / d.n), raw: d => (d.use / d.n).toFixed(2) }], [...byDay.values()], { file: "purchase-analysis-by-day" })) : null];
  }
  function drawAnalysis() {
    const out = document.getElementById("cmAnalysis");
    if (!out) return;
    out.textContent = "";
    const a = st.an;
    if (a.error) out.appendChild(el("div", { class: "notice error", text: a.error }));
    else if (a.run && a.run.status === "PROCESSING") out.appendChild(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "AWS is analysing every hour of the look-back period. This takes about a minute…"));
    else if (a.run) [analysisResult(a.run)].flat().filter(Boolean).forEach(x => out.appendChild(x));
    else out.appendChild(empty("Choose a Savings Plan and run the analysis.", "You see what it would have saved, covered and used, hour by hour. Nothing is bought."));
  }
  async function runAnalysis() {
    const a = st.an, f = a.form, turn = (a.turn = (a.turn || 0) + 1);
    const body = { plan_type: f.plan_type, scope: f.scope, term: f.term, payment: f.payment, start: f.start, end: f.end, exclude: f.exclude, mode: f.mode };
    if (f.plan_type === "EC2_INSTANCE_SP") Object.assign(body, { region: f.region.trim(), instance_family: f.instance_family.trim() });
    if (f.scope === "LINKED") body.account_id = f.account_id.trim();
    if (f.mode === "coverage") body.target_coverage = Number(f.target_coverage);
    if (f.mode === "custom") body.hourly_commitment = f.hourly_commitment.trim();
    a.error = ""; a.run = { status: "PROCESSING" }; drawAnalysis();
    const pause = ms => new Promise(done => setTimeout(done, ms));
    try {
      const started = await U().api("/api/commitments/analysis", { method: "POST", body });
      const due = started.estimated_completion ? Date.parse(started.estimated_completion) - Date.now() : 0;
      await pause(Math.min(60000, Math.max(3000, due || 0)));  // each look costs a Cost Explorer request, so the first one waits for AWS's own estimate
      for (let look = 0; look < 30 && turn === a.turn; look += 1) {
        const found = await U().api("/api/commitments/analysis?id=" + encodeURIComponent(started.analysis_id));
        if (turn !== a.turn) return;
        if (found.status !== "PROCESSING") { a.run = found; drawAnalysis(); return; }
        await pause(6000);
      }
      if (turn === a.turn) { a.run = null; a.error = "AWS is still analysing. Run the analysis again in a minute: the same choices pick up the same analysis."; drawAnalysis(); }
    } catch (e) { if (turn === a.turn) { a.run = null; a.error = e.message; drawAnalysis(); } }
  }
  function analyzer(page, seq) {
    const a = st.an, f = a.form;
    const set = (k, v, redraw) => { f[k] = v; if (redraw) render(); };
    const pick = (name, k, list) => { const sel = el("select", { "aria-label": name }, (OPTIONS[list] || list).map(([v, t]) => el("option", { value: v, text: t }))); sel.value = f[k]; sel.addEventListener("change", () => set(k, sel.value, k === "plan_type" || k === "scope")); return el("label", { class: "ctl" }, name, sel); };
    const text = (name, k, more) => { const box = el("input", Object.assign({ type: "text", "aria-label": name, value: f[k] }, more || {})); box.addEventListener("input", () => set(k, box.value)); return el("label", { class: "ctl" }, name, box); };
    const first = addDays(today(), -60);
    const expiring = el("div", { class: "cm-expiring" }, el("span", { class: "muted", text: "Looking for Savings Plans that end soon…" }));
    const fillExpiring = plans => {
      expiring.textContent = "";
      if (!plans.length) { expiring.appendChild(el("span", { class: "muted", text: "No Savings Plan ends in the next 90 days." })); return; }
      plans.forEach(p => { const box = el("input", { type: "checkbox" }); box.checked = f.exclude.includes(p.id); box.addEventListener("change", () => { f.exclude = box.checked ? f.exclude.concat([p.id]) : f.exclude.filter(i => i !== p.id); });
        expiring.appendChild(el("label", { class: "cm-check" }, box, `${p.type}, ${hourly(p.hourly_commitment_usd)}, ends ${day(p.end)}`)); });
    };
    if (a.expiring) fillExpiring(a.expiring);
    else load("sp_inventory", { period: "30d" }).then(d => { a.expiring = (d.plans || []).filter(p => /^[0-9a-f-]{36}$/.test(p.id || "") && p.days_remaining !== null && p.days_remaining >= 0 && p.days_remaining <= 90); if (seq === st.seq) fillExpiring(a.expiring); })
      .catch(() => { if (seq === st.seq) { expiring.textContent = ""; expiring.appendChild(el("span", { class: "muted", text: "The Savings Plans that end soon could not be read, so none is left out." })); } });
    const modes = el("div", { class: "cm-modes", role: "radiogroup", "aria-label": "Commitment" }, MODES.map(([k, name, sub]) => { const radio = el("input", { type: "radio", name: "cmMode", value: k }); radio.checked = f.mode === k; radio.addEventListener("change", () => set("mode", k, true));
      return el("label", { class: "cm-mode" + (f.mode === k ? " on" : "") }, radio, el("span", {}, el("b", { text: name }), el("small", { text: sub }))); }));
    const run = el("button", { class: "btn primary", type: "button", text: "Run analysis", onclick: runAnalysis });
    page.appendChild(el("div", { class: "stack" },
      card("Purchase Analyzer", "See what a Savings Plan would have saved before anyone buys it",
        el("div", { class: "cm-form" }, pick("Savings Plans type", "plan_type", "plan_type"),
          f.plan_type === "EC2_INSTANCE_SP" ? [text("Region", "region", { placeholder: "us-east-1" }), text("Instance family", "instance_family", { placeholder: "m5" })] : null,
          pick("Analysis level", "scope", [["PAYER", "Payer (all accounts)"], ["LINKED", "Linked account"]]),
          f.scope === "LINKED" ? text("Linked account ID", "account_id", { placeholder: "12 digits", inputmode: "numeric", maxlength: "12" }) : null,
          pick("Term", "term", "term"), pick("Payment option", "payment", "payment"),
          text("Look-back period from", "start", { type: "date", min: first, max: today() }), text("to", "end", { type: "date", min: first, max: today() })),
        el("p", { class: "muted", text: "The look-back period lies within the last 60 days. Leave out days that will not repeat." }),
        el("h4", { text: "Leave out Savings Plans that end soon" }), expiring,
        el("h4", { text: "Commitment" }), modes,
        f.mode === "coverage" ? el("div", { class: "cm-form" }, text("Target coverage (%)", "target_coverage", { type: "number", min: "10", max: "100", step: "1" })) : null,
        f.mode === "custom" ? el("div", { class: "cm-form" }, text("Hourly commitment ($)", "hourly_commitment", { placeholder: "for example 1.250", inputmode: "decimal" })) : null,
        el("div", { class: "card-foot" }, run, el("span", { class: "muted", text: "AWS charges about one cent per request for an analysis. Nothing is bought." }))),
      el("div", { id: "cmAnalysis", class: "stack", "aria-live": "polite" })));
    drawAnalysis();
  }

  // ------------------------------------------------------------ Purchase Savings Plans: real money, so every step is explicit
  function blankOrder() { return { plan_type: "COMPUTE_SP", region: "", instance_family: "", term: "ONE_YEAR", payment: "NO_UPFRONT", hourly_commitment: "", when: "now", start: "" }; }
  st.buy = { form: blankOrder(), quote: null, done: null, error: "", info: null, token: "" };
  const money = text => usd(Number(text), 2);
  const STATUS = { bought: "Bought", queued: "Queued for its start date", refused: "Not bought: AWS refused", asked: "Sent, no answer recorded", unknown: "Not known: check Inventory" };
  function orderOf(f) {
    const order = { plan_type: f.plan_type, term: f.term, payment: f.payment, hourly_commitment: f.hourly_commitment.trim() };
    if (f.plan_type === "EC2_INSTANCE_SP") Object.assign(order, { region: f.region.trim(), instance_family: f.instance_family.trim() });
    if (f.when === "later") order.start = f.start;
    return order;
  }
  function orderLines(o, t) {
    return el("dl", { class: "cm-order" }, [["Savings Plan", label("plan_type", o.plan_type) + (o.region ? `, ${o.instance_family} in ${o.region}` : "")], ["Term", label("term", o.term)], ["Payment option", label("payment", o.payment)],
      ["Hourly commitment", `$${o.hourly_commitment} an hour`], ["Commitment over the whole term", `${money(t.total_usd)} for ${num(t.hours, 0)} hours`], ["Due at the start", money(t.upfront_usd)],
      ["After that", Number(t.hourly_after_usd) ? `$${t.hourly_after_usd} an hour, about ${money(t.monthly_after_usd)} a month` : "nothing more: it is paid in full at the start"],
      ["Starts", o.start ? `on ${day(o.start)} (queued until then)` : "as soon as AWS accepts it"]].map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]));
  }
  async function buyPage(page, seq) {
    const b = st.buy, f = b.form, body = el("div", { class: "stack" }, el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Loading…"));
    page.appendChild(body);
    try { b.info = await U().api("/api/commitments/purchases"); } catch (e) { if (seq === st.seq) { body.textContent = ""; body.appendChild(el("div", { class: "notice error", text: e.message })); } return; }
    if (seq !== st.seq) return;
    body.textContent = "";
    const info = b.info, set = (k, v, redraw) => { f[k] = v; b.quote = null; b.error = ""; if (redraw) render(); };
    // Fix the waste first, then commit: what Optimize has open, before anything is bought.
    const toOptimize = () => el("button", { class: "btn", type: "button", text: "Open Optimize", onclick: () => U().showView("optimize") });
    const fixFirst = w => {
      if (!w) return null;
      if (w.unavailable) return el("div", { class: "notice neutral", text: "CostLens could not read the Optimize recommendations just now, so it cannot say what is still open. Look at Optimize before you commit." });
      const open = w.open || { count: 0 }, idle = w.idle || { count: 0 }, c = w.covered;
      if (!open.count) return el("div", { class: "notice neutral", text: "Optimize has no open recommendation with a saving, so nothing needs fixing before you commit." });
      const recs = n => `${num(n, 0)} recommendation${n === 1 ? "" : "s"}`;
      const lines = [`Optimize has ${recs(open.count)} open, worth ${money(open.monthly_usd)} a month${idle.count ? `. ${num(idle.count, 0)} of them ${idle.count === 1 ? "is an idle resource" : "are idle resources"}, costing ${money(idle.monthly_usd)} a month` : ""}.`];
      if (c && c.count) {
        lines.push(`${recs(c.count)} would remove use that this Savings Plan pays for: up to $${c.hourly_usd} an hour.`);
        if (c.could_be_unused_hourly_usd) lines.push(Number(c.left_hourly_usd)
          ? `If you buy now and fix them later, up to $${c.could_be_unused_hourly_usd} of the $${b.quote.order.hourly_commitment} an hour (${c.share_pct}%) could go unused for the whole term. After the fixes, $${c.left_hourly_usd} an hour is the amount still backed by use.`
          : `If you buy now and fix them later, this whole commitment could go unused for the whole term.`);
      } else if (c) lines.push("None of them removes use that this Savings Plan pays for, so they do not change this order.");
      return el("div", { class: "notice cm-warn", role: "note", "aria-label": "Fix the waste first" }, el("strong", { text: "Fix the waste first, then commit. " }), lines.join(" "),
        el("div", { class: "card-foot" }, toOptimize()));
    };
    const pick = (name, k, list) => { const sel = el("select", { "aria-label": name }, OPTIONS[list].map(([v, t]) => el("option", { value: v, text: t }))); sel.value = f[k]; sel.addEventListener("change", () => set(k, sel.value, true)); return el("label", { class: "ctl" }, name, sel); };
    const text = (name, k, more) => { const box = el("input", Object.assign({ type: "text", "aria-label": name, value: f[k] }, more || {})); box.addEventListener("input", () => { f[k] = box.value; }); box.addEventListener("change", () => set(k, box.value, Boolean(b.quote))); return el("label", { class: "ctl" }, name, box); };
    if (!info.enabled) body.appendChild(el("div", { class: "notice neutral", text: "Buying is switched off in CostLens. You can still see what was ordered here." }));
    else if (!info.can_buy) body.appendChild(el("div", { class: "notice neutral", text: "Only an administrator can buy a Savings Plan. You can see what was ordered here." }));
    else if (b.done) {
      body.appendChild(card(b.done.queued ? "The Savings Plan is queued" : "The Savings Plan is bought", `Savings Plan ID ${b.done.savings_plan_id || "not returned by AWS"}`, orderLines(b.done.order, b.done.totals),
        el("div", { class: "notice neutral", text: "AWS shows a new Savings Plan in Inventory and in the utilization report within one to two days." }),
        el("div", { class: "card-foot" }, el("button", { class: "btn", type: "button", text: "Order another", onclick: () => { b.done = null; b.form = blankOrder(); render(); } }))));
    } else {
      const review = el("button", { class: "btn primary", type: "button", text: "Review the order" });
      review.addEventListener("click", async () => {
        review.disabled = true; b.error = "";
        try { b.quote = await U().api("/api/commitments/quote", { method: "POST", body: { order: orderOf(f) } }); b.token = crypto.randomUUID(); } catch (e) { b.quote = null; b.error = e.message; }
        render();
      });
      const later = f.when === "later";
      body.appendChild(card("Purchase Savings Plans", `Bought in the payer account, so it applies across the organisation. Largest purchase here: $${info.limit_usd} an hour.`,
        el("div", { class: "cm-form" }, pick("Savings Plans type", "plan_type", "plan_type"),
          f.plan_type === "EC2_INSTANCE_SP" ? [text("Region", "region", { placeholder: "us-east-1" }), text("Instance family", "instance_family", { placeholder: "m5" })] : null,
          pick("Term", "term", "term"), pick("Payment option", "payment", "payment"), text("Hourly commitment ($)", "hourly_commitment", { placeholder: "for example 0.250", inputmode: "decimal" }),
          (() => { const sel = el("select", { "aria-label": "Start" }, el("option", { value: "now", text: "Now" }), el("option", { value: "later", text: "On a later date (queued)" })); sel.value = f.when; sel.addEventListener("change", () => set("when", sel.value, true)); return el("label", { class: "ctl" }, "Start", sel); })(),
          later ? text("Start date", "start", { type: "date", min: addDays(today(), 1) }) : null),
        b.error ? el("div", { class: "notice error", text: b.error }) : null,
        b.quote ? null : fixFirst(info.fix_first),
        b.quote ? null : el("div", { class: "card-foot" }, review, el("span", { class: "muted", text: "Nothing is bought yet. The next step shows the whole cost." }))));
      if (b.quote) {
        const q = b.quote, typed = el("input", { type: "text", "aria-label": "Type the hourly commitment to confirm", placeholder: q.order.hourly_commitment, inputmode: "decimal", autocomplete: "off" });
        const buy = el("button", { class: "btn primary", type: "button", text: "Buy Savings Plan", disabled: true });
        typed.addEventListener("input", () => { buy.disabled = typed.value.trim() !== q.order.hourly_commitment; });
        buy.addEventListener("click", async () => {
          buy.disabled = true; typed.disabled = true;
          try { b.done = await U().api("/api/commitments/buy", { method: "POST", body: { order: q.order, token: b.token, confirm: typed.value.trim() } }); b.quote = null; b.error = ""; }
          catch (e) { b.quote = null; b.error = e.message; }
          render();
        });
        body.appendChild(card("Review the order", "This is what you commit to", orderLines(q.order, q.totals),
          fixFirst(q.fix_first),
          el("div", { class: "notice cm-warn", text: "A Savings Plan cannot be cancelled. You pay this commitment for the whole term, also in hours when you use less." }),
          el("div", { class: "cm-form" }, el("label", { class: "ctl" }, `Type the hourly commitment (${q.order.hourly_commitment}) to confirm`, typed)),
          el("div", { class: "card-foot" }, buy, el("button", { class: "btn", type: "button", text: "Change the order", onclick: () => { b.quote = null; render(); } }))));
      }
    }
    const rows = info.purchases || [];
    body.appendChild(card("Ordered through CostLens", rows.length ? `${rows.length} order${rows.length === 1 ? "" : "s"}` : "", rows.length ? table([
      { label: "When", get: r => U().fmtTs(r.created_at), raw: r => r.created_at }, { label: "By", get: r => r.user }, { label: "Savings Plan", get: r => label("plan_type", r.order.plan_type) },
      { label: "Term", get: r => label("term", r.order.term) }, { label: "Payment", get: r => label("payment", r.order.payment) },
      { label: "Hourly commitment", num: true, get: r => "$" + r.order.hourly_commitment, raw: r => r.order.hourly_commitment }, { label: "Whole term", num: true, get: r => money(r.totals.total_usd), raw: r => r.totals.total_usd },
      { label: "Result", get: r => STATUS[r.status] || r.status }, { label: "Savings Plan ID", get: r => r.savings_plan_id || (r.error ? r.error : "—") }], rows, { file: "savings-plans-ordered" })
      : empty("Nothing was ordered through CostLens yet.")));
  }

  // ------------------------------------------------------------ coverage policy: CostLens keeps coverage at a target
  const POLICY_MODES = [["off", "Off"], ["watch", "Watch only: say what it would buy"], ["buy", "Buy by itself"]];
  const POLICY_RESULT = { met: "Target met", waiting: "Waiting", capped: "Monthly cap reached", floor: "Estimated utilization too low", nothing: "No usage to cover", would_buy: "Would buy", fix_first: "Fix the waste first",
                          bought: "Bought", refused: "Not bought: AWS refused", unknown: "Not known: check Inventory", failed: "Check failed", stopped: "Stopped" };
  const policyState = { forms: {}, error: {}, saved: {} };
  function policyCard(info, p, last, seq) {
    const plan = p.plan_type, f = policyState.forms[plan] || (policyState.forms[plan] = Object.assign({ mode: p.mode, confirm: "" }, p.settings));
    const locked = !info.can_buy, compute = plan === "COMPUTE_SP", d = last ? last.detail : {};
    const field = (name, k, more) => { const box = el("input", Object.assign({ type: "text", "aria-label": name, value: String(f[k]), disabled: locked || null }, more || {})); box.addEventListener("input", () => { f[k] = box.value; }); return el("label", { class: "ctl" }, name, box); };
    const pick = (name, k, list) => { const sel = el("select", { "aria-label": name, disabled: locked || null }, list.map(([v, t]) => el("option", { value: v, text: t }))); sel.value = f[k]; sel.addEventListener("change", () => { f[k] = sel.value; render(); }); return el("label", { class: "ctl" }, name, sel); };
    const save = el("button", { class: "btn primary", type: "button", text: f.mode === "buy" ? "Save and let CostLens buy" : "Save", disabled: locked || null });
    save.addEventListener("click", async () => {
      save.disabled = true; policyState.error[plan] = ""; policyState.saved[plan] = "";
      const whole = v => (/^\d+$/.test(String(v).trim()) ? Number(v) : String(v));
      const policy = { plan_type: plan, mode: f.mode, target_coverage: whole(f.target_coverage), min_utilization: whole(f.min_utilization), term: f.term, payment: f.payment,
                       max_purchase: String(f.max_purchase).trim(), max_month: String(f.max_month).trim(), wait_days: whole(f.wait_days) };
      try { st.policyInfo = await U().api("/api/commitments/policy", { method: "POST", body: { policy, confirm: String(f.confirm || "").trim() } }); delete policyState.forms[plan]; policyState.saved[plan] = "Saved. The next hourly run starts a check with these settings."; }
      catch (e) { policyState.error[plan] = e.message; }
      if (seq === st.seq) render();
    });
    const state = p.mode === "off" ? "Off" : p.mode === "buy" ? `Buys by itself, switched on by ${p.updated_by}` : "Watches only";
    const perMonth = Number(f.max_month) * (f.term === "THREE_YEARS" ? 26280 : 8760);
    return card(label("plan_type", plan), state,
      last ? kpis([["Coverage now", pct(d.coverage_now), `target ${d.target}%`], ["Last check", POLICY_RESULT[last.result] || last.result, day(last.day)],
                   d.amount ? [last.result === "bought" ? "Bought" : "Amount", `$${d.amount} an hour`, d.totals ? `${money(d.totals.total_usd)} over the term` : ""] : null,
                   d.utilization_with !== null && d.utilization_with !== undefined ? ["Estimated utilization", pct(d.utilization_with), `minimum ${d.floor}%`] : null])
           : el("div", { class: "notice neutral", text: p.mode === "off" ? "No check has run. Choose Watch only to see what the policy would buy, without buying anything." : (p.analysis_running ? "AWS is running today's analysis. The result is here after the next hourly run." : "The first check starts with the next hourly run.") }),
      last && d.message ? el("div", { class: "notice neutral", text: d.message }) : null,
      d.ending ? el("div", { class: "notice neutral", text: `${d.ending.plans} plan${d.ending.plans === 1 ? "" : "s"} of $${d.ending.hourly} an hour end${d.ending.plans === 1 ? "s" : ""} within 30 days, first on ${day(d.ending.first)}. Coverage drops then, and the policy measures again a week later.` }) : null,
      el("div", { class: "cm-form" }, pick("Mode", "mode", POLICY_MODES), field("Target coverage (%)", "target_coverage", { inputmode: "numeric" }), field("Minimum estimated utilization (%)", "min_utilization", { inputmode: "numeric" }),
        compute ? pick("Term", "term", OPTIONS.term) : null, compute ? pick("Payment option", "payment", OPTIONS.payment) : null,
        field("Largest purchase ($ an hour)", "max_purchase", { inputmode: "decimal" }), field("Most added in a month ($ an hour)", "max_month", { inputmode: "decimal" }), field("Days to wait after plans change", "wait_days", { inputmode: "numeric" }),
        f.mode === "buy" ? field(`Type the most added in a month (${String(f.max_month).trim()}) to confirm`, "confirm", { inputmode: "decimal", autocomplete: "off", placeholder: String(f.max_month).trim() }) : null),
      f.mode === "buy" ? el("div", { class: "notice cm-warn", text: `A Savings Plan cannot be cancelled. In this mode CostLens buys without asking again: up to $${String(f.max_month).trim()} an hour in a month${Number.isFinite(perMonth) ? `, which is ${money(perMonth)} over the term` : ""}, and the same again each following month while coverage is below the target.` }) : null,
      policyState.error[plan] ? el("div", { class: "notice error", text: policyState.error[plan] }) : null,
      policyState.saved[plan] ? el("div", { class: "notice neutral", text: policyState.saved[plan] }) : null,
      el("div", { class: "card-foot" }, save, locked ? el("span", { class: "muted", text: "Only an administrator can set the policy." }) : null));
  }
  async function policyPage(page, seq) {
    const body = el("div", { class: "stack" }, el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Loading…"));
    page.appendChild(body);
    try { st.policyInfo = st.policyInfo || await U().api("/api/commitments/policy"); } catch (e) { if (seq === st.seq) { body.textContent = ""; body.appendChild(el("div", { class: "notice error", text: e.message })); } return; }
    if (seq !== st.seq) return;
    const info = st.policyInfo; st.policyInfo = null;  // read again on the next visit
    body.textContent = "";
    if (!info.enabled) body.appendChild(el("div", { class: "notice neutral", text: "Buying is switched off in CostLens, so a policy can only watch." }));
    const lastOf = plan => (info.checks || []).find(c => c.plan_type === plan);
    (info.policies || []).forEach(p => body.appendChild(policyCard(info, p, lastOf(p.plan_type), seq)));
    body.appendChild(U().how("How the policy works", `Once a day CostLens asks AWS's Purchase Analyzer what hourly commitment reaches the target coverage. It buys only Compute and Database Savings Plans, only when AWS's analysis gives the new plan an estimated utilization at or above your minimum, and never more than the caps here or the limit of $${info.limit_usd} an hour for any purchase in CostLens. After plans start or end it waits until a week of use with the new set of plans exists, so the same gap is never bought twice. A purchase is made at most once a day for each kind of plan. Waste comes first: what the open Optimize recommendations would remove of the use a plan pays for is held back from the amount, and nothing is bought while that is as large as the amount itself.`));
    const rows = info.checks || [];
    body.appendChild(card("What the checks found", rows.length ? `${rows.length} check${rows.length === 1 ? "" : "s"}, newest first` : "", rows.length ? table([
      { label: "Day", get: r => day(r.day), raw: r => r.day }, { label: "Savings Plan", get: r => label("plan_type", r.plan_type) }, { label: "Result", get: r => POLICY_RESULT[r.result] || r.result },
      { label: "Coverage now", num: true, get: r => pct(r.detail.coverage_now), raw: r => r.detail.coverage_now }, { label: "With the purchase", num: true, get: r => pct(r.detail.coverage_with), raw: r => r.detail.coverage_with },
      { label: "Estimated utilization", num: true, get: r => pct(r.detail.utilization_with), raw: r => r.detail.utilization_with },
      { label: "Amount", num: true, get: r => (r.detail.amount ? "$" + r.detail.amount + " an hour" : "—"), raw: r => r.detail.amount || "" }, { label: "What happened", get: r => r.detail.message || "" }], rows, { file: "coverage-policy-checks" })
      : empty("No check has run yet.", "A policy that watches or buys is checked once a day.")));
  }

  function noReservations(t) { return !t || !t.purchased_hours; }
  function riOverview(body, d) {
    const t = d.total || {}, mtd = d.month_to_date || {};
    const lbl = r => periodLabel(r, "MONTHLY");
    body.appendChild(card("Reservations overview", `${rangeText(d.period)} · all reservation services`, kpis([
      ["Utilization", noReservations(t) ? "—" : pct(t.utilization_pct), noReservations(t) ? "no reserved hours purchased" : `${num(t.unused_hours)} unused hours`],
      ["Coverage (month to date)", pct(mtd.coverage_pct), `${num(mtd.on_demand_hours)} on-demand hours`],
      ["Net RI savings", usd(t.net_savings_usd), "", "down"], ["Realized savings", usd(t.realized_savings_usd)],
      ["Unrealized savings", usd(t.unrealized_savings_usd), "unused reservation value"], ["On-demand cost (not covered)", usd(t.on_demand_cost_usd), "last 6 months"]]),
      noReservations(t) ? el("div", { class: "notice neutral", text: "No reservations were active in this period. Coverage shows how much eligible usage ran on-demand; see Recommendations for purchase options." }) : null,
      el("div", { class: "card-foot" }, el("button", { type: "button", class: "btn primary", text: "View recommendations", onclick: () => go("ri", "recs") }))));
    body.appendChild(card("Coverage by month", "Reserved vs on-demand running hours", bars(d.trend || [], [{ key: "reserved_hours", label: "Reserved hours", color: 1 },
      { key: "on_demand_hours", label: "On-demand hours", color: 3 }], { labelOf: lbl, fmt: "hours" })));
    body.appendChild(card("Monthly summary", rangeText(d.period), table([
      { label: "Month", get: lbl }, { label: "Utilization", num: true, get: r => pct(r.utilization_pct), raw: r => r.utilization_pct },
      { label: "Purchased hours", num: true, get: r => num(r.purchased_hours), raw: r => r.purchased_hours },
      { label: "Unused hours", num: true, get: r => num(r.unused_hours), raw: r => r.unused_hours },
      { label: "Net RI savings", num: true, get: r => usd(r.net_savings_usd), raw: r => r.net_savings_usd },
      { label: "Coverage", num: true, get: r => pct(r.coverage_pct), raw: r => r.coverage_pct },
      { label: "Reserved hours", num: true, get: r => num(r.reserved_hours), raw: r => r.reserved_hours },
      { label: "On-demand hours", num: true, get: r => num(r.on_demand_hours), raw: r => r.on_demand_hours },
      { label: "On-demand cost", num: true, get: r => usd(r.on_demand_cost_usd), raw: r => r.on_demand_cost_usd }], (d.trend || []).slice().reverse(), { file: "reservations-monthly" })));
  }

  const RI_COLS = [
    { label: "Reservation ID", get: r => r.lease_id || r.subscription_id }, { label: "Account", get: r => r.account_name ? `${r.account_name} (${r.account_id})` : r.account_id },
    { label: "Instance type", get: r => r.instance_type }, { label: "Region", get: r => r.region }, { label: "Platform", get: r => r.platform },
    { label: "Offering", get: r => r.offering_type }, { label: "Count", num: true, get: r => num(r.count, 0), raw: r => r.count },
    { label: "Start", get: r => day(r.start), raw: r => r.start }, { label: "End", get: r => day(r.end), raw: r => r.end },
    { label: "Days left", num: true, get: r => r.days_remaining }, { label: "Status", get: r => statusPill(r.status), raw: r => r.status },
    { label: "Utilization", num: true, get: r => pct(r.utilization_pct), raw: r => r.utilization_pct },
    { label: "Unused hours", num: true, get: r => num(r.unused_hours), raw: r => r.unused_hours },
    { label: "Net savings", num: true, get: r => usd(r.net_savings_usd), raw: r => r.net_savings_usd }];

  function riInventory(body, d) {
    const t = d.totals || {};
    body.appendChild(card("Reservations inventory", `Reservations with usage in ${rangeText(d.period)}`, kpis([
      ["Reservations", String(t.reservations || 0), `${t.active || 0} active`], ["Reserved instances", num(t.instances, 0)]]),
      table(RI_COLS, d.reservations, { file: "reservations-inventory", truncated: d.truncated, empty: "No reservations in this period.",
        emptySub: "Reserved Instances for EC2, RDS, ElastiCache, OpenSearch, Redshift and MemoryDB appear here once purchased." })));
  }

  function riUtil(body, d) {
    const t = d.total || {};
    const lbl = r => periodLabel(r, d.params.granularity);
    body.appendChild(card(`Reservation utilization · ${label("ri_service_all", d.params.service)}`, rangeText(d.period), kpis([
      ["Utilization", noReservations(t) ? "—" : pct(t.utilization_pct)], ["Purchased hours", num(t.purchased_hours)], ["Unused hours", num(t.unused_hours)],
      ["Net RI savings", usd(t.net_savings_usd), "", "down"], ["Unused hours cost", usd(t.unused_hours_cost_usd)]]),
      noReservations(t) ? el("div", { class: "notice neutral", text: "No reserved hours were purchased for this service in this period." }) :
        bars(d.series, [{ key: "used_hours", label: "Used hours", color: 1 }, { key: "unused_hours", label: "Unused hours", color: 7 }], { labelOf: lbl, fmt: "hours" })));
    body.appendChild(card("Utilization by reservation", rangeText(d.period), table(RI_COLS, d.reservations, { file: "reservations-utilization", empty: "No reservations in this period." })));
  }

  function riCov(body, d) {
    const t = d.total || {};
    const lbl = r => periodLabel(r, d.params.granularity);
    body.appendChild(card(`Reservation coverage · ${label("ri_service", d.params.service)}`, rangeText(d.period), kpis([
      ["Coverage (hours)", pct(t.coverage_pct), "running hours covered by reservations"], ["Reserved hours", num(t.reserved_hours)],
      ["On-demand hours", num(t.on_demand_hours), "", t.on_demand_hours > 0 ? "up" : ""], ["On-demand cost", usd(t.on_demand_cost_usd), "not covered"]]),
      bars(d.series, [{ key: "reserved_hours", label: "Reserved hours", color: 1 }, { key: "on_demand_hours", label: "On-demand hours", color: 3 }], { labelOf: lbl, fmt: "hours" })));
    body.appendChild(card(`Coverage by ${label("ri_group_by", d.params.group_by).toLowerCase()}`, rangeText(d.period), table([
      { label: label("ri_group_by", d.params.group_by), get: r => r.group }, { label: "Coverage", num: true, get: r => pct(r.coverage_pct), raw: r => r.coverage_pct },
      { label: "Reserved hours", num: true, get: r => num(r.reserved_hours), raw: r => r.reserved_hours },
      { label: "On-demand hours", num: true, get: r => num(r.on_demand_hours), raw: r => r.on_demand_hours },
      { label: "Total running hours", num: true, get: r => num(r.total_running_hours), raw: r => r.total_running_hours },
      { label: "On-demand cost", num: true, get: r => usd(r.on_demand_cost_usd), raw: r => r.on_demand_cost_usd }],
      d.groups, { file: "reservations-coverage", truncated: d.truncated })));
  }

  function riRecs(body, d) {
    const s = d.summary;
    const p = d.params;
    if (!s || !s.recommendation_count) {
      body.appendChild(card(`Reservation recommendations · ${label("ri_service", p.service)}`, "", empty("AWS has no reservation recommendation for this selection.", "Try another service, term or look-back period.")));
      return;
    }
    body.appendChild(card(`Reservation recommendations · ${label("ri_service", p.service)}`,
      `${label("term", p.term)} · ${label("payment", p.payment)} · based on the past ${label("lookback", p.lookback)} · ${label("scope", p.scope)}` +
      (p.service === "ec2" ? ` · ${label("offering_class", p.offering_class)}` : "") + ` · generated ${U().fmtTs(d.generated)}`,
      kpis([
        ["Estimated monthly savings", usd(s.estimated_monthly_savings_usd), `${pct(s.estimated_savings_pct)} vs on-demand`, "down"],
        ["Recommendations", String(s.recommendation_count)], ["Upfront cost", usd(s.upfront_cost_usd)],
        ["Recurring monthly cost", usd(s.recurring_monthly_cost_usd)]]),
      el("div", { class: "notice neutral", text: "AWS recommendation from Cost Explorer; CostLens does not recompute it. Reservations and Savings Plans can cover the same usage: do not add their savings. Purchase in the AWS console." })));
    body.appendChild(card("Recommendation details", "", table([
      { label: "Account", get: r => r.account_id }, { label: "Instance type", get: r => r.instance_type }, { label: "Region", get: r => r.region },
      { label: "Platform / engine", get: r => r.platform }, { label: "Deployment / tenancy", get: r => r.deployment },
      { label: "Quantity", num: true, get: r => num(r.quantity, 0), raw: r => r.quantity },
      { label: "Avg instances/hr", num: true, get: r => num(r.average_instances_per_hour, 2), raw: r => r.average_instances_per_hour },
      { label: "Avg utilization", num: true, get: r => pct(r.average_utilization_pct), raw: r => r.average_utilization_pct },
      { label: "Upfront", num: true, get: r => usd(r.upfront_cost_usd), raw: r => r.upfront_cost_usd },
      { label: "Recurring / month", num: true, get: r => usd(r.recurring_monthly_cost_usd), raw: r => r.recurring_monthly_cost_usd },
      { label: "On-demand / month", num: true, get: r => usd(r.estimated_monthly_on_demand_cost_usd), raw: r => r.estimated_monthly_on_demand_cost_usd },
      { label: "Est. monthly savings", num: true, get: r => usd(r.estimated_monthly_savings_usd), raw: r => r.estimated_monthly_savings_usd },
      { label: "Est. savings %", num: true, get: r => pct(r.estimated_savings_pct), raw: r => r.estimated_savings_pct },
      { label: "Break-even (months)", num: true, get: r => num(r.break_even_months), raw: r => r.break_even_months }],
      d.recommendations, { file: `reservation-recommendations-${p.service}`, truncated: d.truncated })));
  }

  // the Azure Commitments screen (azure-commitments.js) draws with the same parts
  window.CostLensCommitments = { render: () => (window.CostLensCloud && window.CostLensCloud.get() === "azure" && window.CostLensAzureCommitments ? window.CostLensAzureCommitments.render()
    : window.CostLensCloud && window.CostLensCloud.get() === "gcp" && window.CostLensGcpCommitments ? window.CostLensGcpCommitments.render() : render()),
    kit: { table, bars, card, kpis, empty, statusPill, pct, num, day } };
})();
