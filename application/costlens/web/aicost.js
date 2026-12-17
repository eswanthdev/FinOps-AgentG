/* AI costs: the full AI bill, what was paid while no model was called, whether prompt caching pays, and who owns it. The server does
   all the arithmetic; this file shows it. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const PERIODS = [30, 60, 90];
  const SECTIONS = ["bill", "parts", "idle", "answers", "cache", "owners"];
  const STATE = { saving: ["Saving money", "st-on_track"], losing: ["Losing money", "st-failed"], even: ["No difference", "st-dismissed"], unknown: ["Not enough data", "st-dismissed"] };
  const waiting = text => el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), text);
  const when = iso => new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const bar = (level, cls) => { const fill = el("span", { class: "ai-fill " + (cls || "") }); fill.style.width = Math.max(level / 10, level ? 0.6 : 0) + "%"; return el("span", { class: "ai-track", "aria-hidden": "true" }, fill); };
  const section = (id, title, sub, ...rest) => el("section", { class: "card ai-section", "data-section": id, "aria-label": title }, el("h3", { text: title }), sub ? el("p", { class: "ai-sub", text: sub }) : null, ...rest);

  function bill(r) {
    const near = r.bill.around;
    return section("bill", "The full AI bill", r.bill.ratio || "Every AI charge, by what it was for.",
      el("div", { class: "ai-rows" }, r.bill.rows.map(x => el("div", { class: "ai-row" }, el("div", { class: "ai-name" }, el("b", { text: x.name }), el("small", { text: x.about })), bar(x.level, x.id === "tokens" ? "tokens" : ""), el("b", { class: "ai-num", text: x.cost }), el("span", { class: "ai-num muted", text: x.share })))),
      el("div", { class: "ai-near" }, el("h4", { text: "Other AWS cost around your AI apps" }),
        near.length ? el("p", { class: "ai-sub", text: `${r.bill.around_total} more. These are not AI charges, so they are not in the total above. They are linked by name: the value of the ${r.bill.app_tag} appears in the name of the app that calls the AI.` })
          : el("p", { class: "ai-sub", text: r.bill.app_tag ? `No value of the ${r.bill.app_tag} appears in the name of an app that calls AI, so nothing can be linked yet.` : "Tag your resources with app, or make a virtual tag called App, to see the servers, databases and storage around each AI app." }),
        near.length ? el("ul", { class: "ai-apps" }, near.map(a => el("li", {}, el("b", { text: a.app }), el("b", { class: "ai-num", text: a.cost }), el("small", { text: a.services.map(s => `${s.name} ${s.cost}`).join(" · ") }), el("small", { text: "Called by " + a.callers.join(", ") })))) : null));
  }

  // One line that opens: a part with its sub-parts, or an agent with its parts.
  const opens = (cls, name, about, x, more, tint) => el("details", { class: "ai-open " + cls }, el("summary", {}, el("span", { class: "ai-row" }, el("span", { class: "ai-name" }, el("b", { text: name }), about ? el("small", { text: about }) : null), bar(x.level, tint), el("b", { class: "ai-num", text: x.cost }), el("span", { class: "ai-num muted", text: x.share }))), more);
  const subparts = p => el("ul", { class: "ai-subs" }, p.subs.map(s => el("li", {}, el("div", { class: "ai-name" }, el("b", { text: s.name }), s.why ? el("small", { text: s.why }) : null), el("span", { class: "ai-used", text: s.used || "" }), el("b", { class: "ai-num", text: s.cost }), el("span", { class: "ai-num muted", text: s.share }))));
  const tint = p => p.id === "model" ? "tokens" : "";

  function parts(r) {
    const p = r.parts;
    if (!p) return section("parts", "Where the money goes in each agent", "No agent and no app that calls an AI model was billed in this period.");
    return section("parts", "Where the money goes in each agent", p.lead,
      el("div", { class: "ai-group" }, el("h4", { text: "By part" }), p.parts.map(x => opens("ai-part", x.name, x.about, x, subparts(x), tint(x))),
        p.unused.length ? el("p", { class: "ai-sub", text: "Not charged in this period: " + p.unused.join(", ") + "." }) : null),
      el("div", { class: "notice neutral ai-harness" }, el("div", {}, el("b", { text: "And the harness? " }), "AWS does not charge for it. It runs the loop: think, use a tool, think again. Each loop is paid for in the parts above, most of all in Model and Runtime.")),
      el("div", { class: "ai-group" }, el("h4", { text: "By agent" }), p.agents.map(a => opens("ai-agent", a.name, [a.where, a.parts.slice(0, 3).map(x => `${x.name} ${x.cost}`).join(", ")].filter(Boolean).join(" · "), a,
        el("div", { class: "ai-inside" }, a.finding ? el("p", { class: "ai-sub ai-finding", text: a.finding }) : null, a.note ? el("p", { class: "ai-sub", text: a.note }) : null, a.parts.map(x => el("div", { class: "ai-inner" }, el("h5", {}, el("span", { text: x.name }), el("span", { text: `${x.cost} · ${x.share}` })), subparts(x)))))),
        p.more ? el("p", { class: "ai-note", text: `And ${plural(p.more, "smaller agent or app")}: ${p.more_cost}.` }) : null,
        p.rest ? el("p", { class: "ai-note", text: `${p.rest} more is spread over many very small charges that are not listed.` }) : null),
      el("p", { class: "ai-note", text: "A model call or tool belongs to an agent when their names match. " + (p.logs ? `Observability (${p.logs}) is charged by CloudWatch, so it is not in the AI cost at the top. ` : "") + "Servers and databases around an agent are not included here." }));
  }

  function chart(r) {
    const days = r.idle.chart, parts = [["idle", "Agents running, no model called"], ["busy", "Agents running, model called"], ["rest", "Tokens and other AI"]];
    const cols = days.map(d => {
      const detail = parts.filter(([k]) => d[k].level || d[k].cost !== "$0.00").map(([k, t]) => `${t}: ${d[k].cost}`).join(", ");
      return el("div", { class: "ai-col", title: `${U().fmtDate(d.day)}: ${d.total}${detail ? ". " + detail : ""}` }, parts.map(([k]) => { const s = el("span", { class: "ai-" + k }); s.style.height = d[k].level / 10 + "%"; return s; }));
    });
    return el("figure", { class: "ai-chart" },
      el("ul", { class: "ai-legend" }, parts.map(([k, t]) => el("li", {}, el("i", { class: "ai-" + k }), t))),
      el("div", { class: "ai-cols", role: "img", "aria-label": `AI cost per day. ${r.idle.cost} was paid on ${plural(r.idle.days, "day")} when agents ran and no model was called.` }, cols),
      el("div", { class: "ai-axis" }, el("span", { text: U().fmtDate(days[0].day) }), days.length > 1 ? el("span", { text: U().fmtDate(days[days.length - 1].day) }) : null));
  }

  function idle(r) {
    const i = r.idle;
    if (!i.has_agents) return section("idle", "Paid while idle", "No agent runtime was billed in this period. Model calls cost nothing while nobody uses them.");
    return section("idle", "Paid while idle", i.days ? `${i.cost} of ${i.running} (${i.share}) was paid on ${plural(i.days, "day")} when agents were running and no model was called.` : `Agents cost ${i.running}. On every full day that they ran, a model was called too.`,
      chart(r),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Agent" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "While idle" }), el("th", { class: "num", text: "Idle days" }))),
        el("tbody", {}, i.agents.map(a => el("tr", {}, el("td", {}, el("b", { text: a.name, title: a.id }), el("small", { text: `${a.account} · last charged ${U().fmtDate(a.last)}${a.stopped ? ", not billed since" : ""}` })),
          el("td", { class: "num", text: a.cost }), el("td", { class: "num" + (a.idle_days ? " up" : ""), text: a.idle_days ? a.idle : "–" }), el("td", { class: "num", text: `${a.idle_days} of ${a.days}` })))))),
      el("p", { class: "ai-note", text: "A day is idle when the account was billed for no model call at all. An agent can still do other work on such a day, so check before you switch it off. The newest day is never counted, because AWS is still adding to it." }));
  }

  function answers(r) {
    const a = r.answers, title = "What one answer costs";
    if (!a || a.status !== "ok") return section("answers", title, a ? a.reason : "CostLens wrote no AI answer in this period.");
    const many = (n, one, more) => `${n} ${n === 1 ? one : more}`;
    const fact = (label, value, note) => el("div", {}, el("span", { text: label }), el("strong", { text: value }), note ? el("small", { text: note }) : null);
    const tries = a.failed.count ? `${many(a.failed.count, "try", "tries")} failed${a.failed.unknown ? `, and the cost of ${a.failed.unknown === a.failed.count ? (a.failed.count === 1 ? "it" : "them") : a.failed.unknown} was not recorded` : ` and cost ${a.failed.cost}`}.` : "No try failed.";
    const notes = [tries, a.code ? `${many(a.code, "question was", "questions were")} answered by code alone, with no AI cost.` : null,
      a.rated ? `${many(a.bad.count, "answer was", "answers were")} marked as bad (${a.bad.cost}).` : "Nobody has marked an answer as good or bad yet. Use the buttons under an answer, so that this shows the cost of a good answer.",
      a.approximate ? `${many(a.approximate, "older answer is", "older answers are")} priced at an average, because the kinds of text were not recorded then.` : null,
      a.unpriced ? `${many(a.unpriced, "answer is", "answers are")} left out, because the bill does not show the price of the model yet.` : null].filter(Boolean);
    return section("answers", title, a.lead,
      el("div", { class: "ai-facts" }, fact("Typical answer", a.typical), fact("Dearest answer", a.dearest), a.thousand ? fact("1,000 answers", a.thousand, "at this average") : null,
        a.check ? fact("Bill explained by these answers", a.check.share, a.check.over ? `Recorded ${a.check.explained}, billed ${a.check.billed}` : `${a.check.explained} of ${a.check.billed} on ${plural(a.check.days, "full day")}`) : null),
      el("div", { class: "ai-rows" }, el("h4", { text: "What you pay for in an answer" }), a.parts.map(x => el("div", { class: "ai-row" }, el("div", { class: "ai-name" }, el("b", { text: x.name })), bar(x.level, "tokens"), el("b", { class: "ai-num", text: x.cost }), el("span", { class: "ai-num muted", text: x.share })))),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Kind of question" }), ["Answers", "Each", "Total", "Tokens each", "Seconds"].map(t => el("th", { class: "num", text: t })))),
        el("tbody", {}, a.kinds.map(k => el("tr", {}, el("td", {}, el("b", { text: k.name })), [String(k.answers), k.each, k.total, k.tokens, k.seconds].map(t => el("td", { class: "num", text: t }))))))),
      el("details", { class: "ai-dear" }, el("summary", { text: `The ${a.dear.length === 1 ? "dearest answer" : a.dear.length + " dearest answers"}` }), el("ul", {}, a.dear.map(d => el("li", {}, el("b", { text: d.cost }), el("span", { text: d.question || `A question by another person (${d.kind})` }), el("small", { text: `${when(d.time)} · ${d.tokens} tokens · ${d.seconds} seconds` }))))),
      el("ul", { class: "ai-sub ai-list" }, notes.map(n => el("li", { text: n }))),
      el("p", { class: "ai-note", text: "These are the answers that CostLens itself wrote, at the token prices in your bill. Hosting and data reads are not included." + (a.check && !a.check.over && a.check.share !== "100%" ? " The rest of the bill can be tests, failed tries or other work of the same app." : "") }));
  }

  function cache(r) {
    const rows = r.cache.rows;
    if (!rows.length) return section("cache", "Is prompt caching paying off?", "No model in this bill used a prompt cache in this period.");
    const lead = r.cache.saved === null ? "The bill does not show enough to compare." : r.cache.state === "losing" ? `Caching cost ${r.cache.saved} more than sending the same text without it.` : `Caching saved ${r.cache.saved} against sending the same text without it.`;
    return section("cache", "Is prompt caching paying off?", lead,
      el("div", { class: "ai-cache" }, rows.map(c => el("article", { "data-state": c.state },
        el("div", { class: "kc-head" }, el("h4", { text: c.model }), el("span", { class: "status-pill " + STATE[c.state][1], text: STATE[c.state][0] })),
        el("small", { class: "muted", text: [c.place, c.tier].filter(Boolean).join(" · ") }),
        c.state === "unknown" ? el("p", { class: "ai-sub", text: "The bill has no uncached text for this model, so its normal price is not known." }) : el("dl", {},
          el("div", {}, el("dt", { text: c.state === "losing" ? "Lost" : "Saved" }), el("dd", { class: c.state === "losing" ? "up" : "down", text: `${c.saved.replace("-", "")}${c.share ? ` (${c.share})` : ""}` })),
          el("div", {}, el("dt", { text: "Prompt cost with cache" }), el("dd", { text: c.paid })), el("div", {}, el("dt", { text: "Without cache" }), el("dd", { text: c.plain })),
          el("div", {}, el("dt", { text: "Text reused" }), el("dd", { text: c.reused }))),
        c.recent && c.recent.length > 1 ? el("p", { class: "ai-sub", text: "Reused by day: " + c.recent.map(d => `${U().fmtDate(d.day)} ${d.reused}`).join(" · ") }) : null))),
      el("p", { class: "ai-note", text: "Storing text for reuse costs more than sending it once. It pays off only when the same text is read again. Prices come from your own bill." }));
  }

  function owners(r) {
    const o = r.owners;
    return section("owners", "Who owns it?", `${o.unowned} (${o.unowned_share}) of AI cost has no owner.`,
      o.teams.length ? el("ul", { class: "ai-teams" }, o.teams.map(t => el("li", {}, el("b", { text: t.name }), el("span", { text: `${t.cost} · ${t.share}` })))) : null,
      o.unowned_share !== "0%" ? el("div", { class: "notice neutral ai-fix" }, el("div", { text: o.tag ? `The owner comes from the ${o.tag}. Most AI charges carry no AWS tag, so use a virtual tag with the field AI caller or Resource ID.` : "Make a virtual tag called Team, with the field AI caller or Resource ID, to give each AI app an owner." }),
        el("button", { class: "btn-ghost", type: "button", text: "Open Virtual tags", onclick: () => U().showView("virtual") })) : null,
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Caller or agent" }), el("th", { text: "Owner" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "Share" }))),
        el("tbody", {}, o.rows.map(w => el("tr", {}, el("td", {}, el("b", { text: w.name, title: w.id }), el("small", { text: `${w.what} · ${w.account}` })), el("td", { class: w.owner ? "" : "muted", text: w.owner || "No owner" }), el("td", { class: "num", text: w.cost }), el("td", { class: "num", text: w.share })))))),
      o.more ? el("p", { class: "ai-note", text: `And ${plural(o.more, "smaller caller")}.` }) : null);
  }

  const DRAW = { bill, parts, idle, answers, cache, owners };

  // only: one section, for an answer in the Ask tab.
  async function render(holder, opts) {
    opts = opts || {};
    const token = holder._aicost = {};
    let days = opts.days || 30;
    await load();
    async function load() {
      const turn = token.turn = {};
      if (holder.firstChild && holder.querySelector(".ai-page")) holder.querySelector(".ai-page").classList.add("loading");
      else holder.replaceChildren(waiting("Reading AI charges from your bill…"));
      let r;
      try { r = await U().api("/api/ai-costs?days=" + days); }
      catch (e) {
        if (holder._aicost !== token || token.turn !== turn) return;
        holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: load })));
        return;
      }
      if (holder._aicost !== token || token.turn !== turn) return; // another period was chosen meanwhile
      draw(r);
    }
    function draw(r) {
      const periods = el("div", { class: "ai-periods", role: "group", "aria-label": "Period" }, PERIODS.map(d => el("button", { class: "ai-period" + (d === days ? " active" : ""), type: "button", "aria-pressed": String(d === days), text: `${d} days`, onclick: () => { days = d; load(); } })));
      if (r.status !== "ok") { holder.replaceChildren(el("div", { class: "ai-page" }, periods, el("div", { class: "notice neutral", text: r.reason }))); return; }
      const show = opts.only ? [opts.only] : SECTIONS;
      holder.replaceChildren(el("div", { class: "ai-page" }, periods,
        el("p", { class: "ai-lead", "aria-live": "polite", text: r.lead }),
        el("div", { class: "ai-tiles" }, r.tiles.map(t => el("div", { class: "card ai-tile", "data-tile": t.id }, el("span", { text: t.label }), el("strong", { class: t.value ? "" : "none", text: t.value || "—" }), el("small", { text: t.note })))),
        show.map(s => DRAW[s](r)),
        el("p", { class: "dash-foot ai-foot", text: `Source: AWS billing data (CUR 2.0), ${U().fmtDate(r.start)} to ${U().fmtDate(r.data_through)}. Usage before credits and tax.` }),
        el("div", { class: "followups" }, opts.only ? el("button", { class: "followup", type: "button", text: "Open AI costs", onclick: () => U().showView("aicost") }) : null,
          ["What if Bedrock usage doubles?", "AI cost by model"].map(q => el("button", { class: "followup", type: "button", text: q, onclick: () => window.CostLens.ask(q) })))));
    }
  }

  function page() {
    const root = document.getElementById("aicostPage"), holder = el("div");
    root.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "AI costs" }), el("p", { class: "muted", text: "What AI really costs: the model tokens, and everything you pay around them." })), holder);
    render(holder);
  }

  window.CostLensAiCost = { render, page };
})();
