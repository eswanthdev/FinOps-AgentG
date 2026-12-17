/* CostLens: Commitments module (Savings Plans and Reservations), modelled on the AWS Billing and Cost Management console.
   Read-only: data comes from Cost Explorer through /api/commitments. All values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const SVG = "http://www.w3.org/2000/svg";
  const CACHE_MS = 5 * 60 * 1000;
  const st = { tab: "sp", page: { sp: "overview", ri: "overview" }, params: {}, cache: new Map(), seq: 0 };

  const PAGES = {
    sp: [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["util", "Utilization report"], ["cov", "Coverage report"]],
    ri: [["overview", "Overview"], ["inventory", "Inventory"], ["recs", "Recommendations"], ["util", "Utilization report"], ["cov", "Coverage report"]],
  };
  const PERIOD = [["7d", "Last 7 days"], ["30d", "Last 30 days"], ["90d", "Last 90 days"], ["mtd", "Month to date"], ["last_month", "Last month"],
                  ["6m", "Last 6 months"], ["12m", "Last 12 months"]];
  const RI_SERVICES = [["ec2", "Amazon EC2"], ["rds", "Amazon RDS"], ["elasticache", "Amazon ElastiCache"], ["opensearch", "Amazon OpenSearch Service"],
                       ["redshift", "Amazon Redshift"], ["memorydb", "Amazon MemoryDB"]];
  const OPTIONS = {
    period: PERIOD,
    granularity: [["DAILY", "Daily"], ["MONTHLY", "Monthly"]],
    plan_type: [["COMPUTE_SP", "Compute Savings Plans"], ["EC2_INSTANCE_SP", "EC2 Instance Savings Plans"], ["SAGEMAKER_SP", "SageMaker Savings Plans"]],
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
      t.textContent = o.fmt === "pct" ? `${Math.round(v)}%` : usdShort(v, o.fmt);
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
          tip.textContent = `${o.labelOf(p)} · ${s.label}: ${o.fmt === "pct" ? pct(v) : o.fmt === "hours" ? num(v) + " h" : usd(v)}`;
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
      el("p", { class: "muted", text: "Savings Plans and Reservations as in the AWS Billing and Cost Management console, from the same Cost Explorer APIs at payer level. Read-only: purchases are made in the AWS console." })));
    const planning = window.CostLensWorkflow && window.CostLensWorkflow.planning();
    if (planning) page.appendChild(planning);
    page.appendChild(el("div", { class: "summary-row" },
      el("div", { class: "tabs", role: "tablist", "aria-label": "Commitment type" }, [["sp", "Savings Plans"], ["ri", "Reservations"]].map(([k, l]) =>
        el("button", { type: "button", role: "tab", class: st.tab === k ? "on" : "", "aria-selected": String(st.tab === k), text: l, onclick: () => go(k) })))));
    page.appendChild(el("nav", { class: "cm-subnav", "aria-label": st.tab === "sp" ? "Savings Plans pages" : "Reservations pages" }, PAGES[st.tab].map(([k, l]) =>
      el("button", { type: "button", class: "cm-subnav-item" + (st.page[st.tab] === k ? " on" : ""), "aria-current": st.page[st.tab] === k ? "page" : null,
                     text: l, onclick: () => go(st.tab, k) }))));
    const k = key();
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
      const sel = el("select", { id, "data-param": name, onchange: e => setParam(name, e.target.value) },
        OPTIONS[opt || name].map(([v, t]) => el("option", { value: v, text: t })));
      if (p[name]) sel.value = p[name];
      return el("div", { class: "ctl" }, el("label", { for: id, text }), sel);
    })));
  }
  function syncSelectors(controls, params) {
    controls.querySelectorAll("select[data-param]").forEach(s => { if (params[s.dataset.param]) s.value = params[s.dataset.param]; });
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
      el("div", { class: "notice neutral", text: "AWS recommendation from Cost Explorer; CostLens does not recompute it. Recommendations of different types overlap: choose one plan per workload. To buy, add it to the cart in the AWS console." })));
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

  window.CostLensCommitments = { render };
})();
