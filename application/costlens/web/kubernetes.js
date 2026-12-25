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
    const hide = (r, gone) => { r.hidden = gone; if (r._detail) r._detail.hidden = gone || !r._open; };
    rows.slice(FEW).forEach(r => hide(r, true));
    const all = `Show all ${rows.length} ${what}`;
    const button = el("button", { class: "btn-ghost ai-more", type: "button", "aria-expanded": "false", text: all, onclick: () => {
      const open = button.getAttribute("aria-expanded") !== "true";
      rows.slice(FEW).forEach(r => hide(r, !open));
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
    const detail = w => el("tr", { class: "k8s-detail" }, el("td", { colspan: 8 },
      el("table", { class: "tbl ai-table k8s-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Container" }), el("th", { class: "ai-num", text: "CPU asked / limit" }),
        el("th", { class: "ai-num", text: "CPU used p95 / highest" }), el("th", { class: "ai-num", text: "Memory asked / limit" }),
        el("th", { class: "ai-num", text: "Memory used p95 / highest" }), el("th", { class: "ai-num", text: "Restarts" }))),
        el("tbody", {}, w.containers.map(c => el("tr", {}, el("td", { text: c.name }), el("td", { class: "ai-num", text: `${c.cpu_request} / ${c.cpu_limit}` }),
          el("td", { class: "ai-num", text: `${c.cpu_p95} / ${c.cpu_max}` }), el("td", { class: "ai-num", text: `${c.memory_request} / ${c.memory_limit}` }),
          el("td", { class: "ai-num", text: `${c.memory_p95} / ${c.memory_max}` }),
          el("td", { class: "ai-num", text: c.oom_kills ? `${c.restarts}, ${c.oom_kills} out of memory` : String(c.restarts) })))))));
    const parts = (w, row) => {  // the containers open in a row of their own under the workload, so the columns keep their width
      const n = (w.containers || []).length;
      if (!n) return null;
      const label = `${n} container${n === 1 ? "" : "s"}`;
      const b = el("button", { class: "btn-ghost k8s-open", type: "button", "aria-expanded": "false", text: label + " ▸", onclick: () => {
        const r = row();
        r._open = !r._open;
        if (!r._detail) { r._detail = detail(w); r.after(r._detail); }
        r._detail.hidden = !r._open;
        b.setAttribute("aria-expanded", String(r._open));
        b.textContent = label + (r._open ? " ▾" : " ▸");
      } });
      return b;
    };
    const wl = u.workloads.map(w => { let me; me = el("tr", {},
      el("td", {}, el("b", { text: w.name }), el("small", { text: [w.kind, w.namespace, w.cluster, w.autoscaler ? `autoscaled ${w.autoscaler.min}–${w.autoscaler.max}` : ""].filter(Boolean).join(" · ") }), parts(w, () => me)),
      el("td", { class: "ai-num", text: String(w.pods) }), el("td", { class: "ai-num", text: w.cpu_request }), el("td", { class: "ai-num", text: w.measured_hours ? w.cpu_p95 : "not measured" }),
      el("td", { class: "ai-num muted", text: w.used_of_requested || "" }), el("td", { class: "ai-num", text: w.memory_requested }), el("td", { class: "ai-num", text: w.measured_hours ? w.memory_p95_text : "" }),
      el("td", { class: "muted", text: [w.unset ? "no requests set" : "", w.oom_kills ? `${w.oom_kills} out of memory` : ""].filter(Boolean).join(", ") })); return me; });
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

  // Nodes: each server node and node pool, what is asked of it and used, and its cost on the bill. Serverless capacity (Fargate, Autopilot,
  // virtual nodes) is billed per pod and has no node to manage, so it is named and left out of the rows.
  let nodeWord = "";
  const pct = (asked, used) => [asked ? `${asked} asked` : null, used ? `${used} used` : null].filter(Boolean).join(", ") || "";

  function nodeView(v, days) {
    if (!v) return null;
    const lines = v.clusters.filter(c => !c.servers && c.serverless_nodes).map(c =>
      el("p", { class: "ai-sub", text: `${c.cluster} runs on ${c.serverless.join(" and ")}: billed per pod's requests, with no nodes to manage. Its cost and waste are in the workloads above.` }));
    const servers = v.clusters.filter(c => c.servers);
    if (!servers.length) return lines.length ? section("nodes", "Nodes", "No server nodes", ...lines) : null;
    const old = servers.some(c => !c.requests_known);
    const pools = servers.flatMap(c => c.pools.map(p => el("tr", {},
      el("td", {}, el("b", { text: p.pool }), el("small", { text: [c.cluster, p.instance_types.join(", ")].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: p.spot ? `${p.nodes} (${p.spot} Spot)` : String(p.nodes) }),
      el("td", { class: "ai-num", text: p.cpu_requested_share || "" }), el("td", { class: "ai-num", text: p.memory_requested_share || "" }),
      el("td", { class: "ai-num", text: p.cost || (p.list_monthly ? `${p.list_monthly} a month at list price` : "not in the bill yet") }), el("td", { class: "ai-num muted", text: p.idle || "" }))));
    const rows = v.nodes.map(n => el("tr", { "data-node": n.node },
      el("td", {}, el("b", { text: n.node }), el("small", { text: [n.pool, n.instance_type, n.zone, n.spot ? "Spot" : "", n.compute].filter(Boolean).join(" · ") })),
      el("td", { class: "ai-num", text: n.pods == null ? "" : String(n.pods) }),
      el("td", { class: "ai-num", text: `${n.cpu_allocatable}` }), el("td", { class: "ai-num muted", text: pct(n.cpu_requested_share, n.cpu_used_share) }),
      el("td", { class: "ai-num", text: n.memory_allocatable }), el("td", { class: "ai-num muted", text: n.memory_requested_share ? `${n.memory_requested_share} asked` : "" }),
      el("td", { class: "ai-num", text: n.cost || (n.list_monthly ? `${n.list_monthly} a month at list price` : "") }), el("td", { class: "ai-num muted", text: n.idle || "" })));
    const find = el("input", { type: "search", placeholder: "Find a node or pool", "aria-label": "Find a node or pool", class: "gov-code-find", value: nodeWord });
    const body = el("tbody", {});
    const draw = () => {
      const shown = rows.filter((r, i) => !nodeWord || [v.nodes[i].node, v.nodes[i].pool, v.nodes[i].instance_type].some(x => (x || "").toLowerCase().includes(nodeWord)));
      shown.forEach(r => { r.hidden = false; });
      body.replaceChildren(...shown);
      more.replaceChildren(fold(shown, "nodes") || "");
    };
    const more = el("div", {});
    find.oninput = e => { nodeWord = e.target.value.trim().toLowerCase(); draw(); };
    draw();
    const n = v.nodes.length;
    const listed = v.nodes.some(x => !x.cost && x.list_monthly);
    return section("nodes", "Nodes", `${n} server node${n === 1 ? "" : "s"}${v.nodes.some(x => x.cost) ? `, cost in the last ${days} days` : ""}`,
      ...lines,
      listed ? el("div", { class: "notice neutral", text: "Nodes not in a connected bill are priced at the public list price, before your discounts: on-demand, Linux, in US dollars, for a month of 730 hours. Connect the cloud bill to see what you pay." }) : null,
      old ? el("div", { class: "notice neutral", text: "Requests per node need collector 0.2.0. Upgrade it with the same helm upgrade command; until then nodes show capacity and use only." }) : null,
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Node pool" }), el("th", { class: "ai-num", text: "Nodes" }),
        el("th", { class: "ai-num", text: "CPU asked" }), el("th", { class: "ai-num", text: "Memory asked" }), el("th", { class: "ai-num", text: "Cost" }),
        el("th", { class: "ai-num", text: "Not asked for" }))), el("tbody", {}, pools)),
      n > FEW ? el("div", { class: "ai-tools" }, find) : null,
      el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Node" }), el("th", { class: "ai-num", text: "Pods" }),
        el("th", { class: "ai-num", text: "CPU" }), el("th", { class: "ai-num", text: "" }), el("th", { class: "ai-num", text: "Memory" }), el("th", { class: "ai-num", text: "" }),
        el("th", { class: "ai-num", text: "Cost" }), el("th", { class: "ai-num", text: "Not asked for" }))), body),
      more,
      U().how("How nodes are read",
        "Capacity, requests and use come from the collector: requests are the pods on the node now, use is the p95 of each hour's use.",
        "Cost is the machine under the node in the bill: the EC2 instance on AWS, the Compute Engine VM on Google Cloud. Azure bills the scale set, so its cost is shared equally by the nodes on it.",
        "Not asked for is the part of the cost no pod requested, taking whichever of CPU and memory is asked for more. EKS Auto Mode nodes are servers AWS runs, so they are shown; Fargate, Autopilot and virtual nodes are billed per pod and are not."));
  }

  // By label: workloads grouped by a label the collector reads (team, app, environment...), so costs can be shown back to teams even when
  // namespaces do not match them. Workloads without the label stay in the list as "(no label)".
  let labelKey = "";
  function labelView(l) {
    if (!l || !l.keys.length) return section("labels", "By team or app", "No workload carries a team, app or environment label yet.",
      el("p", { class: "ai-sub", text: "The collector reads the labels app, team, owner, env, environment, cost-center and app.kubernetes.io/name and part-of. Add one to the workloads to group them here." }));
    if (!l.keys.includes(labelKey)) labelKey = l.keys[0];
    const holder = el("div", {});
    const pick = el("select", { "aria-label": "Group by label", onchange: e => { labelKey = e.target.value; draw(); } },
      l.keys.map(k => el("option", { value: k, text: k, selected: k === labelKey })));
    function draw() {
      const rows = l.groups[labelKey].map(g => el("tr", {},
        el("td", {}, el("b", { text: g.value, class: g.none ? "muted" : "" }), el("small", { text: `${g.workloads} workload${g.workloads === 1 ? "" : "s"} in ${g.namespaces} namespace${g.namespaces === 1 ? "" : "s"}` })),
        el("td", { class: "ai-num", text: g.cpu_requested }), el("td", { class: "ai-num", text: g.cpu_used_p95 }), el("td", { class: "ai-num muted", text: g.used_of_requested || "" }),
        el("td", { class: "ai-num", text: g.memory_requested }), l.priced ? el("td", { class: "ai-num", text: g.cost }) : null));
      holder.replaceChildren(el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: labelKey }), el("th", { class: "ai-num", text: "CPU asked" }),
        el("th", { class: "ai-num", text: "CPU used (p95)" }), el("th", { class: "ai-num", text: "Used of asked" }), el("th", { class: "ai-num", text: "Memory asked" }),
        l.priced ? el("th", { class: "ai-num", text: "Cost" }) : null)), el("tbody", {}, rows)), fold(rows, "values") || "");
    }
    draw();
    return section("labels", "By team or app", `${l.workloads} workloads, grouped by a label`,
      el("div", { class: "ai-tools" }, el("label", { class: "k8s-pick" }, "Group by ", pick)), holder,
      U().how("How grouping by label works",
        "Labels come from the collector, which reads only the label keys it is told to. Requests and use are the collector's last 30 days.",
        l.priced ? "Cost is each workload's cost in the bill for the period above, added up for each value of the label." : "The bill does not split cost by workload here, so only requests and use are shown.",
        "Workloads without the label are kept as (no label), so the groups always add up to all the workloads."));
  }

  // What to change: CostLens's checks on what the collector measured. Each card has its evidence, the change, what it saves (one card per
  // cluster carries the money; the workload cards say what they free) and the Optimize decision form. Nothing is changed in a cluster.
  const SEVERITY = { high: "Act first", medium: "Worth doing", low: "When there is time" };
  let changeWord = "";

  function container(c) {
    if (c.oom_kills != null) return el("tr", {}, el("td", { text: c.container }), el("td", { class: "ai-num", text: `${c.memory_limit} → ${c.memory_limit_proposed}` }),
      el("td", { class: "ai-num", text: `${c.memory_request} → ${c.memory_proposed}` }), el("td", { class: "ai-num muted", text: `highest ${c.memory_max}` }),
      el("td", { class: "ai-num muted", text: `${c.oom_kills} killed, ${c.hours} h` }));
    return el("tr", {}, el("td", { text: c.container }),
      el("td", { class: "ai-num", text: `${c.cpu_request} → ${c.cpu_proposed}` }), el("td", { class: "ai-num", text: `${c.memory_request} → ${c.memory_proposed}` }),
      el("td", { class: "ai-num muted", text: `CPU p95 ${c.cpu_p95}, highest ${c.cpu_max}` }), el("td", { class: "ai-num muted", text: `memory highest ${c.memory_max}, ${c.hours} h` }));
  }

  function card(c, reload) {
    const form = el("div", { class: "k8s-form", hidden: true });
    const money = c.monthly_savings ? (c.counted ? `${c.monthly_savings} a month` : `${c.monthly_savings} a month at list price`)
      : c.frees ? `Frees ${c.frees.cpu} and ${c.frees.memory}` : "Not priced";
    const decided = c.decision ? window.CostLensDecisions.statusText(c.decision.status) : null;
    const copy = el("button", { class: "btn-ghost", type: "button", text: "Copy the change", onclick: async () => {
      try { await navigator.clipboard.writeText(c.change); U().toast("Copied"); } catch (_) { U().toast("The browser did not allow copying."); } } });
    const open = el("button", { class: "btn" + (c.decision ? "" : " primary"), type: "button", text: c.decision ? "See the decision" : "Decide", "aria-expanded": "false",
      onclick: () => {
        const show = form.hidden;
        form.hidden = !show;
        open.setAttribute("aria-expanded", String(show));
        if (show && !form.childElementCount) window.CostLensDecisions.form(form, c, null, reload);
      } });
    const where = c.kind === "Cluster" ? [c.cluster, c.region] : [c.kind, c.namespace, c.cluster];
    const box = el("article", { class: "k8s-card", "data-rule": c.rule_id, "data-id": c.id },
      el("div", { class: "k8s-head" },
        el("div", {}, el("h4", { text: c.title }), el("small", { text: [c.kind === "Cluster" ? "" : c.workload, ...where].filter(Boolean).join(" · ") })),
        el("div", { class: "k8s-money" }, el("strong", { text: money }), el("small", { text: decided || SEVERITY[c.severity] }))),
      el("p", { class: "k8s-action", text: c.action }),
      c.containers.length ? el("table", { class: "tbl ai-table k8s-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Container" }),
        el("th", { class: "ai-num", text: c.rule_id === "k8s-oom" ? "Memory limit" : "CPU asked" }), el("th", { class: "ai-num", text: "Memory asked" }),
        el("th", { class: "ai-num", text: "Used" }), el("th", { class: "ai-num", text: "" }))), el("tbody", {}, c.containers.map(container))) : null,
      c.nodes && c.nodes.needed ? el("p", { class: "ai-sub", text: `${c.nodes.now} ${c.nodes.instance_type} nodes now; requests after the changes: ${c.nodes.cpu_requested}, ${c.nodes.memory_requested}.` }) : null,
      c.nodes && c.nodes.daemon_share ? el("p", { class: "ai-sub", text: `${c.nodes.now} ${c.nodes.instance_type} nodes; what runs on every node asks for ${c.nodes.daemon_share} of each.` }) : null,
      c.hpa ? el("p", { class: "ai-sub", text: `Minimum ${c.hpa.min} → ${c.hpa.proposed} pods${c.hpa.max ? `, maximum ${c.hpa.max}` : ""}. Busiest container at ${c.hpa.busy} of its CPU request (p95), ${c.hpa.hours} hours.` }) : null,
      c.workloads ? el("p", { class: "ai-sub", text: `Can move: ${c.workloads.join(", ")}${c.more_workloads ? ` and ${c.more_workloads} more` : ""}.` }) : null,
      c.graviton ? el("table", { class: "tbl ai-table k8s-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Now" }), el("th", { text: "Graviton" }),
        el("th", { class: "ai-num", text: "Nodes" }), el("th", { class: "ai-num", text: "List price an hour" }))),
        el("tbody", {}, c.graviton.map(g => el("tr", {}, el("td", { text: g.from }), el("td", { text: g.to }), el("td", { class: "ai-num", text: String(g.nodes) }),
          el("td", { class: "ai-num muted", text: g.from_hourly && g.to_hourly ? `${g.from_hourly} → ${g.to_hourly}` : "not in the price list" }))))) : null,
      c.steady ? el("p", { class: "ai-sub", text: "Never fewer than: " + Object.entries(c.steady).map(([t, n]) => `${n} × ${t}`).join(", ") + "." }) : null,
      c.volume ? el("p", { class: "ai-sub", text: `${c.volume.size}, storage class ${c.volume.storage_class || "default"}.` }) : null,
      el("pre", { class: "k8s-change", text: c.change }),
      el("div", { class: "k8s-tools" }, open, copy, el("a", { class: "btn-ghost", href: c.learn, target: "_blank", rel: "noopener", text: "Read about it" })),
      U().how("Why this card", c.why, c.saving_basis, `Confidence ${c.confidence}, risk ${c.risk}, effort ${c.effort.toLowerCase()}.`,
        "Make the lasting change where the workload is defined (its manifest, Helm values or GitOps repository); the kubectl line is for a quick check. The collector shows CostLens when it is made."),
      form);
    // a page can hold cards of several clouds: whatever is done on this card is about its own cloud's cluster
    ["click", "keydown", "submit", "change"].forEach(t => box.addEventListener(t, () => { if (c.cloud) U().state.cloud = c.cloud; }, true));
    return box;
  }

  function changes(r, reload) {
    if (!r.collector) return section("changes", "What to change", "Install the CostLens collector to get changes for each workload.",
      el("p", { class: "ai-sub", text: "The checks read what each container asks for against what it used; the bill alone cannot say that." }));
    const t = r.totals;
    const head = t.cards ? (t.monthly_savings ? `${t.monthly_savings} a month to save, on ${t.cards} change${t.cards === 1 ? "" : "s"}` : `${t.cards} change${t.cards === 1 ? "" : "s"}, none added to a total yet`)
      : r.waiting.length ? "Measuring: the checks need a full day of data" : "Nothing to change";
    const find = el("input", { type: "search", placeholder: "Find a change", "aria-label": "Find a change by workload, namespace or cluster", class: "gov-code-find", value: changeWord,
      oninput: e => { changeWord = e.target.value.trim().toLowerCase(); draw(); } });
    const body = el("div", { class: "k8s-cards" });
    function draw() {
      const shown = r.cards.filter(c => !changeWord || [c.workload, c.namespace, c.cluster, c.title].some(x => (x || "").toLowerCase().includes(changeWord)));
      const items = shown.map(c => card(c, reload));
      body.replaceChildren(...(items.length ? items : [el("p", { class: "ai-sub", text: changeWord ? "Nothing matches." : "Nothing to change in what was measured." })]),
        fold(items, "changes") || "");
    }
    draw();
    return section("changes", "What to change", head,
      r.waiting.length ? el("ul", { class: "azure-notes" }, r.waiting.map(w => el("li", { text: w.text }))) : null,
      r.cards.length > FEW ? el("div", { class: "ai-tools" }, find) : null,
      r.cards.length ? body : null,
      (r.notes || []).length ? el("ul", { class: "azure-notes" }, r.notes.map(n => el("li", { text: n }))) : null,
      U().how("How the changes are worked out",
        `A check fires only on a container measured for ${r.min_hours} hours or more. CPU is proposed at the p95 of the hourly p95s plus a quarter; memory at the highest use seen plus 15%.`,
        "Lower requests save money only when the cluster then runs on fewer nodes, so the money sits on the cluster's card, priced from the last 30 days of its node cost on the bill. The workload cards say how much they free.",
        "The node checks (Spot, Graviton, node size, commitments) are shown but never added to the total: they overlap the fewer-nodes card and each other. Graviton is priced at AWS list prices; Spot, node size and commitments are not priced here.",
        "Workloads in kube-system and the cloud's own add-on namespaces are left out: their requests are set by the cloud or the add-on."));
  }

  async function changesInto(slot, cloud) {  // cloud: read another cloud's clusters than the page's (the Kubernetes workspace's Optimize)
    const token = slot._k = {};
    slot.replaceChildren(waiting("Checking what to change…"));
    try {
      const r = await U().api("/api/kubernetes/changes", cloud ? { headers: { "X-CostLens-Cloud": cloud } } : undefined);
      if (slot._k === token) slot.replaceChildren(changes(r, () => changesInto(slot, cloud)));
    } catch (e) {
      if (slot._k === token) slot.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }),
        el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => changesInto(slot, cloud) })));
    }
  }

  // Connected clusters: one key per cluster, made here by an administrator, with the commands that install the collector. The key is shown
  // once. Each cluster says what it still lacks: the collector's first report, a quiet collector, or the bill's pod costs.
  const copyButton = (text, label) => el("button", { class: "btn-ghost", type: "button", text: label || "Copy", onclick: async () => {
    try { await navigator.clipboard.writeText(text); U().toast("Copied"); } catch (_) { U().toast("The browser did not allow copying."); } } });
  const when = t => { try { return U().fmtTs(t); } catch (_) { return t; } };

  function made(m, slot) {
    const step = m.bill_step;
    return el("div", { class: "k8s-made", "data-made": m.cluster },
      el("div", { class: "notice neutral", text: `The key for ${m.cluster} is shown only now. Copy it before you leave this page; it ends in ${m.hint}.` }),
      el("div", { class: "k8s-key" }, el("code", { text: m.key }), copyButton(m.key, "Copy the key")),
      el("h4", { text: "1. " + step.title }), el("p", { class: "ai-sub", text: step.text }),
      step.command ? el("div", {}, el("pre", { class: "k8s-change", text: step.command }), copyButton(step.command)) : null,
      el("h4", { text: "2. Install the collector" }),
      el("p", { class: "ai-sub", text: "Run these where kubectl reaches the cluster. The second line asks for the key, so it never lands in a command or the shell history." }),
      el("pre", { class: "k8s-change", text: m.install }), copyButton(m.install, "Copy the commands"),
      el("ul", { class: "azure-notes" }, m.needs.map(n => el("li", { text: "Needs " + n + "." }))),
      el("h4", { text: "3. Check it" }),
      el("p", { class: "ai-sub", text: "The collector sends its first report within the hour; the cluster then shows as reporting below." }),
      el("pre", { class: "k8s-change", text: m.check }),
      el("div", {}, el("button", { class: "btn", type: "button", text: "Done", onclick: () => connectInto(slot) })));
  }

  function connections(r, slot) {
    const add = el("div", { class: "k8s-connect", hidden: true });
    const name = el("input", { type: "text", placeholder: "Cluster name, as the cloud shows it", "aria-label": "Cluster name", maxlength: 49, autocomplete: "off", spellcheck: "false" });
    const go = el("button", { class: "btn primary", type: "submit", text: "Make the key and commands" });
    const err = el("p", { class: "k8s-error", role: "alert", hidden: true });
    add.append(el("form", { class: "k8s-connect-form", onsubmit: async e => {
      e.preventDefault();
      go.disabled = true; err.hidden = true;
      try {
        const m = await U().api("/api/kubernetes/connect", { method: "POST", body: { cluster: name.value.trim() } });
        add.replaceChildren(made(m, slot));
      } catch (x) { err.textContent = x.message; err.hidden = false; } finally { go.disabled = false; }
    } }, name, go), err);
    const open = r.can_connect ? el("button", { class: "btn primary", type: "button", text: "Connect a cluster", "aria-expanded": "false", onclick: () => {
      add.hidden = !add.hidden; open.setAttribute("aria-expanded", String(!add.hidden)); if (!add.hidden) name.focus(); } }) : null;
    const rows = r.clusters.map(c => el("tr", { "data-cluster": c.cluster },
      el("td", {}, el("strong", { text: c.cluster }), c.nodes ? el("small", { class: "muted", text: ` ${c.nodes} nodes` }) : null),
      el("td", { text: c.reporting ? `Reporting, last ${when(c.last_report)}` : c.last_report ? `Quiet since ${when(c.last_report)}` : "No report yet" }),
      el("td", { text: !c.in_bill ? "Not in the bill yet" : c.pods_in_bill ? "In the bill, with pods" : "In the bill" }),
      el("td", {}, c.todo.length ? el("ul", { class: "k8s-todo" }, c.todo.map(t => el("li", { text: t }))) : el("span", { text: "Ready" })),
      el("td", { class: "ai-num" }, c.key ? el("span", { class: "muted", text: "Key " + c.key + " " }) : null,
        c.key && r.can_connect ? el("button", { class: "btn-ghost", type: "button", text: "Revoke", onclick: async () => {
          if (!window.confirm(`Revoke the key for ${c.cluster}? Its collector stops being accepted until a new key is set.`)) return;
          try { await U().api("/api/kubernetes/connect/revoke", { method: "POST", body: { cluster: c.cluster } }); U().toast("Key revoked"); connectInto(slot); }
          catch (x) { U().toast(x.message); } } }) : null)));
    const ready = r.clusters.filter(c => c.ready).length;
    const head = r.clusters.length ? `${r.clusters.length} cluster${r.clusters.length === 1 ? "" : "s"}, ${ready} ready` : "No cluster connected yet";
    return section("connect", "Connected clusters", head,
      el("div", { class: "ai-tools" }, open),
      add,
      r.clusters.length ? el("table", { class: "tbl ai-table k8s-table k8s-linked" }, el("thead", {}, el("tr", {}, el("th", { text: "Cluster" }), el("th", { text: "Collector" }),
        el("th", { text: "Bill" }), el("th", { text: "Still to do" }), el("th", { class: "ai-num", text: "" }))), el("tbody", {}, rows)) : null,
      r.clusters.length > FEW ? fold(rows, "clusters") : null,
      U().how("How connecting works",
        "Each cluster gets its own key, which can report that cluster only. The collector is one read-only pod per cluster: it reads metrics-server and the Kubernetes API, and sends one summary an hour.",
        `The Helm chart comes from this site (${r.site}/charts), so nothing else is needed but kubectl and Helm.`,
        `A cluster is quiet when no report has arrived for ${r.quiet_hours} hours.`,
        r.can_connect ? null : "Administrators connect clusters and revoke keys."));
  }

  async function connectInto(slot) {
    const token = slot._c = {};
    try {
      const r = await U().api("/api/kubernetes/connect");
      if (slot._c === token) slot.replaceChildren(connections(r, slot));
    } catch (e) {
      if (slot._c === token) slot.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }),
        el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => connectInto(slot) })));
    }
  }

  let target = null;  // the page the Kubernetes workspace draws into; the cloud workspaces' own tab when null
  async function page(into) {
    if (into) target = into;
    const holder = target || document.getElementById("kubernetesPage");
    const token = holder._k = {};
    holder.replaceChildren(waiting("Reading Kubernetes costs from the bill…"));
    let r;
    try { r = await U().api("/api/kubernetes?days=" + days); }
    catch (e) {
      if (holder._k !== token) return;
      holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => page() })));
      return;
    }
    if (holder._k !== token) return;
    const periods = el("div", { class: "ai-periods", role: "group", "aria-label": "Period" }, r.window.periods.map(d =>
      el("button", { class: "ai-period" + (d === days ? " active" : ""), type: "button", "aria-pressed": String(d === days), text: `${d} days`, onclick: () => { days = d; page(); } })));
    const notes = (r.notes || []).length ? el("ul", { class: "azure-notes" }, r.notes.map(n => el("li", { text: n }))) : null;
    const slot = el("div", { class: "k8s-slot" });
    changesInto(slot);
    const linked = el("div", { class: "k8s-slot" });
    connectInto(linked);
    if (r.status !== "ok") { holder.replaceChildren(periods, el("div", { class: "notice neutral", text: r.reason }), linked, slot, notes, r.usage ? usage(r.usage) : null, nodeView(r.node_view, r.window.days), r.labels ? labelView(r.labels) : null); return; }
    const t = r.totals;
    holder.replaceChildren(periods,
      el("div", { class: "kpis azure-kpis" },
        U().kpi("Kubernetes cost", t.cost, `${t.clusters} cluster${t.clusters === 1 ? "" : "s"}, last ${r.window.days} days`),
        t.split ? U().kpi("Used by pods", t.allocated, "What workloads asked for") : U().kpi("Used by pods", "—", "Not split by namespace yet"),
        t.split ? U().kpi("Idle capacity", t.idle, "Paid for, asked for by no pod") : null),
      linked,
      slot,
      clusters(r),
      t.split ? split(r) : null,
      usage(r.usage),
      nodeView(r.node_view, r.window.days),
      labelView(r.labels),
      notes,
      U().how("How these numbers are made",
        `From ${WHERE[r.cloud]}, ${U().fmtDate(r.window.start)} to ${U().fmtDate(r.window.end)}, before credits.`,
        "Cost is the control plane plus the nodes and what runs on them. Used by pods is what each pod's CPU and memory requests take of its node.",
        "Idle is the part of a node that no pod requested. On Google Cloud, system overhead is what Kubernetes keeps for itself; not split is what Google could not assign.",
        r.cloud === "azure" ? "Azure's export names clusters and node pools only. Namespaces come with the CostLens collector." : "Nothing in the cluster is read or changed: this page uses the bill only."));
  }

  window.CostLensKubernetes = { page, connectInto, changesInto };
})();
