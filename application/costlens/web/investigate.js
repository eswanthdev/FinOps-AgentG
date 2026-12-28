/* CostLens: the investigator's chat card. Model text is inserted with textContent only. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  function el(...a) { return U().h(...a); }

  const title = name => name.charAt(0).toUpperCase() + name.slice(1);
  const modelName = id => {
    const m = /claude-([a-z]+)-(\d+)(?:-(\d+))?/.exec(id || "");
    return m ? title(m[1]) + " " + m[2] + (m[3] ? "." + m[3] : "") : (id || "");
  };
  window.CostLensModelName = modelName;

  // The model marks key figures with **bold**. Everything stays text: no HTML is ever read from it.
  const marked = text => String(text || "").split(/\*\*([^*\n]+)\*\*/).map((part, i) => i % 2 ? el("strong", { text: part }) : document.createTextNode(part));

  function steps(resp) {
    const groups = [];
    for (const t of resp.trace) {
      if (t.event === "handoff") { groups.push({ agent: t.agent, status: t.status, items: [] }); continue; }
      if (!t.tool) continue;
      if (!groups.length || (t.agent && groups[groups.length - 1].agent !== t.agent)) groups.push({ agent: t.agent, status: null, items: [] });
      groups[groups.length - 1].items.push(t);
    }
    const count = groups.reduce((n, g) => n + g.items.length, 0);
    return el("details", { class: "calc panel inv-trace" },
      el("summary", { text: `What the agents did (${count} tool call${count === 1 ? "" : "s"})` }),
      el("div", { class: "calc-body" }, groups.map(g => el("div", {},
        g.agent ? el("div", { class: "inv-agent-head" }, el("strong", { text: "Coordinator → " + title(g.agent) })) : null,
        g.items.length ? el("ol", {}, g.items.map(t => el("li", {},
          el("strong", { text: t.tool }), t.status === "ok" ? "" : " (" + t.status + ")", el("div", { class: "mono inv-input", text: t.input || "" }))))
          : el("p", { class: "inv-input", text: "Answered from evidence already provided; no tool calls." })))));
  }

  function render(body, resp) {
    body.appendChild(el("div", { class: "module-note", text: "Investigation · AI-assisted" }));
    body.appendChild(el("p", { class: "msg-text inv-answer" }, marked(resp.message)));
    body.appendChild(el("p", { class: "muted", text: (resp.tokens===0 ? "Calculated from billing evidence. Nothing was changed." : "Written by a model. Every amount was checked against tool results. Nothing was changed.") + (resp.memories_used ? ` Used ${resp.memories_used} of your memories.` : "") }));
    if (resp.run_id) body.appendChild(window.CostLensAgent.runActions(resp));
    if (resp.evidence_queries.length) body.appendChild(el("div", { class: "followups" }, resp.evidence_queries.map(e =>
      el("button", { class: "followup", type: "button", text: "Open evidence: " + e.title, onclick: () => U().openQuery(e.query, "Evidence: " + e.title) }))));
    body.appendChild(steps(resp));
  }

  window.CostLensInvestigate = { render };

  // ------------------------------------------------------------ the investigation of one recommendation, and questions about it
  const HEADS = { Verdict: "", Confidence: "", Summary: "", Evidence: "", "Not known": "", "Next steps": "", "What billing cannot show": "Not known", "Next checks for the owner": "Next steps" };
  function parts(answer) {
    const out = {}; let at = "Summary";
    for (const raw of String(answer || "").replace(/\*\*/g, "").split("\n")) {
      const m = /^\s*([A-Z][A-Za-z ]{4,30}):\s*(.*)$/.exec(raw), name = m && m[1] in HEADS ? HEADS[m[1]] || m[1] : null;
      if (name) at = name;
      const line = (name ? m[2] : raw).trim();
      if (line) (out[at] = out[at] || []).push(line);
    }
    return out;
  }
  const said = text => U().localTimes(String(text || ""));
  const prose = lines => lines.map(line => el("p", { class: /^[-•*]\s/.test(line) ? "point" : "", text: said(line.replace(/^[-•*]\s+/, "")) }));
  const fold = (name, kids, open) => el("details", Object.assign({ class: "inv-fold" }, open ? { open: "" } : {}), el("summary", { text: name }), el("div", { class: "whatif-text" }, kids));

  // "user Ann on 4 November at 10:19 UTC, as part of the stack shop" -> who, and the rest below it.
  function person(text) {
    const m = /^(.+?) on (\d.*)$/.exec(text || "");
    return m ? [m[1].replace(/^user /, ""), said(m[2])] : ["Not in the records", ""];
  }
  function tiles(f) {
    const load = f.load || {}, c = f.comparison, rows = [];
    const add = (label, value, below) => { if (value) rows.push(el("div", {}, el("dt", { text: label }), el("dd", {}, el("b", { text: value }), below ? el("span", { text: below }) : null))); };
    const gone = f.exists === false, what = f.kind === "server" ? "Server" : f.kind === "disk" ? "Disk" : f.kind === "serverfarms" ? "App Service plan" : f.cloud === "gcp" && f.kind ? title(f.kind) : "Resource";
    add(what, gone ? "Deleted" : f.state ? title(f.state) : f.exists ? "Exists" : "", gone && f.deleted_by ? "by " + person(f.deleted_by).join(", ") : f.name || f.resource);
    if (c) add("Size", `${c.from} to ${c.to}`, c.summary); else if (f.type) add("Size", f.type, f.size);
    if (load.cpu_average) add(load.cpu_name || "Processor", load.cpu_average + " on average", `Busiest ${load.busiest || "5 minutes"} ` + load.cpu_busiest_5_minutes);
    if (load.cpu_average && load.operations) add("Use", load.operations, load.speed);
    else if (load.operations) add("Use", load.operations, load.speed);
    if (load.memory) add("Memory", /^Not measured/.test(load.memory) ? "Not measured" : load.memory.replace(/^Memory (in use|free): |\.$/g, ""), /^Not measured/.test(load.memory) ? (f.cloud === "azure" ? "Azure Monitor does not report it" : f.cloud === "gcp" ? "Needs the Ops Agent" : "Needs the CloudWatch agent") : "");
    if ((f.used_by || []).length) add("Used by", f.used_by.map(u => u.name + (u.state ? ` (${u.state.toLowerCase()})` : "")).join(", "));
    if (f.created_by) add("Made by", ...person(f.created_by));
    else if (f.last_changed_by) add("Last changed by", ...person(f.last_changed_by));
    if (f.billed_30_days && (f.cloud === "azure" || f.cloud === "gcp")) add("Billed in 30 days", f.billed_30_days);
    if (f.kind !== "project") add("Owner", f.owner || "Not recorded", f.owner ? "" : f.cloud === "gcp" ? "No owner label on it" : "No owner tag on it");
    return el("dl", { class: "inv-facts" }, rows);
  }
  // Processor load per day: the busiest five minutes behind, the average in front.
  function loadChart(f) {
    const days = (f.load || {}).daily_cpu || [], busiest = (f.load || {}).busiest === "minute" ? "busiest minute" : "busiest 5 minutes", what = (f.load || {}).cpu_name === "RU use" ? "RU use" : "Processor load";
    if (days.length < 3) return null;
    const NS = "http://www.w3.org/2000/svg", W = 720, H = 92, top = Math.max(10, ...days.map(d => d[2])), step = W / days.length, svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", `${what} per day, highest ${top}%`);
    days.forEach((d, i) => [[d[2], "peak"], [d[1], "mean"]].forEach(([v, cls]) => {
      const r = document.createElementNS(NS, "rect"), h = Math.max(1.5, v / top * H);
      for (const [k, x] of Object.entries({ x: i * step + step * .15, y: H - h, width: step * .7, height: h, class: cls })) r.setAttribute(k, x);
      const t = document.createElementNS(NS, "title"); t.textContent = `${d[0]}: ${d[1]}% on average, ${d[2]}% at the busiest`; r.append(t);
      svg.append(r);
    }));
    const day = s => new Date(s + "T00:00:00Z").toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
    return el("figure", { class: "inv-load" }, el("figcaption", {}, el("b", { text: what + " per day" }), el("span", { class: "mean", text: "average" }), el("span", { class: "peak", text: busiest }), el("span", { class: "inv-top", text: `top ${top}%` })),
      svg, el("div", { class: "inv-days" }, el("span", { text: day(days[0][0]) }), el("span", { text: day(days[days.length - 1][0]) })));
  }
  const RESULT = { fits: "Fits", check: "Check", "too small": "Too small" };
  function sizeCheck(c) {
    return fold(`Will it get slower on ${c.to}?`, [el("p", { text: c.summary }),
      el("ul", { class: "inv-checks" }, c.checks.map(x => el("li", { "data-result": x.result }, el("b", { text: x.what }), el("em", { text: RESULT[x.result] || x.result }), el("span", { text: x.text })))),
      c.other_processor ? el("p", { text: c.other_processor }) : null, c.list_price_a_month ? el("p", { text: "List price a month: " + c.list_price_a_month }) : null, c.assumption ? el("p", { class: "muted", text: c.assumption }) : null]);
  }
  function suggestions(r, f) {
    const thing = f && f.kind === "server" ? "this server" : f && f.kind === "disk" ? "this disk" : f && f.kind === "serverfarms" ? "this plan" : "it", size = f && f.comparison ? f.comparison.to : "";
    if (f && f.cloud === "azure") return ["What breaks if we do this?", `Who changed ${thing} last?`, `Who is the owner of ${thing}?`, "How much does it cost us now?"];
    if (f && f.cloud === "gcp") return f.kind === "project" ? ["Which SKUs make up this charge?", "Is it growing?", "What do we have to change to lower it?"] : ["What breaks if we do this?", `Who created ${thing}?`, `Who is the owner of ${thing}?`, "How much does it cost us now?"];
    return [size && f.kind === "server" ? `Will it get slower on ${size}?` : "What breaks if we do this?", `Who created ${thing}?`, `Who is the owner of ${thing}?`, f && f.kind === "server" ? "What do we have to do before the change?" : "How much does it cost us now?"];
  }
  function asking(r, ctx) {
    const log = el("div", { class: "whatif-log", "aria-live": "polite" }), field = el("input", { type: "text", maxlength: "1000", placeholder: "Ask anything about this, for example: who uses it?", "aria-label": "Ask about this recommendation" });
    const send = el("button", { class: "btn", type: "submit", text: "Ask" });
    const answer = q => el("div", { class: "whatif-text" }, prose(String(q.answer || "").replace(/\*\*/g, "").split(/\n+/).map(x => x.trim()).filter(Boolean)),
      (q.trace || []).length ? el("details", { class: "muted inv-used" }, el("summary", { text: "Checked for this answer" }), el("ul", {}, q.trace.filter(t => t.tool !== "recommendation").map(t => el("li", { text: USED[t.tool] || t.tool })))) : null);
    const asked = (question, body, open) => el("details", Object.assign({ class: "whatif-answer" }, open ? { open: "" } : {}), el("summary", { class: "whatif-q", text: question }), body);
    const show = (q, i, all) => log.append(asked(q.question, answer(q), i === all.length - 1)); // earlier questions stay folded
    const ask = async question => {
      const wait = el("p", { class: "muted", text: `Checking ${ctx.cloud === "azure" ? "Azure" : ctx.cloud === "gcp" ? "Google Cloud" : "AWS"} and the bill…` }), spot = asked(question, wait, true);
      log.append(spot); send.disabled = true;
      try {
        const q = await U().api("/api/recommendations/ask", { method: "POST", body: { recommendation_id: r.id, question } });
        ctx.set({ questions: (ctx.review().questions || []).concat([q]) });
        wait.replaceWith(answer(q));
      } catch (e) { wait.textContent = "The answer is not available: " + e.message; }
      send.disabled = false;
    };
    (ctx.review().questions || []).forEach(show);
    const go = q => { if (q && !send.disabled) { field.value = ""; ask(q); } };
    return el("section", { class: "inv-ask" }, el("h4", { text: "Ask about it" }), log,
      el("div", { class: "inv-chips" }, suggestions(r, (ctx.review().investigation || {}).facts).map(q => el("button", { class: "btn-ghost", type: "button", text: q, onclick: () => go(q) }))),
      el("form", { class: "whatif-ask", onsubmit: e => { e.preventDefault(); go(field.value.trim()); } }, field, send),
      el("p", { class: "muted", text: ctx.cloud === "azure" ? "Answered by AI from Azure's resource list, Azure Monitor, the Activity Log and the bill. It cannot change anything." : ctx.cloud === "gcp" ? "Answered by AI from Google's resource list, Cloud Monitoring, the audit records and the bill. It cannot change anything." : "Answered by AI from live AWS figures, the bill and the activity records. It cannot change anything." }));
  }
  const USED = { gcp_resource_facts: "Facts from Google Cloud: state, what uses it, load and who changed it", gcp_resource_usage: "The bill of this resource", azure_resource_facts: "Facts from Azure: state, what uses it, load and who changed it", azure_resource_usage: "The bill of this resource", recommendation_detail: "The recommendation", resource_facts: "Live facts from AWS: state, load, uses and who made it", resource_usage: "The bill of this resource", peer_resources: "Similar resources in the bill", bucket_profile: "S3 Storage Lens",
    audit_events: "The activity records of all accounts", check_resource: "Live check of another resource", query_costs: "The bill", data_coverage: "Which days the bill covers" };

  function block(r, ctx) {
    const box = el("div", { class: "inv-box" });
    async function run(btn) {
      btn.disabled = true; btn.textContent = `Checking ${ctx.cloud === "azure" ? "Azure" : ctx.cloud === "gcp" ? "Google Cloud" : "AWS"} and the bill… (up to 2 minutes)`;
      try {
        const res = await U().api("/api/recommendations/investigate", { method: "POST", body: { recommendation_id: r.id } });
        ctx.set({ investigation: res });
        if (res.status !== "ok") U().toast(res.note || "The investigation did not finish.");
        ctx.changed();
      } catch (e) { U().toast(e.message); }
      draw();
    }
    // The decision on this recommendation: choices that fit the resource, each with its own saving; then approval and "done".
    function outcome(inv) {
      const D = window.CostLensDecisions, done = ctx.review().decision;
      const body = el("div", { class: "inv-outcome", "aria-live": "polite" });
      const fold = el("details", { class: "inv-fold" }, el("summary", { text: done ? `Your decision: ${done.label} · ${D.statusText(done.status)}` : "Record your decision" }), body);
      let loaded = false;
      fold.addEventListener("toggle", () => {
        if (!fold.open || loaded) return;
        loaded = true;
        D.form(body, r, inv && inv.id ? inv.id : null, saved => {
          ctx.set({ decision: saved ? { choice: saved.choice, label: saved.choice_label, status: saved.status, attention: [] } : null });
          fold.querySelector("summary").textContent = saved ? `Your decision: ${saved.choice_label} · ${D.statusText(saved.status)}` : "Record your decision";
          ctx.changed();
        });
      });
      return fold;
    }
    function draw() {
      const inv = ctx.review().investigation, button = ctx.info.investigation_available ? el("button", { class: inv ? "btn-ghost" : "btn", type: "button", text: inv ? "Check again" : "Investigate", onclick: e => run(e.currentTarget) }) : null;
      if (!inv) {
        box.replaceChildren(el("h4", { text: "Is this safe, and is it worth it?" }), el("p", { class: "muted", text: ctx.cloud === "azure"
            ? "The agent checks whether it still exists in Azure, what uses it, how busy Azure Monitor measured it in the last 30 days, who changed it and what it costs, and then says what to do. It only reads."
            : ctx.cloud === "gcp" ? "The agent checks whether it still exists in Google Cloud, what uses it, how busy Cloud Monitoring measured it in the last 30 days, who made or changed it and what it costs, and then says what to do. It only reads."
            : "The agent checks whether it still exists, how busy it was in the last 30 days, who made it and what it costs, and then says what to do. It only reads." }),
          el("div", { class: "inv-actions" }, button || el("span", { class: "muted", text: ctx.info.error ? "Investigations are not available: " + ctx.info.error : `Investigations need a connected ${ctx.cloud === "azure" ? "Azure subscription" : ctx.cloud === "gcp" ? "Google Cloud project" : "AWS account"}.` })), outcome(null));
        return;
      }
      const p = parts(inv.answer), f = inv.facts;
      box.replaceChildren(...[el("div", { class: "inv-head" }, el("span", { class: "opt-level inv-verdict inv-" + ctx.slug(inv.verdict || "none"), text: inv.verdict || (inv.status === "ok" ? "No verdict" : "Did not finish") }),
        el("span", { class: "muted", text: `${inv.confidence ? title(inv.confidence) + " confidence, " : ""}${U().fmtTs(inv.created_at)}` }), button),
      el("div", { class: "whatif-text inv-lead" }, prose(p.Summary || [inv.answer])),
      f ? tiles(f) : null, f ? loadChart(f) : null,
      p["Next steps"] ? fold("Next steps", prose(p["Next steps"]), true) : null,
      f && f.comparison ? sizeCheck(f.comparison) : null,
      p.Evidence ? fold("Evidence", prose(p.Evidence)) : null,
      p["Not known"] && !/^[-•*]?\s*(nothing|none)\b.{0,3}$/i.test(p["Not known"].join(" ")) ? fold("What is not known", prose(p["Not known"])) : null,
      ctx.info.investigation_available ? asking(r, ctx) : null, outcome(inv)].filter(Boolean));
    }
    draw();
    return box;
  }
  window.CostLensInvestigation = { block, parts };
})();
