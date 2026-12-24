/* Cost explorer: the first screen of Ask. Pick the dates, daily or monthly, what to group by and filters, and see the
   chart and the table, like AWS Cost Explorer. Every figure comes from one validated billing query (/api/query).
   The Azure workspace has the same screen over the Azure cost export, with the Azure words (Subscription, Location,
   Resource group, Meter) and actual cost only: the export has no amortized cost and no credit lines.
   All billing values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const C = () => window.CostCharts;
  const el = (...a) => U().h(...a);
  const cloud = () => U().state.cloud || "aws";
  const azure = () => cloud() === "azure";
  const KEY = () => ({ azure: "costlens-explorer-azure", gcp: "costlens-explorer-gcp" })[cloud()] || "costlens-explorer";  // each cloud keeps its own choices
  const RANGES = [["mtd", "Month to date"], ["last7", "Last 7 days"], ["last30", "Last 30 days"], ["3m", "Last 3 months"], ["6m", "Last 6 months"], ["12m", "Last 12 months"], ["custom", "Custom dates"]];
  const AWS = {
    groups: [["service", "Service"], ["account", "Account"], ["region", "Region"], ["usage_type", "Usage type"], ["line_item_type", "Charge type"], ["", "No grouping"]],
    filters: [["service", "Service"], ["account", "Account"], ["region", "Region"], ["usage_type", "Usage type"], ["line_item_type", "Charge type"]],
    costs: [["unblended", "Unblended cost"], ["amortized", "Amortized cost"], ["before", "Before credits"]],
    next: { service: "usage_type", account: "service", region: "service", usage_type: "region", line_item_type: "service" },  // where a click on a row leads
    unset: "(not set: tax, credits or fees)",
  };
  const AZURE = {
    groups: [["service", "Service"], ["account", "Subscription"], ["region", "Location"], ["resource_group", "Resource group"], ["usage_type", "Meter"], ["line_item_type", "Charge type"], ["", "No grouping"]],
    filters: [["service", "Service"], ["account", "Subscription"], ["region", "Location"], ["resource_group", "Resource group"], ["usage_type", "Meter"], ["line_item_type", "Charge type"]],
    costs: [["unblended", "Actual cost"]],
    next: { service: "usage_type", account: "service", region: "service", resource_group: "service", usage_type: "resource_group", line_item_type: "service" },
    unset: "(not set)",
  };
  // Google Cloud: credits sit on each line, so cost after credits is the default; no amortized view.
  const GCP = {
    groups: [["service", "Service"], ["account", "Project"], ["region", "Location"], ["usage_type", "SKU"], ["line_item_type", "Cost type"], ["operation", "Pricing model"], ["", "No grouping"]],
    filters: [["service", "Service"], ["account", "Project"], ["region", "Location"], ["usage_type", "SKU"], ["line_item_type", "Cost type"], ["operation", "Pricing model"]],
    costs: [["unblended", "After credits"], ["before", "Before credits"]],
    next: { service: "usage_type", account: "service", region: "service", usage_type: "account", line_item_type: "service", operation: "service" },
    unset: "(not set)",
  };
  const W = () => ({ azure: AZURE, gcp: GCP })[cloud()] || AWS;
  const ROWS = 5;
  const DEFAULTS = { range: "6m", granularity: "monthly", group: "service", cost: "unblended", filters: {} };

  function read() {
    let v;
    try { v = Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem(KEY()) || "{}")); } catch (e) { v = Object.assign({}, DEFAULTS); }
    // Only choices this cloud has: a saved cost or split from elsewhere falls back to the default.
    if (!W().costs.some(([k]) => k === v.cost)) v.cost = DEFAULTS.cost;
    if (v.group && !v.group.startsWith("tag:") && !W().groups.some(([k]) => k === v.group)) v.group = DEFAULTS.group;
    if (!v.filters || typeof v.filters !== "object") v.filters = {};
    return v;
  }
  function save(v) { try { localStorage.setItem(KEY(), JSON.stringify(v)); } catch (e) { /* remembered only when the browser allows it */ } }
  // replaceChildren would write an empty part as the word "null": leave those out.
  function fill(node, ...kids) { node.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false)); }

  function months(iso, n) { const d = new Date(iso.slice(0, 8) + "01T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() + n); return d.toISOString().slice(0, 10); }
  function dates(range, today, v) {
    if (range === "custom" && v && v.start && v.end && v.start <= v.end && v.end <= today) return [v.start, U().addDays(v.end, 1)];
    const end = U().addDays(today, 1);
    if (range === "mtd") return [months(today, 0), end];
    if (range === "last7") return [U().addDays(today, -6), end];
    if (range === "last30") return [U().addDays(today, -29), end];
    const n = { "3m": 3, "6m": 6, "12m": 12 }[range] || 6;
    return [months(today, 1 - n), end];
  }
  function short(dim, key, name) {
    if (dim === "service") return (name || key).replace(/^(Amazon|AWS)\s?(?=[A-Z])/, "");
    if (dim === "account") return (name || key).replace(/ \(\d{12}\)$/, "");
    return name || key || W().unset;
  }
  function label(dim) {
    if (dim && dim.startsWith("tag:")) return "Tag " + dim.slice(4);
    return (W().groups.concat(W().filters).find(([k]) => k === dim) || [dim, dim])[1];
  }
  function valueName(dim, value) {
    const dims = U().state.dims || {};
    if (dim.startsWith("tag:")) return value;
    const hit = (dims[dim] || []).find(x => (x.value || x) === value);
    return short(dim, value, hit && hit.label);
  }
  function choose(text, value, list, on) {
    const id = "x" + Math.random().toString(36).slice(2, 8);
    const select = el("select", { id, onchange: e => on(e.target.value) }, list.map(([v, t]) => el("option", { value: v, text: t, selected: v === value })));
    return el("div", { class: "explorer-field" }, el("label", { for: id, text: text }), select);
  }

  function render(holder, ask) {
    const today = U().state.status && U().state.status.reference_date;
    if (!today || !U().state.status.data_through) { holder.hidden = true; return; }
    let v = read(), token = 0, last = null;
    const controls = el("div", { class: "explorer-controls" });
    const chips = el("div", { class: "explorer-chips" });
    const sums = el("div", { class: "explorer-sums" });
    const chart = el("div", { class: "explorer-chart" });
    const table = el("div", { class: "explorer-table" });
    const note = el("p", { class: "explorer-note muted" });
    const askBtn = cloud() === "gcp" ? null  // Ask is coming for Google Cloud
      : el("button", { class: "btn-ghost", type: "button", text: "Ask about this", onclick: () => last && ask(question(), { query: last.query }) });
    holder.replaceChildren(el("section", { class: "explorer", "aria-label": "Cost explorer" },
      el("div", { class: "explorer-head" }, controls, askBtn), chips, sums, chart, table, note));
    holder.hidden = false;

    function question() {
      const by = v.group ? ` by ${label(v.group).toLowerCase()}` : "";
      const what = Object.entries(v.filters).map(([d, vals]) => vals.map(x => valueName(d, x)).join(", ")).join(", ");
      const when = v.range === "custom" && v.start && v.end ? `${U().fmtDate(v.start)} to ${U().fmtDate(v.end)}` : (RANGES.find(([k]) => k === v.range) || ["", ""])[1].toLowerCase();
      return `${what || ({ azure: "Azure", gcp: "Google Cloud" })[cloud()] || "AWS"} cost${by}, ${when}`;
    }
    function set(patch) { v = Object.assign({}, v, patch); save(v); draw(); }

    function drawControls() {
      const dims = U().state.dims || {};
      const tags = Object.keys(dims.tags || {}).map(k => ["tag:" + k, "Tag " + k]);
      const byDay = el("button", { type: "button", text: "Daily", "aria-pressed": String(v.granularity === "daily"), onclick: () => set({ granularity: "daily" }) });
      const byMonth = el("button", { type: "button", text: "Monthly", "aria-pressed": String(v.granularity === "monthly"), onclick: () => set({ granularity: "monthly" }) });
      const filterDims = W().filters.filter(([k]) => (dims[k] || []).length).concat(Object.keys(dims.tags || {}).map(k => ["tag:" + k, "Tag " + k]));
      const values = el("div", { class: "explorer-values", hidden: true });
      const pickDim = choose("Filter", "", [["", "Add a filter…"]].concat(filterDims), dim => {
        values.hidden = !dim;
        if (!dim) return;
        const list = dim.startsWith("tag:") ? (dims.tags[dim.slice(4)] || []).map(x => [x, x]) : (dims[dim] || []).map(x => [x.value || x, short(dim, x.value || x, x.label)]);
        const taken = v.filters[dim] || [];
        values.replaceChildren(choose(label(dim), "", [["", "Choose…"]].concat(list.filter(([k]) => !taken.includes(k))), value => {
          if (!value) return;
          const filters = Object.assign({}, v.filters, { [dim]: taken.concat([value]).slice(0, 50) });
          set({ filters });
        }));
        values.hidden = false;
      });
      fill(controls,
        choose("Dates", v.range, RANGES, range => set(range === "custom" ? { range, start: v.start || U().addDays(today, -29), end: v.end && v.end <= today ? v.end : today } : { range })),
        v.range === "custom" ? U().datePair(v.start, v.end, (start, end) => set({ start, end })) : null,
        el("div", { class: "explorer-field" }, el("span", { class: "explorer-label", text: "Period" }), el("div", { class: "explorer-seg", role: "group", "aria-label": "Period" }, byDay, byMonth)),
        choose("Group by", v.group, W().groups.concat(tags), group => set({ group })),
        choose("Cost", v.cost, W().costs, cost => set({ cost })),
        pickDim, values);
      const entries = Object.entries(v.filters);
      fill(chips, ...entries.flatMap(([d, vals]) => vals.map(x => el("span", { class: "chip removable" }, `${label(d)}: ${valueName(d, x)}`,
        el("button", { type: "button", "aria-label": `Remove filter ${label(d)}: ${valueName(d, x)}`, text: "×", onclick: () => {
          const rest = vals.filter(y => y !== x), filters = Object.assign({}, v.filters);
          if (rest.length) filters[d] = rest; else delete filters[d];
          set({ filters });
        } })))),
        entries.length ? el("button", { class: "btn-ghost", type: "button", text: "Clear filters", onclick: () => set({ filters: {} }) }) : null);
      chips.hidden = !entries.length;
    }

    async function draw() {
      drawControls();
      const mine = ++token;
      const [start, end] = dates(v.range, today, v);
      const query = { start, end, kind: "explore", metric: v.cost === "amortized" ? "amortized" : "unblended", credits: v.cost === "before" ? "exclude" : "include",
        granularity: v.granularity, group_by: v.group || null, filters: v.filters, top_n: 10, chart: "auto" };
      holder.firstChild.classList.add("loading");
      if (!last) { sums.replaceChildren(el("p", { class: "muted", text: "Reading your bill…" })); }
      let r;
      try { r = (await U().api("/api/query", { method: "POST", body: { query } })).result; } catch (e) { r = { status: "error", message: e.message }; }
      if (mine !== token) return;
      holder.firstChild.classList.remove("loading");
      if (r.status !== "ok") {
        last = null;
        sums.replaceChildren(el("p", { class: "muted", text: r.message || r.summary || "No billing data for these choices. Try a longer period or fewer filters." }));
        chart.replaceChildren(); table.replaceChildren(); note.textContent = "";
        return;
      }
      last = r;
      summary(r); plot(r); rows(r);
      note.textContent = [r.metric_label + ", " + r.range_label + ".", ...(r.warnings || [])].join(" ");
    }

    function summary(r) {
      const totals = r.bucket_totals_cents || [];
      const avg = totals.length ? Math.round(totals.reduce((a, b) => a + b, 0) / totals.length) : 0;
      const cmp = r.comparison, pct = cmp && cmp.change_pct !== null && cmp.change_pct !== undefined ? Number(cmp.change_pct) : null;
      const box = (title, value, sub, cls) => el("div", { class: "explorer-sum" }, el("span", { class: "explorer-label", text: title }), el("b", { text: value }), sub ? el("span", { class: "explorer-sub " + (cls || ""), text: sub }) : null);
      fill(sums,
        box("Total cost", r.total_display, r.range_label),
        box(v.granularity === "daily" ? "Average a day" : "Average a month", C().money(avg), `${totals.length} ${v.granularity === "daily" ? (totals.length === 1 ? "day" : "days") : (totals.length === 1 ? "month" : "months")}`),
        box("Previous period", cmp ? cmp.total_display : "Not available", pct === null ? (cmp ? cmp.label : "Not enough earlier data") : `${pct > 0 ? "▲" : pct < 0 ? "▼" : ""} ${Math.abs(pct)}% vs ${cmp.label}`, pct > 0 ? "up" : pct < 0 ? "down" : ""),
        v.group ? box(label(v.group), String(r.series.filter(x => x.key !== "Other").length + (r.series.some(x => x.key === "Other") ? "+" : "")), "shown, largest first") : null);
    }

    function plot(r) {
      const named = Object.assign({}, r, { series: r.series.map(s => Object.assign({}, s, { name: s.key === "Other" ? "Other" : short(v.group, s.key, s.name) })) });
      C().render(chart, named, v.group ? "stacked" : "bar", { onBucket: null });
    }

    function rows(r) {
      const months = v.granularity === "monthly" && r.buckets.length <= 13;
      const head = el("tr", {}, el("th", { scope: "col", text: v.group ? label(v.group) : "Cost" }), months ? r.buckets.map(b => el("th", { scope: "col", class: "num", text: C().bucketLabel(b).replace(/ \d{4}$/, "") })) : null,
        el("th", { scope: "col", class: "num", text: "Total" }), el("th", { scope: "col", class: "num", text: "Share" }));
      const line = (s, i) => {
        const canOpen = v.group && s.key !== "Other" && W().next[v.group] !== undefined;
        const name = s.key === "Other" ? `Other (${s.other_count || "more"})` : short(v.group, s.key, s.name);
        return el("tr", { class: canOpen ? "open" : "" },
          el("th", { scope: "row" }, el("i", { class: "swatch", style: `background:${C().colorFor(i, s.key)}` }),
            canOpen ? el("button", { type: "button", class: "explorer-open", text: name, title: `Show ${name} by ${label(W().next[v.group]).toLowerCase()}`,
              onclick: () => set({ filters: Object.assign({}, v.filters, { [v.group]: [s.key] }), group: W().next[v.group] }) }) : el("span", { text: name })),
          months ? s.values_cents.map(c => el("td", { class: "num", text: C().money(c) })) : null,
          el("td", { class: "num", text: s.total_display }), el("td", { class: "num", text: s.share_pct === null || s.share_pct === undefined ? "" : s.share_pct + "%" }));
      };
      const all = r.series.map(line);
      const body = el("tbody", {}, all.slice(0, ROWS));
      const foot = el("tfoot", {}, el("tr", {}, el("th", { scope: "row", text: "Total" }), months ? (r.bucket_totals_cents || []).map(c => el("td", { class: "num", text: C().money(c) })) : null,
        el("td", { class: "num", text: r.total_display }), el("td", { class: "num", text: "100%" })));
      const more = all.length > ROWS ? el("button", { class: "btn-ghost", type: "button", text: `Show all ${all.length}`, onclick: e => { body.replaceChildren(...all); e.target.remove(); } }) : null;
      fill(table, el("div", { class: "explorer-scroll" }, el("table", {}, el("thead", {}, head), body, foot)), more);
    }

    current = drawControls;
    draw();
  }
  let current = null;
  // The filter values arrive after the first screen; then the lists can be filled.
  function refresh() { if (current) current(); }

  // Its own tab beside Ask. Drawn the first time it opens and kept, so the choices stay as they were.
  function page(ask) {
    const holder = document.getElementById("explorerPage");
    if (!holder.firstChild || holder.firstChild.hidden) render(holder, ask);
  }

  window.CostLensExplorer = { render, refresh, page, dates };
})();
