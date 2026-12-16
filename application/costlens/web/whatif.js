/* What-if: the monthly cost of anything in the bill, now and after a change. The server does all the arithmetic; this file shows it
   and sends back the chosen change. All text is inserted with textContent. Nothing is changed in AWS. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const ROWS = 12;
  const CHANGES = [["stop", "Stop it"], ["delete", "Delete it"], ["hours", "Switch it off for some hours"], ["percent", "Use less or more"], ["type", "Switch its type or size"], ["region", "Move it to another Region"]];
  const zone = () => -new Date().getTimezoneOffset();
  const clean = s => { const out = { filters: s.filters || {}, topic: s.topic || "", label: s.label || "", words: s.words || [], items: s.items === undefined ? null : s.items, action: s.action || "stop", zone: zone() };
    ["off", "percent", "to"].forEach(k => { if (s[k] !== null && s[k] !== undefined) out[k] = s[k]; }); return out; };

  function pick(label, value, options, change) {
    const id = "w" + Math.random().toString(36).slice(2, 9);
    const s = el("select", { id, onchange: e => change(e.target.value) }, options.map(([v, t]) => el("option", { value: v, text: t })));
    s.value = value;
    return el("div", { class: "ctl" }, el("label", { for: id, text: label }), s);
  }
  const hour = h => `${String(h).padStart(2, "0")}:00`;

  async function render(holder, scenario, opts) {
    opts = opts || {};
    const token = holder._whatif = {};
    let all = false;
    holder.replaceChildren(el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), "Reading what is still running from your bill…"));
    await load(clean(scenario), opts.question);

    async function load(next, question) {
      const card = holder.querySelector(".whatif");
      if (card) card.classList.add("loading");
      const turn = token.turn = {};
      let r;
      try { r = await U().api("/api/whatif", { method: "POST", body: { scenario: next, ...(question ? { question, conversation_id: U().state.conversationId } : {}) } }); }
      catch (e) {
        if (holder._whatif !== token || token.turn !== turn) return;
        if (card) { card.classList.remove("loading"); U().toast(e.message); draw(token.last); return; }
        holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => render(holder, scenario, opts) })));
        return;
      }
      if (holder._whatif !== token || token.turn !== turn) return; // a newer change is on its way
      if (r.conversation_id) U().state.conversationId = r.conversation_id;
      token.last = r;
      if (opts.onScenario) opts.onScenario(r.scenario);
      draw(r);
    }

    function draw(r) {
      const s = r.scenario, t = r.totals, off = s.off || { night: true, weekend: false, start: 20, end: 8 };
      const change = patch => { const next = Object.assign({}, s, patch); ["off", "percent", "to"].forEach(k => { if (!({ hours: "off", percent: "percent", type: "to", region: "to" }[next.action] === k)) delete next[k]; }); load(clean(next)); };
      const start = action => change({ stop: { action }, delete: { action }, hours: { action, off }, percent: { action, percent: -30 },
        type: { action, to: r.choices && r.choices.length ? r.choices[0].to : "smaller" }, region: { action, to: r.regions.find(x => !r.regions_now.includes(x)) } }[action]);
      const controls = el("div", { class: "controls" }, pick("Change", s.action, (s.action === "none" ? [["none", "Choose a change…"]] : []).concat(CHANGES), start));
      if (s.action === "hours") {
        const mode = off.night && off.weekend ? "both" : off.weekend ? "weekend" : "night", hours = Array.from({ length: 24 }, (_, h) => [String(h), hour(h)]);
        controls.append(pick("Off", mode, [["night", "Every night"], ["weekend", "Weekends"], ["both", "Nights and weekends"]], v => change({ off: Object.assign({}, off, { night: v !== "weekend", weekend: v !== "night" }) })));
        if (off.night) controls.append(pick("From", String(off.start), hours, v => change({ off: Object.assign({}, off, { start: +v }) })), pick(`Until (${r.zone})`, String(off.end), hours, v => change({ off: Object.assign({}, off, { end: +v }) })));
      }
      if (s.action === "percent") {
        const field = el("input", { type: "number", min: "-100", max: "1000", step: "1", value: String(s.percent), id: "whatifPercent" });
        field.addEventListener("change", () => { const n = Math.round(Number(field.value)); if (Number.isFinite(n)) change({ percent: Math.max(-100, Math.min(1000, n)) }); });
        controls.append(el("div", { class: "ctl" }, el("label", { for: "whatifPercent", text: "Change in %" }), field));
      }
      if (s.action === "type") {
        const known = (r.choices || []).map(c => [c.to, c.name[0].toUpperCase() + c.name.slice(1)]);
        const list = known.some(([v]) => v === s.to) ? known : known.concat([[s.to, s.to]]);
        controls.append(pick("Switch to", s.to, r.has_type ? list.concat([["", "Another type…"]]) : list, v => { if (v) change({ to: v }); else other(); }));
        const other = () => {
          const field = el("input", { type: "text", placeholder: "for example t3.micro", "aria-label": "New type" });
          controls.append(el("form", { class: "ctl whatif-type", onsubmit: e => { e.preventDefault(); if (field.value.trim()) change({ to: field.value.trim().toLowerCase() }); } }, el("label", { text: "New type" }), el("span", {}, field, el("button", { class: "btn", type: "submit", text: "Apply" }))));
          field.focus();
        };
      }
      if (s.action === "region") controls.append(pick("Move to", s.to, r.regions.map(x => [x, x]), v => change({ to: v })));

      const answered = r.state === "ok" && s.action !== "none";
      const word = t && t.more ? "More" : "Saving";
      const kpis = t && r.count ? el("div", { class: "kpis" }, U().kpi("Now, a month", t.now, `${r.count} item${r.count === 1 ? "" : "s"} still running`), answered ? U().kpi("After, a month", t.after) : null,
        answered ? U().kpi(word + " a month", t.saving, "", t.more ? "up" : "down") : null, answered ? U().kpi(word + " a year", t.year) : null, answered ? U().kpi("Rest of this month", t.rest_of_month, "If you do it today") : null) : null;
      const bar = (label, value, share, cls) => { const fill = el("span", { class: "whatif-fill " + cls }); fill.style.width = Math.max(share, share ? 0.5 : 0) + "%";
        return el("div", { class: "whatif-bar" }, el("span", { text: label }), el("span", { class: "whatif-track" }, fill), el("b", { text: value })); };
      const bars = answered && r.count ? el("div", { class: "whatif-bars", role: "img", "aria-label": `Now ${t.now} a month, after ${t.after} a month` }, bar("Now", t.now, t.now_share, "now"), bar("After", t.after, t.after_share, "after")) : null;
      const copy = () => navigator.clipboard.writeText([r.title, "", r.lead, ...r.notes.map(n => "- " + n), ...r.checks.map(c => `- ${c.name}: ${c.text}`), "", "Estimate from the last 30 days of the AWS bill, before credits and tax. CostLens."].join("\n"))
        .then(() => U().toast("Copied"), () => U().toast("The browser did not allow copying."));
      const card = el("section", { class: "card dash whatif", "data-state": r.state, "aria-label": r.title },
        el("div", { class: "card-head" }, el("div", {}, el("h3", { class: "dash-title", text: r.title }), el("p", { class: "dash-lead", "aria-live": "polite", text: r.lead })),
          el("div", { class: "card-actions" }, el("button", { class: "btn-ghost", type: "button", text: "Copy", onclick: copy }))),
        r.notes.length ? el("ul", { class: "dash-points whatif-notes" }, r.notes.map(n => el("li", { text: n }))) : null,
        r.items.length ? controls : null, kpis, bars,
        r.checks.length ? el("div", { class: "whatif-checks" }, el("h4", { text: "Check this first" }), el("dl", {}, r.checks.map(c => el("div", {}, el("dt", { text: c.name }), el("dd", { text: c.text }))))) : null,
        r.items.length ? table(r, change, answered) : null,
        r.ended && r.ended.length ? el("details", { class: "whatif-ended" }, el("summary", { text: `Already stopped: ${r.ended_count}` }), el("ul", {}, r.ended.map(e => el("li", { text: `${e.name} (${e.service}), last charged ${e.last}, ${e.cost} in the last 30 days` }))),
          r.ended_count > r.ended.length ? el("p", { class: "muted", text: `And ${r.ended_count - r.ended.length} more.` }) : null) : null,
        el("div", { class: "dash-foot" }, "An estimate from the last 30 days of your AWS bill", r.data_through ? ` (up to ${U().fmtDate(r.data_through)}, ${r.data_through.slice(11, 13)}:00 UTC)` : "", ", before credits and tax. CostLens does not change anything in AWS."));
      holder.replaceChildren(card);
    }

    function table(r, change, answered) {
      const s = r.scenario, box = el("div", { class: "tbl-wrap whatif-items" });
      const chosen = () => r.items.filter(i => i.picked).map(i => i.id);
      const toggle = (id, on) => change({ items: on ? chosen().concat([id]) : chosen().filter(x => x !== id) });
      const some = r.items.some(i => i.picked), every = r.items.every(i => i.picked);
      const head = el("input", { type: "checkbox", "aria-label": "Choose all items", onchange: e => change({ items: e.target.checked ? r.items.map(i => i.id) : [] }) });
      head.checked = every; head.indeterminate = some && !every;
      const paint = () => {
        const shown = all ? r.items : r.items.slice(0, ROWS), hidden = r.items.length - shown.length;
        box.replaceChildren(el("table", { class: "tbl" },
          el("thead", {}, el("tr", {}, el("th", {}, head), el("th", { text: "Item" }), el("th", { class: "num", text: "Now" }), answered ? el("th", { class: "num", text: "After" }) : null, answered ? el("th", { class: "num", text: "Saving" }) : null)),
          el("tbody", {}, shown.map(i => {
            const tick = el("input", { type: "checkbox", "aria-label": `Include ${i.name}`, onchange: e => toggle(i.id, e.target.checked) });
            tick.checked = i.picked;
            return el("tr", { class: i.picked ? "" : "off" }, el("td", {}, tick),
              el("td", {}, el("b", { text: i.name, title: i.resource || i.name }), el("small", { text: [i.kind === "Use" ? i.service : i.kind, i.region].filter(Boolean).join(" · ") + (i.picked && i.why ? ". " + i.why : "") })),
              el("td", { class: "num", text: i.now }), answered ? el("td", { class: "num", text: i.picked ? i.after : "–" }) : null,
              answered ? el("td", { class: "num " + (i.picked && i.better > 0 ? "down" : i.picked && i.better < 0 ? "up" : ""), text: i.picked && i.better ? i.saving : "–" }) : null);
          }))),
          hidden ? el("button", { class: "btn-ghost", type: "button", text: `Show ${hidden} more`, onclick: () => { all = true; paint(); } }) : null);
      };
      paint();
      return box;
    }
  }

  // The What-if tab: ask in words, or choose from what is running now.
  function page() {
    const root = document.getElementById("whatifPage"), holder = el("div"), note = el("div");
    const field = el("input", { type: "text", maxlength: "300", placeholder: "What if I stop… switch off at night… move to…", "aria-label": "What if" });
    const go = async text => {
      field.value = text;
      note.replaceChildren();
      try {
        const plan = await U().api("/api/dashboard/plan", { method: "POST", body: { question: /^\s*what\b|\bif\b/i.test(text) ? text : "What if I " + text } });
        if (plan.status === "whatif") return render(holder, plan.scenario);
        note.replaceChildren(el("div", { class: "notice neutral", text: "Say what you would change, for example: What if I stop EC2 at night?" }));
      } catch (e) { note.replaceChildren(el("div", { class: "notice error", text: e.message })); }
    };
    root.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "What-if" }), el("p", { class: "muted", text: "See what a change would do to your bill before you make it. It works for everything you pay AWS for." })),
      el("form", { class: "whatif-ask", onsubmit: e => { e.preventDefault(); if (field.value.trim()) go(field.value.trim()); } }, field, el("button", { class: "btn", type: "submit", text: "Show me" })),
      el("div", { class: "followups" }, ["What if I stop EC2 at night and on weekends?", "What if I delete the public IP addresses?", "What if I stop CloudTrail?", "What if Bedrock usage doubles?"].map(q => el("button", { class: "followup", type: "button", text: q, onclick: () => go(q) }))),
      note, holder);
    render(holder, { action: "stop", items: [], label: "" });
  }

  window.CostLensWhatIf = { render, page };
})();
