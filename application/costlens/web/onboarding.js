/* Connect AWS: the payer account ID in, a pre-filled Launch stack link out, then a check of the roles it made. Administrators only. */
(() => {
  "use strict";
  const {h, api, showView, how, fmtTs, toast} = window.CostLensUI;
  const endpoint = "/api/workflow/connect";
  const REGIONS = ["us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1", "ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1"];
  const LABELS = {waiting: "Waiting for the stack", partial: "Partly connected", connected: "Connected"};
  let state = {ready: false, connections: []}, busy = false, active = false, openId = null, showAll = false, query = "";
  const root = () => document.getElementById("workflowPage");

  const status = s => h("span", {class: "ob-status " + ({connected: "ready", partial: "waiting", waiting: "waiting"}[s] || ""), text: LABELS[s] || s});
  const button = (label, action, primary = false) => h("button", {type: "button", class: "ob-button" + (primary ? " primary" : ""), text: label, disabled: busy, onclick: action});

  function error(message) {
    const box = document.getElementById("connectError");
    if (box) { box.hidden = false; box.textContent = message; box.focus(); }
  }

  async function send(action, body) {
    if (busy) return;
    busy = true;
    draw();
    try {
      const done = await api(endpoint + "/" + action, {method: "POST", body});
      busy = false;
      if (action === "forget") { openId = null; } else { openId = done.id; }
      await load();
    } catch (e) { busy = false; draw(); error(e.message); }
  }

  async function save(c) {  // the stack file with this connection's values filled in, to upload in the customer's own AWS console
    if (busy) return;
    busy = true; draw();
    try {
      const file = await api(endpoint + "/download", {method: "POST", body: {id: c.id}});
      const a = h("a", {href: URL.createObjectURL(new Blob([file.body], {type: "text/yaml"})), download: file.filename});
      document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
      busy = false; draw();
      if (toast) toast("Saved " + file.filename);
    } catch (e) { busy = false; draw(); error(e.message); }
  }

  function form() {
    const account = h("input", {type: "text", inputmode: "numeric", autocomplete: "off", placeholder: "123456789012", id: "connectAccount"});
    const region = h("select", {id: "connectRegion"}, REGIONS.map(r => h("option", {value: r, text: r})));
    const org = h("input", {type: "checkbox", id: "connectOrg", checked: true});
    return h("div", {class: "ob-panel"},
      h("div", {class: "ob-fields"},
        h("label", {class: "ob-field"}, "Payer account ID", account, h("small", {text: "The 12-digit ID of the account that pays the bill. In an organization, the management account."})),
        h("label", {class: "ob-field"}, "Region for the data", region, h("small", {text: "The buckets with the bill and recommendations are made here."}))),
      h("label", {class: "connect-check"}, org, h("span", {text: "This is an organization's payer account: also read every child account"})),
      h("div", {class: "ob-buttons"}, button("Make the stack", () => send("start", {account_id: account.value, region: region.value, organization: org.checked}), true)));
  }

  function accounts(result) {
    const list = (result.accounts || []).filter(a => !query || (a.id + " " + (a.name || "")).toLowerCase().includes(query.toLowerCase()));
    const shown = showAll ? list : list.slice(0, 5);
    const box = h("div", {class: "connect-accounts"});
    if ((result.accounts || []).length > 5) {
      box.append(h("input", {type: "search", class: "connect-search", placeholder: "Search accounts", value: query, "aria-label": "Search accounts",
        oninput: e => { query = e.target.value; const at = e.target.selectionStart; draw(); const s = root().querySelector(".connect-search"); if (s) { s.focus(); s.setSelectionRange(at, at); } }}));
    }
    shown.forEach(a => box.append(h("div", {class: "connect-account"},
      h("span", {class: "connect-dot " + (a.open ? "on" : "off"), "aria-hidden": "true"}),
      h("span", {text: a.id}), h("span", {class: "muted", text: (a.name || "") + (a.payer ? " · payer" : "")}),
      h("span", {class: "connect-state", text: a.open ? "readable" : "not yet"}))));
    if (list.length > shown.length) box.append(button(`Show all ${list.length}`, () => { showAll = true; draw(); }));
    return box;
  }

  function card(c) {
    const r = c.result;
    const panel = h("div", {class: "ob-panel"},
      h("div", {class: "connect-head"}, h("h3", {text: c.account_id}), h("span", {class: "connect-badges"}, c.in_use ? h("span", {class: "ob-status ready", text: "In use"}) : null, status(c.status))),
      h("p", {class: "muted", text: (c.organization ? "Payer account with child accounts" : "Single account") + " · " + c.region + (c.checked_at ? " · checked " + fmtTs(c.checked_at) : "")}));
    if (r) panel.append(h("p", {class: "connect-message", text: r.message || ""}), r.accounts ? accounts(r) : null);
    if (c.status !== "connected") {
      panel.append(h("ol", {class: "connect-steps"},
        h("li", {}, "Download the stack file. Every value is already filled in. ", button("Download stack file", () => save(c), true)),
        h("li", {text: "Sign in to the AWS console of the payer account " + c.account_id + " the way you always do, single sign-on included, and switch to " + c.region + "."}),
        h("li", {text: "Open CloudFormation, choose Create stack, With new resources, then Upload a template file, and pick the downloaded file."}),
        h("li", {text: "Name the stack " + c.stack_name + ", keep the values as they are, tick that CloudFormation may create IAM roles, and submit. It takes about five minutes."}),
        h("li", {text: "Come back here and check the connection. CostLens also checks by itself every hour."})));
    }
    if (c.in_use) panel.append(h("p", {class: "connect-message", text: "CostLens reads this account: its bill, recommendations and resources. New data arrives within a day of the stack."}));
    panel.append(h("div", {class: "ob-buttons"}, button("Check connection", () => send("check", {id: c.id}), c.status !== "connected"),
      state.can_use && !c.in_use && ["connected", "partial"].includes(c.status) ? button("Use this account in CostLens", () => send("use", {id: c.id}), true) : null,
      c.status !== "connected" ? button("Forget", () => send("forget", {id: c.id})) : null));
    panel.append(how("What the stack does",
      "It runs only in your account. It makes four private buckets for the bill and the recommendations, turns on Compute Optimizer and Cost Optimization Hub if they are off, and makes one read-only role that only this CostLens can open, with the ExternalId below.",
      c.organization ? "In a payer account it also places the same read-only role in every child account, and in each account added later, through a StackSet." : "",
      "The role can read billing figures, metrics and resource settings. It cannot read files, databases or secrets, change anything or buy anything.",
      h("dl", {class: "connect-values"}, ...Object.entries(c.parameters).flatMap(([k, v]) => [h("dt", {text: k}), h("dd", {text: v})]),
        h("dt", {text: "Stack name"}), h("dd", {text: c.stack_name})),
      h("p", {class: "muted", text: "The downloaded file is the published template with these values set as its defaults."})));
    return panel;
  }

  function draw() {
    if (!active) return;
    const shell = h("div", {id: "onboardingShell", class: "ob-shell"},
      h("div", {class: "page-head"}, h("h2", {text: "Connect AWS"})),
      h("div", {id: "connectError", class: "notice error", role: "alert", tabindex: "-1", hidden: true}));
    if (!state.ready) shell.append(h("p", {class: "notice", text: "This CostLens copy cannot hand out the stack yet. Its operator has to set the template address."}));
    const current = state.connections.find(c => c.id === openId) || null;
    if (current) shell.append(card(current));
    shell.append(h("h3", {class: "connect-sub", text: current ? "Connect another account" : "Add an account"}), form());
    const others = state.connections.filter(c => c.id !== openId);
    if (others.length) {
      shell.append(h("h3", {class: "connect-sub", text: "Accounts"}));
      others.forEach(c => shell.append(h("button", {type: "button", class: "connect-row", onclick: () => { openId = c.id; showAll = false; query = ""; draw(); }},
        h("span", {text: c.account_id}), h("span", {class: "muted", text: c.organization ? "with child accounts" : "single account"}), status(c.status))));
    }
    root().replaceChildren(shell);
  }

  async function load() {
    state = await api(endpoint);
    if (!openId && state.connections.length) openId = state.connections[0].id;
    draw();
  }

  async function render() {
    active = true;
    showView("workflow", {parent: "onboarding", title: "Connect AWS"});
    document.getElementById("topbarTitle").textContent = "Connect AWS";
    document.getElementById("onboardingNav").classList.add("active");
    root().replaceChildren(h("p", {text: "Loading…"}));
    try { await load(); } catch (e) { if (active) root().replaceChildren(h("div", {class: "notice error", role: "alert", text: e.message})); }
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("onboardingNav").addEventListener("click", render);
    document.querySelectorAll(".nav-item[data-view]").forEach(b => b.addEventListener("click", () => { active = false; document.getElementById("onboardingNav").classList.remove("active"); }));
  });
})();
