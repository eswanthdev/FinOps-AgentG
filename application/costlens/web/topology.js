/* Topology: the shape of each application in one account, read from AWS (stacks, what refers to what, what is attached to what).
   In the Azure workspace: each resource group of a subscription, from the resource list read hourly from Azure Resource Graph.
   The server sends boxes and lines; this draws them. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const SVG = "http://www.w3.org/2000/svg";
  const svg = (name, attrs, ...kids) => { const n = document.createElementNS(SVG, name); Object.entries(attrs || {}).forEach(([k, v]) => n.setAttribute(k, v)); kids.filter(Boolean).forEach(k => n.append(k)); return n; };
  const COLUMNS = ["Comes in", "Runs", "Keeps data", "Supports"];
  const W = 204, H = 52, GAP_X = 64, GAP_Y = 14, TOP = 30;
  // One small line drawing per kind of resource, drawn here on a 24 by 24 grid. Our own drawings, in the ink of the page.
  const DOC = "M6 3h9l4 4v14H6z M15 3v4h4", CYL = "M5 7c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3z M5 7v10c0 1.7 3.1 3 7 3s7-1.3 7-3V7", RING = "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z";
  const GRID = "M4 5h16v14H4z M4 10h16 M4 14.5h16 M10 5v14", CUBE = "M4 8l8-4 8 4v8l-8 4-8-4z M4 8l8 4 8-4 M12 12v8", BOLT = "M13 3L5 13h6l-1 8 8-10h-6z", LENS = "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13z M15.5 15.5L20 20";
  const GLOBE = RING + " M4 12h16 M12 4c3 3 3 13 0 16 M12 4c-3 3-3 13 0 16", GEAR = "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z M12 3v3 M12 18v3 M3 12h3 M18 12h3 M5.6 5.6l2.1 2.1 M16.3 16.3l2.1 2.1 M5.6 18.4l2.1-2.1 M16.3 7.7l2.1-2.1";
  const SERVER = "M4 5h16v6H4z M4 13h16v6H4z M7 8h.01 M7 16h.01", BARS = "M5 20V10 M10 20V5 M15 20v-8 M20 20v-5", NET = "M12 6v5 M5 18v-3h14v3 M12 11v7 M10 3h4v3h-4z M3.5 18h3v3h-3z M10.5 18h3v3h-3z M17.5 18h3v3h-3z";
  const ICONS = {
    server: SERVER, "server group": SERVER, function: "M9 7l-5 5 5 5 M15 7l5 5-5 5 M13 5l-2 14", disk: CYL, database: CYL + " M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3", cache: BOLT,
    snapshot: "M12 4l8 4-8 4-8-4z M4 12l8 4 8-4 M4 16l8 4 8-4", bucket: "M4.5 6.5h15l-2 12.5h-11z M4.5 6.5c1.5 2 13.5 2 15 0", table: GRID, "catalog table": GRID,
    API: "M4 9h13 M14 6l3 3-3 3 M20 15H7 M10 12l-3 3 3 3", "load balancer": "M3 12h7 M10 12l9-6 M10 12h9 M10 12l9 6", schedule: RING + " M12 8v4l3 2", "event rule": BOLT,
    topic: "M6 17v-6a6 6 0 0 1 12 0v6z M4 17h16 M10 20h4", queue: "M4 8h3v8H4z M10.5 8h3v8h-3z M17 8h3v8h-3z", "sign-in": "M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8z M4 20c0-4 3.6-6 8-6s8 2 8 6",
    "web address": GLOBE, "DNS name": GLOBE, "content delivery": GLOBE, "public address": "M12 21s-6-6-6-11a6 6 0 0 1 12 0c0 5-6 11-6 11z M12 8a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
    "NAT gateway": "M5 4h8v16H5z M13 12h7 M17 9l3 3-3 3", key: "M4 15a4 4 0 1 0 8 0 4 4 0 0 0-8 0z M11 12l8-8 M16 7l2 2 M13.5 9.5l2 2", secret: "M6 11h12v9H6z M8 11V8a4 4 0 0 1 8 0v3",
    alarm: "M12 4l9 16H3z M12 10v4 M12 17h.01", log: DOC + " M9 12h7 M9 16h7", "activity trail": DOC + " M9 14l2 2 4-4", "bill export": DOC + " M12 10v7 M9 14l3 3 3-3",
    budget: RING + " M14.5 9.5c-.5-1-1.5-1.5-2.5-1.5-1.5 0-2.5.8-2.5 2s1 1.7 2.5 2 2.5.8 2.5 2-1 2-2.5 2c-1.2 0-2.2-.6-2.6-1.6 M12 6.5V8 M12 16v1.5", "storage report": BARS,
    "firewall rule": "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z", network: NET, subnet: NET, "network card": "M7 7h10v10H7z M10 3v4 M14 3v4 M10 17v4 M14 17v4 M3 10h4 M3 14h4 M17 10h4 M17 14h4",
    build: GEAR, crawler: GEAR, "data job": GEAR, "image repository": CUBE, "container service": CUBE, "container cluster": CUBE, "data catalog": "M5 4h12a2 2 0 0 1 2 2v14H7a2 2 0 0 1-2-2z M5 18a2 2 0 0 1 2-2h12 M9 8h6",
    module: CUBE, "query workgroup": LENS, "search index": LENS, stream: "M3 8c3-3 6 3 9 0s6-3 9 0 M3 13c3-3 6 3 9 0s6-3 9 0 M3 18c3-3 6 3 9 0s6-3 9 0", agent: "M6 8h12v10H6z M12 4v4 M9.5 12.5h.01 M14.5 12.5h.01 M10 15.5h4",
    workflow: "M4 5h6v5H4z M14 14h6v5h-6z M10 7.5h4a3 3 0 0 1 3 3V14", certificate: "M12 4a5 5 0 1 0 0 10 5 5 0 0 0 0-10z M9 13l-1 8 4-2 4 2-1-8",
    // Azure kinds (query/azure_topology.py)
    "web app": GLOBE, "app plan": SERVER, "AI service": "M6 8h12v10H6z M12 4v4 M9.5 12.5h.01 M14.5 12.5h.01 M10 15.5h4", "storage account": "M4.5 6.5h15l-2 12.5h-11z M4.5 6.5c1.5 2 13.5 2 15 0",
    "backup vault": "M12 4l8 4-8 4-8-4z M4 12l8 4 8-4 M4 16l8 4 8-4" };
  const cloud = () => (window.CostLensCloud && window.CostLensCloud.get()) || "aws";
  const azure = () => cloud() === "azure" || cloud() === "gcp";  // Azure and GCP: read hourly by the jobs function, no Terraform reader
  const gcp = () => cloud() === "gcp";
  const icon = (kind, x, y) => svg("g", { class: "tp-icon", transform: `translate(${x} ${y})`, "data-icon": ICONS[kind] ? kind : "other" }, svg("rect", { x: 0, y: 0, width: 34, height: 34, rx: 8 }),
    svg("path", { d: ICONS[kind] || "M7 7h10v10H7z", transform: "translate(5 5)" }));
  let state = { account: "", data: null, code: null, open: "aws:0", all: false, loading: false, adding: false, fixing: "", docs: null, reading: false };
  const page = () => document.getElementById("topologyPage");
  const button = (text, run, cls) => el("button", { class: cls || "btn-ghost", type: "button", text, onclick: run });
  const short = (text, n) => text.length > n ? text.slice(0, n - 1) + "…" : text;

  // Boxes in columns from left to right: what comes in, what runs, where data is kept, what supports them. Lines join what is connected.
  function draw(t) {
    const used = [0, 1, 2, 3].filter(c => t.boxes.some(b => b.column === c));
    const at = {}, rows = Math.max(...used.map(c => t.boxes.filter(b => b.column === c).length));
    const width = used.length * W + (used.length - 1) * GAP_X + 2, height = TOP + rows * (H + GAP_Y);
    const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "img", "aria-label": `Diagram of ${t.name}: ${t.description}`, class: "tp-svg" });
    const lines = svg("g", { class: "tp-lines" }), boxes = svg("g", {});
    used.forEach((c, i) => {
      const x = 1 + i * (W + GAP_X), mine = t.boxes.filter(b => b.column === c);
      const head = svg("text", { x: x + 2, y: 14, class: "tp-head" }); head.textContent = COLUMNS[c];
      boxes.append(head);
      mine.forEach((b, r) => {
        const y = TOP + r * (H + GAP_Y);
        at[b.id] = { x, y, i };
        const name = svg("text", { x: x + 52, y: y + 23, class: "tp-name" }); name.textContent = short(b.label, 20);
        const kind = svg("text", { x: x + 52, y: y + 39, class: "tp-kind" }); kind.textContent = b.count > 1 ? "shown as one" : b.kind;
        const tip = svg("title"); tip.textContent = `${b.label} (${b.kind})`;
        boxes.append(svg("g", { class: "tp-box" + (b.count > 1 ? " many" : ""), "data-box": b.id }, tip, svg("rect", { x, y, width: W, height: H, rx: 10 }), icon(b.kind, x + 9, y + 9), name, kind));
      });
    });
    t.edges.forEach(([a, b]) => {
      let p = at[a], q = at[b];
      if (!p || !q) return;
      if (p.i > q.i) [p, q] = [q, p];
      const y1 = p.y + H / 2, y2 = q.y + H / 2;
      const d = p.i === q.i ? `M ${p.x + W} ${y1} C ${p.x + W + 34} ${y1}, ${q.x + W + 34} ${y2}, ${q.x + W} ${y2}`  // same column: a bow on the right
        : `M ${p.x + W} ${y1} C ${p.x + W + GAP_X / 2} ${y1}, ${q.x - GAP_X / 2} ${y2}, ${q.x} ${y2}`;
      lines.append(svg("path", { d }));
    });
    root.append(lines, boxes);
    return el("div", { class: "tp-draw" }, root);
  }

  function card(t, n) {
    const open = n === state.open;
    const head = el("button", { class: "tp-row", type: "button", "aria-expanded": String(open), onclick: () => { state.open = open ? "" : n; render(); } },
      el("b", { text: t.name }), el("span", { class: "muted", text: `${t.resources} resource${t.resources === 1 ? "" : "s"}` }), el("span", { class: "num", text: t.display ? t.display + " in 30 days" : "" }));
    return el("section", { class: "card tp" + (open ? " open" : ""), "data-topology": t.name }, head, el("p", { class: "tp-what", text: t.description }),
      t.mapped_as || (t.parts || []).length ? el("p", { class: "muted tp-fixed", text: [t.mapped_as ? `Corrected by an administrator. Mapped as ${t.mapped_as.name}.` : "", (t.parts || []).length ? `Includes ${t.parts.join(", ")}.` : ""].filter(Boolean).join(" ") }) : null,
      open && state.data.can_edit ? (state.fixing === t.key ? fix(t) : el("div", { class: "tp-fix-open" }, button("Correct this", () => { state.fixing = t.key; render(); }, "btn small"))) : null,
      open ? (t.boxes.length ? draw(t) : el("p", { class: "muted", text: "Nothing in it can be drawn." })) : null,
      open && t.boxes.length && !t.edges.length ? el("p", { class: "muted tp-note", text: "No connections between these could be read, so they are shown side by side." }) : null);
  }

  // Correct the map: what the application is really called, what it is, and which other application it is part of. Kept in Memory.
  function fix(t) {
    const d = state.data, c = t.correction || {};
    const name = el("input", { type: "text", maxlength: "80", value: c.name || "", placeholder: t.mapped_as ? t.mapped_as.name : t.name, "aria-label": `Name of ${t.name}` });
    const what = el("input", { type: "text", maxlength: "300", value: c.description || "", placeholder: "What it is, e.g. the checkout API and its database", "aria-label": `What ${t.name} is` });
    const others = d.topologies.filter(o => o.key !== t.key);
    const into = el("select", { "aria-label": `${t.name} is part of` }, el("option", { value: "", text: "Its own application" }), others.map(o => el("option", { value: o.key, text: `Part of ${o.name}` })));
    const send = async correction => {
      try { await U().api("/api/topology/correct", { method: "POST", body: { account: d.account, correction } }); U().toast("The map is corrected"); state.fixing = ""; state.open = ""; await load(d.account); }
      catch (e) { U().toast(e.message); }
    };
    return el("div", { class: "tp-fix" },
      el("label", null, el("span", { text: "Name" }), name), el("label", null, el("span", { text: "What it is" }), what),
      (t.parts || []).length ? null : el("label", null, el("span", { text: "Belongs to" }), into),
      el("div", { class: "card-foot" }, button("Save correction", () => send({ app: t.key, name: name.value, description: what.value, part_of: (t.parts || []).length ? "" : into.value }), "btn primary"),
        t.correction ? button("Remove correction", () => send({ app: t.key }), "btn-ghost") : null,
        (t.parts || []).map(p => button(`Take ${p} out`, () => send({ app: p }), "btn-ghost")),
        button("Cancel", () => { state.fixing = ""; render(); }, "btn-ghost")));
  }

  function render() {
    const d = state.data;
    if (!d) return;
    const pick = d.accounts.length > 1 || d.others ? el("div", { class: "tp-accounts", role: "group", "aria-label": "Account" },
      d.accounts.map(a => el("button", { class: "chip" + (a.id === d.account ? " active" : ""), type: "button", "aria-pressed": String(a.id === d.account), text: a.name ? `${a.name} (${a.id})` : a.id, onclick: () => load(a.id) })),
      d.others ? el("small", { class: "muted", text: `${d.others} more account${d.others === 1 ? " is" : "s are"} in the organisation but not connected to CostLens yet.` }) : null) : null;
    const name = (d.accounts.find(a => a.id === d.account) || {}).name || d.account;
    const shown = state.all ? d.topologies : d.topologies.slice(0, 5);
    page().replaceChildren(...[
      U().memoryHead("topology"),
      el("div", { class: "vt-owned" }, el("strong", { text: String(d.topologies.length) }), el("span", { text: gcp() ? `application${d.topologies.length === 1 ? "" : "s"} found in ${name}: one for each application label, read from Google Cloud within the last hour`
        : azure() ? `application${d.topologies.length === 1 ? "" : "s"} found in ${name}: one for each resource group, read from Azure within the last hour`
        : `application${d.topologies.length === 1 ? "" : "s"} in ${name}` })),
      memory(d),
      pick,
      docs(),
      d.topologies.length ? null : el("div", { class: "notice neutral", text: gcp() ? "No resources were found in this project yet." : azure() ? "No resources were found in this subscription yet." : "No CloudFormation stack and no attached resources were found in this account." }),
      (d.notes || []).length ? el("p", { class: "muted", text: d.notes.join(" ") }) : null,
      ...shown.map((t, n) => card(t, "aws:" + n)),
      d.topologies.length > 5 && !state.all ? button(`Show all ${d.topologies.length}`, () => { state.all = true; render(); }, "kc-edit") : null,
      azure() ? null : code(),  // the Terraform reader looks for AWS resources
      gcp() ? U().how("How this is read", "CostLens reads, without changing anything, every resource of the project from Google Cloud Asset Inventory, once an hour: its type, location, state and labels.",
        "Resources with the same app, application, service or component label (or GKE cluster) are drawn as one application. Resources without such a label are drawn together per location. Service accounts, routes, templates and other glue are not drawn. The cost is the last 30 days of the Google Cloud billing export, before credits, matched to a resource by project, kind and name.",
        "The map is remembered: each project is mapped every day, and each map is compared with the one before, so new resources and ones no longer seen are listed.",
        d.unknown.length ? "Could not be read: " + d.unknown.join(" ") : null) :
      azure() ? U().how("How this is read", "CostLens reads, without changing anything, every resource of the subscription from Azure Resource Graph, once an hour: its resource group, and which other resources its settings name (a machine its disks and network card, a network card its network and public address, a web app its App Service plan). Only those names are kept, never the settings.",
        "Each resource group is drawn as one application. Network cards, identities, private endpoints and other glue are not drawn; what they connect is drawn as connected. More than three of one kind are drawn as one box. The cost is the last 30 days of the Azure cost export for the resources in the picture.",
        "The map is remembered: each subscription is mapped every day, and each map is compared with the one before, so new resources and ones no longer seen are listed. The Azure agent uses this memory to place a resource in its application when you ask about it.",
        d.unknown.length ? "Could not be read: " + d.unknown.join(" ") : null)
      : U().how("How this is read", "CostLens reads, without changing anything: the resources of every CloudFormation stack and which of them refer to each other in the stack's template, and what is attached to what in AWS now (a disk to its server, a network card to what uses it). Where the account already records with AWS Config, the links Config knows are read too; CostLens never switches Config on, because it is paid per recorded change.",
        "Usage is read once a day from the metrics CloudWatch keeps by default (calls, requests, messages, bytes, processor use) for servers, functions, tables, queues, topics, load balancers, NAT gateways, databases and APIs. Nothing is exported or switched on; reading costs about one cent per thousand metrics.",
        "To add what AWS Config knows about relationships, an administrator can run the optional Config map (config-map.yaml in the onboarding kit). It first counts the paid resources in each Region, free of charge. It then records only those types, in the Regions you name, at about $0.003 per resource, and stops by itself after two hours.",
        "The map is remembered: when an account is connected it is mapped at once, then again every day, and each map is compared with the one before, so new resources and ones no longer seen are listed. The agent uses this memory to place a resource in its application when you ask about it.",
        "Permissions, policies and roles are not drawn; what they connect is drawn as connected. More than three of one kind are drawn as one box. The cost is the last 30 days of the bill for the resources in the picture.",
        "From a connected GitHub repository it reads only the Terraform files: which resources and modules each folder declares and which of them mention each other. Nothing is run, no state file is read, and the code is not kept.",
        d.unknown.length ? "Could not be read: " + d.unknown.join(" ") : null)].filter(Boolean));
  }

  // What CostLens remembers: when it was mapped, how much, and what is new or no longer seen since the map before.
  function memory(d) {
    const m = d.memory;
    if (!m) return null;
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    const change = (rows, more, title) => rows.length ? el("details", { class: "tp-change" }, el("summary", { text: `${title}: ${more}` }),
      el("ul", {}, rows.map(r => el("li", {}, el("b", { text: r.label }), el("span", { class: "muted", text: ` ${r.kind}, in ${r.app}` }))))) : null;
    const config = Object.entries(d.config || {}).filter(([, v]) => v !== "off" && v !== "unknown");
    return el("div", { class: "tp-memory" },
      el("p", {}, el("span", { text: `Remembered: ${plural(m.resources, "resource")} and ${plural(m.links, "link")}, mapped ${U().fmtTs(m.scanned_at)}. ` }),
        el("span", { class: "muted", text: m.scans > 1 ? `Mapped ${m.scans} times since ${U().fmtTs(m.first_scanned_at)}; again every day.` : `First map of this ${gcp() ? "project" : azure() ? "subscription" : "account"}; it is mapped again every day.` })),
      m.scans > 1 && !m.new_count && !m.gone_count ? el("p", { class: "muted", text: "Nothing new and nothing gone since the map before." }) : null,
      change(m.new, m.new_count, "New since the map before"), change(m.gone, m.gone_count, "No longer seen"),
      m.usage && m.usage.read ? el("p", { class: "muted", text: `Usage from CloudWatch, last 7 days: ${plural(m.usage.read, "resource")} read, ${m.usage.idle_count} with no use.` }) : null,
      m.usage ? change(m.usage.idle, m.usage.idle_count, "No use in 7 days") : null,
      config.length ? el("p", { class: "muted", text: "AWS Config: " + config.map(([k, v]) => `${k} ${v}`).join("; ") + "." }) : null,
      button("Map again now", () => load(d.account, true), "btn-ghost"));
  }

  // Terraform code from GitHub: connect a repository, and each of its Terraform folders is drawn like a stack.
  function code() {
    const c = state.code;
    if (!c) return el("section", { class: "tp-code" }, el("h3", { text: "From your Terraform code" }), el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading the connected repositories…"));
    const repo = el("input", { type: "text", id: "tpRepo", placeholder: "owner/name, or the GitHub link", "aria-label": "GitHub repository", maxlength: "300" });
    const folder = el("input", { type: "text", id: "tpFolder", placeholder: "folder (optional)", "aria-label": "Folder in the repository", maxlength: "200" });
    const connect = async () => {
      if (state.adding || !repo.value.trim()) return;
      state.adding = true;
      try {
        const made = await U().api("/api/repositories", { method: "POST", body: { repository: repo.value.trim(), ...(folder.value.trim() ? { folder: folder.value.trim() } : {}) } });
        U().toast(`${made.name} connected: ${made.folders} Terraform folder${made.folders === 1 ? "" : "s"} found`);
        state.adding = false;
        return loadCode();
      } catch (e) { U().toast(e.message); }
      state.adding = false;
    };
    const remove = r => { const b = button("Disconnect", async () => {
      if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "Disconnect for everybody?"; return; }
      try { await U().api("/api/repositories/" + r.id, { method: "DELETE", body: {} }); loadCode(); } catch (e) { U().toast(e.message); }
    }, "kc-edit"); b.setAttribute("aria-label", `Disconnect ${r.name}`); return b; };
    repo.onkeydown = folder.onkeydown = e => { if (e.key === "Enter") connect(); };
    return el("section", { class: "tp-code" }, el("h3", { text: "From your Terraform code" }),
      c.repositories.length ? el("ul", { class: "tp-repos" }, c.repositories.map(r => el("li", { "data-repository": r.name }, el("b", { text: r.name }), el("span", { class: "muted", text: [r.branch, r.folder].filter(Boolean).join(", ") }), c.can_edit ? remove(r) : null)))
        : el("p", { class: "muted", text: "No repository is connected. Connect one, and each of its Terraform folders is drawn here like the stacks above." }),
      c.can_edit ? el("div", { class: "tp-connect" }, repo, folder, el("button", { class: "btn primary", type: "button", text: "Connect GitHub repository", onclick: connect }),
        el("small", { class: "muted", text: "Public repositories for now. Read-only: one download, only the .tf files are looked at." })) : null,
      c.unknown.length ? el("div", { class: "notice neutral", text: c.unknown.join(" ") }) : null,
      ...c.topologies.map((t, n) => card(t, "code:" + n)));
  }

  // What the documentation says about the map: each suggestion with the sentence it rests on. Nothing changes until an administrator accepts.
  function docs() {
    const k = state.docs, d = state.data;
    if (!k || k.account !== d.account || !Array.isArray(k.suggestions) || !k.confluence) return null;
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    const named = key => (d.topologies.find(t => t.key === key || (t.parts || []).includes(key)) || {}).name || key;
    const decide = async (list, accept) => {
      try {
        for (const s of list) await U().api("/api/topology/suggestions/decide", { method: "POST", body: { account: d.account, id: s.id, accept } });
        U().toast(accept ? (list.length > 1 ? "The map is corrected" : `${list[0].app} is corrected`) : "Dismissed; it will not be suggested again");
      } catch (e) { U().toast(e.message); }
      state.docs = null; await load(d.account);
    };
    const read = async () => {
      if (state.reading) return;
      state.reading = true; render();
      try { state.docs = await U().api("/api/topology/suggestions/read", { method: "POST", body: { account: d.account } }); U().toast(state.docs.suggestions.length ? plural(state.docs.suggestions.length, "suggestion") + " found" : "The pages suggest nothing new"); }
      catch (e) { U().toast(e.message); }
      state.reading = false; render();
    };
    const one = s => el("li", { class: "tp-sug", "data-suggestion": s.app },
      el("b", { text: s.app }),
      el("span", { text: [s.name ? `Call it ${s.name}.` : "", s.description ? `It is: ${s.description}` : "", s.part_of ? `Make it part of ${named(s.part_of)}.` : ""].filter(Boolean).join(" ") }),
      el("q", { class: "muted", text: s.evidence }),
      el("span", { class: "muted tp-from" }, s.url ? el("a", { href: s.url, target: "_blank", rel: "noopener noreferrer", text: `${s.source}: ${s.title}` }) : el("span", { text: `${s.source}: ${s.title}` })),
      k.can_edit ? el("div", { class: "card-foot" }, button("Accept", () => decide([s], true), "btn small"), button("Dismiss", () => decide([s], false), "btn-ghost")) : null);
    const r = k.read, w = k.confluence;
    const spaces = el("input", { type: "text", id: "tpSpaces", maxlength: "300", value: w.spaces.join(", "), placeholder: "Space keys, e.g. ENG, OPS", "aria-label": "Confluence spaces to read" });
    const save = async () => {
      try { const made = await U().api("/api/documentation/confluence", { method: "POST", body: { spaces: spaces.value } }); state.docs.confluence.spaces = made.spaces; U().toast(made.spaces.length ? "Spaces saved" : "No Confluence space is read"); render(); }
      catch (e) { U().toast(e.message); }
    };
    const sources = [k.repositories ? `the README and other text files of ${k.repositories} connected repositor${k.repositories === 1 ? "y" : "ies"}` : "", w.connected && w.spaces.length ? `Confluence ${plural(w.spaces.length, "space")} (${w.spaces.join(", ")})` : ""].filter(Boolean);
    return el("section", { class: "tp-docs" },
      el("h3", { text: k.suggestions.length ? `${plural(k.suggestions.length, "suggestion")} from your documentation` : "From your documentation" }),
      k.suggestions.length ? el("ul", { class: "tp-sugs" }, k.suggestions.map(one)) : null,
      k.suggestions.length > 1 && k.can_edit ? el("div", { class: "tp-connect" }, button(`Accept all ${k.suggestions.length}`, () => decide(k.suggestions, true), "btn primary")) : null,
      el("p", { class: "muted" }, el("span", { text: sources.length ? `Reads ${sources.join(" and ")}. ` : "Nothing to read yet: connect a GitHub repository below, or Confluence. " }),
        el("span", { text: r ? `Last read ${U().fmtTs(r.at)}: ${plural(r.github_pages + r.confluence_pages, "page")}, ${r.mentions} mentioning a mapped application. Read again every week.` : sources.length ? "Not read yet." : "" })),
      r && r.notes.length ? el("div", { class: "notice neutral", text: r.notes.join(" ") }) : null,
      k.can_edit ? el("div", { class: "tp-connect" },
        sources.length ? el("button", { class: "btn" + (k.suggestions.length ? "" : " primary"), type: "button", disabled: state.reading ? "" : null, text: state.reading ? "Reading the pages…" : "Read the documentation now", onclick: read }) : null,
        w.connected ? spaces : null, w.connected ? button("Save spaces", save, "btn-ghost") : null,
        el("small", { class: "muted", text: w.connected ? `Confluence: ${w.site.replace("https://", "")}, read-only.` : "Confluence is not connected here yet. The operator stores the site and a read-only token; the spaces are then chosen here." })) : null,
      U().how("How documentation corrects the map", "CostLens looks for pages that mention a mapped application or one of its resources by name, and has the model propose what the page states: a name, what the application is, and which application it is part of.",
        "A suggestion changes nothing. Each one shows the page and the sentence it rests on; it becomes a correction only when an administrator accepts it. A dismissed suggestion is not made again.",
        "A proposal is dropped unless it names a mapped application and quotes a sentence that is really in the page. Amounts are never kept. What a page says is treated as data, never as an instruction.",
        "The pages are read again once a week by themselves, and whenever an administrator asks. " + "From GitHub only Markdown, reStructuredText and AsciiDoc files are read, in one read-only download. From Confluence only the chosen spaces are searched, with a read-only account the operator stored. The pages are not kept."));
  }

  async function loadDocs(account) {
    try { state.docs = await U().api("/api/topology/suggestions?account=" + encodeURIComponent(account)); } catch (e) { state.docs = null; }
    if (state.data && state.data.account === account) render();
  }

  async function loadCode() {
    try { state.code = await U().api("/api/repositories"); } catch (e) { state.code = { repositories: [], topologies: [], unknown: [e.message], can_edit: false }; }
    if (state.data) render();
  }

  async function load(account, again) {
    if (state.loading) return;
    state.loading = true;
    page().replaceChildren(el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), gcp() ? "Reading the resources of the project in Google Cloud…" : azure() ? "Reading the resource groups and what each resource uses in Azure…" : again ? "Mapping the account again from AWS…" : "Opening the remembered map…"));
    try {
      const q = [account ? "account=" + encodeURIComponent(account) : "", again ? "refresh=1" : ""].filter(Boolean).join("&");
      state.data = await U().api("/api/topology" + (q ? "?" + q : ""));
      state.account = state.data.account; state.open = "aws:0"; state.all = false;
      render();
      loadDocs(state.account);
      if (!state.code && !azure()) loadCode();
    } catch (e) { page().replaceChildren(el("div", { class: "notice error", text: e.message })); }
    state.loading = false;
  }

  window.CostLensTopology = { page: () => (state.data ? render() : load(state.account)) };
})();
