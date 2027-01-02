/* CostLens UI. All untrusted text is inserted with textContent, never innerHTML. */
(function () {
  "use strict";
  const C = window.CostCharts;
  const state = { previous: null, seen: null, status: null, dims: null, history: [], view: "chat" };
  const $ = id => document.getElementById(id);
  let cancelVoice = () => {};

  // ------------------------------------------------------------ helpers
  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const k in attrs || {}) {
      const v = attrs[k];
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else if (k === "dataset") Object.assign(n.dataset, v);
      else if (k === "style") n.style.cssText = v; // CSSOM: allowed by the strict CSP
      else n.setAttribute(k, v === true ? "" : v);
    }
    kids.flat(Infinity).forEach(c => { if (c !== null && c !== undefined && c !== false) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  // At most four requests at a time. When the host in front of CostLens is briefly full it answers at once, without an "error"
  // field, before CostLens has seen the request. Requests that only read are then sent again; a change is never sent twice.
  const READS = /^\/api\/(query|dashboard\/plan|ask|ask\/stream)$/;
  class Busy extends Error {}
  const lane = { active: 0, waiting: [] };
  async function request(path, o) {
    // Every call names the workspace, including the streamed answer: AWS and Azure never share data.
    if (path.startsWith("/api/")) o = Object.assign({}, o, { headers: Object.assign({ "X-CostLens-Cloud": state.cloud || "aws" }, o && o.headers) });  // a call may name another cloud: the first page reads each
    if (lane.active >= 4) await new Promise(go => lane.waiting.push(go)); else lane.active++;
    try {
      for (let attempt = 0; ; attempt++) {
        const sent = Date.now(), res = await fetch(path, o);
        if (res.status === 401) { // the session ended: the page itself leads to the sign-in page
          const last = +(sessionStorage.getItem("costlens-signin") || 0);
          if (Date.now() - last > 30000) { sessionStorage.setItem("costlens-signin", String(Date.now())); sessionStorage.removeItem("costlens-entered"); location.reload(); }  // after signing in again: the first page
        }
        if ([429, 500, 502, 503].includes(res.status) && Date.now() - sent < 5000) {
          const busy = await res.clone().json().then(d => !d || !d.error, () => true);
          if (busy && (attempt === 5 || !(o.method === undefined || o.method === "GET" || READS.test(path)))) throw new Busy("CostLens is busy. Nothing was changed. Try again in a moment.");
          if (busy) { await new Promise(go => setTimeout(go, 400 * 2 ** attempt + Math.random() * 300)); continue; }
        }
        return res;
      }
    } finally { const next = lane.waiting.shift(); if (next) next(); else lane.active--; }
  }
  async function api(path, opts) {
    const o = Object.assign({ headers: {} }, opts || {});
    if (o.body !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(o.body); }
    let res;
    try { res = await request(path, o); } catch (e) { throw e instanceof Busy ? e : new Error("Cannot reach the CostLens server. Is it still running?"); }
    let data = null;
    try { data = await res.json(); } catch (e) { /* non-JSON */ }
    if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
    return data;
  }
  function toast(msg) {
    const t = $("toast");
    t.textContent = msg; t.hidden = false;
    clearTimeout(toast._t); toast._t = setTimeout(() => { t.hidden = true; }, 2600);
  }
  const icon = {
    logo: () => svgIcon('<circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="2.2"/><path d="M15.5 15.5 21 21" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>', "0 0 24 24"),
    pin: () => svgIcon('<path d="M7 2h6l-1 5 3 3H5l3-3-1-5zM10 10v8" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linejoin="round" stroke-linecap="round"/>'),
    dl: () => svgIcon('<path d="M10 3v10M6 9l4 4 4-4M4 16h12" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'),
    table: () => svgIcon('<rect x="3" y="4" width="14" height="12" rx="2" stroke="currentColor" stroke-width="1.6" fill="none"/><path d="M3 8h14M3 12h14M8 4v12" stroke="currentColor" stroke-width="1.4"/>'),
    chart: () => svgIcon('<path d="M4 16V9M8 16V5M12 16v-5M16 16V7" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>'),
    x: () => svgIcon('<path d="M5 5l10 10M15 5 5 15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'),
  };
  function svgIcon(inner, vb) {
    const t = document.createElement("template");
    t.innerHTML = `<svg viewBox="${vb || "0 0 20 20"}" aria-hidden="true">${inner}</svg>`; // static markup only
    return t.content.firstChild;
  }
  function addDays(iso, n) { const d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
  function monthStart(iso) { return iso.slice(0, 8) + "01"; }
  function addMonths(iso, n) { const d = new Date(monthStart(iso) + "T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() + n); return d.toISOString().slice(0, 10); }
  function fmtDate(iso) { if (!iso) return "—"; const [y, m, d] = iso.slice(0, 10).split("-"); return `${+d} ${["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][+m - 1]} ${y}`; }
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  /* "15 December at 17:24 UTC" in a sentence -> the same moment in the reader's own time zone. */
  function localTimes(text) {
    return String(text).replace(/\b(\d{1,2}) ([A-Z][a-z]+)( \d{4})?( at|,)? (\d\d):(\d\d) UTC\b/g, (all, day, month, year, _at, hour, minute) => {
      const m = MONTHS.indexOf(month), now = new Date();
      if (m < 0) return all;
      let t = new Date(Date.UTC(year ? +year : now.getUTCFullYear(), m, +day, +hour, +minute));
      if (!year && t - now > 864e5) t = new Date(Date.UTC(now.getUTCFullYear() - 1, m, +day, +hour, +minute));
      const two = n => String(n).padStart(2, "0");
      return `${t.getDate()} ${MONTHS[t.getMonth()]}${year ? " " + t.getFullYear() : ""} at ${two(t.getHours())}:${two(t.getMinutes())} your time`;
    });
  }
  function fmtTs(iso) { if (!iso) return "—"; return fmtDate(iso) + " " + iso.slice(11, 16) + " UTC"; }
  function pctClass(p) { if (p === null || p === undefined) return ""; return p.startsWith("-") ? "down" : "up"; }
  function statusPill(st) { return h("span", { class: "status-pill st-" + st, text: st.replace(/_/g, " ") }); }

  function parseCostBreakdown(message) {
    if (typeof message !== "string" || !/\bbreakdown\b/i.test(message)) return null;
    const totalMatch = message.match(/^\s*(?:\*\*)?Total(?:\s+[^:\n*]+)?(?:\*\*)?\s*:\s*\*{0,2}\$([\d,]+(?:\.\d{1,2})?)\*{0,2}/im);
    if (!totalMatch) return null;
    const totalCents = Math.round(Number(totalMatch[1].replace(/,/g, "")) * 100);
    if (!Number.isSafeInteger(totalCents) || totalCents <= 0) return null;

    const groupingMatch = message.match(/\bby\s+(service|usage type)\b/i);
    if (!groupingMatch) return null;
    const periodMatch = message.match(/\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})\b/i);
    const heading = message.split(/\r?\n/).find(line => /\bby\s+(service|usage type)\b/i.test(line));
    const title = heading ? heading.replace(/^\s*(?:Visualize:\s*)?/i, "").replace(/:?\s*$/, "") : "";
    const entries = [];
    const names = new Set();
    const entryPattern = /^\s*[-•]\s+(?:\*\*)?(.+?)(?:\*\*)?\s*:\s*\*{0,2}\$([\d,]+(?:\.\d{1,2})?)\*{0,2}\s*$/gm;
    let match;
    while ((match = entryPattern.exec(message))) {
      const name = match[1].trim();
      const key = name.toLocaleLowerCase();
      const cents = Math.round(Number(match[2].replace(/,/g, "")) * 100);
      if (!name || key === "total" || names.has(key) || !Number.isSafeInteger(cents) || cents < 0) return null;
      names.add(key);
      entries.push({ name, cents });
    }
    if (!entries.length) return null;

    const listedCents = entries.reduce((sum, entry) => sum + entry.cents, 0);
    if (!Number.isSafeInteger(listedCents) || listedCents > totalCents) return null;
    return {
      entries: entries.sort((a, b) => b.cents - a.cents),
      listedCents,
      totalCents,
      unitemizedCents: totalCents - listedCents,
      groupLabel: groupingMatch[1].toLowerCase(),
      periodLabel: periodMatch ? `${periodMatch[1]} ${periodMatch[2]}` : "",
      title,
      billingFinalityUnknown: /billing finality.{0,80}unknown|finality is unknown/i.test(message),
    };
  }

  function textBreakdownCard(data) {
    const total = data.totalCents;
    const rows = data.entries.slice();
    if (data.unitemizedCents > 0) rows.push({ name: "Unitemized difference*", cents: data.unitemizedCents });
    const money = cents => "$" + (cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const share = cents => (cents / total * 100).toFixed(2) + "%";
    const top = data.entries[0];
    const group = data.groupLabel === "usage type" ? "usage type" : "service";
    const title = data.title || `Cost by ${group}`;
    const heading = h("div", { class: "card-head" },
      h("div", {}, h("div", { class: "card-title", text: title }),
        h("div", { class: "card-range", text: data.periodLabel ? `${data.periodLabel} · From answer text` : "From answer text" })));
    const kpis = h("div", { class: "kpis" },
      kpi("Total", money(total), data.billingFinalityUnknown ? "Billing finality unknown" : "As stated in the answer"),
      kpi("Largest " + group, top.name, `${money(top.cents)} · ${share(top.cents)}`),
      kpi("Listed items", money(data.listedCents), `${data.entries.length} ${group}${data.entries.length === 1 ? "" : "s"} · ${share(data.listedCents)}`));
    const chartTitle = h("div", { class: "section-title", text: "Spend ranked by " + group });
    const chart = h("div", { style: "padding:0 12px 4px" });
    const chartRows = rows.map(row => ({ key: row.name, name: row.name, total: row.cents / 100 }));
    requestAnimationFrame(() => C.render(chart, {
      kind: "explore", chart: "hbar", title, buckets: ["total"], series: chartRows,
    }, "hbar"));

    const table = h("table", { class: "tbl" },
      h("thead", {}, h("tr", {}, h("th", { text: group === "service" ? "Service" : "Usage type" }),
        h("th", { class: "num", text: "Cost" }), h("th", { class: "num", text: "Share" }))),
      h("tbody", {}, rows.map(row => h("tr", {},
        h("td", { text: row.name }), h("td", { class: "num", text: money(row.cents) }),
        h("td", { class: "num", text: share(row.cents) })))),
      h("tfoot", {}, h("tr", {}, h("td", { text: "Total" }),
        h("td", { class: "num", text: money(total) }), h("td", { class: "num", text: "100.00%" }))));
    const note = data.billingFinalityUnknown
      ? "Billing finality is unknown; the data may be incomplete or change."
      : "This chart is based on the figures stated in the answer.";
    const card = h("div", { class: "card" }, heading, kpis, chartTitle, chart,
      h("div", { class: "tbl-wrap" }, table),
      data.unitemizedCents > 0
        ? h("div", { class: "notice neutral", text: `* Unitemized difference is calculated as total minus listed items; it is not a reported ${group}.` })
        : null,
      h("div", { class: "notice neutral", text: note }),
      h("p", { class: "composer-note", style: "text-align:left;margin:10px 16px 14px", text: "Amounts extracted from the answer text; this view does not independently verify them against billing data." }));
    return card;
  }

  // Two dates in place of a preset. `to` is the last day shown. Nothing is asked until both dates make sense.
  function datePair(from, to, change, opts = {}) {
    const last = opts.max || (state.status && state.status.reference_date) || new Date().toISOString().slice(0, 10);
    const box = (label, value) => { const i = h("input", { type: "date", "aria-label": label, max: last, ...(opts.min ? { min: opts.min } : {}) }); i.value = value || ""; return i; };
    const a = box("From", from), b = box("To", to), note = h("small", { class: "date-pair-note", role: "status" });
    const go = () => {
      if (!a.value || !b.value) return;
      const wrong = a.value > b.value ? "The first date is after the last date." : b.value > last ? `Choose dates up to ${fmtDate(last)}.` : opts.min && a.value < opts.min ? `Choose dates from ${fmtDate(opts.min)}.` : "";
      note.textContent = wrong;
      if (!wrong) change(a.value, b.value);
    };
    a.addEventListener("change", go); b.addEventListener("change", go);
    return h("div", { class: "date-pair" }, h("label", {}, h("span", { text: "From" }), a), h("label", {}, h("span", { text: "To" }), b), note);
  }
  // ------------------------------------------------------------ presets
  function presets() {
    const ref = (state.status && state.status.reference_date) || new Date().toISOString().slice(0, 10);
    const ms = monthStart(ref);
    return [
      ["last7", "Last 7 days", addDays(ref, -7), ref],
      ["last30", "Last 30 days", addDays(ref, -30), ref],
      ["last90", "Last 90 days", addDays(ref, -90), ref],
      ["mtd", "This month", ms, ref],
      ["lastm", "Last month", addMonths(ms, -1), ms],
      ["last3m", "Last 3 months", addMonths(ms, -3), ms],
    ];
  }

  // ------------------------------------------------------------ sidebar / status
  function renderDataCard() {
    const s = state.status, card = $("dataCard");
    card.textContent = "";
    if (!s) { card.appendChild(h("div", { class: "muted", text: "Data status unavailable." })); return; }
    const head = h("div", { class: "dc-head" }, "Data");
    const azure = state.cloud === "azure", gcp = state.cloud === "gcp", cur = s.sources.find(x => x.key === (azure ? "azure_cost" : gcp ? "gcp_cost" : "cur2"));
    const missing = s.coverage.periods.filter(p => p.status === "missing").map(p => p.period);
    card.append(...[head,
      h("div", { class: "row" }, "Data through", h("b", { text: fmtDate(s.data_through) })),
      h("div", { class: "row" }, azure ? "Subscriptions" : gcp ? "Projects" : "Accounts", h("b", { text: String(s.accounts.length) })),
      h("div", { class: "row" }, azure ? "Cost export" : gcp ? "Billing export" : "CUR 2.0", h("b", { text: cur && cur.state === "connected" ? "Loaded" : "No data" })),
      h("div", { class: "row" }, "Other sources", h("b", { text: `${s.sources.filter(x => x.state === "not_connected").length} not connected` })),
      missing.length ? h("div", { class: "row" }, "Missing months", h("b", { class: "up", text: missing.join(", ") })) : null,
      s.delivery_issues.length ? h("div", { class: "row" }, "Rejected deliveries", h("b", { class: "up", text: String(s.delivery_issues.length) })) : null,
      h("button", { class: "link", type: "button", text: "View coverage and deliveries →", onclick: () => showView("data") })].filter(Boolean));
    $("composerNote").textContent = s.model.mode === "model"
      ? "An AI model chooses read-only tools and writes the answer. Every number comes from tool results over your billing data."
      : "Numbers are computed by code from CUR line items. No AI model is used in this mode.";
  }
  async function loadStatus() {
    try {
      state.status = await api("/api/status"); state.azureDown = null; state.gcpDown = null; $("signOut").hidden = !state.status.sign_out;
      if (state.status.state === "no_access") {  // this person was not given this cloud's workspace: nothing of it is shown
        state.status = null;
        if (["aws", "azure", "gcp"].includes($("app").dataset.workspace)) window.CostLensWorkspaces.leave();  // back to the first page, which lists theirs
        return;
      }
    }
    catch (e) {
      state.status = null; $("dataCard").textContent = ""; $("dataCard").appendChild(h("div", { class: "notice error", text: e.message }));
      if ($("app").dataset.workspace === "azure") state.azureDown = e.message;  // the Azure workspace shows how to connect instead
      if ($("app").dataset.workspace === "gcp") state.gcpDown = e.message;  // by the workspace, not the cloud a page of the AI providers workspace names
      return;
    }
    renderDataCard();
  }
  async function refreshPinCount() {
    try { const n = (await api("/api/dashboards")).dashboards.length; $("pinCount").textContent = n ? String(n) : ""; } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------ views
  const VISUALIZE = ["chat", "explorer", "kpis", "virtual", "showback"];  // the tabs of the Visualize section. What-if is part of Optimize and Topology part of Memory (owner's decisions, 1 January 2027). AI costs are in the AI providers workspace (2 January 2027)
  // The pages that work on Azure data. The Azure workspace shows the same menu as AWS; the others say what is coming.
  // The Azure overview page ("azure") has no tab: Ask shows the month at a glance. It opens only to say Azure is not connected yet.
  const AZURE_VIEWS = ["home", "k8sws", "aiws", "saasws", "chat", "explorer", "whatif", "kpis", "virtual", "showback", "topology", "dashboards", "data", "conversations", "reports", "memory", "optimize", "decisions", "rules", "commitments", "govern", "anomalies", "actions", "budgets", "runs", "workflow"];
  const AZURE_SOON = {};  // every page works in the Azure workspace (23 December 2026)
  const AZURE_LABELS = { account: "Subscription", region: "Location", usage_type: "Meter", line_item_type: "Charge type", operation: "Meter subcategory", resource_group: "Resource group" };
  // The pages built for Google Cloud so far. Every other page says it is coming and shows nothing, so no AWS or Azure figure appears there.
  // The GCP overview ("gcp") has no tab, as for Azure: Ask shows the month at a glance. It opens to say GCP is not connected yet.
  const GCP_VIEWS = ["home", "k8sws", "aiws", "saasws", "chat", "explorer", "whatif", "kpis", "virtual", "showback", "topology", "dashboards", "data", "conversations", "reports", "memory", "gcp", "optimize", "decisions", "rules", "commitments", "govern", "actions", "anomalies", "budgets", "runs", "workflow"];
  const GCP_LABELS = { account: "Project", region: "Location", usage_type: "SKU", line_item_type: "Cost type", operation: "Pricing model" };
  const cloudName = () => ({ azure: "Azure", gcp: "Google Cloud" })[state.cloud] || "AWS";
  // AWS, Azure and GCP are separate workspaces: each has its own pages, and no AWS page opens while another cloud is chosen.
  const CLOUDS = ["aws", "azure", "gcp"];
  function chatLink() {
    try {
      const p = new URLSearchParams(location.search), cloud = p.get("ask"), question = (p.get("q") || "").trim().slice(0, 500);
      return CLOUDS.includes(cloud) && question ? { cloud, question } : null;
    } catch (e) { return null; }
  }
  function readCloud() { try { const c = localStorage.getItem("costlens-cloud"); return CLOUDS.includes(c) ? c : "aws"; } catch (e) { return "aws"; } }
  function setCloud(c, quiet) {
    if (!CLOUDS.includes(c)) return;
    state.cloud = c;
    try { localStorage.setItem("costlens-cloud", c); } catch (e) { /* storage is optional */ }
    $("app").dataset.cloud = c;
    $("topbarKicker").textContent = cloudName();  // the workspace this page is in
    $("question").placeholder = `Ask about your ${cloudName()} costs…`;
    document.querySelector('label[for="question"]').textContent = `Ask about your ${cloudName()} costs`;
    // Each cloud is its own workspace: its own data, conversations, dashboards and business groups. Start it fresh.
    if (!quiet) { window.CostLensWorkspaces.mark(c); try { sessionStorage.removeItem("costlens-thread"); } catch (e) { /* optional */ } location.replace(location.pathname); }
  }
  // The AI providers workspace shows pages of each cloud (its AI bill, its AI recommendations): the calls of such a page name that cloud.
  function useCloud(c) { if (CLOUDS.includes(c)) state.cloud = c; }
  function showView(v, id) {
    if (v === "aicost") { window.CostLensWorkspaces.openAi(state.cloud); return; }  // every AI cost is in the AI providers workspace: this cloud's own AI bill is a page of it
    const gcp = state.cloud === "gcp";
    if (!gcp && v === "gcp") v = "chat";
    if (state.cloud === "azure" && !AZURE_VIEWS.includes(v) && !AZURE_SOON[v]) v = "chat";
    else if (state.cloud !== "azure" && v === "azure") v = "chat";
    if (state.cloud === "azure" && state.azureDown && v !== "azure") v = "azure";  // nothing to show until the Azure export is connected
    if (gcp && state.gcpDown && v !== "gcp") v = "gcp";  // nothing to show until the billing export is connected
    if (v !== "chat") cancelVoice();
    state.view = v;
    const soon = (state.cloud === "azure" && AZURE_SOON[v]) || (gcp && !GCP_VIEWS.includes(v));  // a module not built for this cloud yet: say so, never show AWS figures
    ["chat", "explorer", "whatif", "kpis", "virtual", "showback", "topology", "dashboards", "data", "optimize", "commitments", "govern", "anomalies", "budgets", "conversations", "reports", "memory", "runs", "actions", "workqueue", "decisions", "rules", "workflow", "azure", "gcp", "home", "k8sws", "aiws", "saasws"].forEach(x => { $("view-" + x).hidden = soon || x !== v; });
    $("view-soon").hidden = !soon;
    document.querySelectorAll(".nav-item[data-view]").forEach(b => b.classList.toggle("active", b.dataset.view === (VISUALIZE.includes(v) || v === "gcp" ? "chat" : v === "workqueue" || v === "decisions" || v === "rules" || v === "whatif" ? "optimize" : v === "topology" ? "memory" : v)));  // the work queue and What-if are part of Optimize
    $("visualizeTabs").hidden = !VISUALIZE.includes(v);
    $("visualizeTabs").querySelectorAll("[data-tab]").forEach(b => {
      b.classList.toggle("active", b.dataset.tab === v);
      if (b.dataset.tab === v) { b.setAttribute("aria-current", "page"); b.parentNode.scrollLeft = b.offsetLeft - b.parentNode.offsetLeft - 40; } else b.removeAttribute("aria-current");
    });
    $("topbarKicker").textContent = v === "home" ? "CostLens" : v === "k8sws" ? "Kubernetes" : v === "aiws" ? "AI providers" : v === "saasws" ? "SaaS" : cloudName();  // the workspace; the way out is All workspaces
    $("topbarTitle").textContent = { chat: "Visualize", explorer: "Cost explorer", whatif: "What-if", kpis: "KPI dashboard", virtual: "Business groups", showback: "Show/chargeback", topology: "Memory", dashboards: "Saved dashboards", data: "Data & coverage",
                                     conversations: "Conversations", reports: "Reports", memory: "Memory", runs: "Agent runs", actions:"Actions",workqueue:"Work queue",decisions:"Savings logbook",rules:"Optimize rules",workflow:"Workspace tools",
                                     azure: "Overview", gcp: "Overview", home: "Workspaces", k8sws: "Overview", aiws: "Overview", saasws: "Overview", optimize: "Optimize", commitments: "Commitments", govern: "Govern", anomalies: "Anomalies", budgets: "Budgets & forecasting" }[v];
    $("app").classList.remove("nav-open");
    C.hideTip();
    if (v === "dashboards") { if (id === "board") setLink(null); else if (id) openDashboard(id); else renderDashboards(); } else setLink(null);
    window.CostCharts.setCurrency(state.cloud === "azure" ? (state.status && state.status.currency) || "INR" : gcp ? (state.status && state.status.currency) || "USD" : "USD");
    if (soon) { renderSoon(v); return; }
    if (v === "azure") { window.CostLensAzure.render(); return; }
    if (v === "gcp") { window.CostLensGcp.render(); return; }
    if (v === "explorer") window.CostLensExplorer.page(ask);
    if (v === "whatif") window.CostLensWhatIf.page();
    if (v === "kpis") window.CostLensKpis.render();
    if (v === "virtual") window.CostLensVirtual.render();
    if (v === "showback") window.CostLensShowback.render();
    if (v === "topology") window.CostLensTopology.page();
    if (v === "data") renderDataPage();
    if (v === "conversations") window.CostLensAgent.renderConversations();
    if (v === "reports") window.CostLensAgent.renderReports();
    if (v === "memory") window.CostLensAgent.renderMemory();
    if (v === "runs") window.CostLensAgent.renderRuns();
    if (v === "actions") window.CostLensActions.render();
    if (v === "workqueue") window.CostLensWorkflow.renderActions();
    if (v === "decisions") window.CostLensDecisions.render();
    if (v === "rules") window.CostLensRules.render();
    if (v === "optimize") window.CostLensOptimize.render();
    if (v === "commitments") window.CostLensCommitments.render();
    if (v === "govern") window.CostLensGovern.render();
    if (v === "anomalies") window.CostLensFeatures.renderAnomalies();
    if (v === "budgets") window.CostLensFeatures.renderBudgets();
    if (v === "chat") $("question").focus();
  }

  function renderSoon(v) {
    const page = $("soonPage");
    page.textContent = "";
    page.append(h("div", { class: "page-head" }, h("h2", { text: $("topbarTitle").textContent })),
      h("div", { class: "azure-empty" },
        h("p", { class: "azure-state", text: "Coming for " + cloudName() }),
        state.cloud === "azure" ? h("p", { text: AZURE_SOON[v] }) : h("p", { text: "This page is being built for Google Cloud next. The overview and the cost explorer already read your GCP bill." }),
        h("p", { class: "muted", text: `Until then this page stays empty here, so no AWS figure is ever shown in the ${cloudName()} workspace.` }),
        h("div", { class: "azure-actions" },
          state.cloud === "gcp" ? h("button", { class: "btn-secondary", type: "button", text: "Open the overview", onclick: () => showView("gcp") })
            : h("button", { class: "btn-secondary", type: "button", text: "Ask about Azure costs", onclick: () => showView("chat") }),
          h("button", { class: "btn-ghost", type: "button", text: "All workspaces", onclick: () => window.CostLensWorkspaces.leave() }))));
  }

  // ------------------------------------------------------------ chat
  // Questions customers ask, by role. Each one builds a live dashboard from AWS billing data.
  const ROLE_QUESTIONS = [
    ["Executives", ["Top 10 spending accounts last month", "Which services went up compared to last month?", "Total spend month over month", "Total tax paid in the last 3 months", "Cost by region last month", "EDP discounts received last month"]],
    ["Finance", ["Cost split by charge type last month", "Total tax paid in the last 3 months", "Credits received in the last 3 months", "Refunds received in the last 3 months", "Amortized cost by account last month", "Cost by account month over month"]],
    ["Product owners", ["Cost by product last month", "Cost by team month over month", "Tagged vs untagged spend last month", "Cost by environment last month", "Top 20 untagged resources with the highest cost", "Networking cost by service in the last 3 months"]],
    ["FinOps", ["Cost by pricing model last month", "Top 10 resources by daily spend", "Compute cost last month", "Cost by usage type last month", "Top 20 untagged resources with the highest cost", "Why did cost increase last month?"]],
    ["Engineering", ["EC2 cost by account last month", "What if I stop EC2 at night and on weekends?", "NAT gateway cost by account and region month over month", "Daily Bedrock cost by account", "Top 10 S3 buckets by cost", "RDS cost by usage type last month", "Top 20 EBS volumes by cost"]],
  ];
  // The same questions for an Azure bill.
  const AZURE_ROLE_QUESTIONS = [
    ["Executives", ["Top 10 subscriptions by cost last month", "Which services went up compared to last month?", "Total spend month over month", "Cost by resource group last month", "Cost by location last month", "Top 10 resources by cost last month"]],
    ["Finance", ["Cost split by charge type last month", "Cost by subscription month over month", "Cost by service last month", "Daily cost for the last 30 days", "Cost by resource group month over month"]],
    ["Product owners", ["Cost by resource group last month", "Cost by team month over month", "Tagged vs untagged spend last month", "Cost by environment last month", "Top 20 untagged resources with the highest cost"]],
    ["FinOps", ["Cost by meter last month", "Top 10 resources by daily spend", "Cost by service last month", "Cost by location last month", "Top 20 untagged resources with the highest cost", "Why did cost increase last month?"]],
    ["Engineering", ["Virtual machines cost by resource group last month", "Storage cost by meter last month", "Top 20 resources by cost", "Daily cost by service for the last 30 days", "Bandwidth cost by location month over month"]],
  ];
  const AZURE_STARTERS = ["Show cost by service for last month", "Cost by resource group last month", "Why did cost increase last month?",
                          "Daily cost by service for the last 30 days", "Top 10 resources by cost", "Which services went up compared to last month?"];
  // ...and for a Google Cloud bill.
  const GCP_ROLE_QUESTIONS = [
    ["Executives", ["Top 10 projects by cost last month", "Which services went up compared to last month?", "Total spend month over month", "Cost by location last month", "Credits received last month", "Top 10 resources by cost last month"]],
    ["Finance", ["Cost by project month over month", "Cost before and after credits last month", "Cost split by cost type last month", "Cost by pricing model last month", "Daily cost for the last 30 days"]],
    ["Product owners", ["Cost by label team last month", "Cost by label env last month", "Cost by project last month", "Top 20 resources by cost", "Cost by service last month"]],
    ["FinOps", ["Cost by SKU last month", "Cost by pricing model last month", "Top 10 resources by daily spend", "Cost by location last month", "Why did cost increase last month?"]],
    ["Engineering", ["Compute Engine cost by SKU last month", "Cloud Storage cost by SKU last month", "Top 20 resources by cost", "Daily cost by service for the last 30 days", "Networking cost by location month over month"]],
  ];
  const GCP_STARTERS = ["Show cost by service for last month", "Cost by project last month", "Why did cost increase last month?",
                        "Daily cost by service for the last 30 days", "Top 10 resources by cost", "Cost before and after credits last month"];
  const roleQuestions = () => state.cloud === "azure" ? AZURE_ROLE_QUESTIONS : state.cloud === "gcp" ? GCP_ROLE_QUESTIONS : ROLE_QUESTIONS;
  const STARTERS = [
    "Show cost by service for last month",
    "What if I stop EC2 at night and on weekends?",
    "Who changed something in the last 7 days?",
    "Why did cost increase last month?",
    "Daily EC2 cost by account for the last 30 days",
    "How can I reduce EC2 cost?",
    "Any cost anomalies in the last 90 days?",
    "Which services went up compared to last month?",
  ];
  // A new account has no earlier months yet: ask about this month, and leave out questions that need a month to compare with.
  function fitPeriod(questions) {
    const s = state.status, ref = s && s.reference_date;
    if (!ref || !s.data_from || s.data_from < monthStart(ref)) return questions;
    return [...new Set(questions.filter(q => !/^why did|compared|went up/i.test(q)).map(q => q.replace(/(in )?(the )?last (month|\d+ months)|month over month/i, "this month")))];
  }
  function renderStarters() {
    const box = $("starterSuggestions"), tabs = $("roleTabs");
    let role = state.role;
    try { role = role || localStorage.getItem("costlens-role"); } catch (e) { /* storage is optional */ }
    box.textContent = "";
    tabs.textContent = "";
    roleQuestions().forEach(([name]) => tabs.appendChild(h("button", { class: "role-tab", type: "button", "aria-pressed": String(name === role), text: name, onclick: () => {
      state.role = name === role ? "" : name;
      try { localStorage.setItem("costlens-role", state.role); } catch (e) { /* storage is optional */ }
      renderStarters();
    } })));
    const tile = (q, run, cls) => h("button", { class: "suggestion" + (cls || ""), type: "button", onclick: run }, picture(q), h("span", { text: q }));
    const chosen = roleQuestions().find(([name]) => name === role);
    if (chosen) {
      box.appendChild(tile(`Open the ${chosen[0]} dashboard`, () => openBoard(BOARD_FOR[chosen[0]]), " ready"));
      fitPeriod(chosen[1]).slice(0, 5).forEach(q => box.appendChild(tile(q, () => ask(q))));
      return;
    }
    const starters = state.cloud === "azure" ? AZURE_STARTERS : state.cloud === "gcp" ? GCP_STARTERS : state.status && state.status.backend === "cloud" ? STARTERS.slice(0, 5).concat(["Show available storage metrics"]) : STARTERS.slice(0, 6);
    fitPeriod(starters).forEach(q => box.appendChild(tile(q, () => ask(q))));
  }
  // A small picture of the kind of answer a question gives: [shape, x, y, width, height, colour].
  const PICTURES = [
    [/dashboard$/i, [[2, 2, 11, 14, 1], [15, 2, 11, 7, 2], [15, 11, 11, 15, 3], [2, 18, 11, 8, 4]]],
    [/^what if/i, [[3, 4, 9, 22, 1], [16, 14, 9, 12, 5]]],
    [/^who/i, [[9, 3, 10, 10, 3, 5], [4, 16, 20, 10, 3, 5]]],
    [/^why|compared|went up|anomal/i, [[2, 15, 5, 11, 1], [9, 10, 5, 8, 2], [16, 5, 5, 8, 2], [23, 5, 4, 21, 1]]],
    [/daily|month over month|in the last/i, [[2, 17, 4, 9, 1], [8, 13, 4, 13, 1], [14, 15, 4, 11, 1], [20, 5, 4, 21, 1], [2, 13, 4, 4, 2], [8, 8, 4, 5, 2], [14, 11, 4, 4, 2]]],
    [/^top \d+|reduce/i, [[2, 4, 24, 5, 1], [2, 12, 16, 5, 1], [2, 20, 9, 5, 1]]],
    [/tagged|owner/i, [[2, 10, 7, 9, 1], [10, 10, 16, 9, 0]]],
    [/./, [[2, 3, 13, 23, 1], [17, 3, 9, 13, 2], [17, 18, 9, 8, 4]]],
  ];
  function picture(q) {
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 28 28"); svg.setAttribute("aria-hidden", "true"); svg.setAttribute("class", "picture");
    PICTURES.find(([match]) => match.test(q))[1].forEach(([x, y, width, height, colour, rx]) => {
      const r = document.createElementNS(NS, "rect");
      for (const [k, v] of Object.entries({ x, y, width, height, rx: rx || 1.5, class: "p" + colour })) r.setAttribute(k, v);
      svg.append(r);
    });
    return svg;
  }
  // Explanations stay one click away, so that a page starts with what it shows.
  const how = (title, ...lines) => h("details", { class: "how" }, h("summary", { text: title }), lines.flat().filter(Boolean).map(x => typeof x === "string" ? h("p", { text: x }) : x));
  function newConversation() {
    cancelVoice();
    state.previous = null; state.seen = null; state.whatif = null; state.activity = null; state.history = []; state.conversationId = null;
    const th = $("thread");
    [...th.children].forEach(c => { if (c.id !== "emptyState") c.remove(); });
    $("emptyState").hidden = false;
    renderHistory();
    showView("chat");
  }
  function renderHistory() {
    const ol = $("history");
    ol.textContent = "";
    $("historyWrap").hidden = state.history.length === 0;
    state.history.forEach(item => ol.appendChild(h("li", {}, h("button", { type: "button", title: item.q, text: item.q,
      onclick: () => { showView("chat"); item.el.scrollIntoView({ behavior: "smooth", block: "start" }); } }))));
  }
  function scrollToBottom() { const th = $("thread"); th.scrollTop = th.scrollHeight; }

  async function askStream(payload, onStep) {
    const res = await request("/api/ask/stream", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    if (!res.ok || !res.body) { let d = null; try { d = await res.json(); } catch (e) { /* non-JSON */ } throw new Error((d && d.error) || `Request failed (${res.status})`); }
    const reader = res.body.getReader(), decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) throw new Error("The answer stopped before it finished. Try again.");
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === "step") onStep(event.text);
        if (event.type === "error") throw new Error(event.error);
        if (event.type === "done") return event.response;
      }
    }
  }

  async function openConversation(id) {
    newConversation();
    const c = await api("/api/conversations/" + id).catch(e => { toast(e.message); return null; });
    if (!c) return;
    state.conversationId = c.id;
    $("emptyState").hidden = true;
    c.messages.forEach(m => $("thread").append(m.role === "user"
      ? h("div", { class: "msg msg-user" }, h("div", { class: "bubble", text: m.text }))
      : h("div", { class: "msg msg-assistant" }, h("div", { class: "avatar" }, icon.logo()), h("div", { class: "msg-body" }, h("p", { class: "msg-text inv-answer", text: m.text })))));
    scrollToBottom();
  }

  // view: an exact query to open instead of reading the question, used by the first screen.
  async function ask(question, view) {
    question = (question || "").trim();
    if (!question) return;
    cancelVoice();
    showView("chat");
    $("emptyState").hidden = true;
    const userMsg = h("div", { class: "msg msg-user" }, h("div", { class: "bubble", text: question }));
    const body = h("div", { class: "msg-body" },
      h("div", { class: "thinking" }, h("span", { class: "dots" }, h("span"), h("span"), h("span")), "Reading cost data…"));
    const asst = h("div", { class: "msg msg-assistant" }, h("div", { class: "avatar" }, icon.logo()), body);
    $("thread").append(userMsg, asst);
    state.history.push({ q: question, el: userMsg });
    renderHistory();
    scrollToBottom();
    try {
      const payload = { question, previous: state.previous, seen: state.seen, conversation_id: state.conversationId };
      if (view && view.anomaly) { // Root cause on the Anomalies page: the AI model is given that finding and drills into the bill
        state.whatif = null; state.activity = null;
        delete payload.seen;
        payload.anomaly_id = view.anomaly;
        const resp = await askStream(payload, text => { const t = body.querySelector(".thinking"); if (t) t.lastChild.textContent = text; });
        if (resp.conversation_id) state.conversationId = resp.conversation_id;
        body.textContent = "";
        asst.classList.add("msg-wide");
        renderAssistant(body, resp);
        userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      const live = state.status && state.status.model.mode === "model";
      // Plan first: the dashboard builds from billing data and does not wait for, or depend on, the model.
      const plan = view && view.scenario ? { status: "whatif", scenario: view.scenario } : await api("/api/dashboard/plan", { method: "POST", body: view ? { query: view.query, title: question.replace(/^Why did (.*) change\?$/, "What changed in $1"), asked: view.asked } : { ...payload, whatif: state.whatif, activity: state.activity } }).catch(() => null);
      if (plan && plan.conversation_id) state.conversationId = plan.conversation_id;
      if (plan && plan.status === "activity") {
        asst.classList.add("msg-wide");
        const last = state.activity;
        await window.CostLensActivity.render(body, question, { last, onActivity: a => { state.activity = a; } });
        userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      state.activity = null;
      if (plan && plan.status === "aicost") {
        state.whatif = null;
        asst.classList.add("msg-wide");
        await window.CostLensAiCost.render(body, { only: plan.section, days: plan.days });
        userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      if (plan && plan.status === "whatif") {
        asst.classList.add("msg-wide");
        await window.CostLensWhatIf.render(body, plan.scenario, { question, onScenario: s => { state.whatif = s; } });
        userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      state.whatif = null; // a new subject: "and at night?" no longer means the last what-if
      const elsewhere = plan && plan.status === "module" && plan.view === "commitments" && !live; // fixed rules cannot read commitments
      if (plan && (elsewhere || plan.status === "unavailable" || plan.status === "not_in_bill" || plan.status === "no_data")) {
        body.textContent = "";
        window.CostLensDashboard.explain(body, plan, ask);
        if (elsewhere) body.appendChild(h("div", { class: "followups" }, h("button", { class: "btn", type: "button", text: "Open " + plan.label, onclick: () => showView(plan.view) })));
        userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      if (plan && plan.status === "ok") {
        body.textContent = "";
        asst.classList.add("msg-wide");
        const holder = h("div"), note = h("div", { class: "dash-answer" });
        body.append(holder, note);
        window.CostLensDashboard.render(holder, plan, { onQuery: (q, seen) => {
          if (seen.items && state.previous !== q) return; // an older dashboard finished after a newer question
          state.previous = q; state.seen = seen;
        } });
        userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
        // The model cannot query business groups yet: the dashboard answers from the bill on its own.
        if (!live || JSON.stringify(plan.query).includes('"vtag:')) return;
        payload.previous = plan.query; // the written answer explains the dashboard above it
        delete payload.seen;
        const thinking = h("div", { class: "thinking" }, h("span", { class: "dots" }, h("span"), h("span"), h("span")), "Writing the explanation…");
        note.appendChild(thinking);
        try {
          const resp = await askStream(payload, text => { thinking.lastChild.textContent = text; });
          if (resp.conversation_id) state.conversationId = resp.conversation_id;
          const keep = state.previous;
          note.textContent = "";
          if (resp.kind === "investigation") window.CostLensInvestigate.render(note, resp);
          else if (resp.model_note) note.appendChild(h("div", { class: "notice neutral", text: resp.model_note.replace(/ ?This answer comes from fixed rules\.$/, "") + " The dashboard above is complete: it comes straight from your billing data." }));
          state.previous = keep;
        } catch (e) {
          note.textContent = "";
          note.appendChild(h("div", { class: "notice neutral" }, h("div", { text: "The AI explanation is not available: " + e.message + " The dashboard above is complete: it comes straight from your billing data." })));
        }
        return;
      }
      const resp = live ? await askStream(payload, text => { const t = body.querySelector(".thinking"); if (t) t.lastChild.textContent = text; })
        : await api("/api/ask", { method: "POST", body: payload });
      if (resp.conversation_id) state.conversationId = resp.conversation_id;
      body.textContent = "";
      renderAssistant(body, resp);
      if (plan && plan.status === "module") body.appendChild(h("div", { class: "followups" }, h("button", { class: "btn", type: "button", text: "Open " + plan.label, onclick: () => showView(plan.view) })));
    } catch (e) {
      body.textContent = "";
      body.appendChild(h("div", { class: "notice error" }, h("div", { text: e.message }),
        h("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => { asst.remove(); userMsg.remove(); state.history.pop(); ask(question, view && view.anomaly ? view : undefined); } })));
    }
    userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderAssistant(body, resp) {
    if (resp.model_note) body.appendChild(h("div", { class: "notice", text: resp.model_note }));
    if (resp.kind === "investigation") {
      window.CostLensInvestigate.render(body, resp);
      if (resp.backend === "cloud" && resp.evidence_queries && resp.evidence_queries.length) {
        const q = resp.evidence_queries[0].query;
        state.previous = q;
        const holder = h("div", {}, h("div", {class:"notice neutral",text:"Loading live dashboard…"}));
        body.appendChild(holder);
        api("/api/query", {method:"POST",body:{query:q}}).then(r => mountCard(holder,r.result,{holder,onResult:x=>{if(x.status==="ok")state.previous=x.query;}}))
          .catch(e => {holder.textContent="";holder.appendChild(h("div",{class:"notice error",text:e.message}));});
      }
      return;
    }
    if (resp.kind === "memory") { body.appendChild(h("p", { class: "msg-text", text: resp.message })); return; }
    if (resp.kind === "optimize") { window.CostLensOptimize.renderChat(body, resp); followups(body, resp.suggestions); return; }
    if (resp.kind === "govern") { window.CostLensGovern.renderChat(body, resp); followups(body, resp.suggestions); return; }
    if (resp.kind) { window.CostLensFeatures.renderChatSpecial(body, resp); followups(body, resp.suggestions); return; }
    if (!resp.result || !["ok", "insufficient_data"].includes(resp.result.status)) {
      const breakdown = parseCostBreakdown(resp.message);
      if (breakdown) {
        body.appendChild(h("p", { class: "msg-text", text: resp.message }));
        body.appendChild(textBreakdownCard(breakdown));
        followups(body, resp.suggestions);
        return;
      }
    }
    const it = resp.interpretation;
    if (it.status !== "ok") {
      if (it.module && it.module !== "visualize") body.appendChild(h("div", { class: "module-note", text: it.module === "optimize" ? "Optimize" : "Govern" }));
      body.appendChild(h("p", { class: "msg-text", text: resp.message }));
      followups(body, resp.suggestions);
      return;
    }
    if (it.understood.length) {
      body.appendChild(h("div", { class: "interp" }, "Understood:", it.understood.map(u => h("span", { class: "chip", text: u }))));
    }
    if (it.assumptions.length) body.appendChild(h("div", { class: "assumptions" }, h("ul", {}, it.assumptions.map(a => h("li", { text: a })))));
    body.appendChild(h("p", { class: "msg-text", text: resp.message }));
    const holder = h("div");
    body.appendChild(holder);
    mountCard(holder, resp.result, { onResult: r => { if (r.status === "ok") state.previous = r.query; } });
    if (resp.result && resp.result.status === "ok") state.previous = resp.result.query;
    followups(body, resp.suggestions);
  }
  function followups(body, list) {
    if (!list || !list.length) return;
    body.appendChild(h("div", { class: "followups" }, list.map(q => h("button", { class: "followup", type: "button", text: q, onclick: () => ask(q) }))));
  }

  // ------------------------------------------------------------ cards
  function mountCard(holder, result, opts) {
    holder.textContent = "";
    holder.appendChild(buildCard(result, Object.assign({}, opts, { holder })));
  }
  async function rerun(holder, query, opts) {
    const card = holder.firstChild;
    if (card) card.classList.add("loading");
    try {
      const resp = await api("/api/query", { method: "POST", body: { query } });
      mountCard(holder, resp.result, opts);
      if (opts.onResult) opts.onResult(resp.result);
    } catch (e) {
      if (card) {
        card.classList.remove("loading");
        const old = card.querySelector(".notice.error.rerun");
        if (old) old.remove();
        card.insertBefore(h("div", { class: "notice error rerun", text: e.message }), card.children[1] || null);
      }
    }
  }

  function buildCard(result, opts) {
    if (!result) return h("div", { class: "notice error", text: "No result returned." });
    if (result.status === "insufficient_data") return insufficientCard(result, opts);
    return result.kind === "variance" ? varianceCard(result, opts) : exploreCard(result, opts);
  }

  function insufficientCard(r, opts) {
    const periods = (r.coverage && r.coverage.periods) || [];
    const card = h("div", { class: "card" },
      h("div", { class: "card-head" }, h("div", {}, h("div", { class: "card-title", text: "Not enough data to answer" }),
        h("div", { class: "card-range", text: `${fmtDate(r.query.start)} – ${fmtDate(addDays(r.query.end, -1))}` })),
        null),
      h("div", { class: "notice neutral", text: r.reason + " CostLens does not estimate or fill in missing billing data." }),
      periods.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
        h("thead", {}, h("tr", {}, h("th", { text: "Billing period" }), h("th", { text: "Status" }), h("th", { text: "Data through" }))),
        h("tbody", {}, periods.map(p => h("tr", {}, h("td", { text: p.period }), h("td", {}, statusPill(p.status)), h("td", { text: fmtDate(p.data_through) })))))) : null);
    return card;
  }

  function header(r, opts, extraActions) {
    const actions = h("div", { class: "card-actions" }, extraActions,
      h("button", { class: "btn-ghost", type: "button", title: "Download CSV", onclick: () => downloadCsv(r) }, icon.dl(), "CSV"),
      h("button", { class: "btn-ghost", type: "button", title: "Keep this in Saved dashboards", onclick: () => pin(r) }, icon.pin(), "Save"));
    return h("div", { class: "card-head" },
      h("div", {}, h("div", { class: "card-title", text: r.title }), h("div", { class: "card-range", text: r.kind === "variance" ? `${r.current.label} vs ${r.baseline.label}` : `${r.range_label} · ${r.metric_label}` })),
      actions);
  }
  function kpi(label, value, sub, valueClass) {
    return h("div", { class: "kpi" }, h("div", { class: "kpi-label", text: label }), h("div", { class: "kpi-value " + (valueClass || ""), text: value }),
      sub ? h("div", { class: "kpi-sub", text: sub }) : null);
  }
  function select(label, value, options, onchange) {
    const id = "c" + Math.random().toString(36).slice(2, 9);
    const sel = h("select", { id, onchange: e => onchange(e.target.value) }, options.map(([v, t]) => h("option", { value: v, text: t })));
    sel.value = value;
    return h("div", { class: "ctl" }, h("label", { for: id, text: label }), sel);
  }
  function groupOptions(includeNone) {
    const o = state.cloud === "azure"
      ? [["service", "Service"], ["account", "Subscription"], ["region", "Location"], ["resource_group", "Resource group"], ["usage_type", "Meter"], ["line_item_type", "Charge type"], ["operation", "Meter subcategory"], ["resource", "Resource"]]
      : state.cloud === "gcp"
      ? [["service", "Service"], ["account", "Project"], ["region", "Location"], ["usage_type", "SKU"], ["line_item_type", "Cost type"], ["operation", "Pricing model"], ["resource", "Resource"]]
      : [["service", "Service"], ["account", "Account"], ["region", "Region"], ["usage_type", "Usage type"], ["line_item_type", "Charge type"], ["instance_type", "Instance type"], ["model", "AI model"], ["caller", "AI caller"], ["operation", "Operation"], ["resource", "Resource"]];
    const tags = (state.dims && state.dims.tags) ? Object.keys(state.dims.tags) : [];
    tags.forEach(t => o.push(["tag:" + t, (state.cloud === "gcp" ? "Label: " : "Tag: ") + t.replace(/^user[:_]/, "")]));
    Object.keys((state.dims && state.dims.virtual) || {}).forEach(t => o.push(["vtag:" + t, "Business group: " + t.replace(/_/g, " ")]));
    if (includeNone) o.unshift(["none", "No grouping"]);
    return o;
  }
  function filterChips(r, opts) {
    const f = r.query.filters || {};
    const keys = Object.keys(f);
    if (!keys.length) return null;
    const names = {};
    if (state.status) state.status.accounts.forEach(a => { names[a.id] = a.name; });
    return h("div", { class: "filters-row" }, "Filters:", keys.flatMap(k => f[k].map(v => h("span", { class: "chip removable" },
      `${state.cloud === "azure" && AZURE_LABELS[k] ? AZURE_LABELS[k].toLowerCase() : state.cloud === "gcp" && GCP_LABELS[k] ? GCP_LABELS[k].toLowerCase() : k.replace(/^v?tag:(user[:_])?/, "")}: ${k === "account" && names[v] ? names[v] : v}`,
      h("button", { type: "button", "aria-label": `Remove filter ${k} ${v}`, text: "×", onclick: () => {
        const q = JSON.parse(JSON.stringify(r.query));
        q.filters[k] = q.filters[k].filter(x => x !== v);
        if (!q.filters[k].length) delete q.filters[k];
        rerun(opts.holder, q, opts);
      } })))));
  }
  function warningsBox(r) {
    if (!r.warnings || !r.warnings.length) return null;
    return h("div", { class: "notice" }, h("ul", {}, r.warnings.map(w => h("li", { text: w }))));
  }
  function calcBox(r) {
    const c = r.calculation;
    const src = c.sources || [];
    return h("details", { class: "calc" }, h("summary", { text: "How this was calculated" }),
      h("div", { class: "calc-body" },
        h("p", { text: c.formula }),
        h("dl", {},
          c.line_items_used !== undefined ? [h("dt", { text: "Line items used" }), h("dd", { text: c.line_items_used.toLocaleString("en-US") })] : null,
          c.groups_found !== undefined ? [h("dt", { text: "Groups found" }), h("dd", { text: String(c.groups_found) })] : null,
          c.baseline_window ? [h("dt", { text: "Baseline window" }), h("dd", { text: `${c.baseline_window[0]} to ${c.baseline_window[1]} (end exclusive)` })] : null,
          c.current_window ? [h("dt", { text: "Current window" }), h("dd", { text: `${c.current_window[0]} to ${c.current_window[1]} (end exclusive)` })] : null,
          h("dt", { text: "Query" }), h("dd", { text: JSON.stringify(r.query) })),
        h("pre", { text: c.sql_template + (c.parameters.length ? "\n-- parameters: " + c.parameters.join(", ") : "") }),
        src.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
          h("thead", {}, h("tr", {}, ["Billing period", "Source execution / query id", "Exported", "Status", "Data through"].map(t => h("th", { text: t })))),
          h("tbody", {}, src.map(s => h("tr", {}, h("td", { text: s.billing_period }), h("td", { text: s.execution_id }),
            h("td", { text: fmtTs(s.export_timestamp) }), h("td", {}, statusPill(s.status)), h("td", { text: fmtDate(s.data_through) }))))))
          : null));
  }

  function exploreCard(r, opts) {
    const q = r.query;
    let view = r.chart === "table" ? "table" : "chart";
    const chartEl = h("div");
    const tableEl = h("div", { class: "tbl-wrap" });
    const toggle = h("button", { class: "btn-ghost", type: "button", title: "Switch chart / table" });
    function paintToggle() { toggle.textContent = ""; toggle.append(view === "chart" ? icon.table() : icon.chart(), view === "chart" ? "Table" : "Chart"); }
    toggle.addEventListener("click", () => { view = view === "chart" ? "table" : "chart"; paint(); });

    const kpis = h("div", { class: "kpis" },
      kpi("Total", r.total_display, `${r.days_with_data} day${r.days_with_data === 1 ? "" : "s"} of data`),
      kpi("Daily average", r.daily_average_display),
      r.comparison ? kpi("vs previous period", (r.comparison.change_pct === null ? "—" : (r.comparison.change_pct.startsWith("-") ? "" : "+") + r.comparison.change_pct + "%"),
        `${r.comparison.total_display} · ${r.comparison.label}`, pctClass(r.comparison.change_pct))
        : kpi("vs previous period", "—", r.backend === "cloud" ? "Comparison not requested" : "Not enough data"),
      r.series.length && q.group_by ? kpi("Top " + (r.group_label || "").toLowerCase(), r.series[0].name.length > 22 ? r.series[0].name.slice(0, 21) + "…" : r.series[0].name, `${r.series[0].total_display} · ${r.series[0].share_pct}%`) : null);

    const pr = presets();
    const match = pr.find(p => p[2] === q.start && p[3] === q.end);
    const from = h("input", { type: "date", value: q.start, "aria-label": "From date" });
    const to = h("input", { type: "date", value: addDays(q.end, -1), "aria-label": "To date" });
    const customCtl = h("div", { class: "ctl" }, h("label", { text: "From – to" }), h("div", { style: "display:flex;gap:4px" }, from, to));
    customCtl.hidden = !!match;
    const change = patch => rerun(opts.holder, Object.assign({}, q, patch), opts);
    const onCustom = () => { if (from.value && to.value && from.value <= to.value) change({ start: from.value, end: addDays(to.value, 1) }); };
    from.addEventListener("change", onCustom); to.addEventListener("change", onCustom);

    const controls = h("div", { class: "controls" },
      select("Date range", match ? match[0] : "custom", pr.map(p => [p[0], p[1]]).concat([["custom", "Custom…"]]), v => {
        if (v === "custom") { customCtl.hidden = false; return; }
        const p = pr.find(x => x[0] === v); change({ start: p[2], end: p[3] });
      }),
      customCtl,
      select("Granularity", q.granularity, [["daily", "Daily"], ["monthly", "Monthly"], ["total", "Total"]], v => change({ granularity: v, chart: "auto" })),
      select("Group by", q.group_by || "none", groupOptions(true), v => change({ group_by: v === "none" ? null : v })),
      select("Cost", q.metric, [["unblended", "Unblended"], ["amortized", "Amortized"]], v => change({ metric: v })),
      select("Chart", q.chart, [["auto", "Auto"], ["stacked", "Stacked bar"], ["bar", "Bar (total)"], ["line", "Line"], ["hbar", "Ranked bar"], ["table", "Table only"]], v => change({ chart: v })));

    function paintTable() {
      tableEl.textContent = "";
      tableEl.appendChild(h("table", { class: "tbl" },
        h("thead", {}, h("tr", {}, h("th", { text: r.group_label || "Group" }), h("th", { class: "num", text: "Cost" }), h("th", { class: "num", text: "Share" }))),
        h("tbody", {}, r.series.map((s, i) => h("tr", {},
          h("td", {}, h("span", { class: "sw", style: "background:" + C.colorFor(i, s.key) }), s.name + (s.other_count ? ` (${s.other_count} more)` : "")),
          h("td", { class: "num", text: s.total_display }), h("td", { class: "num", text: s.share_pct === null ? "—" : s.share_pct + "%" })))),
        h("tfoot", {}, h("tr", {}, h("td", { text: "Total" }), h("td", { class: "num", text: r.total_display }), h("td", { class: "num", text: "100%" })))));
    }
    function paint() {
      paintToggle();
      chartEl.hidden = view !== "chart";
      tableEl.hidden = view !== "table";
      if (view === "chart") C.render(chartEl, r, r.chart === "table" ? "stacked" : r.chart);
      paintTable();
    }
    const card = h("div", { class: "card" }, header(r, opts, toggle), filterChips(r, opts), kpis, opts.compact ? null : controls,
      chartEl, tableEl, warningsBox(r), calcBox(r));
    requestAnimationFrame(paint);
    observeResize(chartEl, () => { if (view === "chart") C.render(chartEl, r, r.chart === "table" ? "stacked" : r.chart); });
    return card;
  }

  function varianceCard(r, opts) {
    const q = r.query;
    const chartEl = h("div");
    const change = patch => rerun(opts.holder, Object.assign({}, q, patch), opts);
    const kpis = h("div", { class: "kpis" },
      kpi("Baseline", r.baseline.total_display, `${r.baseline.label} · ${r.baseline.days} days`),
      kpi("Current", r.current.total_display, `${r.current.label} · ${r.current.days} days`),
      kpi("Change", r.delta_display, r.delta_pct === null ? "" : (r.delta_pct.startsWith("-") ? "" : "+") + r.delta_pct + "%", pctClass(r.delta_pct)),
      kpi("Per day", r.current.per_day_display, `was ${r.baseline.per_day_display}`));
    const controls = h("div", { class: "controls" },
      select("Compare by", q.group_by, groupOptions(false), v => change({ group_by: v })),
      select("Cost", q.metric, [["unblended", "Unblended"], ["amortized", "Amortized"]], v => change({ metric: v })));
    const table = h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
      h("thead", {}, h("tr", {}, h("th", { text: r.group_label }), h("th", { class: "num", text: "Baseline" }), h("th", { class: "num", text: "Current" }), h("th", { class: "num", text: "Change" }), h("th", { class: "num", text: "%" }))),
      h("tbody", {}, r.rows.map(x => h("tr", {}, h("td", { text: x.name + (x.other_count ? ` (${x.other_count} more)` : "") }),
        h("td", { class: "num", text: x.base_display }), h("td", { class: "num", text: x.current_display }),
        h("td", { class: "num " + (x.delta_cents > 0 ? "up" : x.delta_cents < 0 ? "down" : ""), text: (x.delta_cents > 0 ? "+" : "") + x.delta_display }),
        h("td", { class: "num", text: x.change_pct === null ? "new" : x.change_pct + "%" }))))));
    const groups = r.drivers.groups || [];
    const drivers = groups.length ? h("div", { class: "section" }, h("div", { class: "section-title", text: "What drove the increase" }),
      groups.map(g => h("div", { class: "driver" },
        h("div", { class: "d-main" }, `${g.usage_type} · ${g.service}`, g.new_resources ? h("span", { class: "new-tag", text: `${g.new_resources} new` }) : null),
        h("div", { class: "d-meta", text: `${g.account} · ${g.resources} resource${g.resources > 1 ? "s" : ""}` + (g.first_seen ? ` · first seen ${fmtDate(g.first_seen)}` : "") + ` · ${g.base_display} → ${g.current_display}` }),
        h("div", { class: "d-val up", text: "+" + g.delta_display }))),
      h("details", { class: "calc" }, h("summary", { text: "Resource-level evidence" }), h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
        h("thead", {}, h("tr", {}, ["Resource", "Usage type", "Account", "Baseline", "Current", "Change"].map((t, i) => h("th", { class: i > 2 ? "num" : "", text: t })))),
        h("tbody", {}, r.drivers.increases.concat(r.drivers.decreases).map(d => h("tr", {},
          h("td", {}, d.resource_id, d.new_in_window ? h("span", { class: "new-tag", text: "new " + (d.first_seen ? fmtDate(d.first_seen) : "") }) : null),
          h("td", { text: d.usage_type }), h("td", { text: d.account }), h("td", { class: "num", text: d.base_display }),
          h("td", { class: "num", text: d.current_display }), h("td", { class: "num " + (d.delta_cents > 0 ? "up" : "down"), text: (d.delta_cents > 0 ? "+" : "") + d.delta_display }))))))))
      : null;
    const card = h("div", { class: "card" }, header(r, opts), filterChips(r, opts), kpis, opts.compact ? null : controls, chartEl, table, drivers, warningsBox(r), calcBox(r));
    requestAnimationFrame(() => C.render(chartEl, r));
    observeResize(chartEl, () => C.render(chartEl, r));
    return card;
  }

  function observeResize(el, fn) {
    if (!window.ResizeObserver) return;
    let w = 0, t;
    new ResizeObserver(entries => {
      const nw = Math.round(entries[0].contentRect.width);
      if (Math.abs(nw - w) < 24) return;
      w = nw; clearTimeout(t); t = setTimeout(fn, 120);
    }).observe(el);
  }

  // ------------------------------------------------------------ actions
  function csvCell(v) { const s = String(v); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; }
  function downloadCsv(r) {
    let rows;
    if (r.kind === "variance") {
      rows = [[r.group_label, "baseline_usd", "current_usd", "change_usd", "change_pct"]].concat(r.rows.map(x => [x.name, x.base, x.current, x.delta, x.change_pct ?? ""]));
    } else {
      rows = [["bucket"].concat(r.series.map(s => s.name), ["total"])];
      r.buckets.forEach((b, i) => rows.push([b].concat(r.series.map(s => (s.values_cents[i] / 100).toFixed(2)), [(r.bucket_totals_cents[i] / 100).toFixed(2)])));
    }
    rows.unshift([`# ${r.title} | ${r.kind === "variance" ? r.current.label + " vs " + r.baseline.label : r.range_label} | ${r.metric_label} USD`]);
    const blob = new Blob([rows.map(x => x.map(csvCell).join(",")).join("\n") + "\n"], { type: "text/csv" });
    const a = h("a", { href: URL.createObjectURL(blob), download: (r.title || "costlens").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") + ".csv" });
    document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  }
  async function saveDashboard(view) {
    try {
      const d = await api("/api/dashboards", { method: "POST", body: view });
      toast(d.follow ? `Saved. It will always show: ${d.period.toLowerCase()}.` : "Saved with these fixed dates.");
      refreshPinCount();
    } catch (e) { toast(e.message); }
  }
  // A single answer card is saved as the dashboard for the same question.
  const pin = r => saveDashboard({ title: r.title, query: r.query, asked: r.kind === "variance" ? "change" : null, subject: "", second: null });

  // ------------------------------------------------------------ dashboards page
  const linkTo = id => location.origin + "/?d=" + id;
  const setLink = id => { const to = id ? "/?d=" + id : "/"; if (location.pathname + location.search !== to) history.replaceState(null, "", to); };
  function period(d) { return d.follow ? `${d.period} · ${fmtRange(d.start, d.end)}` : fmtRange(d.start, d.end); }
  function fmtRange(start, end) { const last = addDays(end, -1); return start === last ? fmtDate(start) : `${fmtDate(start)} – ${fmtDate(last)}`; }

  async function openDashboard(id) {
    const grid = $("pinGrid");
    setLink(id);
    grid.textContent = "";
    grid.appendChild(h("div", { class: "thinking" }, h("span", { class: "dots" }, h("span"), h("span"), h("span")), "Opening the dashboard…"));
    const back = h("button", { class: "btn-ghost", type: "button", text: "← All saved dashboards", onclick: renderDashboards });
    try {
      const plan = await api("/api/dashboards/" + id), holder = h("div");
      grid.textContent = "";
      grid.append(h("div", { class: "saved-bar" }, back, h("span", { class: "muted", text: period(plan.saved) }),
        h("button", { class: "btn-ghost", type: "button", text: "Copy link", onclick: () => copyLink(plan.saved) })), holder);
      window.CostLensDashboard.render(holder, plan, {});
    } catch (e) { grid.textContent = ""; grid.append(h("div", { class: "saved-bar" }, back), h("div", { class: "notice error", text: e.message })); }
  }
  function copyLink(d) {
    navigator.clipboard.writeText(linkTo(d.id)).then(() => toast(d.shared ? "Link copied. People who can sign in can open it." : "Link copied. Only you can open it until you share it."),
      () => toast("The browser did not allow copying."));
  }
  // Ready-made dashboards are planned by the server for today's data and can be changed and saved like any other.
  const BOARD_FOR = { Executives: "executive", Finance: "finance", "Product owners": "product", FinOps: "finops", Engineering: "engineering" };
  async function openBoard(id) {
    showView("dashboards", "board");
    const grid = $("pinGrid"), back = h("button", { class: "btn-ghost", type: "button", text: "← All dashboards", onclick: renderDashboards });
    grid.replaceChildren(h("div", { class: "thinking" }, h("span", { class: "dots" }, h("span"), h("span"), h("span")), "Opening the dashboard…"));
    try {
      const plan = await api("/api/dashboard/plan", { method: "POST", body: { board: id } }), holder = h("div");
      grid.replaceChildren(h("div", { class: "saved-bar" }, back, h("span", { class: "muted", text: "Ready-made. Change it, then save it as your own." })), holder);
      if (plan.status === "ok") window.CostLensDashboard.render(holder, plan, {});
      else holder.append(h("div", { class: "notice neutral", text: plan.message }));
    } catch (e) { grid.replaceChildren(h("div", { class: "saved-bar" }, back), h("div", { class: "notice error", text: e.message })); }
  }
  async function renderDashboards() {
    const grid = $("pinGrid");
    setLink(null);
    grid.textContent = "";
    grid.appendChild(h("div", { class: "empty-pins" }, h("div", { class: "thinking", style: "justify-content:center" }, h("span", { class: "dots" }, h("span"), h("span"), h("span")), "Loading saved dashboards…")));
    let list, boards;
    try { ({ dashboards: list, boards } = await api("/api/dashboards")); }
    catch (e) { grid.textContent = ""; grid.appendChild(h("div", { class: "notice error", text: e.message })); return; }
    grid.textContent = "";
    grid.append(h("section", { class: "boards", "aria-label": "Ready-made dashboards" }, h("h3", { text: "Ready-made dashboards" }),
      h("div", { class: "board-grid" }, boards.map(b => h("button", { class: "board", type: "button", "data-board": b.id, onclick: () => openBoard(b.id) },
        h("small", { text: b.for }), h("b", { text: b.title }), h("span", { text: b.text }))))), h("h3", { class: "boards-own", text: "Saved dashboards" }));
    const change = async (d, body, done) => {
      try { await api("/api/dashboards/" + d.id, { method: "POST", body }); toast(done); renderDashboards(); } catch (e) { toast(e.message); }
    };
    const row = d => {
      const name = h("button", { class: "saved-name", type: "button", text: d.title, onclick: () => openDashboard(d.id) });
      const rename = () => {
        const field = h("input", { type: "text", value: d.title, maxlength: "120", "aria-label": "Dashboard name" });
        const form = h("form", { class: "saved-rename", onsubmit: e => { e.preventDefault(); change(d, { title: field.value }, "Renamed"); } }, field,
          h("button", { class: "btn", type: "submit", text: "Save name" }), h("button", { class: "btn-ghost", type: "button", text: "Cancel", onclick: () => form.replaceWith(name) }));
        name.replaceWith(form); field.focus(); field.select();
      };
      const act = (text, title, run) => h("button", { class: "btn-ghost", type: "button", text, title, onclick: run });
      return h("article", { class: "card saved-card" },
        h("div", { class: "saved-main" }, name, h("p", { class: "muted", text: period(d) }),
          h("div", { class: "filters-row" }, h("span", { class: "chip", text: d.mine ? (d.shared ? "Shared by you" : "Private") : "Shared with you" }), d.follow ? h("span", { class: "chip", text: "Moves with the calendar" }) : h("span", { class: "chip", text: "Fixed dates" }))),
        h("div", { class: "card-actions" }, act("Copy link", "Copy a link to this dashboard", () => copyLink(d)),
          ...(d.mine ? [act(d.shared ? "Stop sharing" : "Share", d.shared ? "Make it private again" : "Let everybody who can sign in open it", () => change(d, { shared: !d.shared }, d.shared ? "Private again" : "Shared with everybody who can sign in")),
            d.can_follow ? act(d.follow ? "Fix dates" : "Move dates", d.follow ? "Keep the dates it shows today" : "Follow the calendar again", () => change(d, { follow: !d.follow }, d.follow ? "Dates are fixed now" : "Dates move again")) : null,
            act("Rename", "Change the name", rename),
            act("Remove", "Delete this saved dashboard", async () => { try { await api("/api/dashboards/" + d.id, { method: "DELETE", body: {} }); toast("Removed"); refreshPinCount(); renderDashboards(); } catch (e) { toast(e.message); } })].filter(Boolean) : [])));
    };
    if (list.length) list.forEach(d => grid.appendChild(row(d)));
    else grid.appendChild(h("div", { class: "empty-pins" }, h("p", { text: "No saved dashboards yet." }),
      h("p", { class: "muted", text: "Ask a question in Visualize and press Save on the dashboard, or start from one of these." })));
    grid.appendChild(h("section", { class: "saved-start", "aria-label": "Start from a role" }, h("h3", { text: "Start from a role" }),
      ...roleQuestions().map(([role, questions]) => h("div", { class: "saved-role" }, h("h4", { text: role }),
        ...fitPeriod(questions).slice(0, 4).map(q => h("button", { class: "followup", type: "button", text: q, onclick: () => { showView("chat"); ask(q); } }))))));
  }

  // ------------------------------------------------------------ data page
  async function renderDataPage() {
    const page = $("dataPage");
    page.textContent = "";
    await loadStatus();
    window.CostLensWorkflow.setup();
    renderStarters();
    const s = state.status;
    if (!s) { page.appendChild(h("div", { class: "notice error", text: "Could not load data status." })); return; }
    let audit = [];
    try { audit = (await api("/api/audit")).events; } catch (e) { /* shown as empty */ }
    page.append(
      h("div", { class: "page-head" }, h("h2", { text: "Data & coverage" }),
        h("p", { class: "muted", text: `Mode: ${s.backend === "cloud" ? "live cloud connection" : s.data_mode}. Reference date ${fmtDate(s.reference_date)}. Data through ${fmtDate(s.data_through)}${s.lag_days !== null ? ` (${s.lag_days} day lag, ${s.freshness})` : ""}.` })),
      h("div", { class: "data-grid" },
        panel("Billing period coverage", h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
          h("thead", {}, h("tr", {}, ["Period", "Status", "Active delivery", "Exported", "Data through", "Revisions", "Note"].map(t => h("th", { text: t })))),
          h("tbody", {}, s.coverage.periods.map(p => h("tr", {}, h("td", { text: p.period }), h("td", {}, statusPill(p.status)),
            h("td", { text: p.execution_id || "—" }), h("td", { text: fmtTs(p.export_timestamp) }), h("td", { text: fmtDate(p.data_through) }),
            h("td", { text: p.revisions_applied == null ? "—" : String(p.revisions_applied) }), h("td", { class: "audit-detail", text: p.newer_delivery_rejected || (p.status === "missing" ? "No delivery received" : p.status === "in_progress" ? "Not final; may be revised" : "") })))))),
          h("p", { text: "A revision replaces the whole billing period. Duplicate deliveries are skipped. Incomplete or invalid deliveries are rejected and the previous data is kept. Nothing is ever added twice." })),
        panel("Data sources", h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
          h("thead", {}, h("tr", {}, ["Source", "Purpose", "State", "Detail"].map(t => h("th", { text: t })))),
          h("tbody", {}, s.sources.map(x => h("tr", {}, h("td", { text: x.name }), h("td", { text: x.purpose }), h("td", {}, statusPill(x.state)), h("td", { text: x.detail }))))))),
        panel("Access and permissions", h("p", { text: s.permissions.detail }),
          h("p", { text: s.backend === "cloud" ? "Source data is read-only. Athena writes execution results to its separate results prefix." : "Planned for the live pilot: a read-only role in the customer account with s3:GetObject and s3:ListBucket on the export prefix only (plus kms:Decrypt if needed). Not implemented yet." })),
        panel("Delivery log", h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
          h("thead", {}, h("tr", {}, ["Period", "Execution id", "Exported", "Outcome", "Rows", "Detail"].map(t => h("th", { text: t })))),
          h("tbody", {}, s.deliveries.slice().reverse().map(d => h("tr", {}, h("td", { text: d.billing_period || "—" }), h("td", { text: d.execution_id || "—" }),
            h("td", { text: fmtTs(d.export_timestamp) }), h("td", {}, statusPill(d.status)), h("td", { class: "num", text: String(d.row_count) }), h("td", { class: "audit-detail", text: d.detail }))))))),
        panel("Audit log (latest 100)", audit.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
          h("thead", {}, h("tr", {}, ["Time", "Event", "Detail"].map(t => h("th", { text: t })))),
          h("tbody", {}, audit.map(a => h("tr", {}, h("td", { text: fmtTs(a.ts) }), h("td", { text: a.event_type }), h("td", { class: "audit-detail", text: a.detail })))))) : h("p", { text: "No audit events yet." }))));
    if (state.cloud === "azure" || state.cloud === "gcp") page.querySelector(".page-head").append(h("button", { class: "btn", type: "button", text: "Sources and jobs", onclick: () => window.CostLensWorkflow.open("azure_sources") }));
  }
  function panel(title, ...kids) { return h("div", { class: "panel" }, h("h3", { text: title }), kids); }

  function wireVoice(ta) {
    const button = $("voiceBtn"), status = $("voiceStatus");
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition || !window.isSecureContext) {
      button.disabled = true;
      status.textContent = !window.isSecureContext
        ? "Voice input requires HTTPS or localhost."
        : "Voice input is not supported in this browser. You can still type your question.";
      return;
    }
    let active = null;
    function reset(message) {
      active = null;
      button.disabled = false;
      button.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-label", "Start voice input");
      status.textContent = message;
    }
    cancelVoice = () => {
      if (!active) return;
      const recognition = active.recognition;
      reset("Voice input cancelled.");
      recognition.abort();
    };
    ta.addEventListener("input", () => {
      if (!active || active.updating) return;
      cancelVoice();
      status.textContent = "Voice input stopped while editing. Select the microphone to resume.";
    });
    button.addEventListener("click", () => {
      if (active) {
        active.stopping = true;
        button.disabled = true;
        status.textContent = "Stopping voice input...";
        active.recognition.stop();
        return;
      }
      const recognition = new Recognition();
      const session = { recognition, stopping: false, start: ta.selectionStart, end: ta.selectionEnd, hasResult: false, updating: false };
      active = session;
      recognition.continuous = true;
      recognition.interimResults = true;
      recognition.lang = document.documentElement.lang || navigator.language;
      button.setAttribute("aria-pressed", "true");
      button.setAttribute("aria-label", "Stop voice input");
      status.textContent = "Starting voice input. Allow microphone access if prompted.";
      recognition.onstart = () => {
        if (active === session && !session.stopping) status.textContent = "Listening... Select the microphone again to stop.";
      };
      recognition.onresult = event => {
        if (active !== session) return;
        const results = Array.from(event.results);
        const text = results.map(result => result[0].transcript.trim()).filter(Boolean).join(" ");
        if (!text && !session.hasResult) return;
        const before = ta.value.slice(0, session.start), after = ta.value.slice(session.end);
        const insertion = text ? (before && !/\s$/.test(before) ? " " : "") + text + (after && !/^\s/.test(after) ? " " : "") : "";
        const available = Math.max(0, ta.maxLength - before.length - after.length);
        const displayed = insertion.slice(0, available);
        ta.setRangeText(displayed, session.start, session.end, "end");
        session.end = session.start + displayed.length;
        session.hasResult = true;
        session.updating = true;
        ta.dispatchEvent(new Event("input", { bubbles: true }));
        session.updating = false;
        session.limitReached = insertion.length > available;
        if (session.limitReached && results.every(result => result.isFinal) && !session.stopping) {
          session.stopping = true;
          button.disabled = true;
          status.textContent = "Question reached the 500-character limit; voice input stopped.";
          recognition.stop();
        } else if (!session.stopping) {
          status.textContent = session.limitReached
            ? "Question is limited to 500 characters. Listening..."
            : "Listening... Select the microphone again to stop.";
        }
      };
      recognition.onerror = event => {
        if (active !== session) return;
        const messages = {
          "not-allowed": "Microphone access was denied. Check your browser permissions and try again.",
          "service-not-allowed": "Your browser's speech service is not allowed. Check browser settings.",
          "audio-capture": "No microphone is available. Check your microphone and try again.",
          "no-speech": "No speech was detected. Try again.",
          "network": "The browser's speech service could not be reached. Check your connection."
        };
        reset(messages[event.error] || `Voice input failed (${event.error || "unknown error"}). Try again.`);
      };
      recognition.onend = () => {
        if (active === session) reset(session.limitReached ? "Question reached the 500-character limit. Review your text." : "Voice input stopped. Review your text before sending.");
      };
      try { recognition.start(); }
      catch (error) { reset("Could not start voice input: " + error.message); }
    });
    window.addEventListener("pagehide", cancelVoice);
  }

  // ------------------------------------------------------------ boot
  function wire() {
    const ta = $("question"), send = $("sendBtn");
    const resize = () => { ta.style.height = "auto"; ta.style.height = Math.min(160, ta.scrollHeight) + "px"; send.disabled = !ta.value.trim(); };
    ta.addEventListener("input", resize);
    ta.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); } });
    $("composer").addEventListener("submit", e => { e.preventDefault(); cancelVoice(); const q = ta.value; ta.value = ""; resize(); ask(q); });
    wireVoice(ta);
    document.querySelectorAll(".nav-item[data-view]").forEach(b => b.addEventListener("click", () => showView(b.dataset.view)));
    $("workspaceCrumb").addEventListener("click", () => window.CostLensWorkspaces.leave());
    $("signOut").addEventListener("click", () => { try { sessionStorage.removeItem("costlens-entered"); } catch (e) { /* optional */ } });  // the next sign-in opens the first page
    document.querySelectorAll("#visualizeTabs [data-tab]").forEach(b => b.addEventListener("click", () => showView(b.dataset.tab)));
    $("newChat").addEventListener("click", newConversation);
    $("menuBtn").addEventListener("click", () => $("app").classList.toggle("nav-open"));
    $("scrim").addEventListener("click", () => $("app").classList.remove("nav-open"));
    $("thread").addEventListener("scroll", C.hideTip, { passive: true });
  }
  async function loadDims() { try { state.dims = await api("/api/dimensions"); } catch (e) { state.dims = null; } }
  async function boot() {
    wire();
    const W = window.CostLensWorkspaces;
    const fromChat = chatLink();  // "Open in CostLens" on an answer in Teams: the same question, asked here
    const why = /^\?d=\d{1,12}$/.test(location.search) || fromChat ? null : W.wantsHome();  // a link to a dashboard or a question opens it, never the first page
    let ws = fromChat ? null : W.current();
    if (fromChat) { try { localStorage.setItem("costlens-cloud", fromChat.cloud); } catch (e) { /* storage is optional */ } }
    if (why) {  // the first page shows at once; which workspaces are connected arrives after it
      setCloud("aws", true);  // the first page is about no cloud: its own calls name each one
      $("app").dataset.workspace = "home";
      showView("home");
      W.home();
      loadStatus();  // for the sign-out link
      const found = await W.doors();
      const choice = W.choose(found, why);
      if (choice && choice !== "home") W.enter(choice);  // only one workspace connected: straight in
      else W.home(found);
      return;
    }
    if (ws === "saas") {
      setCloud("aws", true);  // SaaS vendors bill on their own; no cloud is read here
      $("app").dataset.workspace = "saas";
      showView("saasws");
      W.saas();
      loadStatus();
      return;
    }
    if (ws === "ai") {
      setCloud("aws", true);  // the providers bill in US dollars; no cloud is read here
      $("app").dataset.workspace = "ai";
      showView("aiws");
      loadStatus();  // before the workspace's pages, which may name another cloud
      W.ai();
      return;
    }
    if (ws === "kubernetes") {
      setCloud("aws", true);  // each Kubernetes tab names the cloud of its clusters
      $("app").dataset.workspace = "kubernetes";
      showView("k8sws");
      W.kubernetes();
      loadStatus();
      return;
    }
    setCloud(readCloud(), true);
    $("app").dataset.workspace = state.cloud;
    renderStarters();
    window.CostLensDashboard.waiting($("glance"));
    await loadStatus();
    if (state.cloud === "azure" && state.azureDown) { $("app").dataset.azureDown = "1"; showView("azure"); return; }
    if (state.cloud === "gcp" && state.gcpDown) { $("app").dataset.gcpDown = "1"; showView("gcp"); return; }
    if (state.cloud === "azure") window.CostCharts.setCurrency(state.status.currency || "INR");
    if (state.cloud === "gcp") window.CostCharts.setCurrency(state.status.currency || "USD");
    window.CostLensWorkflow.setup();
    renderStarters();
    const linked = /^\?d=(\d{1,12})$/.exec(location.search);
    if (linked) showView("dashboards", linked[1]);
    window.CostLensDashboard.glance($("glance"), ask);
    await loadDims();
    if (fromChat) { history.replaceState(null, "", location.pathname); ask(fromChat.question); }
    window.CostLensExplorer.refresh();
    refreshPinCount();
    if (state.cloud === "azure" || state.cloud === "gcp") {  // of the counts below, only Optimize has an Azure or Google Cloud source so far
      window.CostLensOptimize.refreshCount();
      if (state.view === "chat") $("question").focus();
      return;
    }
    if (!(state.status && state.status.backend === "cloud")) window.CostLensFeatures.refreshCounts();
    window.CostLensOptimize.refreshCount();
    if (!(state.status && state.status.backend === "cloud")) window.CostLensGovern.refreshCount();
    if (state.view === "chat") $("question").focus();
  }
  async function openQuery(query, label) {
    showView("chat");
    $("emptyState").hidden = true;
    const userMsg = h("div", { class: "msg msg-user" }, h("div", { class: "bubble", text: label }));
    const holder = h("div");
    const body = h("div", { class: "msg-body" }, h("p", { class: "msg-text", text: "Opened directly from the evidence, with these exact filters:" }), holder);
    $("thread").append(userMsg, h("div", { class: "msg msg-assistant" }, h("div", { class: "avatar" }, icon.logo()), body));
    state.history.push({ q: label, el: userMsg }); renderHistory();
    holder.appendChild(h("div", { class: "thinking" }, h("span", { class: "dots" }, h("span"), h("span"), h("span")), "Running query…"));
    try {
      const resp = await api("/api/query", { method: "POST", body: { query } });
      mountCard(holder, resp.result, { onResult: r => { if (r.status === "ok") state.previous = r.query; } });
      if (resp.result.status === "ok") state.previous = resp.result.query;
    } catch (e) { holder.textContent = ""; holder.appendChild(h("div", { class: "notice error", text: e.message })); }
    userMsg.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  document.addEventListener("DOMContentLoaded", boot);
  // A new conversation in Ask about one anomaly, answered with an AI root-cause analysis.
  function askAnomaly(question, id) { newConversation(); return ask(question, { anomaly: id }); }
  window.CostLens = { ask, showView };
  window.CostLensCloud = { get: () => state.cloud, set: setCloud, name: cloudName, label: (dim, fallback) => state.cloud === "azure" && AZURE_LABELS[dim] || state.cloud === "gcp" && GCP_LABELS[dim] || fallback };
  window.CostLensUI = { datePair, presets, groupOptions, downloadCsv, pin, saveDashboard, observeResize, h, api, toast, kpi, statusPill, fmtDate, fmtTs, localTimes, addDays, mountCard, showView, ask, askAnomaly, openQuery, openConversation,
                        state, icon, how, loadStatus, loadDims, useCloud };
})();
