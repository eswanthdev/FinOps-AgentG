/* Topology: the shape of each application in one account, read from AWS (stacks, what refers to what, what is attached to what).
   The server sends boxes and lines; this draws them. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const SVG = "http://www.w3.org/2000/svg";
  const svg = (name, attrs, ...kids) => { const n = document.createElementNS(SVG, name); Object.entries(attrs || {}).forEach(([k, v]) => n.setAttribute(k, v)); kids.filter(Boolean).forEach(k => n.append(k)); return n; };
  const COLUMNS = ["Comes in", "Runs", "Keeps data", "Supports"];
  const W = 176, H = 46, GAP_X = 64, GAP_Y = 14, TOP = 30;
  let state = { account: "", data: null, open: 0, all: false, loading: false };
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
        const name = svg("text", { x: x + 12, y: y + 20, class: "tp-name" }); name.textContent = short(b.label, 24);
        const kind = svg("text", { x: x + 12, y: y + 36, class: "tp-kind" }); kind.textContent = b.count > 1 ? "shown as one" : b.kind;
        const tip = svg("title"); tip.textContent = `${b.label} (${b.kind})`;
        boxes.append(svg("g", { class: "tp-box" + (b.count > 1 ? " many" : ""), "data-box": b.id }, tip, svg("rect", { x, y, width: W, height: H, rx: 10 }), name, kind));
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
    const head = el("button", { class: "tp-row", type: "button", "aria-expanded": String(open), onclick: () => { state.open = open ? -1 : n; render(); } },
      el("b", { text: t.name }), el("span", { class: "muted", text: `${t.resources} resource${t.resources === 1 ? "" : "s"}` }), el("span", { class: "num", text: t.display ? t.display + " in 30 days" : "" }));
    return el("section", { class: "card tp" + (open ? " open" : ""), "data-topology": t.name }, head, el("p", { class: "tp-what", text: t.description }),
      open ? (t.boxes.length ? draw(t) : el("p", { class: "muted", text: "Nothing in it can be drawn." })) : null,
      open && t.boxes.length && !t.edges.length ? el("p", { class: "muted tp-note", text: "No connections between these could be read, so they are shown side by side." }) : null);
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
      el("div", { class: "vt-owned" }, el("strong", { text: String(d.topologies.length) }), el("span", { text: `application${d.topologies.length === 1 ? "" : "s"} found in ${name}, read from AWS just now or within the last hour` })),
      pick,
      d.topologies.length ? null : el("div", { class: "notice neutral", text: "No CloudFormation stack and no attached resources were found in this account." }),
      ...shown.map((t, n) => card(t, n)),
      d.topologies.length > 5 && !state.all ? button(`Show all ${d.topologies.length}`, () => { state.all = true; render(); }, "kc-edit") : null,
      U().how("How this is read", "CostLens reads, without changing anything: the resources of every CloudFormation stack and which of them refer to each other in the stack's template, and what is attached to what in AWS now (a disk to its server, a network card to what uses it).",
        "Permissions, policies and roles are not drawn; what they connect is drawn as connected. More than three of one kind are drawn as one box. The cost is the last 30 days of the bill for the resources in the picture.",
        d.unknown.length ? "Could not be read: " + d.unknown.join(" ") : null)].filter(Boolean));
  }

  async function load(account) {
    if (state.loading) return;
    state.loading = true;
    page().replaceChildren(el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading the stacks and what is attached to what in AWS…"));
    try {
      state.data = await U().api("/api/topology" + (account ? "?account=" + encodeURIComponent(account) : ""));
      state.account = state.data.account; state.open = 0; state.all = false;
      render();
    } catch (e) { page().replaceChildren(el("div", { class: "notice error", text: e.message })); }
    state.loading = false;
  }

  window.CostLensTopology = { page: () => (state.data ? render() : load(state.account)) };
})();
