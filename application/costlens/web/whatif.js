/* What-if: the monthly cost of anything in the bill, now and after a change. The server does all the arithmetic; this file shows it
   and sends back the chosen change. All text is inserted with textContent. Nothing is changed in AWS, Azure or Google Cloud.
   In the Azure workspace the figures come from the Azure cost export, in its currency, and "What we found" and the stopped machines
   come from Azure's own records (the hourly resource list, Azure Monitor and the Activity Log). */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (...a) => U().h(...a);
  const ROWS = 12;
  const azure = () => (U().state.cloud || "aws") === "azure";
  const gcp = () => (U().state.cloud || "aws") === "gcp";  // Google Cloud: the billing export after credits, and Google's hourly resource list
  const daily = () => azure() || gcp();
  // Azure's bill writes billing locations (IN Central, kept as incentral) and its resource list writes regions (centralindia): both as Azure names them.
  const AZ_PLACES = { incentral: "Central India", centralindia: "Central India", insouth: "South India", southindia: "South India", inwest: "West India", westindia: "West India",
    useast: "East US", eastus: "East US", useast2: "East US 2", eastus2: "East US 2", uswest: "West US", westus: "West US", uswest2: "West US 2", westus2: "West US 2",
    uswest3: "West US 3", westus3: "West US 3", uscentral: "Central US", centralus: "Central US", usnorthcentral: "North Central US", northcentralus: "North Central US",
    ussouthcentral: "South Central US", southcentralus: "South Central US", euwest: "West Europe", westeurope: "West Europe", eunorth: "North Europe", northeurope: "North Europe",
    uksouth: "UK South", ukwest: "UK West", desouthcentral: "Germany West Central", germanywestcentral: "Germany West Central", frcentral: "France Central", francecentral: "France Central",
    apsoutheast: "Southeast Asia", southeastasia: "Southeast Asia", apeast: "East Asia", eastasia: "East Asia", jaeast: "Japan East", japaneast: "Japan East", jawest: "Japan West", japanwest: "Japan West",
    aueast: "Australia East", australiaeast: "Australia East", ausoutheast: "Australia Southeast", australiasoutheast: "Australia Southeast", cacentral: "Canada Central", canadacentral: "Canada Central",
    brsouth: "Brazil South", brazilsouth: "Brazil South", krcentral: "Korea Central", koreacentral: "Korea Central", aenorth: "UAE North", uaenorth: "UAE North", global: "Global", zone1: "Zone 1", intercontinental: "" };
  const place = code => azure() && code ? (AZ_PLACES[String(code).toLowerCase()] ?? code) : code;
  const cloud = () => azure() ? "Azure" : gcp() ? "Google Cloud" : "AWS";
  // Questions to start from, for what is ticked (or, with nothing ticked, what is on screen). The person can write anything else.
  function kindOf(i) {
    const k = i.kind || "", sv = i.service || "";
    return /S3|Glacier/i.test(sv) || k === "Stored files" ? "s3" : /ECR/i.test(sv) ? "ecr" : k === "Server" ? "server" : k === "Database" ? "db" : k === "Disk" ? "disk"
      : /snapshot/i.test(k) ? "snap" : k === "NAT gateway" ? "nat" : k === "Load balancer" ? "lb" : /IP address/.test(k) ? "ip" : /CloudWatch/i.test(sv) ? "logs"
      : /Bedrock/i.test(sv) ? "ai" : /Lambda/i.test(sv) ? "lambda" : k === "Container" ? "container" : "other";
  }
  const IDEAS = {
    s3: x => [`Is it safe to move the objects in ${x} to Intelligent-Tiering?`, `Is it safe to move objects in ${x} older than 90 days to Glacier?`, `Is it safe to delete old object versions in ${x}?`, `Is it safe to delete the data in ${x}?`],
    ecr: x => [`Is it safe to remove old Docker images from ${x}?`, `Is it safe to keep only the last 10 images in ${x}?`],
    server: x => [`Is it safe to stop ${x}?`, `Is it safe to switch ${x} off at night and on weekends?`, `Is it safe to move ${x} to Graviton?`, `Is it safe to make ${x} smaller?`],
    db: x => [`Is it safe to stop ${x} at night?`, `Is it safe to make ${x} smaller?`, `Is it safe to move ${x} to Graviton?`],
    disk: x => [`Is it safe to delete ${x}?`, `Is it safe to move ${x} to gp3?`, `Is it safe to take a snapshot of ${x} and delete it?`],
    snap: x => [`Is it safe to delete ${x}?`, `Is it safe to move ${x} to the archive tier?`],
    nat: x => [`Is it safe to delete ${x}?`, `Is it safe to share one NAT gateway across the private subnets?`],
    lb: x => [`Is it safe to delete ${x}?`, `Is anything still using ${x}?`],
    ip: x => [`Is it safe to release ${x}?`, `Is anything still using ${x}?`],
    logs: () => ["Is it safe to keep these logs for 30 days only?", "Is it safe to log less?"],
    ai: () => ["Is it safe to switch to a cheaper model?", "Is it safe to cut use by 30%?"],
    lambda: x => [`Is it safe to lower the memory of ${x}?`, `Is it safe to move ${x} to Graviton?`],
    container: x => [`Is it safe to switch ${x} off at night?`, `Is it safe to move ${x} to Fargate Spot?`],
    other: x => [`Is it safe to delete ${x}?`, `Is anything still using ${x}?`]
  };
  // Azure: by the kind the server names (whatif.AZURE_KINDS). Size and Region switches are left out: they are not priced for Azure yet.
  function azureKind(i) {
    return { "Virtual machine": "vm", "Disk": "disk", "Disk snapshot": "snap", "App Service plan": "plan", "Public IP address": "ip", "Database": "db", "Kubernetes cluster": "vm" }[i.kind] || "other";
  }
  // Google Cloud: by the kind the server names (whatif.GCP_KINDS). Size and location switches are not priced for Google Cloud yet.
  function gcpKind(i) {
    return { "VM": "vm", "Disk": "disk", "Disk snapshot": "snap", "IP address": "ip", "Database": "db", "Kubernetes cluster": "plan" }[i.kind] || "other";
  }
  const AZURE_IDEAS = {
    vm: x => [`Is it safe to stop ${x}?`, `Is it safe to switch ${x} off at night and on weekends?`, `What if I delete ${x}?`],
    disk: x => [`Is it safe to delete ${x}?`, `Is it safe to take a snapshot of ${x} and delete it?`],
    snap: x => [`Is it safe to delete ${x}?`],
    plan: x => [`Is it safe to delete ${x}?`, `What runs on ${x}?`],
    ip: x => [`Is it safe to release ${x}?`, `Is anything still using ${x}?`],
    db: x => [`Is it safe to stop ${x} at night?`, `Is it safe to delete ${x}?`],
    other: x => [`Is it safe to delete ${x}?`, `Is anything still using ${x}?`]
  };
  function ideas(items) {
    const groups = new Map(), sort = azure() ? azureKind : gcp() ? gcpKind : kindOf, book = daily() ? AZURE_IDEAS : IDEAS;
    items.forEach(i => { const k = sort(i); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(i); }); // the most expensive kind first: items come sorted by cost
    const out = [];
    groups.forEach((list, k) => out.push(...book[k](list.length === 1 ? list[0].name : "them")));
    const x = items.length === 1 ? items[0].name : "them";
    return [...new Set([...out.slice(0, 3), `What breaks if I remove ${x}?`, `What if I keep ${x} as it is?`])];
  }
  const VERDICT = { stop: ["In use or blocked", "st-failed"], care: ["Check first", "st-warn"], ok: ["Nothing uses it", "st-on_track"], gone: ["Already gone", "st-dismissed"], unknown: ["Not fully checked", "st-dismissed"] };
  const pill = v => el("span", { class: "status-pill " + VERDICT[v][1], text: VERDICT[v][0] });
  const many = n => n.toLocaleString("en-US");
  const waiting = text => el("div", { class: "thinking" }, el("span", { class: "dots" }, el("span"), el("span"), el("span")), text);
  const zone = () => -new Date().getTimezoneOffset();
  const clean = s => { const out = { filters: s.filters || {}, topic: s.topic || "", section: s.section || "", kind: s.kind || "", find: s.find || "", page: s.page || 1, label: s.label || "", words: s.words || [], items: s.items === undefined ? null : s.items, action: s.action || "stop", zone: zone() };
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
    let all = false, first = opts.question || "";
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
      const before = token.last;
      token.last = r;
      if (opts.onScenario) opts.onScenario(r.scenario);
      draw(r, before);
    }

    function draw(r, before) {
      const s = r.scenario, t = r.totals, off = s.off || { night: true, weekend: false, start: 20, end: 8 };
      const change = patch => { const next = Object.assign({}, s, patch); ["off", "percent", "to"].forEach(k => { if (!({ hours: "off", percent: "percent", type: "to", region: "to" }[next.action] === k)) delete next[k]; }); load(clean(next)); };
      const start = action => change({ stop: { action }, delete: { action }, hours: { action, off }, percent: { action, percent: -30 },
        type: { action, to: r.choices && r.choices.length ? r.choices[0].to : "smaller" }, region: { action, to: r.regions.find(x => !r.regions_now.includes(x)) } }[action]);
      const controls = el("div", { class: "controls" }); // fine-tuning of a change that was asked for: hours, percent, type, Region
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
        if (list.length) controls.append(pick("Switch to", s.to, r.has_type ? list.concat([["", "Another type…"]]) : list, v => { if (v) change({ to: v }); else other(); }));
        const other = () => {
          const field = el("input", { type: "text", placeholder: "for example t3.micro", "aria-label": "New type" });
          controls.append(el("form", { class: "ctl whatif-type", onsubmit: e => { e.preventDefault(); if (field.value.trim()) change({ to: field.value.trim().toLowerCase() }); } }, el("label", { text: "New type" }), el("span", {}, field, el("button", { class: "btn", type: "submit", text: "Apply" }))));
          field.focus();
        };
      }
      if (s.action === "region" && r.regions.length) controls.append(pick("Move to", s.to, r.regions.map(x => [x, place(x)]), v => change({ to: v })));

      const answered = r.state === "ok" && s.action !== "none";
      const word = t && t.more ? "More" : "Saving";
      const kpis = t && r.count ? el("div", { class: "kpis" }, U().kpi("Now, a month", t.now, `${r.count} item${r.count === 1 ? "" : "s"} still running`), answered ? U().kpi("After, a month", t.after) : null,
        answered ? U().kpi(word + " a month", t.saving, "", t.more ? "up" : "down") : null, answered ? U().kpi(word + " a year", t.year) : null, answered ? U().kpi("Rest of this month", t.rest_of_month, "If you do it today") : null) : null;
      const bar = (label, value, share, cls) => { const fill = el("span", { class: "whatif-fill " + cls }); fill.style.width = Math.max(share, share ? 0.5 : 0) + "%";
        return el("div", { class: "whatif-bar" }, el("span", { text: label }), el("span", { class: "whatif-track" }, fill), el("b", { text: value })); };
      const bars = answered && r.count ? el("div", { class: "whatif-bars", role: "img", "aria-label": `Now ${t.now} a month, after ${t.after} a month` }, bar("Now", t.now, t.now_share, "now"), bar("After", t.after, t.after_share, "after")) : null;
      const basis = azure() ? "Estimate from the last 30 days of the Azure cost export, actual cost. CostLens." :
        gcp() ? "Estimate from the last 30 days of the Google Cloud billing export, after credits. CostLens." : "Estimate from the last 30 days of the AWS bill, before credits and tax. CostLens.";
      const copy = () => navigator.clipboard.writeText([r.title, "", r.lead, ...r.notes.map(n => "- " + n), ...r.checks.map(c => `- ${c.name}: ${c.text}`), "", basis].join("\n"))
        .then(() => U().toast("Copied"), () => U().toast("The browser did not allow copying."));
      const card = el("section", { class: "card dash whatif", "data-state": r.state, "aria-label": r.title },
        s.action !== "none" || r.state !== "ok" ? el("div", { class: "card-head" }, el("div", {}, el("h3", { class: "dash-title", text: r.title }), el("p", { class: "dash-lead", "aria-live": "polite", text: r.lead })),
          el("div", { class: "card-actions" }, el("button", { class: "btn-ghost", type: "button", text: "Copy", onclick: copy })))
          : null,
        r.notes.length ? el("ul", { class: "dash-points whatif-notes" }, r.notes.map(n => el("li", { text: n }))) : null,
        r.state === "ok" && controls.childElementCount ? controls : null, kpis, bars,
        el("div", { class: "whatif-safe" }), el("div", { class: "whatif-talk" }),
        r.checks.length ? el("div", { class: "whatif-checks" }, el("h4", { text: "Good to know" }), el("dl", {}, r.checks.map(c => el("div", {}, el("dt", { text: c.name }), el("dd", { text: c.text }))))) : null,
        r.items.length ? table(r, change, answered) : null,
        r.ended && r.ended.length ? el("details", { class: "whatif-ended" }, el("summary", { text: `Already stopped: ${r.ended_count}` }), el("ul", {}, r.ended.map(e => el("li", { text: `${e.name} (${e.service}), last charged ${e.last}, ${e.cost} in the last 30 days` }))),
          r.ended_count > r.ended.length ? el("p", { class: "muted", text: `And ${r.ended_count - r.ended.length} more.` }) : null) : null,
azure() ? el("div", { class: "dash-foot" }, "An estimate from the last 30 days of the Azure cost export", r.data_through ? ` (up to ${U().fmtDate(r.data_through.slice(0, 10))})` : "", ", actual cost. Nothing changes in Azure.")
          : gcp() ? el("div", { class: "dash-foot" }, "An estimate from the last 30 days of the Google Cloud billing export", r.data_through ? ` (up to ${U().fmtDate(r.data_through.slice(0, 10))})` : "", ", after credits. Nothing changes in Google Cloud.")
          : el("div", { class: "dash-foot" }, "An estimate from the last 30 days", r.data_through ? ` (up to ${U().fmtDate(r.data_through)}, ${r.data_through.slice(11, 13)}:00 UTC)` : "", ", before credits and tax. Nothing changes in AWS."));
      holder.replaceChildren(card);
      inspect(r, card);
    }

    // After the figures: look at the live resources, then let the agent explain. Each change starts this again.
    async function inspect(r, card) {
      const turn = token.turn, old = () => holder._whatif !== token || token.turn !== turn;
      const safe = card.querySelector(".whatif-safe"), talk = card.querySelector(".whatif-talk");
      if (r.state === "no_data" || r.state === "ended") { safe.hidden = talk.hidden = true; return; }
      if (r.state === "choose" || r.state === "misfit") { safe.hidden = true; chat(r, talk, old); return; } // nothing to check live: the agent answers about what is listed
      safe.append(el("h4", { text: `What we found in ${cloud()}` }), waiting(azure() ? "Looking in Azure's records at what uses these, their load and who changed them…" :
        gcp() ? "Looking in Google Cloud's resource list at what uses these…" : "Looking in AWS at what these are attached to and who uses them…"));
      let c;
      try { c = await U().api("/api/whatif/check", { method: "POST", body: { scenario: clean(r.scenario) } }); }
      catch (e) { c = { checks: [], summary: "The live check did not finish: " + e.message }; }
      if (old()) return;
      safe.lastChild.remove();
      safe.hidden = !c.summary && !c.checks.length;
      if (c.summary) safe.append(el("p", { class: "whatif-summary", "aria-live": "polite", text: c.summary }));
      c.checks.forEach((x, n) => safe.append(verdict(x, n < 3)));
      if (c.checks.length < c.total) safe.append(el("p", { class: "muted", text: `The ${c.checks.length} items that matter most were checked. Choose fewer items below to check the others.` }));
      c.checks.forEach(x => { const row = card.querySelector(`[data-item="${CSS.escape(x.id)}"] b`); if (row) row.after(" ", pill(x.verdict)); });
      chat(r, talk, old);
    }

    function verdict(x, open) {
      const chain = x.chain.length ? el("ol", { class: "whatif-chain", "aria-label": "What it is connected to" }, x.chain.map(n => el("li", {}, el("small", { text: n.kind }), el("b", { text: n.name }), n.state ? el("span", { text: n.state }) : null))) : null;
      const list = (title, rows) => rows.length ? el("div", {}, el("h5", { text: title }), el("ul", {}, rows.map(t => el("li", { text: U().localTimes(t) })))) : null;
      return el("details", Object.assign({ class: "whatif-check", "data-verdict": x.verdict }, open ? { open: "" } : {}),
        el("summary", {}, pill(x.verdict), el("b", { text: x.name }), x.saving ? el("span", { class: "whatif-worth", text: x.saving + " a month" }) : null, el("span", { class: "whatif-head", text: x.headline })),
        chain, el("div", { class: "whatif-why" }, list("What we found", x.facts), list("The safe way", x.steps), list("What we could not check", x.unknown)));
    }

    // Ask about it: a conversation with the agent under the live check, like Ask. It has the bill, the live check and, when a question
    // names a change ("what if I delete it?"), the exact figures for that change. It cannot change anything.
    function chat(r, talk, old) {
      const live = U().state.status && U().state.status.model && U().state.status.model.mode === "model";
      const picked = r.items.filter(i => i.picked), basis = picked.length ? picked : r.items;
      if (!basis.length) { talk.hidden = true; return; }
      const q0 = first;
      first = "";
      talk.append(el("h4", { text: "Ask about it" }));
      if (!live) {
        if (q0) talk.append(el("p", { class: "whatif-q", text: q0 }));
        talk.append(el("p", { class: "muted", text: daily() ? `Questions are answered by the AI model, which is not connected here. The figures above come from the ${cloud()} bill.`
          : "Questions are answered by the AI model, which is not connected here. The figures and checks above come from the bill and AWS." }));
        return;
      }
      const log = el("div", { class: "whatif-log", "aria-live": "polite" });
      const field = el("textarea", { rows: "2", maxlength: "1000", id: "whatifAsk", "aria-label": "Ask about it",
        placeholder: picked.length === 1 ? `Ask anything about ${picked[0].name}: is it safe to remove? what if I keep it?` : "Ask anything about these: is it safe to remove them? what if I keep them?" });
      const send = el("button", { class: "btn", type: "submit", text: "Ask" });
      const chips = el("div", { class: "followups" });
      const ask = async question => {
        if (!question || send.disabled) return;
        field.value = "";
        send.disabled = true;
        const spot = el("div", { class: "whatif-answer" }, el("p", { class: "whatif-q", text: question }), waiting(daily() ? `Reading the ${cloud()} bill…` : "Checking the bill and AWS…"));
        log.append(spot);
        let text;
        try {
          const a = await U().api("/api/whatif/ask", { method: "POST", body: { scenario: clean(r.scenario), question, first: question === q0, conversation_id: U().state.conversationId } });
          if (a.conversation_id) U().state.conversationId = a.conversation_id;
          text = a.message;
        } catch (e) { text = "The answer is not available: " + e.message; }
        send.disabled = false;
        if (old()) return;
        spot.lastChild.remove();
        spot.append(el("div", { class: "whatif-text" }, U().localTimes(text).split(/\n+/).map(line => el("p", { class: /^\s*[-•*]\s/.test(line) ? "point" : "", text: line.replace(/^\s*[-•*]\s+/, "").replace(/\*\*/g, "") }))));
        [...chips.children].forEach(c => { if (c.textContent === question) c.remove(); });
        chips.hidden = !chips.childElementCount;
      };
      chips.append(...ideas(basis).map(q => el("button", { class: "followup", type: "button", text: q, onclick: () => ask(q) })));
      field.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(field.value.trim()); } });
      talk.append(log, chips, el("form", { class: "whatif-chat", onsubmit: e => { e.preventDefault(); ask(field.value.trim()); } }, field, send),
        el("p", { class: "muted", text: azure() ? "Answered by AI from the Azure bill and Azure's own records. It cannot change anything."
          : gcp() ? "Answered by AI from the Google Cloud bill on this screen. It cannot change anything."
          : "Answered by AI from the bill and the live check in AWS. It cannot change anything." }));
      if (q0) ask(q0);
    }

    function table(r, change, answered) {
      const s = r.scenario, box = el("div", { class: "tbl-wrap whatif-items" });
      const chosen = () => r.items.filter(i => i.picked).map(i => i.id);
      const toggle = (id, on) => change({ items: on ? chosen().concat([id]) : chosen().filter(x => x !== id) });
      const accounts = new Set(r.items.map(i => i.account)).size;
      const some = r.items.some(i => i.picked), every = r.items.every(i => i.picked);
      const head = el("input", { type: "checkbox", "aria-label": "Choose all items", onchange: e => change({ items: e.target.checked ? r.items.map(i => i.id) : [] }) });
      head.checked = every; head.indeterminate = some && !every;
      const turn = (text, n) => { const b = el("button", { class: "btn-ghost", type: "button", text, onclick: () => { all = true; load(clean(Object.assign({}, s, { page: n, items: [] }))); } }); b.disabled = n < 1 || n > r.pages; return b; };
      const paint = () => {
        const shown = all ? r.items : r.items.slice(0, ROWS), hidden = r.items.length - shown.length;
        box.replaceChildren(...[el("table", { class: "tbl" },
          el("thead", {}, el("tr", {}, el("th", {}, head), el("th", { text: "Item" }), el("th", { class: "num", text: "Now" }), answered ? el("th", { class: "num", text: "After" }) : null, answered ? el("th", { class: "num", text: "Saving" }) : null)),
          el("tbody", {}, shown.map(i => {
            const tick = el("input", { type: "checkbox", "aria-label": `Include ${i.name}`, onchange: e => toggle(i.id, e.target.checked) });
            tick.checked = i.picked;
            return el("tr", { class: i.picked ? "" : "off", "data-item": i.id }, el("td", {}, tick),
              el("td", {}, el("b", { text: i.name, title: i.resource || i.name }), el("small", { text: [i.kind === "Use" ? i.service : i.kind, i.short !== i.name ? i.short : "", place(i.region), accounts > 1 ? i.account : ""].filter(Boolean).join(" · ") + (i.picked && i.why ? ". " + i.why : "") })),
              el("td", { class: "num", text: i.now }), answered ? el("td", { class: "num", text: i.picked ? i.after : "–" }) : null,
              answered ? el("td", { class: "num " + (i.picked && i.better > 0 ? "down" : i.picked && i.better < 0 ? "up" : ""), text: i.picked && i.better ? i.saving : "–" }) : null);
          }))),
          hidden ? el("button", { class: "btn-ghost", type: "button", text: `Show ${hidden} more`, onclick: () => { all = true; paint(); } }) : null,
          r.pages > 1 && r.section ? el("nav", { class: "whatif-pages", "aria-label": "Pages" }, turn("← Previous", r.page - 1), el("span", { text: `${many(r.from)}–${many(Math.min(r.from + 79, r.running_items))} of ${many(r.running_items)}` }), turn("Next →", r.page + 1)) : null].filter(Boolean));
      };
      paint();
      return box;
    }
  }

  // The What-if tab: ask in words, or open a section (Compute, Storage, Network…) and ask about what is in it.

  function page() {
    const root = document.getElementById("whatifPage"), top = el("div"), note = el("div"), holder = el("div");
    let last = null, map = null, here = null, off = null, account = ""; // off: stopped servers, account: the chosen account, here: the open section {section, kind, find}
    const show = scenario => scenario.section ? { section: scenario.section, kind: scenario.kind || "", find: scenario.find || "" } : null;

    const keep = s => { last = s; };
    const open = (section, kind, find) => {
      here = { section, kind: kind || "", find: find || "" };
      last = null;
      note.replaceChildren();
      head("");
      render(holder, { action: "none", items: [], ...here, filters: account ? { account: [account] } : {} }, { onScenario: keep });
      if (section === "compute") note.replaceChildren(stopped() || "");
    };

    // Servers that are off. They are not on the bill, but their disks and fixed IP addresses are.
    function stopped() {
      if (!off || !off.servers.length) return null;
      const rows = off.servers.filter(s => !account || s.account_id === account);
      if (!rows.length) return null;
      const remove = s => {
        here = here || { section: "", kind: "", find: "" };
        note.replaceChildren(); head("");
        render(holder, { action: "delete", items: s.parts.map(p => p.item), words: s.parts.slice(0, 8).map(p => p.id), label: `what is left of ${s.name}` }, { onScenario: keep });
      };
      const thing = azure() ? "machine" : gcp() ? "VM" : "server";
      return el("details", Object.assign({ class: "whatif-off" }, rows.length < 6 ? { open: "" } : {}), el("summary", {}, el("b", { text: `${many(rows.length)} stopped ${thing}${rows.length === 1 ? "" : "s"} still cost${rows.length === 1 ? "s" : ""} money` }),
        el("span", { class: "muted", text: account ? "" : `${off.total} a month` })),
        el("p", { class: "muted", text: azure() ? "A deallocated machine is free, but its disks and public IP addresses are not. These costs are already counted under Storage and Network."
          : gcp() ? "A stopped VM pays nothing for its processor and memory, but its disks and static IP addresses still cost money. These costs are already counted under Storage and Network."
          : "A stopped server is free, but its disks and fixed IP addresses are not. These costs are already counted under Storage and Network." }),
        el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" }, el("tbody", {}, rows.map(s => el("tr", {}, el("td", {}, el("b", { text: s.name }),
          el("small", { text: [s.type, s.since ? "stopped since " + U().fmtDate(s.since) : "", `${s.disks} disk${s.disks === 1 ? "" : "s"}`, s.addresses ? `${s.addresses} ${azure() ? "public IP" : gcp() ? "static IP" : "fixed IP"}` : "", place(s.region), map.accounts.length > 1 ? s.account : ""].filter(Boolean).join(" · ") })),
          el("td", { class: "num", text: s.now }), el("td", {}, s.parts.length ? el("button", { class: "btn-ghost", type: "button", text: "What if I delete it?", "aria-label": `What if I delete ${s.name}?`, onclick: () => remove(s) }) : null)))))));
    }

    function head() {
      const s = here && map && map.sections.find(x => x.id === here.section), name = s ? s.name : "";
      const parts = []; // no question box here: pick a section, tick items, then ask in the card
      if (here) parts.unshift(el("nav", { class: "whatif-path", "aria-label": "Sections" }, el("button", { class: "btn-ghost", type: "button", text: "← All sections", onclick: home }), s ? el("h3", { text: name }) : null,
        s ? el("span", { class: "muted", text: `${many(s.items)} running · ${s.now} a month` }) : null));
      if (s) {
        const find = el("input", { type: "search", maxlength: "80", placeholder: "Find a name or an ID", "aria-label": `Find in ${name}`, value: here.find });
        find.addEventListener("search", () => { if (!find.value && here.find) open(s.id, here.kind, ""); });
        const chip = (id, label, count) => el("button", { class: "whatif-chip" + (here.kind === id ? " active" : ""), type: "button", "aria-pressed": String(here.kind === id), onclick: () => open(s.id, id, "") }, label, el("small", { text: many(count) }));
        parts.push(el("div", { class: "whatif-narrow" }, s.kinds.length > 1 ? [chip("", "All", s.items), s.kinds.map(k => chip(k.id, k.name, k.items))] : null,
          el("form", { class: "whatif-find", role: "search", onsubmit: e => { e.preventDefault(); open(s.id, here.kind, find.value.trim()); } }, find, el("button", { class: "btn-ghost", type: "submit", text: "Find" }))));
      }
      top.replaceChildren(...parts);
    }

    function home() {
      here = last = null;
      holder._whatif = null;
      note.replaceChildren();
      head("");
      if (!map) return;
      if (map.status !== "ok") { holder.replaceChildren(el("div", { class: "notice neutral", text: "There is no bill for the last 30 days yet." })); return; }
      const used = map.sections.filter(s => s.items).sort((a, b) => b.level - a.level), empty = map.sections.filter(s => !s.items && s.id !== "other");
      const billed = (map.accounts || []).filter(a => a.billed), later = map.live ? (map.accounts || []).filter(a => !a.billed) : [];
      const pickAccount = billed.length > 1 ? el("select", { "aria-label": "Account", onchange: e => { account = e.target.value; begin(); } }, [["", `All ${billed.length} accounts`], ...billed.map(a => [a.id, a.name])].map(([v, t]) => el("option", { value: v, text: t }))) : null;
      if (pickAccount) pickAccount.value = account;
      const inside = s => s.kinds.slice(0, 4).map(k => `${k.name} ${many(k.items)}`).join(", ") + (s.kinds.length > 4 ? `, ${s.kinds.length - 4} more` : "");
      const tile = s => el("button", { class: "whatif-section", type: "button", "data-section": s.id, title: `${s.name}: ${s.now} a month. ${inside(s)}`, onclick: () => open(s.id) },
        el("b", { text: s.name }), el("strong", { text: s.now }));
      const unseen = [empty.length ? `Nothing running in: ${empty.map(s => s.name).join(", ")}.` : "",
        later.length ? `No costs on the bill yet for ${later.map(a => a.name).join(", ")}. ${later.length === 1 ? "It appears" : "They appear"} here by ${later.length === 1 ? "itself" : "themselves"} with the first charge.` : ""].filter(Boolean);
      holder.replaceChildren(el("div", { class: "whatif-all" }, el("h3", {}, el("strong", { text: map.total }), " a month, right now"), el("span", { class: "muted", text: `${many(map.items)} things running. Pick a section to look inside.` }), pickAccount || ""),
        el("div", { class: "whatif-small" }, used.map(tile)), stopped() || "",
        unseen.length ? U().how("What is not shown here", unseen) : "");
    }


    root.replaceChildren(el("div", { class: "page-head" }, el("h2", { text: "What if you changed something?" }), el("p", { class: "muted", text: `See the saving and the risk first. Nothing changes in ${cloud()}.` })), top, note, holder);
    function begin() {
      head("");
      holder.replaceChildren(waiting("Reading what is still running from your bill…"));
      const start = holder.firstChild;
      U().api("/api/whatif/sections" + (account ? "?account=" + account : "")).then(r => { map = r; if (!here && holder.firstChild === start) home(); else if (here) head(""); },
        e => { if (holder.firstChild === start) holder.replaceChildren(el("div", { class: "notice error" }, el("div", { text: e.message }), el("button", { class: "btn-ghost", type: "button", text: "Retry", onclick: begin }))); });
    }
    begin();
    U().api("/api/whatif/stopped").then(r => { off = r; if (!map) return; if (!here) home(); else if (here.section === "compute" && !note.firstChild && last && !(last.items || []).length) note.replaceChildren(stopped() || ""); }, () => {});
  }

  window.CostLensWhatIf = { render, page };
})();
