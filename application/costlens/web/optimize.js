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
    if (azure()) return null;  // the savings agent reads AWS evidence; Azure questions go to Visualize for now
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
      el("div", { class: "muted", text: "Answers use the same evidence as this page. Nothing is changed." }),
      ta, el("div", { class: "create-row" }, btn, STARTERS.map(s => el("button", { class: "followup", type: "button", text: s, onclick: () => go(s) }))), out);
  }

  // ------------------------------------------------------------ v2: AWS-native + CostLens rules (cloud data lake)
  const v2 = { view: "overview", section: "", source: "all", component: "all", open: new Set(), cache: new Map(), cloud: "aws" };
  const CACHE_MS = 5 * 60 * 1000;
  // The Azure report is in the bill's currency (often INR) and says so; the AWS report is in USD.
  const CURRENCIES = { USD: ["$", "en-US"], INR: ["₹", "en-IN"], EUR: ["€", "en-IE"], GBP: ["£", "en-GB"], JPY: ["¥", "ja-JP"] };
  let unit = CURRENCIES.USD;
  const azure = () => v2.cloud === "azure";

  function usd(n, digits) {
    if (n === null || n === undefined) return "—";
    const d = digits !== undefined ? digits : Math.abs(n) >= 1000 ? 0 : 2;
    return (n < 0 ? "-" : "") + unit[0] + Math.abs(n).toLocaleString(unit[1], { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  // Azure Advisor links: only Microsoft documentation pages become links.
  function msLink(url, text) {
    return typeof url === "string" && /^https:\/\/(learn\.microsoft\.com|docs\.microsoft\.com|azure\.microsoft\.com|aka\.ms)\/[^\s]*$/.test(url)
      ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: text || url }) : null;
  }
  function pct(n) { return n === null || n === undefined ? "—" : `${(+n).toFixed(1)}%`; }
  // Rule sources come from an editable table: only official AWS https pages become links.
  function awsLink(url, text) {
    return typeof url === "string" && /^https:\/\/(docs\.aws\.amazon\.com|aws\.amazon\.com)\/[^\s]*$/.test(url)
      ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: text || url }) : (url ? String(url) : null);
  }
  function srcBadge(type) {
    if (type === "azure_native") return el("span", { class: "opt-src opt-src-aws", text: "Azure Advisor" });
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
  function go(view, component, section) { v2.view = view; v2.source = "all"; v2.component = component || "all"; v2.section = section || ""; v2.open.clear(); render(); }

  // The kinds of service, with the colours that What-if uses.
  const HUES = { compute: "--c1", storage: "--c2", ai: "--c3", databases: "--c4", network: "--c5", monitoring: "--c6", analytics: "--c7", security: "--c8", other: "--c-other" };
  const hue = id => `var(${HUES[id] || "--c-other"})`;
  function swatch(id) { const i = el("i", { class: "swatch" }); i.style.background = hue(id); return i; }
  const same = (a, key, component) => a.key === key && (a.component || "all") === component;
  // Where the reader is: the section, and the service in it.
  function here(s) {
    if (s.view === "section") return { section: s.section, row: null };
    if (s.view !== "service") return { section: null, row: null };
    const all = s.sections || [], of = x => x.services.find(r => same(r, s.service.key, v2.component)) || x.services.find(r => r.key === s.service.key && v2.component === "all");
    const section = all.find(x => x.id === v2.section && of(x)) || all.find(of) || null;
    return { section, row: section && section.services.find(r => same(r, s.service.key, v2.component)) || null };
  }

  function nav(s) {
    const at = here(s), on = at.section ? at.section.id : "";
    const pill = (text, active, run, dot) => el("button", { type: "button", class: "opt-pick" + (active ? " on" : ""), "aria-pressed": String(active), onclick: run }, dot || null, text);
    return el("nav", { class: "opt-nav", "aria-label": "Optimize views" },
      el("div", { class: "opt-picks", role: "group", "aria-label": "Kind of service" }, pill("All", s.view === "overview", () => go("overview")),
        (s.sections || []).map(x => pill(x.name, on === x.id, () => go("section:" + x.id), swatch(x.id)))),
      at.section ? el("div", { class: "opt-picks opt-inner", role: "group", "aria-label": "Service in " + at.section.name }, pill("All " + at.section.name.toLowerCase().replace(/^ai$/, "AI"), s.view === "section", () => go("section:" + at.section.id)),
        at.section.services.map(r => pill(r.name, at.row === r, () => go("service:" + r.key, r.component, at.section.id)))) : null);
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
    if (azure()) return el("p", { class: "muted", text: "Agent investigation of Azure recommendations comes later. Azure Advisor in the Azure portal has the full details." });
    if (!v2.reviews || v2.reviews.service !== r.service)
      return el("p", { class: "muted", text: "Open this service's tab to investigate this recommendation or record an outcome." });
    return window.CostLensInvestigation.block(r, { info: v2.reviews, review: () => reviewOf(r), set: part => setReview(r, part), changed: () => refreshBadges(r), slug });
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
      ["Learn more", msLink(r.learn_more, "Azure Advisor documentation")],
      ["Advisor impact", r.impact],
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
      [azure() ? "Subscription / location" : "Account / region", `${r.account || "—"} · ${r.region || "—"}`],
      ["Current", r.current], ["Recommended", r.recommended],
      ["Current monthly cost", r.current_monthly_cost_usd !== undefined && r.current_monthly_cost_usd !== null ? usd(r.current_monthly_cost_usd) : null],
      ["Potential monthly savings", r.monthly_savings_usd === null || r.monthly_savings_usd === undefined ? "not calculable" : usd(r.monthly_savings_usd)],
      ["Savings basis", r.savings_note],
      ["Confidence", azure() ? null : `${r.confidence || "—"}${r.confidence_reason ? " · " + r.confidence_reason : ""}`],
      ["Risk / effort", azure() ? null : `${r.risk || "—"} / ${r.effort || "—"}`],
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
          el("div", { class: "muted", text: `${showService && !r.component ? (r.service || "").toUpperCase() + " · " : ""}${r.component ? r.component + " · " : ""}${r.resource_id || ""} · ${r.account || ""}${r.region ? " · " + r.region : ""}` })),
        el("td", { "data-label": "Source" }, srcBadge(r.source_type)),
        el("td", { class: "num", "data-label": "Monthly savings" }, savingsCell(r)),
        azure() ? el("td", { "data-label": "Advisor impact" }, level("conf", r.impact)) : el("td", { "data-label": "Confidence" }, level("conf", r.confidence)),
        azure() ? el("td", { "data-label": "Updated", text: r.last_evaluated ? U().fmtDate(r.last_evaluated) : "—" })
          : el("td", { "data-label": "Risk / effort" }, level("risk", r.risk), el("span", { class: "muted", text: " / " + (r.effort || "—") })));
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
      el("thead", {}, el("tr", {}, (azure() ? ["Recommendation", "Source", "Monthly savings", "Advisor impact", "Updated"] : ["Recommendation", "Source", "Monthly savings", "Confidence", "Risk / effort"])
        .map((t, i) => el("th", { class: i === 2 ? "num" : "", text: t })))),
      body));
  }

  const money = n => n ? usd(n) : "";
  const FEW = 5;
  // The services of one section. Long sections start with the five that cost the most.
  function serviceRows(x, all) {
    const rows = x.services.map(r => el("button", { type: "button", class: "opt-service", onclick: () => go("service:" + r.key, r.component, x.id) },
      el("span", { class: "opt-service-name" }, el("b", { text: r.name }), r.checked ? null : el("small", { text: "No check for this yet" })),
      el("span", { class: "opt-service-cost", text: money(r.monthly_cost_usd) }),
      el("span", { class: "opt-service-recs", text: r.recommendation_count ? `${r.recommendation_count} recommendation${r.recommendation_count === 1 ? "" : "s"}` : "" }),
      el("strong", { text: r.potential_monthly_savings_usd ? "Save " + usd(r.potential_monthly_savings_usd) : "" })));
    if (all || rows.length <= FEW + 1) return rows;
    rows.slice(FEW).forEach(r => { r.hidden = true; });
    const more = el("button", { type: "button", class: "btn-ghost", text: `Show all ${rows.length}`, onclick: () => { rows.forEach(r => { r.hidden = false; }); more.remove(); } });
    return [...rows, more];
  }

  function overview(s) {
    const t = s.totals, c = t.commitments, sections = s.sections || [];
    const strip = el("div", { class: "opt-strip", "aria-hidden": "true" }, sections.filter(x => x.monthly_cost_usd > 0).map(x => { const i = el("i", { title: `${x.name}: ${usd(x.monthly_cost_usd)}` }); i.style.flexGrow = x.monthly_cost_usd; i.style.background = hue(x.id); return i; }));
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: "You could save" }), el("strong", { text: usd(t.potential_monthly_savings_usd) }), el("small", { text: `a month, from ${t.recommendation_count} recommendations` })),
        c ? el("div", {}, el("span", { text: azure() ? "With a savings plan" : "With one Savings Plan" }), el("b", { text: usd(c.best_single_savings_plan_usd) }), el("small", { text: "not in the total" })) : null,
        c ? el("div", {}, el("span", { text: "With reservations" }), el("b", { text: usd(c.reservations_usd) }), el("small", { text: "not in the total" })) : null),
      el("div", {}, strip, el("div", { class: "opt-sections" }, sections.map(x => el("section", { class: "opt-section-card", dataset: { section: x.id }, "aria-label": x.name },
        el("button", { type: "button", class: "opt-section-head", onclick: () => go("section:" + x.id) }, swatch(x.id), el("h3", { text: x.name }), el("span", { text: money(x.monthly_cost_usd) })),
        serviceRows(x)))),
        azure() ? U().how("What is counted here", `Cost is from the Azure cost export for the 30 days to ${U().fmtDate(s.window.end)}, in ${s.currency}. Services that cost less than one paisa are left out, unless there is a recommendation for them.`,
          "Recommendations are Azure Advisor's, with Advisor's estimate of the monthly saving. Each resource counts once, with its largest saving.",
          "Reservations and savings plans cover the same usage, so they are shown with the services they cover and never added to the total.")
        : U().how("What is counted here", `Cost is for the 30 days to ${U().fmtDate(s.window.end)}. Services that cost less than 1 cent are left out, unless there is a recommendation for them.`,
          "Each resource counts once, with its largest saving. Savings Plans and reservations cover the same servers, so they are never added to the total.",
          "AWS bills disks, public IP addresses and data transfer together as EC2-Other. Here each of them is under the kind of service it belongs to.")),
      (s.top_recommendations || []).length ? el("div", { class: "card" },
        el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Largest savings" }))),
        recTable(s.top_recommendations, true))
        : azure() && !t.recommendation_count ? el("div", { class: "empty-pins" }, el("p", { text: "Azure Advisor has no cost recommendation for these subscriptions right now." }),
            el("p", { class: "muted", text: s.sources && s.sources.azure_advisor ? `Advisor was read on ${U().fmtDate(s.sources.azure_advisor)}.` : "Azure Advisor has not been read yet; see the data notes above." })) : null,
      chatBox()];
  }

  function sectionView(s) {
    const x = s.section, items = s.recommendations || [];
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: `You could save in ${x.name}` }), el("strong", { text: usd(x.potential_monthly_savings_usd) }), el("small", { text: x.monthly_cost_usd ? `a month. ${usd(x.monthly_cost_usd)} was spent in the last 30 days` : "a month" }))),
      el("div", { class: "opt-sections one" }, el("section", { class: "opt-section-card", dataset: { section: x.id }, "aria-label": x.name }, serviceRows(x, true))),
      items.length ? el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Recommendations" }),
          s.total_recommendations > items.length ? el("div", { class: "card-range", text: `The ${items.length} largest of ${s.total_recommendations}` }) : null)), recTable(items, true))
        : el("div", { class: "empty-pins" }, el("p", { text: `Nothing to improve in ${x.name} right now.` })),
      chatBox()];
  }

  // One Azure service: its cost, whether Advisor checks it, and Advisor's recommendations. There are no CostLens rules for Azure yet.
  function azureServiceView(s) {
    const r = s.service, items = s.recommendations || [];
    return [
      el("div", { class: "card opt-totals" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: r.label }),
          el("div", { class: "card-range", text: `Cost export ${U().fmtDate(s.window.start)} – ${U().fmtDate(s.window.end)}${r.last_evaluated ? " · Advisor updated " + U().fmtDate(r.last_evaluated) : ""}` }))),
        el("div", { class: "kpis" },
          U().kpi("Monthly cost", usd(r.monthly_cost_usd), `${r.accounts || 0} subscription${r.accounts === 1 ? "" : "s"} · ${(r.resources_total || 0).toLocaleString("en-IN")} resources`),
          U().kpi("Checked by", r.has_logic ? "Advisor" : "None", r.has_logic ? "Azure Advisor has cost checks for this kind of resource" : "Azure Advisor has no cost check for this service"),
          U().kpi("Recommendations", String(r.recommendation_count), "from Azure Advisor"),
          U().kpi("Potential monthly savings", usd(r.potential_monthly_savings_usd), "each resource counted once", "down"))),
      items.length ? recTable(items) : el("div", { class: "empty-pins" }, el("p", { text: s.message || "No optimization opportunities currently identified." }),
        el("p", { class: "muted", text: r.has_logic ? "Azure Advisor checks this kind of resource and has nothing to suggest right now." : "Azure Advisor does not check this service for cost, and CostLens has no Azure rules yet." })),
      s.truncated ? el("div", { class: "notice neutral", text: `Showing the first ${items.length} of ${s.total_recommendations || items.length} recommendations, sorted by counted savings.` }) : null];
  }

  function serviceView(s) {
    if (azure()) return azureServiceView(s);
    const part = here(s).row && here(s).row.component ? here(s).row : null; // one part of EC2-Other, such as Disks
    const r = part ? Object.assign({}, s.service, { label: part.name, monthly_cost_usd: part.monthly_cost_usd, recommendation_count: part.recommendation_count, potential_monthly_savings_usd: part.potential_monthly_savings_usd }) : s.service;
    const items = (s.recommendations || []).filter(x => !part || (x.component || "Other EC2 features") === part.component);
    const about = c => !part || !c.component || c.component === part.component;
    const evaluated = (s.rules_evaluated || []).filter(about), missing = (s.rules_not_evaluated || []).filter(about);
    // The plain-English text is sent once per rule; attach it to each finding.
    items.forEach(x => { if (!x.plain && x.rule_id && s.rule_plain) x.plain = s.rule_plain[x.rule_id]; });
    const comps = r.components || [];
    const inComp = x => part || v2.component === "all" || x.component === v2.component;
    const shown = items.filter(x => (v2.source === "all" || x.source_type === v2.source) && inComp(x));
    const n = k => items.filter(x => x.source_type === k && inComp(x)).length;
    // EC2-Other groups several billed features (EBS, snapshots, public IPv4, NAT, data transfer, CPU credits).
    const compBar = comps.length && r.key !== "ec2_other" ? el("div", { class: "gov-tabs opt-comp", role: "tablist", "aria-label": "Component" },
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
          part ? null : U().kpi("Resources evaluated", `${(r.resources_evaluated || 0).toLocaleString()} of ${(r.resources_total || 0).toLocaleString()}${unit}`, r.coverage_pct === null || r.coverage_pct === undefined ? "coverage —" : `${pct(r.coverage_pct)} of those billed in 30 days`),
          U().kpi("Recommendations", String(r.recommendation_count), `${items.filter(x => x.source_type === "aws_native").length} AWS-native · ${items.filter(x => x.source_type === "costlens_rule").length} rules`),
          U().kpi("Potential monthly savings", usd(r.potential_monthly_savings_usd), "each resource counted once", "down"))),
      compBar,
      items.length ? el("div", { class: "summary-row" }, filters) : null,
      items.length ? (shown.length ? recTable(shown) : el("div", { class: "empty-pins" }, el("p", { text: v2.component === "all" ? "No recommendations from this source." : "No optimization opportunities currently identified for this component." })))
        : el("div", { class: "empty-pins" }, el("p", { text: s.message || "No optimization opportunities currently identified." }),
            r.resources_evaluated ? null : el("p", { class: "muted", text: "No connected evidence evaluates these resources yet. The catalogue rules below list what each check would need." })),
      s.truncated ? el("div", { class: "notice neutral", text: `Showing the first ${items.length} of ${s.total_recommendations || items.length} recommendations, sorted by counted savings.` }) : null,
      el("details", { class: "calc panel" }, el("summary", { text: `CostLens rules evaluated for ${r.label} (${evaluated.length})` }),
        el("div", { class: "calc-body opt-section" }, el("p", { class: "muted", text: rulesFrom }),
          evaluated.length ? ruleList(evaluated) : el("p", { class: "muted", text: "No enabled rule for this service has a CostLens check." }))),
      missing.length ? el("details", { class: "calc panel" }, el("summary", { text: `Catalogue rules not evaluated (${missing.length})` }),
        el("div", { class: "calc-body opt-section" }, el("p", { class: "muted", text: "No CostLens check runs for these rules, so nothing is recommended for them. Checks run only on connected evidence (CUR, Storage Lens, Compute Optimizer exports, Cost Explorer, Price List); CloudWatch, Describe/List APIs and AWS Config in the member accounts are not connected." }),
          ruleList(missing))) : null];
  }

  function renderV2(page, s) {
    page.appendChild(el("div", { class: "page-head" }, el("h2", { text: "Optimize" }),
      el("p", { class: "muted", text: `Where you can spend less. CostLens changes nothing in ${azure() ? "Azure" : "AWS"}.` })));
    page.appendChild(nav(s));
    if ((s.notes || []).length) page.appendChild(el("details", { class: "notice neutral opt-notes" }, el("summary", { text: `Data notes (${s.notes.length})` }), list(s.notes)));
    const content = s.view === "service" ? serviceView(s) : s.view === "section" ? sectionView(s) : overview(s);
    page.appendChild(el("div", { class: "stack" }, content,
      el("details", { class: "calc panel" }, el("summary", { text: "Sources and method" }),
        azure() ? el("div", { class: "calc-body" }, el("p", { class: "muted", text: "Recommendations come from Azure Advisor (cost category), next to cost from the Azure cost export." }), dl([...Object.entries(s.method || {}),
          ["Cost export through", U().fmtDate((s.sources || {}).cost_export_through)], ["Azure Advisor read", (s.sources || {}).azure_advisor ? U().fmtDate(s.sources.azure_advisor) : "not yet"]]))
        : el("div", { class: "calc-body" }, el("p", { class: "muted", text: "Recommendations come from AWS (Cost Optimization Hub, Compute Optimizer, Cost Explorer) and from CostLens rules, checked only against connected AWS evidence." }), dl([...Object.entries(s.method || {}),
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
      v2.cloud = s.cloud || "aws";
      unit = CURRENCIES[s.currency || "USD"] || [(s.currency || "USD") + " ", "en-US"];
      if (s.view === "service" && s.service && !azure()) await loadReviews(s.service.key);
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
