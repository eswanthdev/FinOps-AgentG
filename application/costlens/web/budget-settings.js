/* Structured controls for native AWS budget configuration. */
(function () {
  "use strict";
  const h = (...args) => window.CostLensUI.h(...args);
  const field = (label, control) => h("label", {}, label, control);
  const input = (label, value = "", attrs = {}) => h("input", { "aria-label": label, value, ...attrs });
  const select = (label, options, value) => {
    const node = h("select", { "aria-label": label }, options.map(([v, text]) => h("option", { value: v, text })));
    if (value != null) node.value = value;
    return node;
  };
  const lines = (label, values) => {
    const node = h("textarea", { "aria-label": label, rows: 3, placeholder: "One value per line" });
    node.value = (values || []).join("\n"); return node;
  };
  const values = node => node.value.split("\n").filter(v => v.length);
  const grid = (...children) => h("div", { class: "aws-form-grid" }, ...children);
  const help = text => h("p", { class: "aws-help", text });
  const dimensions = "SERVICE REGION LINKED_ACCOUNT USAGE_TYPE USAGE_TYPE_GROUP RECORD_TYPE AZ INSTANCE_TYPE LINKED_ACCOUNT_NAME OPERATION PURCHASE_TYPE SERVICE_CODE OPERATING_SYSTEM TENANCY SCOPE PLATFORM SUBSCRIPTION_ID LEGAL_ENTITY_NAME INVOICING_ENTITY DEPLOYMENT_OPTION DATABASE_ENGINE CACHE_ENGINE INSTANCE_TYPE_FAMILY BILLING_ENTITY RESERVATION_ID RESOURCE_ID RIGHTSIZING_TYPE SAVINGS_PLANS_TYPE SAVINGS_PLAN_ARN PAYMENT_OPTION RESERVATION_MODIFIED TAG_KEY COST_CATEGORY_NAME".split(" ");
  const labels = { SERVICE: "Service", REGION: "Region", LINKED_ACCOUNT: "Linked account", USAGE_TYPE: "Usage type", RECORD_TYPE: "Charge type" };
  function expressionEditor(initial = {}, depth = 0) {
    const selected = Object.keys(initial)[0] || "";
    const type = select("Filter rule", [["", "All spend (no filter)"], ["Dimensions", "Dimension"], ["Tags", "Tag"],
      ["CostCategories", "Cost category"], ["ProductAttributes", "Product attribute"], ["And", "Match all rules"],
      ["Or", "Match any rule"], ["Not", "Exclude matching rule"]], selected);
    const body = h("div", {});
    const view = h("div", { class: "aws-filter-rule" }, field("Rule", type), body);
    let read = () => ({});
    function draw(seed) {
      body.replaceChildren();
      const kind = type.value;
      if (!kind) { read = () => ({}); return; }
      if (["And", "Or", "Not"].includes(kind)) {
        const children = [];
        const list = h("div", {});
        function add(data) {
          if (depth >= 8) throw new Error("Use at most eight nested filter groups.");
          const child = expressionEditor(data, depth + 1);
          children.push(child);
          const row = h("div", {}, child.view);
          if (kind !== "Not") row.appendChild(h("button", { type: "button", class: "btn small", text: "Remove rule", onclick: () => {
            children.splice(children.indexOf(child), 1); row.remove();
          } }));
          list.appendChild(row);
        }
        (kind === "Not" ? [seed.Not || {}] : seed[kind] || [{}]).forEach(add);
        body.appendChild(list);
        if (kind !== "Not") body.appendChild(h("button", { type: "button", class: "btn small", text: "Add rule", disabled: depth >= 8, onclick: () => add({}) }));
        read = () => ({ [kind]: kind === "Not" ? children[0].value() : children.map(c => c.value()) });
        return;
      }
      const data = seed[kind] || {};
      const key = kind === "Dimensions" ? select("Filter dimension", dimensions.map(d => [d, labels[d] || d.toLowerCase().replaceAll("_", " ")]), data.Key || "SERVICE") : input("Filter key", data.Key || "");
      const match = select("Match option", [["", "AWS default"], ...["EQUALS", "ABSENT", "STARTS_WITH", "ENDS_WITH", "CONTAINS", "GREATER_THAN_OR_EQUAL", "CASE_SENSITIVE", "CASE_INSENSITIVE"].map(v => [v, v.toLowerCase().replaceAll("_", " ")])], data.MatchOptions?.[0] || "");
      const val = lines("Filter values", data.Values);
      body.appendChild(grid(field("Key", key), field("Match", match), field("Values (one per line)", val)));
      read = () => ({ [kind]: { Key: key.value, Values: values(val), ...(match.value ? { MatchOptions: [match.value] } : {}) } });
    }
    type.addEventListener("change", () => draw({})); draw(initial);
    return { view, value: () => read() };
  }
  function legacyEditor(initial) {
    const view = h("div", {}), rows = [];
    function add(key = "", val = []) {
      const k = input("Filter key", key), v = lines("Filter values", val);
      const row = { k, v };
      const node = grid(field("AWS filter key", k), field("Values (one per line)", v), h("button", { type: "button", class: "btn small", text: "Remove filter", onclick: () => { rows.splice(rows.indexOf(row), 1); node.remove(); } }));
      rows.push(row); view.insertBefore(node, addButton);
    }
    const addButton = h("button", { type: "button", class: "btn small", text: "Add filter", onclick: () => add() });
    view.appendChild(addButton); Object.entries(initial).forEach(([k, v]) => add(k, v));
    view.appendChild(help("Existing AWS filter keys are preserved. Examples: Service, Region, LinkedAccount, UsageType, TagKeyValue and CostCategory."));
    return { view, value: () => {
      const result = {};
      for (const r of rows) { if (r.k.value in result) throw new Error("Each filter key must be unique."); result[r.k.value] = values(r.v); }
      return { legacy: result };
    } };
  }
  function editor({ current, today, save }) {
    const b = current?.budget || {}, creating = !current;
    const title = creating ? "Create advanced budget" : "Advanced settings";
    const name = input("Advanced budget name", b.BudgetName || "", { required: true, maxlength: 100 });
    const type = select("Advanced budget type", [["COST", "Cost"], ["USAGE", "Usage"], ["RI_UTILIZATION", "Reservation utilization"], ["RI_COVERAGE", "Reservation coverage"], ["SAVINGS_PLANS_UTILIZATION", "Savings Plans utilization"], ["SAVINGS_PLANS_COVERAGE", "Savings Plans coverage"]], b.BudgetType || "COST");
    const period = select("Advanced budget period", [["DAILY", "Daily"], ["MONTHLY", "Monthly"], ["QUARTERLY", "Quarterly"], ["ANNUALLY", "Annually"], ["CUSTOM", "Custom dates"]], b.TimeUnit || "MONTHLY");
    const sections = [];
    function section(label, key, content, read) {
      const enabled = input("Change " + label.toLowerCase(), "", { type: "checkbox", checked: creating });
      const fields = h("fieldset", { disabled: !creating }, content);
      const node = h("section", { class: "aws-budget-section" }, h("label", { class: "aws-section-title" }, enabled, label), fields);
      enabled.addEventListener("change", () => { fields.disabled = !enabled.checked; });
      sections.push({ key, enabled, read });
      return { node, enabled, fields };
    }
    const start = input("Budget start date", b.TimePeriod?.Start?.slice(0, 10) || "", { type: "date" });
    const end = input("Budget end date", b.TimePeriod?.End?.startsWith("2087-06-15") ? "" : b.TimePeriod?.End?.slice(0, 10) || "", { type: "date" });
    const dates = section("Active dates", "dates", [grid(field("Start date (UTC)", start), field("End date (UTC)", end)), help("Leave dates blank for AWS defaults. AWS deletes an expired budget and its alerts after the end date.")], () => ({ start: start.value, end: end.value }));
    const mode = select("Budget limit method", [["FIXED", "Fixed"], ["PLANNED", "Planned by period"], ["HISTORICAL", "Auto-adjust from history"], ["FORECAST", "Auto-adjust from forecast"]], b.AutoAdjustData?.AutoAdjustType || (b.PlannedBudgetLimits ? "PLANNED" : "FIXED"));
    const amount = input("Advanced budget limit", b.BudgetLimit?.Amount || "", { type: "number", min: 0, step: "any" });
    const unit = input("Advanced usage unit", b.BudgetLimit?.Unit || "USD");
    const lookback = input("Historical periods", b.AutoAdjustData?.HistoricalOptions?.BudgetAdjustmentPeriod || 3, { type: "number", min: 1, max: 60 });
    const amountField = field("Limit", amount), unitField = field("Unit", unit), historyField = field("Historical periods", lookback);
    const planRows = h("div", { class: "aws-plan-grid" }), planControls = [];
    function generatePlan() {
      planRows.replaceChildren(); planControls.length = 0;
      const startValue = (dates.enabled.checked ? start.value : b.TimePeriod?.Start?.slice(0, 10)) || today;
      const endValue = (dates.enabled.checked ? end.value : b.TimePeriod?.End?.slice(0, 10)) || "2087-06-15";
      const d = new Date((startValue > today ? startValue : today) + "T00:00:00Z");
      d.setUTCDate(1);
      const step = period.value === "QUARTERLY" ? 3 : 1, count = step === 3 ? 4 : 12;
      if (step === 3) d.setUTCMonth(Math.floor(d.getUTCMonth() / 3) * 3);
      for (let i = 0; i < count; i++) {
        const date = d.toISOString().slice(0, 10);
        if (date >= endValue) break;
        const epoch = String(d.getTime() / 1000);
        const value = input("Limit for " + date, b.PlannedBudgetLimits?.[epoch]?.Amount ?? amount.value, { type: "number", min: 0, step: "any" });
        planControls.push({ start: date, control: value }); planRows.appendChild(field(date, value));
        d.setUTCMonth(d.getUTCMonth() + step);
      }
    }
    const planned = h("div", {}, help("Set each month or quarter. Regenerate the periods after changing the budget's period or active dates."),
      h("button", { type: "button", class: "btn small", text: "Generate planned periods", onclick: generatePlan }), planRows);
    const limit = section("Limit settings", "limit", [grid(field("Method", mode), unitField, amountField, historyField), planned,
      help("Coverage and utilization use a 100% base. Set the target percentage in an actual alert. AWS calculates auto-adjusted amounts and usage units from the scope, and notifies existing subscribers when amounts change.")], () => ({ mode: mode.value, amount: amount.value, unit: unit.value,
      ...(mode.value === "HISTORICAL" ? { lookback: Number(lookback.value) } : {}), ...(mode.value === "PLANNED" ? { periods: planControls.map(p => ({ start: p.start, amount: p.control.value })) } : {}) }));
    function updateLimit() {
      const commitment = !["COST", "USAGE"].includes(type.value);
      if (commitment) { mode.value = "FIXED"; amount.value = "100"; }
      mode.disabled = commitment; amount.readOnly = commitment;
      if (type.value !== "USAGE") unit.value = commitment ? "%" : "USD";
      else if (["USD", "%"].includes(unit.value)) unit.value = "";
      unit.readOnly = type.value !== "USAGE";
      amountField.hidden = mode.value !== "FIXED"; historyField.hidden = mode.value !== "HISTORICAL"; planned.hidden = mode.value !== "PLANNED";
      unitField.hidden = ["HISTORICAL", "FORECAST"].includes(mode.value);
      lookback.max = { DAILY: 60, MONTHLY: 12, QUARTERLY: 4, ANNUALLY: 1 }[period.value] || 1;
      [...mode.options].forEach(o => { o.disabled = (o.value === "PLANNED" && !["MONTHLY", "QUARTERLY"].includes(period.value)) || (["HISTORICAL", "FORECAST"].includes(o.value) && period.value === "CUSTOM"); });
      if (mode.value === "PLANNED" && !planControls.length) generatePlan();
    }
    mode.addEventListener("change", updateLimit); type.addEventListener("change", updateLimit); period.addEventListener("change", updateLimit); updateLimit();
    const legacy = "CostTypes" in b || "CostFilters" in b;
    let costRead;
    const costView = h("div", {});
    function updateCost() {
      costView.replaceChildren();
      if (legacy && type.value === "COST") {
      const flags = ["IncludeCredit", "IncludeDiscount", "IncludeOtherSubscription", "IncludeRecurring", "IncludeRefund", "IncludeSubscription", "IncludeSupport", "IncludeTax", "IncludeUpfront", "UseAmortized", "UseBlended"].map(key => {
        const control = input(key, "", { type: "checkbox", checked: b.CostTypes?.[key] ?? key.startsWith("Include") });
        return { key, control };
      });
      costView.appendChild(h("div", { class: "aws-cost-flags" }, flags.map(f => h("label", {}, f.control, f.key.replace(/([A-Z])/g, " $1").trim()))));
      costRead = () => ({ types: Object.fromEntries(flags.map(f => [f.key, f.control.checked])) });
      } else if (legacy) {
        costView.appendChild(help("AWS calculates usage or commitment metrics for this budget type. Cost inclusion options apply to cost budgets."));
        costRead = () => ({ types: {} });
      } else {
      const metric = select("Advanced budget metric", [["", "AWS default for coverage / utilization"], ["UnblendedCost", "Unblended cost"], ["AmortizedCost", "Amortized cost"], ["NetUnblendedCost", "Net unblended cost"], ["NetAmortizedCost", "Net amortized cost"], ["BlendedCost", "Blended cost"], ["UsageQuantity", "Usage quantity"], ["NormalizedUsageAmount", "Normalized usage"], ["Hours", "Hours"]], b.Metrics?.[0] || (type.value === "COST" ? "UnblendedCost" : type.value === "USAGE" ? "UsageQuantity" : ""));
      if (type.value !== b.BudgetType) metric.value = type.value === "COST" ? "UnblendedCost" : type.value === "USAGE" ? "UsageQuantity" : "";
      costView.append(grid(field("Measurement", metric)), help("Use a Charge type filter to include or exclude taxes, credits, refunds or fees."));
      costRead = () => ({ metric: metric.value });
      }
    }
    updateCost();
    const cost = section("Cost measurement", "cost", costView, () => costRead());
    type.addEventListener("change", () => {
      updateCost(); limit.enabled.checked = true; limit.fields.disabled = false;
      cost.enabled.checked = true; cost.fields.disabled = false;
    });
    const scopeEditor = legacy ? legacyEditor(b.CostFilters || {}) : expressionEditor(b.FilterExpression || {});
    const scope = section("Scope filters", "scope", scopeEditor.view, () => legacy ? scopeEditor.value() : { expression: scopeEditor.value() });
    const billingView = input("Billing view ARN", b.BillingViewArn || "");
    const billing = section("Billing view", "billing_view", [grid(field("Billing view ARN", billingView)), help("Optional billing view in this AWS account. Leave blank to use the primary view.")], () => billingView.value.trim());
    const message = h("p", { role: "status" });
    const button = h("button", { class: "btn primary", type: "submit", text: creating ? "Create advanced budget in AWS" : "Save advanced settings" });
    const form = h("form", { onsubmit: async e => {
      e.preventDefault(); button.disabled = true;
      try {
        const settings = {};
        if (creating || type.value !== b.BudgetType) settings.type = type.value;
        if (creating || period.value !== b.TimeUnit) settings.period = period.value;
        sections.filter(s => s.enabled.checked).forEach(s => { settings[s.key] = s.read(); });
        if (!Object.keys(settings).length) throw new Error("Select a section to change.");
        message.textContent = "Saving in AWS…";
        await save(creating ? { name: name.value, settings } : { name: b.BudgetName, revision: current.revision, settings });
        message.textContent = "Saved in AWS. Balances may take time to refresh.";
      } catch (e) { message.textContent = e.message; }
      finally { button.disabled = false; }
    } }, creating ? grid(field("Name", name)) : null, grid(field("Budget type", type), field("Period", period)),
      help(creating ? "Configure the sections below. AWS validates available metrics and filters for the chosen budget type." : "Select the sections you want to change. Other settings are preserved. AWS may reset calculated balances while refreshing the updated budget."),
      limit.node, dates.node, cost.node, scope.node, billing.node, h("div", { class: "card-foot" }, button, message));
    return h("details", { class: "card aws-setup aws-advanced-budget" }, h("summary", { text: title }), form);
  }
  window.CostLensBudgetSettings = { editor };
})();
