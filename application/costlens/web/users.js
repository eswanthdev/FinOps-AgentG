/* People: who may sign in and with which role. Passwords never pass through CostLens. */
(() => {
  "use strict";
  const { h, api, showView } = window.CostLensUI;
  const U = () => window.CostLensUI;
  const NAV = "usersNav";
  const WHAT = {
    viewer: "sees everything, changes nothing",
    operator: "also works on recommendations, cases and dashboards",
    approver: "also approves, and manages budgets, policies, keys and people. Cannot buy",
    administrator: "everything, including buying a Savings Plan and choosing administrators"
  };
  let state, active = false, shown = 5, filter = "";
  const root = () => document.getElementById("workflowPage");
  const said = (text, bad) => { const box = document.getElementById("peopleSaid"); if (box) { box.hidden = !text; box.textContent = text || ""; box.className = "notice " + (bad ? "error" : "neutral"); if (text) box.focus(); } };
  const roles = person => state.roles.filter(r => state.can_grant_administrator || (r !== "administrator" && person.role !== "administrator"));

  async function send(path, body, done) {
    try { const result = await api(path, { method: "POST", body }); await load(); said(done(result)); }
    catch (e) { said(e.message, true); }
  }

  // Which workspaces a person may open: the whole of each one. An administrator always has all of them.
  const allOf = list => list.length === state.workspaces.length;
  const named = list => allOf(list) ? "All workspaces" : state.workspaces.filter(w => list.includes(w.id)).map(w => w.name).join(", ");
  function boxes(label, chosen) {
    return h("fieldset", { class: "people-ws" }, h("legend", { text: label }), state.workspaces.map(w =>
      h("label", {}, h("input", { type: "checkbox", value: w.id, checked: chosen.includes(w.id) }), " " + w.name)));
  }
  const ticked = holder => [...holder.querySelectorAll("input[type=checkbox]:checked")].map(b => b.value);
  function workspaces(p, locked) {
    if (p.role === "administrator" || locked) return h("small", { text: named(p.workspaces) });
    const set = boxes("Workspaces " + p.email + " may open", p.workspaces);
    const box = h("details", { class: "people-pick" }, h("summary", { text: named(p.workspaces) }), set,
      h("button", { type: "button", class: "btn small", text: "Save workspaces", onclick: () => {
        const chosen = ticked(set);
        if (!chosen.length) return said("Choose at least one workspace. To stop someone's access altogether, use Stop sign-in.", true);
        send("/api/users/workspaces", { id: p.id, workspaces: chosen }, r => `${r.email} can now open: ${named(r.workspaces)}.`);
      } }));
    return box;
  }

  function row(p) {
    const locked = p.you || (p.role === "administrator" && !state.can_grant_administrator);
    const pick = h("select", { "aria-label": "Role of " + p.email, disabled: locked, onchange: e => send("/api/users/role", { id: p.id, role: e.target.value }, r => `${r.email} is now ${r.role}.`) },
      (locked ? state.roles : roles(p)).map(r => h("option", { value: r, text: r })));
    pick.value = p.role;
    return h("tr", { class: p.enabled ? "" : "people-off" },
      h("td", {}, h("b", { text: p.email }), p.you ? h("small", { text: " you" }) : null),
      h("td", {}, p.role ? pick : h("small", { text: "no role" })),
      h("td", {}, workspaces(p, locked)),
      h("td", {}, h("small", { text: !p.enabled ? "sign-in stopped" : p.waiting ? "invited, has not signed in" : "active" })),
      h("td", { class: "people-do" },
        p.waiting && !locked ? h("button", { type: "button", class: "btn small", text: "Send invitation again", onclick: () => send("/api/users/resend", { id: p.id }, r => `A new temporary password was emailed to ${r.email}.`) }) : null,
        locked ? null : h("button", { type: "button", class: "btn small", text: p.enabled ? "Stop sign-in" : "Allow sign-in", onclick: () => send("/api/users/enabled", { id: p.id, enabled: !p.enabled }, r => r.enabled ? `${r.email} can sign in again.` : `${r.email} can no longer sign in.`) })));
  }

  function draw() {
    const people = state.users.filter(p => p.email.includes(filter));
    const email = h("input", { id: "peopleEmail", type: "email", "aria-label": "Email of the person to add", placeholder: "name@company.com", autocomplete: "off" });
    const role = h("select", { id: "peopleRole", "aria-label": "Role for the new person" }, state.roles.filter(r => r !== "administrator" || state.can_grant_administrator).map(r => h("option", { value: r, text: r })));
    const give = boxes("Workspaces the new person may open", state.workspaces.map(w => w.id));
    const add = h("form", { class: "people-add", onsubmit: e => { e.preventDefault();
        const chosen = ticked(give);
        if (!chosen.length) return said("Choose at least one workspace for the new person.", true);
        send("/api/users", { email: email.value, role: role.value, workspaces: chosen }, r => `${r.email} was added as ${r.role}${r.workspaces ? ", for " + named(r.workspaces) : ""}. The sign-in service emailed a temporary password.`); } },
      email, role, h("button", { type: "submit", class: "btn primary", text: "Add person" }), give);
    root().replaceChildren(h("div", { class: "people" },
      h("div", { class: "people-head" }, U().kpi ? U().kpi("People", String(state.users.length), `${state.users.filter(p => p.role === "administrator").length} administrators`) : h("h2", { text: `${state.users.length} people` }),
        U().how ? U().how("How access works", ...state.roles.map(r => `${r}: ${WHAT[r]}.`), "A new person gets a temporary password by email from the sign-in service and chooses their own at first sign-in. CostLens never sees a password.", "Nobody can change their own access, and the last administrator cannot be removed.",
          "Workspaces: a person opens only the workspaces ticked for them, and sees the whole of each one. An administrator always has every workspace.") : null),
      h("div", { id: "peopleSaid", class: "notice neutral", role: "status", tabindex: "-1", hidden: true }),
      add,
      state.users.length > 5 ? h("input", { type: "search", class: "people-find", "aria-label": "Find a person", placeholder: "Find a person", value: filter, oninput: e => { filter = e.target.value.trim().toLowerCase(); shown = 5; draw(); document.querySelector(".people-find").focus(); } }) : null,
      h("table", { class: "people-list" }, h("thead", {}, h("tr", {}, ["Person", "Role", "Workspaces", "State", ""].map(t => h("th", { text: t })))), h("tbody", {}, people.slice(0, shown).map(row))),
      people.length > shown ? h("button", { type: "button", class: "btn small", text: `Show all ${people.length}`, onclick: () => { shown = people.length; draw(); } }) : null,
      people.length ? null : h("p", { class: "people-none", text: "Nobody matches." })));
  }

  async function load() {
    state = await api("/api/users");
    if (!active) return;
    if (!state.available) return root().replaceChildren(h("div", { class: "notice neutral", text: "People are managed in the sign-in service of the hosted CostLens. This local copy has no sign-in." }));
    draw();
  }

  async function render() {
    active = true;
    showView("workflow", { parent: "users", title: "People" });
    document.getElementById("topbarTitle").textContent = "People";
    document.getElementById(NAV).classList.add("active");
    root().replaceChildren(h("p", { text: "Loading people…" }));
    try { await load(); } catch (e) { if (active) root().replaceChildren(h("div", { class: "notice error", role: "alert", text: e.message })); }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const nav = document.getElementById(NAV);
    nav.addEventListener("click", render);
    document.querySelectorAll(".nav-item").forEach(b => { if (b !== nav) b.addEventListener("click", () => { active = false; nav.classList.remove("active"); }); });
    api("/api/users").then(s => { nav.hidden = !s.available; }).catch(() => { nav.hidden = true; });  // only people who manage access see the page
  });
})();
