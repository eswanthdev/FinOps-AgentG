/* The Google Cloud workspace's overview. Kept apart from every AWS and Azure page: nothing here reads or shows their data.
   The server reads the Cloud Billing export copied from BigQuery into the data lake and does all the arithmetic; this file shows it.
   All text is inserted with textContent. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (tag, attrs, ...kids) => U().h(tag, attrs, ...kids);
  const FEW = 5;  // long lists start with this many lines
  const TOPICS = ["service", "project", "location", "sku", "resource", "pricing_model"];
  let period = "mtd", topic = "service";

  const waiting = text => el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), text);
  const section = (id, title, sub, ...rest) => el("section", { class: "card ai-section", "data-section": id, "aria-label": title },
    el("h3", { text: title }), sub ? el("p", { class: "ai-sub", text: sub }) : null, ...rest);

  function notConnected(reason) {
    return el("div", { class: "azure-empty" },
      el("p", { class: "azure-state", text: /no cost has been copied/.test(reason || "") ? "Waiting for Google's first cost data" : "Not connected yet" }),
      el("p", { text: reason || "Google Cloud costs will show here once the Cloud Billing export is connected. AWS and Azure figures are never mixed in." }),
      el("div", { class: "azure-actions" },
        el("button", { class: "btn", type: "button", text: "All workspaces", onclick: () => window.CostLensWorkspaces.leave() })),
      U().how("How Google Cloud connects",
        "The Cloud Billing export to BigQuery, with detailed usage cost, in a project of your billing account.",
        "A read-only service account for CostLens: BigQuery Data Viewer on that dataset, and viewer roles for resources and recommendations. CostLens signs in to it with workload identity federation from its own AWS role, so no key is stored anywhere.",
        "Every hour CostLens copies what changed into its data lake. Google Cloud data is stored and shown separately from AWS and Azure data."));
  }

  // The first lines of a table, and a button for the rest.
  function fold(rows, word) {
    if (rows.length <= FEW + 1) return null;
    rows.slice(FEW).forEach(r => { r.hidden = true; });
    const all = `Show all ${rows.length} ${word}`;
    const button = el("button", { class: "btn-ghost ai-more", type: "button", "aria-expanded": "false", text: all, onclick: () => {
      const open = button.getAttribute("aria-expanded") !== "true";
      rows.slice(FEW).forEach(r => { r.hidden = !open; });
      button.setAttribute("aria-expanded", String(open));
      button.textContent = open ? "Show fewer" : all;
    } });
    return button;
  }

  function breakdown(r) {
    const chart = el("div", { class: "azure-chart" }), body = el("div");
    const tabs = el("div", { class: "ai-topics", role: "group", "aria-label": "Split by" }, TOPICS.filter(t => r.breakdowns[t]).map(t =>
      el("button", { class: "ai-topic", type: "button", "data-topic": t, "aria-pressed": String(t === topic), text: r.breakdowns[t].label, onclick: () => pick(t) })));
    function pick(t) {
      topic = t;
      [...tabs.children].forEach(b => b.setAttribute("aria-pressed", String(b.dataset.topic === t)));
      const b = r.breakdowns[t];
      if (!b.rows.length) { chart.replaceChildren(); body.replaceChildren(el("p", { class: "ai-sub", text: "Nothing was billed in this period." })); return; }
      window.CostCharts.render(chart, b.chart, "hbar");
      const lines = b.rows.map(x => el("tr", {}, el("td", { text: x.name }), el("td", { class: "ai-num", text: x.cost }), el("td", { class: "ai-num muted", text: x.share_pct ? x.share_pct + "%" : "" }),
        el("td", { class: "ai-num muted", text: x.before }), el("td", { class: "ai-num", text: x.change_pct === null ? "new" : (Number(x.change_pct) > 0 ? "+" : "") + x.change_pct + "%" })));
      body.replaceChildren(el("table", { class: "tbl ai-table" },
        el("thead", {}, el("tr", {}, el("th", { text: b.label }), el("th", { class: "ai-num", text: "Cost" }), el("th", { class: "ai-num", text: "Share" }),
          el("th", { class: "ai-num", text: "Before" }), el("th", { class: "ai-num", text: "Change" }))),
        el("tbody", {}, lines)), fold(lines, b.label.toLowerCase() + "s"));
    }
    const box = section("split", "Where the money goes", `${r.period.label}, compared with ${r.period.compare}.`, tabs, chart, body);
    box._pick = () => pick(r.breakdowns[topic] ? topic : "service");
    return box;
  }

  function resources(r) {
    if (!r.resources.length) return section("resources", "Largest resources", "No charge in this period names a resource.");
    const lines = r.resources.map(x => el("tr", {}, el("td", {}, el("b", { text: x.name }), el("small", { text: [x.service, x.project, x.location].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: x.cost }), el("td", { class: "ai-num muted", text: x.share_pct ? x.share_pct + "%" : "" })));
    return section("resources", "Largest resources", null,
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Resource" }), el("th", { class: "ai-num", text: "Cost" }), el("th", { class: "ai-num", text: "Share" }))),
        el("tbody", {}, lines)), fold(lines, "resources"));
  }

  function credits(r) {
    if (!r.credits.length) return null;
    const lines = r.credits.map(c => el("tr", {}, el("td", { text: c.name }), el("td", { class: "ai-num", text: c.amount })));
    return section("credits", "Credits", `Taken off ${r.gross} before credits.`,
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Kind" }), el("th", { class: "ai-num", text: "Amount" }))),
        el("tbody", {}, lines)));
  }

  async function render() {
    const page = document.getElementById("gcpPage");
    const holder = el("div", { class: "ai-page azure-page" });
    const down = U().state.gcpDown;  // the GCP workspace could not be read at all
    page.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: down ? "Google Cloud" : "Overview" })), holder);
    if (down) { holder.replaceChildren(notConnected(down)); return; }
    const token = page._gcp = {};
    holder.replaceChildren(waiting("Reading Google Cloud costs…"));
    let r;
    try { r = await U().api("/api/gcp?period=" + encodeURIComponent(period)); }
    catch (e) {
      if (page._gcp !== token) return;
      holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: render })));
      return;
    }
    if (page._gcp !== token) return;  // another period was chosen meanwhile
    if (r.status === "not_connected") { holder.replaceChildren(notConnected()); return; }
    const periods = el("div", { class: "ai-periods", role: "group", "aria-label": "Period" }, r.period.periods.map(p =>
      el("button", { class: "ai-period" + (p.key === period ? " active" : ""), type: "button", "aria-pressed": String(p.key === period), text: p.label, onclick: () => { period = p.key; render(); } })));
    if (r.status !== "ok") { holder.replaceChildren(periods, el("div", { class: "notice neutral", text: r.reason })); return; }

    window.CostCharts.setCurrency(r.currency);
    const daily = el("div", { class: "azure-chart" });
    const split = breakdown(r);
    holder.replaceChildren(periods,
      el("div", { class: "kpis azure-kpis" }, r.kpis.map(k => U().kpi(k.label, k.value, k.sub))),
      section("daily", r.daily.title, null, daily),
      split, credits(r), resources(r),
      r.notes.length ? el("ul", { class: "azure-notes" }, r.notes.map(n => el("li", { text: n }))) : null,
      U().how("How these numbers are made", ...r.how),
      el("p", { class: "dash-foot", text: `From the Cloud Billing export, ${U().fmtDate(r.period.start)} to ${U().fmtDate(r.through)}, in ${r.currency}, after credits.` }));
    window.CostCharts.render(daily, r.daily, "stacked");
    split._pick();
  }

  window.CostLensGcp = { render };
})();
