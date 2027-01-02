/* Business groups, called virtual tags in the code: group cost by rules, see what they match, save. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  let meta = null, draft = null;
  const page = () => document.getElementById("virtualPage");
  const named = key => key.charAt(0).toUpperCase() + key.slice(1).replace(/_/g, " ");
  const blankRule = () => ({ value: "", when: [{ field: "service", op: "is", values: [] }] });
  const button = (text, run, cls, label) => el("button", { class: cls || "btn-ghost", type: "button", text, onclick: run, ...(label ? { "aria-label": label } : {}) });

  function fields() {
    const tags = Object.keys((U().state.dims && U().state.dims.tags) || {});
    const cloud = window.CostLensCloud ? window.CostLensCloud.name() : "AWS";
    return Object.entries(meta.fields).concat(tags.map(t => ["tag:" + t, `${cloud} tag: ` + t.replace(/^user[:_]/, "")]));
  }
  // Values seen in the bill, offered while typing.
  function known(field) {
    const d = U().state.dims || {};
    const list = field.startsWith("tag:") ? (d.tags || {})[field.slice(4)] : (d[field] || []).map(x => x.value);
    return (list || []).slice(0, 200);
  }
  function pick(label, value, options, change) {
    const s = el("select", { "aria-label": label, onchange: e => change(e.target.value) }, options.map(([v, t]) => el("option", { value: v, text: t })));
    if (!options.some(([v]) => v === value)) s.appendChild(el("option", { value, text: value }));
    s.value = value;
    return s;
  }

  function conditionRow(rule, c, i, r) {
    const list = "vt" + r + "_" + i;
    const row = el("div", { class: "vt-when" }, el("span", { class: "vt-word", text: i ? "and" : "when" }),
      pick(`Rule ${r + 1} field`, c.field, fields(), v => { c.field = v; drawEditor(); }),
      pick(`Rule ${r + 1} comparison`, c.op, Object.entries(meta.operators), v => { c.op = v; drawEditor(); }));
    if (c.op !== "empty") {
      row.append(el("input", { type: "text", list, value: c.values.join(", "), placeholder: "value, or several with commas", "aria-label": `Rule ${r + 1} values`,
        oninput: e => { c.values = e.target.value.split(",").map(x => x.trim()).filter(Boolean); stale(); } }),
        el("datalist", { id: list }, known(c.field).map(v => el("option", { value: v }))));
    }
    if (rule.when.length > 1) row.append(button("×", () => { rule.when.splice(i, 1); drawEditor(); }, "btn-ghost", `Remove condition ${i + 1} of rule ${r + 1}`));
    return row;
  }
  function ruleCard(rule, r) {
    const move = (d, text) => button(text, () => { const [x] = draft.rules.splice(r, 1); draft.rules.splice(r + d, 0, x); drawEditor(); }, "btn-ghost", `Move rule ${r + 1} ${d < 0 ? "up" : "down"}`);
    return el("div", { class: "vt-rule" },
      el("div", { class: "vt-then" }, el("strong", { text: r + 1 + "." }), el("label", {}, "Put in ", el("input", { type: "text", value: rule.value, maxlength: "128", placeholder: "for example Payments", "aria-label": `Rule ${r + 1} group`, oninput: e => { rule.value = e.target.value; stale(); } })),
        el("span", { class: "vt-tools" }, r ? move(-1, "↑") : null, r < draft.rules.length - 1 ? move(1, "↓") : null,
          draft.rules.length > 1 ? button("Remove", () => { draft.rules.splice(r, 1); drawEditor(); }, "btn-ghost", `Remove rule ${r + 1}`) : null)),
      rule.when.map((c, i) => conditionRow(rule, c, i, r)),
      rule.when.length < 5 ? button("+ And", () => { rule.when.push({ field: "region", op: "is", values: [] }); drawEditor(); }, "kc-edit", `Add a condition to rule ${r + 1}`) : null);
  }
  const definition = () => ({ default: draft.default, rules: draft.rules });
  function stale() { const p = document.getElementById("vtPreview"); if (p && p.childNodes.length) p.classList.add("old"); }

  async function preview() {
    const box = document.getElementById("vtPreview");
    box.classList.remove("old");
    box.replaceChildren(el("p", { class: "thinking", text: "Checking the last 30 days of your bill…" }));
    let r;
    try { r = await U().api("/api/virtual-tags/preview", { method: "POST", body: { definition: definition() } }); }
    catch (e) { box.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    const share = x => x.share === null ? "—" : x.share + "%";
    const row = (n, name, x, note) => el("tr", {}, el("td", { text: n }), el("td", {}, name, note ? el("div", { class: "muted", text: note }) : null), el("td", { class: "num", text: x.display }), el("td", { class: "num", text: share(x) }));
    box.replaceChildren(el("h3", { text: "What these rules match, last 30 days" }),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" }, el("thead", {}, el("tr", {}, ["Rule", "Goes to", "Cost", "Share"].map((t, i) => el("th", { class: i > 1 ? "num" : "", text: t })))),
        el("tbody", {}, r.rules.map((x, i) => row(String(i + 1), x.value, x, x.earlier ? `${x.earlier} more matches, but an earlier rule took it` : x.display === "$0.00" ? "Nothing matches this rule yet" : "")), row("", r.default, r.rest, "Everything no rule matches")),
        el("tfoot", {}, el("tr", {}, el("td", { text: "" }), el("td", { text: "Total" }), el("td", { class: "num", text: r.total }), el("td", { class: "num", text: "" }))))),
      el("p", { class: r.adds_up ? "vt-ok" : "notice error", text: r.adds_up ? "✓ Everything adds up to the total cost before credits." : "This does not add up to the total. Do not use these rules yet." }));
  }
  async function save() {
    try {
      const s = await U().api("/api/virtual-tags", { method: "POST", body: { name: draft.name, definition: definition(), replace: draft.existing } });
      U().toast(s.version > 1 ? "Saved. Past costs use the new rules right away." : "Saved. You can now split and filter cost by it.");
      await U().loadDims();
      draft = null;
      render();
    } catch (e) { U().toast(e.message); }
  }

  function drawEditor() {
    const box = document.getElementById("vtEditor");
    const shown = document.getElementById("vtPreview");
    const result = shown || el("div", { id: "vtPreview", "aria-live": "polite" });
    box.replaceChildren(el("section", { class: "card vt-editor" },
      el("div", { class: "vt-name" }, el("label", {}, "Name ", el("input", { type: "text", value: draft.name, maxlength: "40", placeholder: "for example Team", "aria-label": "Business group name", ...(draft.existing ? { disabled: true } : {}), oninput: e => { draft.name = e.target.value; } })),
        el("label", {}, "Everything else is ", el("input", { type: "text", value: draft.default, maxlength: "128", "aria-label": "Name for everything else", oninput: e => { draft.default = e.target.value; stale(); } }))),
      el("p", { class: "muted", text: "The first rule that matches wins." }),
      draft.rules.map(ruleCard),
      el("div", { class: "vt-buttons" }, button("+ Add rule", () => { draft.rules.push(blankRule()); drawEditor(); }), button("Preview", preview, "btn"), button("Save", save, "btn primary"), button("Cancel", () => { draft = null; render(); }))), result);
    stale();
  }
  function edit(tag) {
    draft = tag ? { name: named(tag.key), existing: true, default: tag.default, rules: JSON.parse(JSON.stringify(tag.rules)) } : { name: "", existing: false, default: "Unallocated", rules: [blankRule()] };
    const old = document.getElementById("vtPreview");
    if (old) old.remove();
    drawEditor();
    document.getElementById("vtEditor").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function tagCard(t) {
    const name = named(t.key);
    return el("article", { class: "card saved-card", "data-tag": t.key },
      el("div", { class: "saved-main" }, el("h3", { text: name }), el("p", { class: "muted", text: `${t.rules.length} rule${t.rules.length === 1 ? "" : "s"}, changed ${U().fmtDate(t.updated_at.slice(0, 10))}` }),
        el("div", { class: "filters-row" }, t.values.slice(0, 8).map(v => el("span", { class: "chip", text: v })), t.values.length > 8 ? el("span", { class: "chip", text: `${t.values.length - 8} more` }) : null)),
      el("div", { class: "card-actions" }, button("Show cost", () => window.CostLens.ask(`Cost by ${t.key.replace(/_/g, " ")} this month`)),
        meta.can_edit ? button("Edit", () => edit(t), "btn-ghost", `Edit ${name}`) : null,
        meta.can_edit ? button("Remove", async () => { try { await U().api("/api/virtual-tags/" + t.key, { method: "DELETE", body: {} }); U().toast("Removed"); await U().loadDims(); render(); } catch (e) { U().toast(e.message); } }, "btn-ghost", `Remove ${name}`) : null));
  }
  // Groups the AI proposes from the names, tags and accounts on the bill. A person keeps, renames or drops each one; what is
  // kept is saved as an ordinary business group, with rules that can be opened and changed like any other.
  let offer = null;
  const clue = c => c.field === "resource" && c.op === "is" ? `${c.values.length} resource${c.values.length === 1 ? "" : "s"} by ID`
    : (c.field === "resource" ? "name has " : c.field === "account" ? "account " : c.field === "resource_group" ? "resource group " : c.field.slice(4).replace(/^(user|aws)[:_]/, "").replace(/_/g, " ") + " tag is ") + c.values.join(", ");
  const kept = () => offer.groups.filter(g => g.keep);
  const offered = () => ({ default: offer.default, rules: kept().flatMap(g => g.rules.map(r => ({ value: g.name.trim() || g.first, when: r.when }))) });
  const take = found => ({ title: found.title, default: found.default, by: found.by, total: found.total, covered: found.covered, all: false, touched: false, check: "",
    groups: found.groups.map(g => ({ ...g, first: g.name, keep: true })) });
  async function suggest() {
    const box = document.getElementById("vtSuggest");
    box.replaceChildren(el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading the names, tags and accounts on your bill…"));
    let found;
    try { found = await U().api("/api/virtual-tags/suggest", { method: "POST", body: {} }); }
    catch (e) { box.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (!found.groups) { box.replaceChildren(el("div", { class: "notice neutral", text: found.clarification })); return; }
    offer = take(found);
    drawOffer();
    box.scrollIntoView({ behavior: "smooth", block: "start" });
    check();
  }
  // What may belong together, from how resources are attached in AWS, what was created together, and tags. A row is a candidate:
  // one part, or several parts whose names start with the same word (one application is often several stacks), which can be split.
  const row = (g, p) => ({ name: g.name, first: g.name, keep: true, display: g.display, share: g.share, parts: p || g.parts, rules: (p || g.parts).flatMap(x => x.rules) });
  async function together() {
    const box = document.getElementById("vtSuggest");
    const azure = window.CostLensCloud && window.CostLensCloud.name() === "Azure";
    box.replaceChildren(el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), azure ? "Reading the resource groups on your bill…" : "Reading how your resources are attached in AWS, and what was created together…"));
    let found;
    try { found = await U().api("/api/virtual-tags/together", { method: "POST", body: {} }); }
    catch (e) { box.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (found.by === "groups") { offer = { ...take(found), kind: "groups" }; drawOffer(); box.scrollIntoView({ behavior: "smooth", block: "start" }); return; } // Azure: one per resource group
    if (!found.groups) { box.replaceChildren(el("div", { class: "notice neutral", text: found.clarification }), (found.unknown || []).length ? el("p", { class: "muted", text: found.unknown.join(" ") }) : null); return; }
    offer = { kind: "links", title: found.title, default: found.default, total: found.total, covered: found.covered, alone: found.alone, unknown: found.unknown, looked: found.looked, all: false, touched: false, check: "", groups: found.groups.map(g => row(g)) };
    drawOffer();
    box.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  const SURE = { "very likely": "AWS and the audit trail agree", likely: "attached in AWS, or deployed together", possibly: "only a shared name or being created together" };
  function proof(g) {
    const one = g.parts.length === 1 ? g.parts[0] : null;
    if (one) return [el("div", { class: "vs-sure" }, el("span", { class: "chip sure-" + one.sure.replace(" ", "-"), text: one.sure }), el("small", { text: `${SURE[one.sure] || ""}. ${one.count} resource${one.count === 1 ? "" : "s"}.` })),
      el("ul", { class: "vs-proof" }, one.evidence.slice(0, 5).map(e => el("li", { text: e }))),
      one.examples.length ? el("small", { class: "muted", text: "For example: " + one.examples.slice(0, 3).map(x => `${x.name} ${x.display}`).join(", ") }) : null];
    return [el("small", { text: `${g.parts.length} parts whose names start with the same word. Keep them as one application, or split them.` }),
      el("ul", { class: "vs-proof" }, g.parts.slice(0, 6).map(p => el("li", { text: `${p.name}: ${p.display}, ${p.sure} (${p.count} resource${p.count === 1 ? "" : "s"})` })), g.parts.length > 6 ? el("li", { text: `and ${g.parts.length - 6} more` }) : null),
      button("Split into parts", () => { const at = offer.groups.indexOf(g); offer.groups.splice(at, 1, ...g.parts.map(p => row(p, [p]))); offer.touched = true; drawOffer(); }, "kc-edit")];
  }

  // The draft is on screen at once. The AI model then checks it (drop, merge, rename); its answer replaces the draft only while
  // the person has not started changing it.
  async function check() {
    const mine = offer;
    mine.check = "running"; renote();
    let found = null;
    try { found = await U().api("/api/virtual-tags/suggest", { method: "POST", body: { refine: true } }); } catch (e) { found = null; }
    if (offer !== mine) return;
    if (!found || !found.groups) { mine.check = "failed"; return renote(); }
    if (mine.touched) { mine.check = "kept"; return renote(); }
    const c = found.changed || {}, said = [c.dropped && c.dropped.length ? `dropped ${c.dropped.join(", ")}` : "", c.merged && c.merged.length ? `merged ${c.merged.join(", ")}` : "", c.renamed && c.renamed.length ? `renamed ${c.renamed.join(", ")}` : ""].filter(Boolean);
    offer = { ...take(found), all: mine.all, check: "done", said: said.length ? "Checked by the AI model: " + said.join("; ") + "." : "Checked by the AI model: no change needed." };
    drawOffer();
  }
  // The exact cost of the groups that are still ticked: an unticked group's cost can move to a later one.
  async function recount() {
    if (!kept().length) { offer.covered = { display: "$0.00", share: "0.0" }; offer.groups.forEach(g => { g.display = null; }); return drawOffer(); }
    try {
      const r = await U().api("/api/virtual-tags/preview", { method: "POST", body: { definition: offered() } });
      const by = Object.fromEntries(r.values.map(v => [v.value.toLowerCase(), v]));
      offer.groups.forEach(g => { const v = g.keep && by[(g.name.trim() || g.first).toLowerCase()]; g.display = v ? v.display : null; g.share = v ? v.share : null; });
      offer.covered = r.covered;
    } catch (e) { U().toast(e.message); }
    drawOffer();
  }
  async function keepOffer() {
    try {
      await U().api("/api/virtual-tags", { method: "POST", body: { name: offer.title, definition: offered(), replace: false } });
      U().toast(`${offer.title}: saved. You can now split and filter cost by it.`);
      await U().loadDims();
      offer = null;
      render();
    } catch (e) { U().toast(e.message); }
  }
  // What the AI check is doing. Drawn on its own, so a finished check does not take the cursor out of a name being typed.
  function note() {
    if (offer.kind === "links") return el("p", { class: "muted vs-note", text: `Candidates, not conclusions: you decide. Looked at ${offer.looked.resources} resources on the bill, ${offer.looked.links} links in AWS, ${offer.looked.stacks} stacks and ${offer.looked.sessions} times things were created together.`
      + (offer.alone.count ? ` ${offer.alone.display} in ${offer.alone.count} resource${offer.alone.count === 1 ? "" : "s"} is linked to nothing.` : "") });
    return offer.check === "running" ? el("p", { class: "muted vs-note thinking", role: "status" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "The AI model is checking these groups. You can already work with them.")
        : offer.check === "done" ? el("p", { class: "muted vs-note", role: "status", text: offer.said })
        : offer.check === "kept" ? el("p", { class: "muted vs-note", role: "status", text: "The AI check finished, but you had already changed the groups, so yours were kept." })
        : offer.check === "failed" ? el("p", { class: "muted vs-note", role: "status" }, "The AI check did not finish. These groups come from tags and names alone. ", button("Check again", check, "kc-edit")) : null;
  }
  function renote() { const at = document.getElementById("vsNote"); if (at) at.replaceChildren(...[note()].filter(Boolean)); }
  function drawOffer() {
    const box = document.getElementById("vtSuggest"), n = kept().length;
    const fill = el("i"); fill.style.width = Math.max(parseFloat(offer.covered.share) || 0, 0.6) + "%";
    const row = g => el("li", { class: "vs-row" + (g.keep ? "" : " off"), "data-suggested": g.first },
      el("input", { type: "checkbox", ...(g.keep ? { checked: true } : {}), "aria-label": `Keep ${g.name || g.first}`, onchange: e => { g.keep = e.target.checked; offer.touched = true; recount(); } }),
      el("div", { class: "vs-what" }, el("input", { type: "text", value: g.name, maxlength: "60", "aria-label": `Name of the group ${g.first}`, oninput: e => { g.name = e.target.value; offer.touched = true; } }),
        offer.kind === "links" ? proof(g) : [g.why ? el("small", { text: g.why }) : null,
          el("div", { class: "filters-row" }, g.rules.map(r => el("span", { class: "chip", text: clue(r.when[0]) })))]),
      el("b", { class: "num", text: g.display || "—" }), el("span", { class: "num muted", text: g.display && g.share !== null ? g.share + "%" : "" }));
    const shown = offer.all ? offer.groups : offer.groups.slice(0, 5);
    box.replaceChildren(el("section", { class: "card vs" },
      el("div", { class: "vt-owned" }, el("strong", { text: (offer.covered.share === null ? "0" : offer.covered.share.replace(/\.0$/, "")) + "%" }),
        el("span", { text: `of the last 30 days fits ${n} ${offer.kind === "links" ? "candidate " : ""}group${n === 1 ? "" : "s"}: ${offer.covered.display} of ${offer.total}` }), el("span", { class: "vt-bar", "aria-hidden": "true" }, fill)),
      el("div", { id: "vsNote" }, note()),
      el("ul", { class: "vs-list" }, shown.map(row)),
      offer.groups.length > 5 && !offer.all ? button(`Show all ${offer.groups.length}`, () => { offer.all = true; drawOffer(); }, "kc-edit") : null,
      el("div", { class: "vs-save" }, el("label", {}, "Save as ", el("input", { type: "text", value: offer.title, maxlength: "40", "aria-label": "Name for these groups", oninput: e => { offer.title = e.target.value; offer.touched = true; } })),
        el("button", { class: "btn primary", type: "button", text: "Create business group", ...(n ? {} : { disabled: true }), onclick: keepOffer }),
        button("Not now", () => { offer = null; box.replaceChildren(); }),
        offer.kind === "groups" ? U().how("Where these groups come from", "Azure keeps every resource in exactly one resource group, and a resource group usually holds one application or one environment. So each resource group with cost in the last 30 days is offered as a group.",
          "The cost of each group is counted on the bill. Rename, untick or merge them before you save. Saving makes an ordinary business group with one rule per resource group, so new resources in those groups join it by themselves.")
        : offer.kind === "links" ? U().how("Where these candidates come from", "CostLens read, without changing anything: how resources are attached in AWS now (a disk to its server, a network card to what uses it, everything in one CloudFormation stack), what the audit trail says was created by the same person or role within an hour, and the tags on the bill.",
          "Very likely: the links in AWS and the audit trail agree. Likely: attached in AWS, or deployed together by CloudFormation. Possibly: the only evidence is a shared name, or being created together by hand.",
          "The cost of each group is counted on the bill. Saving makes an ordinary business group: a stack tag where there is one, and a list of resource IDs for the rest. New resources join a group only through its stack tag, so run this again after big changes.",
          (offer.unknown || []).length ? "Could not be read: " + offer.unknown.join(" ") : null)
        : U().how ? U().how("Where these groups come from", `CostLens added up the last 30 days of cost by the words in resource names, by tag values and by account. Application and Name tags, and the word that leads resource names, make the first groups. The AI model then checks them: it can drop a group that is not an application, merge two spellings of one, and give a better name. The cost of each group is counted on the bill, not by the AI. Untick or rename any group; after saving you can open the rules and change them.`) : null)));
  }

  async function render() {
    page().replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "Who is spending what?" }),
      el("p", { class: "muted", text: `Sort your bill into teams, products or anything else. Nothing changes in ${window.CostLensCloud ? window.CostLensCloud.name() : "AWS"}.` })), el("p", { class: "thinking", text: "Loading…" }));
    try { meta = await U().api("/api/virtual-tags"); }
    catch (e) { page().lastChild.replaceWith(el("div", { class: "notice error", text: e.message })); return; }
    page().lastChild.remove();
    const owned = el("section", { class: "vt-owned", hidden: true });
    page().append(owned, meta.can_edit ? el("div", { class: "vs-start" }, button("Find what belongs together", together, "btn primary"), button("Suggest groups from tags and names", suggest, "btn"), button("New business group", () => edit(null), "btn")) : el("p", { class: "muted", text: "Your role can use business groups but not change them." }),
      el("div", { id: "vtSuggest", "aria-live": "polite" }), el("div", { id: "vtEditor" }),
      ...(meta.tags.length ? meta.tags.map(tagCard) : [empty()]));
    owner(owned);
  }
  // How much of this month already has an owner. The page is complete without it.
  async function owner(box) {
    let k;
    try { k = (await U().api("/api/kpis")).kpis.find(x => x.id === "tagged"); } catch (e) { return; }
    if (!k || !k.display) return;
    const fill = el("i"); fill.style.width = Math.max(parseFloat(k.display) || 0, 0.6) + "%";
    box.replaceChildren(el("strong", { text: k.display }), el("span", { text: "of this month's cost has an owner" }), el("span", { class: "vt-bar", "aria-hidden": "true" }, fill));
    box.hidden = false;
  }
  // A first look: mixed charges on the left, the same charges sorted into groups on the right.
  function empty() {
    const mixed = [1, 3, 2, 5, 2, 1, 3, 5, 1, 2, 5, 3], cell = n => el("i", { class: "p" + n });
    const group = (name, n) => el("span", { class: "vt-sorted" }, mixed.filter(x => x === n).map(cell), el("b", { text: name }));
    return el("div", { class: "vt-empty" }, el("div", { class: "vt-picture", "aria-hidden": "true" }, el("span", { class: "vt-mixed" }, mixed.map(cell)), el("span", { class: "vt-groups" }, group("Payments", 1), group("Website", 2), group("Data", 3), group("Shared", 5))),
      el("div", {}, el("h3", { text: "No business groups yet." }), el("p", { class: "muted", text: "Start with one called Team: say which services or resources belong to whom. Every dashboard can then be split by team, past months too." })));
  }
  window.CostLensVirtual = { render };
})();
