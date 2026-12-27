/* Who did what: changes in every account, from the organisation trail. The server writes every sentence; this file shows them and lets
   a person ask more. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const ROWS = 15;
  const waiting = text => el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), text);
  const local = iso => new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const written = text => el("div", { class: "whatif-text" }, U().localTimes(text).split(/\n+/).filter(t => t.trim()).map(line => el("p", { class: /^\s*[-•*]\s/.test(line) ? "point" : "", text: line.replace(/^\s*[-•*]\s+/, "").replace(/\*\*/g, "") })));

  async function render(holder, question, opts) {
    opts = opts || {};
    holder.replaceChildren(waiting(U().state.cloud === "azure" || U().state.cloud === "gcp" ? "Reading the activity log…" : "Reading the activity records of every account…"));
    let r;
    try { r = await U().api("/api/activity", { method: "POST", body: { question, last: opts.last || null, conversation_id: U().state.conversationId } }); }
    catch (e) { holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: () => render(holder, question, opts) }))); return; }
    if (r.conversation_id) U().state.conversationId = r.conversation_id;
    if (r.status !== "ok") { holder.replaceChildren(el("div", { class: "notice neutral", text: r.lead })); return; }
    const shown = { filters: r.filters, named: r.named, any_time: r.any_time };
    if (opts.onActivity) opts.onActivity(shown);
    const log = el("div", { class: "whatif-log", "aria-live": "polite" }), list = el("div", { class: "tbl-wrap activity-list" });
    const field = el("input", { type: "text", maxlength: "500", placeholder: "Ask more, for example: what else did they change that day?", "aria-label": "Ask about this activity" }), send = el("button", { class: "btn", type: "submit", text: "Ask" });
    const ask = async (q, opening) => {
      const spot = el("div", { class: "whatif-answer" }, opening ? null : el("p", { class: "whatif-q", text: q }), waiting("Checking the records…"));
      log.append(spot);
      send.disabled = true;
      let text;
      try { const a = await U().api("/api/activity/ask", { method: "POST", body: { question: q, about: question, last: opts.last || null, first: opening, conversation_id: U().state.conversationId } });
        if (a.conversation_id) U().state.conversationId = a.conversation_id; text = a.message; } catch (e) { text = "The answer is not available: " + e.message; }
      send.disabled = false;
      spot.lastChild.replaceWith(written(text));
    };
    const live = r.talk !== false && U().state.status && U().state.status.model && U().state.status.model.mode === "model";  // Azure and Google Cloud: the list, without the written analysis
    let all = false;
    const paint = () => {
      const rows = all ? r.changes : r.changes.slice(0, ROWS), rest = r.changes.length - rows.length;
      list.replaceChildren(...[el("table", { class: "tbl" },
        el("thead", {}, el("tr", {}, ["When", "Who", "What", "Where"].map(t => el("th", { text: t })))),
        el("tbody", {}, rows.map(c => el("tr", { class: c.failed ? "failed" : "" },
          el("td", { text: local(c.time), title: c.time }),
          el("td", {}, el("b", { text: c.who }), el("small", { text: "through " + c.how })),
          el("td", {}, el("span", { text: `${c.did} ${c.what}`.trim() }), c.failed ? el("small", { class: "up", text: "Failed: " + c.failed }) : null,
            c.parts.length ? el("details", {}, el("summary", { text: `${c.parts.length + c.more} change${c.parts.length + c.more === 1 ? "" : "s"} inside` }), el("ul", {}, c.parts.map(p => el("li", { text: p }))), c.more ? el("p", { class: "muted", text: `And ${c.more} more.` }) : null) : null),
          el("td", {}, el("span", { text: c.account }), el("small", { text: c.region })))))),
        rest > 0 ? el("button", { class: "btn-ghost", type: "button", text: `Show ${rest} more`, onclick: () => { all = true; paint(); } }) : null].filter(Boolean));
    };
    if (r.changes.length) paint();
    holder.replaceChildren(el("section", { class: "card dash activity", "aria-label": "Activity" },
      el("div", { class: "card-head" }, el("div", {}, el("h3", { class: "dash-title", text: "Who did what" }), el("p", { class: "dash-lead", text: U().localTimes(r.lead) }))),
      r.notes.length ? el("ul", { class: "dash-points whatif-notes" }, r.notes.map(n => el("li", { text: n }))) : null,
      live ? el("div", { class: "whatif-talk" }, el("h4", { text: "Analysis" }), log,
        el("form", { class: "whatif-ask", onsubmit: e => { e.preventDefault(); const q = field.value.trim(); if (q && !send.disabled) { field.value = ""; ask(q, false); } } }, field, send),
        el("p", { class: "muted", text: "Written by AI from the activity records. It can search them again, but it cannot change anything." })) : null,
      r.changes.length ? list : null,
      r.total > r.changes.length ? el("p", { class: "muted activity-note", text: `The newest ${r.changes.length} of ${r.total} changes are listed.` }) : null,
      el("div", { class: "dash-foot", text: r.coverage + " Times are in your time zone." })));
    if (live) ask(question, true);
  }

  window.CostLensActivity = { render };
})();
