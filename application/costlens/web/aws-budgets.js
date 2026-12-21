/* AWS owns budget balances, alerts and forecasts. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const field = (label, control) => h("label", {}, label, control);
  const input = (label, value = "", extra = {}) => h("input", { "aria-label": label, value, ...extra });
  const select = (label, choices) => h("select", { "aria-label": label }, choices.map(([value, text]) => h("option", { value, text })));
  const split = value => value.split(",").map(v => v.trim()).filter(Boolean);
  const costMetrics = [["UnblendedCost", "Unblended cost"], ["AmortizedCost", "Amortized cost"],
    ["NetUnblendedCost", "Net unblended cost"], ["NetAmortizedCost", "Net amortized cost"], ["BlendedCost", "Blended cost"]];
  const spend = s => s ? new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(Number(s.Amount)) + (s.Unit === "PERCENTAGE" ? "%" : " " + s.Unit) : "Awaiting AWS data";
  function scopeFields() {
    const controls = ["SERVICE", "LINKED_ACCOUNT", "REGION", "USAGE_TYPE"].map((key, i) => ({
      key, label: ["AWS service names", "Linked account IDs", "Regions", "Usage type"][i],
      control: input(["AWS service names", "Linked account IDs", "Regions", "Usage type"][i], "", { placeholder: "Optional · comma separated" })
    }));
    return { view: h("details", { class: "aws-budget-scope" }, h("summary", { text: "Scope filters" }),
      h("div", { class: "aws-form-grid" }, controls.map(c => field(c.label, c.control)))),
      value: () => Object.fromEntries(controls.map(c => [c.key, split(c.control.value)])) };
  }
  function form(controls, label, save, success = "Saved in AWS.") {
    const message = h("p", { role: "status" });
    const button = h("button", { type: "submit", class: "btn primary", text: label });
    return h("form", { onsubmit: async e => {
      e.preventDefault(); button.disabled = true; message.textContent = "Working with AWS…";
      try { await save(); message.textContent = success; }
      catch (error) { message.textContent = error.message; }
      finally { button.disabled = false; }
    } }, controls, h("div", { class: "card-foot" }, button, message));
  }
  const post = (path, body) => U().api("/api/budgets/" + path, { method: "POST", body });
  async function refresh(page) { render(page, await U().api("/api/budgets")); }
  async function savedRefresh(page) {
    try { await refresh(page); U().toast("Saved in AWS"); }
    catch (e) { throw new Error("Saved in AWS, but refreshing failed. Reload to see the current settings. " + e.message); }
  }
  function advancedEditor(page, current, today) {
    return window.CostLensBudgetSettings.editor({ current, today, save: async data => {
      await post(current ? "settings" : "create", data); await savedRefresh(page);
    } });
  }
  function createForm(page) {
    const name = input("Budget name", "", { required: true, maxlength: 100 });
    const type = select("Budget type", [["COST", "Cost"], ["USAGE", "Usage"]]);
    const period = select("Budget period", [["MONTHLY", "Monthly"], ["QUARTERLY", "Quarterly"], ["ANNUALLY", "Annually"], ["DAILY", "Daily"]]);
    const amount = input("Budget limit", "", { type: "number", min: 0, step: "any", required: true });
    const unit = input("Usage unit", "USD", { required: true });
    const metric = select("Budget metric", [...costMetrics, ["UsageQuantity", "Usage quantity"]]);
    const scope = scopeFields();
    const units = field("Unit", unit);
    function updateType() {
      const usage = type.value === "USAGE";
      metric.value = usage ? "UsageQuantity" : "UnblendedCost";
      unit.value = usage ? "" : "USD";
      unit.readOnly = !usage;
      [...metric.options].forEach(o => { o.disabled = (o.value === "UsageQuantity") !== usage; });
      if (usage) scope.view.open = true;
    }
    type.addEventListener("change", updateType); updateType();
    return h("details", { class: "card aws-setup" }, h("summary", { text: "Create AWS budget" }),
      form([h("div", { class: "aws-form-grid" }, field("Name", name), field("Type", type), field("Period", period),
        field("Limit", amount), units, field("Metric", metric)), scope.view,
        h("p", { class: "aws-help", text: "Usage budgets require one usage type and its AWS unit, such as Hrs or GB." })], "Create budget",
      async () => { await post("create", { name: name.value, type: type.value, period: period.value, amount: amount.value,
        unit: unit.value, metric: metric.value, filters: scope.value() }); await refresh(page); U().toast("Budget created in AWS"); }));
  }
  function alertEditor(budgetName, reload, alert, budgetType) {
    const commitment = budgetType && !["COST", "USAGE"].includes(budgetType);
    const kind = select("Alert type", [["ACTUAL", "Actual"], ["FORECASTED", "Forecasted"]]);
    const comparison = select("Alert comparison", [["GREATER_THAN", "Greater than"], ["LESS_THAN", "Less than"], ["EQUAL_TO", "Equal to"]]);
    const threshold = input("Alert threshold", alert?.notification.Threshold ?? (commitment ? "90" : "80"), { type: "number", min: 0, step: "any", required: true });
    const thresholdType = select("Threshold unit", [["PERCENTAGE", "Percent of budget"], ["ABSOLUTE_VALUE", "Budget currency or usage unit"]]);
    if (alert) {
      kind.value = alert.notification.NotificationType; comparison.value = alert.notification.ComparisonOperator;
      thresholdType.value = alert.notification.ThresholdType;
    } else if (commitment) comparison.value = "LESS_THAN";
    if (commitment) kind.querySelector('[value="FORECASTED"]').disabled = true;
    const emails = input("Alert emails", "", { placeholder: "Comma-separated email addresses" });
    const sns = input("Alert SNS topic", "", { placeholder: "Optional SNS topic ARN" });
    return h("details", { class: "card aws-setup" }, h("summary", { text: alert ? "Edit threshold" : "Add budget alert" }),
      form(h("div", { class: "aws-form-grid" }, field("Alert on", kind), field("Comparison", comparison),
        field("Threshold", threshold), field("Threshold unit", thresholdType),
        alert ? null : [field("Email recipients", emails), field("SNS topic", sns)]),
      "Save alert", async () => {
        const notification = { NotificationType: kind.value, ComparisonOperator: comparison.value,
          Threshold: threshold.value, ThresholdType: thresholdType.value };
        const payload = { name: budgetName, action: alert ? "update" : "create", notification };
        if (alert) payload.old = alert.notification;
        else payload.subscribers = [...split(emails.value).map(Address => ({ Address, SubscriptionType: "EMAIL" })),
          ...(sns.value.trim() ? [{ Address: sns.value.trim(), SubscriptionType: "SNS" }] : [])];
        await post("alerts", payload); await reload();
      }));
  }
  function recipientEditor(budgetName, reload, alert) {
    const body = h("div", { class: "aws-recipient-list" });
    function row(old) {
      const type = select("Recipient type", [["EMAIL", "Email"], ["SNS", "SNS topic"]]);
      type.value = old?.SubscriptionType || "EMAIL";
      const address = input("Recipient address", old?.Address || "", { required: true });
      const payload = action => ({ name: budgetName, action, notification: alert.notification,
        revision: alert.revision, subscriber: { Address: address.value, SubscriptionType: type.value }, ...(old ? { old } : {}) });
      const editor = form(h("div", { class: "aws-form-grid" }, field("Type", type), field("Address", address)), old ? "Update recipient" : "Add recipient", async () => {
        await post("subscribers", payload(old ? "update" : "create")); await reload();
      });
      if (old) {
        const message = h("p", { role: "status" });
        editor.append(h("div", { class: "card-foot" }, h("button", { type: "button", class: "btn danger", text: "Remove recipient", onclick: async e => {
          if (!window.confirm("Remove " + old.Address + " from this AWS alert?")) return;
          e.target.disabled = true;
          try { await post("subscribers", { ...payload("delete"), subscriber: old }); await reload(); }
          catch (error) { message.textContent = error.message; }
          finally { e.target.disabled = false; }
        } }), message));
      }
      return editor;
    }
    body.append(...alert.subscribers.map(row), row());
    return h("details", { class: "aws-setup" }, h("summary", { text: "Manage recipients" }),
      h("p", { class: "aws-help", text: "Up to 10 emails and one SNS topic. AWS confirmation and SNS permissions apply." }), body);
  }
  function budgetCard(page, row, today, readOnly) {
    const b = row.budget;
    if (readOnly) {
      return h("article", { class: "card" }, h("div", { class: "card-head" }, h("div", {},
        h("div", { class: "card-title", text: b.BudgetName }), h("div", { class: "card-range", text: b.BudgetType + " · " + b.TimeUnit }))),
        h("div", { class: "kpis" }, U().kpi("Limit", spend(b.BudgetLimit), ""),
          U().kpi("Actual", spend(b.CalculatedSpend?.ActualSpend), "AWS Budgets"),
          U().kpi("Forecast", spend(b.CalculatedSpend?.ForecastedSpend), "AWS Budgets")),
        h("details", {}, h("summary", { text: "AWS budget scope and settings" }), h("pre", { text: JSON.stringify(b, null, 2) })));
    }
    const detail = h("div", { class: "aws-budget-detail" });
    const message = h("p", { role: "status" });
    const open = h("button", { class: "btn", text: "Manage budget" });
    const reload = async () => {
      open.disabled = true;
      try {
        const current = await U().api("/api/budgets/detail?name=" + encodeURIComponent(b.BudgetName));
        detail.replaceChildren();
        const budget = current.budget;
        if (["COST", "USAGE"].includes(budget.BudgetType) && !budget.AutoAdjustData && !budget.PlannedBudgetLimits) {
          const limit = input("New limit for " + b.BudgetName, budget.BudgetLimit?.Amount, { type: "number", min: 0, step: "any", required: true });
          detail.appendChild(form(h("div", { class: "aws-form-grid" }, field("Budget limit (" + budget.BudgetLimit.Unit + ")", limit)), "Update limit",
            async () => { await post("update", { name: b.BudgetName, amount: limit.value, revision: current.revision }); await refresh(page); }));
        }
        detail.appendChild(advancedEditor(page, current, today));
        detail.appendChild(h("details", {}, h("summary", { text: "AWS budget scope and settings" }),
          h("pre", { text: JSON.stringify(budget, null, 2) })));
        detail.appendChild(alertEditor(b.BudgetName, reload, null, budget.BudgetType));
        for (const a of current.alerts) {
          detail.appendChild(h("div", { class: "aws-monitor" },
            h("p", { text: a.notification.NotificationType + " · " + a.notification.ComparisonOperator.replaceAll("_", " ").toLowerCase() +
              " " + a.notification.Threshold + (a.notification.ThresholdType === "PERCENTAGE" ? "%" : " " + (budget.BudgetLimit?.Unit || "")) }),
            h("p", { text: a.subscribers.map(s => s.Address).join(", ") }),
            alertEditor(b.BudgetName, reload, a, budget.BudgetType),
            recipientEditor(b.BudgetName, reload, a),
            h("button", { class: "btn danger", text: "Remove alert", onclick: async () => {
              if (!window.confirm("Remove this AWS budget alert and its recipients?")) return;
              try { await post("alerts", { name: b.BudgetName, action: "delete", notification: a.notification }); await reload(); }
              catch (e) { message.textContent = e.message; }
            } })));
        }
        const confirmation = input("Confirm budget deletion", "", { placeholder: "Type the budget name", required: true });
        detail.appendChild(h("details", { class: "aws-budget-delete" }, h("summary", { text: "Delete budget" }),
          form([h("p", { text: "Deletes this budget and its AWS alerts. Enter the exact name to confirm." }), confirmation], "Delete from AWS", async () => {
            await U().api("/api/budgets/aws", { method: "DELETE", body: { name: b.BudgetName, confirmation: confirmation.value, revision: current.revision } });
            await refresh(page);
          })));
      } catch (e) { message.textContent = e.message; }
      finally { open.disabled = false; }
    };
    open.addEventListener("click", reload);
    return h("article", { class: "card" }, h("div", { class: "card-head" }, h("div", {},
      h("div", { class: "card-title", text: b.BudgetName }), h("div", { class: "card-range", text: b.BudgetType + " · " + b.TimeUnit }))),
      h("div", { class: "kpis" }, U().kpi("Limit", spend(b.BudgetLimit), ""),
        U().kpi("Actual", spend(b.CalculatedSpend?.ActualSpend), "AWS Budgets"),
        U().kpi("Forecast", spend(b.CalculatedSpend?.ForecastedSpend), "AWS Budgets")),
      h("div", { class: "card-foot" }, open, message), detail);
  }
  function awsForecast(today) {
    const metric = select("Forecast metric", [...costMetrics, ["UsageQuantity", "Usage quantity"]]);
    const granularity = select("Forecast granularity", [["MONTHLY", "Monthly"], ["DAILY", "Daily"]]);
    const next = new Date(today + "T00:00:00Z");
    next.setUTCMonth(next.getUTCMonth() + 1, 1);
    const end = input("Forecast end date", next.toISOString().slice(0, 10), { type: "date", required: true });
    const confidence = input("Prediction confidence", "80", { type: "number", min: 51, max: 99, required: true });
    const scope = scopeFields();
    const result = h("div", { "aria-live": "polite" });
    const editor = form([h("div", { class: "aws-form-grid" }, field("Metric", metric), field("Granularity", granularity),
      field("End date (exclusive)", end), field("Confidence (%)", confidence)), scope.view], "Get AWS forecast", async () => {
        const response = await post("forecast", { metric: metric.value, end: end.value, granularity: granularity.value,
          confidence: Number(confidence.value), filters: scope.value() });
        result.replaceChildren();
        if (response.status !== "ok") { result.appendChild(h("p", { class: "notice neutral", text: response.reason })); return; }
        result.append(h("div", { class: "card-head" }, h("div", {}, h("div", { class: "card-title", text: "AWS forecast · " + spend(response.Total) }),
          h("div", { class: "card-range", text: "From " + response.request.TimePeriod.Start + " to " + response.request.TimePeriod.End + " (exclusive)" }))),
          h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
            h("thead", {}, h("tr", {}, ["Period", "Mean", confidence.value + "% lower bound", confidence.value + "% upper bound"].map(text => h("th", { text })))),
            h("tbody", {}, response.ForecastResultsByTime.map(r => h("tr", {}, [r.TimePeriod.Start + " – " + r.TimePeriod.End,
              r.MeanValue, r.PredictionIntervalLowerBound, r.PredictionIntervalUpperBound].map((value, i) =>
                h("td", { text: i === 0 ? value : value == null ? "Unavailable" : spend({ Amount: value, Unit: response.Total.Unit }) }))))))));
      }, "AWS forecast request completed.");
    return h("div", { class: "card" }, h("p", { class: "aws-help", text: "Cost Explorer predicts future cost or usage from AWS history. Forecasts start today. Usage forecasts require one usage type." }), editor, result);
  }
  // CostLens's own forecast from the bill. AWS cannot forecast a business group, so this is worked out here and named as such.
  const NS = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs, text) => { const n = document.createElementNS(NS, tag); Object.entries(attrs || {}).forEach(([k, v]) => n.setAttribute(k, v)); if (text != null) n.textContent = text; return n; };
  const usd = cents => window.CostCharts.money(cents);
  const monthName = m => ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][+m.slice(5) - 1] + " " + m.slice(0, 4);
  const change = (now, before) => !before ? "" : `${now >= before ? "▲" : "▼"} ${Math.abs(Math.round((now - before) * 100 / before))}% against last month`;
  function forecastChart(whole, firstDay) {
    const past = whole.past.filter(p => p.month !== whole.months[0].month && (firstDay.slice(8) === "01" || p.month !== firstDay.slice(0, 7)));
    const bars = past.map(p => ({ month: p.month, actual: p.actual, expected: 0, low: p.actual, high: p.actual })).concat(whole.months);
    const W = 720, H = 260, left = 8, base = H - 34, top = 26, max = Math.max(1, ...bars.map(b => b.high || b.total || b.actual));
    const step = (W - left * 2) / bars.length, wide = Math.min(64, step * 0.62), y = v => base - (base - top) * v / max;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "fc-chart", role: "img", "aria-label": "Cost by month: past months, then the forecast with its likely range" });
    root.appendChild(svg("line", { x1: left, x2: W - left, y1: base, y2: base, class: "fc-axis" }));
    bars.forEach((b, i) => {
      const x = left + step * i + (step - wide) / 2, total = b.actual + b.expected;
      if (b.actual) root.appendChild(svg("rect", { x, y: y(b.actual), width: wide, height: base - y(b.actual), rx: 4, class: "fc-actual" }));
      if (b.expected) {
        root.appendChild(svg("rect", { x, y: y(total), width: wide, height: Math.max(0, y(b.actual) - y(total) - (b.actual ? 2 : 0)), rx: 4, class: "fc-expected" }));
        if (b.high > b.low) { const cx = x + wide / 2; root.append(svg("line", { x1: cx, x2: cx, y1: y(b.high), y2: y(b.low), class: "fc-range" }), svg("line", { x1: cx - 6, x2: cx + 6, y1: y(b.high), y2: y(b.high), class: "fc-range" }), svg("line", { x1: cx - 6, x2: cx + 6, y1: y(b.low), y2: y(b.low), class: "fc-range" })); }
      }
      root.append(svg("text", { x: x + wide / 2, y: Math.min(y(b.high || total), y(total)) - 7, class: "fc-value" }, usd(total)), svg("text", { x: x + wide / 2, y: base + 18, class: "fc-month" }, monthName(b.month) + (b.complete === false ? "*" : "")));
      const tip = svg("title", {}, b.expected ? `${monthName(b.month)}: ${usd(total)} expected, likely between ${usd(b.low)} and ${usd(b.high)}${b.actual ? `. ${usd(b.actual)} already billed` : ""}` : `${monthName(b.month)}: ${usd(b.actual)} billed`);
      const hit = svg("rect", { x: left + step * i, y: top - 20, width: step, height: base - top + 20, fill: "transparent" }); hit.appendChild(tip); root.appendChild(hit);
    });
    return h("div", { class: "fc-plot" }, root, h("div", { class: "fc-legend" }, h("span", {}, h("i", { class: "fc-key fc-actual" }), "Billed"), h("span", {}, h("i", { class: "fc-key fc-expected" }), "Expected"), h("span", {}, h("i", { class: "fc-key fc-range-key" }), "Likely range")));
  }
  function forecastView(today) {
    let asked = { group_by: "", metric: "amortized", months: 0, until: null }, turn = 0, shown = 5;
    const last = h("input", { type: "date", "aria-label": "Last day of the forecast", min: U().addDays(today, 1), max: U().addDays(today, 366) });
    const lastNote = h("small", { class: "date-pair-note", role: "status" });
    const custom = h("div", { class: "ctl ctl-dates", hidden: true }, h("div", { class: "date-pair" }, h("label", {}, h("span", { text: "Last day" }), last), lastNote));
    last.addEventListener("change", () => {
      const wrong = !last.value ? "" : last.value <= today ? "Choose a day after today." : last.value > U().addDays(today, 366) ? "Choose a day within the next 12 months." : "";
      lastNote.textContent = wrong;
      if (last.value && !wrong) { asked.until = last.value; load(); }
    });
    const out = h("div", { class: "fc-out", "aria-live": "polite" });
    const pick = (label, value, options, change) => {
      const id = "fc" + Math.random().toString(36).slice(2, 9);
      const s = h("select", { id, onchange: e => change(e.target.value) }, options.map(([v, t]) => h("option", { value: v, text: t })));
      s.value = value;
      return h("div", { class: "ctl" }, h("label", { for: id, text: label }), s);
    };
    const controls = h("div", { class: "controls fc-controls" },
      pick("Forecast for", "", [["", "Whole bill"]].concat(U().groupOptions(false).map(([v, t]) => [v, "By " + t.charAt(0).toLowerCase() + t.slice(1)])), v => { asked.group_by = v; shown = 5; load(); }),
      pick("Until the end of", "0", [["0", "This month"], ["1", "Next month"], ["3", "3 months on"], ["6", "6 months on"], ["12", "12 months on"], ["custom", "A date I choose…"]], v => {
        custom.hidden = v !== "custom";
        if (v === "custom") { asked.until = last.value || null; if (asked.until) load(); else last.focus(); } else { asked.until = null; asked.months = +v; load(); }
      }),
      custom,
      pick("Cost", "amortized", [["amortized", "Amortized"], ["unblended", "Unblended"]], v => { asked.metric = v; load(); }));
    const how = () => U().how("How this is worked out", "This is CostLens's estimate from your bill, not an AWS figure. AWS cannot forecast a business group, because the rules for groups live in CostLens.",
      "The usual day is the average of the last 14 days. Half of the change against the 14 days before is carried forward for 30 days and then held. Each weekday keeps its usual share, so quiet weekends stay quiet.",
      "The likely range comes from how far single days strayed from that pattern in the last 28 days. It gets wider the further ahead you look.",
      "Today and yesterday are left out because their bill is still filling up. A line with fewer than 14 days of history gets no figure. Charges that land once a month, such as upfront fees, are spread best by amortized cost.");
    function table(r) {
      const end = r.whole.months[r.whole.months.length - 1].month, name = l => l.key === "Other" ? "Everything else" : l.name;
      const sum = l => l.status === "ok" ? l.months.reduce((a, m) => a + m.total, 0) : null;
      const lines = r.lines.slice().sort((a, b) => (sum(b) || 0) - (sum(a) || 0));
      const last = l => (l.past.find(p => p.month === previous(r.whole.months[0].month)) || {}).actual || 0;
      const row = l => { const m = l.status === "ok" ? l.months[0] : null, final = l.status === "ok" ? l.months[l.months.length - 1] : null;
        return h("tr", {}, h("td", {}, h("b", { text: name(l) })), h("td", { class: "num", text: m ? usd(m.actual) : "–" }),
          h("td", { class: "num", text: m ? usd(m.total) : "Not enough history" }), h("td", { class: "num", text: m ? `${usd(m.low)} – ${usd(m.high)}` : "" }),
          r.whole.months.length > 1 ? h("td", { class: "num", text: final ? usd(final.total) : "" }) : null,
          h("td", { class: "num", text: last(l) ? usd(last(l)) : "–" }), h("td", { class: "num " + (m && last(l) ? (m.total > last(l) ? "up" : "down") : ""), text: m ? change(m.total, last(l)).replace(" against last month", "") : "" })); };
      const body = h("tbody", {}, lines.slice(0, shown).map(row));
      return h("div", { class: "fc-lines" }, h("h3", { text: `By ${String(r.group_label || "group").toLowerCase()}` }),
        h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, [r.group_label || "Group", "This month so far", `Expected for ${monthName(r.whole.months[0].month)}`, "Likely range", r.whole.months.length > 1 ? `Expected for ${monthName(end)}` : null, "Last month", "Change"].filter(Boolean).map((t, i) => h("th", { class: i ? "num" : "", text: t })))), body)),
        lines.length > shown ? h("button", { type: "button", class: "btn small", text: `Show all ${lines.length}`, onclick: () => { shown = lines.length; draw(r); } }) : null);
    }
    const previous = m => { const d = new Date(m + "-01T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() - 1); return d.toISOString().slice(0, 7); };
    function draw(r) {
      if (r.status === "no_data") return out.replaceChildren(h("p", { class: "notice neutral", text: r.reason }));
      if (r.whole.status !== "ok") return out.replaceChildren(h("p", { class: "notice neutral", text: `A forecast needs ${r.whole.needed} settled days of bill. There are ${r.whole.days} so far.` }), how());
      const now = r.whole.months[0], before = (r.whole.past.find(p => p.month === previous(now.month)) || {}).actual || 0, all = r.whole.months.reduce((a, m) => a + m.total, 0);
      out.replaceChildren(...[
        h("div", { class: "kpis" }, U().kpi(`Expected for ${monthName(now.month)}`, usd(now.total), `Likely between ${usd(now.low)} and ${usd(now.high)}`),
          U().kpi("Billed so far this month", usd(now.actual), `Through ${U().fmtDate(r.through)}`),
          U().kpi("Last month", before ? usd(before) : "Not in the bill", change(now.total, before)),
          r.whole.months.length > 1 ? U().kpi(`Expected through ${monthName(r.whole.months[r.whole.months.length - 1].month)}`, usd(all), `${r.whole.months.length} months, this one included`) : null),
        forecastChart(r.whole, r.first_day),
        r.whole.months.some(m => m.complete === false) ? h("p", { class: "muted fc-note", text: `* Only up to ${U().fmtDate(r.until)}, the last day you chose.` }) : null,
        r.lines.length ? table(r) : null,
        r.warnings && r.warnings.length ? h("p", { class: "muted fc-note", text: r.warnings.join(" ") }) : null, how()].filter(Boolean));  // replaceChildren would print a missing part as the word null
    }
    async function load() {
      const mine = ++turn;
      out.classList.add("loading");
      if (!out.firstChild) out.replaceChildren(h("p", { class: "muted", text: "Reading your bill…" }));
      let r;
      try { r = await U().api("/api/forecast", { method: "POST", body: Object.assign({ group_by: asked.group_by || null, metric: asked.metric }, asked.until ? { until: asked.until } : { months: asked.months }) }); }
      catch (e) { r = { status: "no_data", reason: e.message }; }
      if (mine !== turn) return;
      out.classList.remove("loading"); draw(r);
    }
    load();
    return h("div", { class: "fc" }, h("div", { class: "card" }, controls, out),
      h("details", { class: "fc-aws" }, h("summary", { text: "Ask AWS for its own forecast" }), awsForecast(today)));
  }
  function render(page, data) {
    const readOnly = data.read_only !== false;
    page.replaceChildren(h("div", { class: "page-head" }, h("h2", { text: "Budgets & forecasting" }),
      h("p", { class: "muted", text: "AWS Budgets and Cost Explorer · Account " + data.account })),
      h("p", { class: "notice neutral", text: "Live AWS billing data. Actual and forecasted amounts come directly from AWS." +
        (readOnly ? " Read-only: CostLens does not create, change or delete AWS Budgets." : "") }));
    const nav = h("div", { class: "gov-tabs", role: "tablist", "aria-label": "Budget views" });
    const body = h("div", { class: "stack" });
    function show(key) {
      [...nav.children].forEach(b => { b.classList.toggle("on", b.dataset.tab === key); b.setAttribute("aria-selected", String(b.dataset.tab === key)); });
      body.replaceChildren();
      if (key === "forecast") body.appendChild(forecastView(data.today));
      else {
        if (!readOnly) body.append(createForm(page), advancedEditor(page, null, data.today));
        body.append(...data.budgets.map(b => budgetCard(page, b, data.today, readOnly)));
        if (!data.budgets.length) body.appendChild(h("p", { class: "gov-empty", text: readOnly ? "No AWS budgets are configured in this account." : "No AWS budgets configured. Create your first budget above." }));
      }
    }
    for (const [key, label] of [["budgets", "Budgets"], ["forecast", "Forecasting"]]) nav.appendChild(h("button", {
      type: "button", role: "tab", dataset: { tab: key }, text: label, onclick: () => show(key) }));
    page.append(nav, body); show("budgets");
  }
  window.CostLensAWSBudgets = { render };
})();
