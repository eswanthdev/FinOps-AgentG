/* CostLens live dashboards: the server plans the widgets, the browser runs each billing query and draws it as it arrives.
   The written answer, root cause and next steps are fixed rules over those results. No model is involved.
   All billing values are inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const C = () => window.CostCharts;
  const el = (...a) => U().h(...a);
  const DRILL = ["service", "usage_type", "account", "resource"];
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  const CAUSE = "Where the change comes from";
  const clone = v => JSON.parse(JSON.stringify(v));
  const cents = usd => Math.round(Number(usd) * 100);
  const abs = text => String(text).replace(/^[+-]/, "");
  const sum = list => list.reduce((a, b) => a + b, 0);

  function accountName(id) {
    const s = U().state.status;
    const a = s && s.accounts ? s.accounts.find(x => x.id === id) : null;
    return a ? a.name : id;
  }
  const SERVICES = { AWSDataTransfer: "Data transfer", AWSELB: "Load balancing", awskms: "KMS", awswaf: "WAF", AWSBackup: "Backup", AWSConfig: "AWS Config", AmazonES: "OpenSearch", ComputeSavingsPlans: "Savings Plans", AmazonBedrockAgentCore: "Bedrock AgentCore", AWSCostExplorer: "Cost Explorer", AmazonCloudWatch: "CloudWatch" };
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
  const cloud = () => (window.CostLensCloud ? window.CostLensCloud.name() : "AWS");
  const azure = () => cloud() === "Azure";
  const AZURE_NAMES = { account: "subscription", region: "location", usage_type: "meter", operation: "meter subcategory", resource_group: "resource group" };
  const dimName = dim => (azure() && AZURE_NAMES[dim]) || ({ usage_type: "usage type", line_item_type: "charge type", instance_type: "instance type", model: "AI model", caller: "AI caller" }[dim] || dim.replace(/^v?tag:(user[:_])?/, "").replace(/_/g, " "));

  // ------------------------------------------------------------ periods
  const day = (iso, year) => `${+iso.slice(8)} ${MONTHS[+iso.slice(5, 7) - 1].slice(0, 3)}${year ? " " + iso.slice(0, 4) : ""}`;
  // end is exclusive. A whole month reads as its name.
  function period(start, end) {
    const last = U().addDays(end, -1);
    if (start === last) return day(start, true);
    if (start.slice(8) === "01" && end.slice(8) === "01") {
      const a = MONTHS[+start.slice(5, 7) - 1], b = MONTHS[+last.slice(5, 7) - 1];
      return start.slice(0, 7) === last.slice(0, 7) ? `${a} ${start.slice(0, 4)}` : `${a}${start.slice(0, 4) === last.slice(0, 4) ? "" : " " + start.slice(0, 4)} to ${b} ${last.slice(0, 4)}`;
    }
    if (start.slice(0, 7) === last.slice(0, 7)) return `${+start.slice(8)} to ${day(last, true)}`;
    return `${day(start, start.slice(0, 4) !== last.slice(0, 4))} to ${day(last, true)}`;
  }
  const span = (start, end) => Math.round((Date.parse(end) - Date.parse(start)) / 864e5);
  // The label never claims more days than were billed.
  function billed(start, end, window) {
    if (window.days === span(start, end)) return period(start, end);
    const iso = /^(\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)$/.exec(window.label);
    return iso ? period(iso[1], U().addDays(iso[2], 1)) : window.label;
  }

  // ------------------------------------------------------------ patterns in the daily totals
  const middle = list => { const s = list.slice().sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
  // AWS posts tax, credits and fees on the first and last day of a month, so those days are not usage patterns.
  const monthEdge = b => /-01$/.test(b) || /-01$/.test(U().addDays(b, 1));
  // One day far above the others. The median is the middle of the real daily totals.
  function spike(trend) {
    const v = trend.bucket_totals_cents || [];
    if (trend.query.granularity !== "daily" || v.length < 7) return null;
    const usage = v.map((x, j) => monthEdge(trend.buckets[j]) ? -Infinity : x);
    const i = usage.indexOf(Math.max(...usage));
    const usual = middle(v.filter((_, j) => j !== i));
    return usual > 0 && v[i] >= usual * 1.4 && v[i] - usual >= 100 ? { day: trend.buckets[i], value: v[i], usual } : null;
  }
  function weekend(trend) {
    const v = trend.bucket_totals_cents || [];
    if (trend.query.granularity !== "daily" || v.length < 14) return null;
    const off = [], on = [];
    trend.buckets.forEach((b, i) => { if (!monthEdge(b)) ([0, 6].includes(new Date(b + "T00:00:00Z").getUTCDay()) ? off : on).push(v[i]); });
    if (off.length < 4 || on.length < 5) return null;
    const a = middle(off), b = middle(on), pct = Math.round((a - b) / b * 100);
    return b >= 100 && Math.abs(pct) >= 10 ? { pct, off: a, on: b } : null;
  }
  // The day a series moved to a new level: the split with the largest gap between the averages before and after it.
  function shift(buckets, values) {
    if (buckets.length < 10) return null;
    const mean = list => sum(list) / list.length;
    let best = null;
    for (let i = 3; i <= values.length - 3; i++) {
      const a = mean(values.slice(0, i)), b = mean(values.slice(i)), gap = Math.abs(b - a);
      if (!best || gap > best.gap) best = { gap, i, a, b };
    }
    const spread = Math.max(...values.slice(0, best.i)) - Math.min(...values.slice(0, best.i));
    return best.gap >= Math.max(100, Math.abs(best.a) * 0.3) && best.gap > spread * 0.8 ? { day: buckets[best.i], from: Math.round(best.a), to: Math.round(best.b) } : null;
  }

  // The item behind a change: the largest move in the direction of the total.
  function mover(change) {
    const items = change.rows.filter(r => r.key !== "Other" && r.delta_cents !== 0);
    const total = cents(change.current.total) - cents(change.baseline.total);
    return items.filter(r => r.delta_cents > 0 === total > 0).sort((a, b) => Math.abs(b.delta_cents) - Math.abs(a.delta_cents))[0] || items[0] || null;
  }
  const signed = r => (r.delta_cents > 0 ? "+" : "") + r.delta_display.replace(/^\+/, "");
  const part = (value, total) => total && value > 0 === total > 0 ? Math.round(value / total * 100) : null;

  // ------------------------------------------------------------ the answer in words
  function answer(plan, results) {
    const t = results.trend && results.trend.status === "ok" ? results.trend : null;
    const c = results.change && results.change.status === "ok" ? results.change : null;
    const q = plan.query, out = [];
    let lead = "";
    const move = c ? cents(c.current.total) - cents(c.baseline.total) : 0;
    const now = c ? billed(c.query.start, c.query.end, c.current) : "", before = c ? billed(c.query.compare_start, c.query.compare_end, c.baseline) : "";
    const pct = c && c.delta_pct !== null ? ` (${abs(c.delta_pct)}%)` : "";
    const top = t ? t.series.find(s => s.key !== "Other") : null;
    const when = t ? period(t.effective_start, t.effective_end) : "";
    // A negative total is money received (credits, refunds), so "down" would read the wrong way round.
    const received = c && cents(c.current.total) < 0 && cents(c.baseline.total) <= 0;
    const changed = () => received && move !== 0 ? `${abs(c.delta_display)}${pct} ${move < 0 ? "more" : "less"} than ${before}.` : move === 0 ? `No change against ${before}.` : `${move > 0 ? "Up" : "Down"} ${abs(c.delta_display)}${pct} compared with ${before}.`;
    if (plan.asked === "change") {
      if (!c) return { lead: t ? `${t.total_display} for ${when}. There is no earlier data to compare with.` : "", points: out };
      lead = move === 0 ? `Cost was ${c.current.total_display} for ${now}, the same as ${before}.`
        : `Cost ${move > 0 ? "rose" : "fell"} ${abs(c.delta_display)}${pct}: ${c.current.total_display} for ${now}, ${c.baseline.total_display} for ${before}.`;
      const m = mover(c), share = m ? part(m.delta_cents, move) : null;
      if (m) out.push(share === null ? `${m.name} moved the most, by ${signed(m)}.` : share > 100
        ? `${m.name} changed by ${signed(m)}, more than the whole difference. Other items moved the opposite way.` : `${m.name} explains ${share}% of it (${signed(m)}).`);
      if (c.current.days !== c.baseline.days) out.push(`The periods have ${c.current.days} and ${c.baseline.days} days. Per day: ${c.baseline.per_day_display} before, ${c.current.per_day_display} now.`);
    } else if (t) {
      const daily = q.granularity === "daily" && t.days_with_data > 1 ? `, about ${t.daily_average_display} a day` : "";
      lead = `${t.total_display} for ${when}${daily}.`;
      if (top && t.series.length > 1 && top.share_pct !== null) {
        const three = t.series.filter(s => s.key !== "Other").slice(0, 3), total = cents(t.total);
        out.push(`${top.name} is the largest ${dimName(q.group_by)} at ${top.total_display} (${top.share_pct}%).` +
          (t.series.length > 4 && total > 0 && t.series.every(s => cents(s.total) >= 0) ? ` The top three make up ${Math.round(sum(three.map(s => cents(s.total))) / total * 100)}%.` : ""));
      }
      if (c) out.push(changed());
    }
    const s = t ? spike(t) : null, w = t ? weekend(t) : null;
    if (s) out.push(`${day(s.day, true)} stands out: ${C().money(s.value)} against a usual ${C().money(s.usual)} a day.`);
    if (w) out.push(w.pct < 0 ? `Weekends cost ${-w.pct}% less than weekdays.` : `Weekends cost ${w.pct}% more than weekdays.`);
    return { lead, points: out };
  }

  // Usage, credits, tax and fees that add up from the cost shown to the billed amount.
  function bill(result) {
    if (!result || result.status !== "ok") return null;
    const credit = result.series.find(s => s.key === "Credit");
    return credit && cents(credit.total) !== 0 ? { credit: credit.total_display, billed: result.total_display.replace(/^-(\$0\.00)$/, "$1") } : null;
  }
  // This month at the average of its full days. Only for a daily view that starts on the first of the current month.
  // Yesterday is left out, because AWS is still adding to it. The KPI dashboard uses the same rule and the same exact amounts.
  function pace(trend) {
    const s = U().state.status, ref = s && s.reference_date, q = trend.query;
    if (!ref || q.granularity !== "daily" || q.start !== ref.slice(0, 8) + "01" || q.end < ref) return null;
    const days = new Date(Date.UTC(+ref.slice(0, 4), +ref.slice(5, 7), 0)).getUTCDate();
    const before = U().addDays(ref, -2), last = s.data_through && s.data_through < before ? s.data_through : before;
    const full = last < q.start ? 0 : +last.slice(8);
    if (full < 3) return null;
    const total = trend.buckets.reduce((a, b, i) => b <= last ? a + BigInt(trend.bucket_totals_nanos[i]) : a, 0n);
    const month = total * BigInt(days), by = BigInt(full) * 10000000n;
    return { value: Number((month + (month < 0n ? -by : by) / 2n) / by), days, last };
  }

  function table(r) {
    return el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
      el("thead", {}, el("tr", {}, el("th", { text: r.group_label || "Group" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "Share" }))),
      el("tbody", {}, r.series.map(s => el("tr", {}, el("td", { text: s.name + (s.other_count ? ` (${s.other_count} more)` : "") }),
        el("td", { class: "num", text: s.total_display }), el("td", { class: "num", text: s.share_pct === null ? "—" : s.share_pct + "%" })))),
      el("tfoot", {}, el("tr", {}, el("td", { text: "Total" }), el("td", { class: "num", text: r.total_display }), el("td", { class: "num", text: "" })))));
  }

  function render(holder, plan, opts) {
    opts = opts || {};
    const token = {};
    holder._dash = token;
    const stale = () => holder._dash !== token;
    const q = plan.query, results = {};
    const past = opts.past || [];
    const looks = clone(plan.looks || {}), more = plan.more || [];  // chart type per tile, and the splits added to the board
    const view = () => ({ title: plan.title, query: q, asked: plan.asked, subject: plan.subject, second: plan.second, more, looks });

    async function adjust(patch, title, asked, subject, board) {
      const next = Object.assign(clone(q), patch);
      const card = holder.firstChild;
      if (card) card.classList.add("loading");
      try {
        const replanned = await U().api("/api/dashboard/plan", { method: "POST", body: { query: next, more, looks, ...board, title: title || plan.title, asked: asked === undefined ? plan.asked : asked, subject: subject || plan.subject || "" } });
        if (stale()) return;
        render(holder, replanned, Object.assign({}, opts, { past: past.concat([plan]) }));
        holder.scrollIntoView({ behavior: "smooth", block: "start" });
      } catch (e) { if (card) card.classList.remove("loading"); U().toast(e.message); }
    }
    function drill(dim, key, name, asked) {
      const filters = clone(q.filters || {});
      filters[dim] = [key];
      const group = DRILL.find(d => d !== dim && !(filters[d] && filters[d].length === 1)) || "region";
      adjust({ filters, group_by: group, top_n: 8 }, name, asked || null, name);
    }
    const openDay = b => adjust({ start: b, end: U().addDays(b, 1) }, `${plan.title.replace(/ on \d.*$/, "")} on ${day(b, true)}`, null);

    const lead = el("p", { class: "dash-lead", "aria-live": "polite", text: "Reading your bill…" });
    const points = el("ul", { class: "dash-points" });
    const progress = el("span", { class: "dash-progress" });
    const kpis = el("div", { class: "kpis" });
    const reconcile = el("div", { class: "dash-bill", hidden: true });
    const root = el("div", { class: "dash-root", hidden: true });
    const next = el("div", { class: "dash-next", hidden: true });
    const body = el("div", { class: "dash-grid" });
    const chips = Object.keys(q.filters || {}).flatMap(dim => q.filters[dim].length > 3
      ? [el("span", { class: "chip", text: `${dimName(dim)}: ${q.filters[dim].length} values` })]
      : q.filters[dim].map(v => el("span", { class: "chip removable" }, filterLabel(dim, v),
        el("button", { type: "button", "aria-label": `Remove filter ${filterLabel(dim, v)}`, text: "×", onclick: () => {
          const filters = clone(q.filters);
          filters[dim] = filters[dim].filter(x => x !== v);
          if (!filters[dim].length) delete filters[dim];
          adjust({ filters }, Object.keys(filters).length ? plan.title : `${cloud()} cost`);
        } }))));
    const tool = (text, title, run) => el("button", { class: "btn-ghost", type: "button", text, title, onclick: run });
    const ready = run => () => results.trend && results.trend.status === "ok" ? run(results.trend) : U().toast("There is no billing data to use yet.");
    const card = el("section", { class: "card dash", "aria-label": "Dashboard: " + plan.title },
      el("div", { class: "card-head" },
        el("div", {}, el("h3", { class: "dash-title", text: plan.title }), lead, points),
        el("div", { class: "card-actions dash-actions" },
          past.length ? tool("← Back", "Return to the previous view", () => render(holder, past[past.length - 1], Object.assign({}, opts, { past: past.slice(0, -1) }))) : null,
          tool("Copy", "Copy the written summary", ready(copy)),
          tool("CSV", "Download these numbers", ready(r => U().downloadCsv(Object.assign({}, r, { title: plan.title })))),
          tool("PDF", "Print this dashboard or save it as a PDF", ready(print)),
          tool(plan.saved ? "Save a copy" : "Save", "Keep this whole dashboard in Saved dashboards", () => U().saveDashboard(view())),
          tool("Details", "Open this query with its calculation and sources", () => U().openQuery(q, plan.title)))),
      chips.length ? el("div", { class: "filters-row" }, "Only:", chips) : null,
      plan.notes && plan.notes.length ? el("div", { class: "notice neutral" }, el("ul", {}, plan.notes.map(n => el("li", { text: n })))) : null,
      kpis, reconcile, root, controls(), body, next,
      el("div", { class: "dash-foot" }, progress, ` Every number comes from your ${azure() ? "Azure cost export" : "AWS billing data"}. No AI model is used to build this dashboard.`));
    holder.textContent = "";
    holder.appendChild(card);
    if (opts.onQuery) opts.onQuery(q, { subject: plan.subject || "" });

    function copy() {
      const a = answer(plan, results), b = bill(results.bill);
      const text = [plan.title, "", a.lead].concat(a.points.map(p => "- " + p), b ? [`- Credits: ${b.credit}. Billed after credits: ${b.billed}.`] : [],
        ["", azure() ? "Source: Azure cost export, actual cost. CostLens." : `Source: AWS billing data (CUR), ${q.metric} cost${q.credits === "exclude" ? " before credits" : ""}. CostLens.`]).join("\n");
      navigator.clipboard.writeText(text).then(() => U().toast("Summary copied"), () => U().toast("The browser did not allow copying."));
    }
    function print() {
      document.body.classList.add("print-dash");
      card.classList.add("print-me");
      const done = () => { document.body.classList.remove("print-dash"); card.classList.remove("print-me"); window.removeEventListener("afterprint", done); };
      window.addEventListener("afterprint", done);
      window.print();
    }
    function controls() {
      const pick = (label, value, options, change) => {
        const id = "d" + Math.random().toString(36).slice(2, 9);
        const s = el("select", { id, onchange: e => change(e.target.value) }, options.map(([v, t]) => el("option", { value: v, text: t })));
        s.value = value;
        return el("div", { class: "ctl" }, el("label", { for: id, text: label }), s);
      };
      const periods = U().presets(), match = periods.find(p => p[2] === q.start && p[3] === q.end);
      const title = () => plan.title.replace(/ on \d.*$/, "");
      const custom = el("div", { class: "ctl ctl-dates", hidden: true }, U().datePair(q.start, U().addDays(q.end, -1), (from, to) => adjust({ start: from, end: U().addDays(to, 1) }, title())));
      return el("div", { class: "controls" },
        pick("Split by", q.group_by, U().groupOptions(false), v => adjust({ group_by: v })),
        pick("Period", match ? match[0] : "asked", (match ? [] : [["asked", period(q.start, q.end)]]).concat(periods.map(p => [p[0], p[1]]), [["custom", "Custom dates…"]]),
          v => { custom.hidden = v !== "custom"; const p = periods.find(x => x[0] === v); if (p) adjust({ start: p[2], end: p[3] }, title()); else if (v === "custom") custom.querySelector("input").focus(); }),
        custom,
        // Azure's export holds actual cost only, without credits, so it has no cost or credits choice.
        azure() ? null : pick("Cost", q.metric, [["unblended", "Unblended"], ["amortized", "Amortized"]], v => adjust({ metric: v })),
        azure() ? null : pick("AWS credits", q.credits || "include", [["exclude", "Not deducted"], ["include", "Deducted"]], v => adjust({ credits: v })),
        more.length < 4 ? pick("More", "", [["", "Add a split…"]].concat(U().groupOptions(false).filter(([d]) => !plan.widgets.some(w => w.query && w.query.group_by === d))), v => { if (v) resplit(more.concat([v])); }) : null);
    }
    const resplit = list => adjust({}, undefined, undefined, undefined, { second: plan.second || (plan.widgets.find(w => w.id === "second") || { query: {} }).query.group_by, more: list });
    function drawKpis() {
      const t = results.trend, c = results.change;
      const wait = label => el("div", { class: "kpi" }, el("div", { class: "kpi-label", text: label }), el("div", { class: "skeleton-line" }));
      kpis.textContent = "";
      const ok = t && t.status === "ok", top = ok ? t.series.find(s => s.key !== "Other") : null, p = ok ? pace(t) : null;
      const moved = c && c.status === "ok" ? cents(c.current.total) - cents(c.baseline.total) : 0;
      kpis.append(...[
        t === undefined ? wait("Total") : ok ? U().kpi(q.credits === "exclude" && !azure() ? "Cost before credits" : "Total", t.total_display, `${t.days_with_data} day${t.days_with_data === 1 ? "" : "s"} of data`) : U().kpi("Total", "No data", ""),
        t === undefined ? wait("Daily average") : ok && t.days_with_data > 1 ? U().kpi("Daily average", t.daily_average_display) : null,
        c === undefined ? wait("Change") : c.status === "ok" ? U().kpi("Change", c.delta_display, `${c.delta_pct === null ? "" : (c.delta_pct.startsWith("-") ? "" : "+") + c.delta_pct + "% "}vs ${billed(c.query.compare_start, c.query.compare_end, c.baseline)}`, moved < 0 ? "down" : moved > 0 ? "up" : "") : U().kpi("Change", "—", "No earlier data to compare"),
        p ? U().kpi("Month at this pace", "≈ " + C().money(p.value), `Average full day × ${p.days} days`) : null,
        top ? U().kpi("Largest " + dimName(q.group_by), top.name.length > 24 ? top.name.slice(0, 23) + "…" : top.name, top.total_display + (top.share_pct === null ? "" : ` · ${top.share_pct}%`)) : null].filter(Boolean));
      const b = bill(results.bill);
      reconcile.hidden = azure() || !(b && ok);
      if (b && ok) {
        reconcile.textContent = "";
        reconcile.append(el("span", {}, "Before credits ", el("b", { text: t.total_display })), el("span", {}, "AWS credits ", el("b", { text: b.credit })), el("span", {}, "Billed ", el("b", { text: b.billed })));
      }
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
      if (w.type === "pace") return drawPace(tile, content, r);
      tile.dataset.state = r.status === "ok" ? "ready" : "empty";
      content.textContent = "";
      if (r.status !== "ok") { content.appendChild(el("p", { class: "muted", text: r.reason || "No billing data for this view." })); return; }
      const dim = r.query.group_by;
      const select = key => typeof key === "string" && key !== "" && key !== "Other" && !(q.filters[dim] && q.filters[dim].length === 1 && q.filters[dim][0] === key);
      const chart = el("div");
      const choose = { canSelect: select, onSelect: (key, name) => drill(dim, key, name, w.type === "change" ? "change" : null) };
      const trend = w.type === "trend" && r.buckets.length > 1, daily = trend && r.query.granularity === "daily";
      const s = daily ? spike(r) : null;
      const look = () => looks[id] || "";
      const heat = () => trend && look() === "heatmap";
      const paint = () => heat() ? C().render(chart, r, "heatmap", { onBucket: daily ? openDay : undefined }) : trend
        ? C().render(chart, C().fold(r, 5), undefined, { onBucket: daily ? openDay : undefined, mark: s && s.day, usual: daily && r.buckets.length >= 7 ? middle(r.bucket_totals_cents) : 0 })
        : look() === "table" ? chart.replaceChildren(table(r)) : C().render(chart, r, w.type === "change" ? (look() === "waterfall" ? "waterfall" : undefined) : look() === "treemap" ? "treemap" : "hbar", Object.assign({ mono: true, shares: w.type !== "change" }, choose));
      content.appendChild(chart);
      if (daily) content.appendChild(el("p", { class: "dash-hint", text: "Select a day to open it." }));
      const types = w.type === "ranked" ? [["", "Bars"], ["treemap", "Treemap"], ["table", "Table"]] : w.type === "change" ? [["", "Bars"], ["waterfall", "Waterfall"]] : trend ? [["", "Columns"], ["heatmap", "Heatmap"]] : [];
      const choice = types.length ? el("select", { class: "look", "aria-label": `Chart type for ${w.title}`, onchange: e => { if (e.target.value) looks[id] = e.target.value; else delete looks[id]; paint(); } }, types.map(([v, t]) => el("option", { value: v, text: t }))) : null;
      if (choice) choice.value = look();
      tile.querySelector(".dash-tools").replaceChildren(...[
        w.type === "change" && plan.asked !== "change" && mover(r) ? tool("Find the cause", "Trace this change to a usage type, account and day", () => cause(r)) : null, choice,
        id.startsWith("more") ? el("button", { class: "btn-ghost", type: "button", text: "×", "aria-label": `Remove ${w.title}`, onclick: () => resplit(more.filter(d => d !== w.query.group_by)) }) : null].filter(Boolean));
      requestAnimationFrame(paint);
      U().observeResize(chart, paint);
    }

    function drawPace(tile, content, r) {
      const p = r.status === "ok" ? pace(r) : null;
      tile.dataset.state = p ? "ready" : "empty";
      content.textContent = "";
      if (!p) { content.appendChild(el("p", { class: "muted", text: "This needs at least three full days." })); return; }
      const chart = el("div", { class: "chart-wrap" }), at = [], values = [];
      r.buckets.forEach((b, i) => { if (b < r.effective_end) { at.push(+b.slice(8)); values.push(r.bucket_totals_cents[i]); } });
      const target = plan.target ? cents(plan.target) : 0, over = p.value - target;
      const paint = () => C().pace(chart, { at, values, days: p.days, end: p.value, target, name: MONTHS[+q.start.slice(5, 7) - 1].slice(0, 3) });
      content.append(chart, el("p", { class: "dash-hint", text: `The dashed line adds the average full day until the month ends. Yesterday is left out of the average, because AWS is still adding to it. ` + (target
        ? over > 0 ? `That is ${C().money(over)} above the target of ${C().money(target)}.` : `That is ${C().money(-over)} under the target of ${C().money(target)}.`
        : plan.target === undefined || Object.keys(q.filters).length || q.credits !== "exclude" || q.metric !== "unblended" ? "" : "Set a target for “Month at this pace” on the KPI dashboard to see it here.") }));
      requestAnimationFrame(paint);
      U().observeResize(chart, paint);
    }

    // Follow the largest mover down to its usage type, account and the day it started.
    let causing = false;
    async function cause(change) {
      const m = mover(change), dim = change.query.group_by;
      if (!m || causing) return;
      causing = true;
      const deeper = (dim === "service" ? ["usage_type", "account"] : dim === "account" ? ["service", "usage_type"] : ["service", "account"])
        .filter(d => d !== dim && !(q.filters[d] && q.filters[d].length === 1));
      root.hidden = false;
      root.textContent = "";
      root.append(el("h4", { text: CAUSE }), el("div", { class: "dash-skeleton short", "aria-hidden": "true" }));
      const filters = Object.assign(clone(q.filters || {}), { [dim]: [m.key] });
      const run = async extra => named((await U().api("/api/query", { method: "POST", body: { query: Object.assign(clone(change.query), extra) } })).result);
      const total = cents(change.current.total) - cents(change.baseline.total);
      const step = (label, name, value, note, open) => el("li", {}, el(open ? "button" : "div", Object.assign({ class: "cause-step" }, open ? { type: "button", onclick: open } : {}),
        el("span", { class: "cause-label", text: label }), el("span", { class: "cause-name", text: name }), el("span", { class: "cause-value " + (String(value).startsWith("-") ? "down" : "up"), text: value }), el("span", { class: "cause-note", text: note })));
      const of = (value, whole, text) => { const p = part(value, whole); return p === null || p > 100 ? "" : `${p}% of ${text}`; };
      const list = el("ol", { class: "cause" }, step(dimName(dim), m.name, signed(m), of(m.delta_cents, total, "the total change") || `${m.base_display} → ${m.current_display}`, () => drill(dim, m.key, m.name, "change")));
      try {
        const found = await Promise.all(deeper.map(d => run({ filters, group_by: d, top_n: 8 })));
        if (stale()) return;
        found.forEach((r, i) => {
          const x = r.status === "ok" ? mover(r) : null;
          if (!x || (deeper[i] === "account" && r.rows.length < 2)) return;
          list.appendChild(step(dimName(deeper[i]), x.name, signed(x), of(x.delta_cents, m.delta_cents, m.name + "’s change") || `${x.base_display} → ${x.current_display}`, () => {
            adjust({ filters: Object.assign(clone(filters), { [deeper[i]]: [x.key] }), group_by: "resource", top_n: 8 }, `${m.name}: ${x.name}`, "change", m.name);
          }));
        });
        const t = results.trend, series = t && t.status === "ok" && t.query.granularity === "daily" && t.query.group_by === dim ? t.series.find(s => s.key === m.key) : null;
        const moved = series ? shift(t.buckets, series.values_cents) : null;
        if (moved && moved.to > moved.from === m.delta_cents > 0) {
          list.appendChild(step("started", day(moved.day, true), (moved.to > moved.from ? "+" : "-") + C().money(Math.abs(moved.to - moved.from), true) + " a day", `About ${C().money(moved.from, true)} → ${C().money(moved.to, true)} a day`, () => openDay(moved.day)));
        }
        root.replaceChildren(el("h4", { text: CAUSE }), list, el("p", { class: "dash-hint", text: "Billing shows where and when cost moved, not who made the change. Select a step to open it." }));
      } catch (e) {
        if (stale()) return;
        root.replaceChildren(el("h4", { text: CAUSE }), el("div", { class: "notice error", text: e.message }));
      }
      causing = false;
    }

    // What a careful analyst would open next, from what this dashboard found.
    function suggest() {
      const t = results.trend, c = results.change, items = [];
      if (!t || t.status !== "ok") return;
      const s = spike(t), m = c && c.status === "ok" ? mover(c) : null, top = t.series.find(x => x.key !== "Other");
      const fixed = d => q.filters[d] && q.filters[d].length === 1;
      if (m && plan.asked !== "change" && typeof m.key === "string" && !fixed(q.group_by)) items.push([`Why did ${m.name} change?`, () => drill(q.group_by, m.key, m.name, "change")]);
      if (s) items.push([`What happened on ${day(s.day)}?`, () => openDay(s.day)]);
      if (top && typeof top.key === "string" && !fixed(q.group_by) && !(m && m.key === top.key && plan.asked !== "change")) items.push([`What is inside ${top.name}?`, () => drill(q.group_by, top.key, top.name)]);
      ["account", "region", "instance_type", "resource"].filter(d => d !== q.group_by && !fixed(d) && !plan.widgets.some(w => w.query && w.query.group_by === d) && (d !== "instance_type" || JSON.stringify(q.filters).includes("EC2")))
        .slice(0, 2).forEach(d => items.push([`Split by ${dimName(d)}`, () => adjust({ group_by: d }, undefined, null)]));
      if (top && typeof top.key === "string" && ["service", "usage_type", "resource", "account", "region"].includes(q.group_by)) items.splice(2, 0, [`What if we stop ${top.name}?`, () => U().ask(`What if we stop ${top.name}?`,
        { scenario: { action: "stop", label: top.name, filters: Object.assign(clone(q.filters || {}), { [q.group_by]: [top.key] }) } })]);
      items.push(["Where can we save?", () => U().showView("optimize")]);
      next.hidden = false;
      next.textContent = "";
      next.append(el("span", { class: "dash-next-label", text: "Look next" }), ...items.slice(0, 5).map(([text, run]) => el("button", { class: "followup", type: "button", text, onclick: run })));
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
      const a = answer(plan, results);
      // A "why" question waits for the comparison, so the answer does not change under the reader.
      if (a.lead && !(plan.asked === "change" && results.change === undefined)) {
        lead.textContent = a.lead;
        points.textContent = "";
        a.points.slice(0, 4).forEach(p => points.appendChild(el("li", { text: p })));
      } else if (done === all.length) lead.textContent = "No billing data matched this question.";
      // Names of what is on screen, so a follow-up such as "what is inside the biggest one?" can be understood.
      const shown = results.trend && results.trend.status === "ok" ? results.trend.series : [], most = results.change && results.change.status === "ok" ? mover(results.change) : null;
      const brief = x => ({ key: x.key, name: x.name });
      if (opts.onQuery && shown.length) opts.onQuery(q, { dimension: q.group_by, items: shown.filter(x => typeof x.key === "string" && x.key !== "Other").slice(0, 20).map(brief), mover: most ? brief(most) : null, subject: plan.subject || "" });
      if (done === all.length) {
        suggest();
        if (plan.asked === "change" && results.change && results.change.status === "ok" && root.hidden) cause(results.change);
      }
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
    if (plan.bill) U().api("/api/query", { method: "POST", body: { query: plan.bill } }).then(r => { if (!stale()) { results.bill = r.result; drawKpis(); } }, () => { /* the dashboard is complete without it */ });
    return Promise.all(plan.widgets.filter(w => w.query).map(load));
  }

  // The month drawn day by day, with the days to come as outlines at the average of a full day. Each day opens its own cost.
  function daysOf(box, r, p, dots, ask) {
    const first = r.buckets[0], count = new Date(Date.UTC(+first.slice(0, 4), +first.slice(5, 7), 0)).getUTCDate();
    const colour = i => r.series[i].key === "Other" ? "var(--c-other)" : `var(--c${i + 1})`;
    r.series.forEach((s, i) => { if (dots[s.key]) dots[s.key].style.background = colour(i); });
    const above = b => r.series.reduce((a, s) => a + Math.max(0, s.values_cents[b]), 0);
    const usual = p ? p.value / p.days : 0, high = Math.max(1, usual, ...r.buckets.map((_, b) => above(b)));
    const at = new Map(r.buckets.map((day, b) => [+day.slice(8), b]));
    const name = MONTHS[+first.slice(5, 7) - 1];
    const bars = Array.from({ length: count }, (_, n) => {
      const b = at.get(n + 1);
      if (b === undefined) {
        const ghost = el("span", { class: "day ahead" }, usual ? el("i") : null);
        if (usual) ghost.firstChild.style.height = usual / high * 100 + "%";
        return ghost;
      }
      const day = r.buckets[b], sum = C().money(r.bucket_totals_cents[b]);
      return el("button", { class: "day", type: "button", "aria-label": `${n + 1} ${name}: ${sum}`, title: `${n + 1} ${name}: ${sum}`,
        onclick: () => ask(`Cost by service on ${n + 1} ${name}`, { query: Object.assign({}, r.query, { start: day, end: U().addDays(day, 1), granularity: "total", top_n: 8 }) }) },
      r.series.map((s, i) => { const v = Math.max(0, s.values_cents[b]); if (!v) return null; const part = el("i"); part.style.height = v / high * 100 + "%"; part.style.background = colour(i); return part; }));
    });
    box.replaceChildren(el("div", { class: "days", role: "group", "aria-label": `${name}, day by day` }, bars),
      el("div", { class: "days-axis", "aria-hidden": "true" }, Array.from({ length: count }, (_, n) => el("span", { text: n === 0 || (n + 1) % 5 === 0 ? String(n + 1) : "" }))),
      el("ul", { class: "days-key" }, r.series.map((s, i) => { const dot = el("i", { class: "swatch" }); dot.style.background = colour(i); return el("li", {}, dot, s.name); }), usual && at.size < count ? el("li", {}, el("i", { class: "swatch ghost" }), "Still to come, at this pace") : null));
  }

  // The shape of the month stands still while the amounts are read, so that nothing jumps.
  function waiting(holder) {
    holder.replaceChildren(el("div", { class: "glance-wait", role: "status", "aria-label": "Reading this month from your bill" }, el("span", { class: "glance-label", text: "This month" }), el("i"),
      el("div", { class: "days", "aria-hidden": "true" }, Array.from({ length: 31 }, () => el("span", { class: "day ahead" }, el("i"))))));
    holder.hidden = false;
  }

  // The first screen: this month against the same days of last month, before anyone asks.
  async function glance(holder, ask) {
    const ref = U().state.status && U().state.status.reference_date;
    if (!ref || !U().state.status.data_through) { holder.hidden = true; return; }
    const month = (iso, n) => { const d = new Date(iso.slice(0, 8) + "01T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() + n); return d.toISOString().slice(0, 10); };
    const early = +ref.slice(8) < 4;  // too few days to compare: show the last whole month
    const start = early ? month(ref, -1) : month(ref, 0), end = early ? month(ref, 0) : ref;
    const from = month(start, -1), limit = U().addDays(from, span(start, end));
    const query = { start, end, kind: "variance", metric: "unblended", granularity: "total", group_by: "service", filters: {}, top_n: 8, chart: "auto",
      compare_start: from, compare_end: early || limit > start ? start : limit, credits: "exclude" };
    waiting(holder);
    let r;
    try { r = (await U().api("/api/query", { method: "POST", body: { query } })).result; } catch (e) { holder.hidden = true; return; }
    holder.textContent = "";
    let total, days, items, change = null;
    if (r.status === "ok") {
      named(r);
      total = r.current; days = r.current.days; change = r;
      items = r.rows.filter(x => x.key !== "Other" && x.delta_cents !== 0).slice(0, 3).map(x => [x.name, signed(x), x.delta_cents > 0 ? "up" : "down", x.key]);
    } else {  // a new account has no earlier month yet
      try { r = named((await U().api("/api/query", { method: "POST", body: { query: Object.assign({}, query, { kind: "explore", compare_start: null, compare_end: null }) } })).result); } catch (e) { holder.hidden = true; return; }
      if (r.status !== "ok") { holder.hidden = true; return; }
      total = r; days = r.days_with_data;
      items = r.series.filter(x => x.key !== "Other").slice(0, 3).map(x => [x.name, x.total_display, "", x.key]);
    }
    const ahead = el("span", { class: "glance-sub" }), drawing = el("div", { class: "glance-month" }), dots = {};
    const strip = el("div", { class: "bill-strip", hidden: true });
    const name = MONTHS[+start.slice(5, 7) - 1];
    const moved = change ? cents(change.current.total) - cents(change.baseline.total) : 0;
    const open = (question, filters, asked) => ask(question, { query: Object.assign({}, query, { kind: "explore", compare_start: null, compare_end: null, granularity: "daily", filters, group_by: filters.service ? "usage_type" : "service" }), asked });
    holder.append(
      el("div", { class: "glance-top" },
        el("button", { class: "glance-main", type: "button", onclick: () => open(`${name} ${cloud()} cost`, {}, "change") },
          el("span", { class: "glance-label", text: early ? name : `${name} so far` }),
          el("span", { class: "glance-total", text: total.total_display }),
          el("span", { class: "glance-sub" }, change && change.delta_pct !== null ? el("b", { class: moved > 0 ? "up" : "down", text: `${moved > 0 ? "▲" : "▼"} ${abs(change.delta_pct)}%` }) : null,
            change ? ` vs ${billed(query.compare_start, query.compare_end, change.baseline)}` : `${days} days of data, before credits`),
          ahead),
        el("div", { class: "glance-movers" }, el("span", { class: "glance-label", text: change ? "Biggest changes" : "Largest services" }),
          items.length ? items.map(([n, v, cls, key]) => el("button", { class: "glance-mover", type: "button", onclick: () => open(change ? `Why did ${n} cost change?` : `${n} cost`, { service: [key] }, change ? "change" : null) },
            dots[key] = el("i", { class: "swatch" }), el("span", { text: n }), el("b", { class: cls, text: v }))) : el("span", { class: "glance-sub", text: "No service changed." }))),
      strip, drawing);
    billStrip(strip, ask, true);
    U().api("/api/query", { method: "POST", body: { query: Object.assign({}, query, { kind: "explore", compare_start: null, compare_end: null, granularity: "daily", top_n: 5 }) } }).then(x => {
      if (x.result.status !== "ok") return;
      const p = early ? null : pace(x.result);
      if (p) ahead.textContent = `About ${C().money(p.value, true)} by the end of the month`;
      daysOf(drawing, named(x.result), p, dots, ask);
    }, () => { /* the total is complete without it */ });
    holder.hidden = false;
  }

  // From usage to the bill: the steps that add up to the amount billed for one billing month, and for AWS the month's invoices.
  const INVOICE_SAYS = { match: "matches the bill", close: "close to the bill", differs: "differs from the bill", not_in_bill: "not in the bill export yet",
                         not_listed: "in the bill, but AWS lists no such invoice for this month", other_currency: "issued in another currency, so not compared", not_stated: "AWS states no amount" };
  const billState = { month: "", open: null, kept: {} };
  async function billStrip(holder, ask, fresh) {
    if (fresh) billState.kept = {};  // read again each time the glance is drawn; opening, closing and going back to a month read nothing
    let b = billState.kept[billState.month];
    if (!b) {
      try { b = await U().api("/api/bill" + (billState.month ? "?month=" + encodeURIComponent(billState.month) : "")); } catch (e) { holder.hidden = true; return; }  // a person limited to some accounts gets no strip
      billState.kept[billState.month] = b;
    }
    if (!b || b.status === "not_connected" || !b.month) { holder.hidden = true; return; }
    if (billState.open === null) billState.open = U().state.role !== "Engineering";  // engineers see one line until they open it
    const money = c => C().money(c), ok = b.status === "ok";
    const again = () => billStrip(holder, ask);
    const toggle = el("button", { class: "bill-toggle", type: "button", "aria-expanded": String(billState.open), onclick: () => { billState.open = !billState.open; again(); } },
      el("span", { class: "bill-title", text: "From usage to the bill" }),
      el("span", { class: "bill-brief", text: ok ? `${b.month.label}${b.month.so_far ? " so far" : ""}: billed ${money(b.billed.cents)}` : b.month.label }),
      el("span", { class: "bill-show", text: billState.open ? "Hide" : "Show" }));
    holder.replaceChildren(toggle);
    holder.hidden = false;
    if (!billState.open) return;
    holder.append(el("div", { class: "bill-months", role: "group", "aria-label": "Billing month" }, b.months.map(m =>
      el("button", { type: "button", class: m.key === b.month.key ? "active" : "", "aria-pressed": String(m.key === b.month.key), text: m.name, title: m.label, onclick: () => { billState.month = m.key; again(); } }))));
    if (!ok) { holder.append(el("div", { class: "notice neutral", text: b.reason || "The bill for this month could not be read." })); return; }
    const view = s => ask(`${s.label} in ${b.month.label}`, { query: { start: s.open.start, end: s.open.end, kind: "explore", metric: "unblended", granularity: "daily", group_by: "service",
      filters: { line_item_type: s.open.line_item_type }, top_n: 8, chart: "auto", compare_start: null, compare_end: null, credits: "include" } });
    const step = (s, first) => {
      const inner = [el("span", { class: "bill-name", text: s.label }), el("b", { class: "bill-amount", text: (first || s.cents < 0 ? "" : "+") + money(s.cents) })];
      return s.open ? el("button", { class: "bill-step", type: "button", title: `Open ${s.label.toLowerCase()} in Ask`, onclick: () => view(s) }, inner) : el("div", { class: "bill-step" }, inner);
    };
    holder.append(el("div", { class: "bill-steps" }, b.steps.map((s, i) => step(s, i === 0)),
      el("div", { class: "bill-step bill-total" }, el("span", { class: "bill-name", text: b.month.so_far ? "Billed so far" : "Billed" }), el("b", { class: "bill-amount", text: "= " + money(b.billed.cents) }))));
    // Every charge type: each step split by the export's own type, so each discount is named. A step that is one type of its own name adds nothing.
    const split = b.steps.filter(s => (s.parts || []).length > 1 || ((s.parts || []).length === 1 && s.parts[0].label !== s.label));
    if (split.length) holder.append(el("div", { class: "bill-kinds" }, el("span", { class: "glance-label", text: "Every charge type" }), split.map(s =>
      el("div", { class: "bill-kind-group", "data-step": s.key }, el("span", { class: "bill-kind-step", text: s.label }),
        s.parts.map(p => el("div", { class: "bill-kind", "data-kind": p.kind }, el("span", { class: "bill-name", text: p.label }), el("b", { class: "bill-amount", text: money(p.cents) })))))));
    if (b.cloud === "aws" && b.invoices) {
      const v = b.invoices, rows = [];
      if (v.check === "off") rows.push(el("div", { class: "bill-note", text: "Invoice check is off. " + v.reason }));
      else {
        (v.invoices || []).forEach(i => {
          const t = i.total, st = i.subtotal;
          const parts = [`Invoice ${i.id}`, i.kind ? i.kind.toLowerCase() : "", /^\d{4}-\d{2}-\d{2}$/.test(i.issued) ? `issued ${+i.issued.slice(8)} ${MONTHS[+i.issued.slice(5, 7) - 1]} ${i.issued.slice(0, 4)}` : ""].filter(Boolean).join(", ");
          const total = t.invoice_cents !== null && t.invoice_cents !== undefined ? `total ${money(t.invoice_cents)}` : (t.bill_cents !== null && t.bill_cents !== undefined ? `bill ${money(t.bill_cents)}` : "");
          const sub = st && st.invoice_cents !== null && st.invoice_cents !== undefined ? `Sub-total ${money(st.invoice_cents)}, charges in the bill ${money(st.bill_cents)}: ${INVOICE_SAYS[st.status]}${st.status === "close" ? " (AWS rounds each invoice line)" : ""}.` : "";
          rows.push(el("div", { class: "bill-invoice" + (i.status === "differs" || (st && st.status === "differs") ? " flag" : ""), "data-status": i.status },
            el("span", { class: "bill-name", text: parts }),
            el("b", { class: "bill-amount", text: total }),
            el("span", { class: "bill-says", text: `${INVOICE_SAYS[t.status] || t.status}${t.status === "close" || t.status === "differs" ? `: bill ${money(t.bill_cents)}` : ""}` }),
            sub ? el("span", { class: "bill-sub", text: sub }) : null));
        });
        if (!(v.invoices || []).length) rows.push(el("div", { class: "bill-note", text: "AWS has issued no invoice for this month yet." }));
      }
      if (b.not_invoiced && b.not_invoiced.cents !== 0) rows.push(el("div", { class: "bill-invoice", "data-status": "not_invoiced" }, el("span", { class: "bill-name", text: "Not invoiced yet" }), el("b", { class: "bill-amount", text: money(b.not_invoiced.cents) }),
        el("span", { class: "bill-says", text: "lines in the bill that carry no invoice number" })));
      holder.append(el("div", { class: "bill-invoices" }, el("span", { class: "glance-label", text: "Invoices" }), rows));
    }
    holder.append(U().how("How this is worked out", (b.how || []).join(" ")));
  }

  // Answers that are not a dashboard: what is missing and what to try.
  function explain(holder, plan, ask) {
    holder.append(el("div", { class: "notice neutral", "data-plan": plan.status }, el("div", { text: plan.message })));
    if (plan.suggestions && plan.suggestions.length) holder.append(el("div", { class: "followups" }, plan.suggestions.map(s =>
      el("button", { class: "followup", type: "button", text: s, onclick: () => ask(s) }))));
  }

  window.CostLensDashboard = { render, explain, glance, waiting, spike, shift, weekend, mover };
})();
