/* The Savings logbook: the decision form on a recommendation, and the page that shows every decision by service. Text is set with textContent only. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const usd = nanos => window.CostCharts.money(Math.round(nanos / 1e7));
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;
  const STATUS = { waiting_owner: "Waiting for the owner", awaiting_approval: "Waiting for approval", approved: "Approved, to do", done: "Implemented", confirmed: "Implemented",
    measured: "Saving measured", kept: "Kept", snoozed: "Snoozed", handed_off: "Handed on", wrong: "Marked wrong" };
  // The steps of a decision. "Owner confirmed" is there only when the owner was asked. Implemented is seen by CostLens in the cloud
  // (or, for a change it cannot see, marked by a person); Measured follows on the bill 30 days later.
  const stepsOf = d => ["Decided"].concat(d.ask_owner ? ["Owner confirmed"] : [], ["Approved", "Implemented", "Measured"]);
  const stepAt = d => {
    const owner = d.ask_owner ? 1 : 0;
    if (d.status === "waiting_owner") return 0;
    if (d.status === "awaiting_approval") return owner;
    return { approved: 1, done: 2, confirmed: 2, measured: 3 }[d.status] + owner;
  };
  const ENDS = ["kept", "snoozed", "handed_off", "wrong"];
  const FLAGS = { waiting_owner: "Waiting for the owner", review_due: "Review due", not_done: "Not done in time", came_back: "Came back", snooze_ended: "Snooze ended" };
  const statusText = s => STATUS[s] || s;
  const addDays = n => { const d = new Date(); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };

  // The steps as dots; with names in the form, without in the table, where the status is written beside them.
  function progress(d, named) {
    if (ENDS.includes(d.status)) return null;
    const at = stepAt(d), steps = stepsOf(d);
    return h("ol", { class: "dec-steps" + (named ? "" : " dots"), "aria-label": "Progress: " + steps.map((n, i) => n + (i <= at ? " yes" : " not yet")).join(", ") },
      steps.map((name, i) => h("li", { class: i <= at ? "on" : "", "data-step": name.toLowerCase().replace(/ /g, "-"), title: name, text: named ? name : "" })));
  }
  const saving = d => d.measured_nanos != null ? `${usd(d.measured_nanos)} a month, measured` : d.saving_nanos != null ? `${usd(d.saving_nanos)} a month, expected` : "Not estimated";

  // ------------------------------------------------------------------ the form on one recommendation
  async function form(box, rec, _investigation, onSaved) {
    box.replaceChildren(h("p", { class: "muted", text: "Reading the choices for this resource…" }));
    const ask = { recommendation_id: rec.id, service: rec.service, recommendation: rec };
    let found;
    try { found = await U().api("/api/decisions/options", { method: "POST", body: ask }); }
    catch (e) { box.replaceChildren(h("p", { class: "notice error", role: "alert", text: e.message })); return; }
    let changing = !found.decision;
    const call = async (path, extra, button) => {
      if (button) button.disabled = true;
      try {
        const saved = await U().api(path, { method: "POST", body: Object.assign({ recommendation_id: rec.id }, extra) });
        found.decision = saved.cleared ? null : saved; changing = !found.decision; onSaved(found.decision); draw();
        U().toast(saved.cleared ? "Decision cleared" : path.endsWith("ask-owner") ? `Sent to ${(saved.owners || [saved.owner]).join(" and ")}` : statusText(saved.status));
      } catch (e) { U().toast(e.message); if (button) button.disabled = false; }
    };

    function current(d) {
      const doneOn = h("input", { type: "date", "aria-label": "Day it was done", value: new Date().toISOString().slice(0, 10), max: new Date().toISOString().slice(0, 10) });
      const lines = [
        `Decided by ${d.decided_by}, ${U().fmtTs(d.decided_at)}.`,
        d.approved_by ? `Approved by ${d.approved_by}${d.approval_note === "Needs no approval" ? " (needs no approval)" : ""}.` : null,
        d.planned_on ? `Planned for ${U().fmtDate(d.planned_on)}.` : null,
        d.status === "confirmed" || (d.status === "measured" && d.confirmed_at) ? `Implemented: ${(d.confirm_note || "seen by CostLens").replace(/^Seen/, "seen")} on ${U().fmtTs(d.confirmed_at)}.`
          : d.done_on ? `Implemented on ${U().fmtDate(d.done_on)}${d.done_by ? ", marked by " + d.done_by : ""}.` : null,
        d.owner ? `${(d.owners || []).length > 1 ? "Owners" : "Owner"}: ${(d.owners || [d.owner]).join(" and ")}${d.team ? ", " + d.team : ""}.` : null, d.review_on && d.status === "kept" ? `Look again on ${U().fmtDate(d.review_on)}.` : null,
        d.snooze_until && d.status === "snoozed" ? `Snoozed until ${U().fmtDate(d.snooze_until)}.` : null, d.came_back_at ? `The change has come back in ${state.cloud === "azure" ? "Azure" : state.cloud === "gcp" ? "Google Cloud" : "the account"}.` : null,
        d.owner_state === "asked" ? `Asked ${(d.owners || [d.owner]).join(" and ")} on ${U().fmtTs(d.owner_asked_at)}${d.owner_reminders ? `, reminded ${d.owner_reminders} time${d.owner_reminders === 1 ? "" : "s"}` : ""}`
          + (Object.entries(d.owner_asks || {}).filter(([, a]) => a.state === "confirmed").map(([who]) => `; ${who} said yes`).join("")) + "; waiting for an answer." : null,
        d.owner_state === "to_ask" ? `The email to ${d.owner} was not sent yet.` : null,
        d.owner_state === "confirmed" ? `The owner, ${d.owner}, confirmed on ${U().fmtTs(d.owner_answer_at)}${d.owner_note ? ": " + d.owner_note : "."}` : null].filter(Boolean);
      const seen = (found.choices.find(c => c.key === d.choice) || {}).seen; // CostLens sees this change in the cloud by itself
      const mayAsk = found.owner_mail && d.owner && ["waiting_owner", "awaiting_approval", "approved"].includes(d.status);
      return h("div", { class: "dec-current" }, h("b", { text: `${d.choice_label} · ${statusText(d.status)}` }), progress(d, true),
        h("p", { class: "muted", text: lines.join(" ") }), d.note ? h("p", { text: "Note: " + d.note }) : null,
        !ENDS.includes(d.status) ? h("p", { text: "Saving: " + saving(d) + (d.saving_basis && d.measured_nanos == null ? ` (${d.saving_basis.toLowerCase()})` : "") }) : null,
        h("div", { class: "inv-actions" }, ...[
          d.status === "awaiting_approval" && found.can_approve ? h("button", { class: "btn", type: "button", text: "Approve", onclick: e => call("/api/decisions/approve", {}, e.target) }) : null,
          d.status === "awaiting_approval" && !found.can_approve ? h("span", { class: "muted", text: "An approver or an administrator approves this." }) : null,
          d.status === "approved" && !seen ? h("span", { class: "dec-done" }, doneOn, h("button", { class: "btn", type: "button", text: "Mark as implemented", onclick: e => call("/api/decisions/done", { done_on: doneOn.value }, e.target) })) : null,
          mayAsk ? h("button", { class: d.status === "waiting_owner" ? "btn" : "btn-ghost", type: "button", text: d.owner_state === "asked" ? "Send to the owner again" : "Ask the owner to confirm",
            title: "Emails a one-time link; until the owner answers, the change waits", onclick: e => call("/api/decisions/ask-owner", {}, e.target) }) : null,
          h("button", { class: "btn-ghost", type: "button", text: "Change decision", onclick: () => { changing = true; draw(); } }),
          h("button", { class: "btn-ghost", type: "button", text: "Clear", onclick: e => { if (window.confirm("Clear this decision and its history?")) call("/api/decisions/clear", {}, e.target); } })].filter(Boolean)),
        h("p", { class: "muted", text: (() => {
          const where = found.cloud === "gcp" ? "Google Cloud" : found.cloud === "azure" ? "Azure" : "AWS";
          return `Kept in CostLens only. Nothing changes in ${where}. ` + (seen
            ? `Once the change is made, CostLens sees it in ${where} at its hourly look and moves this to Implemented by itself; 30 days later it measures the saving on the bill.`
            : `CostLens cannot see this change in ${where} by itself, so mark it implemented once it is made; 30 days later it measures the saving on the bill.`);
        })() }));
    }

    function chooser() {
      const name = "dec-" + Math.random().toString(36).slice(2);
      // No note or planned date on the way to approval (owner's decision, 29 December 2026): a reason is asked only where one is needed
      const d = found.decision || {}, note = h("textarea", { rows: "2", maxlength: "1000", "aria-label": "Reason" });
      note.value = d.note || "";
      // Owners: one or two addresses, each must say yes. Filled from the resource's owner tag when it has one; a tag can be out of date, so it stays editable.
      const tag = found.tag_owner || {};
      const owner = h("input", { type: "text", inputmode: "email", "aria-label": "Owner email", placeholder: "owner@company.com, second@company.com",
                                 value: (d.owners || []).join(", ") || d.owner || tag.email || "" });
      const team = h("input", { "aria-label": "Team", placeholder: "Team", maxlength: "120", value: d.team || (!tag.email && tag.value) || "" });
      const fromTag = tag.value && !d.owner ? h("small", { class: "muted dec-tag-hint",
        text: tag.email ? `From the resource's "${tag.tag}" tag. Change it if that person has left or moved; whoever is asked can also pass it to the right owner.`
          : `The resource's "${tag.tag}" tag says "${tag.value}", which is not an email address.` }) : null;
      const review = h("input", { type: "date", "aria-label": "Look again on", value: d.review_on || addDays(90) });
      const snooze = h("input", { type: "date", "aria-label": "Snooze until", value: d.snooze_until || addDays(30) });
      const said = h("p", { role: "status", class: "bg-said" }), save = h("button", { class: "btn", type: "submit", text: "Save decision" });
      const askOwner = h("input", { type: "checkbox", disabled: !found.owner_mail }); askOwner.checked = !!found.owner_mail && d.owner_state !== "confirmed" && (!!d.ask_owner || !!owner.value.trim());
      let askTouched = false;
      askOwner.addEventListener("change", () => { askTouched = true; });
      owner.addEventListener("input", () => { // naming the owner asks them; the fields are rebuilt only when that changes
        if (!askTouched && found.owner_mail && askOwner.checked !== !!owner.value.trim()) { askOwner.checked = !!owner.value.trim(); fields(); }
      });
      let picked = found.choices.find(c => c.key === d.choice) || found.choices[0];
      const rows = found.choices.map(c => {
        const radio = h("input", { type: "radio", name, value: c.key, onchange: () => { picked = c; fields(); } }); radio.checked = c === picked;
        return h("label", { class: "dec-choice" + (c.risky ? " risky" : "") }, radio,
          h("span", { class: "dec-choice-text" }, h("span", {}, h("b", { text: c.label }), c.primary ? h("span", { class: "dec-tag", text: "Recommended" }) : null,
            c.risky ? h("span", { class: "dec-tag risky", text: "Cannot be undone" }) : null), h("small", { text: c.does + (c.note ? " " + c.note : "") })),
          h("span", { class: "dec-choice-save", text: ["keep", "snooze", "hand_off", "wrong"].includes(c.key) ? "" : c.saving_nanos != null ? usd(c.saving_nanos) + " a month" : "Not estimated" }));
      });
      const extra = h("div", { class: "dec-fields" });
      function fields() {
        // Rebuilding the fields moves their inputs, which takes the cursor out of the one being typed in: put it back where it was.
        const typing = extra.contains(document.activeElement) ? document.activeElement : null;
        const at = typing && typeof typing.selectionStart === "number" ? [typing.selectionStart, typing.selectionEnd] : null;
        build();
        if (typing && typing.isConnected) { typing.focus(); if (at) try { typing.setSelectionRange(...at); } catch (_) { /* not a text field */ } }
      }
      function build() {
        const k = picked.key, ends = ["keep", "snooze", "hand_off", "wrong"].includes(k);
        const why = k === "keep" || k === "wrong" || (picked.risky && !(askOwner.checked && owner.value.trim())); // asking the owner replaces "why it is safe"
        note.placeholder = k === "keep" ? "Why it stays" : k === "wrong" ? "What the finding got wrong" : "Why this is safe";
        note.required = why;
        owner.required = k === "hand_off" || (askOwner.checked && !["keep", "snooze", "hand_off", "wrong"].includes(k));
        extra.replaceChildren(...[
          why ? h("label", {}, "Reason (needed)", note) : null,
          h("div", { class: "dec-two" }, h("label", {}, k === "hand_off" ? "Owner who should decide (needed)" : "Owners (one, or two who must both say yes)", owner, fromTag), h("label", {}, "Team", team)),
          k === "keep" ? h("label", {}, "Look again on", review) : null, k === "snooze" ? h("label", {}, "Snooze until", snooze) : null,
          !ends ? h("label", { class: "dec-ask" }, askOwner, h("span", {}, h("b", { text: "Ask the owner to confirm" }),
            h("small", { text: found.owner_mail ? "CostLens emails each owner what changes, why, what it saves and whether it can be undone, with a summary written by its AI. "
              + "When every owner says yes it is approved here; a no keeps it, with their reason. Someone who is not the owner can name who is." : "Email is not switched on for this site." }))) : null,
          picked.risky && !found.can_approve ? h("p", { class: "muted", text: "This change cannot be undone, so an approver or an administrator approves it before it is done." }) : null].filter(Boolean));
      }
      askOwner.addEventListener("change", fields);
      fields();
      return h("form", { class: "dec-form", onsubmit: async e => {
        e.preventDefault(); save.disabled = true; said.textContent = "";
        const k = picked.key;
        try {
          const saved = await U().api("/api/decisions", { method: "POST", body: Object.assign({}, ask, { choice: k, note: note.required ? note.value : "", owner: owner.value.trim(), team: team.value.trim() },
            k === "keep" ? { review_on: review.value } : {}, k === "snooze" ? { snooze_until: snooze.value } : {},
            !["keep", "snooze", "hand_off", "wrong"].includes(k) && askOwner.checked ? { ask_owner: true } : {}) });
          found.decision = saved; changing = false; onSaved(saved); draw();
          U().toast(saved.mail_problem || (saved.status === "waiting_owner" ? `Saved, and sent to ${(saved.owners || [saved.owner]).join(" and ")}` : "Decision saved: " + statusText(saved.status)));
        } catch (error) { said.textContent = error.message; save.disabled = false; }
      } },
        h("p", { class: "muted", text: `Choices for this ${found.family_one}, the recommended one first. Each shows its own saving.` }),
        h("fieldset", { class: "dec-choices" }, h("legend", { class: "sr-only", text: "Decision" }), ...rows), extra, said,
        h("div", { class: "inv-actions" }, save, found.decision ? h("button", { class: "btn-ghost", type: "button", text: "Cancel", onclick: () => { changing = false; draw(); } }) : null,
          h("span", { class: "muted", text: `Kept in CostLens only. Nothing changes in ${found.cloud === "azure" ? "Azure" : found.cloud === "gcp" ? "Google Cloud" : "AWS"}.` })));
    }
    function draw() { box.replaceChildren(found.decision && !changing ? current(found.decision) : chooser()); }
    draw();
    // The decision moves on elsewhere: an owner answers by email, an approver approves, the hourly look sees the change made.
    // Follow it here without a reload: every 10 seconds while someone is being waited for, every minute until it is measured.
    const MOVING = ["waiting_owner", "awaiting_approval", "approved", "done", "confirmed"];
    const follow = async () => {
      if (!box.isConnected) return;
      const was = found.decision;
      if (was && MOVING.includes(was.status) && !changing && !document.hidden) {
        try {
          const now = ((await U().api("/api/decisions")).decisions || []).find(x => x.recommendation_id === rec.id);
          if (now && box.isConnected && !changing && found.decision === was && (now.status !== was.status || now.updated_at !== was.updated_at)) {
            found.decision = now; onSaved(now); draw();
            if (now.status !== was.status) U().toast(statusText(now.status));
          }
        } catch (_) { /* the next look tries again */ }
      }
      setTimeout(follow, was && ["waiting_owner", "awaiting_approval"].includes(was.status) ? 10000 : 60000);
    };
    setTimeout(follow, 10000);
  }

  // ------------------------------------------------------------------ the Savings logbook page
  let state = null, view = null;
  const fresh = () => ({ family: "all", owner: "", account: "", flag: "", text: "", open: {}, shown: {}, picked: new Set() });
  const matches = d => (view.family === "all" || d.family === view.family) && (!view.owner || d.owner === view.owner) && (!view.account || d.account === view.account)
    && (!view.flag || d.attention.includes(view.flag)) && (!view.text || [d.resource_id, d.title, d.choice_label, d.note, d.owner, d.team, d.account, d.region].join(" ").toLowerCase().includes(view.text.toLowerCase()));

  function csv(rows) {
    const cell = v => { let s = v == null ? "" : String(v); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; };
    const money = n => n == null ? "" : (n / 1e9).toFixed(2);
    const head = ["Service", "Resource", "Account", "Region", "Decision", "Status", "Owner", "Team", "Planned", "Decided by", "Decided at", "Approved by", "Done on",
      "Expected saving a month (USD)", "Measured saving a month (USD)", "Note", "Recommendation"];
    const lines = [head].concat(rows.map(d => [d.family_label, d.resource_id, d.account, d.region, d.choice_label, statusText(d.status), d.owner, d.team, d.planned_on,
      d.decided_by, d.decided_at, d.approved_by, d.done_on, money(d.saving_nanos), money(d.measured_nanos), d.note, d.title]));
    const blob = new Blob([lines.map(l => l.map(cell).join(",")).join("\r\n")], { type: "text/csv;charset=utf-8" });
    const a = h("a", { href: URL.createObjectURL(blob), download: `costlens-savings-logbook-${new Date().toISOString().slice(0, 10)}.csv` });
    document.body.appendChild(a); a.click(); a.remove();
  }

  async function act(path, d, extra, button) {
    button.disabled = true;
    try { await U().api(path, { method: "POST", body: Object.assign({ recommendation_id: d.recommendation_id }, extra) }); await load(); }
    catch (e) { U().toast(e.message); button.disabled = false; }
  }

  function table(key, rows) {
    const shown = view.shown[key] || 5, today = new Date().toISOString().slice(0, 10);
    return h("div", {}, h("div", { class: "tbl-wrap" }, h("table", { class: "tbl dec-table" },
      h("colgroup", {}, ["pick", "res", "where", "owner", "prog", "save", "acts"].map(c => h("col", { class: "dc-" + c }))),
      h("thead", {}, h("tr", {}, ["", "Resource", "Where", "Owner", "Progress", "Saving a month", ""].map((t, i) => h("th", { class: ["", "", "dc-where", "dc-owner", "", "num", ""][i], text: t })))),
      h("tbody", {}, rows.slice(0, shown).map(d => {
        const tick = h("input", { type: "checkbox", "aria-label": "Pick " + d.resource_id + " for export", onchange: e => { e.target.checked ? view.picked.add(d.recommendation_id) : view.picked.delete(d.recommendation_id); draw(); } });
        tick.checked = view.picked.has(d.recommendation_id);
        return h("tr", {},
          h("td", {}, tick),
          h("td", {}, h("b", { text: d.resource_id || d.recommendation_id }), h("small", { text: d.title || d.recommended_action || "" }),
            d.attention.length ? h("small", { class: "dec-flags", text: d.attention.map(f => FLAGS[f]).join(" · ") }) : null),
          h("td", { class: "dc-where" }, (d.account ? d.account + " · " : "") + (d.region || ""), h("small", { text: `Decided by ${d.decided_by}, ${U().fmtDate(d.decided_at.slice(0, 10))}` })),
          h("td", { class: "dc-owner" }, d.owner || "–", d.team ? h("small", { text: d.team }) : null),
          h("td", {}, h("span", { text: statusText(d.status) }), progress(d)),
          h("td", { class: "num" }, d.measured_nanos != null ? usd(d.measured_nanos) : d.saving_nanos != null ? usd(d.saving_nanos) : "–",
            h("small", { text: d.measured_nanos != null ? "measured" : d.saving_nanos != null ? "expected" : ENDS.includes(d.status) ? "" : "not estimated" })),
          h("td", { class: "dec-acts" }, ...[
            d.status === "awaiting_approval" && state.can_approve ? h("button", { class: "btn small", type: "button", text: "Approve", onclick: e => act("/api/decisions/approve", d, {}, e.target) }) : null,
            d.status === "waiting_owner" && state.can_edit && state.owner_mail ? h("button", { class: "btn small", type: "button", text: "Send again", title: "Emails the owner a new one-time link",
              onclick: e => act("/api/decisions/ask-owner", d, {}, e.target) }) : null,
            d.status === "approved" && state.can_edit ? h("button", { class: "btn small", type: "button", text: "Mark done today", title: "To give another day, open the recommendation in Optimize",
              onclick: e => act("/api/decisions/done", d, { done_on: today }, e.target) }) : null].filter(Boolean)));
      })))),
      rows.length > shown ? h("button", { type: "button", class: "btn small", text: `Show all ${rows.length}`, onclick: () => { view.shown[key] = rows.length; draw(); } }) : null);
  }

  function draw() {
    const page = document.getElementById("decisionsPage"), all = state.decisions, rows = all.filter(matches);
    const active = all.filter(d => ["approved", "done", "confirmed", "measured"].includes(d.status));
    const expected = active.filter(d => d.saving_nanos != null).reduce((a, d) => a + d.saving_nanos, 0);
    const measured = all.filter(d => d.measured_nanos != null);
    const count = flag => all.filter(d => d.attention.includes(flag)).length;
    const families = Object.keys(state.families).filter(f => all.some(d => d.family === f));
    const owners = [...new Set(all.map(d => d.owner).filter(Boolean))].sort(), accounts = [...new Set(all.map(d => d.account).filter(Boolean))].sort();
    const groups = new Map();
    rows.forEach(d => { const key = (view.family === "all" ? d.family_label + " · " : "") + d.choice_label; if (!groups.has(key)) groups.set(key, []); groups.get(key).push(d); });
    const picked = all.filter(d => view.picked.has(d.recommendation_id));
    const select = (label, value, list, set) => { const s = h("select", { "aria-label": label, onchange: e => { set(e.target.value); draw(); } }, h("option", { value: "", text: label }), list.map(v => h("option", { value: v, text: v }))); s.value = value; return s; };
    const search = h("input", { type: "search", class: "dec-search", placeholder: "Search resource, note, owner", "aria-label": "Search the savings logbook", value: view.text,
      oninput: e => { view.text = e.target.value; const at = e.target.selectionStart; draw(); const again = document.querySelector(".dec-search"); again.focus(); again.setSelectionRange(at, at); } });
    page.replaceChildren(...[
      h("div", { class: "page-head opt-head" }, h("h2", { text: "Savings logbook" }), h("p", { class: "muted", text: "What was decided on each recommendation, and what it saved." }),
        h("button", { type: "button", class: "btn small opt-queue", text: "Back to Optimize", onclick: () => U().showView("optimize") })),
      h("div", { class: "kpis" },
        U().kpi("Decided changes", String(active.length), expected ? `${usd(expected)} a month expected` : "Nothing priced yet"),
        U().kpi("Waiting for approval", String(all.filter(d => d.status === "awaiting_approval").length), "Changes that cannot be undone"),
        U().kpi(state.cloud === "azure" ? "Confirmed in Azure" : state.cloud === "gcp" ? "Confirmed in Google Cloud" : "Confirmed in the account", String(all.filter(d => ["confirmed", "measured"].includes(d.status)).length), "Seen by CostLens, not just marked done"),
        U().kpi("Saving measured", measured.length ? usd(measured.reduce((a, d) => a + d.measured_nanos, 0)) : "–", measured.length ? `A month, from the bill, ${plural(measured.length, "change")}` : `After ${state.measure_days} days on the bill`)),
      Object.keys(FLAGS).some(count) ? h("div", { class: "dec-attn", role: "group", "aria-label": "Needs attention" }, h("b", { text: "Needs attention" }),
        ...Object.keys(FLAGS).filter(count).map(f => h("button", { type: "button", class: "btn small" + (view.flag === f ? " primary" : ""), "aria-pressed": String(view.flag === f),
          text: `${FLAGS[f]} · ${count(f)}`, onclick: () => { view.flag = view.flag === f ? "" : f; draw(); } }))) : null,
      all.length ? h("div", { class: "dec-bar" },
        h("div", { class: "seg", role: "tablist", "aria-label": "Service" }, ["all"].concat(families).map(f => h("button", { type: "button", role: "tab", class: view.family === f ? "active" : "",
          "aria-selected": String(view.family === f), text: (f === "all" ? "All" : state.families[f]) + ` · ${all.filter(d => f === "all" || d.family === f).length}`,
          onclick: () => { view.family = f; view.picked = new Set(); draw(); } }))),
        h("div", { class: "dec-filters" }, owners.length ? select("Every owner", view.owner, owners, v => { view.owner = v; }) : null,
          accounts.length > 1 ? select("Every account", view.account, accounts, v => { view.account = v; }) : null, search,
          h("button", { type: "button", class: "btn small", text: picked.length ? `Export ${picked.length} picked` : `Export ${rows.length} shown`, disabled: !rows.length && !picked.length,
            onclick: () => csv(picked.length ? picked : rows) }))) : null,
      !all.length ? h("p", { class: "gov-empty", text: "The logbook is empty. Open a recommendation in Optimize and record what you will do with it." }) :
        !rows.length ? h("p", { class: "gov-empty", text: "No decision matches these filters." }) : null,
      ...[...groups.entries()].map(([key, list]) => {
        const exp = list.filter(d => d.saving_nanos != null && !ENDS.includes(d.status)).reduce((a, d) => a + d.saving_nanos, 0);
        const meas = list.filter(d => d.measured_nanos != null).reduce((a, d) => a + d.measured_nanos, 0);
        const open = view.open[key] !== false;
        return h("section", { class: "card dec-group" },
          h("button", { type: "button", class: "dec-group-head", "aria-expanded": String(open), onclick: () => { view.open[key] = !open; draw(); } },
            h("b", { text: key }), h("span", { text: plural(list.length, list[0].family === "s3" ? "bucket" : "resource") }),
            h("span", { class: "num", text: exp ? usd(exp) + " a month expected" : "" }), h("span", { class: "num", text: meas ? usd(meas) + " measured" : "" })),
          open ? table(key, list) : null);
      }),
      state.wrong_by_rule.length ? h("details", { class: "card dec-wrong" }, h("summary", { text: `Findings marked wrong · ${state.wrong_by_rule.reduce((a, w) => a + w.times, 0)}` }),
        h("ul", {}, state.wrong_by_rule.map(w => h("li", {}, h("b", { text: `${w.check} · ${plural(w.times, "time")}` }), h("small", { text: w.reasons.join(" · ") }))))) : null,
      U().how("How the savings logbook works", state.cloud === "gcp" ? "Each recommendation in Optimize offers choices that fit the resource: a VM can change machine type, stop outside working hours, stop or be deleted; a disk can be snapshotted and deleted; a static address released. Each choice shows its own saving."
        : state.cloud === "azure" ? "Each recommendation in Optimize offers choices that fit the resource: a virtual machine can be resized, deallocated, shut down at night or deleted; a disk can be snapshotted and deleted or changed to a cheaper type. Each choice shows its own saving."
        : "Each recommendation in Optimize offers choices that fit the resource: a server can be rightsized, shut down at night, stopped or terminated; a disk can be snapshotted and deleted or moved to gp3. Each choice shows its own saving.",
        "A change that cannot be undone, such as terminate or delete without a snapshot, waits for an approver or an administrator. Other changes are approved when decided.",
        "You can ask the owner first. CostLens emails them a one-time link with the change; until they answer yes, the change waits. If they say keep, it is kept with their reason. Unanswered owners are reminded after 3 and 7 days.",
        state.cloud === "gcp" ? "Mark a change done once it is made. After " + state.measure_days + " days on the bill, the saving is measured from what the resource costs on the Cloud Billing export then."
        : state.cloud === "azure" ? "Mark a change done once it is made. CostLens then reads Azure's resource list every hour, marks the change confirmed when the list shows it, and flags it if it comes back. A deleted resource counts only when the whole list was read. A shutdown schedule does not show in the list, so it is not confirmed, but it is still measured. After " + state.measure_days + " days on the bill, the saving is measured from what the resource costs on the Azure cost export then."
        : "Mark a change done once it is made. CostLens then checks the account every hour and marks it confirmed when it sees the change, and flags it if it comes back. After " + state.measure_days + " days on the bill, the saving is measured from what the resource costs then.",
        `A change approved but not done within ${state.overdue_days} days, or past its planned date, is flagged. Kept resources come back on their review date. ` + (state.emails_ready ? "Owners get one email a week when something needs them." : "Weekly owner emails are not switched on for this site."),
        state.cloud === "azure" ? "Nothing here changes Azure." : state.cloud === "gcp" ? "Nothing here changes Google Cloud. Recurring clean-up rules are in Actions." : "Nothing here changes AWS. Recurring clean-up rules are in Actions.")].filter(Boolean));
  }

  async function load() { state = await U().api("/api/decisions"); draw(); }
  async function render() {
    const page = document.getElementById("decisionsPage");
    view = fresh();
    page.replaceChildren(h("p", { class: "muted", text: "Reading the savings logbook…" }));
    try { await load(); } catch (e) { page.replaceChildren(h("p", { class: "notice error", role: "alert", text: e.message })); }
  }
  window.CostLensDecisions = { render, form, statusText };
})();
