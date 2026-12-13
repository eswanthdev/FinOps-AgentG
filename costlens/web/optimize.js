/* CostLens: Optimize page and its chat card. All data is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const local = { tab: "all", service: "all", open: new Set() };
  const TABS = [["all", "All"], ["plan_ready", "Plan ready"], ["conditional", "Conditional"], ["proposal", "Proposal only"],
                ["alternative", "Alternative"], ["needs_evidence", "Needs evidence"], ["dismissed", "Dismissed"], ["realised", "Realised"]];
  const MARKABLE = ["plan_ready", "conditional", "alternative"];
  const STARTERS = ["How can I reduce EC2 cost?", "Which accounts have the largest savings opportunities?", "How much have we saved so far?"];

  function el(...a) { return U().h(...a); }
  function pill(cls, text) { return el("span", { class: "status-pill st-" + cls, text }); }
  function list(items) { return el("ul", {}, items.map(t => el("li", { text: t }))); }
  function statusPill(s) { return pill("opt_" + s, s); }
  function effortText(e) { return e.replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase(); }

  async function refreshCount() {
    try {
      const s = v2.enabled === false ? await U().api("/api/optimize") : await loadView("overview");
      const count = s.version === 2 ? s.totals.recommendation_count : s.totals.counted_count;
      document.getElementById("optimizeCount").textContent = count ? String(count) : "";
    } catch (e) { /* ignore */ }
  }

  function totalsKpis(t) {
    return el("div", { class: "kpis" },
      U().kpi("Estimated, counted", t.counted_display, `${t.counted_count} findings a month, no overlaps`, "down"),
      U().kpi("Conditional, not counted", t.conditional_display, "Savings Plan covered"),
      U().kpi("Commitment proposal", t.proposal_display, "shown apart, never added"),
      U().kpi("Realised", t.realised_display, t.realised_sub));
  }

  function markForm(f) {
    const day = el("input", { type: "date", "aria-label": "Date implemented" });
    const note = el("input", { type: "text", maxlength: "500", placeholder: "Note (optional)", "aria-label": "Implementation note" });
    const err = el("div", { class: "notice error", hidden: true });
    const save = el("button", { class: "btn", type: "button", text: "Record as implemented" });
    save.addEventListener("click", async () => {
      err.hidden = true;
      try {
        await U().api(`/api/optimize/${f.id}/implemented`, { method: "POST", body: { implemented_on: day.value, note: note.value } });
        U().toast("Recorded. CostLens changed nothing in AWS.");
        local.tab = "realised"; render(); refreshCount();
      } catch (e) { err.textContent = e.message; err.hidden = false; }
    });
    return el("details", { class: "gov-exception opt-mark" }, el("summary", { text: "Record that this was done" }),
      el("p", { class: "muted", text: "Use this after a person has made the change. CostLens then measures what billing shows." }),
      el("div", { class: "gov-form opt-mark-form" }, day, note, save), err);
  }

  function realisedCard(r) {
    const undo = el("button", { class: "btn", type: "button", text: "Undo record", onclick: async () => {
      try { await U().api(`/api/optimize/${r.finding_id}/implemented`, { method: "DELETE", body: {} }); U().toast("Record removed"); render(); refreshCount(); }
      catch (e) { U().toast(e.message); }
    } });
    return el("div", { class: "card", "data-change": r.finding_id },
      el("div", { class: "card-head" }, el("div", {},
        el("div", { class: "card-title", text: r.title }),
        el("div", { class: "card-range", text: `${r.account} · implemented ${U().fmtDate(r.implemented_on)}${r.note ? " · " + r.note : ""}` }),
        el("div", { class: "pills" }, pill(r.state, r.state_label)))),
      el("div", { class: "kpis" },
        U().kpi("Estimated", r.estimate_display, "a month, before the change"),
        U().kpi("Realised, monthly rate", r.monthly_display, r.share_of_estimate ? `${r.share_of_estimate}% of the estimate` : "not measured"),
        U().kpi("Realised so far", r.realised_display, r.after_window ? `${r.after_window.days} days measured` : "not measured")),
      el("p", { class: "explain", text: r.reason }),
      r.split.length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
        el("thead", {}, el("tr", {}, ["Part of the change", "Amount", "Counted?"].map((x, i) => el("th", { class: i === 1 ? "num" : "", text: x })))),
        el("tbody", {}, r.split.map(x => el("tr", {}, el("td", { text: x.label }), el("td", { class: "num", text: x.value }), el("td", { text: x.counted ? "Yes" : "No" })))))) : null,
      el("div", { class: "gov-pad" },
        r.steps.length ? section("Calculation", el("p", { class: "muted", text: `Before ${U().fmtDate(r.baseline_window.start)} – ${U().fmtDate(r.baseline_window.end)} · after ${U().fmtDate(r.after_window.start)} – ${U().fmtDate(r.after_window.end)}` }), el("pre", { text: r.steps.join("\n") })) : null,
        section("Limitations", list(r.limitations))),
      el("div", { class: "card-foot" },
        r.before_query ? el("button", { class: "btn", type: "button", text: "Before in Visualize", onclick: () => U().openQuery(r.before_query, `Before: ${r.title}`) }) : null,
        r.after_query ? el("button", { class: "btn", type: "button", text: "After in Visualize", onclick: () => U().openQuery(r.after_query, `After: ${r.title}`) }) : null,
        undo));
  }

  function setStatus(f, status) {
    return async () => {
      try {
        await U().api("/api/optimize/" + f.id, { method: "POST", body: { status } });
        U().toast(status === "accepted" ? "Accepted for planning. Nothing was changed in AWS." : `Marked as ${status}`);
        render(); refreshCount();
      } catch (e) { U().toast(e.message); }
    };
  }

  function section(title, ...kids) { return el("div", { class: "opt-section" }, el("h4", { text: title }), kids); }

  function planBlock(p) {
    return section(p.kind === "commitment_proposal" ? "Proposal (review only)" : "Action plan (review only)",
      el("dl", {},
        el("dt", { text: "Owner" }), el("dd", { text: p.owner }),
        el("dt", { text: "Expected benefit" }), el("dd", { text: p.expected_benefit }),
        el("dt", { text: "Who runs it" }), el("dd", { text: p.execution })),
      el("h5", { text: "Prerequisites" }), list(p.prerequisites),
      el("h5", { text: "Validation" }), list(p.validation),
      el("h5", { text: "Rollback" }), list(p.rollback));
  }

  function detail(f) {
    const buttons = [];
    const readOnly=U().state.status && U().state.status.backend==="cloud";
    if (f.evidence_query) buttons.push(el("button", { class: "btn", type: "button", text: "Open evidence in Visualize",
      onclick: () => U().openQuery(f.evidence_query, `Evidence: ${f.title}, ${U().fmtDate(f.time_range.start)} – ${U().fmtDate(f.time_range.end)}`) }));
    const done = f.status === "implemented";
    if (!readOnly && !done && f.status !== "accepted" && f.action_plan) buttons.push(el("button", { class: "btn", type: "button", text: "Accept for planning", onclick: setStatus(f, "accepted") }));
    if (!readOnly && !done && f.status !== "dismissed") buttons.push(el("button", { class: "btn", type: "button", text: "Dismiss", onclick: setStatus(f, "dismissed") }));
    if (!readOnly && !done && f.status !== "open") buttons.push(el("button", { class: "btn", type: "button", text: "Reopen", onclick: setStatus(f, "open") }));
    return el("div", { class: "opt-detail", "data-detail": f.id },
      el("p", { class: "muted", text: `${f.change} · ${f.account} · ${f.region} · source: ${f.source} · effort: ${effortText(f.effort)}` }),
      f.overlaps.length && f.phase === "alternative" ? el("div", { class: "notice neutral", text: "This competes with another recommendation on the same resource. Only one can be done, so this one is not counted." }) : null,
      section("Evidence", el("dl", {}, f.evidence.map(e => [el("dt", { text: e.label }), el("dd", { text: e.value })])),
        el("p", { class: "muted", text: `Time range: ${U().fmtDate(f.time_range.start)} – ${U().fmtDate(f.time_range.end)}` })),
      section("Calculation", el("p", { class: "muted", text: f.calculation.formula }), el("pre", { text: f.calculation.steps.join("\n") })),
      section("Confidence: " + f.confidence, list(f.confidence_reasons)),
      f.risks.length ? section("Risks", list(f.risks)) : null,
      f.limitations.length ? section("Limitations", list(f.limitations)) : null,
      f.action_plan ? planBlock(f.action_plan) : section("Next step", el("p", { text: f.next_step })),
      el("p", { class: "muted", text: `Realised saving: ${f.realised.display}. ${f.realised.detail}` }),
      !readOnly && !done && f.status !== "dismissed" && MARKABLE.includes(f.phase) ? markForm(f) : null,
      el("div", { class: "card-foot" }, buttons));
  }

  function table(items) {
    const body = el("tbody", {});
    items.forEach(f => {
      const row = el("tr", { class: "clickable", "data-opportunity": f.id, tabindex: "0", "aria-expanded": String(local.open.has(f.id)) },
        el("td", {}, el("div", { class: "opt-title", text: f.title }), el("div", { class: "muted", text: f.account })),
        el("td", { text: f.owner, title: f.owner_source, "data-label": "Owner" }),
        el("td", { "data-label": "Phase" }, pill(f.phase, f.phase_label)),
        el("td", { "data-label": "Status" }, statusPill(f.status)),
        el("td", { class: "num", text: f.monthly_savings_display, "data-label": "Monthly estimate" }),
        el("td", { "data-label": "Confidence" }, pill("conf_" + f.confidence, f.confidence)));
      const open = el("tr", { hidden: !local.open.has(f.id) }, el("td", { colspan: "6" }, detail(f)));
      const toggle = () => {
        open.hidden = !open.hidden;
        row.setAttribute("aria-expanded", String(!open.hidden));
        if (open.hidden) local.open.delete(f.id); else local.open.add(f.id);
      };
      row.addEventListener("click", toggle);
      row.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
      body.append(row, open);
    });
    return el("div", { class: "tbl-wrap" }, el("table", { class: "tbl opt-table" },
      el("thead", {}, el("tr", {}, ["Opportunity", "Owner", "Phase", "Status", "Monthly estimate", "Confidence"].map((t, i) => el("th", { class: i === 4 ? "num" : "", text: t })))),
      body));
  }

  function chatBox() {
    const ta = el("textarea", { maxlength: "500", rows: "1", placeholder: "How can I reduce EC2 cost?", "aria-label": "Ask about savings" });
    const out = el("div", { class: "opt-answer" });
    const btn = el("button", { class: "btn primary", type: "button", text: "Ask" });
    const go = async text => {
      const q = (text || ta.value).trim();
      if (!q) return;
      btn.disabled = true; out.textContent = "";
      out.appendChild(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Checking the evidence…"));
      try {
        const r = await U().api("/api/ask", { method: "POST", body: { question: q } });
        out.textContent = "";
        if (r.kind === "optimize") {
          renderChat(out, r, { inPage: true });
          if (r.suggestions) out.appendChild(el("div", { class: "followups" }, r.suggestions.map(s => el("button", { class: "followup", type: "button", text: s, onclick: () => go(s) }))));
        } else {
          out.append(el("p", { class: "msg-text", text: "That is not a savings question, so it belongs in Visualize." }),
            el("button", { class: "btn", type: "button", text: "Ask in Visualize", onclick: () => U().ask(q) }));
        }
      } catch (e) { out.textContent = ""; out.appendChild(el("div", { class: "notice error", text: e.message })); }
      btn.disabled = false;
    };
    btn.addEventListener("click", () => go());
    ta.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); go(); } });
    return el("div", { class: "create-box opt-chat" }, el("h3", { text: "Ask the Cost Optimization Engineer" }),
      el("div", { class: "muted", text: "Answers use the same evidence as the list below. Nothing is changed." }),
      ta, el("div", { class: "create-row" }, btn, STARTERS.map(s => el("button", { class: "followup", type: "button", text: s, onclick: () => go(s) }))), out);
  }

  // ------------------------------------------------------------ v2: AWS-native + CostLens rules (cloud data lake)
  const v2 = { view: "overview", commit: "sp", source: "all", component: "all", open: new Set(), cache: new Map() };
  const CACHE_MS = 5 * 60 * 1000;

  function usd(n, digits) {
    if (n === null || n === undefined) return "—";
    const d = digits !== undefined ? digits : Math.abs(n) >= 1000 ? 0 : 2;
    return (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function pct(n) { return n === null || n === undefined ? "—" : `${(+n).toFixed(1)}%`; }
  // Rule sources come from an editable table: only official AWS https pages become links.
  function awsLink(url, text) {
    return typeof url === "string" && /^https:\/\/(docs\.aws\.amazon\.com|aws\.amazon\.com)\/[^\s]*$/.test(url)
      ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: text || url }) : (url ? String(url) : null);
  }
  const ENUMS = { COMPUTE_SP: "Compute Savings Plan", EC2_INSTANCE_SP: "EC2 Instance Savings Plan", SAGEMAKER_SP: "SageMaker Savings Plan",
                  ONE_YEAR: "1 year", THREE_YEARS: "3 years", NO_UPFRONT: "no upfront", PARTIAL_UPFRONT: "partial upfront", ALL_UPFRONT: "all upfront" };
  function human(v) { return ENUMS[v] || v || "—"; }
  function srcBadge(type) {
    return type === "aws_native" ? el("span", { class: "opt-src opt-src-aws", text: "AWS-native" }) : el("span", { class: "opt-src opt-src-rule", text: "CostLens rule" });
  }
  function level(kind, value) { return value ? el("span", { class: `opt-level opt-${kind}-${String(value).toLowerCase()}`, text: value }) : "—"; }
  function dl(pairs) { return el("dl", {}, pairs.filter(([, v]) => v !== null && v !== undefined && v !== "" && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => [el("dt", { text: k }), el("dd", {}, Array.isArray(v) ? (v.length > 1 ? list(v) : v[0]) : v)])); }

  async function loadView(name) {
    const hit = v2.cache.get(name);
    if (hit && Date.now() - hit.at < CACHE_MS) return hit.data;
    const data = await U().api("/api/optimize?view=" + encodeURIComponent(name));
    v2.cache.set(name, { at: Date.now(), data });
    return data;
  }
  function go(view) { v2.view = view; v2.source = "all"; v2.component = "all"; v2.open.clear(); render(); }

  function nav(s) {
    const select = el("select", { id: "opt-service-select", onchange: e => go(e.target.value) },
      v2.view === "commitments" ? el("option", { value: "commitments", disabled: true, text: "Choose a service" }) : null,
      el("option", { value: "overview", text: "All services" }),
      (s.tabs || []).map(t => el("option", {
        value: "service:" + t.key,
        text: t.recommendation_count ? `${t.label} (${t.recommendation_count})` : t.label,
      })));
    select.value = v2.view;
    return el("nav", { class: "opt-nav", "aria-label": "Optimize views" },
      el("div", { class: "opt-nav-service" },
        el("label", { for: "opt-service-select", text: "Services" }), select),
      el("button", { type: "button", class: "opt-nav-commitments" + (v2.view === "commitments" ? " on" : ""),
        "aria-pressed": String(v2.view === "commitments"), onclick: () => go("commitments") },
        el("span", { class: "opt-nav-commitments-title", text: "Commitments" }),
        el("span", { class: "opt-nav-commitments-sub", text: "Savings Plans & reservations" })));
  }

  function savingsCell(r) {
    if (r.monthly_savings_usd === null || r.monthly_savings_usd === undefined)
      return el("span", { class: "muted", text: r.current_monthly_cost_usd ? `not calculable · cost ${usd(r.current_monthly_cost_usd)}/mo` : "not calculable" });
    return el("span", { class: r.counted ? "" : "muted", text: usd(r.monthly_savings_usd) });
  }
  function countedText(r) {
    if (r.kind === "commitment") return "Commitment: shown in Commitments, never added to resource savings.";
    if (r.kind === "governance" || r.kind === "coverage") return "Not a savings item: a " + r.kind + " finding.";
    if (r.excluded_by_policy) return `Not counted: excluded by catalogue policy ${r.excluded_by_policy}.`;
    if (r.counted) return "Counted in the potential savings total.";
    if (r.alternative_to) return `Not counted: alternative to ${r.alternative_to} (AWS already recommends a change for this resource).`;
    if (r.monthly_savings_usd === null || r.monthly_savings_usd === undefined) return "Not counted: savings not calculable from connected evidence.";
    return "Not counted: a larger estimate for the same resource is counted instead.";
  }
  function plainBlock(pl) {
    if (!pl) return null;
    return el("div", { class: "opt-plain" }, dl([["What it looks at", pl.what], ["When it flags", pl.flag], ["Why it matters", pl.why], ["What to do", pl.next]]));
  }
  // ------------------------------------------------------------ recommendation investigations and outcomes
  async function loadReviews(service) {
    try { v2.reviews = await U().api("/api/recommendations/reviews?service=" + encodeURIComponent(service)); }
    catch (e) { v2.reviews = { service, reviews: {}, outcomes: {}, investigation_available: false, error: e.message }; }
  }
  function reviewOf(r) { return ((v2.reviews || {}).reviews || {})[r.id] || {}; }
  function setReview(r, part) {
    if (!v2.reviews) return;
    v2.reviews.reviews[r.id] = Object.assign({}, reviewOf(r), part);
  }
  function slug(text) { return String(text || "").toLowerCase().replace(/[^a-z0-9]+/g, "-"); }
  function reviewBadges(r) {
    const rv = reviewOf(r), out = [];
    if (rv.investigation && rv.investigation.verdict) out.push(el("span", { class: "opt-level opt-policy inv-" + slug(rv.investigation.verdict), text: "Agent: " + rv.investigation.verdict }));
    if (rv.outcome) out.push(el("span", { class: "opt-level opt-policy opt-outcome-" + rv.outcome.outcome, text: rv.outcome.label }));
    return out;
  }
  function investigationBlock(r) {
    if (!v2.reviews || v2.reviews.service !== r.service)
      return el("p", { class: "muted", text: "Open this service's tab to investigate this recommendation or record an outcome." });
    const box = el("div", { class: "inv-box" });
    const draw = () => {
      box.textContent = "";
      const rv = reviewOf(r), inv = rv.investigation, done = rv.outcome, info = v2.reviews || {};
      box.appendChild(el("h4", { text: "Investigation" }));
      if (inv) {
        box.appendChild(el("div", { class: "inv-head" },
          el("span", { class: "opt-level inv-" + slug(inv.verdict || "none"), text: inv.verdict || (inv.status === "ok" ? "Verdict not stated" : "Did not finish") }),
          inv.confidence ? el("span", { class: "muted", text: "confidence " + inv.confidence }) : null,
          el("span", { class: "muted", text: `${U().fmtTs(inv.created_at)}${inv.model ? " · " + inv.model : ""}${inv.user_id ? " · by " + inv.user_id : ""}` })));
        box.appendChild(el("div", { class: "inv-answer", text: inv.answer }));
        if ((inv.trace || []).length) box.appendChild(el("details", { class: "muted" }, el("summary", { text: `Evidence the agent used (${inv.trace.length} tool calls)` }),
          list(inv.trace.map(t => `${t.tool} · ${t.status}${t.input ? " · " + t.input : ""}`))));
      } else {
        box.appendChild(el("p", { class: "muted", text: "Not investigated yet. The agent reads this recommendation and its rule, the resource's daily and hourly billing, and comparable resources in the account, then states a verdict and what the owner should check. Read-only; every amount in the answer is checked against tool results." }));
      }
      const actions = el("div", { class: "inv-actions" });
      if (info.investigation_available) {
        const btn = el("button", { class: "btn", type: "button", text: inv ? "Re-run investigation" : "Investigate with agent" });
        btn.addEventListener("click", async () => {
          btn.disabled = true; btn.textContent = "Investigating… (up to 2 minutes)";
          try {
            const res = await U().api("/api/recommendations/investigate", { method: "POST", body: { recommendation_id: r.id } });
            setReview(r, { investigation: res });
            if (res.status !== "ok") U().toast(res.note || "The investigation did not finish.");
            refreshBadges(r);
          } catch (e) { U().toast(e.message); }
          draw();
        });
        actions.appendChild(btn);
      } else if (info.error) {
        actions.appendChild(el("span", { class: "muted", text: "Investigations unavailable: " + info.error }));
      }
      box.appendChild(actions);
      const select = el("select", { "aria-label": "Outcome" }, el("option", { value: "", text: "No outcome recorded" }),
        Object.entries(info.outcomes || {}).map(([k, label]) => el("option", { value: k, text: label })));
      select.value = done ? done.outcome : "";
      const note = el("textarea", { rows: "2", maxlength: "1000", "aria-label": "Outcome note", placeholder: "Note: why, owner, ticket…" });
      note.value = done ? done.note : "";
      const save = el("button", { class: "btn", type: "button", text: "Save outcome" });
      save.addEventListener("click", async () => {
        save.disabled = true;
        try {
          const res = await U().api("/api/recommendations/outcome", { method: "POST", body: { recommendation_id: r.id, outcome: select.value || null,
            note: note.value, service: r.service, investigation_id: inv && inv.id ? inv.id : null } });
          setReview(r, { outcome: res.outcome });
          U().toast(res.outcome ? "Outcome saved" : "Outcome cleared");
          refreshBadges(r);
        } catch (e) { U().toast(e.message); }
        draw();
      });
      box.appendChild(el("div", { class: "inv-outcome" }, el("label", { class: "muted", text: "Review outcome (recorded in CostLens only; nothing changes in AWS)" }),
        select, note, el("div", { class: "inv-actions" }, save,
          done ? el("span", { class: "muted", text: `Recorded by ${done.user_id} · ${U().fmtTs(done.updated_at)}` }) : null)));
    };
    draw();
    return box;
  }
  function refreshBadges(r) {
    document.querySelectorAll(`#view-optimize .opt-row[data-rec="${CSS.escape(r.id)}"] .opt-review`).forEach(span => {
      span.textContent = ""; reviewBadges(r).forEach(b => span.appendChild(b));
    });
  }

  function recDetail(r) {
    return el("div", { class: "opt-detail opt-section" }, investigationBlock(r), r.plain ? el("h4", { text: "How this rule works" }) : null, plainBlock(r.plain),
      r.plain ? el("h4", { text: "This finding" }) : null, dl([
      ["recommendationSource", r.recommendation_source],
      ["Rule source", awsLink(r.rule_source_url)],
      ["evidenceSource", r.evidence_source],
      [r.plain ? "Why it was flagged" : "Logic", r.logic],
      ["Technical test", r.technical_test],
      ["Affected resource", r.resource_arn || r.resource_id],
      ["Resource type", r.resource_type],
      ["Component", r.component],
      ["Evidence class", r.classification ? ({ INVESTIGATE: "Investigate: billing shows the pattern; confirm in the account before acting.",
        POSSIBLY_UNUSED: "Possibly unused: billed with no traffic, and traffic records exist for this resource.",
        PARTIAL_EVIDENCE: "Partial evidence: a required field or a reliable join is unavailable, so the test uses incomplete or account-level data.",
        SCENARIO_ONLY: "Scenario only: a design alternative; any modelled savings are shown in the logic and never counted.",
        FULL: "Full: a resource-level Compute Optimizer finding and recommendation, joined to billing.",
        COST_SIGNAL: "Cost signal: billing confirms the cost behaviour but not the configuration.",
        PERFORMANCE_RISK: "Performance risk: underprovisioned or elevated performance risk; not a saving.",
        AVAILABILITY_RISK: "Availability risk: a governance finding; savings are zero.",
        STOPPED_OR_NONRUNNING_SIGNAL: "Stopped or not running: persistent charges without instance hours; billing cannot prove the state.",
        AGE_IN_BILLING_DATA: "Age in billing data: how long billing shows the resource; not proof that it is safe to delete.",
        COMMITMENT_SCENARIO: "Commitment scenario: stable usage to review for a commitment; pricing is not modelled.",
        NEW_COST_DRIVER: "New cost driver: a newly billed resource; not classified as waste.",
        ARCHITECTURE_REVIEW: "Architecture review: needs a design and disaster-recovery review before any change.",
        COST_AND_TECHNICAL_DEBT: "Cost and technical debt: cost caused by outdated engine versions." }[r.classification] || r.classification) : null],
      ["Account / region", `${r.account || "—"} · ${r.region || "—"}`],
      ["Current", r.current], ["Recommended", r.recommended],
      ["Current monthly cost", r.current_monthly_cost_usd !== undefined && r.current_monthly_cost_usd !== null ? usd(r.current_monthly_cost_usd) : null],
      ["Potential monthly savings", r.monthly_savings_usd === null || r.monthly_savings_usd === undefined ? "not calculable" : usd(r.monthly_savings_usd)],
      ["Savings basis", r.savings_note],
      ["Confidence", `${r.confidence || "—"}${r.confidence_reason ? " · " + r.confidence_reason : ""}`],
      ["Risk / effort", `${r.risk || "—"} / ${r.effort || "—"}`],
      ["Restart needed / rollback", r.restart_needed !== undefined && r.restart_needed !== null ? `${r.restart_needed} / ${r.rollback_possible}` : null],
      ["Counting", countedText(r)],
      ["Policy", (r.policy || []).length ? r.policy.map(x => `${x.label} (${x.rule_id}): ${x.text}`) : null],
      ["Overlaps", r.overlaps && r.overlaps.length ? r.overlaps : null],
      ["Last evaluated", r.last_evaluated ? U().fmtDate(r.last_evaluated) : null],
      ["Recommendation ID", r.id]]));
  }
  function recTable(items, showService) {
    const body = el("tbody");
    items.forEach(r => {
      const isOpen = v2.open.has(r.id);
      const row = el("tr", { class: "opt-row" + (isOpen ? " open" : ""), tabindex: "0", "aria-expanded": String(isOpen), dataset: { rec: r.id } },
        el("td", { "data-label": "Recommendation" }, el("div", { class: "opt-title" }, r.title, r.classification ? el("span", { class: "opt-level opt-conf-medium opt-policy", text: r.classification.replace(/_/g, " ").toLowerCase() }) : null,
          ...(r.policy || []).map(x => el("span", { class: "opt-level opt-risk-medium opt-policy", text: x.label })), el("span", { class: "opt-review" }, reviewBadges(r))),
          el("div", { class: "muted", text: `${showService ? (r.service || "").toUpperCase() + " · " : ""}${r.component ? r.component + " · " : ""}${r.resource_id || ""} · ${r.account || ""}${r.region ? " · " + r.region : ""}` })),
        el("td", { "data-label": "Source" }, srcBadge(r.source_type)),
        el("td", { class: "num", "data-label": "Monthly savings" }, savingsCell(r)),
        el("td", { "data-label": "Confidence" }, level("conf", r.confidence)),
        el("td", { "data-label": "Risk / effort" }, level("risk", r.risk), el("span", { class: "muted", text: " / " + (r.effort || "—") })));
      const open = el("tr", { class: "opt-open", hidden: !isOpen }, el("td", { colspan: "5" }, isOpen ? recDetail(r) : null));
      const toggle = () => {
        if (v2.open.has(r.id)) { v2.open.delete(r.id); open.hidden = true; row.classList.remove("open"); row.setAttribute("aria-expanded", "false"); }
        else { v2.open.add(r.id); open.firstChild.textContent = ""; open.firstChild.appendChild(recDetail(r)); open.hidden = false; row.classList.add("open"); row.setAttribute("aria-expanded", "true"); }
      };
      row.addEventListener("click", toggle);
      row.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
      body.append(row, open);
    });
    return el("div", { class: "tbl-wrap opt-rec-list" }, el("table", { class: "tbl opt-table opt-v2-recs" },
      el("thead", {}, el("tr", {}, ["Recommendation", "Source", "Monthly savings", "Confidence", "Risk / effort"].map((t, i) => el("th", { class: i === 2 ? "num" : "", text: t })))),
      body));
  }

  function overview(s) {
    const t = s.totals, c = t.commitments;
    const rows = s.services || [];
    const svcBody = el("tbody", {}, rows.map(r => {
      const tab = (s.tabs || []).some(x => x.key === r.key);
      const unit = r.resource_unit ? " " + r.resource_unit : "";
      return el("tr", { class: tab ? "opt-row" : "", tabindex: tab ? "0" : null, onclick: tab ? () => go("service:" + r.key) : null,
                        onkeydown: tab ? e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go("service:" + r.key); } } : null },
        el("td", { "data-label": "Service" }, el("div", { class: "opt-title", text: r.label }), r.has_logic ? null : el("div", { class: "muted",
          text: r.catalogue_rules ? `${r.catalogue_rules} rules in the table; no check can measure them with connected data` : "No AWS recommendation feed or CostLens rule connected" })),
        el("td", { class: "num", "data-label": "Monthly cost", text: usd(r.monthly_cost_usd) }),
        el("td", { class: "num", "data-label": "Resources evaluated", text: r.has_logic ? `${(r.resources_evaluated || 0).toLocaleString()} of ${(r.resources_total || 0).toLocaleString()}${unit}` : "—" }),
        el("td", { class: "num", "data-label": "Recommendations", text: r.has_logic ? String(r.recommendation_count) : "—" }),
        el("td", { class: "num", "data-label": "Potential monthly savings", text: r.has_logic ? usd(r.potential_monthly_savings_usd) : "—" }),
        el("td", { class: "num", "data-label": "Optimization coverage", text: r.coverage_pct === null || r.coverage_pct === undefined ? "—" : pct(r.coverage_pct) }),
        el("td", { "data-label": "Last evaluated", text: r.last_evaluated ? U().fmtDate(r.last_evaluated) : "—" }));
    }));
    return [
      el("div", { class: "card opt-totals" },
        el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Optimization overview" }),
          el("div", { class: "card-range", text: `CUR window ${U().fmtDate(s.window.start)} – ${U().fmtDate(s.window.end)} · generated ${U().fmtDate(s.generated)}` }))),
        el("div", { class: "kpis" },
          U().kpi("Potential monthly savings", usd(t.potential_monthly_savings_usd), "each resource counted once", "down"),
          U().kpi("Recommendations", String(t.recommendation_count), `${t.aws_native} AWS-native · ${t.costlens_rules} CostLens rules`),
          U().kpi("Best single Savings Plan", c ? usd(c.best_single_savings_plan_usd) : "—", "Cost Explorer, shown apart"),
          U().kpi("Reservations", c ? usd(c.reservations_usd) : "—", "Cost Explorer, shown apart"))),
      el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "All services" }),
          el("div", { class: "card-range", text: `${rows.length} services billed in CUR (monthly cost > $1). Select a service to see its recommendations.` }))),
        el("div", { class: "tbl-wrap" }, el("table", { class: "tbl opt-table opt-services" },
          el("thead", {}, el("tr", {}, ["Service", "Monthly cost", "Resources evaluated", "Recommendations", "Potential monthly savings", "Optimization coverage", "Last evaluated"]
            .map((x, i) => el("th", { class: i > 0 && i < 6 ? "num" : "", text: x })))), svcBody))),
      (s.top_recommendations || []).length ? el("div", { class: "card" },
        el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Largest counted recommendations" }))),
        recTable(s.top_recommendations, true)) : null,
      chatBox()];
  }

  function spView(c, ce) {
    const sp = c.savings_plans || {}, cur = sp.current;
    const opts = sp.purchase_options || [];
    const body = el("tbody");
    opts.forEach((o, i) => {
      const id = "sp-" + i, isOpen = v2.open.has(id);
      const row = el("tr", { class: "opt-row", tabindex: "0" },
        el("td", { text: human(o.plan_type) }), el("td", { text: `${human(o.term)} · ${human(o.payment_option)}` }),
        el("td", { class: "num", text: usd(o.hourly_commitment_usd, 3) + "/h" }), el("td", { class: "num", text: usd(o.estimated_monthly_savings_usd) }),
        el("td", { class: "num", text: pct(o.estimated_savings_pct) }), el("td", { class: "num", text: pct(o.estimated_roi_pct) }));
      const open = el("tr", { hidden: !isOpen }, el("td", { colspan: "6" }, el("div", { class: "opt-section" }, dl([
        ["recommendationSource", o.recommendation_source], ["evidenceSource", o.evidence_source], ["Logic", o.logic],
        ["Current on-demand spend", usd(o.current_on_demand_spend_usd)], ["Fetched", o.fetched ? U().fmtTs(o.fetched) : null]]),
        (o.details || []).length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
          el("thead", {}, el("tr", {}, ["Account", "Family / region", "Hourly", "Monthly savings", "Savings %", "Est. utilization"].map((x, j) => el("th", { class: j > 1 ? "num" : "", text: x })))),
          el("tbody", {}, o.details.slice(0, 25).map(d => el("tr", {}, el("td", { text: d.account_id || "—" }), el("td", { text: [d.instance_family, d.region].filter(Boolean).join(" · ") || "all" }),
            el("td", { class: "num", text: usd(d.hourly_commitment_usd, 3) }), el("td", { class: "num", text: usd(d.estimated_monthly_savings_usd) }),
            el("td", { class: "num", text: pct(d.estimated_savings_pct) }), el("td", { class: "num", text: pct(d.estimated_utilization_pct) })))))) : null)));
      row.addEventListener("click", () => { v2.open.has(id) ? v2.open.delete(id) : v2.open.add(id); open.hidden = !open.hidden; });
      body.append(row, open);
    });
    const policy = sp.policy;
    return [
      el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Current Savings Plans" }),
          el("div", { class: "card-range", text: "AWS Cost Explorer: GetSavingsPlansUtilization and GetSavingsPlansCoverage, last 30 days" }))),
        cur ? el("div", { class: "kpis" },
          U().kpi("Utilization", pct(cur.utilization_pct), `${usd(cur.used_usd)} used of ${usd(cur.commitment_usd)}`),
          U().kpi("Coverage", pct(cur.coverage_pct), `${usd(cur.covered_spend_usd)} covered · ${usd(cur.on_demand_spend_usd)} on demand`),
          U().kpi("Net savings", usd(cur.net_savings_usd), "vs on-demand", "down"),
          U().kpi("Unused commitment", usd(cur.unused_usd), "30 days")) : el("p", { class: "muted", text: "No Savings Plans utilization returned." })),
      el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "AWS purchase recommendations" }),
          el("div", { class: "card-range", text: "GetSavingsPlansPurchaseRecommendation. Options overlap: choose one plan per workload, never add them." }))),
        opts.length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl opt-table" },
          el("thead", {}, el("tr", {}, ["Plan type", "Term · payment", "Commitment", "Monthly savings", "Savings %", "ROI"].map((x, i) => el("th", { class: i > 1 ? "num" : "", text: x })))), body))
          : el("p", { class: "muted", text: "AWS returned no Savings Plans purchase recommendation." })),
      policy ? el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title" }, "Catalogue policy: 40/60 split ", srcBadge("costlens_rule")),
          el("div", { class: "card-range", text: policy.recommendation_source }))),
        el("div", { class: "opt-section opt-pad" }, dl([["Statement", policy.statement], ["Logic", policy.logic],
          ["AWS EC2 Instance SP", policy.aws_ec2_instance_sp_hourly_usd !== null && policy.aws_ec2_instance_sp_hourly_usd !== undefined ? usd(policy.aws_ec2_instance_sp_hourly_usd, 3) + "/h" : null],
          ["AWS Compute SP", policy.aws_compute_sp_hourly_usd !== null && policy.aws_compute_sp_hourly_usd !== undefined ? usd(policy.aws_compute_sp_hourly_usd, 3) + "/h" : null]]))) : null];
  }

  function riView(s) {
    const ri = (s.commitments || {}).reservations || {}, cur = ri.current;
    const services = ri.services || [];
    const body = el("tbody");
    services.forEach(r => {
      const id = "ri-" + r.service_key, isOpen = v2.open.has(id);
      const row = el("tr", { class: "opt-row", tabindex: "0" }, el("td", { text: r.service }),
        el("td", { class: "num", text: pct(r.coverage_pct) }), el("td", { class: "num", text: usd(r.on_demand_cost_usd) }),
        el("td", { class: "num", text: String(r.recommendation_count || 0) }), el("td", { class: "num", text: usd(r.estimated_monthly_savings_usd) }),
        el("td", { class: "num", text: pct(r.estimated_savings_pct) }));
      const open = el("tr", { hidden: !isOpen }, el("td", { colspan: "6" }, el("div", { class: "opt-section" },
        dl([["recommendationSource", r.recommendation_source], ["Coverage source", r.coverage_source], ["Fetched", r.fetched ? U().fmtTs(r.fetched) : null]]),
        (r.recommendations || []).length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
          el("thead", {}, el("tr", {}, ["Account", "Type", "Region", "Platform", "Qty", "Monthly savings", "Upfront", "Avg. utilization"].map((x, j) => el("th", { class: j > 3 ? "num" : "", text: x })))),
          el("tbody", {}, r.recommendations.map(d => el("tr", {}, el("td", { text: d.account_id || "—" }), el("td", { text: d.instance_type || "—" }), el("td", { text: d.region || "—" }),
            el("td", { text: d.platform || "—" }), el("td", { class: "num", text: d.quantity === null ? "—" : String(d.quantity) }),
            el("td", { class: "num", text: usd(d.estimated_monthly_savings_usd) }), el("td", { class: "num", text: usd(d.upfront_cost_usd) }),
            el("td", { class: "num", text: pct(d.average_utilization_pct) })))))) : el("p", { class: "muted", text: "No purchase recommendation from AWS." }))));
      row.addEventListener("click", () => { v2.open.has(id) ? v2.open.delete(id) : v2.open.add(id); open.hidden = !open.hidden; });
      body.append(row, open);
    });
    return [
      el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Current reservations" }),
          el("div", { class: "card-range", text: "AWS Cost Explorer: GetReservationUtilization, last 30 days" }))),
        cur && cur.purchased_hours ? el("div", { class: "kpis" }, U().kpi("Utilization", pct(cur.utilization_pct), `${(cur.purchased_hours || 0).toLocaleString()} purchased hours`),
          U().kpi("Unused hours", (cur.unused_hours || 0).toLocaleString(), "30 days"), U().kpi("Net savings", usd(cur.net_savings_usd), "vs on-demand", "down"))
          : el("p", { class: "muted opt-pad", text: "No active reservations returned by Cost Explorer." })),
      el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Coverage and AWS purchase recommendations by service" }),
          el("div", { class: "card-range", text: "Only services billed in CUR are queried. 1 year, no upfront, 30-day lookback." }))),
        services.length ? el("div", { class: "tbl-wrap" }, el("table", { class: "tbl opt-table" },
          el("thead", {}, el("tr", {}, ["Service", "Coverage", "On-demand cost", "Recommendations", "Monthly savings", "Savings %"].map((x, i) => el("th", { class: i ? "num" : "", text: x })))), body))
          : el("p", { class: "muted opt-pad", text: "No reservable services billed." })),
      (s.rules || []).length ? el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Catalogue rules on reservations" }))), recTable(s.rules)) : null];
  }

  function commitmentsView(s) {
    const c = s.commitments;
    if (!c) return [el("div", { class: "empty-pins" }, el("p", { text: "Cost Explorer commitment data is not available." }), (s.notes || []).length ? list(s.notes) : null)];
    const ce = c.cost_explorer || {};
    const sub = el("div", { class: "tabs", role: "tablist", "aria-label": "Commitment type" }, [["sp", "Savings Plans"], ["ri", "Reservations"]].map(([k, label]) =>
      el("button", { type: "button", role: "tab", class: v2.commit === k ? "on" : "", "aria-selected": String(v2.commit === k), text: label, onclick: () => { v2.commit = k; render(); } })));
    return [el("div", { class: "summary-row" }, sub),
      ...(v2.commit === "sp" ? spView(c, ce) : riView(s)),
      el("div", { class: "notice neutral", text: `Commitments come from AWS Cost Explorer and are never added to resource savings. CostLens buys nothing. ` +
        `Cost Explorer API calls this month: ${ce.calls_this_month ?? "?"} of ${ce.monthly_call_cap ?? "?"} (cap ${usd(ce.monthly_cap_usd)}), responses cached ${ce.cache_hours ?? "?"} h.` +
        (s.hub_commitment_options && s.hub_commitment_options.count ? ` Cost Optimization Hub also lists ${s.hub_commitment_options.count} commitment options (not shown separately).` : "") })];
  }

  function serviceView(s) {
    const r = s.service, items = s.recommendations || [];
    // The plain-English text is sent once per rule; attach it to each finding.
    items.forEach(x => { if (!x.plain && x.rule_id && s.rule_plain) x.plain = s.rule_plain[x.rule_id]; });
    const comps = r.components || [];
    const inComp = x => v2.component === "all" || x.component === v2.component;
    const shown = items.filter(x => (v2.source === "all" || x.source_type === v2.source) && inComp(x));
    const n = k => items.filter(x => x.source_type === k && inComp(x)).length;
    // EC2-Other groups several billed features (EBS, snapshots, public IPv4, NAT, data transfer, CPU credits).
    const compBar = comps.length ? el("div", { class: "gov-tabs opt-comp", role: "tablist", "aria-label": "Component" },
      [{ label: "All components", recommendation_count: r.recommendation_count, monthly_cost_usd: r.monthly_cost_usd, all: true }, ...comps].map(c => {
        const key = c.all ? "all" : c.label;
        return el("button", { type: "button", role: "tab", class: v2.component === key ? "on" : "", "aria-selected": String(v2.component === key),
            onclick: () => { v2.component = key; v2.open.clear(); render(); } },
          c.label, c.monthly_cost_usd ? el("span", { class: "muted", text: " " + usd(c.monthly_cost_usd) + "/mo" }) : null,
          el("span", { class: "count", text: String(c.recommendation_count || 0) }));
      })) : null;
    const unit = r.resource_unit ? " " + r.resource_unit : "";
    const filters = el("div", { class: "tabs", role: "tablist", "aria-label": "Recommendation source" },
      [["all", `All (${items.filter(inComp).length})`], ["aws_native", `AWS-native (${n("aws_native")})`], ["costlens_rule", `CostLens rules (${n("costlens_rule")})`]].map(([k, label]) =>
        el("button", { type: "button", role: "tab", class: v2.source === k ? "on" : "", "aria-selected": String(v2.source === k), text: label, onclick: () => { v2.source = k; v2.open.clear(); render(); } })));
    const thresholds = c => Object.entries(c.parameters || {}).map(([k, v]) => `${k} = ${Array.isArray(v) ? v.join(", ") : v}`).join(" · ");
    const link = awsLink;
    const ruleList = rs => el("ul", { class: "opt-rules" }, rs.map(c => el("li", {}, c.component ? el("span", { class: "opt-level opt-conf-medium", text: c.component }) : null, " ", el("code", { text: c.id }), " " + (c.title || c.action || ""),
      c.title && c.action ? el("div", { class: "muted", text: "Catalogue: " + c.action }) : null,
      c.plain ? el("div", { class: "opt-plain" }, el("div", { text: c.plain.what }), el("div", { text: c.plain.flag }),
        el("div", { class: "muted", text: "Why: " + c.plain.why }), el("div", { class: "muted", text: "What to do: " + c.plain.next })) : null,
      !c.test && c.condition ? el("div", { class: "muted", text: "Condition: " + c.condition }) : null,
      !c.test && c.savings_method ? el("div", { class: "muted", text: "Savings: " + c.savings_method }) : null,
      c.test ? el(c.plain ? "details" : "div", { class: "muted" }, c.plain ? [el("summary", { text: "Technical test" }), c.test] : "Test: " + c.test) : null,
      Object.keys(c.parameters || {}).length ? el("div", { class: "muted", text: "Thresholds: " + thresholds(c) }) : null,
      c.savings ? el("div", { class: "muted", text: "Savings: " + c.savings }) : null,
      c.exclusions ? el("div", { class: "muted", text: "Limits: " + c.exclusions }) : null,
      c.definition_notes ? el("div", { class: "muted", text: "Note: " + c.definition_notes }) : null,
      (c.references || []).length ? el("div", { class: "muted" }, "AWS reference: ", ...c.references.map(u => [awsLink(u), " "])) : null,
      c.source_url ? el("div", { class: "muted" }, "Source: ", link(c.source_url, c.source_title || c.source), c.basis ? " · " + c.basis : "") : null,
      c.reason ? el("div", { class: "muted", text: c.reason }) : null)));
    const src = s.rules_source || {};
    const rulesFrom = src.type === "dynamodb" ? `Rules from DynamoDB table ${src.table}${src.read_at ? ", read " + U().fmtTs(src.read_at) : ""}.`
      : "Rules bundled with the code (the DynamoDB rules table was not used).";
    return [
      el("div", { class: "card opt-totals" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: r.label }),
          el("div", { class: "card-range", text: `CUR window ${U().fmtDate(s.window.start)} – ${U().fmtDate(s.window.end)}${r.last_evaluated ? " · last evaluated " + U().fmtDate(r.last_evaluated) : ""}` }))),
        el("div", { class: "kpis" },
          U().kpi("Monthly cost", usd(r.monthly_cost_usd), `${r.accounts || 0} accounts`),
          U().kpi("Resources evaluated", `${(r.resources_evaluated || 0).toLocaleString()} of ${(r.resources_total || 0).toLocaleString()}${unit}`, r.coverage_pct === null || r.coverage_pct === undefined ? "coverage —" : `coverage ${pct(r.coverage_pct)}`),
          U().kpi("Recommendations", String(r.recommendation_count), `${items.filter(x => x.source_type === "aws_native").length} AWS-native · ${items.filter(x => x.source_type === "costlens_rule").length} rules`),
          U().kpi("Potential monthly savings", usd(r.potential_monthly_savings_usd), "each resource counted once", "down"))),
      compBar,
      items.length ? el("div", { class: "summary-row" }, filters) : null,
      items.length ? (shown.length ? recTable(shown) : el("div", { class: "empty-pins" }, el("p", { text: v2.component === "all" ? "No recommendations from this source." : "No optimization opportunities currently identified for this component." })))
        : el("div", { class: "empty-pins" }, el("p", { text: s.message || "No optimization opportunities currently identified." }),
            r.resources_evaluated ? null : el("p", { class: "muted", text: "No connected evidence evaluates these resources yet. The catalogue rules below list what each check would need." })),
      s.truncated ? el("div", { class: "notice neutral", text: `Showing the first ${items.length} of ${s.total_recommendations || items.length} recommendations, sorted by counted savings.` }) : null,
      el("details", { class: "calc panel" }, el("summary", { text: `CostLens rules evaluated for ${r.label} (${(s.rules_evaluated || []).length})` }),
        el("div", { class: "calc-body opt-section" }, el("p", { class: "muted", text: rulesFrom }),
          (s.rules_evaluated || []).length ? ruleList(s.rules_evaluated) : el("p", { class: "muted", text: "No enabled rule for this service has a CostLens check." }))),
      (s.rules_not_evaluated || []).length ? el("details", { class: "calc panel" }, el("summary", { text: `Catalogue rules not evaluated (${s.rules_not_evaluated.length})` }),
        el("div", { class: "calc-body opt-section" }, el("p", { class: "muted", text: "No CostLens check runs for these rules, so nothing is recommended for them. Checks run only on connected evidence (CUR, Storage Lens, Compute Optimizer exports, Cost Explorer, Price List); CloudWatch, Describe/List APIs and AWS Config in the member accounts are not connected." }),
          ruleList(s.rules_not_evaluated))) : null];
  }

  function renderV2(page, s) {
    page.appendChild(el("div", { class: "page-head" }, el("h2", { text: "Optimize" }),
      el("p", { class: "muted", text: "Two sources: AWS-native recommendations (Cost Optimization Hub, Compute Optimizer, Cost Explorer) and CostLens rules from the optimization catalogue, evaluated only on connected AWS evidence. Read-only: CostLens changes nothing in AWS." })));
    page.appendChild(nav(s));
    if ((s.notes || []).length) page.appendChild(el("details", { class: "notice neutral opt-notes" }, el("summary", { text: `Data notes (${s.notes.length})` }), list(s.notes)));
    const content = s.view === "commitments" ? commitmentsView(s) : s.view === "service" ? serviceView(s) : overview(s);
    page.appendChild(el("div", { class: "stack" }, content,
      el("details", { class: "calc panel" }, el("summary", { text: "Sources and method" }),
        el("div", { class: "calc-body" }, dl([...Object.entries(s.method || {}),
          ["CUR through", U().fmtDate((s.sources || {}).cur_through)], ["Cost Optimization Hub export", U().fmtDate((s.sources || {}).cost_optimization_hub)],
          ["Compute Optimizer export", U().fmtDate((s.sources || {}).compute_optimizer)], ["S3 Storage Lens export", U().fmtDate((s.sources || {}).storage_lens)]])))));
  }

  async function render() {
    const page = document.getElementById("optimizePage");
    page.textContent = "";
    page.appendChild(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Checking the evidence…"));
    let s;
    try { s = v2.enabled === false ? await U().api("/api/optimize?service="+encodeURIComponent(local.service)) : await loadView(v2.view); }
    catch (e) {
      if (v2.view !== "overview" && /view/i.test(e.message)) { v2.view = "overview"; return render(); }
      page.textContent = ""; page.appendChild(el("div", { class: "notice error", text: e.message })); return;
    }
    if (s.version === 2) {
      v2.enabled = true;
      if (s.view === "service" && s.service) await loadReviews(s.service.key);
      else if (s.view === "overview") v2.reviews = null;
      page.textContent = ""; renderV2(page, s); return;
    }
    if (v2.enabled === undefined) { v2.enabled = false; if (local.service !== "all") return render(); }
    page.textContent = "";
    page.appendChild(el("div", { class: "page-head" }, el("h2", { text: "Optimize" }),
      el("p", { class: "muted", text: s.validation_mode === "source_list" ? "Recommendations as reported by Cost Optimization Hub and Compute Optimizer, not re-validated against CUR. Read-only: CostLens changes nothing in AWS." : "Savings estimates checked against CUR. Read-only: CostLens changes nothing in AWS." })));
    if (s.state !== "ok") {
      page.appendChild(el("div", { class: "empty-pins" }, el("p", { text: s.reason }), el("p", { class: "muted", text: "Without evidence there are no findings and no savings numbers." })));
      return;
    }
    const t = s.totals;
    const services=el("div",{class:"opt-service-picker"},el("h3",{text:"Choose a service"}),
      el("div",{class:"tabs opt-service-tabs",role:"tablist","aria-label":"Services"},(s.available_services||[]).map(service=>
        el("button",{type:"button",role:"tab",class:local.service===service.key?"on":"","aria-selected":String(local.service===service.key),
          text:`${service.label} (${service.count})`,onclick:()=>{local.service=service.key;local.tab="all";local.open.clear();render();}}))));
    if (s.source_snapshot_as_of) page.appendChild(el("div",{class:"notice neutral",text:`Source data snapshot as of ${U().fmtTs(s.source_snapshot_as_of)}. Estimates are not realised savings; no AWS changes are made.`}));
    const inTab = f => local.tab === "all" ? f.status !== "dismissed" : local.tab === "dismissed" ? f.status === "dismissed" : f.phase === local.tab && f.status !== "dismissed";
    const counts = Object.fromEntries(TABS.map(([k]) => { const was = local.tab; local.tab = k; const n = s.opportunities.filter(inTab).length; local.tab = was; return [k, n]; }));
    const changes = s.verification.results;
    counts.realised = changes.length;
    const items = local.tab === "realised" ? [] : s.opportunities.filter(inTab);
    const tabs = el("div", { class: "tabs opt-tabs", role: "tablist", "aria-label":"Recommendation phases" }, TABS.map(([k, label]) =>
      el("button", { type: "button", class: local.tab === k ? "on" : "", role: "tab", "aria-selected": String(local.tab === k),
                     text: `${label} (${counts[k]})`, onclick: () => { local.tab = k; render(); } })));
    page.appendChild(el("div", { class: "stack" },
      services,
      chatBox(),
      el("div", { class: "card opt-totals" },
        el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Monthly savings estimate"+(local.service!=="all"?" · "+s.service_label:"") }),
          el("div", { class: "card-range", text: `Evidence window ${U().fmtDate(s.window.start)} – ${U().fmtDate(s.window.end)} · snapshot ${s.snapshot.execution_id}` }))),
        totalsKpis(t),
        el("div", { class: "notice neutral", text: `The sources add up to ${t.raw_display}. That is not a savings number: it includes ${t.alternative_display} of competing alternatives, ${t.unverified_display} without enough evidence, the conditional amount, and the unadjusted commitment.` })),
      s.snapshot.notes.length ? el("div", { class: "notice" }, list(s.snapshot.notes)) : null,
      el("div", { class: "summary-row" }, tabs),
      local.tab === "realised" ? [
        changes.length ? changes.map(realisedCard) : el("div", { class: "empty-pins" }, el("p", { text: "No change has been recorded yet." }), el("p", { class: "muted", text: s.workflow_read_only ? "Implementation recording is not connected for this cloud snapshot yet." : "Open a finding and record it after a person has made the change." })),
        el("details", { class: "calc panel" }, el("summary", { text: "How realised savings are measured" }),
          el("div", { class: "calc-body" }, el("dl", {}, Object.entries(s.verification.method).map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]))))]
        : items.length ? table(items) : el("div", { class: "empty-pins" }, el("p", { text: local.service!=="all" && !s.opportunities.length ? `No ${s.service_label} recommendations in this snapshot.` : "No recommendations match this phase." })),
      el("details", { class: "calc panel" }, el("summary", { text: "Data quality checks" }),
        el("div", { class: "calc-body" }, el("dl", {}, s.data_quality.map(c => [el("dt", { text: c.check }), el("dd", {}, pill(c.state === "ok" ? "on_track" : "acknowledged", c.state), " ", c.detail)])))),
      el("details", { class: "calc panel" }, el("summary", { text: "How savings are counted" }),
        el("div", { class: "calc-body" }, el("dl", {}, Object.entries(s.method).map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])))))
    );
  }

  // Chat card, used in the Visualize thread and in the Optimize page.
  function renderChat(body, resp, opts) {
    if (!(opts && opts.inPage)) body.appendChild(el("div", { class: "module-note", text: "Optimize" }));
    body.appendChild(el("p", { class: "msg-text", text: resp.message }));
    if (resp.state !== "ok" || !resp.opportunities.length) return;
    body.appendChild(el("div", { class: "card" },
      totalsKpis(resp.totals),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
        el("thead", {}, el("tr", {}, ["Top findings", "Phase", "Monthly estimate", "Confidence"].map((x, i) => el("th", { class: i === 2 ? "num" : "", text: x })))),
        el("tbody", {}, resp.opportunities.map(f => el("tr", {}, el("td", { text: f.title }), el("td", {}, pill(f.phase, f.phase_label)),
          el("td", { class: "num", text: f.monthly_savings_display }), el("td", {}, pill("conf_" + f.confidence, f.confidence))))))),
      opts && opts.inPage ? null : el("div", { class: "card-foot" }, el("button", { class: "btn", type: "button", text: `See all ${resp.total} in Optimize`, onclick: () => U().showView("optimize") }))));
  }

  window.CostLensOptimize = { render, renderChat, refreshCount };
})();
