/* Native AWS Cost Anomaly Detection settings and results. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const state = { days: "30", tab: "findings" };
  const money = value => value == null ? "Unavailable" : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value);
  const input = (label, value = "", attrs = {}) => h("input", { "aria-label": label, value, ...attrs });
  const select = (label, entries) => h("select", { "aria-label": label },
    entries.map(([value, text]) => h("option", { value, text })));
  const field = (label, control) => h("label", {}, label, control);
  const empty = text => h("p", { class: "gov-empty", text });
  const split = value => value.split(",").map(v => v.trim()).filter(Boolean);

  async function refresh(page) {
    const data = await U().api("/api/anomalies?days=" + state.days);
    render(page, data);
  }
  function form(title, controls, path, payload, page) {
    const message = h("p", { role: "status" });
    const button = h("button", { type: "submit", class: "btn primary", text: "Save in AWS" });
    return h("details", { class: "card aws-setup" }, h("summary", { text: title }),
      h("form", { onsubmit: async event => {
        event.preventDefault();
        button.disabled = true;
        message.textContent = "Saving in AWS…";
        try {
          const result = await U().api(path, { method: "POST", body: payload() });
          message.textContent = result.reused ? "This configuration already exists in AWS." : "Saved in AWS.";
          try { await refresh(page); U().toast(message.textContent); }
          catch (error) { message.textContent += " Refresh failed. " + error.message; }
        } catch (error) { message.textContent = error.message; }
        finally { button.disabled = false; }
      } }, h("div", { class: "aws-form-grid" }, controls), h("div", { class: "card-foot" }, button, message)));
  }

  function monitorForm(page, monitor) {
    const name = input("Monitor name", monitor?.MonitorName || "", { required: true, maxlength: 128 });
    if (monitor) return form("Rename monitor", [field("Monitor name", name)], "/api/anomalies/monitors",
      () => ({ name: name.value, arn: monitor.MonitorArn }), page);
    const mode = select("Monitor type", [["DIMENSIONAL", "AWS managed"], ["CUSTOM", "Customer managed"]]);
    const dimension = select("Monitor dimension", [["SERVICE", "AWS services"], ["LINKED_ACCOUNT", "Linked accounts"],
      ["TAG", "Cost allocation tag"], ["COST_CATEGORY", "Cost category"]]);
    const key = input("Tag or category key");
    const values = input("Monitor values", "", { placeholder: "Comma-separated values or account IDs" });
    const keyField = field("Tag or category key", key);
    const valuesField = field("Values to monitor", values);
    const valuesHint = h("p", { class: "muted" });
    const update = () => {
      // AWS: up to 10 linked accounts or tag values, added up; one cost category value
      valuesHint.textContent = mode.value !== "CUSTOM" ? "" : dimension.value === "COST_CATEGORY" ? "One cost category value." : "Up to 10 values, watched as one total.";
      keyField.hidden = !["TAG", "COST_CATEGORY"].includes(dimension.value);
      valuesField.hidden = mode.value !== "CUSTOM";
      key.required = !keyField.hidden;
      values.required = !valuesField.hidden;
      dimension.querySelector('option[value="SERVICE"]').disabled = mode.value === "CUSTOM";
      if (mode.value === "CUSTOM" && dimension.value === "SERVICE") dimension.value = "LINKED_ACCOUNT";
    };
    mode.addEventListener("change", update);
    dimension.addEventListener("change", update);
    update();
    return form("Create cost monitor", [field("Monitor name", name), field("Type", mode), field("Dimension", dimension),
      keyField, valuesField, valuesHint, h("p", { class: "muted", text: "AWS managed watches each value on its own; customer managed adds up the values you choose. Linked account, tag and cost category monitors require an AWS management account. AWS applies monitor limits." })],
      "/api/anomalies/monitors", () => ({ name: name.value, mode: mode.value, dimension: dimension.value,
        key: key.value, values: split(values.value) }), page);
  }

  function subscriptionForm(page, data, subscription) {
    const name = input("Subscription name", subscription?.SubscriptionName || "", { required: true });
    const frequency = select("Frequency", [["DAILY", "Daily"], ["WEEKLY", "Weekly"], ["IMMEDIATE", "Immediate (SNS)"]]);
    const channel = select("Channel", [["EMAIL", "Email"], ["SNS", "Amazon SNS"]]);
    const recipients = input("Recipients", (subscription?.Subscribers || []).map(s => s.Address).join(", "),
      { required: true, placeholder: "Email addresses or SNS topic ARN" });
    const amount = input("Absolute impact in USD", "", { type: "number", min: 0, step: "any" });
    const percentage = input("Percentage impact", "", { type: "number", min: 0, step: "any" });
    const join = select("Threshold combination", [["Or", "Either threshold (OR)"], ["And", "Both thresholds (AND)"]]);
    if (subscription) {
      frequency.value = subscription.Frequency;
      channel.value = subscription.Subscribers[0]?.Type || "EMAIL";
      const expression = subscription.ThresholdExpression;
      const conditions = expression ? expression.And || expression.Or || [expression] : [];
      join.value = expression?.And ? "And" : "Or";
      for (const item of conditions) {
        if (item.Dimensions?.Key === "ANOMALY_TOTAL_IMPACT_ABSOLUTE") amount.value = item.Dimensions.Values[0];
        if (item.Dimensions?.Key === "ANOMALY_TOTAL_IMPACT_PERCENTAGE") percentage.value = item.Dimensions.Values[0];
      }
      if (!expression && subscription.Threshold != null) amount.value = subscription.Threshold;
    }
    frequency.addEventListener("change", () => { if (frequency.value === "IMMEDIATE") channel.value = "SNS"; });
    const checkboxes = data.monitors.map(m => ({ arn: m.MonitorArn,
      box: h("input", { type: "checkbox", checked: subscription?.MonitorArnList.includes(m.MonitorArn) || false }),
      name: m.MonitorName }));
    const scope = h("fieldset", { class: "aws-monitor-picks" }, h("legend", { text: "Monitors" }),
      checkboxes.map(m => h("label", {}, m.box, m.name)));
    return form(subscription ? "Edit alert subscription" : "Create alert subscription",
      [field("Subscription name", name), scope, field("Frequency", frequency), field("Channel", channel),
        field("Recipients", recipients), field("Absolute impact (USD)", amount), field("Impact (%)", percentage),
        field("Combine thresholds", join), h("p", { class: "muted", text: "Saving sends the subscription settings to AWS. Recipients may need to confirm. SNS topics need an AWS Cost Anomaly Detection publishing policy." })],
      "/api/anomalies/subscriptions", () => ({ name: name.value, monitors: checkboxes.filter(m => m.box.checked).map(m => m.arn),
        frequency: frequency.value, channel: channel.value, recipients: split(recipients.value),
        amount: amount.value, percentage: percentage.value, join: join.value,
        ...(subscription ? { arn: subscription.SubscriptionArn } : {}) }), page);
  }

  function findingsView(page, data) {
    const rows = h("div", { class: "stack" });
    const readOnly = data.read_only !== false;
    const names = Object.fromEntries(((U().state.status && U().state.status.accounts) || []).map(a => [a.id, a.name]));
    const account = r => {
      const name = r.LinkedAccountName || names[r.LinkedAccount];
      return r.LinkedAccount ? (name && name !== r.LinkedAccount ? name + " (" + r.LinkedAccount + ")" : r.LinkedAccount) : "";
    };
    const monitor = select("Filter by monitor", [["", "All monitors"], ...data.monitors.map(m => [m.MonitorArn, m.MonitorName])]);
    function draw() {
      const findings = data.anomalies.filter(a => !monitor.value || a.MonitorArn === monitor.value)
        .sort((x, y) => (y.Impact?.TotalImpact || 0) - (x.Impact?.TotalImpact || 0));
      rows.replaceChildren();
      if (!findings.length) {
        rows.appendChild(empty(data.monitors.length ? "AWS returned no anomalies for this period and monitor." : "No AWS cost monitor is configured, so AWS is not detecting anomalies."));
        return;
      }
      for (const a of findings) {
        let foot = null;
        if (readOnly) {
          if (a.Feedback) foot = h("div", { class: "card-foot" }, h("span", { class: "muted", text: "AWS assessment: " + a.Feedback.replaceAll("_", " ").toLowerCase() }));
        } else {
          const feedback = select("Assessment for " + a.AnomalyId, [["", "Assess anomaly"], ["YES", "Anomaly"], ["NO", "Not an anomaly"], ["PLANNED_ACTIVITY", "Planned activity"]]);
          feedback.value = a.Feedback || "";
          const error = h("span", { role: "status" });
          feedback.addEventListener("change", async () => {
            if (!feedback.value) return;
            feedback.disabled = true;
            try { await U().api("/api/anomalies/feedback", { method: "POST", body: { id: a.AnomalyId, feedback: feedback.value } }); a.Feedback = feedback.value; error.textContent = "Saved in AWS"; }
            catch (e) { error.textContent = e.message; feedback.value = a.Feedback || ""; }
            finally { feedback.disabled = false; }
          });
          foot = h("div", { class: "card-foot" }, feedback, error);
        }
        // Root cause: Ask is given this finding (AWS's root causes and amounts) and drills into the bill with the AI model.
        const end = a.AnomalyEndDate || a.AnomalyStartDate;
        const first = String(a.AnomalyStartDate || "").slice(0, 10), last = String(end || "").slice(0, 10);
        const span = last && last !== first ? `from ${first} to ${last}` : `on ${first}`;
        const why = h("button", { class: "btn primary", type: "button", text: "Root cause", title: "Open Ask with an AI analysis of this anomaly",
          onclick: () => U().askAnomaly(`Why did ${a.DimensionValue || "my AWS cost"} rise ${span}? Find the root cause of this anomaly.`, a.AnomalyId) });
        if (foot) foot.prepend(why); else foot = h("div", { class: "card-foot" }, why);
        rows.appendChild(h("article", { class: "card" },
          h("div", { class: "card-head" }, h("div", {}, h("div", { class: "card-title", text: a.DimensionValue || "Cost anomaly" }),
            h("div", { class: "card-range", text: a.AnomalyStartDate + " – " + (a.AnomalyEndDate || a.AnomalyStartDate) }))),
          h("div", { class: "kpis" }, U().kpi("Cost impact", money(a.Impact?.TotalImpact), "AWS reported"),
            U().kpi("Actual spend", money(a.Impact?.TotalActualSpend), ""), U().kpi("Expected spend", money(a.Impact?.TotalExpectedSpend), "")),
          h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
            h("thead", {}, h("tr", {}, ["Service", "Usage type", "Account", "Region", "Contribution"].map(text => h("th", { text })))),
            h("tbody", {}, (a.RootCauses || []).map(r => h("tr", {}, [r.Service, r.UsageType, account(r), r.Region, money(r.Impact?.Contribution)]
              .map(text => h("td", { text: text || "Unavailable" }))))))),
          foot));
      }
    }
    draw();
    return h("div", { class: "stack" }, h("div", { class: "gov-filterbar" }, field("Monitor", monitor)), rows);
  }

  function render(page, data) {
    page.replaceChildren();
    const days = select("Anomaly period", [["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"]]);
    days.value = state.days;
    const error = h("p", { role: "status", class: "muted" });
    const reload = async () => {
      days.disabled = true;
      try { await refresh(page); } catch (e) { error.textContent = e.message; }
      finally { days.disabled = false; }
    };
    days.addEventListener("change", () => { state.days = days.value; reload(); });
    page.append(h("div", { class: "page-head" }, h("h2", { text: "Anomalies" }),
      h("p", { class: "muted", text: "AWS Cost Anomaly Detection · Account " + data.account })),
      h("p", { class: "notice neutral", text: "Live AWS billing data · " + data.interval.StartDate + " – " + data.interval.EndDate +
        ". AWS detects unusual spend and provides the usage-type breakdown. Largest cost impact first." +
        (data.read_only !== false ? " Read-only: CostLens does not change monitors, alerts or assessments in AWS." : "") }),
      h("div", { class: "gov-filterbar" }, field("Period", days), h("button", { class: "btn", text: "Refresh", onclick: reload })), error);
    const nav = h("div", { class: "gov-tabs", role: "tablist", "aria-label": "Anomaly views" });
    const body = h("div", { class: "stack" });
    function show(key) {
      state.tab = key;
      [...nav.children].forEach(b => { b.classList.toggle("on", b.dataset.tab === key); b.setAttribute("aria-selected", String(b.dataset.tab === key)); });
      body.replaceChildren();
      if (key === "findings") body.appendChild(findingsView(page, data));
      const readOnly = data.read_only !== false;
      if (key === "monitors") {
        if (!readOnly) body.appendChild(monitorForm(page));
        else body.appendChild(h("p", { class: "notice neutral", text: "AWS offers monitors by AWS services, linked accounts, cost allocation tags and cost categories, "
          + "each AWS managed (every value on its own) or customer managed (chosen values added up). CostLens reads them all; creating them here is switched off "
          + "for this site until an administrator allows CostLens to change anomaly settings in AWS. Until then, create them in the AWS console." }));
        for (const m of data.monitors) body.appendChild(h("div", { class: "card aws-monitor" },
          h("h3", { text: m.MonitorName }),
          h("p", { text: (m.MonitorDimension || "Customer managed") + " · Last evaluated " + (m.LastEvaluatedDate || "Awaiting AWS evaluation") }),
          m.MonitorSpecification ? h("details", {}, h("summary", { text: "Monitor scope" }), h("pre", { text: JSON.stringify(m.MonitorSpecification, null, 2) })) : null,
          readOnly ? null : monitorForm(page, m)));
        if (!data.monitors.length) body.appendChild(empty("No monitors configured in this AWS account."));
      }
      if (key === "alerts") {
        if (!readOnly) body.appendChild(subscriptionForm(page, data));
        for (const sub of data.subscriptions) body.appendChild(h("div", { class: "card aws-monitor" }, h("h3", { text: sub.SubscriptionName }),
          h("p", { text: sub.Frequency + " · " + sub.MonitorArnList.length + " monitors" }),
          h("p", { text: sub.Subscribers.map(r => r.Address + " (" + (r.Status || "Pending confirmation") + ")").join(", ") }),
          h("details", {}, h("summary", { text: "AWS threshold settings" }), h("pre", { text: JSON.stringify(sub.ThresholdExpression || { Threshold: sub.Threshold }, null, 2) })),
          readOnly ? null : subscriptionForm(page, data, sub)));
        if (!data.subscriptions.length) body.appendChild(empty("No alert subscriptions configured."));
      }
    }
    for (const [key, label] of [["findings", "Detected anomalies"], ["monitors", "Cost monitors"], ["alerts", "Alert subscriptions"]]) {
      nav.appendChild(h("button", { type: "button", role: "tab", dataset: { tab: key }, text: label, onclick: () => show(key) }));
    }
    page.append(nav, body);
    show(state.tab);
  }
  window.CostLensAWSAnomalies = { render, period: () => state.days };
})();
