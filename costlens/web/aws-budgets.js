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
  function forecastView(today) {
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
