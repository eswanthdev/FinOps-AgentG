/* The Optimize rules: what CostLens checks and with which thresholds, read from the rules table. Everyone reads them; only the
   CostLens team changes them (the server refuses anyone else). Text is set with textContent only. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const local = { set: "cloud", service: "", search: "", shown: 5, open: null, data: null };
  const NAMES = { aws: "AWS", azure: "Azure", gcp: "Google Cloud", k8s: "Kubernetes" };
  const titleOf = r => r.title || r.action || r.id;
  const value = v => Array.isArray(v) ? v.join(", ") : typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);

  async function load() {
    const path = local.set === "k8s" ? "/api/kubernetes/rules" : "/api/rules";
    local.data = await U().api(path + (local.service ? "?service=" + encodeURIComponent(local.service) : ""));
  }

  async function render() {
    const page = document.getElementById("rulesPage");
    page.replaceChildren(h("p", { class: "muted", text: "Reading the rules…" }));
    try { await load(); } catch (e) { page.replaceChildren(h("p", { class: "notice error", role: "alert", text: e.message })); return; }
    draw();
  }

  function draw() {
    const page = document.getElementById("rulesPage"), d = local.data;
    const words = local.search.trim().toLowerCase();
    const found = d.rules.filter(r => !words || [r.id, titleOf(r), r.service, r.resource].filter(Boolean).join(" ").toLowerCase().includes(words));
    const on = d.rules.filter(r => r.enabled !== false).length;
    const set = (key, text) => h("button", { type: "button", role: "tab", class: local.set === key ? "on" : "", "aria-selected": String(local.set === key), text,
      onclick: async () => { local.set = key; local.service = ""; local.shown = 5; local.open = null; await render(); } });
    const pick = h("select", { "aria-label": "Service", onchange: async e => { local.service = e.target.value; local.shown = 5; local.open = null; await render(); } },
      h("option", { value: "", text: `Every service (${d.services.reduce((n, s) => n + s.rules, 0)})` }),
      d.services.map(s => h("option", { value: s.service, selected: s.service === local.service ? "selected" : undefined,
        text: `${s.service.replace(/-/g, " ")} (${s.rules}${s.on !== s.rules ? ", " + s.on + " on" : ""})` })));
    page.replaceChildren(
      h("div", { class: "page-head" }, h("h2", { text: "Optimize rules" }),
        h("button", { type: "button", class: "btn small", text: "Back to Optimize", onclick: () => U().showView("optimize") })),
      h("p", { class: "kpi-line" }, h("b", { text: String(on) }), ` of ${d.rules.length} ${NAMES[d.cloud]} rules${local.service ? " for " + local.service.replace(/-/g, " ") : ""} are on`),
      U().how ? U().how("Where the rules come from", [
        "Every rule is kept in one table, outside the program, so a threshold or a new rule changes without a release.",
        d.can_edit ? "You can change rules: each change is a new version, with who made it and why, and the earlier versions are kept."
                   : "Rules are changed by the CostLens team only. Each change is a new version, with who made it and why.",
        "The measuring itself (the bill queries, the metrics read, the prices) is CostLens's program: a rule cannot ask for a check CostLens does not have."]) : null,
      h("div", { class: "tabs", role: "tablist", "aria-label": "Rule set" }, set("cloud", NAMES[d.cloud === "k8s" ? (U().state.cloud || "aws") : d.cloud] || "Cloud"), set("k8s", "Kubernetes")),
      h("div", { class: "rl-bar" }, pick, h("input", { type: "search", placeholder: "Search rules", "aria-label": "Search rules", value: local.search,
        oninput: e => { local.search = e.target.value; local.shown = 5; draw(); const box = document.querySelector("#rulesPage input[type=search]"); box.focus(); box.setSelectionRange(box.value.length, box.value.length); } })),
      h("ul", { class: "rl-list" }, found.slice(0, local.shown).map(row)),
      found.length > local.shown ? h("button", { type: "button", class: "btn small", text: `Show more (${found.length - local.shown} left)`,
        onclick: () => { local.shown += 25; draw(); } }) : null,
      found.length ? null : h("p", { class: "muted", text: "No rule matches." }));
  }

  function row(r) {
    const open = local.open === r.id;
    return h("li", {},
      h("button", { type: "button", class: "rl-row", "aria-expanded": String(open), onclick: () => { local.open = open ? null : r.id; draw(); } },
        h("span", { text: titleOf(r) }), h("span", { class: r.enabled === false ? "rl-off" : "", text: r.enabled === false ? "Off" : r.checked === false ? "Not checked" : "On" }),
        h("small", { text: [r.id, r.service || r.resource || r.family].filter(Boolean).join(" · ") }),
        h("small", { text: r.version ? `Version ${r.version}` : "" })),
      open ? detail(r) : null);
  }

  function detail(r) {
    const params = Object.entries(r.parameters || {});
    const facts = [["Action", r.action && r.title ? r.action : null], ["Why", r.why], ["When it fires", r.criteria], ["Confidence", r.confidence], ["Risk", r.risk],
      ["Checked by CostLens", r.checked === false ? "No: CostLens has no check for this rule yet, so it never makes a recommendation" : null],
      ["Last changed", r.edited_at ? `${U().fmtTs ? U().fmtTs(r.edited_at) : r.edited_at} by ${r.edited_by || "CostLens"}` : null], ["Why it changed", r.note]].filter(f => f[1]);
    const links = (r.sources || []).concat(r.source_url ? [r.source_url] : []).filter(u => /^https:\/\//.test(u));
    const box = h("div", { class: "rl-detail" },
      h("dl", {}, facts.map(([k, v]) => [h("dt", { text: k }), h("dd", { text: String(v) })]),
        params.map(([k, v]) => [h("dt", { text: k.replace(/_/g, " ") }), h("dd", { text: value(v) })])),
      links.length ? h("p", {}, links.map(u => h("a", { href: u, target: "_blank", rel: "noopener noreferrer", text: new URL(u).hostname + " ", }))) : null,
      local.data.can_edit ? editForm(r) : null,
      h("div", { class: "rl-hist" }));
    history(r, box.lastChild);
    return box;
  }

  async function history(r, into) {
    if (!r.version || r.version < 2) return;
    try {
      const found = await U().api(`/api/rules/history?set=${local.set === "k8s" ? "k8s" : ""}&id=${encodeURIComponent(r.id)}`);
      if (!found.versions.length) return;
      into.replaceChildren(h("b", { text: "Earlier versions" }), h("ol", { class: "rl-history" }, found.versions.slice(0, 10).map(v =>
        h("li", { text: `Version ${v.version}${v.edited_by ? ", " + v.edited_by : ""}${v.edited_at ? ", " + v.edited_at.slice(0, 10) : ""}: ${v.enabled === false ? "off" : "on"}`
          + (Object.keys(v.parameters || {}).length ? "; " + Object.entries(v.parameters).map(([k, x]) => `${k} ${value(x)}`).join(", ") : "") }))));
    } catch (e) { /* the history is optional */ }
  }

  function editForm(r) {
    const enabled = h("input", { type: "checkbox", id: "rl-on", checked: r.enabled !== false });
    const inputs = Object.entries(r.parameters || {}).map(([k, v]) => {
      const kind = typeof v === "number" ? "number" : typeof v === "boolean" ? "checkbox" : "text";
      const input = h("input", { type: kind, name: k, step: kind === "number" ? "any" : undefined, value: kind === "checkbox" ? undefined : value(v), checked: kind === "checkbox" ? v : undefined });
      return { k, v, input, field: kind === "checkbox" ? h("label", { class: "rl-check" }, input, k.replace(/_/g, " ")) : h("label", {}, k.replace(/_/g, " "), input) };
    });
    const note = h("textarea", { rows: 2, maxlength: 500, placeholder: "Why this changes (kept with the version)" });
    const said = h("p", { role: "status", class: "muted" });
    const save = h("button", { type: "button", class: "btn small primary", text: "Save as a new version", onclick: async () => {
      const changes = {};
      if (enabled.checked !== (r.enabled !== false)) changes.enabled = enabled.checked;
      const params = {};
      for (const { k, v, input } of inputs) {
        const now = typeof v === "number" ? Number(input.value) : typeof v === "boolean" ? input.checked : Array.isArray(v) ? input.value.split(",").map(x => x.trim()).filter(Boolean) : input.value;
        if (typeof v === "number" && !Number.isFinite(now)) { said.textContent = `${k} needs a number.`; return; }
        if (JSON.stringify(now) !== JSON.stringify(v)) params[k] = now;
      }
      if (Object.keys(params).length) changes.parameters = params;
      if (!Object.keys(changes).length) { said.textContent = "Nothing changed."; return; }
      if (!note.value.trim()) { said.textContent = "Say why the rule changes."; note.focus(); return; }
      save.disabled = true; said.textContent = "Saving…";
      try {
        await U().api("/api/rules/edit", { method: "POST", body: { set: local.set === "k8s" ? "k8s" : "", id: r.id, changes, note: note.value.trim(), version: r.version || 1 } });
        U().toast("Saved as a new version");
        await render();
      } catch (e) { said.textContent = e.message; save.disabled = false; }
    } });
    return h("div", { class: "rl-form" }, h("b", { text: "Change this rule" }),
      h("label", { class: "rl-check" }, enabled, "On"), inputs.map(i => i.field), h("label", {}, "Why", note), h("div", {}, save), said);
  }

  window.CostLensRules = { render };
})();
