/* CostLens SaaS workspace: each SaaS vendor's spend down to the meter (quantity, unit price, cost), the same kinds of meter side by
   side across vendors, and what was paid on demand. Each vendor stays in its own currency. Everything from the server is inserted as text. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  // sample data: made up, from its own database on the server, shown only while this switch is on
  const SAMPLE_KEY = "costlens-saas-sample";
  const sampleOn = () => { try { return sessionStorage.getItem(SAMPLE_KEY) === "1"; } catch (e) { return false; } };
  function setSample(on) {
    try { if (on) sessionStorage.setItem(SAMPLE_KEY, "1"); else sessionStorage.removeItem(SAMPLE_KEY); } catch (e) { /* the switch lasts this page only */ }
    window.CostLensWorkspaces.saas();
  }
  const withSample = path => sampleOn() ? `${path}${path.includes("?") ? "&" : "?"}sample=1` : path;
  const trySample = () => el("button", { class: "btn-ghost", type: "button", text: "Look at sample data", onclick: () => setSample(true) });
  function sampleBar() {
    if (!sampleOn()) return null;
    return el("div", { class: "aip-sample", role: "status" },
      el("p", {}, el("strong", { text: "Sample data. " }), "Made up to show what these pages do: none of it is your company's."),
      el("button", { class: "btn-ghost", type: "button", text: "Leave sample data", onclick: () => setSample(false) }));
  }
  const go = tab => window.CostLensWorkspaces.saasTab(tab);
  let days = 30;
  let kindNow = "data transfer";

  const pct = p => p == null ? "" : `${p}%`;
  const change = p => p == null ? "" : `${String(p).startsWith("-") ? "" : "+"}${p}%`;
  const changeLine = p => p == null ? "No days before to compare" : `${change(p)} on the ${days} days before`;
  const when = t => t ? U().fmtTs(t) : "never";
  const qty = m => m.quantity == null ? "" : `${Number(m.quantity).toLocaleString(undefined, { maximumFractionDigits: 2 })}${m.unit ? " " + m.unit : ""}`;
  const unitPrice = m => m.unit_price ? `${m.unit_price}${m.unit ? " / " + m.unit.replace(/s$/, "") : ""}` : "";

  function folded(table, rows, search) {  // five lines first, then all of them; a search when there are many
    const body = table.querySelector("tbody");
    let all = false, term = "";
    const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = true; draw(); } });
    const draw = () => {
      const shown = rows.filter(r => !term || r.text.toLowerCase().includes(term));
      body.replaceChildren(...(all || term ? shown : shown.slice(0, 5)).map(r => r.row));
      more.hidden = all || term || shown.length <= 5;
      more.textContent = `Show all ${shown.length}`;
    };
    const find = search && rows.length > 5 ? el("input", { class: "ai-search", type: "search", placeholder: search, "aria-label": search,
      oninput: e => { term = e.target.value.trim().toLowerCase(); draw(); } }) : null;
    draw();
    return el("div", { class: "aip-block" }, find, el("div", { class: "k8s-scroll" }, table), more);
  }
  function table(heads) {
    return el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, heads.map(([t, num]) => el("th", { class: num ? "ai-num" : null, text: t })))), el("tbody"));
  }
  function section(title, sub, ...body) {
    return el("section", { class: "aip-section" }, el("h3", { text: title }), sub ? el("p", { class: "ai-sub", text: sub }) : null, ...body);
  }
  function periods(redraw) {
    return el("div", { class: "ai-periods", role: "group", "aria-label": "Period" }, [7, 30, 60, 90].map(d =>
      el("button", { class: "ai-period" + (d === days ? " active" : ""), type: "button", "aria-pressed": String(d === days), text: `${d} days`,
        onclick: () => { days = d; redraw(); } })));
  }
  function statusLine(vendors) {
    return el("div", { class: "aip-status" }, vendors.map(v => el("span", { class: "aip-pill", "data-state": v.state },
      el("b", { text: v.name + " " }),
      v.state === "ok" ? (v.source === "file" ? `uploaded ${when(v.refreshed_at)}` : `read ${when(v.refreshed_at)}`)
        : v.state === "error" ? `could not be read: ${v.error}` : v.state === "waiting" ? "key set up, first read within the day" : "not connected")));
  }
  const link = (text, tab) => el("button", { class: "link", type: "button", text, onclick: () => go(tab) });
  const num = text => el("td", { class: "ai-num", text });
  function chartInto(v) {
    const holder = el("div", { class: "aip-chart" });
    requestAnimationFrame(() => { window.CostCharts.setCurrency(v.currency || "USD"); window.CostCharts.render(holder, v.chart, "stacked"); });
    return holder;
  }
  function meterTable(meters, withVendor) {
    const tbl = table([...(withVendor ? [["Vendor"]] : []), ["Product"], ["Meter"], ["Quantity", true], ["Unit price", true], ["Cost", true], ["Share", true], ["Change", true]]);
    const rows = meters.map(m => ({ text: `${m.name} ${m.product} ${m.meter}`, row: el("tr", {},
      ...(withVendor ? [el("td", {}, link(m.name, m.vendor))] : []), el("td", { text: m.product }), el("td", { text: m.meter }),
      num(qty(m)), num(unitPrice(m)), num(m.cost), el("td", { class: "ai-num muted", text: pct(m.share) }), num(change(m.change_pct))) }));
    return folded(tbl, rows, "Find a meter");
  }
  function failed(holder, e, retry) {
    holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: retry })));
  }
  async function read(holder, vendor) {
    const token = holder._s = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading SaaS spend…" }));
    try {
      const r = await U().api(withSample(`/api/saas?days=${days}${vendor ? "&vendor=" + vendor : ""}`));
      return holder._s === token ? r : null;
    } catch (e) { if (holder._s === token) failed(holder, e, () => page(holder, vendor)); return null; }
  }

  // ------------------------------------------------------------ overview and vendor pages
  async function page(holder, vendor) {
    holder.classList.add("aip-overview");
    const r = await read(holder, vendor);
    if (!r) return;
    const v = r.view, redraw = () => page(holder, vendor);
    const one = vendor && r.vendors.find(x => x.vendor === vendor);
    const shown = vendor ? r.vendors.filter(x => x.vendor === vendor) : r.vendors.filter(x => x.state !== "not_connected");
    if (!v.has_data) {
      const none = vendor ? !one || one.state === "not_connected" : shown.length === 0;
      holder.replaceChildren(...[periods(redraw), shown.length ? statusLine(shown) : null, el("div", { class: "azure-empty" },
        el("p", { class: "azure-state", text: none ? (vendor ? `${one ? one.name : "This vendor"} is not connected yet` : "No SaaS vendor is connected yet") : `No spend in the last ${days} days` }),
        el("p", { class: "muted", text: none ? "Connect a vendor with a read-only billing key, or upload a FOCUS file: CostLens reads cost and usage, down to each meter."
          : "The vendor reported no cost for this period. Pick a longer period." }),
        none ? el("div", { class: "aip-actions" }, el("button", { class: "btn", type: "button", text: "Connect a vendor", onclick: () => go("connect") }), trySample()) : null)].filter(Boolean));
      return;
    }
    if (vendor) return vendorPage(holder, r, redraw);
    const main = v.totals[0], others = v.totals.slice(1);
    const kpis = [U().kpi("SaaS spend", main.total, changeLine(main.change_pct)),
      U().kpi("Paid on demand", v.on_demand || "None", v.on_demand ? "Above commitments, at on-demand prices" : "Everything within commitments or plans"),
      U().kpi("This month, forecast", v.forecast || "No data", v.so_far ? `${v.so_far} so far; the last 7 days' pace for the rest` : ""),
      ...others.map(t => U().kpi(`Also in ${t.currency}`, t.total, "Vendors billing in another currency, never added to the above"))];
    const vt = table([["Vendor"], ["How"], ["Cost", true], ["Share", true], ["Change", true]]);
    const vrows = v.vendors.map(x => ({ text: x.name, row: el("tr", {}, el("td", {}, link(x.name, x.vendor)),
      el("td", { text: r.vendors.find(s => s.vendor === x.vendor)?.source === "file" ? "Uploaded FOCUS file" : "Billing API" }),
      num(x.cost), el("td", { class: "ai-num muted", text: `${pct(x.share)}${x.currency !== v.currency ? " of " + x.currency : ""}` }), num(change(x.change_pct))) }));
    const kt = table([["Kind of meter"], ["By vendor"], ["Cost", true], ["Share", true]]);
    const krows = v.kinds.map(k => ({ text: k.label, row: el("tr", {},
      el("td", {}, el("button", { class: "link", type: "button", text: k.label, onclick: () => { kindNow = k.kind; go("meters"); } })),
      el("td", {}, ...k.vendors.map(x => el("div", { class: "aip-tool", text: `${x.name}: ${x.cost}${x.quantity ? " for " + x.quantity : ""}` }))),
      num(k.cost), el("td", { class: "ai-num muted", text: pct(k.share) })) }));
    holder.replaceChildren(...[
      periods(redraw), statusLine(shown),
      el("div", { class: "kpis azure-kpis" }, kpis),
      section("Every vendor", "Each vendor in its own currency. Shares are of the spend in that currency.", folded(vt, vrows, "Find a vendor")),
      section("Spend by day", `Every vendor billing in ${v.currency}, stacked.`, chartInto(v)),
      section("Meters across vendors", "The same kind of meter from every vendor, side by side: what data transfer, storage or capacity costs across your SaaS.", folded(kt, krows)),
      v.movers.length ? section("What moved this week", null, el("ul", { class: "aip-movers" }, v.movers.map(m => el("li", { text: m.text })))) : null,
      section("Largest meters", "Every meter of every vendor, with the quantity used and the unit price it works out to.", meterTable(v.meters.filter(m => m.nanos), true)),
      U().how("How this page is made",
        "Each vendor's own billing data, read with a read-only key once a day, or an uploaded FOCUS file. Elastic charges in Elastic Consumption Units, worth $1.00 each.",
        "A meter is what the vendor charges for: capacity hours, GB transferred, TB stored, requests. The unit price is the cost divided by the quantity, so it includes your discounts.",
        "Kinds of meter come from the meter's name: transfer, egress and network are data transfer; storage, snapshots and backups are storage; and so on.",
        "Paid on demand is what the vendor marked as overage or on-demand: Snowflake overage after the capacity commitment, Datadog above the commitment.",
        "Amounts in different currencies are never added together. The forecast is this month so far plus the last 7 days' daily average for the days left.")
    ].filter(Boolean));
  }

  function vendorPage(holder, r, redraw) {
    const v = r.view, s = r.vendors.find(x => x.vendor === v.vendor) || { name: v.vendor };
    const top = v.meters[0];
    const kpis = [U().kpi("Spend", v.totals[0].total, changeLine(v.totals[0].change_pct)),
      U().kpi("Largest meter", top ? top.meter : "None", top ? `${top.cost}${top.quantity != null ? " for " + qty(top) : ""}` : ""),
      U().kpi("Paid on demand", v.on_demand || "None", v.on_demand ? "At on-demand prices, above the commitment" : s.vendor === "datadog" || s.vendor === "snowflake" ? "Everything within the commitment" : "Not reported by this vendor"),
      U().kpi("This month, forecast", v.forecast || "No data", v.so_far ? `${v.so_far} so far` : "")];
    const rt = table([["Resource"], ["Cost", true], ["Share", true]]);
    const rrows = v.resources.map(x => ({ text: x.resource, row: el("tr", {}, el("td", { text: x.resource }), num(x.cost), el("td", { class: "ai-num muted", text: pct(x.share) })) }));
    const pt = table([["Paid from"], ["Cost", true], ["Share", true]]);
    const prows = v.paid.map(p => ({ text: p.paid_from, row: el("tr", {}, el("td", { text: p.paid_from }), num(p.cost), el("td", { class: "ai-num muted", text: pct(p.share) })) }));
    holder.replaceChildren(...[
      periods(redraw), statusLine([s]),
      el("div", { class: "kpis azure-kpis" }, kpis),
      section("Meters", "What the vendor charged for, how much was used, and the unit price it works out to.", meterTable(v.meters, false)),
      section("Spend by day", "The six largest meters and the rest, stacked.", chartInto(v)),
      rrows.length ? section(s.vendor === "snowflake" ? "By account" : s.vendor === "datadog" ? "By organisation" : "By deployment or cluster", null, folded(rt, rrows, "Find one")) : null,
      prows.length ? section("What paid for it", "Commitment, on demand, credits or free usage, as the vendor reported it.", folded(pt, prows)) : null,
      U().how("About these figures",
        s.vendor === "elastic" ? "Elastic reports capacity per instance size, and data transfer and storage per meter: data in, data out, data between nodes, snapshot storage and snapshot API calls. Data in is free." :
        s.vendor === "datadog" ? "Datadog reports estimated cost by product, split into what the commitment covered and what was on demand. It keeps the current and previous month only, so CostLens builds the history day by day." :
        s.vendor === "snowflake" ? "Snowflake reports usage in currency by account: compute in credits, storage and data transfer in terabytes, and whether each day was paid from the capacity commitment or as overage." :
        s.vendor === "mongodb" ? "MongoDB Atlas reports in FOCUS 1.3, one report per invoice: instances, backups and data transfer by cluster." :
        "From an uploaded FOCUS file: each row's service, meter (SkuMeter), resource, quantity and billed cost.",
        "The unit price is the cost divided by the quantity, so it includes any discount the vendor gave.")
    ].filter(Boolean));
  }

  // ------------------------------------------------------------ meters: one kind across every vendor
  async function meters(holder) {
    holder.classList.add("aip-overview");
    const r = await read(holder, null);
    if (!r) return;
    const v = r.view;
    if (!v.has_data) return page(holder, null);
    const present = v.kinds.map(k => k.kind);
    if (!present.includes(kindNow)) kindNow = present[0];
    const draw = () => {
      const k = v.kinds.find(x => x.kind === kindNow);
      const rows = v.meters.filter(m => m.kind === kindNow && m.currency === v.currency);
      holder.replaceChildren(
        periods(() => meters(holder)),
        el("div", { class: "ai-periods aip-kinds", role: "group", "aria-label": "Kind of meter" }, v.kinds.map(x =>
          el("button", { class: "ai-period" + (x.kind === kindNow ? " active" : ""), type: "button", "aria-pressed": String(x.kind === kindNow), text: x.label,
            onclick: () => { kindNow = x.kind; draw(); } }))),
        el("div", { class: "kpis azure-kpis" }, U().kpi(k.label, k.cost, `${pct(k.share)} of SaaS spend in ${v.currency}`),
          U().kpi("Vendors", String(k.vendors.length), k.vendors.slice(0, 3).map(x => x.name).join(", ")),
          U().kpi("Meters", String(rows.length), "Each one below, with its quantity and unit price")),
        section(`${k.label} in every vendor`, "Compare what the same kind of usage costs from one vendor to the next.", meterTable(rows, true)));
    };
    draw();
  }

  // ------------------------------------------------------------ uploaded FOCUS files
  async function files(holder) {
    holder.classList.add("aip-overview");
    const r = await read(holder, null);
    if (!r) return;
    const uploaded = r.vendors.filter(x => x.source === "file");
    const t = table([["Vendor"], ["Days"], ["Uploaded"]]);
    const rows = uploaded.map(x => ({ text: x.name, row: el("tr", {}, el("td", {}, link(x.name, x.vendor)),
      el("td", { text: x.first_day ? `${U().fmtDate(x.first_day)} to ${U().fmtDate(x.last_day)}` : "" }), el("td", { text: when(x.refreshed_at) })) }));
    holder.replaceChildren(...[
      el("p", { class: "ai-sub", text: "Any vendor that exports FOCUS (the FinOps Foundation's billing format) can be added by uploading the file. Each upload replaces the days it covers." }),
      rows.length ? section("Vendors from files", null, folded(t, rows, "Find a vendor")) : el("p", { class: "muted", text: "No file uploaded yet." }),
      sampleOn() ? el("p", { class: "muted", text: "Leave sample data to upload a file of your own." }) : uploadForm(holder)
    ].filter(Boolean));
  }
  function uploadForm(holder) {
    const name = el("input", { class: "ai-search", type: "text", maxlength: "60", placeholder: "Vendor name, for example Fastly", "aria-label": "Vendor name" });
    const file = el("input", { type: "file", accept: ".csv,text/csv", "aria-label": "FOCUS file" });
    const note = el("p", { class: "muted", role: "status" });
    const send = el("button", { class: "btn", type: "button", text: "Upload", onclick: async () => {
      const f = file.files && file.files[0];
      if (!name.value.trim() || !f) { note.textContent = "Give the vendor's name and choose a FOCUS file."; return; }
      if (f.size > 5 * 1024 * 1024) { note.textContent = "The file is larger than 5 MB: upload one month at a time."; return; }
      send.disabled = true; note.textContent = "Uploading…";
      try {
        const r = await U().api("/api/saas/upload", { method: "POST", body: { name: name.value.trim(), csv: await f.text() } });
        U().toast(`Uploaded: ${r.uploaded.rows} rows over ${r.uploaded.days} days.`);
        go(r.uploaded.vendor);
      } catch (e) { note.textContent = e.message; send.disabled = false; }
    } });
    return section("Upload a FOCUS file", "Administrators only. CSV, up to 5 MB. Needs at least ChargePeriodStart and BilledCost; ServiceName, SkuMeter, ResourceName, ConsumedQuantity and ConsumedUnit add detail.",
      el("div", { class: "aip-actions" }, name, file, send), note);
  }

  // ------------------------------------------------------------ connecting a vendor
  const STEPS = {
    elastic: ["In Elastic Cloud, create an API key with the Billing admin role for the organization. CostLens only reads cost and usage with it.",
      "Store it in AWS Secrets Manager as costlens/saas/elastic, as JSON: {\"organization_id\": \"…\", \"api_key\": \"…\"}.",
      "Give the site the secret's name (COSTLENS_SAAS_ELASTIC_SECRET). Each deployment is read one day at a time; Elastic Consumption Units count as $1.00."],
    datadog: ["In the parent Datadog organization, create an application key with the usage_read and billing_read scopes, and use an API key of the same organization.",
      "Store both in AWS Secrets Manager as costlens/saas/datadog, as JSON: {\"site\": \"datadoghq.com\", \"api_key\": \"…\", \"app_key\": \"…\"}. Use your own site, such as datadoghq.eu.",
      "Give the site the secret's name (COSTLENS_SAAS_DATADOG_SECRET). Datadog keeps estimated cost for this month and last, so history builds up from the day you connect."],
    snowflake: ["In Snowflake, create a service user with a role that has IMPORTED PRIVILEGES on the SNOWFLAKE database and can read ORGANIZATION_USAGE, and give it a small warehouse.",
      "Generate a programmatic access token for that user. Store it in AWS Secrets Manager as costlens/saas/snowflake, as JSON: {\"account\": \"org-account\", \"token\": \"…\", \"warehouse\": \"…\", \"role\": \"…\"}.",
      "Give the site the secret's name (COSTLENS_SAAS_SNOWFLAKE_SECRET). CostLens runs one fixed query a day on that warehouse, which uses a little of your compute. Contracts signed through a reseller cannot read these views."],
    mongodb: ["In MongoDB Atlas, create a service account in the organization with the Organization Billing Viewer role.",
      "Store it in AWS Secrets Manager as costlens/saas/mongodb, as JSON: {\"org_id\": \"…\", \"client_id\": \"…\", \"client_secret\": \"…\"}.",
      "Give the site the secret's name (COSTLENS_SAAS_MONGODB_SECRET). CostLens asks Atlas for a FOCUS 1.3 report of each invoice."],
  };
  async function connect(holder) {
    holder.classList.remove("aip-overview");
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading what is connected…" }));
    let r;
    try { r = await U().api("/api/saas?days=7"); } catch (e) { r = { vendors: [] }; }
    const by = Object.fromEntries((r.vendors || []).map(x => [x.vendor, x]));
    const cards = Object.entries(STEPS).map(([vendor, steps]) => {
      const s = by[vendor] || { name: vendor, state: "not_connected" };
      return el("article", { class: "aip-connect" }, el("div", { class: "aip-connect-head" }, el("h3", { text: s.name }), statusLine([s])),
        el("ol", { class: "aip-steps" }, steps.map(t => el("li", { text: t }))));
    });
    const any = (r.vendors || []).some(x => x.configured);
    holder.replaceChildren(...[
      el("p", { class: "ai-sub", text: "CostLens reads only billing and usage, with read-only keys you store yourself. It never sees your data in these services." }),
      el("div", { class: "aip-connect-list" }, cards,
        el("article", { class: "aip-connect" }, el("div", { class: "aip-connect-head" }, el("h3", { text: "Any other vendor" })),
          el("p", { text: "If the vendor exports FOCUS, upload the file under Uploaded files. MongoDB Atlas and a growing list of vendors publish it." }),
          el("button", { class: "btn-ghost", type: "button", text: "Upload a file", onclick: () => go("files") }))),
      any ? el("button", { class: "btn", type: "button", text: "Read now", onclick: async e => {
        e.currentTarget.disabled = true;
        try { await U().api("/api/saas/refresh", { method: "POST", body: {} }); U().toast("Read."); connect(holder); }
        catch (err) { U().toast(err.message); e.currentTarget.disabled = false; }
      } }) : null,
      el("div", { class: "aip-actions" }, el("p", { class: "muted", text: "Not ready to connect? Sample data shows what every page does, with made-up figures." }), trySample()),
    ].filter(Boolean));
  }

  window.CostLensSaaS = { page, meters, files, connect, sampleBar, sampleOn };
})();
