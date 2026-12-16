/* KPI dashboard: each card shows its value, target, trend and formula. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const monthName = m => MONTHS[+m.slice(5) - 1];
  const STATUS = { met: ["On target", "st-on_track"], missed: ["Off target", "st-failed"], no_target: ["No target", "st-dismissed"], no_data: ["Not enough data", "st-dismissed"] };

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
      goal.replaceChildren(el("span", { text: k.target_display ? `Target: ${k.better === "min" ? "at least" : "at most"} ${k.target_display}` : k.better ? "No target set" : "For information" }));
      if (k.better && r.can_edit) goal.appendChild(el("button", { class: "kc-edit", type: "button", text: k.target_display ? "Change" : "Set target", "aria-label": `${k.target_display ? "Change" : "Set"} the target for ${k.title}`, onclick: edit }));
    }
    function edit() {
      const field = el("input", { type: "text", inputmode: "decimal", value: k.target || "", "aria-label": `Target for ${k.title} in ${k.unit === "usd" ? "US dollars" : "percent"}`, placeholder: k.unit === "usd" ? "USD" : "%" });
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
      el("div", { class: "kc-head" }, el("h3", { text: k.title }), k.better || k.status === "no_data" ? el("span", { class: "status-pill " + cls, text }) : null),
      el("div", { class: "kc-value" + (k.display ? "" : " none"), text: k.display || "—" }),
      k.reason ? el("p", { class: "kc-note", text: k.reason }) : null,
      goal, k.display ? trend(k) : null,
      el("details", { class: "kc-how" }, el("summary", { text: "How it is calculated" }), el("p", { text: k.formula }), el("p", { class: "muted", text: `Source: AWS billing data (CUR 2.0), ${U().fmtDate(r.start)} to ${U().fmtDate(r.data_through)}.` })),
      k.display ? el("button", { class: "followup", type: "button", text: k.id === "ai_cost" ? "Open AI costs" : "See what is behind it", onclick: k.id === "ai_cost" ? () => U().showView("aicost") : behind }) : null);
  }

  async function render() {
    const page = document.getElementById("kpiPage");
    page.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "KPI dashboard" }), el("p", { class: "muted", text: "Is AWS spending on track? Every figure comes from your bill and shows its formula." })),
      el("p", { class: "thinking", text: "Reading your bill…" }));
    let r;
    try { r = await U().api("/api/kpis"); }
    catch (e) { page.lastChild.replaceWith(el("div", { class: "notice error", text: e.message })); return; }
    if (r.status !== "ok") { page.lastChild.replaceWith(el("div", { class: "notice neutral", text: r.reason })); return; }
    const count = s => r.kpis.filter(k => k.status === s).length;
    page.lastChild.replaceWith(el("div", { class: "kc-summary" },
      el("strong", { text: `${count("met")} on target` }), el("strong", { class: count("missed") ? "bad" : "", text: `${count("missed")} off target` }),
      el("span", { text: `${r.kpis.filter(k => k.status === "no_target" && k.better).length} without a target · ${count("no_data")} without enough data` }),
      el("span", { class: "muted", text: `${U().fmtDate(r.start)} – ${U().fmtDate(r.data_through)}. Before credits ${r.bill.cost}, credits ${r.bill.credits}, billed ${r.bill.billed}.${r.kpis.some(k => k.trend.length > 1) ? "" : " Trends start when a second month is billed."}` })));
    for (const group of [...new Set(r.kpis.map(k => k.group))]) {
      page.append(el("h3", { class: "kc-group", text: group }), el("div", { class: "kc-grid" }, r.kpis.filter(k => k.group === group).map(k => card(k, r))));
    }
  }

  window.CostLensKpis = { render };
})();
