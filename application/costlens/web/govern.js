/* CostLens: Govern page and its chat card. All data is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const local = { tab: "policies", readOnly: false };
  const STARTERS = ["Which spend has no owner?", "Draft a guardrail for GPUs in sandbox", "Show policy violations"];
  const AZURE_STARTERS = ["Which resources have no owner?", "Which resources break a policy?", "What do non-compliant resources cost?"];
  // The Azure workspace: written policies over Azure's own facts; no AWS violations, drafts or catalogue rules
  const azure = () => !!(window.CostLensCloud && ["azure", "gcp"].includes(window.CostLensCloud.get()));  // Azure and Google Cloud: written policies over their own facts
  const gcp = () => !!(window.CostLensCloud && window.CostLensCloud.get() === "gcp");
  const MOVE_TEXT = { in_review: "Send for review", approved: "Record approval", rejected: "Reject", draft: "Back to draft" };
  const RESULT_TEXT = { compliant: "Compliant", violations: "Violations", off: "Off" };

  function el(...a) { return U().h(...a); }
  function pill(cls, text) { return el("span", { class: "status-pill st-" + cls, text }); }
  function list(items) { return el("ul", {}, items.map(t => el("li", { text: t }))); }
  function section(title, ...kids) { return el("div", { class: "opt-section" }, el("h4", { text: title }), kids); }

  async function refreshCount() {
    try {
      const s = await U().api("/api/govern");
      local.readOnly = s.workflow_read_only === true;
      document.getElementById("governCount").textContent = s.totals.open_count ? String(s.totals.open_count) : "";
    } catch (e) { /* ignore */ }
  }

  function exceptionForm(v) {
    const owner = el("input", { type: "text", maxlength: "120", "aria-label": "Exception owner", placeholder: "Owner" });
    const reason = el("input", { type: "text", maxlength: "500", "aria-label": "Exception reason", placeholder: "Reason" });
    const expires = el("input", { type: "date", "aria-label": "Exception expiry" });
    const err = el("div", { class: "notice error", hidden: true });
    const save = el("button", { class: "btn", type: "button", text: "Add exception" });
    save.addEventListener("click", async () => {
      err.hidden = true;
      try {
        await U().api(`/api/govern/violations/${v.id}/exception`, { method: "POST", body: { owner: owner.value, reason: reason.value, expires_on: expires.value } });
        U().toast("Exception recorded");
        render(); refreshCount();
      } catch (e) { err.textContent = e.message; err.hidden = false; }
    });
    return el("details", { class: "gov-exception" }, el("summary", { text: "Add an exception" }),
      el("div", { class: "gov-form" }, owner, reason, expires, save), err);
  }

  function violationCard(v, opts) {
    const related = v.resources.flatMap(r => r.optimize.map(o => `${o.title}: ${o.monthly_savings_display} (${o.phase_label})`));
    return el("div", { class: "card", "data-violation": v.id },
      el("div", { class: "card-head" }, el("div", {},
        el("div", { class: "card-title", text: v.title }),
        el("div", { class: "card-range", text: `${U().fmtDate(v.time_range.start)} – ${U().fmtDate(v.time_range.end)} · ${v.resource_count} resource${v.resource_count === 1 ? "" : "s"}` }),
        el("div", { class: "pills" }, pill("gov_" + v.status, v.status)))),
      el("div", { class: "kpis" },
        U().kpi("Spend touched", v.spend_display, "last 30 days"),
        U().kpi("Owner", v.owner, v.owner_source),
        U().kpi("Account", v.account, v.account_id)),
      el("p", { class: "explain", text: v.detail }),
      opts.compact ? null : el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
        el("thead", {}, el("tr", {}, ["Resource", "First seen", "Spend"].map((t, i) => el("th", { class: i === 2 ? "num" : "", text: t })))),
        el("tbody", {}, v.resources.slice(0, 8).map(r => el("tr", {}, el("td", { text: r.resource_id }), el("td", { text: U().fmtDate(r.first_seen) }), el("td", { class: "num", text: r.spend_display })))))),
      !opts.compact && v.resources.length > 8 ? el("p", { class: "muted gov-pad", text: `Showing the top 8 of ${v.resources.length}.` }) : null,
      opts.compact ? null : el("div", { class: "gov-pad" },
        related.length ? section("Related Optimize findings", list(related.slice(0, 5))) : null,
        v.suggestion ? section("Next step", el("p", { text: v.suggestion })) : null,
        v.exception ? section(v.exception.active ? "Exception" : "Expired exception", el("p", { text: `${v.exception.owner}: ${v.exception.reason}. Expires ${U().fmtDate(v.exception.expires_on)}.` })) : null,
        section("Limitations", list(v.limitations)),
        v.status === "open" && !local.readOnly ? exceptionForm(v) : null),
      opts.compact ? null : el("div", { class: "card-foot" },
        el("button", { class: "btn", type: "button", text: "Open evidence in Visualize",
                       onclick: () => U().openQuery(v.evidence_query, `Evidence: ${v.title}`) }),
        related.length ? el("button", { class: "btn", type: "button", text: "Open Optimize", onclick: () => U().showView("optimize") }) : null));
  }

  function move(g, status) {
    return async () => {
      try {
        await U().api("/api/govern/guardrails/" + g.id, { method: "POST", body: { status } });
        U().toast(status === "approved" ? "Approval recorded. Nothing was applied in AWS." : "Status updated");
        render();
      } catch (e) { U().toast(e.message); }
    };
  }

  function guardrailCard(g, opts) {
    const copy = el("button", { class: "btn", type: "button", text: "Copy JSON", onclick: async () => {
      try { await navigator.clipboard.writeText(g.document_text); U().toast("Copied"); }
      catch (e) { U().toast("Could not copy. Select the text instead."); }
    } });
    return el("div", { class: "card", "data-guardrail": g.id },
      el("div", { class: "card-head" }, el("div", {},
        el("div", { class: "card-title", text: g.title }),
        el("div", { class: "card-range", text: g.targets.length ? "Target: " + g.targets.map(t => t.name).join(", ") : "No target" }),
        el("div", { class: "pills" }, pill("gr_" + g.status, g.status_label)))),
      el("p", { class: "explain", text: g.impact.summary }),
      g.blockers.length ? el("div", { class: "notice error" }, list(g.blockers)) : null,
      g.note ? el("div", { class: "notice neutral", text: g.note }) : null,
      el("div", { class: "notice neutral", text: g.execution }),
      opts.compact ? null : el("div", { class: "gov-pad" },
        g.document_text ? section("Draft document", el("pre", { text: g.document_text })) : null,
        section("Checks", el("dl", {}, g.checks.map(c => [el("dt", { text: c.check }), el("dd", {}, pill(c.state === "ok" ? "on_track" : c.state === "warn" ? "acknowledged" : "failed", c.state), " ", c.detail)]))),
        section("Risks", list(g.risks)),
        section("Rollout", list(g.rollout)),
        section("Rollback", list(g.rollback)),
        section("Limitations", list(g.limitations))),
      opts.compact ? null : el("div", { class: "card-foot" },
        g.document_text ? copy : null,
        local.readOnly ? null : g.next_statuses.map(s => el("button", { class: s === "in_review" || s === "approved" ? "btn primary" : "btn", type: "button", text: MOVE_TEXT[s], onclick: move(g, s) }))));
  }

  function policyRow(p) {
    const toggle = el("button", { class: "btn", type: "button", text: p.enabled ? "Turn off" : "Turn on", onclick: async () => {
      try { await U().api("/api/govern/policies/" + p.id, { method: "POST", body: { enabled: !p.enabled } }); render(); refreshCount(); }
      catch (e) { U().toast(e.message); }
    } });
    return el("div", { class: "card", "data-policy": p.id },
      el("div", { class: "card-head" }, el("div", {},
        el("div", { class: "card-title", text: p.name }),
        el("div", { class: "card-range", text: p.kind.replace(/_/g, " ") }),
        el("div", { class: "pills" }, pill(p.result === "violations" ? "gov_open" : p.result === "off" ? "gov_excepted" : "on_track", local.readOnly && p.result === "compliant" ? "No observed violations" : RESULT_TEXT[p.result])))),
      local.readOnly ? null : el("div", { class: "card-foot" }, toggle));
  }

  function chatBox() {
    const ta = el("textarea", { maxlength: "500", rows: "1", placeholder: azure() ? "Which resources have no owner?" : "Which spend has no owner?", "aria-label": "Ask about governance" });
    const out = el("div", { class: "opt-answer" });
    const btn = el("button", { class: "btn primary", type: "button", text: "Ask" });
    const go = async text => {
      const q = (text || ta.value).trim();
      if (!q) return;
      btn.disabled = true; out.textContent = "";
      out.appendChild(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Checking the policies…"));
      try {
        if (azure()) {  // answered from the Azure facts and the policy results
          const r = await U().api("/api/govern/ask", { method: "POST", body: { question: q } });
          out.textContent = "";
          out.append(el("p", { class: "msg-text", text: r.message }), r.items.length ? list(r.items) : "");
          if (r.state === "other") out.appendChild(el("button", { class: "btn", type: "button", text: "Ask in Visualize", onclick: () => U().ask(q) }));
          btn.disabled = false;
          return;
        }
        const r = await U().api("/api/ask", { method: "POST", body: { question: q } });
        out.textContent = "";
        if (r.kind === "govern") renderChat(out, r, { inPage: true });
        else out.append(el("p", { class: "msg-text", text: "That is not a governance question, so it belongs in Visualize." }),
          el("button", { class: "btn", type: "button", text: "Ask in Visualize", onclick: () => U().ask(q) }));
      } catch (e) { out.textContent = ""; out.appendChild(el("div", { class: "notice error", text: e.message })); }
      btn.disabled = false;
    };
    btn.addEventListener("click", () => go());
    ta.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); go(); } });
    return el("div", { class: "create-box opt-chat gov-chat" }, el("h3", { text: "Ask about policies and guardrails" }),
      el("div", { class: "muted", text: "Answers use the same evidence as the lists below. Nothing is applied." }),
      ta, el("div", { class: "create-row" }, btn, (azure() ? AZURE_STARTERS : STARTERS).map(s => el("button", { class: "followup", type: "button", text: s, onclick: () => go(s) }))), out);
  }

  function ruleEditor(rules, onSaved) {
    const input = el("textarea", { rows: 3, maxlength: 1200, required: true,
      "aria-label": "Guardrail in plain English", placeholder: gcp() ? "Mark VMs without an owner label as non-compliant" : azure() ? "Mark storage accounts without a lifecycle policy as non-compliant" : "Mark all gp2 volumes as non-compliant" });
    const submit = el("button", { class: "btn primary", type: "submit", text: "Save guardrail" });
    const feedback = el("p", { role: "status" });
    const list = el("div", { class: "gov-rule-list" });
    // Removing a policy takes two clicks: the second one says what it does.
    function removeButton(r) {
      let sure = false;
      const b = el("button", { class: "btn-ghost", type: "button", text: "Remove this policy", onclick: async () => {
        if (!sure) { sure = true; b.textContent = "Remove it for everybody?"; b.setAttribute("aria-label", "Remove this policy for everybody?"); return; }
        b.disabled = true;
        try { changed(await U().api("/api/govern/rules/remove", { method: "POST", body: { rule_key: r.rule_key } })); U().toast("Policy removed"); }
        catch (e) { b.disabled = false; U().toast(e.message); }
      } });
      return b;
    }
    // One policy's cards are drawn again when a figure arrives or an exception changes; the cards that were open stay open.
    const state = { items: rules, costs: null };
    function redraw(items, opened) {
      if (items) state.items = items;
      const open = new Set([...list.querySelectorAll("details.gov-rule[open]")].map(d => d.dataset.key));
      if (opened) open.add(opened);
      show(state.items);
      list.querySelectorAll("details.gov-rule").forEach(d => { if (open.has(d.dataset.key)) d.open = true; });
    }
    function changed(response, opened) { redraw(response.authored_rules, opened); onSaved(response.authored_rules); }
    function label(i) { return i.text || `${i.id} (${i.account}, ${i.region})`; }
    function price(r, i) {
      const c = state.costs && state.costs.rules && state.costs.rules[r.rule_key];
      if (!c) return null;
      return i ? c.items[[i.account, i.region, i.id].join("|")] || null : c;
    }
    // An exception lets one resource break one policy until a date. It needs an owner and a reason.
    function exceptionBox(r, i) {
      const owner = el("input", { type: "text", maxlength: "120", "aria-label": "Owner of the exception", placeholder: "Owner" });
      const reason = el("input", { type: "text", maxlength: "500", "aria-label": "Reason for the exception", placeholder: "Reason" });
      const until = el("input", { type: "date", "aria-label": "The exception ends on" });
      const error = el("p", { class: "gov-row-error", role: "status" });
      const save = el("button", { class: "btn", type: "button", text: "Save exception", onclick: async () => {
        save.disabled = true; error.textContent = "";
        try {
          changed(await U().api("/api/govern/rules/exception", { method: "POST", body: { rule_key: r.rule_key, id: String(i.id), account: String(i.account), region: String(i.region),
            owner: owner.value, reason: reason.value, expires_on: until.value } }), r.rule_key);
          U().toast("Exception saved");
        } catch (e) { error.textContent = e.message; save.disabled = false; }
      } });
      return el("details", { class: "gov-except" }, el("summary", { text: "Add an exception" }), el("div", { class: "gov-form" }, owner, reason, until, save), error);
    }
    function endButton(r, x) {
      const b = el("button", { class: "btn-ghost", type: "button", text: "End now", onclick: async () => {
        b.disabled = true;
        try { changed(await U().api("/api/govern/rules/exception/end", { method: "POST", body: { id: x.exception_id } }), r.rule_key); U().toast("Exception ended"); }
        catch (e) { b.disabled = false; U().toast(e.message); }
      } });
      return b;
    }
    function failedRow(r, i) {
      const c = price(r, i);
      const facts = [state.costs && state.costs.rules ? (c && c.display ? c.display + " in 30 days" : "not on the bill") : null, c && c.application ? c.application : null].filter(Boolean);
      return el("li", {}, el("div", { class: "gov-row-head" }, el("span", { text: label(i) + " · Non-compliant" }), facts.length ? el("span", { class: "gov-row-cost", text: facts.join(" · ") }) : null),
        i.ended ? el("p", { class: "gov-row-note", text: `Its exception ended on ${i.ended.expires_on} (owner: ${i.ended.owner}).` }) : null,
        i.account && i.region ? exceptionBox(r, i) : null);
    }
    function show(items) {
      list.replaceChildren(...items.map(r => {
        const failed = r.failed_items || (r.failed || []).map(text => ({ text })), excepted = r.excepted || [], cost = price(r);
        return el("details", { class: "gov-rule card", "data-key": r.rule_key || "" },
        el("summary", {}, el("span", { class: "gov-rule-title", text: r.instruction }),
          el("span", { class: "gov-rule-side" }, cost && failed.length && cost.nanos ? el("span", { class: "gov-rule-cost", text: cost.display + " in 30 days" }) : null,
          pill(failed.length ? "gov_open" : !r.checked || r.unknown || r.truncated ? "warning" : "on_track",
            failed.length ? failed.length + " non-compliant" : !r.checked ? (r.status === "evaluated" ? "No resources" : "Awaiting evidence") : r.unknown ? r.unknown + " not known" : r.truncated ? "Partial coverage"
              : excepted.length ? excepted.length + (excepted.length === 1 ? " exception" : " exceptions") : "All compliant"))),
        el("div", { class: "gov-rule-body" },
        r.policy ? el("p", { class: "gov-expression", text: r.policy.service + " · " + r.policy.any_of.map(g =>
          g.map(a => a.op === "missing" ? a.field + (a.value === "false" ? " is there" : " is missing") :
            a.field + " " + ({eq:"=", ne:"≠", lt:"<", le:"≤", gt:">", ge:"≥", contains:"contains", not_contains:"does not contain", starts_with:"starts with", ends_with:"ends with"})[a.op] + " " +
            (a.other_field || JSON.stringify(a.value))).join(" AND ")).join(" OR ") }) : null,
        el("p", { text: r.checked ? [`${failed.length} non-compliant`, excepted.length ? `${excepted.length} with an exception` : null,
            `${r.passed === undefined ? r.checked - failed.length - r.unknown : r.passed} compliant`, `${r.unknown} not known`, `${r.checked} ${r.checked === 1 ? "resource" : "resources"} checked`].filter(Boolean).join(" · ")
          : r.status === "evaluated" ? "No resources found in the registered scope." : "Awaiting resource evidence" }),
        cost && failed.length ? el("p", { class: "muted", text: `The non-compliant resources cost ${cost.display} in the last 30 days, before credits.` +
          (cost.unpriced ? ` ${cost.unpriced} of them ${cost.unpriced === 1 ? "is" : "are"} not on the bill in that time.` : "") + " This is their cost, not a saving." }) : null,
        r.required_fields && (!r.checked || r.unknown) ? el("p", { text: "Evidence required: " + r.required_fields.join(", ") }) : null,
        r.source ? el("p", { class: "muted", text: [r.source, r.account, r.region, r.as_of].filter(Boolean).join(" · ") }) : null,
        r.truncated ? el("p", { class: "notice", text: r.total_observed
          ? `Only ${r.checked} of ${r.total_observed} volumes were evaluated because the result limit was reached.`
          : "Inventory coverage is incomplete; results may be missing." }) : null,
        r.limitation ? el("p", { class: "muted", text: r.limitation }) : null,
        failed.length ? el("ul", { class: "gov-marked" }, failed.map(i => failedRow(r, i))) : null,
        excepted.length ? el("details", { class: "gov-compliant gov-excepted" }, el("summary", { text: `${excepted.length} with an exception` }),
          el("ul", {}, excepted.map(x => el("li", {}, el("span", { text: `${label(x)} · until ${x.expires_on} · ${x.owner} · ${x.reason} ` }), endButton(r, x))))) : null,
        (r.compliant || []).length ? el("details", { class: "gov-compliant" }, el("summary", { text: `${r.passed} compliant` }),
          el("ul", {}, r.compliant.map(id => el("li", { text: id + " · Compliant" }))),
          r.passed > r.compliant.length ? el("p", { class: "muted", text: `The first ${r.compliant.length} are listed.` }) : null) : null,
        el("div", { class: "card-foot" }, removeButton(r))));
      }));
      if (!items.length) list.appendChild(el("p", { class: "gov-empty", text: "Your saved guardrails will appear here." }));
    }
    show(rules);
    const form = el("form", { onsubmit: async e => {
      e.preventDefault();
      submit.disabled = true;
      feedback.textContent = "Evaluating the guardrail…";
      try {
        const response = await U().api("/api/govern/rules", { method: "POST", body: { instruction: input.value } });
        const last = response.authored_rules[response.authored_rules.length - 1];
        changed(response, last && last.rule_key);
        input.value = "";
        feedback.textContent = "Guardrail saved.";
      } catch (error) { feedback.textContent = error.message; }
      finally { submit.disabled = false; }
    } }, el("label", {}, "Describe your guardrail", input),
      el("div", { class: "gov-editor-actions" }, el("span", { class: "muted", text: "Include the service, condition, and any exceptions." }), submit), feedback);
    const editor = el("details", { class: "gov-editor card" }, el("summary", { text: "Create a guardrail" }), form);
    return { editor, list, input, costs: found => { state.costs = found; redraw(); }, changed };
  }


  // Non-compliant and Compliant: every resource the written policies checked, once, under its service. A resource that breaks any
  // policy is non-compliant; one with an exception stays there, marked, because it still breaks the policy. Compliant resources pass
  // every policy that checked them.
  const cap = t => t ? t.charAt(0).toUpperCase() + t.slice(1) : "Other";
  function resourceTabs(panels, buttons, builtIn) {
    const opened = { noncompliant: new Set(), compliant: new Set() };
    function collect(rules, costs) {
      const bad = new Map(), good = new Map();
      const key = i => [i.account, i.region, i.id].join("|");
      const priced = (r, i) => { const c = costs && costs.rules && costs.rules[r.rule_key]; return c && c.items ? c.items[key(i)] || null : null; };
      const take = (map, r, i, extra) => {
        const k = key(i);
        const row = map.get(k) || { label: i.text || `${i.id} (${i.account}, ${i.region})`, service: cap(i.service || r.service), policies: [], cost: null, exceptions: [] };
        row.policies.push(r.instruction);
        const c = priced(r, i);
        if (c && c.display && !row.cost) row.cost = c;
        if (extra) row.exceptions.push(extra);
        map.set(k, row);
      };
      for (const r of rules) {
        (r.failed_items || []).forEach(i => take(bad, r, i));
        (r.excepted || []).forEach(i => take(bad, r, i, `exception until ${i.expires_on} (${i.owner})`));
      }
      for (const r of rules) (r.compliant_items || []).forEach(i => { if (!bad.has(key(i))) take(good, r, i); });
      const open = [...bad.values()].filter(x => x.exceptions.length < x.policies.length).length;
      const cut = rules.some(r => (r.compliant_items || []).length < (r.passed || 0));
      return { bad, good, open, cut };
    }
    function groups(map) {
      const by = new Map();
      for (const row of map.values()) (by.get(row.service) || by.set(row.service, []).get(row.service)).push(row);
      return [...by.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
    }
    function serviceBlock(name, rows, which, word) {
      let all = false;
      const list = el("ul", { class: "gov-marked gov-by-service-list" });
      const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = !all; draw(); } });
      function draw() {
        list.replaceChildren(...(all ? rows : rows.slice(0, 5)).map(x => el("li", {},
          el("div", { class: "gov-row-head" }, el("span", { text: x.label }), x.cost ? el("span", { class: "gov-row-cost", text: x.cost.display + " in 30 days" }) : null),
          el("p", { class: "gov-row-note", text: (which === "noncompliant" ? "Breaks: " : "Passes: ") + x.policies.join("; ") }),
          x.exceptions.length ? el("p", { class: "gov-row-note", text: cap(x.exceptions.join("; ")) }) : null)));
        more.hidden = rows.length <= 5;
        more.textContent = all ? "Show the first five" : `Show all ${rows.length}`;
      }
      draw();
      const box = el("details", { class: "gov-rule card gov-by-service", "data-service": name,
        ontoggle: e => { if (e.target.open) opened[which].add(name); else opened[which].delete(name); } },
        el("summary", {}, el("span", { class: "gov-rule-title", text: name }),
          el("span", { class: "gov-rule-side" }, pill(which === "noncompliant" ? "gov_open" : "on_track", `${rows.length} ${word}`))),
        el("div", { class: "gov-rule-body" }, list, more));
      box.open = opened[which].has(name) || !opened[which].size;  // the first time, every service is open
      return box;
    }
    function panel(which, map, intro, empty, word) {
      const find = el("input", { type: "search", class: "gov-code-find", placeholder: "Find a resource or a policy", "aria-label": "Find in " + (which === "noncompliant" ? "non-compliant" : "compliant") + " resources" });
      const body = el("div", { class: "gov-rule-list" });
      function draw() {
        const w = find.value.trim().toLowerCase();
        const rows = new Map([...map.entries()].filter(([, x]) => !w || [x.label, x.service, ...x.policies].join(" ").toLowerCase().includes(w)));
        body.replaceChildren(...groups(rows).map(([name, list]) => serviceBlock(name, list, which, word)));
        if (!rows.size) body.appendChild(el("p", { class: "gov-empty", text: map.size ? "Nothing matches." : empty }));
      }
      find.addEventListener("input", draw);
      draw();
      return [el("p", { class: "muted", text: intro }), map.size > 5 ? find : null, body].filter(Boolean);
    }
    function draw(rules, costs) {
      const found = collect(rules, costs);
      buttons.noncompliant.textContent = `Non-compliant (${found.bad.size})`;
      buttons.compliant.textContent = `Compliant (${found.good.size})`;
      const written = rules.length ? "" : " Write a policy on the Policies tab first.";
      const nc = panel("noncompliant", found.bad, `Resources that break at least one written policy, by service. A resource with an exception stays here, marked, because it still breaks the policy.${written}`,
        rules.length ? "No resource breaks a written policy." : "No policy is written yet.", "non-compliant");
      const extra = builtIn().filter(v => v.status === "open");
      if (extra.length) nc.push(el("h3", { text: `Built-in policies (${extra.length})` }), ...extra.map(v => violationCard(v, { compact: true })));
      panels.noncompliant.replaceChildren(...nc);
      panels.compliant.replaceChildren(...panel("compliant", found.good, "Resources that pass every written policy that checked them, by service." + written +
        (found.cut ? " Up to 500 compliant resources are listed for each policy; the counts on the Policies tab are complete." : ""),
        rules.length ? "No resource passes a written policy yet." : "No policy is written yet.", "compliant"));
    }
    return { draw };
  }

  async function render() {
    const page = document.getElementById("governPage");
    page.replaceChildren(el("p", { class: "thinking", text: "Loading governance…" }));
    let s;
    try { s = await U().api("/api/govern"); }
    catch (e) { page.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    page.replaceChildren();
    local.readOnly = s.workflow_read_only === true;
    const panels = {};
    const buttons = {};
    function selectTab(key) {
      local.tab = key;
      if (key === "ledger" && panels.ledger) ledger(panels.ledger);
      if (key === "code" && panels.code) codeCheck(panels.code);
      for (const name of Object.keys(panels)) {
        panels[name].hidden = name !== key;
        buttons[name].classList.toggle("on", name === key);
        buttons[name].setAttribute("aria-selected", String(name === key));
      }
    }
    const savedHeading = el("h3", { text: "Workspace guardrails" });
    const savedMetric = U().kpi("Saved guardrails", String((s.authored_rules || []).length), "Workspace policies");
    const brokenMetric = U().kpi("Non-compliant resources", "0", "Written policies", "up");
    const unknownMetric = U().kpi("Checks not known", "0", "Evidence needed");
    function count(rules) {
      const broken = new Set(rules.flatMap(r => r.failed_items ? r.failed_items.map(i => [i.account, i.region, i.id].join("|")) : r.failed || []));
      brokenMetric.querySelector(".kpi-value").textContent = String(broken.size);
      brokenMetric.querySelector(".kpi-value").classList.toggle("up", broken.size > 0);
      unknownMetric.querySelector(".kpi-value").textContent = String(rules.reduce((n, r) => n + (r.unknown || 0), 0));
    }
    count(s.authored_rules || []);
    // What the non-compliant resources of the written policies cost. It arrives after the page, so the page is not kept waiting.
    const costMetric = U().kpi("Cost of non-compliant resources", "…", "Written policies, last 30 days");
    const byApplication = el("div", { class: "gov-apps" });
    async function loadCosts(group) {
      let c;
      try { c = await U().api("/api/govern/costs" + (group ? "?group=" + encodeURIComponent(group) : "")); }
      catch (e) { c = { state: "error", reason: e.message }; }
      if (!page.contains(costMetric)) return;
      const value = costMetric.querySelector(".kpi-value"), sub = costMetric.querySelector(".kpi-sub");
      if (c.state !== "ok") {
        value.textContent = "—";
        sub.textContent = c.state === "error" ? "The cost could not be read: " + c.reason : "Needs the cloud data lake";
        byApplication.replaceChildren();
        return;
      }
      value.textContent = c.total.display;
      value.classList.toggle("up", c.total.nanos > 0);
      sub.textContent = [`${c.total.resources} ${c.total.resources === 1 ? "resource" : "resources"} in 30 days`,
        c.total.unpriced ? `${c.total.unpriced} more not on the bill` : null, c.left_out ? `${c.left_out} not looked up` : null].filter(Boolean).join(", ");
      authored.costs(c);
      if (drawSorted) drawSorted(c);
      applications(c);
    }
    function applications(c) {
      if (!c.group || !c.applications.length) { byApplication.replaceChildren(); return; }
      let all = false;
      const body = el("tbody", {});
      const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = !all; draw(); } });
      function draw() {
        const lines = all ? c.applications : c.applications.slice(0, 5);
        body.replaceChildren(...lines.map(a => el("tr", {}, el("td", { text: a.name }), el("td", { class: "num", text: a.percent === null ? "—" : a.percent + "%" }),
          el("td", { class: "num", text: String(a.non_compliant) }), el("td", { class: "num", text: a.non_compliant ? a.display : "—" }))));
        more.hidden = c.applications.length <= 5;
        more.textContent = all ? "Show the first five" : `Show all ${c.applications.length}`;
      }
      draw();
      let pick = null;
      if (c.groups.length > 1) {
        const choice = el("select", { "aria-label": "Business group", onchange: e => loadCosts(e.target.value) }, c.groups.map(g => el("option", { value: g, text: g })));
        choice.value = c.group;
        pick = el("label", { class: "gov-apps-pick" }, "Business group", choice);
      }
      byApplication.replaceChildren(el("div", { class: "gov-apps-head" }, el("h3", { text: "By " + c.group.toLowerCase() }), pick),
        el("div", { class: "tbl-wrap" }, el("table", { class: "tbl gov-apps-table" }, el("thead", {}, el("tr", {}, [c.group, "In policy", "Non-compliant", "Cost, 30 days"].map((t, n) => el("th", { class: n ? "num" : "", text: t })))), body)),
        more, el("p", { class: "muted", text: "A resource belongs to the application its cost is billed in. In policy counts checks that are compliant or have an exception. Cost is that of the non-compliant resources, before credits." }));
    }
    // Policies suggested from the account's own habits. Nothing is saved until the person adds one.
    const suggested = el("div", { class: "gov-suggested" });
    const suggest = el("button", { class: "btn", type: "button", text: "Suggest policies from my account", onclick: () => loadSuggestions() });
    async function loadSuggestions() {
      suggest.disabled = true;
      suggested.replaceChildren(el("p", { class: "thinking", text: "Reading your account in every Region…" }));
      let found;
      try { found = await U().api("/api/govern/suggestions"); }
      catch (e) { suggested.replaceChildren(el("div", { class: "notice error", text: e.message })); suggest.disabled = false; return; }
      suggest.disabled = false;
      drawSuggestions(found);
      if (found.state === "ok" && found.suggestions.length) {
        try { const priced = await U().api("/api/govern/suggestions?costs=1"); if (suggested.dataset.open === "yes") drawSuggestions(priced); } catch (e) { /* the suggestions stay without a cost */ }
      }
    }
    function drawSuggestions(found) {
      suggested.dataset.open = "yes";
      const close = el("button", { class: "btn-ghost", type: "button", text: "Close", onclick: () => { suggested.dataset.open = ""; suggested.replaceChildren(); } });
      if (found.state !== "ok") { suggested.replaceChildren(el("div", { class: "notice", text: found.reason || "Suggestions are not available here." }), close); return; }
      const read = (found.read || []).join(", ");
      let all = false;
      const cards = el("div", { class: "gov-rule-list" });
      const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = !all; draw(); } });
      function gone(o) { found.suggestions = found.suggestions.filter(x => x.key !== o.key); draw(); }
      function card(o) {
        const error = el("p", { class: "gov-row-error", role: "status" });
        const add = el("button", { class: "btn primary", type: "button", text: "Add this policy", onclick: async () => {
          add.disabled = true; error.textContent = "";
          try { authored.changed(await U().api("/api/govern/suggestions/accept", { method: "POST", body: { key: o.key } }), o.key); U().toast("Policy added"); gone(o); }
          catch (e) { error.textContent = e.message; add.disabled = false; }
        } });
        const edit = el("button", { class: "btn-ghost", type: "button", text: "Change the wording first", onclick: () => {
          authored.editor.open = true; authored.input.value = o.instruction; authored.input.focus();
          authored.editor.scrollIntoView({ behavior: "smooth", block: "nearest" });
        } });
        const no = el("button", { class: "btn-ghost", type: "button", text: "Not for us", onclick: async () => {
          no.disabled = true;
          try { await U().api("/api/govern/suggestions/dismiss", { method: "POST", body: { key: o.key } }); gone(o); }
          catch (e) { error.textContent = e.message; no.disabled = false; }
        } });
        const names = o.outliers.map(i => `${i.id} (${i.account}, ${i.region})`);
        return el("div", { class: "card gov-offer" },
          el("div", { class: "gov-offer-head" }, el("span", { class: "gov-rule-title", text: o.instruction }), el("span", { class: "gov-rule-cost", text: o.share + "% already do" })),
          el("p", { text: o.evidence + (o.cost_display ? ` ${o.outlier_count === 1 ? "It cost" : "They cost"} ${o.cost_display} in 30 days` +
            (o.unpriced ? `; ${o.unpriced} ${o.unpriced === 1 ? "is" : "are"} not on the bill.` : ".") : "") }),
          el("ul", { class: "gov-marked" }, names.map(n => el("li", { text: n }))),
          o.outlier_count > names.length ? el("p", { class: "muted", text: `and ${o.outlier_count - names.length} more.` }) : null,
          el("div", { class: "gov-offer-actions" }, add, edit, no), error);
      }
      function draw() {
        const shown = all ? found.suggestions : found.suggestions.slice(0, 5);
        cards.replaceChildren(...shown.map(card));
        more.hidden = found.suggestions.length <= 5;
        more.textContent = all ? "Show the first five" : `Show all ${found.suggestions.length}`;
        head.textContent = found.suggestions.length ? `Suggested from your account (${found.suggestions.length})` : "Suggested from your account";
        empty.hidden = found.suggestions.length > 0;
      }
      const head = el("h3", {});
      const empty = el("p", { class: "gov-empty", text: "Nothing stands out. No kind of resource has a habit that only a few resources break." });
      suggested.replaceChildren(el("div", { class: "gov-apps-head" }, head, close),
        el("p", { class: "muted", text: `${found.rule} These come from counting, not from AI.${read ? " Read: " + read + "." : ""}` }),
        ...(found.notes || []).map(n => el("p", { class: "muted", text: n })), cards, empty, more);
      draw();
    }
    let lastRules = s.authored_rules || [], lastCosts = null, drawSorted = null;
    const authored = ruleEditor(s.authored_rules || [], rules => {
      s.authored_rules = rules;
      lastRules = rules;
      if (drawSorted) drawSorted(lastCosts);
      savedHeading.textContent = "Workspace guardrails (" + rules.length + ")";
      savedMetric.querySelector(".kpi-value").textContent = String(rules.length);
      count(rules);
      selectTab("policies");
      loadCosts();
    });
    const newRule = el("button", { class: "btn primary", text: "New guardrail", onclick: () => {
      authored.editor.open = true;
      authored.input.focus();
      authored.editor.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } });
    page.appendChild(el("div", { class: "gov-heading" },
      el("div", { class: "page-head" }, el("h2", { text: "Govern" }),
        el("p", { class: "muted", text: "Define guardrails and review resource compliance." })), newRule));
    const context = [s.window ? "Billing window " + s.window.start + " – " + s.window.end : ""].filter(Boolean).join(" · ");
    page.appendChild(el("p", { class: "gov-context", text: context }));
    page.appendChild(authored.editor);
    if (s.state !== "ok") {
      page.appendChild(el("p", { class: "gov-empty", text: s.reason }));
      page.appendChild(authored.list);
      return;
    }
    page.appendChild(el("div", { class: "gov-overview", "aria-label": "Governance status" }, costMetric, brokenMetric, unknownMetric, savedMetric));
    const tabs = [["policies", "Policies"], ["noncompliant", "Non-compliant"], ["compliant", "Compliant"], ["ledger", "Ledger"], ["code", "Code"]]
      .concat(azure() ? [] : [["catalogue", "Catalogue rules"]]);
    const nav = el("div", { class: "gov-tabs", role: "tablist", "aria-label": "Governance views" });
    for (const [key, label] of tabs) {
      buttons[key] = el("button", { type: "button", role: "tab", id: "gov-tab-" + key, "aria-controls": "gov-panel-" + key,
        text: label, onclick: () => selectTab(key) });
      panels[key] = el("div", { class: "gov-tab-panel stack", role: "tabpanel", id: "gov-panel-" + key,
        "aria-labelledby": "gov-tab-" + key });
      nav.appendChild(buttons[key]);
    }
    const sorted = resourceTabs(panels, buttons, () => (azure() ? [] : s.violations || []));
    lastRules = s.authored_rules || [];
    panels.policies.append(el("div", { class: "gov-apps-head" }, savedHeading, suggest), suggested, authored.list, byApplication);
    if (!azure()) panels.policies.append(el("h3", { text: "Built-in policies" }), ...(s.policies.length ? s.policies.map(policyRow) : [el("p", { class: "gov-empty", text: "None are set up yet. Use New guardrail to write one." })]));
    if (!azure()) {
    panels.catalogue.appendChild(el("p", { class: "muted", text: "Loading catalogue rules…" }));
    catalogueRules(panels.catalogue);
    }
    drawSorted = c => { if (c !== undefined) lastCosts = c; sorted.draw(lastRules, lastCosts); };
    drawSorted(null);
    page.append(nav, ...Object.values(panels));
    selectTab(panels[local.tab] ? local.tab : "policies");
    loadCosts();
    page.appendChild(el("details", { class: "gov-assistant panel" }, el("summary", { text: "Ask about governance" }), chatBox()));
    page.appendChild(el("details", { class: "calc panel gov-method" }, el("summary", { text: "Data sources and calculation" }),
      el("div", { class: "calc-body" }, el("p", { text: s.policy_origin || "Policies evaluated against the available data." }),
        el("dl", {}, Object.entries(s.method || {}).map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])))));
  }

  // The ledger: how many resources break a policy day by day, what was fixed, and what the bill says the fixes were worth.
  const SVG = "http://www.w3.org/2000/svg";
  function svg(tag, attrs, parent) {
    const n = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  }
  function trendChart(days) {
    const narrow = typeof window !== "undefined" && window.innerWidth < 700;  // drawn at the size it is shown, so the figures stay readable on a phone
    const W = narrow ? 360 : 920, H = narrow ? 170 : 180, L = 30, R = 12, T = 14, B = 26, top = Math.max(1, ...days.map(d => d.non_compliant));
    const x = i => L + (days.length > 1 ? i / (days.length - 1) : 0.5) * (W - L - R), y = v => T + (1 - v / top) * (H - T - B);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "gov-trend", role: "img",
      "aria-label": `Non-compliant resources per day, from ${days[0].day} to ${days[days.length - 1].day}` });
    [0, top].forEach(v => {
      svg("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: "gov-trend-grid" }, root);
      svg("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end", class: "gov-trend-tick" }, root).textContent = String(v);
    });
    [0, days.length - 1].filter((n, i, all) => all.indexOf(n) === i).forEach(i => {
      svg("text", { x: x(i), y: H - 8, "text-anchor": i ? "end" : "start", class: "gov-trend-tick" }, root).textContent = U().fmtDate(days[i].day);
    });
    if (days.length > 1) svg("path", { d: days.map((d, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(d.non_compliant).toFixed(1)}`).join(" "), class: "gov-trend-line" }, root);
    days.forEach((d, i) => {
      const dot = svg("circle", { cx: x(i), cy: y(d.non_compliant), r: days.length > 40 ? 2 : narrow ? 3 : 4, class: "gov-trend-dot" }, root);
      svg("title", {}, dot).textContent = `${U().fmtDate(d.day)}: ${d.non_compliant} non-compliant` + (d.cost_display ? `, ${d.cost_display} in 30 days` : "");
    });
    return root;
  }
  async function ledger(panel) {
    if (!panel.children.length) panel.replaceChildren(el("p", { class: "thinking", text: "Reading the ledger…" }));
    let g;
    try { g = await U().api("/api/govern/ledger"); }
    catch (e) { panel.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    if (!g.since) { panel.replaceChildren(el("p", { class: "gov-empty", text: "The ledger starts with the first evaluation of a written policy. Add a policy, then come back." })); return; }
    const closed = g.fixed + g.removed, last = g.trend[g.trend.length - 1];
    const worth = g.measured ? (g.measured.more ? "+" : "−") + g.measured.less : "—";
    const tiles = el("div", { class: "gov-overview gov-ledger-tiles" },
      U().kpi("Resources fixed or removed", String(closed), "Since " + U().fmtDate(g.since)),
      U().kpi("Change on the bill", worth, g.measured ? `${g.measured.resources} ${g.measured.resources === 1 ? "resource" : "resources"} measured` + (g.waiting ? `, ${g.waiting} too early` : "")
        : g.waiting ? `${g.waiting} too early to measure` : "Measured after a fix"),
      U().kpi("New breaches", String(g.new), "After a policy's first day"),
      U().kpi("Non-compliant now", String(last.non_compliant), last.cost_display ? last.cost_display + " in 30 days" : "Resources"));
    let all = false;
    const list = el("ul", { class: "gov-ledger" });
    const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = !all; draw(); } });
    const WORD = { fixed: "Fixed", removed: "Removed", "new": "New breach" };
    function row(l) {
      const days = l.open_days === null || l.change === "new" ? "" : l.open_days === 0 ? " the same day" : ` after ${l.open_days} ${l.open_days === 1 ? "day" : "days"}`;
      const m = l.measured;
      const bill = !m ? (l.cost_display ? `It cost ${l.cost_display} in the 30 days before.` : "")
        : m.too_early ? (l.cost_display ? `It cost ${l.cost_display} in the 30 days before. ` : "") + "Too early to measure: the bill needs 3 days after the change."
        : `In the ${m.days} days after: ${m.after}. In the ${m.days} days before: ${m.before}. That is ${m.less} ${m.more ? "more" : "less"}.`;
      return el("li", { class: "gov-ledger-" + l.change }, el("div", { class: "gov-row-head" }, el("span", { text: `${l.id} (${l.account}, ${l.region})` }),
          el("span", { class: "gov-row-cost", text: `${WORD[l.change]}${days} · ${U().fmtDate(l.day)}` })),
        el("p", { class: "gov-row-note", text: l.instruction }), bill ? el("p", { class: "gov-row-note", text: bill }) : null);
    }
    function draw() {
      list.replaceChildren(...(all ? g.lines : g.lines.slice(0, 5)).map(row));
      more.hidden = g.lines.length <= 5;
      more.textContent = all ? "Show the first five" : `Show all ${g.lines.length}`;
    }
    draw();
    panel.replaceChildren(tiles,
      el("div", { class: "card gov-trend-card" }, el("h3", { text: "Non-compliant resources per day" }), trendChart(g.trend),
        g.trend.length < 2 ? el("p", { class: "muted", text: `The record started on ${U().fmtDate(g.since)}. A line appears from the second day.` }) : null),
      el("h3", { text: `What changed (${g.lines.length})` }),
      g.lines.length ? list : el("p", { class: "gov-empty", text: "Nothing has changed yet. A line is written when a non-compliant resource is fixed or removed, or when a new one breaks a policy." }),
      more,
      el("p", { class: "muted gov-ledger-how", text: "The change on the bill is measured, not estimated: a resource's cost in the days after its line (30 at most) next to its cost in as many days before, before credits. A resource counts once." }));
  }

  // Would the code pass? The Terraform and CloudFormation of the connected repositories, checked against the written policies before anything is deployed.
  function codeBar(t) {
    const parts = [["breach", t.breaching, "would break a policy"], ["unknown", t.unknown, "not known from the code"], ["pass", t.passing, "would pass"], ["none", t.no_policy, "no policy about them"]].filter(p => p[1]);
    const W = 920, H = 28;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "gov-code-bar", role: "img", preserveAspectRatio: "none",
      "aria-label": parts.map(p => `${p[1]} ${p[2]}`).join(", ") });
    let x = 0;
    parts.forEach((p, i) => {
      const w = Math.max(6, p[1] / t.resources * (W - 2 * (parts.length - 1)));
      svg("title", {}, svg("rect", { x: x.toFixed(1), y: 0, width: Math.min(w, W - x).toFixed(1), height: H, rx: 4, class: "gov-code-" + p[0] }, root)).textContent = `${p[1]} ${p[2]}`;
      x += w + 2;
    });
    return el("div", {}, root, el("ul", { class: "gov-code-key" }, parts.map(p => el("li", {}, el("span", { class: "gov-code-dot gov-code-" + p[0] }), `${p[1]} ${p[2]}`))));
  }
  async function codeCheck(panel) {
    if (!panel.children.length) panel.replaceChildren(el("p", { class: "thinking", text: "Reading the code…" }));
    let g;
    try { g = await U().api("/api/govern/code"); }
    catch (e) { panel.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    const where = el("input", { type: "text", placeholder: "owner/name or a GitHub link", "aria-label": "Repository to connect", class: "gov-code-find" });
    const said = el("p", { class: "gov-row-error", role: "alert" });
    const connect = el("form", { class: "gov-code-connect", onsubmit: async e => {
      e.preventDefault();
      said.textContent = "";
      try { await U().api("/api/repositories", { method: "POST", body: { repository: where.value } }); panel.replaceChildren(); codeCheck(panel); }
      catch (err) { said.textContent = err.message; }
    } }, where, el("button", { class: "btn-ghost", type: "submit", text: "Connect a repository" }));
    if (g.state === "none") {
      panel.replaceChildren(el("p", { class: "gov-empty", text: "Connect a GitHub repository with Terraform or CloudFormation. CostLens reads it and shows which resources would break a written policy, and what they would cost, before they are deployed." }), connect, said);
      return;
    }
    const t = g.totals, names = g.repositories.map(r => r.name);
    const tiles = el("div", { class: "gov-overview" },
      U().kpi("Would break a policy", String(t.breaching), t.breaches === t.breaching ? "Resources in the code" : `${t.breaches} breaches in all`),
      U().kpi("Not known from the code", String(t.unknown), "Never counted as passing"),
      U().kpi("Monthly cost of this code", t.priced ? t.monthly_display : "—", t.priced ? `list price, ${t.priced} of ${t.resources} priced` : "Nothing could be priced"),
      U().kpi("Resources read", String(t.resources), names.length === 1 ? names[0] : `${names.length} repositories`));
    let all = false, word = "", only = "";
    const list = el("ul", { class: "gov-ledger gov-code" });
    const more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = !all; draw(); } });
    const find = el("input", { type: "search", placeholder: "Find a resource, a file or a policy", "aria-label": "Find in the code", class: "gov-code-find", oninput: e => { word = e.target.value.trim().toLowerCase(); draw(); } });
    const pick = el("select", { "aria-label": "Show", onchange: e => { only = e.target.value; draw(); } },
      [["", "All resources"], ["breach", "Would break a policy"], ["unknown", "Not known"], ["pass", "Would pass"], ["no_policy", "No policy about them"]].map(o => el("option", { value: o[0], text: o[1] })));
    function row(r) {
      const price = r.monthly_display ? r.monthly_display + " a month" : r.price_note;
      const lines = [];
      r.breaches.forEach(b => lines.push("Breaks: " + b.text));
      r.unknown.forEach(u => lines.push("Not known: " + u.text + (u.missing.length ? ` (the code does not give ${u.missing.join(", ")})` : " (the code does not give its tags as plain text)")));
      if (r.later.length) lines.push("Checked after deployment: " + r.later.map(l => l.text).join("; "));
      if (r.suggestion) lines.push(r.suggestion);
      if (r.assumed.length) lines.push(`Uses the default of ${r.assumed.join(", ")}. A pipeline can set another value.`);
      if (r.many) lines.push("The code creates several of these. One is counted.");
      else if (r.quantity > 1) lines.push(`The code creates ${r.quantity} of these.`);
      if (r.conditional) lines.push("Created only under a condition of the template.");
      if (r.monthly_display && r.price_note) lines.push("Price: " + r.price_note + ".");
      return el("li", { class: "gov-code-row-" + r.outcome }, el("div", { class: "gov-row-head" }, el("span", {}, el("strong", { text: r.id }), ` · ${r.what}`),
          el("span", { class: "gov-row-cost", text: price })),
        el("p", { class: "gov-row-note", text: `${r.file}, line ${r.line}` }), ...lines.map(l => el("p", { class: "gov-row-note", text: l })));
    }
    function draw() {
      const shown = g.resources.filter(r => (!only || r.outcome === only) && (!word || [r.id, r.what, r.file, ...r.breaches.map(b => b.text), ...r.unknown.map(u => u.text), ...r.later.map(l => l.text)].join(" ").toLowerCase().includes(word)));
      list.replaceChildren(...(all || word ? shown : shown.slice(0, 5)).map(row));
      if (!shown.length) list.appendChild(el("li", { text: "Nothing matches." }));
      more.hidden = shown.length <= 5 || Boolean(word);
      more.textContent = all ? "Show the first five" : `Show all ${shown.length}`;
    }
    draw();
    const cannot = g.policies.filter(p => p.later).length;
    panel.replaceChildren(tiles,
      t.resources ? el("div", { class: "card gov-trend-card" }, codeBar(t)) : null,
      t.resources ? el("div", { class: "gov-code-tools" }, find, pick) : el("p", { class: "gov-empty", text: "No resource of a kind the policies know was found in this code." }),
      t.resources ? list : null, t.resources ? more : null,
      ...[...g.unknown, ...g.notes].map(n => el("p", { class: "muted gov-ledger-how", text: n })),
      U().how("How this is worked out",
        `The Terraform files and CloudFormation templates of ${names.join(", ")} are read as text. Nothing is run and the code is not kept.`,
        `Each resource is checked against the ${g.policies_saved} written ${g.policies_saved === 1 ? "policy" : "policies"}. What the code does not say (a reference, a function, a variable without a default) is not known, and is never counted as passing.`
          + (cannot ? ` ${cannot} ${cannot === 1 ? "policy needs" : "policies need"} a running resource, such as usage or age, and can only be checked after deployment.` : ""),
        "The cost is the list price for a full month (730 hours), in US dollars: AWS on-demand, or Azure pay-as-you-go from the Azure retail price list. It is before discounts, Savings Plans, reservations and free tiers. Functions, buckets, storage accounts and on-demand tables are billed by use and are not priced.",
        "Servers, disks, databases, functions, tables, buckets, public addresses, NAT gateways and load balancers are read. Resources inside a Terraform module are not."),
      credit(),
      pullRequests(g),
      el("details", { class: "calc panel" }, el("summary", { text: "Connect another repository" }), connect, said));
  }
  // Credit: what each developer avoided and fixed in merged pull requests. An estimate from the code, kept apart from the ledger's measured figures.
  function credit() {
    const box = el("div", { class: "gov-credit" }, el("h3", { text: "Credit to developers" }), el("p", { class: "thinking", text: "Reading the pull requests…" }));
    U().api("/api/govern/code/credit").then(c => {
      const head = el("h3", { text: "Credit to developers" });
      if (!c.pulls.length) { box.replaceChildren(head, el("p", { class: "gov-empty", text: "No pull request has been checked yet. Credit appears here once the check runs in a repository." })); return; }
      const named = c.developers.filter(d => d.merged);
      let all = false;
      const list = el("ul", { class: "gov-ledger" }), more = el("button", { class: "btn-ghost", type: "button", onclick: () => { all = !all; draw(); } });
      const WORD = { open: "Open", merged: "Merged", closed: "Closed without merging" };
      function draw() {
        list.replaceChildren(...(all ? c.pulls : c.pulls.slice(0, 5)).map(p => el("li", {}, el("div", { class: "gov-row-head" },
            el("span", {}, el("strong", { text: `${p.repository} #${p.number}` }), ` · ${p.developer}`), el("span", { class: "gov-row-cost", text: `${WORD[p.state] || p.state} · ${U().fmtDate(p.last_at.slice(0, 10))}` })),
          el("p", { class: "gov-row-note", text: [`${p.new_breaches} new ${p.new_breaches === 1 ? "breach" : "breaches"} now`, `${p.avoided} avoided`, `${p.fixed} fixed`,
            p.saved_display ? `about ${p.saved_display} a month less` : "", p.cost_display ? `the change itself: ${p.cost_display} a month` : ""].filter(Boolean).join(" · ") }))));
        more.hidden = c.pulls.length <= 5;
        more.textContent = all ? "Show the first five" : `Show all ${c.pulls.length}`;
      }
      draw();
      box.replaceChildren(head,
        named.length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
          el("thead", {}, el("tr", {}, ["Developer", "Merged pull requests", "Breaches avoided", "Breaches fixed", "Estimated saving a month"].map(t => el("th", { text: t })))),
          el("tbody", {}, named.map(d => el("tr", {}, el("td", { text: d.developer }), el("td", { text: String(d.merged) }), el("td", { text: String(d.avoided) }), el("td", { text: String(d.fixed) }), el("td", { text: d.saved_display }))))))
          : el("p", { class: "gov-empty", text: `${c.open} pull ${c.open === 1 ? "request is" : "requests are"} open. Credit counts once a pull request is merged.` }),
        el("h4", { text: "Pull requests" }), list, more,
        U().how("How credit is worked out",
          "CostLens remembers what it flagged on a pull request. A flagged breach that a later push removes is avoided. A breach that was already on the base branch and that the pull request removes is fixed.",
          "The saving is the drop in the monthly list price of that resource (AWS or Azure, in US dollars), counted once for each resource. It counts when the pull request is merged.",
          "This is an estimate from the code. Savings measured on the bill are in the Ledger tab, and the two are never added together."));
    }, e => { box.replaceChildren(el("h3", { text: "Credit to developers" }), el("div", { class: "notice error", text: e.message })); });
    return box;
  }
  // Pull requests: the same check in GitHub, before the code is merged. A pipeline key is the only thing the repository needs from CostLens.
  const WORKFLOW = `name: CostLens code check
on:
  pull_request:
    types: [opened, synchronize, reopened, closed]
permissions:
  contents: read
  pull-requests: write
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: eswanthdev/FinOps-AgentG/application/pull-request-check@feature/visualize-live-dashboards
        with:
          costlens-url: ADDRESS
          costlens-key: \${{ secrets.COSTLENS_KEY }}`;
  function pullRequests(g) {
    const keys = el("ul", { class: "gov-ledger" }), shown = el("div", { class: "gov-code-new" }), said = el("p", { class: "gov-row-error", role: "alert" });
    const name = el("input", { type: "text", placeholder: "A name, such as the repository it is for", "aria-label": "Name of the new key", class: "gov-code-find", maxlength: "60" });
    function drawKeys(list) {
      const live = list.filter(k => !k.revoked_at);
      keys.replaceChildren(...(live.length ? live : [null]).map(k => !k ? el("li", { text: "No key yet." })
        : el("li", {}, el("div", { class: "gov-row-head" }, el("span", {}, el("strong", { text: k.name }), ` · ends in ${k.hint}`),
            g.can_edit ? el("button", { class: "btn-ghost", type: "button", text: "Revoke", onclick: async () => {
              said.textContent = "";
              try { drawKeys((await U().api("/api/govern/code/keys/revoke", { method: "POST", body: { id: k.id } })).keys); }
              catch (e) { said.textContent = e.message; }
            } }) : null),
          el("p", { class: "gov-row-note", text: `Made by ${k.created_by} on ${U().fmtDate(k.created_at.slice(0, 10))}. ` + (k.last_used_at ? `Used ${k.uses_30_days} ${k.uses_30_days === 1 ? "time" : "times"} in 30 days, last on ${U().fmtDate(k.last_used_at.slice(0, 10))}.` : "Not used yet.") }))));
    }
    const make = el("form", { class: "gov-code-connect", onsubmit: async e => {
      e.preventDefault();
      said.textContent = "";
      try {
        const made = await U().api("/api/govern/code/keys", { method: "POST", body: { name: name.value } });
        const field = el("input", { type: "text", readonly: true, value: made.key, "aria-label": "The new key", class: "gov-code-find" });
        shown.replaceChildren(el("p", { class: "gov-row-note", text: "Copy this key now. It is not shown again. In GitHub, open the repository's Settings, Secrets and variables, Actions, and save it as a secret named COSTLENS_KEY." }),
          el("div", { class: "gov-code-connect" }, field, el("button", { class: "btn-ghost", type: "button", text: "Copy", onclick: e2 => { field.select(); navigator.clipboard.writeText(made.key).then(() => { e2.target.textContent = "Copied"; }, () => {}); } })));
        name.value = "";
        drawKeys(made.keys);
      } catch (err) { said.textContent = err.message; }
    } }, name, el("button", { class: "btn-ghost", type: "submit", text: "Make a key" }));
    const modes = el("ul", { class: "gov-ledger" }, g.saved.filter(p => !p.later).map(p => {
      const note = el("span", { class: "gov-row-cost" });
      const pick = el("select", { "aria-label": "In a pull request: " + p.text, disabled: !g.can_edit, onchange: async e => {
        note.textContent = "";
        try { await U().api("/api/govern/code/modes", { method: "POST", body: { rule_key: p.key, mode: e.target.value } }); note.textContent = "Saved"; }
        catch (err) { note.textContent = err.message; }
      } }, [["warn", "Warn"], ["block", "Block the merge"], ["ignore", "Ignore"]].map(o => el("option", { value: o[0], text: o[1], selected: p.mode === o[0] })));
      return el("li", {}, el("div", { class: "gov-row-head" }, el("span", { text: p.text }), el("span", { class: "gov-code-mode" }, note, pick)));
    }));
    const body = el("div", { class: "calc-body" },
      el("p", { text: "The same check can run on every pull request in GitHub. It writes one comment with the new policy breaches and the change in monthly cost, and it can block the merge." }),
      el("h4", { text: "What a new breach does" }), g.saved.some(p => !p.later) ? modes : el("p", { class: "gov-empty", text: "No written policy can be checked in code yet." }),
      el("h4", { text: "Pipeline keys" }),
      el("p", { class: "muted", text: "A key lets a pipeline ask this one question. It cannot read costs, policies or any page, and every use is recorded." }),
      keys, g.can_edit ? make : el("p", { class: "muted", text: "An administrator can make and revoke keys." }), shown, said,
      el("h4", { text: "The workflow file" }),
      el("p", { class: "muted", text: "Save this in the repository as .github/workflows/costlens.yml." }),
      el("pre", { class: "gov-code-file", text: WORKFLOW.replace("ADDRESS", location.origin) }));
    U().api("/api/govern/code/keys").then(r => drawKeys(r.keys), e => { said.textContent = e.message; });
    return el("details", { class: "calc panel" }, el("summary", { text: "Pull requests" }), body);
  }

  // Governance rules from the optimization catalogue (DynamoDB rules table) and their findings, e.g. Compute Optimizer coverage.
  async function catalogueRules(panel) {
    let g;
    try { g = await U().api("/api/optimize?view=governance"); }
    catch (e) { panel.replaceChildren(el("p", { class: "gov-empty", text: "Catalogue rules are available with the cloud data lake: " + e.message })); return; }
    if (g.view !== "governance") { panel.replaceChildren(el("p", { class: "gov-empty", text: "Catalogue rules are available with the cloud data lake." })); return; }
    const findings = g.findings || [];
    const services = Object.keys(g.rules_by_service || {}).sort();
    const src = g.rules_source || {};
    panel.replaceChildren(
      el("p", { class: "muted", text: (src.type === "dynamodb" ? `Rules from DynamoDB table ${src.table}. ` : "Rules bundled with the code. ")
        + "Governance rules (tagging, access, security, reporting, coverage) are kept out of Optimize savings." }),
      el("h3", { text: `Findings (${findings.length})` }),
      findings.length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
        el("thead", {}, el("tr", {}, ["Finding", "Account", "Region", "Rule", "Evidence"].map(t => el("th", { text: t })))),
        el("tbody", {}, findings.map(f => el("tr", {}, el("td", { text: f.title }), el("td", { text: f.account || "—" }), el("td", { text: f.region || "—" }),
          el("td", {}, el("code", { text: f.rule_id || "" })), el("td", { class: "muted", text: f.logic })))))) : el("p", { class: "gov-empty", text: "No governance findings from the catalogue rules." }),
      el("h3", { text: `Governance rules by service (${services.reduce((n, k) => n + g.rules_by_service[k].length, 0)})` }),
      ...services.map(k => el("details", { class: "calc panel" }, el("summary", { text: `${k} (${g.rules_by_service[k].length})` }),
        el("ul", { class: "opt-rules" }, g.rules_by_service[k].map(c => el("li", {}, el("code", { text: c.id }), " " + (c.title || c.action || ""),
          c.condition ? el("div", { class: "muted", text: "Condition: " + c.condition }) : null,
          el("div", { class: "muted", text: c.evaluated ? "Evaluated: " + (c.test || "") : (c.reason || "Not evaluated.") })))))));
  }

  // Chat card, used in the Visualize thread and in the Govern page.
  function renderChat(body, resp, opts) {
    if (resp.workflow_read_only === true) local.readOnly = true;
    const inPage = opts && opts.inPage;
    if (!inPage) body.appendChild(el("div", { class: "module-note", text: "Govern" }));
    body.appendChild(el("p", { class: "msg-text", text: resp.message }));
    resp.violations.forEach(v => body.appendChild(el("div", { class: "gov-chat-card" }, violationCard(v, { compact: true }))));
    resp.guardrails.forEach(g => body.appendChild(el("div", { class: "gov-chat-card" }, guardrailCard(g, { compact: true }))));
    if (!inPage && resp.state === "ok") body.appendChild(el("button", { class: "followup", type: "button", text: "Open Govern", onclick: () => U().showView("govern") }));
    if (inPage && resp.suggestions.length) body.appendChild(el("div", { class: "followups" }, resp.suggestions.map(q => el("button", { class: "followup", type: "button", text: q, onclick: () => { const box = document.querySelector(".gov-chat textarea"); box.value = q; box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" })); } }))));
  }

  window.CostLensGovern = { render, renderChat, refreshCount };
})();
