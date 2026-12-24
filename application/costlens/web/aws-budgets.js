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
  const CREDITS = [["exclude", "Before credits"], ["include", "After credits"]];
  function forecastView(today) {
    let asked = { group_by: "", metric: azure() ? "unblended" : "amortized", credits: "exclude", months: 0, until: null }, turn = 0, shown = 5;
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
      azure() ? null : pick("Cost", "amortized", [["amortized", "Amortized"], ["unblended", "Unblended"]], v => { asked.metric = v; load(); }),
      azure() && !gcp() ? null : pick("Credits", "exclude", CREDITS, v => { asked.credits = v; load(); }));
    const how = () => U().how("How this is worked out", gcp() ? "This is CostLens's estimate from the Cloud Billing export, in the bill's currency, not a Google figure. It covers business groups too, because their rules live in CostLens."
      : azure() ? "This is CostLens's estimate from the Azure cost export, in the bill's currency, not an Azure figure. It covers business groups too, because their rules live in CostLens."
      : "This is CostLens's estimate from your bill, not an AWS figure. AWS cannot forecast a business group, because the rules for groups live in CostLens.",
      "The usual day is the average of the last 14 days. Half of the change against the 14 days before is carried forward for 30 days and then held. Each weekday keeps its usual share, so quiet weekends stay quiet.",
      "The likely range comes from how far single days strayed from that pattern in the last 28 days. It gets wider the further ahead you look.",
      gcp() ? "Today and yesterday are left out because Google is still filling them in. A line with fewer than 14 days of history gets no figure."
        : azure() ? "Today and yesterday are left out because Azure is still filling them in. A line with fewer than 14 days of history gets no figure. Azure's cost export holds actual cost, so charges that land once a month count on the day they land."
        : "Today and yesterday are left out because their bill is still filling up. A line with fewer than 14 days of history gets no figure. Charges that land once a month, such as upfront fees, are spread best by amortized cost.",
      gcp() ? "Before credits is what your usage costs. After credits takes off Google's credits (free trial, sustained use, committed use), which can be zero while a free trial covers the bill."
        : azure() ? null : "Before credits is what your usage costs. After credits is what is left to pay once AWS credits are taken off, which is zero while credits cover the whole bill.");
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
    // The same method replayed on this bill's past months: what it said on the 10th and the 20th beside what the month cost.
    const record = h("div", { class: "fc-record", "aria-live": "polite" });
    let recordFor = "", replayAll = false;
    async function trackRecord() {
      const key = asked.metric + "/" + asked.credits;
      if (recordFor === key) return;
      recordFor = key; replayAll = false; record.replaceChildren();
      let a;
      try { a = await U().api("/api/forecast/accuracy", { method: "POST", body: { metric: asked.metric, credits: asked.credits } }); } catch (e) { return; }
      if (recordFor !== key) return;
      showRecord(a);
    }
    function showRecord(a) {
      const newest = a.samples ? a.samples.slice().reverse() : [];
      if (a.status !== "ok") return record.replaceChildren(h("p", { class: "muted fc-note", text: "There is not yet a whole past month in the bill to check this forecast against." }));
      const off = v => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + "%";
      record.replaceChildren(h("h3", { text: "How close this has been on your bill" }),
        h("div", { class: "kpis" }, a.cuts.map(c => U().kpi(`Estimate made on the ${c.day}th`, `Within ${c.typical_off_pct.toFixed(1)}%`,
          `On average over ${c.months} month${c.months === 1 ? "" : "s"}. The month ended inside the likely range ${c.inside} of ${c.months} times`))),
        h("details", { class: "fc-replay" }, h("summary", { text: "Month by month" }), h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
          h("thead", {}, h("tr", {}, ["Month", "Estimate made on", "Estimate", "Likely range", "Month ended at", "Off by"].map((t, i) => h("th", { class: i > 1 ? "num" : "", text: t })))),
          h("tbody", {}, newest.slice(0, replayAll ? newest.length : 6).map(s => h("tr", {}, h("td", { text: monthName(s.month) }), h("td", { text: `the ${s.day}th` }), h("td", { class: "num", text: usd(s.expected) }),
            h("td", { class: "num", text: `${usd(s.low)} – ${usd(s.high)}` }), h("td", { class: "num", text: usd(s.actual) }), h("td", { class: "num", text: off(s.off_pct) }))))),
          !replayAll && newest.length > 6 ? h("button", { type: "button", class: "btn small", text: `Show all ${newest.length}`, onclick: () => { replayAll = true; showRecord(a); record.querySelector("details").open = true; } }) : null)),
        h("p", { class: "muted fc-note", text: "This replays today's method on past months of the whole bill, using only what was known on that day. It is a record, not a promise." }));
    }
    // Changes decided in Optimize but not yet on the bill: what they would take off the forecast, from the day each is planned or done.
    function decidedNote(r) {
      const d = r.decided;
      if (!d || !d.count) return null;
      const today = r.first_day || new Date().toISOString().slice(0, 10);
      let off = 0;
      r.whole.months.forEach(m => {
        const start = m.month + "-01", end = new Date(Date.UTC(+m.month.slice(0, 4), +m.month.slice(5, 7), 0)).toISOString().slice(0, 10), days = +end.slice(8, 10);
        d.items.forEach(it => {
          const from = [start, today, it.on || today].sort().pop();
          if (from > end) return;
          off += (it.monthly_nanos / 1e7) * ((Date.parse(end) - Date.parse(from)) / 864e5 + 1) / days;
        });
      });
      const total = r.whole.months.reduce((a, m) => a + m.total, 0);
      return h("p", { class: "fc-decided" }, h("b", { text: "With decided changes: " }),
        `${usd(Math.max(0, Math.round(total - off)))} instead of ${usd(total)}${r.whole.months.length > 1 ? " over these months" : ""}. `,
        h("span", { class: "muted", text: `${d.count} change${d.count === 1 ? "" : "s"} decided in Optimize would take off about ${usd(Math.round(d.monthly_nanos / 1e7))} a month once made${d.unpriced ? `; ${d.unpriced} more have no estimate` : ""}.` }),
        h("button", { type: "button", class: "btn-ghost", text: "Open the savings logbook", onclick: () => U().showView("decisions") }));
    }
    function draw(r) {
      if (r.status === "no_data") return out.replaceChildren(h("p", { class: "notice neutral", text: r.reason }));
      if (r.whole.status !== "ok") return out.replaceChildren(h("p", { class: "notice neutral", text: `A forecast needs ${r.whole.needed} settled days of bill. There are ${r.whole.days} so far.` }), how());
      const now = r.whole.months[0], before = (r.whole.past.find(p => p.month === previous(now.month)) || {}).actual || 0, all = r.whole.months.reduce((a, m) => a + m.total, 0);
      out.replaceChildren(...[
        h("div", { class: "kpis" }, U().kpi(`Expected for ${monthName(now.month)}`, usd(now.total), `Likely between ${usd(now.low)} and ${usd(now.high)}`),
          U().kpi("Billed so far this month", usd(now.actual), `Through ${U().fmtDate(r.through)}`),
          U().kpi("Last month", before ? usd(before) : "Not in the bill", change(now.total, before)),
          r.whole.months.length > 1 ? U().kpi(`Expected through ${monthName(r.whole.months[r.whole.months.length - 1].month)}`, usd(all), `${r.whole.months.length} months, this one included`) : null),
        decidedNote(r),
        forecastChart(r.whole, r.first_day),
        r.whole.months.some(m => m.complete === false) ? h("p", { class: "muted fc-note", text: `* Only up to ${U().fmtDate(r.until)}, the last day you chose.` }) : null,
        r.lines.length ? table(r) : null,
        record,
        r.warnings && r.warnings.length ? h("p", { class: "muted fc-note", text: r.warnings.join(" ") }) : null, how()].filter(Boolean));  // replaceChildren would print a missing part as the word null
      trackRecord();
    }
    async function load() {
      const mine = ++turn;
      out.classList.add("loading");
      if (!out.firstChild) out.replaceChildren(h("p", { class: "muted", text: "Reading your bill…" }));
      let r;
      try { r = await U().api("/api/forecast", { method: "POST", body: Object.assign({ group_by: asked.group_by || null, metric: asked.metric, credits: asked.credits }, asked.until ? { until: asked.until } : { months: asked.months }) }); }
      catch (e) { r = { status: "no_data", reason: e.message }; }
      if (mine !== turn) return;
      out.classList.remove("loading"); draw(r);
    }
    load();
    return h("div", { class: "fc" }, h("div", { class: "card" }, controls, out),
      h("details", { class: "fc-aws" }, h("summary", { text: "Ask AWS for its own forecast" }), awsForecast(today)));
  }
  // Budgets kept in CostLens: any filter of the bill, business groups included. AWS cannot hold these, so CostLens checks them each hour.
  const STATE = { on_track: ["On track", "ok"], will_exceed: ["Expected to go over", "warn"], exceeded: ["Over the limit", "over"], no_data: ["No cost found yet", "none"] };
  // The Azure workspace keeps its budgets in CostLens too, on the Azure cost export: actual cost in the bill's currency, in Azure words.
  const azure = () => ["azure", "gcp"].includes((U().state || {}).cloud);  // a cloud other than AWS: the bill's currency, cost on its export
  const gcp = () => (U().state || {}).cloud === "gcp";  // Google Cloud has credits, so before or after credits can be chosen
  const GCP_DIMS = [["service", "Service"], ["account", "Project"], ["region", "Location"], ["usage_type", "SKU"], ["line_item_type", "Cost type"]];
  const AZURE_DIMS = [["service", "Service"], ["account", "Subscription"], ["region", "Location"], ["resource_group", "Resource group"], ["usage_type", "Meter"], ["line_item_type", "Charge type"]];
  const AWS_DIMS = [["service", "Service"], ["account", "Account"], ["region", "Region"], ["usage_type", "Usage type"], ["line_item_type", "Charge type"]];
  const DIMS = new Proxy([], { get: (_, key) => { const list = gcp() ? GCP_DIMS : azure() ? AZURE_DIMS : AWS_DIMS; const v = list[key]; return typeof v === "function" ? v.bind(list) : v; } });
  const currencyCode = () => azure() ? ((U().state.status || {}).currency || "INR") : "USD";
  const dimLabel = d => d.startsWith("vtag:") ? "Business group " + d.slice(5).replace(/_/g, " ") : d.startsWith("tag:") ? "Tag " + d.slice(4).replace(/^user[:_]/, "") : (DIMS.find(([k]) => k === d) || [d, d])[1];
  function dimValues(d) {
    const dims = U().state.dims || {};
    if (d.startsWith("vtag:")) return ((dims.virtual || {})[d.slice(5)] || []).map(v => [v, v]);
    if (d.startsWith("tag:")) return ((dims.tags || {})[d.slice(4)] || []).map(v => [v, v]);
    return (dims[d] || []).map(x => [x.value || x, x.label || x.value || x]);
  }
  const scopeText = f => Object.keys(f || {}).length ? Object.entries(f).map(([d, v]) => `${dimLabel(d)}: ${v.map(x => (dimValues(d).find(([k]) => k === x) || [x, x])[1]).join(", ")}`).join(" · ") : "Whole bill";
  function budgetForm(current, alertsReady, done, cancel) {
    const dims = U().state.dims || {};
    const all = DIMS.filter(([k]) => (dims[k] || []).length).concat(Object.keys(dims.tags || {}).map(k => ["tag:" + k, dimLabel("tag:" + k)]), Object.keys(dims.virtual || {}).map(k => ["vtag:" + k, dimLabel("vtag:" + k)]));
    let filters = JSON.parse(JSON.stringify((current && current.filters) || {})), levels = current ? current.alerts.map(a => ({ ...a })) : [{ percent: 80, on: "actual" }, { percent: 100, on: "forecast" }];
    const name = input("Budget name", current ? current.name : "", { required: true, maxlength: 100 });
    const period = select("Budget period", [["monthly", "Monthly"], ["quarterly", "Quarterly"], ["yearly", "Yearly"]]);
    const limit = input(azure() ? "Limit in " + currencyCode() : "Limit in US dollars", current ? (current.limit / 100).toFixed(2) : "", { type: "number", min: "0.01", step: "0.01", required: true });
    const metric = select("Cost type", gcp() ? [["unblended", "Cost on the billing export"]] : azure() ? [["unblended", "Actual cost"]] : [["amortized", "Amortized cost"], ["unblended", "Unblended cost"]]);
    const credits = select("Credits", CREDITS);
    if (current) { period.value = current.period; metric.value = current.metric; credits.value = current.credits || "exclude"; }
    const emails = h("textarea", { "aria-label": "Email addresses to alert, one per line", rows: 3, placeholder: "name@company.com" });
    emails.value = current ? current.emails.map(e => e.email).join("\n") : "";
    const chips = h("div", { class: "bg-chips" }), values = h("span", {}), levelBox = h("div", { class: "bg-levels" });
    const pickDim = select("Add a filter", [["", "Add a filter…"]].concat(all));
    function drawChips() {
      chips.replaceChildren(...Object.entries(filters).flatMap(([d, vals]) => vals.map(v => h("span", { class: "bg-chip" }, `${dimLabel(d)}: ${(dimValues(d).find(([k]) => k === v) || [v, v])[1]}`,
        h("button", { type: "button", "aria-label": `Remove ${v}`, text: "×", onclick: () => { filters[d] = filters[d].filter(x => x !== v); if (!filters[d].length) delete filters[d]; drawChips(); } })))));
      if (!Object.keys(filters).length) chips.appendChild(h("small", { text: "No filter: the budget covers the whole bill." }));
    }
    pickDim.addEventListener("change", () => {
      const d = pickDim.value;
      values.replaceChildren();
      if (!d) return;
      const pickValue = select(dimLabel(d), [["", "Choose…"]].concat(dimValues(d).filter(([k]) => !(filters[d] || []).includes(k))));
      pickValue.addEventListener("change", () => { if (pickValue.value) { filters[d] = (filters[d] || []).concat([pickValue.value]).slice(0, 50); drawChips(); pickDim.value = ""; values.replaceChildren(); } });
      values.appendChild(pickValue); pickValue.focus();
    });
    function drawLevels() {
      levelBox.replaceChildren(...[...levels.map((a, i) => {
        const pct = input("Alert at percent of the limit", String(a.percent), { type: "number", min: 1, max: 1000, step: 1 });
        const on = select("Alert on", [["actual", "of the limit is billed"], ["forecast", "of the limit is expected by the end of the period"]]);
        on.value = a.on;
        pct.addEventListener("change", () => { levels[i].percent = Math.round(Number(pct.value)) || 0; });
        on.addEventListener("change", () => { levels[i].on = on.value; });
        return h("div", { class: "bg-level" }, h("span", { text: "When" }), pct, h("span", { text: "%" }), on, h("button", { type: "button", class: "btn small", text: "Remove", onclick: () => { levels.splice(i, 1); drawLevels(); } }));
      }), levels.length < 10 ? h("button", { type: "button", class: "btn small", text: "Add an alert level", onclick: () => { levels.push({ percent: 100, on: "actual" }); drawLevels(); } }) : null].filter(Boolean));
    }
    drawChips(); drawLevels();
    const said = h("p", { role: "status", class: "bg-said" });
    const saveBtn = h("button", { type: "submit", class: "btn primary", text: current ? "Save budget" : "Create budget" });
    return h("form", { class: "card bg-form", onsubmit: async e => {
      e.preventDefault(); saveBtn.disabled = true; said.textContent = "Saving and reading the bill…";
      try {
        const r = await U().api("/api/cost-budgets", { method: "POST", body: { ...(current ? { id: current.id } : {}), name: name.value, period: period.value, limit: limit.value, metric: metric.value, credits: credits.value, filters,
          alerts: levels.map(a => ({ percent: a.percent, on: a.on })), emails: emails.value.split(/[\n,;]+/).map(x => x.trim()).filter(Boolean) } });
        await done(r.note || (current ? "Budget saved." : "Budget created."));
      } catch (error) { said.textContent = error.message; saveBtn.disabled = false; }
    } },
      h("h3", { text: current ? "Change budget" : "New budget" }),
      h("div", { class: "aws-form-grid" }, field("Name", name), field("Period", period), field(`Limit (${currencyCode()})`, limit), azure() ? null : field("Cost type", metric), azure() && !gcp() ? null : field("Credits", credits)),
      h("div", { class: "bg-block" }, h("b", { text: "What it covers" }), chips, h("div", { class: "bg-pick" }, pickDim, values)),
      h("div", { class: "bg-block" }, h("b", { text: "When to alert" }), levelBox),
      h("div", { class: "bg-block" }, h("b", { text: "Who to alert by email" }), emails,
        h("small", { text: alertsReady ? "One address per line. AWS sends each new address one confirmation email; alerts arrive only after the link in it is clicked." : "Email alerts are not switched on in this copy of CostLens yet. Levels are still checked and shown here." })),
      h("div", { class: "card-foot" }, saveBtn, h("button", { type: "button", class: "btn", text: "Cancel", onclick: cancel }), said));
  }
  const dayText = iso => U().fmtDate(iso).replace(/,? \d{4}$/, "");
  // One sentence for where a budget is heading: the day it passed or reaches the limit, or what may still be spent a day.
  function heading(m, short) {
    if (!m) return "";
    if (short) return m.reached ? `Passed it on ${dayText(m.reaches)}` : m.reaches ? `Reaches it on ${dayText(m.reaches)}` : m.room_a_day != null && m.state === "on_track" ? `${usd(m.room_a_day)} a day left` : "";
    const early = Math.round((new Date(m.period_end) - new Date(m.reaches || m.period_end)) / 864e5);
    if (m.reached) return `Passed the limit on ${dayText(m.reaches)}`;
    if (m.reaches) return `Reaches the limit on ${dayText(m.reaches)}` + (early > 0 ? `, ${early} day${early === 1 ? "" : "s"} before the period ends` : ", on the last day");
    if (m.room_a_day != null && m.state === "on_track") return `${usd(m.room_a_day)} a day keeps it within the limit`;
    return "";
  }
  // The period as a picture: billed so far, the expected path to the last day, the limit and the day they meet.
  function periodChart(m) {
    const start = new Date(m.period_start + "T00:00:00Z"), n = Math.round((new Date(m.period_end + "T00:00:00Z") - start) / 864e5) + 1;
    if (!m.billed || !m.billed.length || n < 2) return null;
    const W = 720, H = 210, left = 10, right = 158, base = H - 30, top = 22, from = m.path_from ? Math.round((new Date(m.path_from + "T00:00:00Z") - start) / 864e5) : null;
    const max = Math.max(m.limit, m.high || 0, m.actual, 1) * 1.12, x = i => left + (W - left - right) * i / (n - 1), y = v => base - (base - top) * v / max;
    const iso = i => new Date(start.getTime() + i * 864e5).toISOString().slice(0, 10), pts = list => list.map(([i, v]) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "bg-chart", role: "img", "aria-label": `Billed ${usd(m.actual)} of a ${usd(m.limit)} limit${m.expected != null ? `, expected to end at ${usd(m.expected)}` : ""}. ${heading(m)}` });
    root.append(svg("line", { x1: left, x2: W - right, y1: base, y2: base, class: "fc-axis" }),
      svg("line", { x1: left, x2: W - right, y1: y(m.limit), y2: y(m.limit), class: "bg-c-limit" }), svg("text", { x: W - right + 6, y: y(m.limit) + 4, class: "bg-c-label" }, "Limit " + usd(m.limit)));
    const billed = m.billed.map((v, i) => [i, v]);
    root.appendChild(svg("polyline", { points: pts(billed), class: "bg-c-billed" }));
    if (from != null && m.path.length) {
      const before = from > 0 && from - 1 < m.billed.length ? [[from - 1, m.billed[from - 1]]] : [];
      root.appendChild(svg("polyline", { points: pts(before.concat(m.path.map((v, i) => [from + i, v]))), class: "bg-c-path" }));
      if (m.high > m.low) root.append(svg("line", { x1: x(n - 1), x2: x(n - 1), y1: y(m.high), y2: y(m.low), class: "fc-range" }));
      root.appendChild(svg("text", { x: W - right + 6, y: Math.min(base - 4, Math.abs(y(m.expected) - y(m.limit)) < 14 ? y(m.limit) + (m.expected >= m.limit ? -10 : 18) : y(m.expected) + 4), class: "bg-c-label" }, "Expected " + usd(m.expected)));
    }
    if (m.reaches) { const i = Math.round((new Date(m.reaches + "T00:00:00Z") - start) / 864e5);
      root.append(svg("line", { x1: x(i), x2: x(i), y1: top - 6, y2: base, class: "bg-c-day" }), svg("text", { x: Math.min(W - right - 30, Math.max(left + 30, x(i))), y: top - 10, class: "bg-c-daytext" }, dayText(m.reaches))); }
    const last = m.billed.length - 1;
    root.append(svg("circle", { cx: x(last), cy: y(m.billed[last]), r: 4, class: "bg-c-dot" }),
      svg("text", { x: left, y: base + 18, class: "bg-c-tick", "text-anchor": "start" }, dayText(m.period_start)), svg("text", { x: W - right, y: base + 18, class: "bg-c-tick", "text-anchor": "end" }, dayText(m.period_end)));
    for (let i = 0; i < n; i++) {  // one strip a day, so hovering anywhere names that day
      const v = i < m.billed.length ? m.billed[i] : from != null && i - from >= 0 && i - from < m.path.length ? m.path[i - from] : null;
      if (v == null) continue;
      const hit = svg("rect", { x: x(i) - (W - left - right) / (n - 1) / 2, y: top - 6, width: (W - left - right) / (n - 1), height: base - top + 6, fill: "transparent" });
      hit.appendChild(svg("title", {}, `${dayText(iso(i))}: ${usd(v)} ${i < m.billed.length ? "billed so far" : "expected by then"}`)); root.appendChild(hit);
    }
    return h("div", { class: "bg-plot" }, root, h("div", { class: "fc-legend" }, h("span", {}, h("i", { class: "fc-key bg-k-billed" }), "Billed so far"),
      from != null && m.path.length ? h("span", {}, h("i", { class: "fc-key bg-k-path" }), "Expected") : null, h("span", {}, h("i", { class: "fc-key bg-k-limit" }), "Limit")));
  }
  // Limits proposed from the bill: tick the ones to keep and they are created together.
  function suggestBudgets(alertsReady, done, cancel) {
    const out = h("div", { "aria-live": "polite" }), said = h("p", { role: "status", class: "bg-said" });
    const split = select("Suggest budgets for", [["", "The whole bill"]].concat(U().groupOptions(false).map(([v, t]) => [v, "Each " + t.charAt(0).toLowerCase() + t.slice(1)])));
    const emails = h("textarea", { "aria-label": "Email addresses to alert, one per line", rows: 2, placeholder: "name@company.com" });
    const make = h("button", { type: "button", class: "btn primary", text: "Create budgets", disabled: true });
    let found = null, picked = new Set(), limits = {}, shown = 5, turn = 0;
    function draw() {
      if (!found) return;
      const open = found.lines.filter(l => !l.has);
      make.disabled = !picked.size; make.textContent = picked.size ? `Create ${picked.size} budget${picked.size === 1 ? "" : "s"}` : "Create budgets";
      if (!found.lines.length) return out.replaceChildren(h("p", { class: "gov-empty", text: "The bill has no cost for this choice in the last three months." }));
      out.replaceChildren(...[h("div", { class: "tbl-wrap" }, h("table", { class: "tbl bg-table" },
        h("thead", {}, h("tr", {}, ["", found.group_by ? dimLabel(found.group_by) : "Budget", "Usual month", "Expected this month", "Suggested monthly limit"].map((t, i) => h("th", { class: i > 1 ? "num" : "", text: t })))),
        h("tbody", {}, found.lines.slice(0, shown).map(l => {
          const box = h("input", { type: "checkbox", "aria-label": "Create a budget for " + l.name, disabled: l.has, onchange: e => { e.target.checked ? picked.add(l.key) : picked.delete(l.key); draw(); } }); box.checked = picked.has(l.key);
          const limit = h("input", { type: "number", min: "1", step: "1", class: "bg-sug-limit", "aria-label": (azure() ? `Monthly limit in ${currencyCode()} for ` : "Monthly limit in US dollars for ") + l.name, disabled: l.has, onchange: e => { limits[l.key] = e.target.value; } });
          limit.value = limits[l.key] != null ? limits[l.key] : String(l.suggested / 100);
          return h("tr", {}, h("td", {}, box), h("td", {}, h("b", { text: l.name }), l.has ? h("small", { text: "Already has a monthly budget" }) : null),
            h("td", { class: "num" }, l.usual != null ? usd(l.usual) : "–", l.past.length ? h("small", { text: `Average of ${l.past.length} month${l.past.length === 1 ? "" : "s"}` }) : null),
            h("td", { class: "num", text: l.expected != null ? usd(l.expected) : "Not enough history" }), h("td", { class: "num" }, limit));
        })))),
        found.lines.length > shown ? h("button", { type: "button", class: "btn small", text: `Show all ${found.lines.length}`, onclick: () => { shown = found.lines.length; draw(); } }) : null,
        open.length > 1 ? h("button", { type: "button", class: "btn small", text: picked.size === open.length ? "Untick all" : "Tick all", onclick: () => { picked = picked.size === open.length ? new Set() : new Set(open.map(l => l.key)); draw(); } }) : null].filter(Boolean));
    }
    async function load() {
      const mine = ++turn; found = null; picked = new Set(); limits = {}; shown = 5; make.disabled = true;
      out.replaceChildren(h("p", { class: "muted", text: "Reading the last three months of your bill…" }));
      try { const r = await U().api("/api/cost-budgets/suggest", { method: "POST", body: { group_by: split.value || null } }); if (mine !== turn) return; found = r; if (!r.group_by) r.lines.filter(l => !l.has).forEach(l => picked.add(l.key)); draw(); }
      catch (e) { if (mine === turn) out.replaceChildren(h("p", { class: "notice error", role: "alert", text: e.message })); }
    }
    split.addEventListener("change", load);
    make.addEventListener("click", async () => {
      const lines = found.lines.filter(l => picked.has(l.key)), to = emails.value.split(/[\n,;]+/).map(x => x.trim()).filter(Boolean);
      make.disabled = true; let made = 0;
      for (const l of lines) {
        said.textContent = `Creating ${made + 1} of ${lines.length}: ${l.name}…`;
        try { await U().api("/api/cost-budgets", { method: "POST", body: { name: (l.name + " monthly").slice(0, 100), period: "monthly", limit: limits[l.key] != null ? limits[l.key] : String(l.suggested / 100), metric: azure() ? "unblended" : "amortized", credits: "exclude",
          filters: l.filters, alerts: [{ percent: 80, on: "actual" }, { percent: 100, on: "forecast" }], emails: to } }); made++; }
        catch (e) { said.textContent = `${l.name}: ${e.message}`; make.disabled = false; if (made) picked = new Set(lines.slice(made).map(x => x.key)); return; }
      }
      done(`${made} budget${made === 1 ? "" : "s"} created, each alerting at 80% billed and 100% expected.`);
    });
    load();
    return h("div", { class: "card bg-form" }, h("h3", { text: "Suggested budgets" }),
      h("div", { class: "aws-form-grid" }, field("Suggest for", split)), out,
      h("div", { class: "bg-block" }, h("b", { text: "Who to alert by email" }), emails, h("small", { text: alertsReady ? "One address per line. AWS sends each new address one confirmation email." : "Email alerts are not switched on for this site yet; the budgets are still checked every hour." })),
      said, h("div", { class: "bg-acts" }, make, h("button", { type: "button", class: "btn", text: "Cancel", onclick: cancel })),
      U().how("How a limit is suggested", "CostLens takes the average of the last three whole months and what this month is expected to end at, uses the higher of the two, adds a tenth and rounds up.",
        gcp() ? "Cost is the cost on the Cloud Billing export before credits, in the bill's currency. Change any limit before you create the budget, or change it afterwards."
          : azure() ? "Cost is the actual cost on the Azure cost export, in the bill's currency. Change any limit before you create the budget, or change it afterwards."
          : "Cost is amortized and before credits. Change any limit before you create the budget, or change it afterwards.", "A line that already has a monthly budget is shown and cannot be ticked. What is left over after the largest twelve lines has no suggestion, because no filter can name it."));
  }
  function costBudgets() {
    const box = h("section", { class: "bg", "aria-label": "CostLens budgets" });
    let state, editing = null, shown = 5, open = null, said = "", suggesting = false;
    async function load(message) { state = await U().api("/api/cost-budgets"); editing = null; suggesting = false; said = message || ""; draw(); }
    const bar = b => {
      const m = b.measured, top = Math.max(m.limit, m.high || 0, m.actual, 1) * 1.05, pc = v => Math.min(100, v * 100 / top) + "%";
      const fill = h("i", { class: "bg-fill " + STATE[m.state][1] }); fill.style.width = pc(m.actual);
      const mark = h("i", { class: "bg-limit", title: "Limit " + usd(m.limit) }); mark.style.left = pc(m.limit);
      const exp = m.expected != null ? h("i", { class: "bg-exp", title: "Expected " + usd(m.expected) }) : null; if (exp) exp.style.left = pc(m.expected);
      return h("div", { class: "bg-bar", role: "img", "aria-label": `${usd(m.actual)} billed of a ${usd(m.limit)} limit${m.expected != null ? `, ${usd(m.expected)} expected` : ""}` }, fill, exp, mark);
    };
    function detail(b) {
      const m = b.measured, movers = (m && m.drivers) || [];
      return h("tr", { class: "bg-detail" }, h("td", { colspan: 7 },
        m && heading(m) ? h("p", { class: "bg-heading", text: heading(m) + "." }) : null,
        m ? periodChart(m) : null,
        movers.length ? h("div", { class: "bg-movers" }, h("b", { text: `What grew most in the last ${movers[0].days} days` }),
          h("ul", {}, movers.map(v => h("li", {}, h("span", { text: v.name }), h("span", { class: "num", text: `${usd(v.now)}, up ${usd(v.more)} on the ${v.days} days before` }))))) : null,
        h("p", {}, h("b", { text: "Alert levels: " }), b.alerts.length ? b.alerts.map(a => `${a.percent}% ${a.on === "actual" ? "billed" : "expected"}`).join(", ") : "none"),
        state.can_edit ? h("p", {}, h("b", { text: "Email: " }), b.emails.length ? b.emails.map(e => `${e.email} (${e.state === "confirmed" ? "confirmed" : e.state === "off" ? "alerts not switched on" : "waiting for the confirmation click"})`).join(", ") : "nobody") : null,
        h("p", {}, h("b", { text: "Alerts told: " }), b.told.length ? b.told.map(t => `${U().fmtDate(t.told_at)}: ${t.percent}% ${t.on === "actual" ? "billed" : "expected"} at ${usd(t.value)}, sent to ${t.sent_to}`).join("; ") : "none yet"),
        b.measured ? h("p", { class: "muted", text: `Period ${U().fmtDate(b.measured.period_start)} to ${U().fmtDate(b.measured.period_end)}. Checked ${U().fmtTs ? U().fmtTs(b.measured_at) : b.measured_at}. Expected cost is CostLens's estimate from the bill.` }) : null,
        state.can_edit ? h("div", { class: "bg-acts" }, h("button", { type: "button", class: "btn small", text: "Change", onclick: () => { editing = b; draw(); } }),
          h("button", { type: "button", class: "btn small danger", text: "Remove", onclick: async () => { if (!window.confirm(`Remove the budget ${b.name}? Its alert history goes with it.`)) return; try { await U().api("/api/cost-budgets/delete", { method: "POST", body: { id: b.id } }); await load("Budget removed."); } catch (e) { said = e.message; draw(); } } })) : null));
    }
    function row(b) {
      const m = b.measured, st = m ? STATE[m.state] : ["Being checked", "none"];
      const main = h("tr", { class: "bg-row" },
        h("td", {}, h("button", { type: "button", class: "bg-name", "aria-expanded": String(open === b.id), text: b.name, onclick: () => { open = open === b.id ? null : b.id; draw(); } }), h("small", { text: scopeText(b.filters) })),
        h("td", { text: b.period.charAt(0).toUpperCase() + b.period.slice(1) }), h("td", { class: "num", text: usd(b.limit) }),
        h("td", { class: "num" }, m ? usd(m.actual) : "–", m ? h("small", { text: Math.round(m.actual * 100 / m.limit) + "% of the limit" }) : null),
        h("td", { class: "bg-barcell" }, m ? bar(b) : null),
        h("td", { class: "num" }, m && m.expected != null ? usd(m.expected) : "–", m && m.expected != null ? h("small", { text: Math.round(m.expected * 100 / m.limit) + "% of the limit" }) : m ? h("small", { text: "Not enough history" }) : null),
        h("td", {}, h("span", { class: "bg-state " + st[1], text: st[0] }), m && heading(m, true) ? h("small", { text: heading(m, true) }) : null));
      return open === b.id ? [main, detail(b)] : [main];
    }
    function draw() {
      const list = state.budgets, over = list.filter(b => b.measured && b.measured.state === "exceeded").length, will = list.filter(b => b.measured && b.measured.state === "will_exceed").length;
      box.replaceChildren(...[
        h("div", { class: "bg-head" }, h("div", { class: "kpis" }, U().kpi("Budgets", String(list.length), "Checked every hour against the bill"), U().kpi("Over the limit", String(over), over ? "Billed cost passed the limit" : ""), U().kpi("Expected to go over", String(will), will ? "By the end of the period" : "")),
          state.can_edit && !editing && !suggesting ? h("div", { class: "bg-acts" }, h("button", { type: "button", class: "btn", text: "Suggest budgets", onclick: () => { suggesting = true; draw(); } }),
            h("button", { type: "button", class: "btn primary", text: "Create budget", onclick: () => { editing = {}; draw(); } })) : null),
        said ? h("p", { class: "notice neutral", role: "status", text: said }) : null,
        editing ? budgetForm(editing.id ? editing : null, state.alerts_ready, load, () => { editing = null; draw(); }) : null,
        suggesting ? suggestBudgets(state.alerts_ready, load, () => { suggesting = false; draw(); }) : null,
        list.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl bg-table" }, h("thead", {}, h("tr", {}, ["Budget", "Period", "Limit", "Billed so far", "", "Expected", "State"].map((t, i) => h("th", { class: [2, 3, 5].includes(i) ? "num" : "", text: t })))),
          h("tbody", {}, list.slice(0, shown).flatMap(row)))) : h("p", { class: "gov-empty", text: state.can_edit ? "No budgets yet. Let CostLens suggest limits from your bill, or create one for the whole bill, a service, a usage type or a business group." : "No budgets yet." }),
        list.length > shown ? h("button", { type: "button", class: "btn small", text: `Show all ${list.length}`, onclick: () => { shown = list.length; draw(); } }) : null,
        U().how("How budgets work here", gcp() ? "These budgets are kept in CostLens and read the Cloud Billing export, so they can cover anything it can be split by: a service, a SKU, a project, a location, a label or a business group. Nothing is written to Google Cloud."
          : azure() ? "These budgets are kept in CostLens and read the Azure cost export, so they can cover anything it can be split by: a service, a meter, a subscription, a location, a resource group, a tag or a business group. Nothing is written to Azure."
          : "These budgets are kept in CostLens, so they can cover anything the bill can be split by: a service, a usage type, an account, a Region, a tag or a business group. AWS Budgets cannot see business groups.",
          "Every hour CostLens reads the bill for each budget. Billed so far is the cost in the current period. Expected is CostLens's estimate for the end of the period, from the last weeks of the bill.",
          "Open a budget to see the period as a picture, the day billed or expected cost meets the limit, and what grew most inside it when it is heading over.",
          "Each alert level is told once in each period, by email to the addresses on the budget. An address gets alerts only after its owner clicked the confirmation link AWS sent.")].filter(Boolean));
    }
    box.appendChild(h("p", { class: "muted", text: "Reading budgets…" }));
    load().catch(e => box.replaceChildren(h("p", { class: "notice error", role: "alert", text: e.message })));
    return box;
  }
  function render(page, data) {
    const readOnly = data.read_only !== false;
    if (data.source === "costlens_azure" || data.source === "costlens_gcp") {  // CostLens's budgets and forecast only; AWS Budgets is never shown or read here
      const g = data.source === "costlens_gcp", where = g ? "Cloud Billing export" : "Azure cost export";
      page.replaceChildren(h("div", { class: "page-head" }, h("h2", { text: "Budgets & forecasting" }), h("p", { class: "muted", text: where })),
        h("p", { class: "notice neutral", text: `Budgets kept in CostLens are checked against your ${where} every hour, in the bill's currency. Nothing is written to ${g ? "Google Cloud" : "Azure"}.` }));
      const nav = h("div", { class: "gov-tabs", role: "tablist", "aria-label": "Budget views" });
      const body = h("div", { class: "stack" });
      const show = key => {
        [...nav.children].forEach(b => { b.classList.toggle("on", b.dataset.tab === key); b.setAttribute("aria-selected", String(b.dataset.tab === key)); });
        body.replaceChildren(key === "forecast" ? forecastView(data.today) : costBudgets());
      };
      for (const [key, label] of [["budgets", "Budgets"], ["forecast", "Forecasting"]]) nav.appendChild(h("button", { type: "button", role: "tab", dataset: { tab: key }, text: label, onclick: () => show(key) }));
      page.append(nav, body); show("budgets");
      return;
    }
    page.replaceChildren(h("div", { class: "page-head" }, h("h2", { text: "Budgets & forecasting" }),
      h("p", { class: "muted", text: "Account " + data.account })),
      h("p", { class: "notice neutral", text: "Budgets kept in CostLens are checked against your bill every hour. Budgets in AWS Budgets are shown below them with AWS's own figures." +
        (readOnly ? " CostLens does not create, change or delete budgets in AWS." : "") }));
    const nav = h("div", { class: "gov-tabs", role: "tablist", "aria-label": "Budget views" });
    const body = h("div", { class: "stack" });
    function show(key) {
      [...nav.children].forEach(b => { b.classList.toggle("on", b.dataset.tab === key); b.setAttribute("aria-selected", String(b.dataset.tab === key)); });
      body.replaceChildren();
      if (key === "forecast") body.appendChild(forecastView(data.today));
      else {
        body.append(costBudgets(), h("h3", { class: "bg-aws-title", text: "Budgets in AWS Budgets" }));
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
