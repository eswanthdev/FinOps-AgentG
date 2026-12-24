/* Anomalies in the Azure workspace: CostLens's findings in the Azure cost export, answers to them, and email alerts. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const C = () => window.CostCharts;
  const h = (...args) => U().h(...args);
  const state = { tab: "findings", show: "open", all: false, search: "" };
  const field = (label, control) => h("label", {}, label, control);
  const day = d => d ? U().fmtDate(d) : "";
  // The Google Cloud workspace shows its own findings with the same screen.
  const W = () => last && last.cloud === "gcp" ? { cloud: "Google Cloud", account: "project", export: "the Cloud Billing export", Export: "Cloud Billing export" }
    : { cloud: "Azure", account: "subscription", export: "the Azure cost export", Export: "Azure cost export" };

  async function refresh(page) {
    render(page, await U().api("/api/anomalies"));
  }

  function feedbackControl(page, a) {
    const options = Object.entries((last && last.feedback_options) || {});
    const pick = h("select", { "aria-label": "Answer for " + a.service + " from " + a.start },
      h("option", { value: "", text: "Is this expected?" }), options.map(([value, text]) => h("option", { value, text })));
    pick.value = a.feedback || "";
    const said = h("span", { role: "status", class: "muted" });
    pick.addEventListener("change", async () => {
      pick.disabled = true;
      try { render(page, await U().api("/api/anomalies/feedback", { method: "POST", body: { id: a.id, feedback: pick.value } })); U().toast("Answer saved"); }
      catch (e) { said.textContent = e.message; pick.value = a.feedback || ""; }
      finally { pick.disabled = false; }
    });
    return [pick, said, a.feedback_by ? h("span", { class: "muted", text: "Answered by " + a.feedback_by + " on " + day(a.feedback_at.slice(0, 10)) }) : null];
  }

  function investigate(a) {
    const start = U().addDays(a.start, -14);
    const end = U().addDays(a.end, 4);
    U().openQuery({ start, end, kind: "explore", granularity: "daily", group_by: "usage_type", metric: "unblended",
                    filters: { account: [a.account_id], service: [a.service] }, top_n: 8, chart: "stacked" },
                  `${a.service} in ${a.account} by meter, ${day(start)} – ${day(U().addDays(end, -1))}`);
  }

  function card(page, a, options) {
    const chart = h("div");
    const ended = a.ongoing ? "still going" : a.new_normal ? "ended; the cost stayed at the new level" : "ended";
    const node = h("article", { class: "card", "data-anomaly": a.id },
      h("div", { class: "card-head" }, h("div", {},
        h("div", { class: "card-title", text: a.service + " · " + a.account }),
        h("div", { class: "card-range", text: `${day(a.start)} – ${day(a.end)} · ${a.days} day${a.days > 1 ? "s" : ""} · ${a.type} · ${ended}` }))),
      h("div", { class: "kpis" },
        U().kpi("Above expected", a.impact_display, a.percentage == null ? "over the flagged days" : `${a.percentage}% more than expected`, "up"),
        U().kpi("First day", a.first_day_actual_display, "expected " + a.expected_daily_display),
        U().kpi("Likely owner", a.owner || "Unknown", a.owner_source || "")),
      a.explanation ? h("p", { class: "explain", text: a.explanation }) : null,
      options.open ? chart : null,
      options.open && a.drivers.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
        h("thead", {}, h("tr", {}, ["What rose on the first day", "Meter", "Resource group", "Extra that day"].map((text, i) => h("th", { class: i === 3 ? "num" : "", text })))),
        h("tbody", {}, a.drivers.map(d => h("tr", {}, h("td", {}, d.resource, d.new ? h("span", { class: "new-tag", text: "new" }) : null),
          h("td", { text: d.usage_type }), h("td", { text: d.resource_group || "" }), h("td", { class: "num up", text: "+" + d.delta_display })))))) : null,
      options.open && a.new_normal ? h("p", { class: "muted", text: "The cost stayed higher after the rise. The detector compares each day with the 14 before it, so a lasting change becomes the new normal. Say whether it was planned." }) : null,
      h("div", { class: "card-foot" },
        options.open ? null : h("button", { class: "btn", type: "button", text: "Details", onclick: () => { state.opened = a.id; draw(page); } }),
        h("button", { class: "btn", type: "button", text: "Investigate in Visualize", onclick: () => investigate(a) }),
        feedbackControl(page, a)));
    if (options.open) requestAnimationFrame(() => C().render(chart, {
      kind: "explore", chart: "line", title: "Daily cost and what was expected", buckets: a.context.days,
      series: [{ key: "a", name: "Daily cost", values_cents: a.context.actual_cents },
               { key: "e", name: "Expected (median of the 14 days before)", values_cents: a.context.expected_cents }],
    }));
    return node;
  }

  let last = null;
  function draw(page) { if (last) render(page, last); }

  function findings(page, data) {
    const wrap = h("div", { class: "stack" });
    const show = h("select", { "aria-label": "Which anomalies" },
      [["open", "Open"], ["closed", "Answered not an anomaly or planned"], ["all", "All"]].map(([value, text]) => h("option", { value, text })));
    show.value = state.show;
    const search = h("input", { type: "search", "aria-label": "Search anomalies", placeholder: `Search service or ${W().account}`, value: state.search });
    const list = h("div", { class: "stack" });
    const fill = () => {
      const words = state.search.trim().toLowerCase();
      const items = data.anomalies.filter(a => (state.show === "all" || a.status === state.show) &&
        (!words || (a.service + " " + a.account + " " + a.start).toLowerCase().includes(words)));
      list.replaceChildren();
      if (!items.length) {
        const run = data.run;
        list.appendChild(h("p", { class: "gov-empty", text: !run ? `CostLens has not checked ${W().export} yet. It checks every hour.`
          : state.show === "open" && !words ? `No open anomalies. No service rose by ${data.monitor.minimum_display} or more a day above expected` + (run.from ? ` since ${day(run.from)}.` : ".")
          : "Nothing matches." }));
        return;
      }
      const shown = state.all || words ? items : items.slice(0, 5);
      shown.forEach(a => list.appendChild(card(page, a, { open: state.opened === a.id || items.length === 1 })));
      if (shown.length < items.length) list.appendChild(h("button", { class: "btn", type: "button", text: `Show all ${items.length}`, onclick: () => { state.all = true; fill(); } }));
    };
    show.addEventListener("change", () => { state.show = show.value; state.all = false; fill(); });
    search.addEventListener("input", () => { state.search = search.value; fill(); });
    wrap.append(h("div", { class: "gov-filterbar" }, field("Show", show), search), list);
    fill();
    return wrap;
  }

  function alertForm(page, data, alert) {
    const name = h("input", { "aria-label": "Alert name", value: alert?.name || "", required: true, maxlength: 80 });
    const recipients = h("input", { "aria-label": "Email addresses", value: (alert?.recipients || []).join(", "), required: true, placeholder: "name@example.com, other@example.com" });
    const frequency = h("select", { "aria-label": "When to email" }, h("option", { value: "immediate", text: "Right away (checked every hour)" }), h("option", { value: "daily", text: "Once a day" }));
    frequency.value = alert?.frequency || "immediate";
    const amount = h("input", { "aria-label": "Amount above expected in " + data.currency, type: "number", min: 0, step: "any", value: alert?.amount ?? "" });
    const percentage = h("input", { "aria-label": "Percentage above expected", type: "number", min: 0, step: "any", value: alert?.percentage ?? "" });
    const join = h("select", { "aria-label": "Thresholds" }, h("option", { value: "or", text: "Either one" }), h("option", { value: "and", text: "Both" }));
    join.value = alert?.join || "or";
    const said = h("p", { role: "status" });
    const button = h("button", { type: "submit", class: "btn primary", text: alert ? "Save alert" : "Create alert" });
    const form = h("form", { onsubmit: async event => {
      event.preventDefault();
      button.disabled = true;
      said.textContent = "Saving…";
      try {
        render(page, await U().api("/api/anomalies/alerts", { method: "POST", body: { name: name.value, recipients: recipients.value, frequency: frequency.value,
          amount: amount.value, percentage: percentage.value, join: join.value, ...(alert ? { id: alert.id } : {}) } }));
        U().toast(alert ? "Alert saved" : "Alert created");
      } catch (e) { said.textContent = e.message; }
      finally { button.disabled = false; }
    } }, h("div", { class: "aws-form-grid" }, field("Name", name), field("Email addresses (up to 10)", recipients), field("When", frequency),
        field(`Amount above expected (${data.currency})`, amount), field("Percentage above expected", percentage), field("Email when", join)),
      h("div", { class: "card-foot" }, button, said));
    return h("details", { class: "card aws-setup" }, h("summary", { text: alert ? "Change this alert" : "New alert" }), form);
  }

  function alerts(page, data) {
    const wrap = h("div", { class: "stack" });
    if (!data.mail_ready) wrap.appendChild(h("p", { class: "notice neutral", text: "Email is not switched on for this site, so alerts are kept but not sent." }));
    wrap.appendChild(U().how("How alerts work",
      "Each alert emails the open anomalies that reach its amount or percentage, once per address. Right away means at the hourly check that finds them; once a day means one email after 08:30 India time with everything new.",
      "Only anomalies that ended in the last 7 days are emailed, so a new alert does not send old history.",
      "While the site's email is in test mode, Amazon SES delivers only to addresses verified in it. A refused address shows below as not sent."));
    wrap.appendChild(alertForm(page, data));
    for (const alert of data.alerts) {
      const remove = h("button", { class: "btn", type: "button", text: "Remove", onclick: async () => {
        remove.disabled = true;
        try { render(page, await U().api("/api/anomalies/alerts/remove", { method: "POST", body: { id: alert.id } })); U().toast("Alert removed"); }
        catch (e) { U().toast(e.message); remove.disabled = false; }
      } });
      const rule = [alert.amount_display ? alert.amount_display + " or more" : null, alert.percentage != null ? alert.percentage + "% or more" : null]
        .filter(Boolean).join(alert.join === "and" ? " and " : " or ");
      const sent = alert.last ? (alert.last.problem ? `Last email to ${alert.last.recipient} was not sent: ${alert.last.problem}` : `Last emailed ${alert.last.recipient} on ${day(alert.last.sent_at.slice(0, 10))}`) : "Nothing emailed yet";
      wrap.appendChild(h("article", { class: "card" },
        h("div", { class: "card-head" }, h("div", {}, h("div", { class: "card-title", text: alert.name }),
          h("div", { class: "card-range", text: (alert.frequency === "daily" ? "Once a day" : "Right away") + " · " + rule + " above expected" }))),
        h("p", { text: alert.recipients.join(", ") }), h("p", { class: "muted", text: sent }),
        h("div", { class: "card-foot" }, remove), alertForm(page, data, alert)));
    }
    return wrap;
  }

  function render(page, data) {
    last = data;
    page.replaceChildren();
    const run = data.run;
    const sub = !run ? "Not checked yet" : `${W().Export}, checked through ${day(run.through)}` +
      (run.arriving && run.arriving.length ? ` · ${run.arriving.map(day).join(" and ")} still arriving` : "");
    const picture = h("div");
    page.append(h("div", { class: "page-head" }, h("h2", { text: "Anomalies" }), h("p", { class: "muted", text: sub })),
      h("div", { class: "kpis" },
        U().kpi("Open anomalies", String(data.open_count), data.open_count ? data.open_impact_display + " above expected" : "Nothing unusual found"),
        U().kpi("Monitor", data.monitor.name, data.monitor.minimum_display + " a day or more above expected")),
      picture,
      U().how("How anomalies are found", Object.values(data.method)));
    if (run && run.daily && run.daily.length) {
      const chart = h("div");
      picture.append(chart, h("p", { class: "muted", text: (run.flagged || []).length
        ? "Anomalous days: " + run.flagged.map(day).join(", ") + "." : "No anomalous day in this period." }));
      requestAnimationFrame(() => C().render(chart, { kind: "explore", chart: "line", title: `Your ${W().cloud} bill by day`, buckets: run.daily.map(d => d[0]),
        series: [{ key: "b", name: "Daily cost", values_cents: run.daily.map(d => d[1]) }] }));
    }
    const nav = h("div", { class: "gov-tabs", role: "tablist", "aria-label": "Anomaly views" });
    const body = h("div", { class: "stack" });
    const show = key => {
      state.tab = key;
      [...nav.children].forEach(b => { b.classList.toggle("on", b.dataset.tab === key); b.setAttribute("aria-selected", String(b.dataset.tab === key)); });
      body.replaceChildren(key === "alerts" ? alerts(page, data) : findings(page, data));
    };
    for (const [key, label] of [["findings", "Anomalies"], ["alerts", `Email alerts (${data.alerts.length})`]])
      nav.appendChild(h("button", { type: "button", role: "tab", dataset: { tab: key }, text: label, onclick: () => show(key) }));
    page.append(nav, body);
    show(state.tab);
  }

  window.CostLensAzureAnomalies = { render, refresh };
})();
