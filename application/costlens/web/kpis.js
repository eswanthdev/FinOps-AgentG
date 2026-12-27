/* KPI dashboard: the KPI list as a tracker against goals, the page that sets the goals, and cards for CostLens's own KPIs.
   The AWS workspace has the AWS KPI Dashboard's list; the Azure workspace has its Azure counterpart, in the bill's currency.
   Goals in your own words are measured on the AWS bill only.
   All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const monthName = m => MONTHS[+m.slice(5) - 1];
  const azure = r => r && r.cloud === "azure";
  const gcp = r => r && r.cloud === "gcp";
  const other = r => azure(r) || gcp(r);  // Azure and GCP: the bill's own currency and their own KPI list
  const STATUS = { met: ["On target", "st-on_track"], missed: ["Off target", "st-failed"], no_target: ["", ""], no_data: ["Not enough data", "st-dismissed"] };

  function trend(k) {
    const known = k.trend.filter(t => t.display !== null);
    if (known.length < 2) return null;
    return el("div", { class: "kc-trend", role: "img", "aria-label": "Trend: " + k.trend.map(t => `${monthName(t.month)} ${t.display || "no data"}`).join(", ") },
      k.trend.map((t, i) => {
        const bar = el("span", { class: "kc-bar" + (i === k.trend.length - 1 ? " now" : "") });
        bar.style.height = (t.display === null ? 0 : Math.max(3, Math.round(t.level * 0.34))) + "px";
        return el("span", { class: "kc-col", title: `${monthName(t.month)}: ${t.display || "no data"}` }, bar, el("small", { text: monthName(t.month) }));
      }));
  }

  function card(k, r) {
    const [text, cls] = STATUS[k.status];
    const goal = el("div", { class: "kc-goal" });
    function showGoal() {
      goal.replaceChildren(k.target_display ? el("span", { text: `Target: ${k.better === "min" ? "at least" : "at most"} ${k.target_display}` }) : "");
      if (k.better && r.can_edit) goal.appendChild(el("button", { class: "kc-edit", type: "button", text: k.target_display ? "Change" : "Set target", "aria-label": `${k.target_display ? "Change" : "Set"} the target for ${k.title}`, onclick: edit }));
    }
    function edit() {
      const cash = other(r) ? ["the bill's currency", "₹"] : ["US dollars", "USD"];
      const field = el("input", { type: "text", inputmode: "decimal", value: k.target || "", "aria-label": `Target for ${k.title} in ${k.unit === "usd" ? cash[0] : "percent"}`, placeholder: k.unit === "usd" ? cash[1] : "%" });
      goal.replaceChildren(el("form", { onsubmit: async e => {
        e.preventDefault();
        try { await U().api("/api/kpis/" + k.id, { method: "POST", body: { target: field.value.trim() || null } }); U().toast(field.value.trim() ? "Target saved for everybody" : "Target removed"); render(); }
        catch (x) { U().toast(x.message); }
      } }, field, el("button", { class: "btn", type: "submit", text: "Save" }), el("button", { class: "btn-ghost", type: "button", text: "Cancel", onclick: showGoal })));
      field.focus(); field.select();
    }
    showGoal();
    const behind = () => window.CostLens.ask(k.title + ": what is behind it", { asked: k.behind.asked, query: { start: r.month + "-01", end: U().addDays(r.data_through, 1),
      metric: "unblended", granularity: "daily", group_by: k.behind.group_by, filters: k.behind.filters, top_n: 8, credits: "exclude" } });
    return el("article", { class: "card kpi-card", "data-kpi": k.id, "data-status": k.status },
      el("div", { class: "kc-head" }, el("h3", { text: k.title }), text ? el("span", { class: "status-pill " + cls, text }) : null),
      el("div", { class: "kc-value" + (k.display ? "" : " none"), text: k.display || "—" }),
      k.reason ? el("p", { class: "kc-note", text: k.reason }) : null,
      goal, k.display ? trend(k) : null,
      el("div", { class: "kc-foot" }, U().how("How", k.formula, `From your ${azure(r) ? "Azure cost export" : gcp(r) ? "Google Cloud billing export" : "AWS bill"}, ${U().fmtDate(r.start)} to ${U().fmtDate(r.data_through)}.`),
      k.display ? el("button", { class: "followup", type: "button", text: k.id === "ai_cost" ? "Open AI costs" : "See why", onclick: k.id === "ai_cost" ? () => U().showView("aicost") : behind }) : null));
  }

  // ---------------------------------------------------------------- the KPI list: tracker and goals
  let tab = "score", data = null;
  const sign = () => (data && data.tracker && data.tracker.sign) || "$";  // the currency of the bill
  const amount = s => s.unit === "$" ? sign() + s.goal : s.goal + "%";  // goals people write can be an amount a month
  const goalText = s => s.goal === null ? "–" : (s.better === "min" ? "≥ " : "≤ ") + amount(s);
  const sayGoal = s => s.goal === null ? "no goal" : `${s.better === "min" ? "at least" : "at most"} ${amount(s)}${s.unit === "$" ? " a month" : ""}`;

  const headRow = (t, first, goal) => el("thead", null, el("tr", null, el("th", { scope: "col", text: first }), goal ? el("th", { scope: "col", text: "Goal" }) : null,
    t.months.map(m => el("th", { scope: "col" }, monthName(m.month), m.partial ? el("small", { text: " so far" }) : null)), el("th", { scope: "col", text: "Total" })));

  function behind(s, r) {
    const last = r.tracker.months[r.tracker.months.length - 1].month;
    return window.CostLens.ask(s.name + ": what is behind it", { query: { start: last + "-01", end: U().addDays(r.data_through, 1), metric: other(r) ? "unblended" : "amortized", granularity: "daily",
      group_by: s.behind.group_by, filters: s.behind.filters, top_n: 8, credits: "exclude" } });
  }

  function trackerTable(g, r) {
    const t = r.tracker, body = el("tbody", null, el("tr", { class: "kt-spend" }, el("th", { scope: "row", text: "Spend" }), el("td"), g.spend.map(x => el("td", { text: x }))));
    for (const group of [...new Set(t.specs.map(s => s.group))]) {
      body.append(el("tr", { class: "kt-group" }, el("th", { colspan: t.months.length + 3, scope: "colgroup", text: group === "Commitments" ? `Commitments: share still at ${azure(r) ? "pay-as-you-go" : gcp(r) ? "on-demand (no commitment)" : "on-demand"} prices` : group })));
      for (const s of t.specs.filter(x => x.group === group)) {
        const cells = g.kpis.find(k => k.id === s.id).cells;
        const more = el("tr", { class: "kt-more", hidden: "" }, el("td", { colspan: t.months.length + 3 }, el("p", { text: s.formula }), s.saving ? el("p", { text: "Saving rate: " + s.saving }) : null, s.missing ? el("p", { text: s.missing }) : null,
          el("div", null, r.group || !s.behind ? null : el("button", { class: "followup", type: "button", text: "See what is behind it", onclick: () => behind(s, r) }), el("button", { class: "followup", type: "button", text: "Change the goal", onclick: () => open("goals", s.id) }))));
        more.hidden = true;
        const name = el("button", { class: "kt-name", type: "button", "aria-expanded": "false", text: s.name, onclick: () => { more.hidden = !more.hidden; name.setAttribute("aria-expanded", String(!more.hidden)); } });
        body.append(el("tr", { "data-kpi": s.id }, el("th", { scope: "row" }, name), el("td", { class: "kt-goal", text: goalText(s) }),
          cells.map(c => el("td", { class: c.met ? "met" : c.met === false ? "missed" : "none", title: c.met ? "Goal met" : c.met === false ? "Goal not met" : s.missing || c.note || "Not used", text: c.value ? (c.met ? "✓ " : "") + c.value : "–" }))), more);
      }
    }
    return el("div", { class: "kt-scroll", tabindex: "0", role: "region", "aria-label": "KPI tracker" + (g.name === "All" ? "" : " for " + g.name) }, el("table", { class: "kt" }, headRow(t, "KPI", true), body));
  }

  function savingsTable(g, r) {
    const some = c => c.saving && /[1-9]/.test(c.saving);  // "$0.00" and "₹0.00" are nothing to add
    const t = r.tracker, rows = t.specs.map(s => [s, g.kpis.find(k => k.id === s.id).cells]).filter(([, cells]) => cells.some(some));
    if (!rows.length) return el("p", { class: "muted", text: "Nothing to add: every goal that applies is met." });
    return el("div", { class: "kt-scroll", tabindex: "0", role: "region", "aria-label": "Extra savings if the goals are met" }, el("table", { class: "kt kt-save" }, headRow(t, "KPI", false), el("tbody", null,
      rows.map(([s, cells]) => el("tr", null, el("th", { scope: "row", text: s.name }), cells.map(c => el("td", { class: some(c) ? "" : "none", text: c.saving || "–" })))),
      el("tr", { class: "kt-spend" }, el("th", { scope: "row", text: "Total, nothing counted twice" }), g.savings.map(x => el("td", { text: x }))))));
  }

  function groupPicker(r) {
    const options = [["", "Whole bill"], ["account", azure(r) ? "Subscription" : gcp(r) ? "Project" : "Account"], ...U().groupOptions(false).filter(([v]) => v.startsWith("tag:") || v.startsWith("vtag:"))];
    const pick = el("select", { "aria-label": "Group by", onchange: () => load(pick.value) }, options.map(([v, text]) => el("option", { value: v, text })));
    pick.value = r.group || "";
    return el("label", { class: "kt-pick" }, "Group by ", pick);
  }

  // ---------------------------------------------------------------- the scorecard: what applies, against its goal, in one look
  const part = text => { const n = parseFloat(String(text).replace(/[^0-9.]/g, "")); return text.startsWith("<") ? n / 2 : text.startsWith(">") ? (n + 100) / 2 : n; }; // only for the length of a bar

  function ring(met, all) {
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg"), round = 2 * Math.PI * 42;
    svg.setAttribute("viewBox", "0 0 100 100"); svg.setAttribute("class", "kr"); svg.setAttribute("aria-hidden", "true");
    [["kr-all", round], ["kr-met", all ? round * met / all : 0]].forEach(([cls, length]) => {
      const c = document.createElementNS(NS, "circle");
      for (const [k, v] of Object.entries({ cx: 50, cy: 50, r: 42, class: cls, "stroke-dasharray": `${length} ${round}` })) c.setAttribute(k, v);
      if (length) svg.append(c);
    });
    return el("div", { class: "kr-box" }, svg, el("strong", { text: `${met}` }), el("span", { text: `of ${all}` }));
  }

  function meter(s, cell) {
    if (s.unit === "$") return el("span", { class: "km km-none", "aria-hidden": "true" });
    const fill = el("i", { class: "km-fill" }), mark = el("i", { class: "km-goal" });
    fill.style.width = Math.min(100, Math.max(part(cell.value), 0.8)) + "%";
    if (s.goal !== null) mark.style.left = s.goal + "%";
    return el("span", { class: "km", role: "img", "aria-label": `${cell.value}, goal ${sayGoal(s)}` }, fill, s.goal === null ? null : mark);
  }

  function score(r) {
    const t = r.tracker, out = [];
    const own = r.kpis.length ? [el("h3", { class: "kc-group", text: "This month" }), el("div", { class: "kc-grid" }, r.kpis.map(k => card(k, r)))] : [];
    if (t.status !== "ok" || !t.groups.length) return [el("div", { class: "notice neutral", text: t.reason || "There is nothing to score yet." }), ...own];
    const at = t.summary ? t.months.findIndex(m => m.month === t.summary.month) : t.months.length - 1, month = monthName(t.months[at].month) + (t.months[at].partial ? " so far" : "");
    const all = t.specs.map(s => ({ s, cells: t.groups[0].kpis.find(k => k.id === s.id).cells })).map(x => ({ ...x, cell: x.cells[at] }));
    const used = all.filter(x => x.cell.value !== null && x.cell.met !== null).sort((a, b) => a.cell.met - b.cell.met), rest = all.filter(x => !used.includes(x)), met = used.filter(x => x.cell.met).length;
    out.push(el("section", { class: "kr-head" }, ring(met, used.length),
      el("div", {}, el("h3", { text: used.length ? `${met} of ${used.length} goals met in ${month}` : `No goal applies to ${month}` }), el("p", { text: rest.length ? `${rest.length} more goals do not apply to what you run.` : "" })),
      el("div", { class: "kr-save" }, el("strong", { text: t.groups[0].savings[at] }), el("span", { text: `could have been saved in ${month}` }))));
    out.push(el("div", { class: "km-list" }, used.map(({ s, cell }) => el("details", { class: "km-row", "data-score": s.id, "data-met": String(cell.met) },
      el("summary", {}, el("span", { class: "km-mark", text: cell.met ? "✓" : "!" }), el("b", { text: s.name }), meter(s, cell), el("strong", { text: cell.value }), el("span", { class: "km-aim", text: s.goal === null ? "no goal" : `Goal ${goalText(s)}` })),
      el("div", { class: "km-more" }, el("p", { text: s.formula }), cell.met || !s.saving ? null : el("p", { text: `Meeting the goal would have saved ${cell.saving} in ${month}. Saving rate: ${s.saving}` }),
        el("div", {}, s.behind ? el("button", { class: "followup", type: "button", text: "See what is behind it", onclick: () => behind(s, r) }) : null, el("button", { class: "followup", type: "button", text: "Change the goal", onclick: () => open("goals", s.id) })))))));
    if (rest.length) out.push(U().how("Goals that do not apply", rest.map(x => x.s.name).join(", ") + "."));
    return out.concat(own);
  }

  function tracker(r) {
    const t = r.tracker, out = [];
    if (t.status !== "ok") out.push(el("div", { class: "notice neutral", text: t.reason }));
    else {
      const s = t.summary;
      out.push(el("div", { class: "kc-summary" }, s ? [el("strong", { text: `${s.met} goal${s.met === 1 ? "" : "s"} met` }), el("strong", { class: s.missed ? "bad" : "", text: `${s.missed} not met` }),
        el("span", { class: "muted", text: `in ${monthName(s.month)}. ${s.unused} do not apply.` })] : el("span", { class: "muted", text: `${t.groups.length} groups with the most spending, largest first.` }), groupPicker(r)));
      const save = g => [el("h3", { class: "kc-group", text: "Extra savings if the goals are met" }), savingsTable(g, r)];
      if (!r.group) out.push(trackerTable(t.groups[0], r), ...save(t.groups[0]));
      else t.groups.forEach((g, i) => { const d = el("details", { class: "kt-one" }, el("summary", null, el("b", { text: g.name }), el("span", { class: "muted", text: `${g.spend[g.spend.length - 1]} in ${t.months.length} months, ${g.savings[g.savings.length - 1]} less if the goals were met` })), trackerTable(g, r), ...save(g)); d.open = i === 0; out.push(d); });
      out.push(U().how("How to read this table", `A tick means the goal is met. A dash means not used, or less than 1 cent. Select a KPI for its formula. Spend is ${azure(r) ? "the actual cost in the Azure export" : gcp(r) ? "Google's price before credits" : "before credits"}.`,
        t.source, "Several KPIs look at the same cost, so the total takes the largest one of each."));
    }
    return out;
  }

  function goals(r) {
    const t = r.tracker, full = t.summary ? t.months.findIndex(m => m.month === t.summary.month) : -1;
    const row = s => {  // AWS KPIs and the goals people wrote: the same row, a written goal saves its own target
      const mine = Boolean(s.custom), dollars = s.unit === "$";
      const now = full >= 0 && t.groups[0] ? t.groups[0].kpis.find(k => k.id === s.id).cells[full] : null;
      const start = s.goal === null ? s.default : s.goal;
      const slide = dollars ? null : el("input", { type: "range", min: "0", max: "100", step: "1", value: start, "aria-label": `${s.name} goal` });
      const box = el("input", { type: "number", inputmode: "decimal", min: "0", ...(dollars ? {} : { max: "100" }), step: mine ? "0.01" : "1", value: start,
        "aria-label": dollars ? `${s.name} goal in ${sign() === "$" ? "dollars" : "the bill's currency"} a month` : `${s.name} goal in percent` });
      const state = el("small", { class: "kg-state", role: "status" });
      const say = () => { state.textContent = (!now ? "" : now.value ? `${monthName(t.months[full].month)}: ${now.value}. ` : s.missing ? s.missing + " " : `${monthName(t.months[full].month)}: ${now.note ? "less than 1 cent" : "not used"}. `)
        + (mine ? "Your goal." : s.goal === s.default ? `${t.defaults}.` : `${t.defaults}: ${s.default}%.`); };
      const put = value => { box.value = value; if (slide) slide.value = value; };
      const save = async value => {
        try {
          const kept = await U().api(mine ? "/api/kpi-goals/" + s.custom : "/api/kpis/" + s.id, { method: "POST", body: { target: value } });
          s.goal = kept.target; put(kept.target); U().toast(`${s.name}: ${sayGoal(s)}. Saved for everybody`);
          if (mine) return load(r.group, s.id);  // whether the goal is met changes with the target
          data.stale = true; say();
        } catch (x) { put(s.goal === null ? s.default : s.goal); U().toast(x.message); }
      };
      if (slide) { slide.oninput = () => { box.value = slide.value; }; slide.onchange = () => save(slide.value); slide.disabled = !r.can_edit; }
      box.onchange = () => save(box.value);
      box.disabled = !r.can_edit;
      say();
      return el("div", { class: "kg-row", "data-goal": s.id }, el("div", { class: "kg-name" }, el("b", { text: s.name }), el("small", { text: s.better === "min" ? "At least" : "At most" })),
        slide || el("span"), el("span", { class: "kg-box" }, dollars ? sign() : null, box, dollars ? null : "%"), state,
        el("small", { class: "kg-how", text: mine ? s.formula : `${s.formula} Saving rate: ${s.saving}` }));
    };
    const reset = el("button", { class: "btn-ghost", type: "button", text: other(r) ? "Back to the defaults" : "Back to AWS defaults", onclick: async () => {
      if (reset.dataset.sure !== "1") { reset.dataset.sure = "1"; reset.textContent = "Reset all goals for everybody?"; return; }
      try { await U().api("/api/kpis", { method: "POST", body: { reset: true } }); U().toast(other(r) ? "All goals are back to the defaults" : "All goals are back to the AWS defaults"); await load(r.group); } catch (x) { U().toast(x.message); }
    } });
    return [written(r), el("div", { class: "kc-summary" }, el("span", { text: r.can_edit ? "Move a slider or type a number. Goals are saved at once, for everybody." : "Only an operator or an administrator can change goals." }), r.can_edit ? reset : null),
      ...[["Optimization", "Optimization KPIs"], ["Commitments", `Commitments: how much may stay at ${azure(r) ? "pay-as-you-go" : gcp(r) ? "on-demand (no commitment)" : "on-demand"} prices`]].map(([g, title]) => el("section", { class: "card kg" }, el("h3", { text: title }), t.specs.filter(s => s.group === g || g === "Optimization" && s.custom).map(row)))].filter(Boolean);
  }

  // Goals people write in their own words. The AI turns the words into a goal measured on the bill; the person sees exactly
  // what will be measured, then saves it. It is tracked with the AWS KPIs, under Your goals.
  function written(r) {
    const t = r.tracker, mine = t.specs.filter(s => s.custom), full = t.summary ? t.months.length - 2 : -1;
    const field = el("textarea", { rows: "2", maxlength: "1200", id: "goalWords", placeholder: azure(r) ? "For example: no Windows virtual machines. Or: keep Azure OpenAI under 5,000 a month."
      : gcp(r) ? "For example: no N1 machines. Or: keep Vertex AI under 5,000 a month." : "For example: RDS should not run SQL Server. Or: keep S3 under $50 a month." });
    const make = el("button", { class: "btn", type: "submit", text: "Create goal" });
    const draft = el("div", { class: "kg-draft", "aria-live": "polite" });
    const create = async words => {
      if (!words || make.disabled) return;
      make.disabled = true;
      draft.replaceChildren(el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading your goal…"));
      let found;
      try { found = await U().api("/api/kpi-goals/draft", { method: "POST", body: { words } }); }
      catch (x) { found = { clarification: x.message }; }
      make.disabled = false;
      if (!found.goal) { draft.replaceChildren(el("div", { class: "notice neutral", text: found.clarification })); return; }
      const save = el("button", { class: "btn", type: "button", text: "Save goal", onclick: async () => {
        save.disabled = true;
        try { await U().api("/api/kpi-goals", { method: "POST", body: { goal: found.goal, words } }); U().toast(`${found.goal.name}: saved for everybody`); await load(r.group); }
        catch (x) { save.disabled = false; U().toast(x.message); }
      } });
      draft.replaceChildren(el("div", { class: "kg-found" }, el("b", { text: found.goal.name }), el("p", { text: found.sentence }),
        el("p", { class: "muted", text: "This is what will be measured on the bill each month. Check it before you save." }),
        el("div", { class: "kg-actions" }, save, el("button", { class: "btn-ghost", type: "button", text: "Change the words", onclick: () => { draft.replaceChildren(); field.focus(); } }))));
    };
    field.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); create(field.value.trim()); } });
    const row = s => {
      const now = full >= 0 && t.groups[0] ? t.groups[0].kpis.find(k => k.id === s.id).cells[full] : null;
      const remove = el("button", { class: "btn-ghost", type: "button", text: "Delete", "aria-label": `Delete the goal ${s.name}`, onclick: async () => {
        if (remove.dataset.sure !== "1") { remove.dataset.sure = "1"; remove.textContent = "Delete for everybody?"; remove.setAttribute("aria-label", `Delete ${s.name} for everybody?`); return; }
        try { await U().api("/api/kpi-goals/" + s.custom, { method: "DELETE", body: {} }); U().toast(`${s.name}: deleted`); await load(r.group); } catch (x) { U().toast(x.message); }
      } });
      return el("div", { class: "kg-mine", "data-written": String(s.custom) }, el("div", {}, el("b", { text: s.name }), el("small", { text: s.formula }),
        s.words ? el("small", { class: "muted", text: `Written as: ${s.words}` }) : null,
        now && now.value ? el("small", { class: now.met ? "kg-met" : "kg-missed", text: `${monthName(t.months[full].month)}: ${now.value}, ${now.met ? "goal met" : "goal not met"}` }) : null),
        r.can_edit ? remove : null);
    };
    return el("section", { class: "card kg kg-write" }, el("h3", { text: "Your goals" }),
      r.can_edit ? [el("label", { for: "goalWords", text: "Write a goal in plain words" }),
        el("form", { class: "kg-form", onsubmit: e => { e.preventDefault(); create(field.value.trim()); } }, field, make), draft] : el("p", { class: "muted", text: "Only an operator or an administrator can add goals." }),
      mine.length ? mine.map(row) : el("p", { class: "muted", text: "No goals of your own yet." }));
  }

  function draw(focus) {
    const page = document.getElementById("kpiPage"), r = data;
    const tabs = el("div", { class: "kt-tabs", role: "tablist", "aria-label": "KPI dashboard" }, [["score", "Scorecard"], ["tracker", "Month by month"], ["goals", "Goals"]].map(([id, text]) =>
      el("button", { class: "kt-tab" + (tab === id ? " active" : ""), type: "button", role: "tab", "aria-selected": String(tab === id), text, onclick: () => open(id) })));
page.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "Is your spending efficient?" }), tabs), ...({ goals, tracker, score })[tab](r));
    const at = focus && page.querySelector(`[data-goal="${focus}"]`);
    if (at) { at.scrollIntoView({ block: "center" }); at.querySelector("input").focus({ preventScroll: true }); }
  }

  async function open(id, focus) {
    tab = id;
    if (data && (data.stale || id === "score" && data.group)) return load(id === "score" ? "" : data.group); // the scorecard is for the whole bill
    draw(focus);
  }

  async function load(group, focus) {
    const page = document.getElementById("kpiPage");
    page.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "Is your spending efficient?" })), el("p", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading four months of your bill…"));
    try { data = await U().api("/api/kpis" + (group ? "?group=" + encodeURIComponent(group) : "")); }
    catch (e) { page.lastChild.replaceWith(el("div", { class: "notice error", text: e.message })); return; }
    draw(focus);
  }
  const render = () => load(data ? data.group : "");

  window.CostLensKpis = { render };
})();
