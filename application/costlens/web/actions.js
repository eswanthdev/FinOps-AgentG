/* Actions: standing rules that clean up on a schedule. This release only watches: it shows what each rule would do. All text is set with textContent. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const usd = cents => window.CostCharts.money(cents);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;
  const SCHEDULES = [["daily", "Every day"], ["weekly", "Every week"], ["monthly", "Every month"]];
  const hour = n => `${String(n).padStart(2, "0")}:00`;
  // AWS commercial Regions, joined with every Region on the bill, so a rule can name a Region before it has cost.
  const REGIONS = ["us-east-1", "us-east-2", "us-west-1", "us-west-2", "ca-central-1", "ca-west-1", "mx-central-1", "sa-east-1", "eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1", "eu-central-2",
    "eu-north-1", "eu-south-1", "eu-south-2", "il-central-1", "me-south-1", "me-central-1", "af-south-1", "ap-south-1", "ap-south-2", "ap-east-1", "ap-east-2", "ap-southeast-1", "ap-southeast-2",
    "ap-southeast-3", "ap-southeast-4", "ap-southeast-5", "ap-southeast-7", "ap-northeast-1", "ap-northeast-2", "ap-northeast-3"];
  const dims = name => ((U().state.dims || {})[name] || []);
  // The Azure workspace has the same rules over Azure: subscriptions and locations in place of accounts and Regions.
  const azure = () => !!state && state.cloud === "azure";
  const gcp = () => !!state && state.cloud === "gcp";  // Google Cloud: projects and locations, labels in place of tags
  const W = () => gcp() ? { cloud: "Google Cloud", account: "project", Accounts: "Projects", everyAccount: "Every project", Regions: "Locations", everyRegion: "Every location",
                            everywhere: "Every project and location" }
    : azure() ? { cloud: "Azure", account: "subscription", Accounts: "Subscriptions", everyAccount: "Every subscription", Regions: "Locations", everyRegion: "Every location",
                              everywhere: "Every subscription and location" }
    : { cloud: "AWS", account: "account", Accounts: "Accounts", everyAccount: "Every account", Regions: "Regions", everyRegion: "Every Region", everywhere: "Every account and Region" };
  const accountChoices = chosen => {
    const form = gcp() ? /^[a-z][a-z0-9-]{4,28}[a-z0-9]$/ : azure() ? /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/ : /^\d{12}$/;
    const known = dims("account").filter(a => form.test(a.value)).map(a => [a.value, a.label && a.label !== a.value ? `${a.label} (${a.value})` : a.value]);
    return known.concat(chosen.filter(v => !known.some(([k]) => k === v)).map(v => [v, v]));
  };
  const regionChoices = chosen => {
    if (gcp()) {  // Google writes a location as a region (asia-south1) or a zone (asia-south1-a), as on the bill
      const billed = dims("region").map(r => String(r.value)).filter(v => /^[a-z]+-[a-z]+\d{1,2}(-[a-z])?$/.test(v));
      return [...new Set(billed.concat(chosen))].sort().map(v => [v, billed.includes(v) ? `${v} · on the bill` : v]);
    }
    if (azure()) {  // Azure writes a location in its resource list like centralindia; the bill may say Central India
      const billed = [...new Set(dims("region").map(r => String(r.value).toLowerCase().replace(/[^a-z0-9]/g, "")).filter(v => /^[a-z0-9]{2,40}$/.test(v)))];
      return [...new Set(billed.concat(chosen))].sort().map(v => [v, billed.includes(v) ? `${v} · on the bill` : v]);
    }
    const billed = dims("region").map(r => r.value).filter(v => /^[a-z]{2}(-[a-z]+)+-\d$/.test(v));
    return [...new Set(billed.concat(REGIONS, chosen))].sort().map(v => [v, billed.includes(v) ? `${v} · on the bill` : v]);
  };
  // A list to choose from: nothing ticked means every one. Text is set with textContent only.
  function picker(label, everyText, unit, choices, chosen) {
    const picked = new Set(chosen), box = h("details", { class: "act-pick" }), summary = h("summary", { "aria-label": label });
    const short = new Map(choices.map(([value, text]) => [value, text.replace(/ \((\d{12}|[0-9a-f-]{36})\)$/, "").replace(/ · on the bill$/, "")]));
    const sayPicked = () => { summary.textContent = picked.size ? (picked.size <= 2 ? [...picked].map(v => short.get(v) || v).join(", ") : `${picked.size} ${unit}`) : everyText; };
    const list = h("div", { class: "act-pick-list", role: "group", "aria-label": label });
    const search = choices.length > 8 ? h("input", { type: "search", class: "act-pick-search", placeholder: "Search", "aria-label": "Search " + unit,
      oninput: () => { const q = search.value.toLowerCase(); list.querySelectorAll("label").forEach(l => { l.hidden = !l.textContent.toLowerCase().includes(q); }); } }) : null;
    choices.forEach(([value, text]) => {
      const tick = h("input", { type: "checkbox", value, onchange: e => { e.target.checked ? picked.add(value) : picked.delete(value); sayPicked(); } });
      tick.checked = picked.has(value);
      list.appendChild(h("label", {}, tick, text));
    });
    const clear = h("button", { type: "button", class: "btn small", text: everyText, onclick: () => { picked.clear(); list.querySelectorAll("input").forEach(i => { i.checked = false; }); sayPicked(); } });
    sayPicked();
    box.append(summary, h("div", { class: "act-pick-body" }, ...[search, choices.length ? list : h("p", { class: "muted", text: "None found on the bill yet." }), clear].filter(Boolean)));
    return { box, value: () => [...picked].sort() };
  }
  let state = null, view = { open: null, form: null, shown: {}, said: "" };

  const scopeText = r => {
    const parts = [];
    if (r.accounts.length) parts.push(plural(r.accounts.length, W().account));
    if (r.regions.length) parts.push(r.regions.join(", "));
    Object.entries(r.tags).forEach(([k, v]) => parts.push(`${k}: ${v.join(" or ")}`));
    return parts.length ? parts.join(" · ") : W().everywhere;
  };
  const entry = kind => state.catalog.find(c => c.kind === kind) || { title: kind, does: "", looks_for: "", undo: "", saving_note: "" };
  const limits = r => [r.wait_days != null ? `after ${plural(r.wait_days, "day")}` : null, `at most ${r.cap} a run`, r.snapshot_days != null ? `snapshot kept ${plural(r.snapshot_days, "day")}` : null,
    r.kind === "office_hours" ? `off ${hour(r.stop_hour)} to ${hour(r.start_hour)}${r.weekend_off ? " and weekends" : ""}` : null].filter(Boolean).join(" · ");

  function resources(title, items, key, waits, acting) {
    if (!items.length) return null;
    const shown = view.shown[key] || 5;
    return h("div", { class: "act-list" }, h("b", { text: title }),
      h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
        h("thead", {}, h("tr", {}, ["Resource", "Where", waits ? "Seen like this" : null, "Cost, last 30 days", acting ? "Saving a month" : null].filter(Boolean).map((t, i) => h("th", { class: i > 2 || (!waits && i > 1) ? "num" : "", text: t })))),
        h("tbody", {}, items.slice(0, shown).map(i => h("tr", {},
          h("td", {}, h("b", { text: i.name || i.id }), h("small", { text: [i.name && !azure() && !gcp() ? i.id : "", i.what].filter(Boolean).join(" · ") })),
          h("td", { text: gcp() ? `${i.account} · ${i.region}` : azure() ? [(/\/resourcegroups\/([^/]+)/i.exec(i.id) || [])[1], i.region].filter(Boolean).join(" · ") : `${i.account} · ${i.region}` }),
          waits ? h("td", { text: `${plural(i.days, "day")}, since ${U().fmtDate(i.since)}` }) : null,
          h("td", { class: "num", text: i.cost_cents != null ? usd(i.cost_cents) : "Not on the bill" }),
          acting ? h("td", { class: "num", text: i.saving_cents != null ? usd(i.saving_cents) : "–" }) : null))))),
      items.length > shown ? h("button", { type: "button", class: "btn small", text: `Show all ${items.length}`, onclick: () => { view.shown[key] = items.length; draw(); } }) : null);
  }

  function detail(r) {
    const f = r.latest, c = entry(r.kind);
    return h("tr", { class: "bg-detail" }, h("td", { colspan: 6 }, ...[
      h("p", {}, h("b", { text: "Looks for: " }), c.looks_for + "."), h("p", {}, h("b", { text: "Would do: " }), c.does + "."), h("p", {}, h("b", { text: "To undo: " }), c.undo + "."),
      h("p", {}, h("b", { text: "Limits: " }), limits(r) + `. A resource tagged ${state.keep_tag} is never touched.`),
      f ? resources(f.over_cap ? `Would act on these now (the first ${r.cap} in this run, the other ${f.over_cap} in later runs)` : "Would act on these now", f.would_act, r.id + "a", r.wait_days != null, true) : null,
      f && f.would_act.length && c.saving_note ? h("p", { class: "muted", text: c.saving_note }) : null,
      f ? resources("Waiting: not long enough yet", f.waiting, r.id + "w", true, false) : null,
      f && !f.would_act.length && !f.waiting.length ? h("p", { class: "gov-empty", text: f.complete ? `Nothing in the ${gcp() ? "projects" : azure() ? "subscriptions" : "account"} matches this rule right now.` : `Nothing matched in the part of the ${gcp() ? "projects" : azure() ? "subscriptions" : "account"} that could be read.` }) : null,
      f && f.kept ? h("p", { class: "muted", text: `${plural(f.kept, "resource")} left alone because of the ${state.keep_tag} tag.` }) : null,
      f && f.notes && f.notes.length ? h("p", { class: "notice", text: f.notes.join(" ") }) : null,
      r.runs.length > 1 ? h("p", { class: "muted", text: "Earlier runs: " + r.runs.slice(1, 6).map(x => `${x.period}: ${x.would_act} would be acted on`).join("; ") + "." }) : null,
      h("p", { class: "muted", text: `${f ? "Checked " + U().fmtTs(f.checked_at) + ". " : ""}Next run starts ${U().fmtDate(r.next_run)}. Last changed by ${r.updated_by}.` }),
      state.can_edit ? h("div", { class: "bg-acts" },
        h("button", { type: "button", class: "btn small", text: "Check now", onclick: e => act(e.target, () => U().api("/api/automations/check", { method: "POST", body: { id: r.id } }), "Checked.") }),
        h("button", { type: "button", class: "btn small", text: "Change", onclick: () => { view.form = { rule: r, kind: r.kind }; draw(); } }),
        h("button", { type: "button", class: "btn small", text: "Switch to acting", disabled: true, title: "Not in this release. Rules only watch for now." }),
        h("button", { type: "button", class: "btn small danger", text: "Remove", onclick: e => { if (window.confirm(`Remove the rule ${r.name}? Its record of runs goes with it.`)) act(e.target, () => U().api("/api/automations/delete", { method: "POST", body: { id: r.id } }), "Rule removed."); } })) : null].filter(Boolean)));
  }
  async function act(button, call, done) {
    button.disabled = true;
    try { await call(); await load(done); } catch (e) { view.said = e.message; button.disabled = false; draw(); }
  }

  function row(r) {
    const f = r.latest, acting = f ? Math.min(f.would_act_count, r.cap) : 0;
    const main = h("tr", { class: "bg-row" },
      h("td", {}, h("button", { type: "button", class: "bg-name", "aria-expanded": String(view.open === r.id), text: r.name, onclick: () => { view.open = view.open === r.id ? null : r.id; draw(); } }), h("small", { text: entry(r.kind).does })),
      h("td", { class: "act-where" }, scopeText(r), h("small", { text: limits(r) })),
      h("td", { class: "act-runs", text: (SCHEDULES.find(([k]) => k === r.schedule) || ["", r.schedule])[1] }),
      h("td", { class: "num" }, f ? String(acting) : "–", f && f.waiting_count ? h("small", { text: `${f.waiting_count} waiting` }) : null),
      h("td", { class: "num" }, f && f.saving_cents != null ? usd(f.saving_cents) : "–", f && f.unpriced ? h("small", { text: `${f.unpriced} not on the bill` }) : null),
      h("td", {}, h("span", { class: "bg-state none", text: "Watching" })));
    return view.open === r.id ? [main, detail(r)] : [main];
  }

  function form(kind, rule) {
    const c = entry(kind), input = (label, value, more) => h("input", Object.assign({ "aria-label": label, value: value == null ? "" : String(value) }, more || {}));
    const field = (label, control, note) => h("label", {}, label, control, note ? h("small", { text: note }) : null);
    const name = input("Rule name", rule ? rule.name : c.title, { required: true, maxlength: 100 });
    const schedule = h("select", { "aria-label": "How often the rule runs" }, SCHEDULES.map(([value, text]) => h("option", { value, text }))); schedule.value = rule ? rule.schedule : "daily";
    const accounts = picker(W().Accounts, W().everyAccount, W().Accounts.toLowerCase(), accountChoices(rule ? rule.accounts : []), rule ? rule.accounts : []);
    const regions = picker(W().Regions, W().everyRegion, W().Regions.toLowerCase(), regionChoices(rule ? rule.regions : []), rule ? rule.regions : []);
    const tags = h("textarea", { "aria-label": c.needs_tags ? "Tags, required, one per line, written key: value" : "Tags, one per line, written key: value", rows: 2,
      placeholder: c.needs_tags ? "nightly-shutdown: true" : "environment: dev", required: !!c.needs_tags, "aria-required": String(!!c.needs_tags) });
    tags.value = Object.entries(rule ? rule.tags : c.default_tags || {}).map(([k, v]) => `${k}: ${v.join(", ")}`).join("\n");
    const number = (label, value, min, max) => input(label, value, { type: "number", min, max, step: 1 });
    const wait = c.waits ? number("Days to wait", rule ? rule.wait_days : 7, 1, 365) : null, cap = number("Most resources in one run", rule ? rule.cap : 20, 1, 100);
    const snap = c.deletes ? number("Days the snapshot is kept", rule ? rule.snapshot_days : 30, 7, 3650) : null;
    const stop = kind === "office_hours" ? number("Hour to stop, 0 to 23", rule ? rule.stop_hour : 20, 0, 23) : null, start = kind === "office_hours" ? number("Hour to start, 0 to 23", rule ? rule.start_hour : 8, 0, 23) : null;
    const weekend = kind === "office_hours" ? h("input", { type: "checkbox", "aria-label": "Also off at weekends" }) : null; if (weekend) weekend.checked = rule ? rule.weekend_off : true;
    const said = h("p", { role: "status", class: "bg-said" }), out = h("div", { "aria-live": "polite" });
    const body = () => {
      const t = {}; tags.value.split("\n").map(l => l.trim()).filter(Boolean).forEach(l => { const at = l.indexOf(":"); if (at > 0) t[l.slice(0, at).trim()] = l.slice(at + 1).split(",").map(x => x.trim()).filter(Boolean); else t[l] = []; });
      return Object.assign({ kind, name: name.value, schedule: schedule.value, accounts: accounts.value(), regions: regions.value(), tags: t, cap: +cap.value },
        wait ? { wait_days: +wait.value } : {}, snap ? { snapshot_days: +snap.value } : {}, stop ? { stop_hour: +stop.value, start_hour: +start.value, weekend_off: weekend.checked } : {}, rule ? { id: rule.id } : {});
    };
    const save = h("button", { type: "submit", class: "btn primary", text: rule ? "Save rule" : "Add rule" });
    const tagProblem = () => {
      const lines = tags.value.split("\n").map(l => l.trim()).filter(Boolean);
      if (c.needs_tags && !lines.length) return "This rule needs at least one tag, such as nightly-shutdown: true. Only servers with that tag are stopped.";
      const bad = lines.find(l => l.indexOf(":") < 1 || !l.slice(l.indexOf(":") + 1).trim());
      return bad ? `Write each tag as key: value. "${bad.slice(0, 40)}" has no value.` : "";
    };
    const checkTags = () => { const p = tagProblem(); tags.setCustomValidity(p); tags.setAttribute("aria-invalid", String(!!p)); save.disabled = !!p; return p; };
    tags.addEventListener("input", () => { checkTags(); said.textContent = ""; });
    const preview = h("button", { type: "button", class: "btn", text: "See what it would do", onclick: async () => {
      const problem = checkTags(); if (problem) { said.textContent = problem; return; }
      preview.disabled = true; said.textContent = "Reading the account…"; out.replaceChildren();
      try {
        const b = body(); delete b.id;
        const f = await U().api("/api/automations/preview", { method: "POST", body: b });
        said.textContent = `Would act on ${Math.min(f.would_act_count, b.cap)} now${f.waiting_count ? `, ${f.waiting_count} waiting` : ""}${f.saving_cents != null ? `, worth ${usd(f.saving_cents)} a month` : ""}.`;
        out.replaceChildren(...[resources("Would act on these now", f.would_act, "pa", !!wait, true), resources("Waiting: not long enough yet", f.waiting, "pw", true, false),
          f.notes && f.notes.length ? h("p", { class: "notice", text: f.notes.join(" ") }) : null].filter(Boolean));
      } catch (e) { said.textContent = e.message; }
      preview.disabled = false;
    } });
    queueMicrotask(checkTags);
    return h("form", { class: "card bg-form", onsubmit: async e => {
      e.preventDefault(); const problem = checkTags(); if (problem) { said.textContent = problem; tags.focus(); return; }
      save.disabled = true; said.textContent = "Saving and reading the account…";
      try { const r = await U().api("/api/automations", { method: "POST", body: body() }); await load(r.note || (rule ? "Rule saved." : "Rule added. It is watching.")); }
      catch (error) { said.textContent = error.message; save.disabled = false; }
    } },
      h("h3", { text: rule ? "Change rule" : c.title }),
      h("p", { class: "muted", text: `${c.looks_for}. ${c.does}.` }),
      h("div", { class: "aws-form-grid" }, field("Name", name), field("Runs", schedule), wait ? field("Wait", wait, "Days a resource must stay like this first") : null,
        field("Most in one run", cap, "The rest wait for the next run"), snap ? field("Keep the snapshot", snap, "Days, before it is removed") : null,
        stop ? field("Stop at", stop, "Hour of the day, UTC") : null, start ? field("Start at", start, "Hour of the day, UTC") : null),
      weekend ? h("label", { class: "act-check" }, weekend, "Also off at weekends") : null,
      h("div", { class: "bg-block" }, h("b", { text: "Where it applies" }), h("div", { class: "aws-form-grid" }, h("div", { class: "act-field" }, h("span", { text: W().Accounts }), accounts.box),
        h("div", { class: "act-field" }, h("span", { text: W().Regions }), regions.box)),
        field(c.needs_tags ? "Tags (required)" : "Tags (optional)", tags, c.needs_tags
          ? `Only resources with every tag here are part of this rule. One per line, written key: value. A resource tagged ${state.keep_tag} is always left alone.`
          : `Leave empty for every resource in the ${W().Accounts.toLowerCase()} and ${W().Regions.toLowerCase()} above. One per line, written key: value; several values with commas. A resource tagged ${state.keep_tag} is always left alone.`)),
      said, out, h("div", { class: "bg-acts" }, save, preview, h("button", { type: "button", class: "btn", text: "Cancel", onclick: () => { view.form = null; draw(); } })));
  }

  function pick() {
    return h("div", { class: "card bg-form" }, h("h3", { text: "Add a rule" }),
      h("div", { class: "act-cards" }, state.catalog.map(c => h("button", { type: "button", class: "act-card", onclick: () => { view.form = { kind: c.kind }; draw(); } },
        h("b", { text: c.title }), h("span", { text: c.looks_for + "." }), h("span", { class: "muted", text: c.does + "." }), c.needs_tags ? h("span", { class: "muted", text: "Needs a tag on each server." }) : null))),
      h("div", { class: "bg-acts" }, h("button", { type: "button", class: "btn", text: "Cancel", onclick: () => { view.form = null; draw(); } })));
  }

  function draw() {
    const page = document.getElementById("actionsPage"), rules = state.rules;
    const acting = rules.reduce((a, r) => a + (r.latest ? Math.min(r.latest.would_act_count, r.cap) : 0), 0), priced = rules.filter(r => r.latest && r.latest.saving_cents != null);
    page.replaceChildren(...[
      h("div", { class: "page-head" }, h("h2", { text: "Actions" }), h("p", { class: "muted", text: "Rules that clean up on a schedule." })),
      h("p", { class: "notice neutral", text: `Rules only watch for now. They read the ${gcp() ? "Google Cloud resources" : azure() ? "Azure resources" : "account"}, show what they would do and what it is worth, and change nothing in ${W().cloud}.` }),
      h("div", { class: "bg-head" }, h("div", { class: "kpis" }, U().kpi("Rules", String(rules.length), "All watching"),
        U().kpi("Would act on now", String(acting), acting ? "Resources, across all rules" : "Nothing matches yet"),
        U().kpi("Worth a month", priced.length ? usd(priced.reduce((a, r) => a + r.latest.saving_cents, 0)) : "–", priced.length ? "From what these resources cost on the bill" : "")),
        state.can_edit && !view.form ? h("button", { type: "button", class: "btn primary", text: "Add a rule", onclick: () => { view.form = {}; draw(); } }) : null),
      view.said ? h("p", { class: "notice neutral", role: "status", text: view.said }) : null,
      view.form ? (view.form.kind ? form(view.form.kind, view.form.rule) : pick()) : null,
      rules.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl bg-table" },
        h("thead", {}, h("tr", {}, ["Rule", "Where and limits", "Runs", "Would act on", "Worth a month", "State"].map((t, i) => h("th", { class: [i === 3 || i === 4 ? "num" : "", i === 1 ? "act-where" : i === 2 ? "act-runs" : ""].join(" ").trim(), text: t })))),
        h("tbody", {}, rules.flatMap(row)))) : h("p", { class: "gov-empty", text: state.can_edit ? "No rules yet. Add one to see what it would clean up in your account." : "No rules yet." }),
      U().how("How Actions work", "A rule looks for one kind of waste on a schedule, such as a disk attached to nothing. In this release every rule only watches: it lists what it would do and what those resources cost on the bill.",
        gcp() ? "Google says when a disk was last detached, a VM stopped and a snapshot was taken, so those waits count from then. Addresses count from the first time CostLens saw them unused."
          : azure() ? "Azure says when a disk was last detached, so a disk's wait counts from then. Addresses and plans count from the first time CostLens saw them like this, so a new rule may list them as waiting for a few days."
          : "Waiting is counted from the first time CostLens saw the resource like this, because AWS does not say when a disk was detached. So a new rule may list resources as waiting for a few days.",
        gcp() ? "Rules read Google's resource list every hour and what each resource cost on the Cloud Billing export, in the bill's currency. A label costlens-keep keeps a resource from every rule, because Google labels cannot hold a colon."
          : azure() ? "Rules read Azure's resource list every hour and what each resource cost on the Azure cost export, in the bill's currency." : null,
        `A rule is limited to the ${W().Accounts.toLowerCase()}, ${W().Regions.toLowerCase()} and tags you give it, and to a number of resources in one run. A resource tagged ${state.keep_tag} is never touched by any rule.`,
        "Before a rule may act, an administrator will have to switch it on with a typed confirmation. A rule that deletes takes a snapshot first and keeps it for the days you set. Every run is recorded.",
        "One-off changes, such as resizing one server, are in Optimize under Work queue.")].filter(Boolean));
  }

  async function load(message) { state = await U().api("/api/automations"); view.form = null; view.said = message || ""; draw(); }
  async function render() {
    const page = document.getElementById("actionsPage");
    view = { open: null, form: null, shown: {}, said: "" };
    page.replaceChildren(h("p", { class: "muted", text: "Reading the rules…" }));
    try { await load(); } catch (e) { page.replaceChildren(h("p", { class: "notice error", role: "alert", text: e.message })); }
  }
  window.CostLensActions = { render };
})();
