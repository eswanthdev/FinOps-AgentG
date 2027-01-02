/* AI costs: the full AI bill, what was paid while no model was called, whether prompt caching pays, and who owns it. The server does
   all the arithmetic; this file shows it. All text is inserted with textContent. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const PERIODS = [7, 30, 60, 90];
  const ALL = [["bill", "What it pays for"], ["parts", "Agents"], ["idle", "Idle time"], ["answers", "Cost per answer"], ["cache", "Caching"], ["owners", "Owners"]];
  // Azure: models and services in place of AgentCore's agents; reserved capacity in place of agent runtimes. CostLens's own answers run on AWS.
  const AZURE = [["bill", "What it pays for"], ["models", "Models"], ["services", "Services"], ["idle", "Reserved capacity"], ["cache", "Caching"], ["owners", "Owners"]];
  const GCP = AZURE.filter(([id]) => id !== "idle");  // Google Cloud: the bill cannot show whether capacity paid by the hour was used
  let SECTIONS = ALL;
  const az = r => r.cloud === "azure";
  const cloudOf = r => ({ azure: "Azure", gcp: "Google Cloud" })[r.cloud] || "AWS";
  const azure = r => r.cloud === "azure" || r.cloud === "gcp";  // Azure and GCP: no agent runtimes; the bill's resources are the callers
  const gcp = r => r.cloud === "gcp";
  const STATE = { saving: ["Saving money", "st-on_track"], losing: ["Losing money", "st-failed"], even: ["No difference", "st-dismissed"], unknown: ["Not enough data", "st-dismissed"] };
  const waiting = text => el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), text);
  const when = iso => new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const bar = (level, cls) => { const fill = el("span", { class: "ai-fill " + (cls || "") }); fill.style.width = Math.max(level / 10, level ? 0.6 : 0) + "%"; return el("span", { class: "ai-track", "aria-hidden": "true" }, fill); };
  const how = (...lines) => U().how("How this is worked out", ...lines);
  const section = (id, title, sub, ...rest) => el("section", { class: "card ai-section", "data-section": id, "aria-label": title }, el("h3", { text: title }), sub ? el("p", { class: "ai-sub", text: sub }) : null, ...rest);

  const HUES = { tokens: 1, memory: 2, cpu: 4, tools: 3, reserved: 2, hosting: 4 };
  // Azure: the other kinds take the colours that are left, in the order of the list, so no colour is used twice.
  let KINDS = [];
  const free = () => [3, 5, 6, 7, 8, 2, 4, 1].filter(h => !KINDS.some(k => HUES[k] === h));
  const hue = (id, n) => `var(--c${HUES[id] || (KINDS.length ? free()[KINDS.filter(k => !HUES[k]).indexOf(id)] || 8 : 5 + n % 4)})`;
  const dot = colour => { const i = el("i", { class: "swatch" }); i.style.background = colour; return i; };

  function bill(r) {
    const near = r.bill.around, rows = r.bill.rows;
    KINDS = azure(r) ? rows.map(x => x.id) : [];
    const strip = el("div", { class: "ai-strip", "aria-hidden": "true" }, rows.filter(x => x.level > 0).map(x => { const s = el("i", { title: `${x.name}: ${x.cost}, ${x.share}` }); s.style.flexGrow = x.level; s.style.background = hue(x.id, rows.indexOf(x)); return s; }));
    return section("bill", "What the AI bill pays for", r.bill.ratio, strip,
      el("ul", { class: "ai-keys" }, rows.map((x, n) => el("li", { title: x.about }, dot(hue(x.id, n)), el("span", { text: x.name }), el("strong", { text: x.share }), el("small", { text: x.cost })))),
      near.length ? el("div", { class: "ai-near" }, el("h4", { text: `Other ${cloudOf(r)} cost around your AI apps` }), el("ul", { class: "ai-apps" }, near.map(a => el("li", {}, el("b", { text: a.app }), el("b", { class: "ai-num", text: a.cost }), el("small", { text: a.services.map(s => `${s.name} ${s.cost}`).join(", ") }), el("small", { text: (azure(r) ? "AI resources: " : "Called by ") + a.callers.join(", ") }))))) : null,
      azure(r) ? how(rows.map(x => `${x.name}: ${x.about}`), near.length ? `The apps add ${r.bill.around_total}. These are not AI charges, so they are not in the AI cost. They are linked by name: the value of the ${r.bill.app_tag} appears in the name of the AI resource.`
        : r.bill.app_tag ? `No value of the ${r.bill.app_tag} appears in the name of an AI resource, so no servers or databases can be linked yet.` : (gcp(r) ? "Label your Google Cloud resources with app" : "Tag your Azure resources with app") + ", or make a business group called App, to see the servers, databases and storage around each AI app.") : how(rows.map(x => `${x.name}: ${x.about}`), near.length ? `The apps add ${r.bill.around_total}. These are not AI charges, so they are not in the AI cost. They are linked by name: the value of the ${r.bill.app_tag} appears in the name of the app that calls the AI.`
        : r.bill.app_tag ? `No value of the ${r.bill.app_tag} appears in the name of an app that calls AI, so no servers or databases can be linked yet.` : "Tag your resources with app, or make a business group called App, to see the servers, databases and storage around each AI app."));
  }

  const FEW = 5; // long tables start with this many lines
  const keyOf = a => [a.kind, a.id, a.where].join("|");
  let topic = "bill"; // the topic shown on the page
  let picked = null, count = 0; // the agent whose details are open; kept when another period is chosen

  const subparts = (p, texts) => el("ul", { class: "ai-subs" }, p.subs.map(s => { const why = s.why || (texts[p.id] || {})[s.name]; return el("li", {}, el("div", { class: "ai-name" }, el("b", { text: s.name }), why ? el("small", { text: why }) : null), el("span", { class: "ai-used", text: s.used || "" }), el("b", { class: "ai-num", text: s.cost }), el("span", { class: "ai-num muted", text: s.share })); }));

  // The first lines of a table, and a button for the rest.
  function fold(rows, word) {
    if (rows.length <= FEW + 1) return [rows, null];
    rows.slice(FEW).forEach(r => { r.hidden = true; });
    const all = `Show all ${rows.length} ${word}`;
    const button = el("button", { class: "btn-ghost ai-more", type: "button", "aria-expanded": "false", text: all, onclick: () => {
      const open = button.getAttribute("aria-expanded") !== "true";
      rows.slice(FEW).forEach(r => { r.hidden = !open; });
      button.setAttribute("aria-expanded", String(open));
      button.textContent = open ? "Show fewer" : all;
    } });
    return [rows, button];
  }

  // A search field for any agent: type, then use the mouse or the arrow keys.
  function finder(agents, choose) {
    const id = "aiFind" + ++count;
    let at = -1, shown = [];
    const list = el("ul", { class: "ai-found", id, role: "listbox", "aria-label": "Agents" });
    const input = el("input", { type: "search", class: "ai-search", role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": id, "aria-label": "Find an agent", autocomplete: "off", placeholder: `Find any of ${agents.length} agents` });
    const close = () => { list.hidden = true; at = -1; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
    const take = a => { input.value = ""; close(); choose(a); };
    const mark = n => {
      at = n;
      [...list.children].forEach((li, i) => li.setAttribute("aria-selected", String(i === at)));
      if (at >= 0) { input.setAttribute("aria-activedescendant", list.children[at].id); list.children[at].scrollIntoView({ block: "nearest" }); }
    };
    const open = () => {
      const typed = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const fits = agents.filter(a => { const text = `${a.name} ${a.where}`.toLowerCase(); return typed.every(w => text.includes(w)); });
      shown = fits.slice(0, 50);
      list.replaceChildren(...(shown.length ? shown.map((a, i) => el("li", { id: `${id}-${i}`, role: "option", "aria-selected": "false", onmousedown: e => { e.preventDefault(); take(a); } }, el("span", { class: "ai-name" }, el("b", { text: a.name }), a.where ? el("small", { text: a.where }) : null), el("b", { class: "ai-num", text: a.cost }))) : [el("li", { class: "ai-none", text: "No agent has this name." })]),
        ...(fits.length > shown.length ? [el("li", { class: "ai-none", text: `${fits.length - shown.length} more. Type more of the name.` })] : []));
      list.hidden = false; at = -1; input.setAttribute("aria-expanded", "true"); input.removeAttribute("aria-activedescendant");
    };
    input.addEventListener("focus", open);
    input.addEventListener("input", open);
    input.addEventListener("blur", close);
    input.addEventListener("keydown", e => {
      if (e.key === "Escape") { close(); return; }
      if (e.key === "Enter") { e.preventDefault(); if (!list.hidden && shown.length) take(shown[Math.max(at, 0)]); return; }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      e.preventDefault();
      if (list.hidden) open();
      if (shown.length) mark(e.key === "ArrowDown" ? (at + 1) % shown.length : (at <= 0 ? shown.length : at) - 1);
    });
    close();
    return el("div", { class: "ai-finder" }, input, list);
  }

  function parts(r) {
    const p = r.parts, title = "Where the money goes in each agent";
    if (!p) return section("parts", title, "No agent and no app that calls an AI model was billed in this period.");
    const own = p.agents.filter(a => a.kind !== "shared"), shared = p.agents.find(a => a.kind === "shared"), top = own.slice(0, p.top);
    const details = el("div", { class: "ai-picked", hidden: true, "aria-live": "polite" });
    const lines = new Map();

    function show(a, move) {
      picked = a ? keyOf(a) : null;
      lines.forEach((line, key) => line.setAttribute("aria-expanded", String(key === picked)));
      details.hidden = !a;
      if (!a) { details.replaceChildren(); return; }
      details.replaceChildren(...[el("div", { class: "ai-picked-head" }, el("div", { class: "ai-name" }, el("h4", { text: a.name }), el("small", { text: [a.where, `${a.cost}, ${a.share} of all agents`].filter(Boolean).join(", ") })), el("button", { class: "btn-ghost", type: "button", "aria-label": "Close details of " + a.name, text: "Close", onclick: () => { const line = lines.get(picked); show(null); if (line) line.focus(); } })),
        a.finding ? el("p", { class: "ai-sub ai-finding", text: a.finding }) : null, a.note ? el("p", { class: "ai-sub", text: a.note }) : null,
        ...a.parts.map(x => el("div", { class: "ai-inner" }, el("h5", {}, el("span", { text: x.name }), el("span", { text: `${x.cost}, ${x.share}` })), subparts(x, p.texts)))].filter(Boolean));
      if (move) details.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    const line = (a, n) => {
      const button = el("button", { class: "ai-line", type: "button", "aria-expanded": "false", onclick: () => show(picked === keyOf(a) ? null : a, true) },
        el("span", { class: "ai-rank", text: n ? String(n) : "" }), el("span", { class: "ai-name" }, el("b", { text: a.name }), el("small", { text: [a.kind === "app" ? "Outside AgentCore" : "", a.where, a.parts[0] ? `mostly ${a.parts[0].name}` : ""].filter(Boolean).join(", ") })), bar(a.level, ""), el("b", { class: "ai-num", text: a.cost }), el("span", { class: "ai-num muted", text: a.share }));
      lines.set(keyOf(a), button);
      return button;
    };
    const box = section("parts", title, p.lead,
      el("div", { class: "ai-group" }, el("h4", { text: "By part" }), p.parts.map(x => el("details", { class: "ai-open ai-part" }, el("summary", {}, el("span", { class: "ai-row" }, el("span", { class: "ai-name" }, el("b", { text: x.name }), el("small", { text: x.about })), bar(x.level, x.id === "model" ? "tokens" : ""), el("b", { class: "ai-num", text: x.cost }), el("span", { class: "ai-num muted", text: x.share }))), subparts(x, p.texts)))),
      el("div", { class: "ai-group" },
        el("div", { class: "ai-agents-head" }, el("h4", { text: own.length > p.top ? `Top ${p.top} of ${own.length + p.more} agents` : "By agent" }), own.length > p.top ? finder(p.agents, a => show(a, true)) : null),
        el("div", { class: "ai-lines" }, top.map((a, i) => line(a, i + 1)),
          p.others ? el("p", { class: "ai-line ai-rest" }, el("span", { class: "ai-rank" }), el("span", { class: "ai-name", text: `${plural(p.others.count, "other agent")}. Use the search to open one.` }), el("b", { class: "ai-num", text: p.others.cost }), el("span", { class: "ai-num muted", text: p.others.share })) : null,
          shared ? line(shared) : null),
        details,
        p.rest ? el("p", { class: "ai-note", text: `${p.rest} more is spread over many very small charges that are not listed.` }) : null),
      how("A model call or tool belongs to an agent when their names match. Servers and databases around an agent are not included here.", p.logs ? `Observability (${p.logs}) is charged by CloudWatch, so it is not in the AI cost at the top.` : null,
        "The harness is the loop of an agent: think, use a tool, think again. AWS does not charge for it. Each loop is paid for in the parts above.", p.unused.length ? "Not charged in this period: " + p.unused.join(", ") + "." : null));
    const before = picked && p.agents.find(a => keyOf(a) === picked);
    show(before || null);
    return box;
  }

  function chart(r) {
    const days = r.idle.chart, parts = az(r) ? [["idle", "Fine-tuned model deployed, not called"], ["busy", "Other capacity paid by the hour"], ["rest", "Tokens and other AI"]]
      : [["idle", "Agents running, no model called"], ["busy", "Agents running, model called"], ["rest", "Tokens and other AI"]];
    const cols = days.map(d => {
      const detail = parts.filter(([k]) => d[k].level || d[k].cost !== "$0.00").map(([k, t]) => `${t}: ${d[k].cost}`).join(", ");
      return el("div", { class: "ai-col", title: `${U().fmtDate(d.day)}: ${d.total}${detail ? ". " + detail : ""}` }, parts.map(([k]) => { const s = el("span", { class: "ai-" + k }); s.style.height = d[k].level / 10 + "%"; return s; }));
    });
    return el("figure", { class: "ai-chart" },
      el("ul", { class: "ai-legend" }, parts.map(([k, t]) => el("li", {}, el("i", { class: "ai-" + k }), t))),
      el("div", { class: "ai-cols", role: "img", "aria-label": az(r) ? `AI cost per day. ${r.idle.cost} was paid on ${plural(r.idle.days, "day")} when a fine-tuned model was deployed and not called.` : `AI cost per day. ${r.idle.cost} was paid on ${plural(r.idle.days, "day")} when agents ran and no model was called.` }, cols),
      el("div", { class: "ai-axis" }, el("span", { text: U().fmtDate(days[0].day) }), days.length > 1 ? el("span", { text: U().fmtDate(days[days.length - 1].day) }) : null));
  }

  // Azure: reserved model capacity and fine-tuned models are charged by the hour, used or not.
  function fixed(r) {
    const i = r.idle, title = "Paid by the hour, used or not";
    if (!i.has_agents) return section("idle", title, "No reserved model capacity and no fine-tuned model was billed in this period. Pay-as-you-go models cost nothing while nobody uses them.",
      how("Reserved capacity (provisioned throughput units) and deployed fine-tuned models appear here as soon as they are in your Azure bill."));
    const [lines, more] = fold(i.agents.map(a => el("tr", {}, el("td", {}, el("b", { text: a.name, title: a.id }), el("small", { text: `${a.what ? a.what + ", " : ""}${a.account}, last charged ${U().fmtDate(a.last)}${a.stopped ? ", not billed since" : ""}` })),
          el("td", { class: "num", text: a.cost }), el("td", { class: "num" + (a.idle_days ? " up" : ""), text: a.idle_days ? a.idle : "–" }), el("td", { class: "num", text: `${a.idle_days} of ${a.days}` }))), "resources");
    return section("idle", title, i.days ? `${i.cost} of ${i.running} (${i.share}) kept fine-tuned models deployed on ${plural(i.days, "day")} when they were not called.` : `${i.running} was paid for capacity by the hour. The bill shows no day when a deployed fine-tuned model was not called.`,
      chart(r),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Azure resource" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "While not called" }), el("th", { class: "num", text: "Days not called" }))),
        el("tbody", {}, lines))),
      more,
      how("A fine-tuned model counts as not called on a day when its Azure resource was billed for no model tokens.", "Reserved capacity is never counted as unused: its tokens are not billed one by one, so the bill cannot show how much of it was used. Check its utilisation in Azure Monitor.",
        "The newest day is never counted, because Azure is still adding to it."));
  }

  function models(r) {
    const m = r.models, title = "What each model costs";
    if (!m) return section("models", title, "No model tokens were billed in this period.", how(gcp(r) ? "Each Gemini or other Vertex AI model appears here as soon as its tokens are in your billing export." : "Each model of Azure OpenAI and Foundry Models appears here as soon as its tokens are in your Azure bill."));
    const cols = ["New prompt text", "Prompt text from cache", "Written text", "Total", "Share"];
    const [lines, more] = fold(m.rows.map(x => el("tr", {}, el("td", {}, el("b", { text: x.model }), x.where ? el("small", { text: x.where }) : null), [x.input, x.cached, x.output, x.cost, x.share].map(t => el("td", { class: "num", text: t })))), "models");
    return section("models", title, `Model tokens cost ${m.total}, ${m.share} of AI cost.`,
      el("div", { class: "ai-rows" }, m.rows.slice(0, FEW).map(x => el("div", { class: "ai-row" }, el("div", { class: "ai-name" }, el("b", { text: x.model })), bar(x.level, "tokens"), el("b", { class: "ai-num", text: x.cost }), el("span", { class: "ai-num muted", text: x.share })))),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Model" }), cols.map(t => el("th", { class: "num", text: t })))), el("tbody", {}, lines))),
      more,
      how(gcp(r) ? "The model and the kind of token are read from the SKU name in your Google Cloud billing export." : "The model and the kind of token are read from the meter name in your Azure cost export.",
        gcp(r) ? "Thinking tokens count as written text. The cost of keeping a cache stored counts as prompt text from cache." : "Reasoning tokens count as written text. Embedding tokens count as new prompt text."));
  }

  function services(r) {
    const rows = r.services || [];
    return section("services", "Every AI service in your bill", `${plural(rows.length, cloudOf(r) + " AI service")} charged in this period.`,
      el("div", { class: "ai-group" }, rows.map(x => el("details", { class: "ai-open ai-part" }, el("summary", {}, el("span", { class: "ai-row" }, el("span", { class: "ai-name" }, el("b", { text: x.name }), el("small", { text: x.about })), bar(x.level, ""), el("b", { class: "ai-num", text: x.cost }), el("span", { class: "ai-num muted", text: x.share }))), subparts(x, {})))),
      gcp(r) ? how("A line of your Google Cloud bill counts as AI when its service is Vertex AI (Gemini and other models, Agent Platform, Vertex AI Search, training, endpoints, notebooks), Document AI, Cloud Vision, Video Intelligence, Speech-to-Text, Text-to-Speech, Cloud Translation, Natural Language, Dialogflow or Contact Center AI.",
        "A new service appears here by itself, as soon as it is in the bill.") : how("A line of your Azure bill counts as AI when its service is Azure OpenAI or Foundry Models, a Foundry tool (Vision, Face, Speech, Language, Translator, Document Intelligence, Content Understanding, Content Safety, Video Indexer), AI Search, Machine Learning, Bot Service or Copilot Studio.",
        "Virtual machines of a Machine Learning workspace count too, and so do models of other companies bought through Azure Marketplace, when their meter counts tokens.", "A new service appears here by itself, as soon as it is in the bill."));
  }

  function idle(r) {
    if (az(r)) return fixed(r);
    const i = r.idle;
    if (!i.has_agents) return section("idle", "Paid while idle", "No agent runtime was billed in this period. Model calls cost nothing while nobody uses them.");
    const [lines, more] = fold(i.agents.map(a => el("tr", {}, el("td", {}, el("b", { text: a.name, title: a.id }), el("small", { text: `${a.account}, last charged ${U().fmtDate(a.last)}${a.stopped ? ", not billed since" : ""}` })),
          el("td", { class: "num", text: a.cost }), el("td", { class: "num" + (a.idle_days ? " up" : ""), text: a.idle_days ? a.idle : "–" }), el("td", { class: "num", text: `${a.idle_days} of ${a.days}` }))), "agents");
    return section("idle", "Paid while idle", i.days ? `${i.cost} of ${i.running} (${i.share}) was paid on ${plural(i.days, "day")} when agents were running and no model was called.` : `Agents cost ${i.running}. On every full day that they ran, a model was called too.`,
      chart(r),
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: "Agent" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "While idle" }), el("th", { class: "num", text: "Idle days" }))),
        el("tbody", {}, lines))),
      more,
      how("A day is idle when the account was billed for no model call at all. An agent can still do other work on such a day, so check before you switch it off.", "The newest day is never counted, because AWS is still adding to it."));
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
      how(notes, "These are the answers that CostLens itself wrote, at the token prices in your bill. Hosting and data reads are not included." + (a.check && !a.check.over && a.check.share !== "100%" ? " The rest of the bill can be tests, failed tries or other work of the same app." : "")));
  }

  function cache(r) {
    const rows = r.cache.rows;
    if (!rows.length) return section("cache", "Is prompt caching paying off?", "No model in this bill used a prompt cache in this period.");
    const lead = r.cache.saved === null ? "The bill does not show enough to compare." : r.cache.state === "losing" ? `Caching cost ${r.cache.saved} more than sending the same text without it.` : `Caching saved ${r.cache.saved} against sending the same text without it.`;
    return section("cache", "Is prompt caching paying off?", lead,
      el("div", { class: "ai-cache" }, rows.map(c => el("article", { "data-state": c.state },
        el("div", { class: "kc-head" }, el("h4", { text: c.model }), el("span", { class: "status-pill " + STATE[c.state][1], text: STATE[c.state][0] })),
        el("small", { class: "muted", text: [c.place, c.tier].filter(Boolean).join(", ") }),
        c.state === "unknown" ? el("p", { class: "ai-sub", text: "The bill has no uncached text for this model, so its normal price is not known." }) : el("dl", {},
          el("div", {}, el("dt", { text: c.state === "losing" ? "Lost" : "Saved" }), el("dd", { class: c.state === "losing" ? "up" : "down", text: `${c.saved.replace("-", "")}${c.share ? ` (${c.share})` : ""}` })),
          el("div", {}, el("dt", { text: "Prompt cost with cache" }), el("dd", { text: c.paid })), el("div", {}, el("dt", { text: "Without cache" }), el("dd", { text: c.plain })),
          el("div", {}, el("dt", { text: "Text reused" }), el("dd", { text: c.reused }))),
        c.recent && c.recent.length > 1 ? el("p", { class: "ai-sub", text: "Reused by day: " + c.recent.map(d => `${U().fmtDate(d.day)} ${d.reused}`).join(", ") }) : null))),
      how(gcp(r) ? "Google charges less for prompt text read from a cache, and charges for keeping a cache stored. Both are set against the price of new prompt text for the same model in your own bill."
        : az(r) ? "Azure charges less for prompt text that it has seen shortly before. The saving is measured against the price of new prompt text for the same model in your own bill."
        : "Storing text for reuse costs more than sending it once. It pays off only when the same text is read again. Prices come from your own bill."));
  }

  function owners(r) {
    const o = r.owners;
    const [lines, more] = fold(o.rows.map(w => el("tr", {}, el("td", {}, el("b", { text: w.name, title: w.id }), el("small", { text: `${w.what}, ${w.account}` })), el("td", { class: w.owner ? "" : "muted", text: w.owner || "No owner" }), el("td", { class: "num", text: w.cost }), el("td", { class: "num", text: w.share }))), "callers and agents");
    return section("owners", "Who owns it?", `${o.unowned} (${o.unowned_share}) of AI cost has no owner.`,
      o.teams.length ? el("ul", { class: "ai-teams" }, o.teams.map(t => el("li", {}, el("b", { text: t.name }), el("span", { text: `${t.cost}, ${t.share}` })))) : null,
      o.unowned_share !== "0%" ? el("button", { class: "btn primary ai-fix", type: "button", text: "Give it an owner", onclick: () => U().showView("virtual") }) : null,
      el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: gcp(r) ? "Resource" : azure(r) ? "Azure resource" : "Caller or agent" }), el("th", { text: "Owner" }), el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "Share" }))),
        el("tbody", {}, lines))),
      more,
      o.more ? el("p", { class: "ai-note", text: `And ${plural(o.more, azure(r) ? "smaller resource" : "smaller caller")}.` }) : null,
      o.unowned_share !== "0%" ? how(gcp(r) ? (o.tag ? `The owner comes from the ${o.tag}. Label the AI resources in Google Cloud, or use a business group with the field Project ID or Resource ID.` : "Make a business group called Team, with the field Project ID or Resource ID, to give each AI resource an owner.")
        : azure(r) ? (o.tag ? `The owner comes from the ${o.tag}. Tag the AI resources in Azure, or use a business group with the field Resource name or Resource group.` : "Make a business group called Team, with the field Resource name or Resource group, to give each AI resource an owner.")
        : o.tag ? `The owner comes from the ${o.tag}. Most AI charges carry no AWS tag, so use a business group with the field AI caller or Resource ID.` : "Make a business group called Team, with the field AI caller or Resource ID, to give each AI app an owner.") : null);
  }

  // The AI bill by one dimension at a time, as AWS's own AI cost dashboard groups it: cost by day, tokens by day, and every value in a table.
  let splitBy = "model";
  const compact = n => new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(Number(n));
  function split(r) {
    const dims = r.breakdown || [], body = el("div", { class: "ai-split" });
    const about = {
      azure: ["Model, model provider, kind of token and deployment type (Global, Data zone or Regional) are read from the token meters of your Azure cost export; subscription and AI resource from the line each cost was charged to.",
        "Token counts are the export's own quantities. Azure's bill names the resource that was charged, not the person or app that called it.",
        "The export arrives about a day late, so today's spend is not here."],
      gcp: ["Model, model provider, kind of token and endpoint (Global or Regional) are read from the token SKUs of your billing export; project and resource from the line each cost was charged to.",
        "Token counts are the export's own quantities. Google's bill names the project and, where it has one, the resource, not the person or app that called it. To see who called, have your apps add labels such as team or app to their Gemini calls (custom metadata labels): each label then appears here as a grouping of its own, with what carries no label as a row.",
        "The export arrives about a day late, so today's spend is not here."],
    }[r.cloud] || ["Model, model provider, kind of token and Region are read from the token lines of your AWS bill; account and IAM principal from who each line was charged to.",
      "Token counts are the bill's own quantities. The caller is in the bill only when IAM principal data is switched on in the export.",
      "The bill arrives about a day late, so today's spend is not here. AWS's own AI cost dashboard shows spend within minutes."];
    const box = section("split", "Break it down", null, body, how(...about));
    if (!dims.length) { body.replaceChildren(el("p", { class: "muted", text: "No model tokens were billed in this period." })); return box; }
    const draw = () => {
      const d = dims.find(x => x.id === splitBy) || dims[0], withTokens = d.rows.some(x => x.input != null);
      const picks = el("div", { class: "ai-periods ai-split-by", role: "group", "aria-label": "Break down by" }, dims.map(x => el("button", { class: "ai-period" + (x.id === d.id ? " active" : ""), type: "button",
        "aria-pressed": String(x.id === d.id), "data-by": x.id, text: x.name, onclick: () => { splitBy = x.id; draw(); } })));
      const chart = el("div", { class: "aip-chart" });
      const find = d.rows.length > 8 ? el("input", { class: "ai-find", type: "search", placeholder: `Find a ${d.name.toLowerCase()}`, "aria-label": `Find a ${d.name.toLowerCase()}` }) : null;
      const trs = d.rows.map(x => el("tr", { "data-name": x.name.toLowerCase() }, el("td", {}, el("b", { text: x.name })), withTokens ? [x.input, x.output, x.cached].map(t => el("td", { class: "num", text: Number(t) ? compact(t) : "–" })) : null,
        el("td", { class: "num", text: x.cost }), el("td", { class: "num", text: x.share })));
      const [lines, more] = fold(trs, d.name.toLowerCase() + " values");
      if (find) find.addEventListener("input", () => { const q = find.value.trim().toLowerCase(); trs.forEach((tr, i) => { tr.hidden = q ? !tr.dataset.name.includes(q) : i >= FEW && more && more.getAttribute("aria-expanded") !== "true"; }); });
      const top = Math.max(0, ...(d.tokens_by_day || []).map(Number));
      const tokens = top ? el("div", { class: "ai-tokdays" }, el("p", { class: "ai-sub", text: "Tokens by day" }), el("div", { class: "ai-tokbars", role: "img", "aria-label": `Tokens by day, at most ${compact(top)} in a day` },
        d.tokens_by_day.map((n, i) => { const b = el("i", { title: `${U().fmtDate(d.chart.buckets[i])}: ${compact(n)} tokens` }); b.style.height = Math.max(Number(n) ? 3 : 0, Number(n) * 100 / top) + "%"; return b; }))) : null;
      const scope = d.scope === "all" ? `All AI cost, ${d.total}.` : d.scope === "calls" ? `Model calls cost ${d.total}, ${d.share || "0%"} of the ${d.of} AI cost.` : `Model tokens cost ${d.total}, ${d.share || "0%"} of the ${d.of} AI cost.`;
      body.replaceChildren(...[picks, el("p", { class: "ai-sub", text: scope }), chart, tokens, find,
        el("div", { class: "tbl-wrap" }, el("table", { class: "tbl ai-table" }, el("thead", {}, el("tr", {}, el("th", { text: d.name }),
          withTokens ? ["Input tokens", "Output tokens", "Tokens from cache"].map(t => el("th", { class: "num", text: t })) : null, el("th", { class: "num", text: "Cost" }), el("th", { class: "num", text: "Share" }))), el("tbody", {}, lines))), more].filter(Boolean));
      if (!box.hidden) { window.CostCharts.setCurrency(r.currency || "USD"); window.CostCharts.render(chart, d.chart, "stacked"); }
    };
    box._shown = draw;  // the chart is measured when it is drawn, so it is drawn when its topic is opened
    draw();
    return box;
  }

  // Today's spend on AWS, from Cost Explorer within minutes: the one figure here that is not from the bill. It fills in by itself
  // and stays away when it cannot be read.
  function nowStrip(cloud) {
    const strip = el("section", { class: "ai-now", "aria-label": "Today's spend", hidden: "" });
    U().api("/api/ai-costs/now", cloud ? { headers: { "X-CostLens-Cloud": cloud } } : undefined).then(n => {
      if (n.status !== "ok") return;
      const versus = !n.hourly ? `Yesterday in all: ${n.yesterday}` : n.change_nanos ? `${n.change}${n.change_pct ? ` (${n.change_pct})` : ""} on the same hours yesterday` : "The same as these hours yesterday";
      const bars = n.hours.length ? el("div", { class: "ai-now-hours", role: "img", "aria-label": "Spend in each of the last 24 hours" },
        n.hours.map(h => { const b = el("i", { title: `${when(h.start)}: ${h.cost}` }); b.style.height = Math.max(h.nanos ? 4 : 0, h.level) + "%"; return b; })) : null;
      strip.replaceChildren(...[el("div", { class: "ai-now-figure" }, el("span", { text: "Today so far" }), el("strong", { text: n.today }), el("small", { text: versus })),
        bars ? el("div", { class: "ai-now-chart" }, el("span", { text: "Last 24 hours" }), bars) : null,
        el("p", { class: "ai-now-note muted", text: n.about ? `${n.about} Read at ${when(n.as_of)}.`
          : `AWS's estimate at ${when(n.as_of)}, for Amazon Bedrock tokens, Kiro and AWS Quick. The day runs on UTC. It can differ from the bill below, which is about a day behind.${n.note ? " " + n.note : ""}` })].filter(Boolean));
      if (n.estimate) strip.querySelector(".ai-now-figure span").textContent = "Today so far, estimated";
      strip.hidden = false;
    }).catch(() => {});
    return strip;
  }

  const DRAW = { bill, parts, idle, answers, cache, owners, models, services, split };

  // only: one section, for an answer in the Ask tab. cloud: the cloud whose AI bill is shown, on its page of the AI providers workspace.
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
      try { r = await U().api("/api/ai-costs?days=" + days, opts.cloud ? { headers: { "X-CostLens-Cloud": opts.cloud } } : undefined); }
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
      const aws = !opts.only;  // every cloud has today's spend: AWS from Cost Explorer, Azure and Google Cloud as an estimate from token counts
      if (r.status !== "ok") { holder.replaceChildren(el("div", { class: "ai-page" }, periods, aws ? nowStrip(opts.cloud) : null, el("div", { class: "notice neutral", text: r.reason }))); return; }
      SECTIONS = az(r) ? AZURE : gcp(r) ? GCP : ALL;
      // why the last 30 days differ from the 30 before: a topic of its own, second, where the bill reaches back that far
      if ((r.breakdown || []).length && !opts.only) SECTIONS = [SECTIONS[0], ["split", "Break it down"], ...SECTIONS.slice(1)];
      if (r.change && !opts.only) SECTIONS = [SECTIONS[0], ["change", "Why it changed"], ...SECTIONS.slice(1)];
      if (!SECTIONS.some(([id]) => id === topic)) topic = "bill";
      const changed = () => { const box = window.CostLensAIProviders.whyChanged(r.change, ["in the last 30 days", "in the 30 days before"]); box.classList.add("card", "ai-section"); return box; };
      const boxes = opts.only ? [DRAW[opts.only](r)] : SECTIONS.map(([id]) => id === "change" ? changed() : DRAW[id](r));
      const pick = id => { topic = id; SECTIONS.forEach(([s], i) => { boxes[i].hidden = s !== id; topics.children[i].setAttribute("aria-pressed", String(s === id)); if (s === id && boxes[i]._shown) boxes[i]._shown(); }); };
      const topics = opts.only ? null : el("div", { class: "ai-topics", role: "group", "aria-label": "Topic" }, SECTIONS.map(([id, name]) => el("button", { class: "ai-topic", type: "button", "data-topic": id, text: name, onclick: () => pick(id) })));
      if (topics) pick(topic);
      holder.replaceChildren(el("div", { class: "ai-page" }, periods, aws ? nowStrip(opts.cloud) : null,
        opts.only ? el("p", { class: "ai-lead", "aria-live": "polite", text: r.lead }) : null,
        el("div", { class: "ai-tiles" }, r.tiles.map(t => el("div", { class: "ai-tile", "data-tile": t.id }, el("span", { text: t.label }), el("strong", { class: t.value ? "" : "none", text: t.value || "—" }), el("small", { text: t.note })))),
        topics, boxes,
        el("div", { class: "followups" }, opts.only ? el("button", { class: "followup", type: "button", text: "Open AI costs", onclick: () => U().showView("aicost") }) : null,
          opts.cloud ? null : (gcp(r) ? ["AI cost by SKU", "AI cost by resource"] : azure(r) ? ["AI cost by meter", "AI cost by resource"] : ["What if Bedrock usage doubles?", "AI cost by model"]).map(q => el("button", { class: "followup", type: "button", text: q, onclick: () => window.CostLens.ask(q) }))),
        el("p", { class: "dash-foot ai-foot", text: gcp(r) ? `From your Google Cloud billing export, ${U().fmtDate(r.start)} to ${U().fmtDate(r.data_through)}, before credits.`
          : azure(r) ? `From your Azure cost export, ${U().fmtDate(r.start)} to ${U().fmtDate(r.data_through)}, actual cost.`
          : `From your AWS bill, ${U().fmtDate(r.start)} to ${U().fmtDate(r.data_through)}, before credits and tax.` })));
    }
  }

  window.CostLensAiCost = { render };
})();
