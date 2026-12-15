/* CostLens live dashboards: the server plans the widgets, the browser runs each billing query and draws it as it arrives.
   All billing values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const C = () => window.CostCharts;
  const el = (...a) => U().h(...a);
  const DRILL = ["service", "usage_type", "account", "resource"];
  const clone = v => JSON.parse(JSON.stringify(v));

  function accountName(id) {
    const s = U().state.status;
    const a = s && s.accounts ? s.accounts.find(x => x.id === id) : null;
    return a ? a.name : id;
  }
  const SERVICES = { AWSDataTransfer: "Data transfer", AWSELB: "Load balancing", awskms: "KMS", awswaf: "WAF", AWSBackup: "Backup", AWSConfig: "AWS Config", AmazonES: "OpenSearch", ComputeSavingsPlans: "Savings Plans" };
  // Short names for display only. Queries always use the billing value.
  function shortName(dim, key, name) {
    if (dim === "service" && typeof key === "string") return SERVICES[key] || key.replace(/^(Amazon|AWS)(?=[A-Z])/, "");
    if (dim === "account") return (name || key).replace(/ \(\d{12}\)$/, "");
    return name || key || "(not set: tax, credits or fees)";
  }
  function named(r) {
    const dim = r.query && r.query.group_by;
    ["series", "rows"].forEach(list => (r[list] || []).forEach(x => { if (x.key !== "Other") x.name = shortName(dim, x.key, x.name); }));
    return r;
  }
  const filterLabel = (dim, v) => dim === "account" ? accountName(v) : shortName(dim, v, v);

  // One day far above the others. The median is the middle of the real daily totals. The first and last day of a month are
  // left out: AWS posts tax, credits and fees there, so they are high without being a usage spike.
  function spike(trend) {
    const v = trend.bucket_totals_cents || [];
    if (trend.query.granularity !== "daily" || v.length < 7) return null;
    const usage = v.map((x, j) => /-01$/.test(U().addDays(trend.buckets[j], 1)) || /-01$/.test(trend.buckets[j]) ? -Infinity : x);
    const i = usage.indexOf(Math.max(...usage));
    const rest = v.filter((_, j) => j !== i).sort((a, b) => a - b);
    const usual = rest[Math.floor(rest.length / 2)];
    return usual > 0 && v[i] >= usual * 1.4 && v[i] - usual >= 100 ? { day: trend.buckets[i], value: v[i], usual } : null;
  }

  function headline(results) {
    const t = results.trend, c = results.change, out = [];
    if (t && t.status === "ok") {
      out.push(`${t.total_display} for ${t.range_label}.`);
      const top = t.series.find(s => s.key !== "Other");
      if (top && t.series.length > 1 && top.share_pct !== null) out.push(`${top.name} is the largest at ${top.total_display} (${top.share_pct}%).`);
    }
    if (c && c.status === "ok") {
      const up = c.rows.filter(r => r.delta_cents > 0 && r.key !== "Other")[0], down = c.delta_cents < 0 || c.delta_display.startsWith("-");
      out.splice(1, 0, `That is ${c.delta_display}${c.delta_pct === null ? "" : ` (${c.delta_pct.startsWith("-") ? "" : "+"}${c.delta_pct}%)`} against ${c.baseline.label}.`);
      if (up && !down) out.splice(2, 0, `${up.name} rose the most, by ${up.delta_display}.`);
    }
    const s = t && t.status === "ok" ? spike(t) : null;
    if (s) out.push(`${C().bucketLabel(s.day, true)} stands out: ${C().money(s.value)} against a usual ${C().money(s.usual)} a day.`);
    return out.join(" ");
  }

  function table(r) {
    return el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
      el("thead", {}, el("tr", {}, el("th", { text: r.group_label || "Group" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "Share" }))),
      el("tbody", {}, r.series.map(s => el("tr", {}, el("td", { text: s.name + (s.other_count ? ` (${s.other_count} more)` : "") }),
        el("td", { class: "num", text: s.total_display }), el("td", { class: "num", text: s.share_pct === null ? "—" : s.share_pct + "%" })))),
      el("tfoot", {}, el("tr", {}, el("td", { text: "Total" }), el("td", { class: "num", text: r.total_display }), el("td", { class: "num", text: "100%" })))));
  }

  function render(holder, plan, opts) {
    opts = opts || {};
    const token = {};
    holder._dash = token;
    const stale = () => holder._dash !== token;
    const q = plan.query, results = {};
    const past = opts.past || [];

    async function adjust(patch, title) {
      const next = Object.assign(clone(q), patch);
      const card = holder.firstChild;
      if (card) card.classList.add("loading");
      try {
        const replanned = await U().api("/api/dashboard/plan", { method: "POST", body: { query: next, title: title || plan.title } });
        if (stale()) return;
        render(holder, replanned, Object.assign({}, opts, { past: past.concat([plan]) }));
      } catch (e) { if (card) card.classList.remove("loading"); U().toast(e.message); }
    }
    function drill(dim, key, name) {
      const filters = clone(q.filters || {});
      filters[dim] = [key];
      const group = DRILL.find(d => d !== dim && !(filters[d] && filters[d].length === 1)) || "region";
      adjust({ filters, group_by: group, top_n: 8 }, name);
    }

    const lead = el("p", { class: "dash-lead", "aria-live": "polite", text: "Reading your bill…" });
    const progress = el("span", { class: "dash-progress" });
    const kpis = el("div", { class: "kpis" });
    const body = el("div", { class: "dash-grid" });
    const chips = Object.keys(q.filters || {}).flatMap(dim => q.filters[dim].length > 3
      ? [el("span", { class: "chip", text: `${dim.replace(/^tag:(user:)?/, "").replace(/_/g, " ")}: ${q.filters[dim].length} values` })]
      : q.filters[dim].map(v => el("span", { class: "chip removable" }, filterLabel(dim, v),
        el("button", { type: "button", "aria-label": `Remove filter ${filterLabel(dim, v)}`, text: "×", onclick: () => {
          const filters = clone(q.filters);
          filters[dim] = filters[dim].filter(x => x !== v);
          if (!filters[dim].length) delete filters[dim];
          adjust({ filters }, Object.keys(filters).length ? plan.title : "AWS cost");
        } }))));
    const card = el("section", { class: "card dash", "aria-label": "Dashboard: " + plan.title },
      el("div", { class: "card-head" },
        el("div", {}, el("h3", { class: "dash-title", text: plan.title }), lead),
        el("div", { class: "card-actions" },
          past.length ? el("button", { class: "btn-ghost", type: "button", text: "Back", onclick: () => render(holder, past[past.length - 1], Object.assign({}, opts, { past: past.slice(0, -1) })) }) : null,
          el("button", { class: "btn-ghost", type: "button", text: "Open detail", title: "Open this query with CSV, pin and calculation details", onclick: () => U().openQuery(q, plan.title) }))),
      chips.length ? el("div", { class: "filters-row" }, "Only:", chips) : null,
      plan.notes && plan.notes.length ? el("div", { class: "notice neutral" }, el("ul", {}, plan.notes.map(n => el("li", { text: n })))) : null,
      kpis, controls(), body,
      el("div", { class: "dash-foot" }, progress, " Every number comes from your AWS billing data. No AI model is used to build this dashboard."));
    holder.textContent = "";
    holder.appendChild(card);
    if (opts.onQuery) opts.onQuery(q);

    function controls() {
      const pick = (label, value, options, change) => {
        const id = "d" + Math.random().toString(36).slice(2, 9);
        const s = el("select", { id, onchange: e => change(e.target.value) }, options.map(([v, t]) => el("option", { value: v, text: t })));
        s.value = value;
        return el("div", { class: "ctl" }, el("label", { for: id, text: label }), s);
      };
      const periods = U().presets(), match = periods.find(p => p[2] === q.start && p[3] === q.end);
      return el("div", { class: "controls" },
        pick("Split by", q.group_by, U().groupOptions(false), v => adjust({ group_by: v })),
        pick("Period", match ? match[0] : "asked", (match ? [] : [["asked", `${U().fmtDate(q.start)} – ${U().fmtDate(U().addDays(q.end, -1))}`]]).concat(periods.map(p => [p[0], p[1]])),
          v => { const p = periods.find(x => x[0] === v); if (p) adjust({ start: p[2], end: p[3] }); }),
        pick("Cost", q.metric, [["unblended", "Unblended"], ["amortized", "Amortized"]], v => adjust({ metric: v })));
    }
    function drawKpis() {
      const t = results.trend, c = results.change;
      const wait = label => el("div", { class: "kpi" }, el("div", { class: "kpi-label", text: label }), el("div", { class: "skeleton-line" }));
      kpis.textContent = "";
      const top = t && t.status === "ok" ? t.series.find(s => s.key !== "Other") : null;
      kpis.append(...[
        t === undefined ? wait("Total") : t.status === "ok" ? U().kpi("Total", t.total_display, `${t.days_with_data} days of data`) : U().kpi("Total", "No data", ""),
        t === undefined ? wait("Daily average") : t.status === "ok" ? U().kpi("Daily average", t.daily_average_display) : null,
        c === undefined ? wait("Change") : c.status === "ok" ? U().kpi("Change", c.delta_display, `${c.delta_pct === null ? "" : (c.delta_pct.startsWith("-") ? "" : "+") + c.delta_pct + "% · "}${c.current.days === c.baseline.days ? "same number of days" : `per day ${c.baseline.per_day_display} → ${c.current.per_day_display}`}`, c.delta_display.startsWith("-") ? "down" : "up") : U().kpi("Change", "—", "No earlier data to compare"),
        top ? U().kpi("Largest " + (t.group_label || "").toLowerCase(), top.name.length > 24 ? top.name.slice(0, 23) + "…" : top.name, `${top.total_display} · ${top.share_pct}%`) : null].filter(Boolean));
    }

    const tiles = {};
    plan.widgets.forEach(w => {
      const content = el("div", { class: "dash-body" }, el("div", { class: "dash-skeleton", "aria-hidden": "true" }));
      const tile = el("div", { class: "dash-tile dash-" + w.type, "data-widget": w.id, "data-state": "loading" },
        el("div", { class: "dash-tile-head" }, el("h4", { text: w.title }), el("div", { class: "dash-tools" })), content);
      tiles[w.id] = { w, tile, content };
      body.appendChild(tile);
    });

    function draw(id, r) {
      const { w, tile, content } = tiles[id];
      tile.dataset.state = r.status === "ok" ? "ready" : "empty";
      content.textContent = "";
      if (r.status !== "ok") { content.appendChild(el("p", { class: "muted", text: r.reason || "No billing data for this view." })); return; }
      const dim = r.query.group_by;
      const select = key => typeof key === "string" && key !== "" && key !== "Other" && !(q.filters[dim] && q.filters[dim].length === 1 && q.filters[dim][0] === key);
      const chart = el("div");
      const paint = () => C().render(chart, r, w.type === "ranked" ? "hbar" : undefined,
        { canSelect: select, onSelect: (key, name) => drill(dim, key, name) });
      content.appendChild(chart);
      if (w.type === "ranked") {
        let asTable = false;
        const toggle = el("button", { class: "btn-ghost", type: "button", "aria-pressed": "false", text: "Table", onclick: () => {
          asTable = !asTable;
          toggle.setAttribute("aria-pressed", String(asTable));
          toggle.textContent = asTable ? "Chart" : "Table";
          content.textContent = "";
          content.appendChild(asTable ? table(r) : chart);
          if (!asTable) paint();
        } });
        tile.querySelector(".dash-tools").replaceChildren(toggle);
      }
      requestAnimationFrame(paint);
      U().observeResize(chart, paint);
    }
    function fail(id, message, retry) {
      const { tile, content } = tiles[id];
      tile.dataset.state = "error";
      content.textContent = "";
      content.appendChild(el("div", { class: "notice error" }, el("div", { text: message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: retry })));
    }
    function count() {
      const all = Object.values(tiles), done = all.filter(t => t.tile.dataset.state !== "loading").length;
      progress.textContent = done < all.length ? `Building: ${done} of ${all.length} ready.` : "Dashboard ready.";
      card.dataset.state = done < all.length ? "building" : "ready";
      const text = headline(results);
      if (text) lead.textContent = text;
      else if (done === all.length) lead.textContent = "No billing data matched this question.";
    }
    async function load(w) {
      const users = plan.widgets.filter(x => x.id === w.id || x.from === w.id);
      users.forEach(x => { tiles[x.id].tile.dataset.state = "loading"; });
      try {
        const r = (await U().api("/api/query", { method: "POST", body: { query: w.query } })).result;
        if (stale()) return;
        results[w.id] = named(r);
        users.forEach(x => draw(x.id, r));
      } catch (e) {
        if (stale()) return;
        if (w.id === "change" || w.id === "trend") results[w.id] = { status: "error" };
        users.forEach(x => fail(x.id, e.message, () => load(w)));
      }
      drawKpis(); count();
    }
    drawKpis(); count();
    return Promise.all(plan.widgets.filter(w => w.query).map(load));
  }

  // Answers that are not a dashboard: what is missing and what to try.
  function explain(holder, plan, ask) {
    holder.append(el("div", { class: "notice neutral", "data-plan": plan.status }, el("div", { text: plan.message })));
    if (plan.suggestions && plan.suggestions.length) holder.append(el("div", { class: "followups" }, plan.suggestions.map(s =>
      el("button", { class: "followup", type: "button", text: s, onclick: () => ask(s) }))));
  }

  window.CostLensDashboard = { render, explain, spike };
})();
