/* CostLens workspaces: the first page, with one door per workspace (AWS, Azure, Google Cloud, Kubernetes), and the Kubernetes workspace,
   which shows every cluster in every cloud. Inside a cloud workspace only that cloud is shown; the way out is the first page.
   Each door is in its own bill's currency: clouds are never added together. Everything from the server is inserted as text. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const CLOUDS = ["aws", "azure", "gcp"];
  const ORDER = ["aws", "gcp", "azure"];  // EKS, GKE, AKS: the order the Kubernetes menu uses
  const NAMES = { aws: "AWS", azure: "Azure", gcp: "Google Cloud", kubernetes: "Kubernetes", ai: "AI providers", saas: "SaaS" };
  const OWN = ["kubernetes", "ai", "saas"];  // workspaces of their own, across clouds
  const KINDS = { aws: "Amazon EKS", gcp: "Google GKE", azure: "Azure AKS" };
  const store = (area, key, value) => { try { if (value === null) window[area].removeItem(key); else window[area].setItem(key, value); } catch (e) { /* storage is optional */ } };
  const read = (area, key) => { try { return window[area].getItem(key); } catch (e) { return null; } };
  const LIVE = ["connected", "waiting", "unavailable"];

  // ------------------------------------------------------------ where the page opens
  // The workspace this tab is in: "kubernetes", or the cloud last chosen. A fresh tab, or "All workspaces", opens the first page.
  function current() { const w = read("localStorage", "costlens-workspace"); return OWN.includes(w) ? w : null; }
  // Opening CostLens (typing the address, a bookmark, coming back from sign-in) always shows the first page. Only choosing a
  // workspace there, or reloading a page already inside one, opens a workspace.
  function wantsHome() {
    const asked = read("sessionStorage", "costlens-home") === "1";
    const chosen = read("sessionStorage", "costlens-go") === "1";
    store("sessionStorage", "costlens-home", null);
    store("sessionStorage", "costlens-go", null);
    if (asked) return "asked";
    if (chosen) return null;
    const nav = (performance.getEntriesByType && performance.getEntriesByType("navigation")[0]) || {};
    return nav.type === "reload" && read("sessionStorage", "costlens-entered") === "1" ? null : "fresh";
  }
  async function doors() {
    try { return (await U().api("/api/home")).workspaces; } catch (e) { return null; }
  }
  // Someone with one workspace goes straight in; with none or several, the first page.
  function choose(found, why) {
    if (why === "asked" || !found) return "home";  // a list that could not be read still shows every door
    if (found.length === 1) return found[0].workspace;  // given one workspace only: straight in, connected or not
    const live = found.filter(d => LIVE.includes(d.state));
    return live.length === 1 ? live[0].workspace : "home";
  }
  function mark(ws) {
    store("sessionStorage", "costlens-entered", "1");
    store("sessionStorage", "costlens-go", "1");  // the next load opens this workspace
    store("localStorage", "costlens-workspace", OWN.includes(ws) ? ws : "cloud");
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
  // One icon per workspace and its name, nothing else. The icon is the provider's official file in web/logos/ when it is there,
  // otherwise a plain cloud or cluster outline. A workspace that is not connected is shown faded and opens on how to connect it.
  const SVG = "http://www.w3.org/2000/svg";
  function glyph(ws) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 48 48");
    svg.setAttribute("aria-hidden", "true");
    const d = ws === "saas"
      ? ["M9 12h30v8H9z", "M9 24h30v8H9z", "M14 16h4", "M14 28h4", "M24 36v4", "M16 40h16"]
      : ws === "ai"
      ? ["M24 7l3.6 9.4L37 20l-9.4 3.6L24 33l-3.6-9.4L11 20l9.4-3.6Z", "M36 31l1.5 3.5L41 36l-3.5 1.5L36 41l-1.5-3.5L31 36l3.5-1.5Z"]
      : ws === "kubernetes"
      ? ["M8 10h12v10H8z", "M28 10h12v10H28z", "M18 28h12v10H18z", "M14 20v4h20v-4", "M24 24v4"]
      : ["M14 36h21a8 8 0 0 0 .9-15.95A11 11 0 0 0 14.7 18.4 9 9 0 0 0 14 36Z"];
    d.forEach(x => { const p = document.createElementNS(SVG, "path"); p.setAttribute("d", x); svg.appendChild(p); });
    return svg;
  }
  // The icons shipped with CostLens, drawn at once with the page: waiting for the workspace list would show outlines first.
  const LOGOS = { aws: "logos/aws.png", azure: "logos/azure.png", gcp: "logos/gcp.png", kubernetes: "logos/kubernetes.png",
                  ai: "logos/ai.png", saas: "logos/saas.png" };
  function icon(ws, official) {
    const path = official || LOGOS[ws];
    if (!path) return el("span", { class: "ws-icon" }, glyph(ws));
    const img = el("img", { src: "/static/" + path, alt: "", width: "60", height: "60", decoding: "async" });
    const holder = el("span", { class: "ws-icon" }, img);
    img.addEventListener("error", () => holder.replaceChildren(glyph(ws)));  // a missing file: the outline instead
    return holder;
  }
  function home(found) {  // drawn at once without the list; when the list arrives, the doors it names are marked in place
    const page = document.getElementById("homePage");
    const drawn = found && page.querySelectorAll(".ws-card").length === found.length;
    if (drawn) {
      found.forEach(d => {
        const card = page.querySelector(`.ws-card[data-workspace="${d.workspace}"]`);
        if (!card) return;
        const off = d.state === "not_connected";
        card.dataset.state = d.state;
        card.setAttribute("aria-label", NAMES[d.workspace] + (off ? ", not connected" : ""));
        if (off) card.title = "Not connected yet"; else card.removeAttribute("title");
        if (d.icon && d.icon !== LOGOS[d.workspace]) card.querySelector(".ws-icon").replaceWith(icon(d.workspace, d.icon));
      });
      return;
    }
    const list = found || ["aws", "azure", "gcp", "kubernetes", "ai", "saas"].map(w => ({ workspace: w, state: "unknown" }));
    page.replaceChildren(...[
      el("div", { class: "page-head" }, el("h2", { text: "Choose a workspace" })),
      el("div", { class: "ws-grid" }, list.map(d => {
        const off = d.state === "not_connected";
        return el("button", { class: "ws-card", type: "button", "data-workspace": d.workspace, "data-state": d.state,
          "aria-label": NAMES[d.workspace] + (off ? ", not connected" : ""), title: off ? "Not connected yet" : null, onclick: () => enter(d.workspace) },
          icon(d.workspace, d.icon), el("span", { class: "ws-name", text: NAMES[d.workspace] }));
      }))].filter(Boolean));
  }

  // ------------------------------------------------------------ the Kubernetes workspace
  let tab = "overview", overview = null;
  function nav(clouds) {
    const holder = document.getElementById("k8sNav");
    const items = [["overview", "Overview"], ["optimize", "Optimize"], ...ORDER.filter(c => clouds.includes(c)).map(c => [c, KINDS[c]]), ["connect", "Connect a cluster"]];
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
    document.getElementById("topbarTitle").textContent = { overview: "Overview", optimize: "Optimize", connect: "Connect a cluster" }[key] || KINDS[key];
    if (CLOUDS.includes(key)) {
      U().state.cloud = key;  // every call on this tab, decisions included, is about this cloud's clusters
      window.CostLensKubernetes.page(page);
      return;
    }
    if (key === "connect") return connect(page);
    if (key === "optimize") return optimize(page);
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
  // Optimize: what to change in every cluster, one cloud after another. Each cloud keeps its own currency and its own total: they are never
  // added together. A card's decision is made in its own cloud.
  async function optimize(page) {
    const token = page._o = {};
    if (!overview) {
      page.replaceChildren(el("div", { class: "notice neutral", text: "Reading every cluster…" }));
      try { overview = await U().api("/api/k8s/overview"); nav(overview.clouds); } catch (e) { overview = { clouds: [] }; }
      if (page._o !== token) return;
    }
    const clouds = ORDER.filter(c => overview.clouds.includes(c));
    if (!clouds.length) {
      page.replaceChildren(el("div", { class: "azure-empty" }, el("p", { class: "azure-state", text: "No cluster reporting yet" }),
        el("p", { class: "muted", text: "The checks read what the CostLens collector measures in each cluster." }),
        el("button", { class: "btn", type: "button", text: "Connect a cluster", onclick: () => show("connect") })));
      return;
    }
    page.replaceChildren(...clouds.map(c => {
      const slot = el("div", { class: "k8s-slot" });
      window.CostLensKubernetes.changesInto(slot, c);
      return el("section", { class: "k8s-cloud", "data-cloud": c }, el("h3", { class: "k8s-cloud-name", text: KINDS[c] }), slot);
    }));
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

  // ------------------------------------------------------------ the AI providers workspace
  // Every AI cost is here (owner's decision, 2 January 2027): what is bought straight from a provider or a tool, and what each
  // cloud bills for AI. A cloud's page is that cloud's own AI bill and its AI recommendations; they are no longer in the cloud's
  // Visualize and Optimize. Each cloud stays in its own bill's currency and is never added to the others.
  let aiShut = false;  // the open cloud's three parts were folded away by a second click on its name
  let aiTabNow = "overview", aiClouds = null;  // aiClouds: the clouds that are connected; null until the list is read, and then every cloud is offered
  const AI_MAIN = [["overview", "Overview"], ["people", "People"], ["workloads", "Workloads"], ["budgets", "Budgets"]];
  const AI_OPTIMIZE = ["optimize", "Optimize"];  // the providers' and tools' own recommendations: under Bought directly (owner's decision, 2 January 2027)
  const AI_PARTS = [["visualize", "Visualize"], ["optimize", "Optimize"], ["govern", "Govern"]];  // a cloud's page has the cloud workspace's own three parts
  const aiPart = p => AI_PARTS.some(([k]) => k === p) ? p : "visualize";
  const AI_DIRECT = [["anthropic", "Anthropic"], ["openai", "OpenAI"], ["github_copilot", "GitHub Copilot"], ["m365_copilot", "Microsoft 365 Copilot"], ["cursor", "Cursor"]];
  const AI_TABS = [...AI_MAIN, ...CLOUDS.map(c => [c, NAMES[c]]), ...AI_DIRECT, AI_OPTIMIZE, ["connect", "Connect a provider"]];
  const aiTitle = key => CLOUDS.includes(key) ? `AI through ${NAMES[key]}` : AI_TABS.find(([k]) => k === key)[1];
  function aiNav() {
    const item = ([key, label]) => el("button", { class: "nav-item" + (key === aiTabNow ? " active" : ""), type: "button", "data-ai": key, text: label,
      "aria-current": key === aiTabNow ? "page" : null, onclick: () => aiTab(key) });
    const clouds = CLOUDS.filter(c => !aiClouds || aiClouds.includes(c) || c === aiTabNow);
    const part = aiPart(read("sessionStorage", "costlens-ai-part"));
    // A cloud opens like a drawer: its name, and below it the cloud workspace's own three parts (owner's request, 2 January 2027).
    const cloudItems = c => {
      const open = c === aiTabNow && !aiShut;
      const head = el("button", { class: "nav-item nav-parent" + (c === aiTabNow ? " active" : ""), type: "button", "data-ai": c, "aria-expanded": String(open),
        onclick: () => { if (c === aiTabNow) { aiShut = !aiShut; aiNav(); } else aiTab(c); } }, el("span", { text: NAMES[c] }), el("span", { class: "nav-caret", "aria-hidden": "true" }));
      return [head, ...(open ? AI_PARTS.map(([k, label]) => el("button", { class: "nav-item nav-sub" + (k === part ? " active" : ""), type: "button", "data-part": k, text: label,
        "aria-current": k === part ? "page" : null, onclick: () => aiCloudPage(c, k) })) : [])];
    };
    document.getElementById("k8sNav").replaceChildren(...[el("div", { class: "nav-label", text: "AI providers" }), ...AI_MAIN.map(item),
      clouds.length ? el("div", { class: "nav-label", text: "Through your clouds" }) : null, ...clouds.flatMap(cloudItems),
      el("div", { class: "nav-label", text: "Bought directly" }), ...AI_DIRECT.map(item), item(AI_OPTIMIZE), item(["connect", "Connect a provider"])].filter(Boolean));
  }
  // One cloud's AI: what its bill says, and what to change. Both were pages of the cloud's own workspace before.
  function aiCloud(page, cloud) {
    const now = aiPart(read("sessionStorage", "costlens-ai-part"));
    const holder = el("div", { class: "ai-cloud-body" });
    page.classList.remove("aip-overview");
    page.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: `AI through ${NAMES[cloud]}: ${AI_PARTS.find(([k]) => k === now)[1]}` }),
      el("p", { class: "muted", text: `What ${NAMES[cloud]} bills for AI, in that bill's currency. It is part of the ${NAMES[cloud]} bill and is not added to what you buy directly.` })),
      holder);
    U().useCloud(cloud);  // the calls of this page name the cloud it shows
    if (now === "optimize") window.CostLensOptimize.mountAi(holder);
    else if (now === "govern") holder.replaceChildren(el("div", { class: "ai-govern-soon" }, el("h3", { text: "Nothing to govern yet" }),
      el("p", { class: "muted", text: `Policies for AI bought through ${NAMES[cloud]} are not built yet. ${NAMES[cloud]}'s own Govern page has the policies for the rest of that cloud.` })));
    else window.CostLensAiCost.render(holder, { cloud });
  }
  function aiTab(key) {
    aiTabNow = AI_TABS.some(([k]) => k === key) ? key : "overview";
    aiShut = false;
    store("sessionStorage", "costlens-ai-tab", aiTabNow);
    aiNav();
    document.getElementById("app").classList.remove("nav-open");
    document.getElementById("topbarTitle").textContent = aiTitle(aiTabNow);
    const page = document.getElementById("aiWorkspacePage");
    let bar = document.getElementById("aiSampleBar");
    if (!bar) { bar = el("div", { id: "aiSampleBar" }); page.parentNode.insertBefore(bar, page); }
    window.CostLensOptimize.unmount();  // a cloud's page was left: its answers are no longer drawn
    U().useCloud("aws");  // the providers' own pages read no cloud
    const cloud = CLOUDS.includes(aiTabNow);
    bar.replaceChildren(...[aiTabNow !== "connect" && !cloud && window.CostLensAIProviders.sampleBar()].filter(Boolean));  // the sample has no cloud bill
    if (cloud) return aiCloud(page, aiTabNow);
    if (aiTabNow === "connect") return window.CostLensAIProviders.connect(page);
    if (aiTabNow === "people") return window.CostLensAIProviders.people(page);
    if (aiTabNow === "workloads") return window.CostLensAIProviders.workloads(page);
    if (aiTabNow === "budgets") return window.CostLensAIProviders.budgets(page);
    if (aiTabNow === "optimize") return window.CostLensAIProviders.optimize(page);
    window.CostLensAIProviders.page(page, aiTabNow === "overview" ? null : aiTabNow);
  }
  function ai() {
    aiTab(read("sessionStorage", "costlens-ai-tab") || "overview");
    doors().then(found => {  // only the clouds that are connected get a page; until the list is read every cloud is offered
      if (!found) return;
      aiClouds = found.filter(d => CLOUDS.includes(d.workspace) && LIVE.includes(d.state)).map(d => d.workspace);
      aiNav();
    });
  }
  // From a cloud's workspace: open the AI providers workspace on that cloud's page. part: "visualize", "optimize" or "govern".
  function openAi(cloud, part) {
    store("sessionStorage", "costlens-ai-tab", CLOUDS.includes(cloud) ? cloud : "overview");
    store("sessionStorage", "costlens-ai-part", aiPart(part));
    enter("ai");
  }
  const aiCloudsNow = () => aiClouds;
  // Inside the workspace: a cloud's page, on its costs or on what to change.
  function aiCloudPage(cloud, part) { store("sessionStorage", "costlens-ai-part", aiPart(part)); aiTab(cloud); }

  // ------------------------------------------------------------ the SaaS workspace
  let saasTabNow = "overview";
  const SAAS_TABS = [["overview", "Overview"], ["meters", "Meters"], ["elastic", "Elastic Cloud"], ["datadog", "Datadog"], ["snowflake", "Snowflake"],
    ["mongodb", "MongoDB Atlas"], ["files", "Uploaded files"], ["connect", "Connect a vendor"]];
  function saasNav() {
    document.getElementById("k8sNav").replaceChildren(el("div", { class: "nav-label", text: "SaaS" }), ...SAAS_TABS.map(([key, label]) =>
      el("button", { class: "nav-item" + (key === saasTabNow || (key === "files" && saasTabNow.startsWith("file-")) ? " active" : ""), type: "button",
        "data-saas": key, text: label, "aria-current": key === saasTabNow ? "page" : null, onclick: () => saasTab(key) })));
  }
  function saasTab(key) {
    saasTabNow = SAAS_TABS.some(([k]) => k === key) || /^file-[a-z0-9-]+$/.test(key) ? key : "overview";
    store("sessionStorage", "costlens-saas-tab", saasTabNow);
    saasNav();
    document.getElementById("app").classList.remove("nav-open");
    const known = SAAS_TABS.find(([k]) => k === saasTabNow);
    document.getElementById("topbarTitle").textContent = known ? known[1] : "Uploaded file";
    const page = document.getElementById("saasWorkspacePage");
    let bar = document.getElementById("saasSampleBar");
    if (!bar) { bar = el("div", { id: "saasSampleBar" }); page.parentNode.insertBefore(bar, page); }
    bar.replaceChildren(...[saasTabNow !== "connect" && window.CostLensSaaS.sampleBar()].filter(Boolean));
    if (saasTabNow === "connect") return window.CostLensSaaS.connect(page);
    if (saasTabNow === "meters") return window.CostLensSaaS.meters(page);
    if (saasTabNow === "files") return window.CostLensSaaS.files(page);
    window.CostLensSaaS.page(page, saasTabNow === "overview" ? null : saasTabNow);
  }
  function saas() { saasTab(read("sessionStorage", "costlens-saas-tab") || "overview"); }

  window.CostLensWorkspaces = { current, wantsHome, doors, choose, mark, enter, leave, home, kubernetes, ai, aiTab, openAi, aiCloudsNow, aiCloudPage, saas, saasTab, NAMES };
})();
