/* Kubernetes: what each cluster costs, split by namespace and workload, and the capacity no pod asked for. Read from the cloud bill
   (EKS split cost allocation data, GKE cost allocation labels, AKS cluster tags). The server does all the arithmetic; this file shows it.
   All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const FEW = 5;  // long lists start with this many lines
  let days = 30, topic = "namespaces", word = "";

  const waiting = text => el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), text);
  const section = (id, title, sub, ...rest) => el("section", { class: "card ai-section", "data-section": id, "aria-label": title },
    el("h3", { text: title }), sub ? el("p", { class: "ai-sub", text: sub }) : null, ...rest);
  const WHERE = { aws: "the AWS bill (split cost allocation data)", gcp: "the Cloud Billing detailed export (GKE cost allocation)", azure: "the Azure cost export" };

  function fold(rows, what) {
    if (rows.length <= FEW + 1) return null;
    rows.slice(FEW).forEach(r => { r.hidden = true; });
    const all = `Show all ${rows.length} ${what}`;
    const button = el("button", { class: "btn-ghost ai-more", type: "button", "aria-expanded": "false", text: all, onclick: () => {
      const open = button.getAttribute("aria-expanded") !== "true";
      rows.slice(FEW).forEach(r => { r.hidden = !open; });
      button.setAttribute("aria-expanded", String(open));
      button.textContent = open ? "Show fewer" : all;
    } });
    return button;
  }

  function clusters(r) {
    const lines = r.clusters.map(c => el("tr", {},
      el("td", {}, el("b", { text: c.name }), el("small", { text: [c.account, c.regions.join(", ")].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: c.total }), el("td", { class: "ai-num muted", text: c.control }), el("td", { class: "ai-num muted", text: c.nodes }),
      el("td", { class: "ai-num", text: c.split ? c.allocated : "—" }), el("td", { class: "ai-num", text: c.split ? c.idle : "—" }),
      el("td", { class: "ai-num muted", text: c.idle_share || "" })));
    return section("clusters", "Clusters", null,
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Cluster" }), el("th", { class: "ai-num", text: "Cost" }),
        el("th", { class: "ai-num", text: "Control plane" }), el("th", { class: "ai-num", text: "Nodes" }), el("th", { class: "ai-num", text: "Used by pods" }),
        el("th", { class: "ai-num", text: "Idle" }), el("th", { class: "ai-num", text: "Idle share" }))), el("tbody", {}, lines)),
      fold(lines, "clusters"),
      r.cloud === "azure" ? pools(r) : null);
  }

  function pools(r) {
    const all = r.clusters.flatMap(c => c.pools.map(p => ({ cluster: c.name, ...p })));
    if (!all.length) return null;
    return el("div", { class: "ai-near" }, el("h4", { text: "Node pools" }),
      el("ul", { class: "ai-keys" }, all.map(p => el("li", {}, el("span", { text: `${p.cluster} / ${p.name}` }), el("strong", { text: p.cost })))));
  }

  function split(r) {
    const tabs = el("div", { class: "ai-topics", role: "group", "aria-label": "Split by" }, [["namespaces", "Namespaces"], ["workloads", "Workloads"]].map(([k, label]) =>
      el("button", { class: "ai-topic", type: "button", "data-topic": k, "aria-pressed": String(k === topic), text: label, onclick: () => { topic = k; draw(); } })));
    const find = el("input", { type: "search", placeholder: "Find a namespace or workload", "aria-label": "Find a namespace or workload", class: "gov-code-find",
      value: word, oninput: e => { word = e.target.value.trim().toLowerCase(); draw(); } });
    const body = el("div");
    function draw() {
      [...tabs.children].forEach(b => b.setAttribute("aria-pressed", String(b.dataset.topic === topic)));
      const ns = topic === "namespaces";
      const items = (ns ? r.namespaces : r.workloads).filter(x => !word || [x.cluster, x.namespace, x.workload].some(t => (t || "").toLowerCase().includes(word)));
      if (!items.length) { body.replaceChildren(el("p", { class: "ai-sub", text: word ? "Nothing matches." : "Nothing was split in this period." })); return; }
      const lines = items.map(x => el("tr", { class: x.special ? "muted" : "" },
        el("td", {}, el("b", { text: ns ? x.namespace : x.workload }), el("small", { text: ns ? x.cluster : [x.kind, x.namespace, x.cluster].filter(Boolean).join(" · ") })),
        el("td", { class: "ai-num", text: x.cost }), el("td", { class: "ai-num muted", text: ns ? (x.share || "") : "" }),
        el("td", { class: "ai-num muted", text: ns ? (x.idle || "") : "" })));
      body.replaceChildren(el("table", { class: "tbl ai-table" },
        el("thead", {}, el("tr", {}, el("th", { text: ns ? "Namespace" : "Workload" }), el("th", { class: "ai-num", text: "Cost" }),
          el("th", { class: "ai-num", text: ns ? "Share of cluster" : "" }), el("th", { class: "ai-num", text: ns && r.cloud === "aws" ? "Idle share" : "" }))),
        el("tbody", {}, lines)), fold(lines, ns ? "namespaces" : "workloads"));
    }
    draw();
    return section("split", "Where the cluster money goes", null, el("div", { class: "ai-tools" }, tabs, find), body);
  }

  // What the CostLens collector measured in the cluster: requests against the p95 and highest use of the last 30 days.
  function usage(u) {
    if (!u) return section("usage", "Requested and used", "Install the CostLens collector to see what each workload asks for against what it uses.",
      el("p", { class: "ai-sub", text: "One read-only pod per cluster, from the Helm chart in kubernetes-collector. It sends an hourly summary and changes nothing." }));
    const cl = u.clusters.map(c => el("tr", {},
      el("td", {}, el("b", { text: c.name }), el("small", { text: [c.provider, c.region, `${c.nodes} nodes`, c.spot_nodes ? `${c.spot_nodes} Spot` : ""].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: c.cpu_allocatable }), el("td", { class: "ai-num", text: c.cpu_requested }), el("td", { class: "ai-num", text: c.cpu_used_p95 }),
      el("td", { class: "ai-num muted", text: c.requested_share || "" }), el("td", { class: "ai-num muted", text: c.used_of_requested || "" }),
      el("td", { class: "ai-num muted", text: `${c.hours} h` })));
    const wl = u.workloads.map(w => el("tr", {},
      el("td", {}, el("b", { text: w.name }), el("small", { text: [w.kind, w.namespace, w.cluster, w.autoscaler ? `autoscaled ${w.autoscaler.min}–${w.autoscaler.max}` : ""].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: String(w.pods) }), el("td", { class: "ai-num", text: w.cpu_request }), el("td", { class: "ai-num", text: w.measured_hours ? w.cpu_p95 : "not measured" }),
      el("td", { class: "ai-num muted", text: w.used_of_requested || "" }), el("td", { class: "ai-num", text: w.memory_requested }), el("td", { class: "ai-num", text: w.measured_hours ? w.memory_p95_text : "" }),
      el("td", { class: "muted", text: [w.unset ? "no requests set" : "", w.oom_kills ? `${w.oom_kills} out of memory` : ""].filter(Boolean).join(", ") })));
    return section("usage", "Requested and used", "From the CostLens collector: the last 30 days, p95 of each hour's use.",
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Cluster" }), el("th", { class: "ai-num", text: "Allocatable CPU" }),
        el("th", { class: "ai-num", text: "Requested" }), el("th", { class: "ai-num", text: "Used (p95)" }), el("th", { class: "ai-num", text: "Requested of allocatable" }),
        el("th", { class: "ai-num", text: "Used of requested" }), el("th", { class: "ai-num", text: "Measured" }))), el("tbody", {}, cl)),
      el("h4", { text: "Workloads, most CPU asked for and never used first" }),
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Workload" }), el("th", { class: "ai-num", text: "Pods" }),
        el("th", { class: "ai-num", text: "CPU asked" }), el("th", { class: "ai-num", text: "CPU used (p95)" }), el("th", { class: "ai-num", text: "Used of asked" }),
        el("th", { class: "ai-num", text: "Memory asked" }), el("th", { class: "ai-num", text: "Memory used (p95)" }), el("th", { text: "" }))), el("tbody", {}, wl)),
      fold(wl, "workloads"));
  }

  async function page() {
    const holder = document.getElementById("kubernetesPage");
    const token = holder._k = {};
    holder.replaceChildren(waiting("Reading Kubernetes costs from the bill…"));
    let r;
    try { r = await U().api("/api/kubernetes?days=" + days); }
    catch (e) {
      if (holder._k !== token) return;
      holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: page })));
      return;
    }
    if (holder._k !== token) return;
    const periods = el("div", { class: "ai-periods", role: "group", "aria-label": "Period" }, r.window.periods.map(d =>
      el("button", { class: "ai-period" + (d === days ? " active" : ""), type: "button", "aria-pressed": String(d === days), text: `${d} days`, onclick: () => { days = d; page(); } })));
    const notes = (r.notes || []).length ? el("ul", { class: "azure-notes" }, r.notes.map(n => el("li", { text: n }))) : null;
    if (r.status !== "ok") { holder.replaceChildren(periods, el("div", { class: "notice neutral", text: r.reason }), notes, r.usage ? usage(r.usage) : null); return; }
    const t = r.totals;
    holder.replaceChildren(periods,
      el("div", { class: "kpis azure-kpis" },
        U().kpi("Kubernetes cost", t.cost, `${t.clusters} cluster${t.clusters === 1 ? "" : "s"}, last ${r.window.days} days`),
        t.split ? U().kpi("Used by pods", t.allocated, "What workloads asked for") : U().kpi("Used by pods", "—", "Not split by namespace yet"),
        t.split ? U().kpi("Idle capacity", t.idle, "Paid for, asked for by no pod") : null),
      clusters(r),
      t.split ? split(r) : null,
      usage(r.usage),
      notes,
      U().how("How these numbers are made",
        `From ${WHERE[r.cloud]}, ${U().fmtDate(r.window.start)} to ${U().fmtDate(r.window.end)}, before credits.`,
        "Cost is the control plane plus the nodes and what runs on them. Used by pods is what each pod's CPU and memory requests take of its node.",
        "Idle is the part of a node that no pod requested. On Google Cloud, system overhead is what Kubernetes keeps for itself; not split is what Google could not assign.",
        r.cloud === "azure" ? "Azure's export names clusters and node pools only. Namespaces come with the CostLens collector." : "Nothing in the cluster is read or changed: this page uses the bill only."));
  }

  window.CostLensKubernetes = { page };
})();
