/* Showback and chargeback: one billing month's bill by the groups of a business group. Direct cost, the share of shared costs and the
   total for each group; a month that has ended can be closed by an administrator and is then chargeback. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const C = () => window.CostCharts;
  const el = (...a) => U().h(...a);
  const state = { month: "", group: "", open: {}, settings: false };
  const page = () => document.getElementById("showbackPage");
  const money = a => C().money(a.cents);
  const signed = a => (a.cents > 0 ? "+" : "") + C().money(a.cents);
  const button = (text, run, cls) => el("button", { class: cls || "btn", type: "button", text, onclick: run });

  function pick(label, value, options, change) {
    const s = el("select", { "aria-label": label, onchange: e => change(e.target.value) }, options.map(([v, t]) => el("option", { value: v, text: t })));
    s.value = value;
    return s;
  }

  async function render() {
    const root = page();
    if (!root.firstChild) root.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "Show/chargeback" })), el("p", { class: "muted", text: "Reading the bill…" }));
    let b;
    const asked = [state.month ? "month=" + encodeURIComponent(state.month) : "", state.group ? "group=" + encodeURIComponent(state.group) : ""].filter(Boolean).join("&");
    try { b = await U().api("/api/showback" + (asked ? "?" + asked : "")); }
    catch (e) { root.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "Show/chargeback" })), el("div", { class: "notice neutral", text: e.message })); return; }
    draw(root, b);
  }

  function head(b) {
    const closed = b.closed, label = b.month ? b.month.label : "";
    return el("div", { class: "page-head" }, el("h2", { text: closed ? "Chargeback" : "Show/chargeback" }),
      el("p", { class: "muted", text: closed ? `${label}, closed on ${U().fmtDate(closed.at.slice(0, 10))} by ${closed.by}. These amounts no longer change.`
        : "Who the bill belongs to: each group's own cost, its share of shared costs and the total. A month that has ended can be closed as chargeback." }));
  }

  function controls(b) {
    const months = el("div", { class: "bill-months", role: "group", "aria-label": "Billing month" }, (b.months || []).map(m =>
      el("button", { type: "button", class: b.month && m.key === b.month.key ? "active" : "", "aria-pressed": String(!!b.month && m.key === b.month.key), text: m.name, title: m.label,
        onclick: () => { state.month = m.key; state.open = {}; render(); } })));
    const groups = (b.groups || []).length > 1 && !b.closed ? pick("Business group", b.group || (b.settings && b.settings.group) || "", b.groups.map(g => [g.key, g.name]), v => { state.group = v; state.open = {}; render(); }) : null;
    return el("div", { class: "sb-controls" }, months, groups);
  }

  function table(b) {
    const largest = Math.max(1, ...b.rows.map(r => Math.abs(r.total.cents)));
    const body = [];
    b.rows.forEach(r => {
      const open = !!state.open[r.group];
      const bar = el("span", { class: "sb-bar" }); bar.style.width = Math.max(0, Math.round(100 * r.total.cents / largest)) + "%";
      body.push(el("tr", { "data-group": r.group },
        el("th", { scope: "row" }, el("button", { class: "sb-name", type: "button", "aria-expanded": String(open), text: r.group, onclick: () => { state.open[r.group] = !open; draw(page(), b); } }), el("span", { class: "sb-track" }, bar)),
        el("td", { class: "num", text: money(r.direct) }), el("td", { class: "num", text: money(r.shared) }), el("td", { class: "num sb-total", text: money(r.total) }),
        el("td", { class: "num" + (r.change && r.change.cents > 0 ? " up" : ""), text: r.change ? signed(r.change) : "–" })));
      if (open) body.push(el("tr", { class: "sb-detail" }, el("td", { colspan: "5" }, el("div", { class: "sb-parts" },
        el("div", null, el("span", { class: "bill-kind-step", text: "Direct" }), r.steps.map(s => el("div", { class: "bill-kind" }, el("span", { class: "bill-name", text: s.label }), el("b", { class: "bill-amount", text: C().money(s.cents) }))),
          r.steps.length ? null : el("p", { class: "muted", text: "Nothing landed on this group's own lines." }),
          r.ai ? el("div", { class: "bill-kind sb-ai", "data-line": "ai" }, el("span", { class: "bill-name", text: "Of which AI" }), el("b", { class: "bill-amount", text: C().money(r.ai.cents) })) : null),
        el("div", null, el("span", { class: "bill-kind-step", text: "Share of shared costs" }), r.shares.map(s => el("div", { class: "bill-kind" }, el("span", { class: "bill-name", text: s.label }), el("b", { class: "bill-amount", text: C().money(s.cents) }))),
          r.shares.length ? null : el("p", { class: "muted", text: "No shared cost was given to this group." }))))));
    });
    (b.apart || []).forEach(a => body.push(el("tr", { "data-apart": a.key }, el("th", { scope: "row", text: a.label }), el("td"), el("td"), el("td", { class: "num sb-total", text: C().money(a.cents) }), el("td", { class: "num", text: "–" }))));
    return el("div", { class: "tbl-wrap" }, el("table", { class: "tbl sb-table" },
      el("thead", null, el("tr", null, el("th", { scope: "col", text: "Group" }), el("th", { scope: "col", class: "num", text: "Direct" }), el("th", { scope: "col", class: "num", text: "Shared" }),
        el("th", { scope: "col", class: "num", text: "Total" }), el("th", { scope: "col", class: "num", text: "Against the month before" }))),
      el("tbody", null, body),
      el("tfoot", null, el("tr", null, el("td", { text: b.month.so_far ? "Billed so far" : "Billed" }), el("td"), el("td"), el("td", { class: "num sb-total", text: money(b.billed) }), el("td")))));
  }

  function settings(b) {
    const s = { group: b.settings.group, split: b.settings.split, unallocated: b.settings.unallocated, percents: Object.assign({}, b.settings.percents) };
    const holder = el("div", { class: "sb-settings" });
    const again = () => {
      const names = b.rows.map(r => r.group).sort();
      holder.replaceChildren(
        el("label", null, el("span", { text: "Business group" }), pick("Business group for showback", s.group, b.groups.map(g => [g.key, g.name]), v => { s.group = v; })),
        el("label", null, el("span", { text: "Split shared costs" }), pick("How shared costs are split", s.split, Object.entries(b.splits), v => { s.split = v; again(); })),
        el("label", null, el("span", { text: "Unallocated cost" }), pick("What happens to unallocated cost", s.unallocated, Object.entries(b.unallocated_choices), v => { s.unallocated = v; })),
        s.split === "fixed" ? el("div", { class: "sb-percents" }, s.group !== b.group ? el("p", { class: "muted", text: "Save the business group first, then give its percentages." }) :
          names.map(n => el("label", null, el("span", { text: n }), el("input", { type: "text", inputmode: "decimal", value: s.percents[n] || "", placeholder: "%", "aria-label": `Percentage for ${n}`, oninput: e => { s.percents[n] = e.target.value.trim(); } })))) : null,
        el("div", { class: "card-foot" }, button("Save for everybody", async () => {
          const body = { settings: { group: s.group, split: s.split === "fixed" && s.group !== b.group ? "spend" : s.split, unallocated: s.unallocated, percents: s.split === "fixed" ? s.percents : {} } };
          try { await U().api("/api/showback/settings", { method: "POST", body }); U().toast("Show/chargeback settings saved"); state.group = ""; state.settings = false; render(); }
          catch (e) { U().toast(e.message); }
        }), button("Cancel", () => { state.settings = false; draw(page(), b); }, "btn-ghost")));
    };
    again();
    return holder;
  }

  function draw(root, b) {
    const parts = [head(b), controls(b)];
    if (b.status === "no_groups") {
      parts.push(el("div", { class: "notice neutral" }, el("div", { text: b.reason }), el("div", { class: "card-foot" }, button("Open Business groups", () => U().showView("virtual")))));
    } else if (b.status !== "ok") {
      parts.push(el("div", { class: "notice neutral", text: b.reason || (b.status === "not_connected" ? "The bill is not connected yet." : "The bill for this month could not be read.") }));
    } else {
      const pool = b.pool.length ? "Shared costs: " + b.pool.map(p => `${p.label.toLowerCase()} ${C().money(p.cents)}`).join(", ") + ". Split: " + b.splits[b.settings.split].toLowerCase() + "." : "There are no shared costs this month.";
      parts.push(el("div", { class: "sb-top" }, el("div", null, el("span", { class: "glance-label", text: `${b.month.label}${b.month.so_far ? " so far" : ""}` }), el("div", { class: "sb-billed", text: money(b.billed) })),
        el("p", { class: "muted sb-pool", text: pool })));
      if (!b.adds_up) parts.push(el("div", { class: "notice error", text: "The statements do not add up to the amount billed. Tell the CostLens team; do not use this month for chargeback." }));
      parts.push(b.rows.length ? table(b) : el("div", { class: "notice neutral", text: "This business group has no groups yet." }));
      const actions = [el("a", { class: "btn", href: `/api/showback.csv?month=${encodeURIComponent(b.month.key)}${b.closed ? "" : "&group=" + encodeURIComponent(b.group)}`, download: `${b.closed ? "chargeback" : "showback"}-${b.month.key}.csv`, text: "Download for finance" })];
      if (b.can_edit && !b.closed && !b.month.so_far && b.adds_up && b.group === b.settings.group) actions.push(button(`Close ${b.month.label} as chargeback`, async () => {
        try { await U().api("/api/showback/close", { method: "POST", body: { month: b.month.key } }); U().toast(`${b.month.label} is closed`); render(); } catch (e) { U().toast(e.message); }
      }));
      if (b.can_edit && b.closed) actions.push(button("Reopen this month", async () => {
        try { await U().api("/api/showback/reopen", { method: "POST", body: { month: b.month.key } }); U().toast(`${b.month.label} is open again`); render(); } catch (e) { U().toast(e.message); }
      }, "btn-ghost"));
      if (b.can_edit && !b.closed && !state.settings) actions.push(button("Settings", () => { state.settings = true; draw(root, b); }, "btn-ghost"));
      parts.push(el("div", { class: "card-foot sb-actions" }, actions));
      if (b.can_edit && !b.closed && state.settings) parts.push(settings(b));
      parts.push(U().how("How this is worked out", (b.how || []).join(" ")));
    }
    root.replaceChildren(...parts);
  }

  window.CostLensShowback = { render };
})();
