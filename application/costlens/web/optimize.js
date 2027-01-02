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
  // Every decision taken on a recommendation, service by service: owner, approval, done, confirmed and measured. Recurring clean-up rules are in Actions.
  function queueLink() {
    return el("div", { class: "opt-queue" },
      el("button", { type: "button", class: "btn small", text: "What-if", title: "What a change would save before you make it: stop, resize or move something and see the month",
        onclick: () => U().showView("whatif") }),
      el("button", { type: "button", class: "btn small", text: "Rules", title: "The rules CostLens checks, and their thresholds",
        onclick: () => U().showView("rules") }),
      el("button", { type: "button", class: "btn small", text: "Savings logbook", title: "What was decided on each recommendation, and what it saved",
        onclick: () => U().showView("decisions") }),
      el("button", { type: "button", class: "btn small", text: "AI recommendations", title: "What the AI bought through this cloud could save: in the AI providers workspace, with every other AI cost",
        onclick: () => window.CostLensWorkspaces.openAi(U().state.cloud, "optimize") }));
  }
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
  const v2 = { view: "overview", section: "", source: "all", component: "all", open: new Set(), cache: new Map(), mode: "service", group: "", app: "", idle: "", safe: new Map(), shown: new Map(), tags: null, cloud: "aws", host: null, scope: "", run: 0 };
  // host and scope: the AI providers workspace shows one cloud's AI recommendations on its own page (owner's decision, 2 January 2027).
  // There the views are asked with the prefix "ai/", and the server answers with the AI kind of service alone.
  const aiScope = () => v2.scope === "ai/";
  const APART = "\u0000";  // what belongs to no application: never the name of a business group
  const CACHE_MS = 5 * 60 * 1000;
  // The Azure report is in the bill's currency (often INR) and says so; the AWS report is in USD.
  const CURRENCIES = { USD: ["$", "en-US"], INR: ["₹", "en-IN"], EUR: ["€", "en-IE"], GBP: ["£", "en-GB"], JPY: ["¥", "ja-JP"] };
  let unit = CURRENCIES.USD;
  const azure = () => v2.cloud === "azure" || v2.cloud === "gcp";  // a cloud other than AWS: its report is in the bill's currency
  const gcp = () => v2.cloud === "gcp";
  // The words of the cloud other than AWS whose report is shown.
  const word = () => gcp() ? { cloud: "Google Cloud", advisor: "Google Recommender", sub: "project", subs: "projects", where: "Project / location", impact: "Google priority",
    docs: "Google Cloud documentation", export: "Cloud Billing export", read: "Google's recommendations" }
    : { cloud: "Azure", advisor: "Azure Advisor", sub: "subscription", subs: "subscriptions", where: "Subscription / location", impact: "Advisor impact",
      docs: "Azure Advisor documentation", export: "Azure cost export", read: "Azure Advisor" };

  function usd(n, digits) {
    if (n === null || n === undefined) return "—";
    const d = digits !== undefined ? digits : Math.abs(n) >= 1000 ? 0 : 2;
    return (n < 0 ? "-" : "") + unit[0] + Math.abs(n).toLocaleString(unit[1], { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  // Azure Advisor links: only Microsoft documentation pages become links.
  function msLink(url, text) {
    return typeof url === "string" && /^https:\/\/(learn\.microsoft\.com|docs\.microsoft\.com|azure\.microsoft\.com|aka\.ms|cloud\.google\.com)\/[^\s]*$/.test(url)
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
    if (type === "gcp_native") return el("span", { class: "opt-src opt-src-aws", text: "Google Recommender" });
    return type === "aws_native" ? el("span", { class: "opt-src opt-src-aws", text: "AWS-native" }) : el("span", { class: "opt-src opt-src-rule", text: "CostLens rule" });
  }
  function level(kind, value) { return value ? el("span", { class: `opt-level opt-${kind}-${String(value).toLowerCase()}`, text: value }) : "—"; }
  function dl(pairs) { return el("dl", {}, pairs.filter(([, v]) => v !== null && v !== undefined && v !== "" && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => [el("dt", { text: k }), el("dd", {}, Array.isArray(v) ? (v.length > 1 ? list(v) : v[0]) : v)])); }

  async function loadView(name, more) {
    const run = v2.run, ask = "view=" + encodeURIComponent(v2.scope + name) + Object.entries(more || {}).filter(([, v]) => v).map(([k, v]) => `&${k}=${encodeURIComponent(v)}`).join("");
    const hit = v2.cache.get(ask);
    if (hit && Date.now() - hit.at < CACHE_MS) return hit.data;
    const data = await U().api("/api/optimize?" + ask);
    if (run === v2.run) v2.cache.set(ask, { at: Date.now(), data });  // an answer for a page that was left is not kept
    return data;
  }
  function go(view, component, section) { v2.mode = "service"; v2.view = view; v2.source = "all"; v2.component = component || "all"; v2.section = section || ""; v2.open.clear(); render(); }
  // By application: the values of one business group. app is "" for the list, a name, or APART.
  function goApp(app, group) { v2.mode = "app"; v2.app = app || ""; if (group) remember(group); v2.open.clear(); render(); }
  // Idle resources: "" for every kind of service, or one section such as "storage".
  function goIdle(section) { v2.mode = "idle"; v2.idle = section || ""; v2.open.clear(); render(); }
  function remember(group) { v2.group = group; try { localStorage.setItem("costlens.optimize.group", group); } catch (e) { /* a private window: the choice lasts for this visit */ } }
  async function groups() {
    if (!v2.tags) v2.tags = (await U().api("/api/virtual-tags")).tags || [];
    let last = "";
    try { last = localStorage.getItem("costlens.optimize.group") || ""; } catch (e) { /* see remember */ }
    if (!v2.tags.some(t => t.key === v2.group)) v2.group = (v2.tags.find(t => t.key === last) || v2.tags[0] || { key: "" }).key;
    return v2.tags;
  }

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
  // Investigations and outcomes are kept per service. A list can hold several services, so all of them are read: a recommendation can be
  // investigated wherever it is shown.
  async function loadReviews(services) {
    const wanted = [...new Set(services)].filter(x => /^[a-z0-9_]{1,40}$/.test(x || "")).slice(0, 24);
    const all = { reviews: {}, outcomes: {}, investigation_available: false };
    await Promise.all(wanted.map(async service => {
      try {
        const found = await U().api("/api/recommendations/reviews?service=" + encodeURIComponent(service));
        Object.assign(all.reviews, found.reviews);
        Object.assign(all.outcomes, found.outcomes);
        all.investigation_available = all.investigation_available || Boolean(found.investigation_available);
      } catch (e) { all.error = e.message; }
    }));
    v2.reviews = all;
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
    const d = rv.decision;
    if (d) out.push(el("span", { class: "opt-level opt-policy opt-decision opt-decision-" + d.status, text: d.label + " · " + (window.CostLensDecisions ? window.CostLensDecisions.statusText(d.status) : d.status) }));
    return out;
  }
  function investigationBlock(r) {
    if (!v2.reviews) v2.reviews = { reviews: {}, outcomes: {}, investigation_available: false };
    return window.CostLensInvestigation.block(r, { cloud: v2.cloud, info: v2.reviews, review: () => reviewOf(r), set: part => setReview(r, part), changed: () => { refreshBadges(r); recheck(r); }, slug });
  }
  function refreshBadges(r) {
    document.querySelectorAll(`#view-optimize .opt-row[data-rec="${CSS.escape(r.id)}"] .opt-review`).forEach(span => {
      span.textContent = ""; reviewBadges(r).forEach(b => span.appendChild(b));
    });
  }

  // ------------------------------------------------------------ is it safe: go ahead, check first, or keep
  const SAFE_AT_ONCE = 36, SAFE_PER_CALL = 12;
  const cents = n => Math.round((n || 0) * 100);
  function safeText(v) {
    return [el("span", { class: "opt-safe opt-safe-" + v.verdict, text: v.label }), el("span", { class: "opt-safe-why", text: v.reason })];
  }
  function safeCell(r) {
    const v = v2.safe.get(r.id);
    return el("td", { class: "opt-safe-cell", "data-label": "Safe to do?", dataset: { safe: r.id } }, v ? safeText(v) : el("span", { class: "muted", text: r.kind && r.kind !== "resource" ? "" : "Checking…" }));
  }
  function safeBlock(r) {
    const v = v2.safe.get(r.id);
    if (!v) return null;
    return el("div", { class: "opt-safe-box" }, el("h4", {}, "Safe to do? ", el("span", { class: "opt-safe opt-safe-" + v.verdict, text: v.label })), el("p", { text: v.reason }),
      v.facts.length ? [el("h5", { text: "What the check found" }), list(v.facts)] : null,
      v.steps.length ? [el("h5", { text: "Before you do it" }), list(v.steps)] : null,
      v.unknown.length ? [el("h5", { text: "What could not be read" }), list(v.unknown)] : null,
      el("p", { class: "muted", text: v.by === "person" ? "This is what a person recorded for this recommendation." : v.by === "check"
        ? (gcp() ? "From Google's resource list, read within the last hour. Nothing was changed."
          : azure() ? "From Azure's resource list, Azure Monitor and the Activity Log, read within the last hour. Nothing was changed." : "From a read-only check in AWS, made a few minutes ago at most. Nothing was changed.")
        : `No check was made in ${azure() ? word().cloud : "AWS"}.` }));
  }
  function showSafe(id) {
    const v = v2.safe.get(id);
    document.querySelectorAll("#view-optimize [data-safe]").forEach(cell => { if (cell.dataset.safe === id) { cell.textContent = ""; (v ? safeText(v) : [el("span", { class: "muted", text: "Not checked" })]).forEach(x => cell.appendChild(x)); } });
    // A recommendation that is already open gets the answer too, also when it arrives or changes later.
    const r = v2.shown.get(id);
    document.querySelectorAll("#view-optimize tr.opt-row.open").forEach(row => {
      const detail = row.dataset.rec === id && r && row.nextElementSibling ? row.nextElementSibling.querySelector(".opt-detail") : null;
      if (!detail) return;
      const old = detail.querySelector(".opt-safe-box"), box = safeBlock(r);
      if (old) old.remove();
      if (box) detail.prepend(box);
    });
  }
  // Asks for the answers that are not here yet, twelve at a time, and fills the cells as they come. then() runs after each part.
  async function checkSafety(items, then) {
    const want = items.filter(r => (r.kind || "resource") === "resource" && !v2.safe.has(r.id)).slice(0, SAFE_AT_ONCE).map(r => r.id);
    const parts = [];
    for (let i = 0; i < want.length; i += SAFE_PER_CALL) parts.push(want.slice(i, i + SAFE_PER_CALL));
    await Promise.all(parts.map(async ids => {
      try {
        const found = (await U().api("/api/recommendations/safety", { method: "POST", body: { ids } })).verdicts || {};
        Object.entries(found).forEach(([id, v]) => v2.safe.set(id, v));
      } catch (e) { /* the cells say "Not checked" */ }
      ids.forEach(showSafe);
      if (then) then(false);
    }));
    items.forEach(r => { if (!v2.safe.has(r.id)) showSafe(r.id); });  // beyond the largest, or the check did not answer
    if (then) then(true);
  }
  // A person recorded a decision: it counts in the answer, so the answer is asked again.
  function recheck(r) { v2.safe.delete(r.id); checkSafety([r], v2.refill); }
  // What of the counted saving is safe now, and what needs a look first.
  function safeSplit(items) {
    const counted = items.filter(r => r.counted && (r.kind || "resource") === "resource"), sum = k => counted.filter(r => (v2.safe.get(r.id) || {}).verdict === k).reduce((n, r) => n + cents(r.monthly_savings_usd), 0) / 100;
    return { go: sum("go"), check: sum("check"), keep: sum("keep"), waiting: counted.filter(r => !v2.safe.has(r.id)).length, counted: counted.length };
  }
  function safeHero(items, total) {
    const where = azure() ? `checking in ${word().cloud}` : "checking in AWS";
    const go = el("b", { text: "…" }), goNote = el("small", { text: where }), check = el("b", { text: "…" }), checkNote = el("small", { text: where });
    const fill = done => {
      const x = safeSplit(items), checked = x.counted - x.waiting, part = total > items.length || x.waiting ? `, of the ${checked} largest` : "";
      if (!done && x.waiting === x.counted) return;
      go.textContent = checked ? usd(x.go) : "—"; check.textContent = checked ? usd(x.check) : "—";
      goNote.textContent = !done ? `so far, ${x.waiting} still being checked` : !checked ? "the check did not answer" : "by a live check or a person's word" + part;
      checkNote.textContent = !done ? "" : !checked ? "try again in a moment" : x.keep ? `and ${usd(x.keep)} is in use: keep it` : "ask the owner or look closer";
    };
    v2.refill = fill;
    return { blocks: [el("div", { class: "opt-safe-sum" }, el("span", { text: "Safe to do now" }), go, goNote), el("div", { class: "opt-safe-sum" }, el("span", { text: "Check first" }), check, checkNote)], fill };
  }

  function recDetail(r) {
    return el("div", { class: "opt-detail opt-section" }, safeBlock(r), investigationBlock(r), r.plain ? el("h4", { text: "How this rule works" }) : null, plainBlock(r.plain),
      r.plain ? el("h4", { text: "This finding" }) : null, dl([
      ["recommendationSource", r.recommendation_source],
      ["Rule source", awsLink(r.rule_source_url)],
      ["Learn more", msLink(r.learn_more, word().docs)],
      [word().impact, r.impact],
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
      [azure() ? word().where : "Account / region", `${r.account || "—"} · ${r.region || "—"}`],
      ["Current", r.current], ["Recommended", r.recommended],
      ["Current monthly cost", r.current_monthly_cost_usd !== undefined && r.current_monthly_cost_usd !== null ? usd(r.current_monthly_cost_usd) : null],
      ["Potential monthly savings", r.monthly_savings_usd === null || r.monthly_savings_usd === undefined ? "not calculable" : usd(r.monthly_savings_usd)],
      ["Savings basis", r.savings_note],
      ["Confidence", azure() && !r.confidence ? null : `${r.confidence || "—"}${r.confidence_reason ? " · " + r.confidence_reason : ""}`],
      ["Risk / effort", azure() && !r.risk ? null : `${r.risk || "—"} / ${r.effort || "—"}`],
      ["Restart needed / rollback", r.restart_needed !== undefined && r.restart_needed !== null ? `${r.restart_needed} / ${r.rollback_possible}` : null],
      ["Counting", countedText(r)],
      ["Policy", (r.policy || []).length ? r.policy.map(x => `${x.label} (${x.rule_id}): ${x.text}`) : null],
      ["Overlaps", r.overlaps && r.overlaps.length ? r.overlaps : null],
      ["Last evaluated", r.last_evaluated ? U().fmtDate(r.last_evaluated) : null],
      ["Recommendation ID", r.id]]));
  }
  function recTable(items, showService) {
    // The biggest saving first, whatever view the list came from (owner's decision, 29 December 2026)
    items = items.slice().sort((a, b) => (b.monthly_savings_usd || 0) - (a.monthly_savings_usd || 0) || (b.current_monthly_cost_usd || 0) - (a.current_monthly_cost_usd || 0));
    const body = el("tbody");
    items.forEach(r => {
      v2.shown.set(r.id, r);
      const isOpen = v2.open.has(r.id);
      const row = el("tr", { class: "opt-row" + (isOpen ? " open" : ""), tabindex: "0", "aria-expanded": String(isOpen), dataset: { rec: r.id } },
        el("td", { "data-label": "Recommendation" }, el("div", { class: "opt-title" }, r.title, r.classification ? el("span", { class: "opt-level opt-conf-medium opt-policy", text: r.classification.replace(/_/g, " ").toLowerCase() }) : null,
          ...(r.policy || []).map(x => el("span", { class: "opt-level opt-risk-medium opt-policy", text: x.label })), el("span", { class: "opt-review" }, reviewBadges(r))),
          el("div", { class: "muted", text: `${showService && !r.component ? (r.service || "").toUpperCase() + " · " : ""}${r.component ? r.component + " · " : ""}${r.resource_id || ""} · ${r.account || ""}${r.region ? " · " + r.region : ""}` })),
        el("td", { "data-label": "Source" }, srcBadge(r.source_type)),
        el("td", { class: "num", "data-label": "Monthly savings" }, savingsCell(r)),
        azure() ? el("td", { "data-label": "Rating" }, level("conf", r.impact || r.confidence)) : el("td", { "data-label": "Confidence" }, level("conf", r.confidence)),
        safeCell(r));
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
      el("thead", {}, el("tr", {}, (azure() ? ["Recommendation", "Source", "Monthly savings", "Rating", "Safe to do?"] : ["Recommendation", "Source", "Monthly savings", "Confidence", "Safe to do?"])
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
    const t = s.totals, c = t.commitments, sections = s.sections || [], top = s.top_recommendations || [], safe = safeHero(top, top.length);
    if (top.length) checkSafety(top, safe.fill);
    const strip = el("div", { class: "opt-strip", "aria-hidden": "true" }, sections.filter(x => x.monthly_cost_usd > 0).map(x => { const i = el("i", { title: `${x.name}: ${usd(x.monthly_cost_usd)}` }); i.style.flexGrow = x.monthly_cost_usd; i.style.background = hue(x.id); return i; }));
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: "You could save" }), el("strong", { text: usd(t.potential_monthly_savings_usd) }), el("small", { text: `a month, from ${t.recommendation_count} recommendations` })),
        top.length ? safe.blocks : null,
        c && !gcp() ? el("div", {}, el("span", { text: azure() ? "With a savings plan" : "With one Savings Plan" }), el("b", { text: usd(c.best_single_savings_plan_usd) }), el("small", { text: "not in the total" })) : null,
        c ? el("div", {}, el("span", { text: gcp() ? "With committed use discounts" : "With reservations" }), el("b", { text: usd(c.reservations_usd) }), el("small", { text: "not in the total" })) : null),
      el("div", {}, strip, el("div", { class: "opt-sections" }, sections.map(x => el("section", { class: "opt-section-card", dataset: { section: x.id }, "aria-label": x.name },
        el("button", { type: "button", class: "opt-section-head", onclick: () => go("section:" + x.id) }, swatch(x.id), el("h3", { text: x.name }), el("span", { text: money(x.monthly_cost_usd) })),
        serviceRows(x)))),
        gcp() ? U().how("What is counted here", `Cost is from the Cloud Billing export for the 30 days to ${U().fmtDate(s.window.end)}, in ${s.currency}, after sustained use and committed use discounts and before promotional and free-trial credits.`,
          "Recommendations are Google Recommender's, with Google's estimate of the saving, and CostLens's own checks: resources that cost money and do nothing, settings that cost more than needed, and VMs, nodes and databases that Cloud Monitoring shows almost idle. A check's saving is worked out from the resource's own cost in the 30 days, or left out when it cannot be. Each resource counts once, with its largest saving.",
          "Committed use discounts cover the same usage, so they are shown under Committed use discounts and never added to the total.")
        : azure() ? U().how("What is counted here", `Cost is from the Azure cost export for the 30 days to ${U().fmtDate(s.window.end)}, in ${s.currency}. Services that cost less than one paisa are left out, unless there is a recommendation for them.`,
          "Recommendations are Azure Advisor's, with Advisor's estimate of the monthly saving, and CostLens's own checks for resources that cost money and do nothing, saving their cost in the 30 days. Each resource counts once, with its largest saving.",
          "Reservations and savings plans cover the same usage, so they are shown with the services they cover and never added to the total.")
        : U().how("What is counted here", `Cost is for the 30 days to ${U().fmtDate(s.window.end)}. Services that cost less than 1 cent are left out, unless there is a recommendation for them.`,
          "Each resource counts once, with its largest saving. Savings Plans and reservations cover the same servers, so they are never added to the total.",
          "AWS bills disks, public IP addresses and data transfer together as EC2-Other. Here each of them is under the kind of service it belongs to.")),
      (s.top_recommendations || []).length ? el("div", { class: "card" },
        el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Largest savings" }))),
        recTable(s.top_recommendations, true))
        : azure() && !t.recommendation_count ? el("div", { class: "empty-pins" }, el("p", { text: `Neither ${word().advisor} nor CostLens's own checks found anything to save in these ${word().subs} right now.` }),
            el("p", { class: "muted", text: s.sources && (s.sources.azure_advisor || s.sources.google_recommender) ? `${word().read} ${gcp() ? "were" : "was"} read on ${U().fmtDate(s.sources.azure_advisor || s.sources.google_recommender)}.`
              : `${word().read} ${gcp() ? "have" : "has"} not been read yet; see the data notes above.` })) : null,
      aiScope() ? null : chatBox()];
  }

  function sectionView(s) {
    const x = s.section, items = s.recommendations || [];
    if (items.length) checkSafety(items);
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: `You could save in ${x.name}` }), el("strong", { text: usd(x.potential_monthly_savings_usd) }), el("small", { text: x.monthly_cost_usd ? `a month. ${usd(x.monthly_cost_usd)} was spent in the last 30 days` : "a month" }))),
      el("div", { class: "opt-sections one" }, el("section", { class: "opt-section-card", dataset: { section: x.id }, "aria-label": x.name }, serviceRows(x, true))),
      items.length ? el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Recommendations" }),
          s.total_recommendations > items.length ? el("div", { class: "card-range", text: `The ${items.length} largest of ${s.total_recommendations}` }) : null)), recTable(items, true))
        : el("div", { class: "empty-pins" }, el("p", { text: `Nothing to improve in ${x.name} right now.` })),
      aiScope() ? null : chatBox()];
  }

  // One Azure service: its cost, who checks it (Azure Advisor, CostLens's own checks), and what they found.
  function azureServiceView(s) {
    const r = s.service, items = s.recommendations || [];
    if (items.length) checkSafety(items);
    return [
      el("div", { class: "card opt-totals" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: r.label }),
          el("div", { class: "card-range", text: `Cost export ${U().fmtDate(s.window.start)} – ${U().fmtDate(s.window.end)}${r.last_evaluated ? ` · ${gcp() ? "Recommender" : "Advisor"} updated ` + U().fmtDate(r.last_evaluated) : ""}` }))),
        el("div", { class: "kpis" },
          U().kpi("Monthly cost", usd(r.monthly_cost_usd), `${r.accounts || 0} ${word().sub}${r.accounts === 1 ? "" : "s"} · ${(r.resources_total || 0).toLocaleString("en-IN")} resources`),
          U().kpi("Checked by", (r.checked_by || []).join(" and ") || "None", r.has_logic ? "cost checks for this kind of resource" : "no cost check for this service yet"),
          U().kpi("Recommendations", String(r.recommendation_count), `from ${word().advisor} and CostLens`),
          U().kpi("Potential monthly savings", usd(r.potential_monthly_savings_usd), "each resource counted once", "down"))),
      items.length ? recTable(items) : el("div", { class: "empty-pins" }, el("p", { text: s.message || "No optimization opportunities currently identified." }),
        el("p", { class: "muted", text: r.has_logic ? `${(r.checked_by || []).join(" and ")} check${(r.checked_by || []).length > 1 ? "" : "s"} this kind of resource and found nothing to save right now.` : `Neither ${word().advisor} nor CostLens checks this service for cost yet.` })),
      s.truncated ? el("div", { class: "notice neutral", text: `Showing the first ${items.length} of ${s.total_recommendations || items.length} recommendations, the biggest savings first.` }) : null];
  }

  // ------------------------------------------------------------ by application: the values of a business group
  const plural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
  function modeBar() {
    const pick = (text, mode, run) => el("button", { type: "button", class: "opt-pick" + (v2.mode === mode ? " on" : ""), "aria-pressed": String(v2.mode === mode), text, onclick: run });
    return el("div", { class: "opt-picks opt-mode", role: "group", "aria-label": "How to look at the savings" }, pick("By kind of service", "service", () => go("overview")), pick("By application", "app", () => goApp("")),
      pick("Idle resources", "idle", () => goIdle("")));
  }
  function noGroups() {
    return [el("div", { class: "empty-pins" }, el("p", { text: "There are no applications yet." }),
      el("p", { class: "muted", text: "An application here is a business group: the resources that belong together, whatever their tags say. Make one, and Optimize shows what each application could save." }),
      el("button", { class: "btn primary", type: "button", text: "Make business groups", onclick: () => U().showView("virtual") }))];
  }
  function groupPick(tags) {
    if (tags.length < 2) return null;
    const pick = el("select", { "aria-label": "Business group" }, tags.map(t => el("option", { value: t.key, text: t.key })));
    pick.value = v2.group;
    pick.addEventListener("change", () => goApp("", pick.value));
    return el("label", { class: "ctl opt-group" }, "Applications from the business group", pick);
  }
  function appNav(s) {
    const pill = (text, on, run) => el("button", { type: "button", class: "opt-pick" + (on ? " on" : ""), "aria-pressed": String(on), text, onclick: run });
    const names = s.names || (s.applications || []).map(a => a.name), apart = s.has_apart === undefined ? ((s.apart || {}).recommendation_count || 0) > 0 : s.has_apart;
    return el("nav", { class: "opt-nav", "aria-label": "Applications" }, el("div", { class: "opt-picks opt-inner", role: "group", "aria-label": "Application" },
      pill("All applications", !v2.app, () => goApp("")), names.map(n => pill(n, v2.app === n, () => goApp(n))), apart ? pill("In no application", v2.app === APART, () => goApp(APART)) : null));
  }
  function appRow(a, most) {
    const bar = el("i", { class: "opt-app-bar", "aria-hidden": "true" }), part = el("i");
    bar.style.width = `${Math.max(4, Math.round((a.monthly_cost_usd || 0) / (most || 1) * 100))}%`;
    part.style.width = `${a.monthly_cost_usd ? Math.min(100, Math.round(a.potential_monthly_savings_usd / a.monthly_cost_usd * 100)) : 0}%`;
    bar.appendChild(part);
    return el("button", { type: "button", class: "opt-service opt-app", dataset: { app: a.name }, onclick: () => goApp(a.name) },
      el("span", { class: "opt-service-name" }, el("b", { text: a.name }), a.rest ? el("small", { text: "in no business group yet" }) : null),
      el("span", { class: "opt-service-cost", text: money(a.monthly_cost_usd) }),
      el("span", { class: "opt-service-recs", text: a.recommendation_count ? `${plural(a.recommendation_count, "recommendation")} for ${plural(a.resources_with_recommendations, "resource")}` : "Nothing to improve right now" }),
      el("strong", { text: a.potential_monthly_savings_usd ? "Save " + usd(a.potential_monthly_savings_usd) : "" }), bar);
  }
  function appsView(s, tags) {
    const t = s.totals, apps = s.applications || [], most = Math.max(0, ...apps.map(a => a.monthly_cost_usd || 0)), apart = s.apart || {};
    const named = apps.filter(a => !a.rest), saving = named.filter(a => a.potential_monthly_savings_usd > 0), best = saving.length > 1 ? saving[0] : null;  // with one application there is nothing to compare
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: "You could save" }), el("strong", { text: usd(t.potential_monthly_savings_usd) }), el("small", { text: `a month, across ${plural(named.length, "application")}` })),
        best ? el("div", {}, el("span", { text: "Most to save" }), el("b", { text: best.name }), el("small", { text: usd(best.potential_monthly_savings_usd) + " a month" })) : null),
      groupPick(tags),
      el("div", { class: "opt-sections one" }, el("section", { class: "opt-section-card", "aria-label": "Applications" }, apps.map(a => appRow(a, most)),
        apart.recommendation_count ? el("button", { type: "button", class: "opt-service opt-app", dataset: { app: "" }, onclick: () => goApp(APART) },
          el("span", { class: "opt-service-name" }, el("b", { text: "In no application" }), el("small", { text: `about ${azure() ? "a " + word().sub : "an account"} or a kind of usage` })),
          el("span", { class: "opt-service-cost", text: "" }), el("span", { class: "opt-service-recs", text: plural(apart.recommendation_count, "recommendation") }),
          el("strong", { text: apart.potential_monthly_savings_usd ? "Save " + usd(apart.potential_monthly_savings_usd) : "" })) : null)),
      U().how("How applications are formed", `An application is one value of the business group ${s.group}. A recommendation follows its resource: it belongs to the application its resource is billed in, over the 30 days to ${U().fmtDate(s.window.end)}.`,
        "The bar shows what the application cost. The dark part is what it could save.",
        `Anything that is in no business group yet is under ${s.rest}. A recommendation about a whole ${azure() ? word().sub : "account"} or a kind of usage has no resource, so it is in no application.`,
        s.left_out ? `${s.left_out} resources with the smallest savings were not placed, to keep this page fast.` : "Each recommendation is in one place, so the applications add up to the total.")];
  }
  function resourceList(s) {
    const rows = (s.resources || []).map(x => el("div", { class: "opt-res", dataset: { find: (x.name + " " + x.resource + " " + x.service).toLowerCase() } },
      el("span", { class: "opt-service-name" }, el("b", { text: x.name }), el("small", { text: x.service })), el("span", { class: "opt-service-cost", text: usd(x.monthly_cost_usd) }),
      el("strong", { text: x.potential_monthly_savings_usd ? "Save " + usd(x.potential_monthly_savings_usd) : x.recommendation_count ? plural(x.recommendation_count, "recommendation") : "" })));
    if (!rows.length) return null;
    let all = rows.length <= FEW + 1;
    const none = el("p", { class: "muted", text: "No resource with that name.", hidden: true });
    const more = all ? null : el("button", { type: "button", class: "btn-ghost", text: `Show all ${rows.length}`, onclick: () => { all = true; more.remove(); show(); } });
    const find = rows.length > FEW + 1 ? el("input", { type: "search", class: "opt-find", placeholder: "Find a resource", "aria-label": "Find a resource" }) : null;
    const show = () => {
      const q = find ? find.value.trim().toLowerCase() : "";
      let shown = 0;
      rows.forEach(r => { const fits = !q || r.dataset.find.includes(q); r.hidden = !fits || (!all && !q && shown >= FEW); if (fits) shown += 1; });
      none.hidden = shown > 0;
      if (more) more.hidden = Boolean(q);
    };
    if (find) find.addEventListener("input", show);
    show();
    return el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "What it is made of" }),
        el("div", { class: "card-range", text: s.more_resources ? `The ${rows.length} resources that cost the most in the last 30 days` : `${plural(rows.length, "resource")} with a cost in the last 30 days` })), find),
      el("div", { class: "opt-res-list" }, rows, none, more));
  }
  function appView(s) {
    const a = s.application, items = s.recommendations || [], name = v2.app === APART ? "no application" : a.name, safe = safeHero(items, s.total_recommendations);
    items.forEach(x => { if (!x.plain && x.rule_id && s.rule_plain) x.plain = s.rule_plain[x.rule_id]; });
    if (items.length) checkSafety(items, safe.fill);
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: v2.app === APART ? "You could save outside the applications" : `You could save in ${a.name}` }), el("strong", { text: usd(a.potential_monthly_savings_usd) }),
          el("small", { text: a.monthly_cost_usd ? `a month. ${usd(a.monthly_cost_usd)} was spent in the last 30 days` : "a month" })),
        items.some(r => r.counted) ? safe.blocks : null),
      items.length ? el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Recommendations" }),
          el("div", { class: "card-range", text: s.total_recommendations > items.length ? `The ${items.length} largest of ${s.total_recommendations}` : `Each resource is counted once, with its largest saving` }))), recTable(items, true))
        : el("div", { class: "empty-pins" }, el("p", { text: `Nothing to improve in ${name} right now.` })),
      resourceList(s),
      v2.app === APART ? U().how("Why these are in no application", `These are about a whole ${azure() ? word().sub : "account"} or a kind of usage, or about a resource that the bill did not show in the last 30 days.`,
        "An application is made of resources, so there is nothing to place them by.") : null];
  }

  // ------------------------------------------------------------ idle resources: what costs money while doing nothing
  function idleNav(s) {
    const pill = (text, on, run, dot, n) => el("button", { type: "button", class: "opt-pick" + (on ? " on" : ""), "aria-pressed": String(on), onclick: run }, dot || null, text,
      n ? el("span", { class: "count", text: String(n) }) : null);
    return el("nav", { class: "opt-nav", "aria-label": "Idle resources by kind of service" }, el("div", { class: "opt-picks opt-inner", role: "group", "aria-label": "Kind of service" },
      pill("All", !v2.idle, () => goIdle("")), (s.idle_sections || []).map(x => pill(x.name, v2.idle === x.id, () => goIdle(x.id), swatch(x.id), x.resource_count))));
  }
  function idleRow(x, run) {
    const name = el("span", { class: "opt-service-name" }, run ? swatch(x.id) : null, el("b", { text: x.name }));
    const parts = [name, el("span", { class: "opt-service-cost", text: money(x.monthly_cost_usd) }),
      el("span", { class: "opt-service-recs", text: plural(x.resource_count, "resource") }),
      el("strong", { text: x.potential_monthly_savings_usd ? "Save " + usd(x.potential_monthly_savings_usd) : "" })];
    return run ? el("button", { type: "button", class: "opt-service opt-idle-row", dataset: { idle: x.id }, onclick: run }, parts) : el("div", { class: "opt-service opt-idle-row" }, parts);
  }
  function idleView(s) {
    const all = s.idle || {}, x = s.section || all, items = s.recommendations || [], total = s.total_recommendations || items.length;
    items.forEach(r => { if (!r.plain && r.rule_id && s.rule_plain) r.plain = s.rule_plain[r.rule_id]; });
    if (!all.resource_count) return [el("div", { class: "empty-pins" }, el("p", { text: "Nothing idle found right now." }),
      el("p", { class: "muted", text: "No server, disk, address, load balancer or other resource was found costing money while unused. The checks run again with each new bill and recommendation export." })),
      idleHow(s)];
    const safe = safeHero(items, total);
    if (items.length) checkSafety(items, safe.fill);
    const unpriced = x.unpriced_resources || 0;
    return [
      el("div", { class: "opt-hero" },
        el("div", {}, el("span", { text: s.section ? `Idle ${s.section.name.toLowerCase().replace(/^ai$/, "AI")} costs` : "Idle resources cost" }), el("strong", { text: usd(x.monthly_cost_usd) }),
          el("small", { text: `a month, ${plural(x.resource_count, "resource")}` + (unpriced > 0 ? `, ${unpriced} without a price` : "") })),
        el("div", {}, el("span", { text: "You could save" }), el("b", { text: usd(x.potential_monthly_savings_usd) }), el("small", { text: "a month, already in the Optimize total" })),
        items.some(r => r.counted) ? safe.blocks : null),
      el("div", { class: "opt-sections one" }, el("section", { class: "opt-section-card", "aria-label": s.section ? "Kinds of resource" : "Kinds of service" },
        s.section ? (x.kinds || []).map(k => idleRow(k)) : (s.idle_sections || []).map(k => idleRow(k, () => goIdle(k.id))))),
      el("div", { class: "card" }, el("div", { class: "card-head" }, el("div", {}, el("div", { class: "card-title", text: "Idle resources" }),
          el("div", { class: "card-range", text: total > items.length ? `The ${items.length} largest of ${total}` : "Largest saving first. A resource with several findings is counted once" }))),
        recTable(items, true)),
      idleHow(s)];
  }
  function idleHow(s) {
    const where = gcp() ? "Google Recommender's idle recommendations and CostLens's own checks on Google's resource list"
      : azure() ? "CostLens's own checks on the Azure resource list"
      : "Cost Optimization Hub's stop and delete recommendations, and CostLens's own checks on the bill and the Compute Optimizer exports";
    return U().how("What counts as idle", `A resource is idle when it costs money while nothing uses it: an idle or stopped server whose disks are still billed, a disk no server uses, an address nobody holds, a load balancer or gateway without traffic, a key or secret nobody calls, or an old snapshot. Found by ${where}.`,
      "A server that is only larger than its load is not idle: it is under Compute, with the other changes.",
      "These are the same recommendations as in the other views, shown together. Each resource counts once, so the saving here is already part of the Optimize total, never added to it.",
      `The cost is what each resource cost in the last 30 days${(s.window || {}).end ? " to " + U().fmtDate(s.window.end) : ""}. Where the bill does not name a resource, its cost is the saving estimated for removing it.`);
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
    if (shown.length) checkSafety(shown);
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
      s.truncated ? el("div", { class: "notice neutral", text: `Showing the first ${items.length} of ${s.total_recommendations || items.length} recommendations, the biggest savings first.` }) : null,
      el("details", { class: "calc panel" }, el("summary", { text: `CostLens rules evaluated for ${r.label} (${evaluated.length})` }),
        el("div", { class: "calc-body opt-section" }, el("p", { class: "muted", text: rulesFrom }),
          evaluated.length ? ruleList(evaluated) : el("p", { class: "muted", text: "No enabled rule for this service has a CostLens check." }))),
      missing.length ? el("details", { class: "calc panel" }, el("summary", { text: `Catalogue rules not evaluated (${missing.length})` }),
        el("div", { class: "calc-body opt-section" }, el("p", { class: "muted", text: "No CostLens check runs for these rules, so nothing is recommended for them. Checks run only on connected evidence (CUR, Storage Lens, Compute Optimizer exports, Cost Explorer, Price List); CloudWatch, Describe/List APIs and AWS Config in the member accounts are not connected." }),
          ruleList(missing))) : null];
  }

  function renderV2(page, s) {
    const cloudName = azure() ? word().cloud : "AWS";
    if (aiScope()) page.appendChild(el("p", { class: "muted", text: `Where the AI you buy through ${cloudName} can cost less. CostLens changes nothing in ${cloudName}.` }));
    else page.appendChild(el("div", { class: "page-head opt-head" }, el("h2", { text: "Optimize" }), queueLink(),
      el("p", { class: "muted", text: `Where you can spend less. CostLens changes nothing in ${cloudName}.` })));
    if (!aiScope()) page.appendChild(modeBar());  // each cloud reads its own business groups
    const apps = v2.mode === "app", idle = v2.mode === "idle";
    page.appendChild(idle ? idleNav(s) : !apps ? nav(s) : s.tags.length ? appNav(s) : el("span", { hidden: true }));
    if ((s.notes || []).length) page.appendChild(el("details", { class: "notice neutral opt-notes" }, el("summary", { text: `Data notes (${s.notes.length})` }), list(s.notes)));
    const content = aiScope() && s.view === "overview" && !(s.sections || []).length
      ? [el("div", { class: "empty-pins" }, el("p", { text: `No AI service was billed in ${cloudName} in the last 30 days.` }), el("p", { class: "muted", text: "When one is, what it could save is shown here." }))]
      : idle ? idleView(s) : apps ? (!s.tags.length ? noGroups() : s.view === "applications" ? appsView(s, s.tags) : appView(s)) : s.view === "service" ? serviceView(s) : s.view === "section" ? sectionView(s) : overview(s);
    page.appendChild(el("div", { class: "stack" }, content,
      el("details", { class: "calc panel" }, el("summary", { text: "Sources and method" }),
        gcp() ? el("div", { class: "calc-body" }, el("p", { class: "muted", text: "Recommendations come from Google Recommender and CostLens's own checks on Google's resource list, next to cost from the Cloud Billing export." }), dl([...Object.entries(s.method || {}),
          ["Billing export through", U().fmtDate((s.sources || {}).cost_export_through)], ["Google's recommendations read", (s.sources || {}).google_recommender ? U().fmtDate(s.sources.google_recommender) : "not yet"],
          ["Google Cloud resources read", (s.sources || {}).gcp_resources ? U().fmtDate(s.sources.gcp_resources) : "not yet"]]))
        : azure() ? el("div", { class: "calc-body" }, el("p", { class: "muted", text: "Recommendations come from Azure Advisor (cost category) and CostLens's own checks on the Azure resource list, next to cost from the Azure cost export." }), dl([...Object.entries(s.method || {}),
          ["Cost export through", U().fmtDate((s.sources || {}).cost_export_through)], ["Azure Advisor read", (s.sources || {}).azure_advisor ? U().fmtDate(s.sources.azure_advisor) : "not yet"],
          ["Azure resources read", (s.sources || {}).azure_resources ? U().fmtDate(s.sources.azure_resources) : "not yet"]]))
        : el("div", { class: "calc-body" }, el("p", { class: "muted", text: "Recommendations come from AWS (Cost Optimization Hub, Compute Optimizer, Cost Explorer) and from CostLens rules, checked only against connected AWS evidence." }), dl([...Object.entries(s.method || {}),
          ["CUR through", U().fmtDate((s.sources || {}).cur_through)], ["Cost Optimization Hub export", U().fmtDate((s.sources || {}).cost_optimization_hub)],
          ["Compute Optimizer export", U().fmtDate((s.sources || {}).compute_optimizer)], ["S3 Storage Lens export", U().fmtDate((s.sources || {}).storage_lens)]])))));
  }

  // The AI providers workspace: this cloud's AI recommendations, drawn in the holder given. The caller has named the cloud (CostLensUI.useCloud).
  function mountAi(holder) {
    Object.assign(v2, { host: holder, scope: "ai/", run: v2.run + 1, view: "overview", section: "", source: "all", component: "all", mode: "service", app: "", idle: "", tags: null, enabled: true, reviews: undefined });
    v2.open.clear(); v2.cache.clear(); v2.safe.clear(); v2.shown.clear();
    return render();
  }
  function unmount() { if (v2.host) Object.assign(v2, { host: null, scope: "", run: v2.run + 1 }); }

  async function render() {
    const page = v2.host || document.getElementById("optimizePage"), run = v2.run;
    page.textContent = "";
    page.appendChild(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Checking the evidence…"));
    let s;
    let tags = [];
    try {
      if (v2.enabled && v2.mode === "idle") s = await loadView(v2.idle ? "idle:" + v2.idle : "idle");
      else if (v2.enabled && v2.mode === "app") {
        tags = await groups();
        s = !tags.length ? await loadView("overview") : await loadView(!v2.app ? "applications" : v2.app === APART ? "unplaced" : "application", { group: v2.group, value: v2.app === APART ? "" : v2.app });
        if (tags.length && v2.app) { const all = await loadView("applications", { group: v2.group }); s = Object.assign({}, s, { names: all.applications.map(a => a.name), has_apart: all.apart.recommendation_count > 0 }); }
        s = Object.assign({}, s, { tags });
      } else s = v2.enabled === false ? await U().api("/api/optimize?service="+encodeURIComponent(local.service)) : await loadView(v2.view);
    }
    catch (e) {
      if (run !== v2.run) return;
      if (v2.mode === "idle" && v2.idle) { v2.idle = ""; return render(); }  // nothing idle is left in that kind of service
      if (v2.mode === "app" && v2.app) { v2.app = ""; v2.cache.clear(); v2.tags = null; return render(); }  // the application or its group was renamed or removed
      if (v2.view !== "overview" && /view/i.test(e.message)) { v2.view = "overview"; return render(); }
      page.textContent = ""; page.appendChild(el("div", { class: "notice error", text: e.message })); return;
    }
    if (run !== v2.run) return;  // another page was opened meanwhile
    if (s.version === 2) {
      v2.enabled = true;
      v2.cloud = s.cloud || "aws";
      unit = CURRENCIES[s.currency || "USD"] || [(s.currency || "USD") + " ", "en-US"];
      v2.refill = null;
      await loadReviews(s.view === "service" && s.service ? [s.service.key] : (s.recommendations || s.top_recommendations || []).map(r => r.service));
      if (run !== v2.run) return;
      page.textContent = ""; renderV2(page, s); return;
    }
    if (v2.enabled === undefined) { v2.enabled = false; if (local.service !== "all") return render(); }
    page.textContent = "";
    page.appendChild(el("div", { class: "page-head opt-head" }, el("h2", { text: "Optimize" }), queueLink(),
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

  window.CostLensOptimize = { render, renderChat, refreshCount, mountAi, unmount };
})();
