/* CostLens workspaces: the first page, with one door per workspace (AWS, Azure, Google Cloud, Kubernetes), and the Kubernetes workspace,
   which shows every cluster in every cloud. Inside a cloud workspace only that cloud is shown; the way out is the first page.
   Each door is in its own bill's currency: clouds are never added together. Everything from the server is inserted as text. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const CLOUDS = ["aws", "azure", "gcp"];
  const ORDER = ["aws", "gcp", "azure"];  // EKS, GKE, AKS: the order the Kubernetes menu uses
  const NAMES = { aws: "AWS", azure: "Azure", gcp: "Google Cloud", kubernetes: "Kubernetes" };
  const KINDS = { aws: "Amazon EKS", gcp: "Google GKE", azure: "Azure AKS" };
  const store = (area, key, value) => { try { if (value === null) window[area].removeItem(key); else window[area].setItem(key, value); } catch (e) { /* storage is optional */ } };
  const read = (area, key) => { try { return window[area].getItem(key); } catch (e) { return null; } };
  const LIVE = ["connected", "waiting", "unavailable"];

  // ------------------------------------------------------------ where the page opens
  // The workspace this tab is in: "kubernetes", or the cloud last chosen. A fresh tab, or "All workspaces", opens the first page.
  function current() { return read("localStorage", "costlens-workspace") === "kubernetes" ? "kubernetes" : null; }
  function wantsHome() {
    const asked = read("sessionStorage", "costlens-home") === "1";
    store("sessionStorage", "costlens-home", null);
    return asked ? "asked" : read("sessionStorage", "costlens-entered") === "1" ? null : "fresh";
  }
  async function doors() {
    try { return (await U().api("/api/home")).workspaces; } catch (e) { return null; }
  }
  // Someone with one workspace goes straight in; with none or several, the first page.
  function choose(found, why) {
    if (why === "asked") return "home";
    if (!found) return null;
    const live = found.filter(d => LIVE.includes(d.state));
    return live.length === 1 ? live[0].workspace : "home";
  }
  function mark(ws) {
    store("sessionStorage", "costlens-entered", "1");
    store("localStorage", "costlens-workspace", ws === "kubernetes" ? "kubernetes" : "cloud");
    if (CLOUDS.includes(ws)) store("localStorage", "costlens-cloud", ws);
  }
  function enter(ws, tab) {
    mark(ws);
    store("sessionStorage", "costlens-thread", null);  // each workspace starts its own conversation
    if (tab) store("sessionStorage", "costlens-k8s-tab", tab);
    location.replace(location.pathname);
  }
  function leave() {
    store("sessionStorage", "costlens-home", "1");
    location.replace(location.pathname);
  }

  // ------------------------------------------------------------ the first page
  const pct = p => (p === null || p === undefined || p === "") ? null : `${String(p).startsWith("-") ? "" : "+"}${p}% on the days before`;
  function fill(card, d) {
    const body = card.querySelector(".ws-body");
    const lines = [];
    if (d.workspace === "kubernetes") {
      if (d.state !== "connected") lines.push(el("p", { class: "ws-state", text: "No cluster connected" }), el("span", { class: "ws-go", text: "Connect a cluster" }));
      else {
        lines.push(el("p", { class: "ws-figure", text: `${d.clusters} cluster${d.clusters === 1 ? "" : "s"}` }),
          el("p", { class: "ws-sub", text: [d.kinds.join(", "), `${d.reporting} reporting`].filter(Boolean).join(" · ") }));
        if (d.changes) lines.push(el("p", { class: "ws-attention", text: `${d.changes} change${d.changes === 1 ? "" : "s"} to review` }));
      }
    } else if (d.state === "connected" && d.month_to_date) {
      const last = d.end ? U().addDays(d.end, -1) : d.data_through;  // the end is the day after the last day
      lines.push(el("p", { class: "ws-figure", text: d.month_to_date }),
        el("p", { class: "ws-sub", text: d.start && last ? `Used ${U().fmtDate(d.start)} to ${U().fmtDate(last)}, before credits` : "Used this month, before credits" }));
      if (d.after_credits) lines.push(el("p", { class: "ws-sub", text: `${d.after_credits} after credits` }));
      const change = pct(d.change_pct);
      if (change) lines.push(el("p", { class: "ws-sub", text: change }));
      lines.push(el("p", { class: "ws-attention", "data-attention": "", hidden: true }));
    } else if (d.state === "connected") {
      lines.push(el("p", { class: "ws-state", text: `Bill read to ${U().fmtDate(d.data_through)}` }), el("p", { class: "ws-sub muted", text: "Reading this month…" }));
    } else if (d.state === "waiting") {
      lines.push(el("p", { class: "ws-state", text: "Connected, waiting for the first bill" }), el("p", { class: "ws-sub", text: "The first day appears after the provider's next export." }));
    } else if (d.state === "unavailable") {
      lines.push(el("p", { class: "ws-state", text: "Could not be read just now" }), el("p", { class: "ws-sub", text: "Open it to see why." }));
    } else {
      lines.push(el("p", { class: "ws-state", text: "Not connected" }), el("span", { class: "ws-go", text: `Connect ${NAMES[d.workspace]}` }));
    }
    body.replaceChildren(...lines);
    card.dataset.state = d.state;
  }
  async function attention(card, ws) {  // the open recommendations, read after the figures: Optimize reads more than the bill
    try {
      const r = await U().api("/api/optimize?view=overview", { headers: { "X-CostLens-Cloud": ws } });
      const n = r.version === 2 ? r.totals.recommendation_count : r.totals && r.totals.counted_count;
      const slot = card.querySelector("[data-attention]");
      if (slot && n) { slot.textContent = `${n} recommendation${n === 1 ? "" : "s"} to review`; slot.hidden = false; }
    } catch (e) { /* the door works without it */ }
  }
  function home(found) {
    const page = document.getElementById("homePage");
    const list = found || ["aws", "azure", "gcp", "kubernetes"].map(w => ({ workspace: w, name: NAMES[w], state: "unavailable" }));
    const cards = list.map(d => {
      const card = el("button", { class: "ws-card", type: "button", "data-workspace": d.workspace, onclick: () => enter(d.workspace) },
        el("span", { class: "ws-name", text: NAMES[d.workspace] }), el("div", { class: "ws-body" }));
      fill(card, d);
      return card;
    });
    page.replaceChildren(...[
      el("div", { class: "page-head" }, el("h2", { text: "Choose a workspace" })),
      found ? null : el("div", { class: "notice error", text: "The workspaces could not be read just now. Open one to see why." }),
      el("div", { class: "ws-grid" }, cards),
      U().how("About workspaces",
        "Each workspace shows one cloud: its bill, its recommendations and its rules. Nothing from another cloud appears inside it.",
        "Kubernetes is a workspace of its own: every cluster on EKS, GKE and AKS together, priced from each cloud's bill where it is connected and at public list prices where it is not.",
        "Amounts are what was used this month, before credits, up to the last day the provider has exported, with the amount after credits below when they differ. Each is in its bill's own currency; clouds are never added together.")].filter(Boolean));
    list.forEach((d, i) => {
      if (!LIVE.includes(d.state)) return;
      U().api("/api/home?workspace=" + d.workspace).then(full => {
        fill(cards[i], full);
        if (full.workspace !== "kubernetes" && full.state === "connected") attention(cards[i], full.workspace);
      }).catch(() => { /* the quick answer stays */ });
    });
  }

  // ------------------------------------------------------------ the Kubernetes workspace
  let tab = "overview", overview = null;
  function nav(clouds) {
    const holder = document.getElementById("k8sNav");
    const items = [["overview", "Overview"], ...ORDER.filter(c => clouds.includes(c)).map(c => [c, KINDS[c]]), ["connect", "Connect a cluster"]];
    holder.replaceChildren(el("div", { class: "nav-label", text: "Kubernetes" }), ...items.map(([key, label]) =>
      el("button", { class: "nav-item" + (key === tab ? " active" : ""), type: "button", "data-k8s": key, text: label,
        "aria-current": key === tab ? "page" : null, onclick: () => show(key) })));
  }
  function show(key) {
    tab = key;
    store("sessionStorage", "costlens-k8s-tab", key);
    nav(overview ? overview.clouds : []);
    document.getElementById("app").classList.remove("nav-open");
    const page = document.getElementById("k8sWorkspacePage");
    document.getElementById("topbarTitle").textContent = key === "overview" ? "Overview" : key === "connect" ? "Connect a cluster" : KINDS[key];
    if (CLOUDS.includes(key)) {
      U().state.cloud = key;  // every call on this tab, decisions included, is about this cloud's clusters
      window.CostLensKubernetes.page(page);
      return;
    }
    if (key === "connect") return connect(page);
    drawOverview(page);
  }
  function connect(page) {
    let cloud = CLOUDS.includes(U().state.cloud) ? U().state.cloud : "aws";
    const slot = el("div", { class: "k8s-slot" });
    const pick = el("div", { class: "ai-periods", role: "group", "aria-label": "Where the cluster runs" }, ORDER.map(c =>
      el("button", { class: "ai-period" + (c === cloud ? " active" : ""), type: "button", "aria-pressed": String(c === cloud), text: KINDS[c],
        onclick: e => { cloud = c; pick.querySelectorAll("button").forEach(b => { b.classList.toggle("active", b === e.currentTarget); b.setAttribute("aria-pressed", String(b === e.currentTarget)); }); draw(); } })));
    const draw = () => { U().state.cloud = cloud; window.CostLensKubernetes.connectInto(slot); };
    page.replaceChildren(el("p", { class: "ai-sub", text: "Where does the cluster run? Its costs are read from that cloud's bill when it is connected." }), pick, slot);
    draw();
  }
  async function drawOverview(page) {
    const token = page._o = {};
    page.replaceChildren(el("div", { class: "notice neutral", text: "Reading every cluster…" }));
    let r;
    try { r = await U().api("/api/k8s/overview"); }
    catch (e) {
      if (page._o === token) page.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => drawOverview(page) })));
      return;
    }
    if (page._o !== token) return;
    overview = r;
    nav(r.clouds);
    if (!r.clusters.length) {
      page.replaceChildren(el("div", { class: "azure-empty" },
        el("p", { class: "azure-state", text: "No cluster connected yet" }),
        el("p", { class: "muted", text: "Connect a cluster: CostLens makes a key and gives the commands that install its collector, one Deployment that reads the Kubernetes API." }),
        el("button", { class: "btn", type: "button", text: "Connect a cluster", onclick: () => show("connect") })));
      return;
    }
    const t = r.totals;
    const listed = r.clusters.some(c => !c.cost_30_days && c.list_monthly);
    const rows = r.clusters.map(c => el("tr", { "data-cluster": c.cluster },
      el("td", {}, c.cloud ? el("button", { class: "link", type: "button", text: c.cluster, onclick: () => show(c.cloud) }) : el("b", { text: c.cluster }),
        el("small", { text: [c.cloud ? KINDS[c.cloud] : "Waiting for its first report", c.region, c.serverless.join(", ")].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: c.nodes == null ? "" : String(c.nodes) }),
      el("td", { class: "ai-num", text: c.cost_30_days || (c.list_monthly ? `${c.list_monthly} a month at list price` : "not in a connected bill") }),
      el("td", { text: c.reporting ? "Reporting" : c.last_report ? "Quiet" : "Not yet" }),
      el("td", { class: "ai-num", text: c.changes ? `${c.changes}${c.saving ? `, ${c.saving} a month` : ""}` : "" })));
    const todo = r.clusters.filter(c => c.todo.length).map(c => el("li", {}, el("b", { text: c.cluster + ": " }), c.todo.join(" ")));
    page.replaceChildren(...[
      el("div", { class: "kpis azure-kpis" },
        U().kpi("Clusters", String(t.clusters), r.clouds.map(c => KINDS[c]).join(", ") || "None reporting yet"),
        U().kpi("Reporting", `${t.reporting} of ${t.clusters}`, "Collector report in the last 3 hours"),
        U().kpi("Changes to review", String(t.cards), "Requests, memory, volumes, nodes")),
      el("div", { class: "k8s-scroll" }, el("table", { class: "tbl ai-table k8s-overview" }, el("thead", {}, el("tr", {}, el("th", { text: "Cluster" }), el("th", { class: "ai-num", text: "Nodes" }),
        el("th", { class: "ai-num", text: "Cost, last 30 days" }), el("th", { text: "Collector" }), el("th", { class: "ai-num", text: "Changes" }))), el("tbody", {}, rows))),
      listed ? el("div", { class: "notice neutral", text: "A cluster whose cloud bill is not connected is priced at public list prices for its nodes: on-demand, Linux, in US dollars, before your discounts, commitments and Spot. Connect the bill to see what you pay." }) : null,
      todo.length ? el("div", { class: "k8s-todo" }, el("h3", { text: "Still to do" }), el("ul", {}, todo)) : null,
      U().how("How this page is made",
        "Every cluster CostLens knows: from each cloud's bill, from the collector's reports, and from keys made on Connect a cluster.",
        "Cost is the last 30 days of the bill, in that bill's currency, so clusters in different clouds are not added together.",
        "Changes are the cards on each cloud's page: they need 24 hours of the collector's measurements.")].filter(Boolean));
  }
  async function kubernetes() {
    tab = read("sessionStorage", "costlens-k8s-tab") || "overview";
    nav([]);
    if (tab === "overview") return show("overview");
    try { overview = await U().api("/api/k8s/overview"); nav(overview.clouds); } catch (e) { /* the tab still opens */ }
    show(tab);
  }

  // ------------------------------------------------------------ the Kubernetes tab inside a cloud workspace
  async function line(holder) {
    const cloud = U().state.cloud;
    const token = holder._l = {};
    holder.replaceChildren(el("div", { class: "notice neutral", text: "Reading this cloud's clusters…" }));
    let clusters = [];
    try { clusters = (await U().api("/api/kubernetes/connect")).clusters.filter(c => c.in_bill || c.nodes || c.last_report); } catch (e) { /* the way to the workspace still shows */ }
    if (holder._l !== token) return;
    const n = clusters.length, reporting = clusters.filter(c => c.reporting).length;
    holder.replaceChildren(el("div", { class: "k8s-line" },
      el("p", { text: n ? `${n} ${KINDS[cloud]} cluster${n === 1 ? "" : "s"} in ${NAMES[cloud]}, ${reporting} reporting. Their costs, nodes and what to change are in the Kubernetes workspace.`
        : `No ${KINDS[cloud]} cluster connected. Clusters in every cloud are in the Kubernetes workspace.` }),
      el("button", { class: "btn", type: "button", text: "Open the Kubernetes workspace", onclick: () => enter("kubernetes", n ? cloud : "connect") })));
  }

  window.CostLensWorkspaces = { current, wantsHome, doors, choose, mark, enter, leave, home, kubernetes, line, NAMES };
})();
