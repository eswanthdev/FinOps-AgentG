/* Fast evidence triage. All source text is rendered as text, never markup. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const get = path => U().api("/api/workflow/triage" + path);
  const post = (path, body) => U().api("/api/workflow/triage" + path, {method:"POST", body:{...body, request_key:crypto.randomUUID()}});
  const label = value => String(value || "Unknown").replaceAll("_", " ");
  const money = n => n == null ? "Not estimated" : new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(n / 1e9);
  let serial = 0;
  function enabled() { return Boolean(U().state.status?.workflow_enabled && U().state.status?.workflow_stages?.includes("triage")); }
  function button(text, run, cls="btn") {
    const b = h("button", {type:"button", class:cls, text});
    b.addEventListener("click", async () => {b.disabled=true;try {await run();} catch(e) {U().toast(e.message);} finally {b.disabled=false;}});
    return b;
  }
  function entry(source, id) { return enabled() ? button("Quick triage", () => open(source,id)) : null; }
  function section(title, children) {return h("section", {class:"panel triage-section"}, h("h2",{text:title}), children);}
  function list(items, empty) {return items.length ? h("ul",{},items.map(x=>h("li",{text:x}))) : h("p",{class:"muted",text:empty});}
  function page() {
    U().showView("workflow", {parent:"actions", title:"Quick triage"});
    const target=document.getElementById("workflowPage");
    target.replaceChildren(h("p",{role:"status",class:"muted",text:"Checking evidence, ownership and related work…"}));
    return target;
  }
  async function open(source,id) {
    const request=++serial, target=page();
    try {
      let row=await get("/preview?"+new URLSearchParams({source,source_id:id}));
      if(row.can_save) {
        row=await post("",{source,source_id:id,version:row.version});
        row=await get("/"+encodeURIComponent(row.id));
      }
      if(request===serial)render(target,row);
    } catch(e) {if(request===serial)target.replaceChildren(h("p",{class:"notice error",role:"alert",text:e.message}),button("Back to Actions",()=>U().showView("actions")));}
  }
  async function show(id) {
    const request=++serial, target=page();
    try {const row=await get("/"+encodeURIComponent(id));if(request===serial)render(target,row);}
    catch(e) {if(request===serial)target.replaceChildren(h("p",{class:"notice error",role:"alert",text:e.message}));}
  }
  function render(target,row) {
    const controls=h("div",{class:"wf-buttons"},button("Back to Actions",()=>U().showView("actions")),button("Run triage again",()=>open(row.source,row.source_id)));
    const impactType={counted_estimate:"Counted estimate · not verified",provider_estimate:"Provider estimate · unverified",unavailable:"Financial impact unavailable"}[row.impact.kind];
    target.replaceChildren(h("div",{class:"wf-heading"},h("div",{},h("p",{class:"wf-eyebrow",text:"QUICK TRIAGE"}),h("h1",{text:row.title}),h("p",{class:"muted",text:`${row.account_id} · ${row.region||"Region unavailable"} · ${label(row.service)}`})),controls),
      h("div",{class:"triage-banner",role:"status"},h("strong",{text:row.outdated?"Assessment outdated":row.outcome_label}),h("p",{text:row.outdated?row.current_reason:row.reason})),
      h("p",{class:"muted",text:`${row.synthetic?"Synthetic evidence · ":""}${row.version?"Saved assessment":"Read-only preview"} · ${row.assessed_at} · No model calls or infrastructure changes.`}),
      h("div",{class:"triage-grid"},
        section("Financial impact",[h("p",{class:"triage-amount",text:money(row.impact.monthly_nanos)+(row.impact.monthly_nanos==null?"":" / month")}),h("p",{class:"muted",text:impactType}),h("p",{text:"Suggested priority: "+label(row.priority)}),h("p",{class:"muted",text:row.priority_reason}),h("p",{class:"muted",text:"High-priority threshold: "+money(row.high_priority_threshold_nanos)+" / month"})]),
        section("Ownership",[h("p",{text:"Owner: "+(row.owner||"Unassigned")}),h("p",{text:"Team: "+(row.team||"Unallocated")}),h("p",{class:"muted",text:"Triage does not assign work, approve a plan or change a policy result."})])),
      h("div",{class:"triage-grid"},section("Evidence gaps",list(row.evidence_gaps,"No missing or stale observations detected in the checks performed. This is not a full investigation.")),section("Review questions",list(row.questions,"No additional questions recorded."))),
      section("Related work",row.related_actions.length?row.related_actions.map(a=>h("div",{class:"triage-related"},button(a.title,()=>window.CostLensWorkflow.showAction(a.id),"wf-link"),h("span",{text:`${label(a.status)} · ${a.owner||"Unassigned"}`}))):h("p",{class:"muted",text:"No linked Actions in your authorized scope."})),
      section("Risks to review",list(row.risks,"Risk has not been assessed; confirm performance requirements and dependencies.")),
      section("Evidence used",row.observations.length?row.observations.map(o=>h("p",{text:`${o.source||"Unknown source"} · ${o.observed_at||"Observation unavailable"} · revision ${o.version}`})):h("p",{class:"muted",text:"No current resource observations available."})));
    const next=h("div",{class:"wf-buttons"});
    if(row.can_investigate && !row.outdated && row.version)next.append(button("Investigate further",async()=>{
      const handoff=await post("/"+row.id+"/handoff",{version:row.version});
      // Start a separate conversation so unrelated previous filters are not reused.
      await U().ask(handoff.question,{fresh:true});
    }));
    else target.append(h("p",{class:"muted",text:row.outdated?"Run triage again before requesting a deeper investigation.":row.investigation_unavailable}));
    if(row.can_save && !row.outdated && ["optimize","optimization","govern"].includes(row.source) && !["monitor","tracked"].includes(row.outcome)) {
      next.append(button("Create action for review",async()=>{
        const action=await U().api("/api/workflow/actions",{method:"POST",body:{source:row.source,finding_id:row.source_id,request_key:crypto.randomUUID()}});
        await window.CostLensWorkflow.showAction(action.id);
      }));
    }
    target.append(next);
    const diagrams=row.architecture?.records||[];
    target.append(section("Architecture context",diagrams.length?diagrams.map(d=>h("div",{class:"triage-related"},h("div",{},button(d.title,()=>window.CostLensArchitecture.show(d.id),"wf-link"),h("p",{class:"architecture-notes",text:d.notes||"No dependency notes recorded."})),h("span",{text:`${label(d.category)} · ${d.owner} · ${d.reviewed_on}${d.review_status==="needs_review"?" · Review due":""}`}))):h("p",{class:"muted",text:"No matching architecture references in your scope. Add product, network or multi-account diagrams in Workspace → Architecture."})));
    if(row.architecture?.truncated)target.append(h("p",{class:"notice",text:"Showing 10 matching architecture references. Narrow diagram service/resource scopes to improve relevance."}));
    if(diagrams.length)target.append(h("p",{class:"muted",text:"Architecture references are user-authored context. Their contents have not been verified against AWS; only notes are included in an investigation handoff."}));
    if(row.handoff)target.append(h("p",{class:"muted",text:"An investigation was requested at "+row.handoff.requested_at+". Its response and trace are in Agent runs; this triage record does not certify completion."}));
    if(row.history)target.append(h("details",{class:"triage-history"},h("summary",{text:"Assessment history"}),list(row.history.map(x=>`Revision ${x.version} · ${x.created_at} · ${x.actor}`),"No revisions")));
  }
  async function queue(target) {
    target.append(h("p",{class:"muted",text:"Saved triage assessments. Open one to check whether its evidence is still current. Run Quick triage from an Optimize finding, a resource, a governance result or an Action."}));
    const data=await get("");
    if(!data.records.length){target.append(h("div",{class:"wf-empty"},h("h2",{text:"Start with a finding"}),h("p",{text:"Quick triage checks the evidence and suggests the next review step."}),button("Open Optimize",()=>U().showView("optimize"))));return;}
    const filter=h("select",{"aria-label":"Triage outcome"},h("option",{value:"all",text:"All outcomes"}),...Object.entries({needs_evidence:"Needs evidence",investigate:"Investigate further",review:"Ready for review",tracked:"Already tracked",monitor:"Monitor"}).map(([value,text])=>h("option",{value,text})));
    const holder=h("div",{class:"triage-queue"});
    const paint=()=>holder.replaceChildren(...data.records.filter(r=>filter.value==="all"||r.outcome===filter.value).map(r=>h("article",{class:"panel triage-section"},button(r.title,()=>show(r.id),"wf-link"),h("p",{text:`${r.outcome_label} · ${r.account_id} · ${r.team||"Unallocated"}`}),h("p",{class:"muted",text:`Assessed ${r.assessed_at}${r.synthetic?" · Synthetic evidence":""}`}))));
    filter.addEventListener("change",paint);target.append(h("label",{class:"ctl"},h("span",{text:"Outcome"}),filter),holder);paint();
    if(data.truncated)target.append(h("p",{class:"notice",text:"Showing the latest 200 assessments."}));
  }
  window.CostLensTriage={entry,open,show,queue,enabled};
})();
