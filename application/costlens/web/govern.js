/* CostLens: Govern page and its chat card. All data is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const local = { tab: "resources", readOnly: false, service: "All services", result: "Non-compliant" };
  const STARTERS = ["Which spend has no owner?", "Draft a guardrail for GPUs in sandbox", "Show policy violations"];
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
    const ta = el("textarea", { maxlength: "500", rows: "1", placeholder: "Which spend has no owner?", "aria-label": "Ask about governance" });
    const out = el("div", { class: "opt-answer" });
    const btn = el("button", { class: "btn primary", type: "button", text: "Ask" });
    const go = async text => {
      const q = (text || ta.value).trim();
      if (!q) return;
      btn.disabled = true; out.textContent = "";
      out.appendChild(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Checking the policies…"));
      try {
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
      ta, el("div", { class: "create-row" }, btn, STARTERS.map(s => el("button", { class: "followup", type: "button", text: s, onclick: () => go(s) }))), out);
  }

  function ruleEditor(rules, onSaved) {
    const input = el("textarea", { rows: 3, maxlength: 1200, required: true,
      "aria-label": "Guardrail in plain English", placeholder: "Mark all gp2 volumes as non-compliant" });
    const submit = el("button", { class: "btn primary", type: "submit", text: "Save guardrail" });
    const feedback = el("p", { role: "status" });
    const list = el("div", { class: "gov-rule-list" });
    // Removing a policy takes two clicks: the second one says what it does.
    function removeButton(r) {
      let sure = false;
      const b = el("button", { class: "btn-ghost", type: "button", text: "Remove this policy", onclick: async () => {
        if (!sure) { sure = true; b.textContent = "Remove it for everybody?"; b.setAttribute("aria-label", "Remove this policy for everybody?"); return; }
        b.disabled = true;
        try { const response = await U().api("/api/govern/rules/remove", { method: "POST", body: { rule_key: r.rule_key } }); show(response.authored_rules); onSaved(response.authored_rules); U().toast("Policy removed"); }
        catch (e) { b.disabled = false; U().toast(e.message); }
      } });
      return b;
    }
    function show(items) {
      list.replaceChildren(...items.map(r => el("details", { class: "gov-rule card" },
        el("summary", {}, el("span", { class: "gov-rule-title", text: r.instruction }),
          pill(r.failed.length ? "gov_open" : !r.checked || r.unknown || r.truncated ? "warning" : "on_track",
            r.failed.length ? r.failed.length + " non-compliant" : !r.checked ? (r.status === "evaluated" ? "No resources" : "Awaiting evidence") : r.unknown ? r.unknown + " not known" : r.truncated ? "Partial coverage" : "All compliant")),
        el("div", { class: "gov-rule-body" },
        r.policy ? el("p", { class: "gov-expression", text: r.policy.service + " · " + r.policy.any_of.map(g =>
          g.map(a => a.field + " " + ({eq:"=", ne:"≠", lt:"<", le:"≤", gt:">", ge:"≥", contains:"contains", not_contains:"does not contain", starts_with:"starts with", ends_with:"ends with"})[a.op] + " " +
            (a.other_field || JSON.stringify(a.value))).join(" AND ")).join(" OR ") }) : null,
        el("p", { text: r.checked ? `${r.failed.length} non-compliant · ${r.passed === undefined ? r.checked - r.failed.length - r.unknown : r.passed} compliant · ${r.unknown} not known · ${r.checked} resources checked`
          : r.status === "evaluated" ? "No resources found in the registered scope." : "Awaiting resource evidence" }),
        r.required_fields && (!r.checked || r.unknown) ? el("p", { text: "Evidence required: " + r.required_fields.join(", ") }) : null,
        r.source ? el("p", { class: "muted", text: [r.source, r.account, r.region, r.as_of].filter(Boolean).join(" · ") }) : null,
        r.truncated ? el("p", { class: "notice", text: r.total_observed
          ? `Only ${r.checked} of ${r.total_observed} volumes were evaluated because the result limit was reached.`
          : "Inventory coverage is incomplete; results may be missing." }) : null,
        r.limitation ? el("p", { class: "muted", text: r.limitation }) : null,
        r.failed.length ? el("ul", { class: "gov-marked" }, r.failed.map(id => el("li", { text: id + " · Non-compliant" }))) : null,
        (r.compliant || []).length ? el("details", { class: "gov-compliant" }, el("summary", { text: `${r.passed} compliant` }),
          el("ul", {}, r.compliant.map(id => el("li", { text: id + " · Compliant" }))),
          r.passed > r.compliant.length ? el("p", { class: "muted", text: `The first ${r.compliant.length} are listed.` }) : null) : null,
        el("div", { class: "card-foot" }, removeButton(r))))));
      if (!items.length) list.appendChild(el("p", { class: "gov-empty", text: "Your saved guardrails will appear here." }));
    }
    show(rules);
    const form = el("form", { onsubmit: async e => {
      e.preventDefault();
      submit.disabled = true;
      feedback.textContent = "Evaluating the guardrail…";
      try {
        const response = await U().api("/api/govern/rules", { method: "POST", body: { instruction: input.value } });
        show(response.authored_rules);
        list.querySelector("details:last-child")?.setAttribute("open", "");
        onSaved(response.authored_rules);
        input.value = "";
        feedback.textContent = "Guardrail saved.";
      } catch (error) { feedback.textContent = error.message; }
      finally { submit.disabled = false; }
    } }, el("label", {}, "Describe your guardrail", input),
      el("div", { class: "gov-editor-actions" }, el("span", { class: "muted", text: "Include the service, condition, and any exceptions." }), submit), feedback);
    const editor = el("details", { class: "gov-editor card" }, el("summary", { text: "Create a guardrail" }), form);
    return { editor, list, input };
  }


  function resourceRows(s) {
    const rows = (s.service_checks || []).slice();
    if (s.volume_checks) {
      const inv = s.volume_checks;
      for (const v of inv.volumes) {
        for (const [rule, status] of [["Avoid gp2", v.gp2_rule], ["Require attachment", v.attachment_rule]]) {
          rows.push({ service: "EBS", account: v.account || inv.account, region: v.region || inv.region, resource: v.volume_id,
            rule, status, evidence: [v.source || inv.source, v.observed_at || inv.as_of, v.volume_type || "volume type unknown", v.state].filter(Boolean).join(" · ") });
        }
      }
    }
    return rows;
  }

  function resourcesView(rows) {
    const services = ["All services", ...new Set(rows.map(r => r.service).sort())];
    const service = el("select", { "aria-label": "Service", onchange: draw },
      services.map(text => el("option", { text, value: text })));
    service.value = services.includes(local.service) ? local.service : services[0];
    const statuses = ["Non-compliant", "Unknown", "Pass", "All"];
    const status = el("select", { "aria-label": "Result", onchange: draw },
      statuses.map(text => el("option", { text, value: text })));
    status.value = local.result;
    const search = el("input", { type: "search", placeholder: "Search resources or rules",
      "aria-label": "Search compliance results", oninput: draw });
    const count = el("p", { class: "muted", role: "status" });
    const results = el("div", { class: "tbl-wrap" });
    function draw() {
      local.service = service.value;
      local.result = status.value;
      const term = search.value.toLowerCase();
      const selected = rows.filter(r => (service.value === "All services" || r.service === service.value)
        && (status.value === "All" || r.status === status.value)
        && [r.resource, r.rule, r.account, r.region].join(" ").toLowerCase().includes(term));
      const unique = new Set(selected.map(r => [r.service, r.account, r.region, r.resource].join("|"))).size;
      count.textContent = unique + " resources · " + selected.length + " checks";
      results.replaceChildren();
      if (!selected.length) {
        results.appendChild(el("p", { class: "gov-empty", text: "No checks match these filters." }));
        return;
      }
      results.appendChild(el("table", { class: "tbl gov-table" },
        el("thead", {}, el("tr", {}, ["Resource", "Guardrail", "Result", "Evidence"].map(text => el("th", { text })))),
        el("tbody", {}, selected.map(r => el("tr", {},
          el("td", { "data-label": "Resource" }, el("strong", { text: r.resource }),
            el("span", { class: "gov-resource-meta", text: r.service + " · " + r.region }),
            el("span", { class: "gov-resource-meta", text: r.account })),
          el("td", { "data-label": "Guardrail", text: r.rule }),
          el("td", { "data-label": "Result" }, pill(r.status === "Non-compliant" ? "gov_open" : r.status === "Unknown" ? "warning" : "on_track", r.status)),
          el("td", { "data-label": "Evidence" }, el("details", {}, el("summary", { text: "View evidence" }), el("p", { text: r.evidence }))))))));
    }
    draw();
    return el("div", { class: "card gov-results" },
      el("div", { class: "gov-filterbar" }, el("label", {}, "Service", service), el("label", {}, "Result", status), search),
      el("div", { class: "gov-results-count" }, count), results);
  }

  async function render() {
    const page = document.getElementById("governPage");
    page.replaceChildren(el("p", { class: "thinking", text: "Loading governance…" }));
    let s;
    try { s = await U().api("/api/govern"); }
    catch (e) { page.replaceChildren(el("div", { class: "notice error", text: e.message })); return; }
    page.replaceChildren();
    local.readOnly = s.workflow_read_only === true;
    const rows = resourceRows(s);
    const panels = {};
    const buttons = {};
    function selectTab(key) {
      local.tab = key;
      for (const name of Object.keys(panels)) {
        panels[name].hidden = name !== key;
        buttons[name].classList.toggle("on", name === key);
        buttons[name].setAttribute("aria-selected", String(name === key));
      }
    }
    const savedHeading = el("h3", { text: "Workspace guardrails" });
    const savedMetric = U().kpi("Saved guardrails", String((s.authored_rules || []).length), "Workspace policies");
    const authored = ruleEditor(s.authored_rules || [], rules => {
      s.authored_rules = rules;
      savedHeading.textContent = "Workspace guardrails (" + rules.length + ")";
      savedMetric.querySelector(".kpi-value").textContent = String(rules.length);
      selectTab("policies");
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
    const uniqueCount = status => new Set(rows.filter(r => r.status === status)
      .map(r => [r.service, r.account, r.region, r.resource].join("|"))).size;
    page.appendChild(el("div", { class: "gov-overview", "aria-label": "Governance status" },
      U().kpi("Non-compliant resources", String(uniqueCount("Non-compliant")), "Built-in checks", "up"),
      U().kpi("Resources with unknown checks", String(uniqueCount("Unknown")), "Evidence needed"),
      savedMetric));
    const tabs = [["resources", "Resources"], ["policies", "Policies"],
      ["violations", "Violations (" + s.violations.length + ")"], ["guardrails", "Guardrail drafts (" + s.guardrails.length + ")"],
      ["catalogue", "Catalogue rules"]];
    const nav = el("div", { class: "gov-tabs", role: "tablist", "aria-label": "Governance views" });
    for (const [key, label] of tabs) {
      buttons[key] = el("button", { type: "button", role: "tab", id: "gov-tab-" + key, "aria-controls": "gov-panel-" + key,
        text: label, onclick: () => selectTab(key) });
      panels[key] = el("div", { class: "gov-tab-panel stack", role: "tabpanel", id: "gov-panel-" + key,
        "aria-labelledby": "gov-tab-" + key });
      nav.appendChild(buttons[key]);
    }
    if (s.volume_checks && s.volume_checks.limitation) {
      const inv = s.volume_checks;
      panels.resources.appendChild(el("div", { class: "notice neutral", text: inv.limitation +
        (inv.truncated ? " Inventory coverage is incomplete; results may be missing." : "") }));
    }
    for (const volumeEvidenceNote of (s.window?.notes || []).filter(note => note.includes("could not be read"))) panels.resources.appendChild(el("div", { class: "notice", text: volumeEvidenceNote }));
    panels.resources.appendChild(resourcesView(rows));
    panels.policies.append(savedHeading, authored.list, el("h3", { text: "Built-in policies" }), ...(s.policies.length ? s.policies.map(policyRow) : [el("p", { class: "gov-empty", text: "None are set up yet. Use New guardrail to write one." })]));
    panels.violations.appendChild(el("p", { class: "muted",
      text: s.totals.open_count + " open policy violations · " + s.totals.excepted_count + " excepted · " + s.totals.spend_display + " affected spend" }));
    panels.violations.append(...s.violations.map(v => violationCard(v, {})));
    panels.guardrails.append(...s.guardrails.map(g => el("details", { class: "gov-draft", open: local.draft === g.id,
      ontoggle: e => { if (e.target.open) local.draft = g.id; } },
      el("summary", {}, el("span", { text: g.title }), pill("gr_" + g.status, g.status_label)), guardrailCard(g, {}))));
    if (!s.violations.length) panels.violations.appendChild(el("p", { class: "gov-empty", text: s.policies.length ? "No policy violations in this snapshot." : "Nothing was checked: no policies are set up yet." }));
    if (!s.guardrails.length) panels.guardrails.appendChild(el("p", { class: "gov-empty", text: "No guardrail drafts available." }));
    panels.catalogue.appendChild(el("p", { class: "muted", text: "Loading catalogue rules…" }));
    catalogueRules(panels.catalogue);
    page.append(nav, ...Object.values(panels));
    selectTab(panels[local.tab] ? local.tab : "resources");
    page.appendChild(el("details", { class: "gov-assistant panel" }, el("summary", { text: "Ask about governance" }), chatBox()));
    page.appendChild(el("details", { class: "calc panel gov-method" }, el("summary", { text: "Data sources and calculation" }),
      el("div", { class: "calc-body" }, el("p", { text: s.policy_origin || "Policies evaluated against the available data." }),
        el("dl", {}, Object.entries(s.method || {}).map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])))));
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
