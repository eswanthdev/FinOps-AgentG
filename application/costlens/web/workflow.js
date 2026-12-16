/* Internal FinOps workflows. User content is always rendered as text. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const money = n => n === null || n === undefined ? "Awaiting evidence" : new Intl.NumberFormat("en-US", {style:"currency",currency:"USD"}).format(n/1e9);
  const label = value => String(value || "").replaceAll("_", " ");
  let active = false, tab = "Overview", selected = new Set();
  const get = path => U().api("/api/workflow/" + path);
  const post = (path, body = {}) => U().api("/api/workflow/" + path, {method:"POST",body:{...body,request_key:crypto.randomUUID()}});
  function button(text, fn, cls="btn") {
    const b=h("button",{type:"button",class:cls,text});
    b.addEventListener("click",async()=>{b.disabled=true;try{await fn();}catch(e){U().toast(e.message);}finally{b.disabled=false;}});
    return b;
  }
  function input(name,type="text",value="") {
    const field=h(type==="textarea"?"textarea":"input",{...(type!=="textarea"?{type}:{}),value,"aria-label":name});
    if(type==="textarea")field.value=value;
    return {field,el:h("label",{class:"wf-field"},h("span",{text:name}),field)};
  }
  function select(name, options, value="") {
    const field=h("select",{"aria-label":name},options.map(x=>h("option",{value:typeof x==="string"?x:x[0],text:typeof x==="string"?label(x):x[1]})));
    if(value)field.value=value;
    return {field,el:h("label",{class:"wf-field"},h("span",{text:name}),field)};
  }
  function panel(title, ...children) {return h("section",{class:"panel wf-panel"},h("h2",{text:title}),...children);}
  function table(columns, rows) {
    return h("div",{class:"tbl-wrap"},h("table",{class:"tbl"},h("thead",{},h("tr",{},columns.map(t=>h("th",{text:t})))),
      h("tbody",{},rows.length?rows.map(row=>h("tr",{},row.map(cell=>h("td",{},cell instanceof Node?cell:String(cell??"—"))))):h("tr",{},h("td",{colspan:columns.length,text:"No records match this view."})))));
  }
  function heading(title, detail, ...controls) {return h("div",{class:"wf-heading"},h("div",{},h("p",{class:"wf-eyebrow",text:"COSTLENS WORKSPACE"}),h("h1",{text:title}),h("p",{class:"muted",text:detail})),h("div",{class:"wf-buttons"},...controls));}
  function evidenceDetails(value) {
    if(value===null||value===undefined)return h("span",{text:"Unavailable"});
    if(Array.isArray(value))return h("ul",{},value.map(v=>h("li",{},evidenceDetails(v))));
    if(typeof value==="object")return h("dl",{class:"wf-facts"},Object.entries(value).map(([k,v])=>h("div",{},h("dt",{text:label(k)}),h("dd",{},evidenceDetails(v)))));
    return h("span",{text:String(value)});
  }
  async function actionDetails(action) {
    const detail=await get("actions/"+action.id);action=detail.record;
    const page=document.getElementById("actionsPage");
    const owner=input("Owner", "text", action.owner), team=input("Team", "text", action.team), due=input("Due date","date",action.due_date);
    const priority=select("Priority",["low","normal","high","urgent"],action.priority);
    const comment=input("Comment","textarea"), reason=input("Decision / implementation note","textarea"), implemented=input("Implementation date","date");
    const status=select("Workflow status",["identified","in_review","approved","implemented","measuring","closed","deferred","dismissed"],action.status);
    const plan=input("Implementation plan","textarea",typeof action.plan==="string"?action.plan:JSON.stringify(action.plan,null,2));
    const initialPlan=plan.field.value;
    const save=async()=>{await post("actions/"+action.id,{version:action.version,changes:{owner:owner.field.value,team:team.field.value,due_date:due.field.value,
      priority:priority.field.value,status:status.field.value,comment:comment.field.value,reason:reason.field.value,implemented_on:implemented.field.value,...(plan.field.value!==initialPlan?{plan:plan.field.value}:{})}});U().toast("Action saved");await renderActions();};
    page.replaceChildren(heading(action.title,`${action.account_id} · ${action.service} · ${action.resource_id}`,button("Back to actions",renderActions)),
      h("div",{class:"wf-detail-grid"},panel("Ownership and progress",h("div",{class:"wf-form"},owner.el,team.el,due.el,priority.el,status.el,implemented.el,reason.el,comment.el),button("Save changes",save)),
        panel("Evidence and decision",h("p",{text:"Potential monthly saving: "+money(action.estimate_nanos)}),h("p",{text:"Savings assessment: "+label(action.verification?.state||"waiting")}),
          plan.el,h("p",{class:"muted",text:"Changing the plan requires another review."}),h("h3",{text:"Risks and blockers"}),evidenceDetails([...action.risks,...action.blockers]),
          h("h3",{text:"Approval"}),evidenceDetails(action.approval))),
      panel("Conversation and history",...(action.comments||[]).map(c=>h("article",{class:"wf-comment"},h("strong",{text:c.actor}),h("p",{text:c.text}),h("small",{text:c.at}))),table(["Revision","Actor","Recorded"],detail.history.map(r=>[r.version,r.actor,r.created_at]))),
      action.verification?panel("Savings calculation",evidenceDetails(action.verification)):h("p",{class:"muted",text:"Savings will be assessed after implementation and sufficient billing observations."}));
  }
  async function addFindings() {
    const page=document.getElementById("actionsPage");page.replaceChildren(heading("Choose opportunities","Actions retain links to the original finding and evidence.",button("Back",renderActions)));
    const wait=h("p",{class:"thinking",text:"Collecting recommendations. The first time takes up to half a minute…"});page.append(wait);
    let data;
    try{data=await get("findings");}catch(e){wait.replaceWith(h("div",{class:"notice error",text:e.message}));return;}
    wait.remove();
    if(!data.findings.length){page.append(h("div",{class:"wf-empty"},h("h3",{text:"No opportunities yet"}),
      h("p",{text:"They appear here when Cost Optimization Hub, Compute Optimizer or a CostLens rule finds a possible saving."}),button("Data health",()=>open("sources"))));return;}
    const search=input("Search opportunities"), service=select("Service",["All",...new Set(data.findings.map(f=>f.service))]);
    const holder=h("div");
    function paint(){const rows=data.findings.filter(f=>(service.field.value==="All"||f.service===service.field.value)&&JSON.stringify([f.title,f.resource_id,f.account_id]).toLowerCase().includes(search.field.value.toLowerCase()));
      holder.replaceChildren(table(["Opportunity","Service / account","Monthly estimate","Action"],rows.map(f=>[f.title,`${f.service} · ${f.account_id}`,money(f.counted?f.savings_nanos:null),
        button("Create action",async()=>{await post("actions",{finding_id:f.id});U().toast("Action created");})])));}
    search.field.addEventListener("input",paint);service.field.addEventListener("change",paint);
    page.append(h("div",{class:"wf-toolbar"},search.el,service.el),holder);paint();
  }
  async function renderActions() {
    const page=document.getElementById("actionsPage");
    page.replaceChildren(heading("Actions","Turn evidence into owned changes and measured outcomes.",button("Add opportunities",addFindings),button("Data health",()=>open("sources")),button("Refresh evidence",async()=>{await post("refresh");await renderActions();})));
    try {
      const data=await get("overview");
      const nav=h("div",{class:"wf-tabs",role:"tablist","aria-label":"Actions views"});
      for(const name of ["Overview","Work queue","Savings","Activity"])nav.append(button(name,async()=>{tab=name;await renderActions();},"wf-tab"+(tab===name?" active":"")));
      page.append(nav);
      if(tab==="Overview") {
        const s=data.summary;
        page.append(h("div",{class:"wf-kpis"},...[["Potential / month",s.potential_monthly_nanos],["Approved / month",s.approved_monthly_nanos],["Provisional measured",s.provisional_measured_nanos],["Verified measured",s.verified_measured_nanos]].map(([name,value])=>h("div",{class:"panel wf-kpi"},h("span",{text:name}),h("strong",{text:money(value)})))),h("p",{class:"muted",text:s.note}));
        page.append(panel("Your next steps",data.actions.length?table(["Action","Owner","Status","Due"],data.actions.slice(0,8).map(a=>[button(a.title,()=>actionDetails(a),"wf-link"),a.owner||"Unassigned",label(a.status),a.due_date||"Not set"])):
          h("div",{class:"wf-empty"},h("h3",{text:"Start with an opportunity"}),h("p",{text:"Choose a finding, assign an owner and review the implementation plan."}),button("Browse opportunities",addFindings))));
        if(data.notifications.length)page.append(panel("Notifications",...data.notifications.map(n=>h("div",{class:"wf-comment"},h("span",{text:n.title}),button("Mark read",async()=>{await post("notifications/"+n.id,{version:n.version});await renderActions();})))));
      } else if(tab==="Work queue") {
        const search=input("Search actions"), status=select("Status",["All",...new Set(data.actions.map(a=>a.status))]), service=select("Service",["All",...new Set(data.actions.map(a=>a.service))]);
        const owner=input("Owner filter"),team=input("Team filter"),account=input("Account filter"),assign=input("Assign selected to");const holder=h("div");
        const paint=()=>{const rows=data.actions.filter(a=>(status.field.value==="All"||a.status===status.field.value)&&(service.field.value==="All"||a.service===service.field.value)&&
          a.title.toLowerCase().includes(search.field.value.toLowerCase())&&a.owner.includes(owner.field.value)&&a.team.includes(team.field.value)&&a.account_id.includes(account.field.value));
          holder.replaceChildren(table(["Select","Action","Owner / team","Status","Monthly estimate","Due"],rows.map(a=>{const check=h("input",{type:"checkbox","aria-label":"Select "+a.title});check.checked=selected.has(a.id);check.addEventListener("change",()=>check.checked?selected.add(a.id):selected.delete(a.id));
            return [check,button(a.title,()=>actionDetails(a),"wf-link"),`${a.owner||"Unassigned"} / ${a.team||"Unallocated"}`,label(a.status),money(a.estimate_nanos),a.due_date||"Not set"];})));};
        [search,status,service,owner,team,account].forEach(x=>x.field.addEventListener("input",paint));
        page.append(h("div",{class:"wf-toolbar"},search.el,status.el,service.el,owner.el,team.el,account.el),h("div",{class:"wf-toolbar"},assign.el,button("Assign selected",async()=>{await post("actions/bulk",{items:data.actions.filter(a=>selected.has(a.id)).map(a=>({id:a.id,version:a.version})),changes:{owner:assign.field.value}});selected.clear();await renderActions();})),holder);paint();
      } else if(tab==="Savings") {
        page.append(panel("Savings by team",table(["Team","Potential / month","Approved / month","Provisional measured","Verified measured"],data.teams.map(t=>[t.team,money(t.potential_monthly_nanos),money(t.approved_monthly_nanos),money(t.provisional_measured_nanos),money(t.verified_measured_nanos)]))));
        page.append(button("Recalculate from evidence",async()=>{await post("verify-savings");await renderActions();}),h("p",{class:"muted",text:"Closing an action does not verify savings. Configuration evidence and sufficient billing observations are required."}),
          table(["Action","Team","Assessment","Measured saving","Explanation"],data.actions.map(a=>[button(a.title,()=>actionDetails(a),"wf-link"),a.team||"Unallocated",label(a.verification?.state||"waiting"),money(a.verification?.realised_nanos),a.verification?.reason||"Record implementation to begin measurement."])));
      } else {const events=await get("activity");page.append(table(["When","Who","Event","Details"],events.events.map(e=>[e.created_at,e.actor,label(e.kind),Object.entries(e.detail).map(([k,v])=>`${label(k)}: ${v}`).join(" · ")])));}
    } catch(e){page.append(h("div",{class:"notice error",text:e.message}));}
  }
  async function open(mode) {
    U().showView("workflow");const page=document.getElementById("workflowPage");
    const titles={sources:"Source deliveries and jobs",resources:"Resource investigations",policies:"Continuous governance",economics:"Teams, applications & unit costs",commitments:"Commitment planning",previews:"Change previews",efficiency:"Agent efficiency"};
    page.replaceChildren(heading(titles[mode],"Scoped evidence and reviewable decisions inside CostLens."));
    try {
      if(mode==="sources"){
        const deliveries=await get("sources");page.append(panel("Registered deliveries",table(["Source","Period","Status","Completeness","Collected"],deliveries.records.map(r=>[r.source_id,r.period,r.status,r.completeness,r.collected_at]))));
        const jobs=await get("jobs");page.append(panel("Background jobs",table(["Job","Status","Attempts","Last error","Updated"],jobs.records.map(r=>[r.kind,r.status,r.attempts,r.last_error,r.updated_at]))));
      }
      if(mode==="resources"){
        const data=await get("resources"), search=input("Search resources"), holder=h("div"),start=input("Resource spend start","date","2026-10-01"),end=input("Resource spend end (exclusive)","date","2026-11-01");
        page.append(h("div",{class:"wf-form"},start.el,end.el));
        const paint=()=>holder.replaceChildren(...data.records.filter(r=>JSON.stringify([r.resource_id,r.service,r.account_id]).toLowerCase().includes(search.field.value.toLowerCase())).map(r=>h("details",{class:"panel wf-panel"},h("summary",{text:`${r.resource_id} · ${r.service} · ${r.account_id}`}),
          h("p",{class:"muted",text:`Observed: ${r.observed_at||"Unknown"} · ${r.source}`}),button("Refresh configuration",async()=>{await post(`resources/${r.id}/refresh`);await open("resources");}),button("Refresh metrics",async()=>{const metrics=await post(`resources/${r.id}/metrics`);page.append(panel("Observed metrics",evidenceDetails(metrics)));}),button("Show spend",async()=>{const spend=await get(`resources/${r.id}/spend?start=${start.field.value}&end=${end.field.value}`);page.append(panel(r.resource_id+" spend",evidenceDetails(spend)));}),button("Show related work and policies",async()=>{const detail=await get("resources/"+r.id);page.append(panel(r.resource_id,evidenceDetails({actions:detail.record.actions,policies:detail.record.policies,telemetry:detail.record.telemetry})));}),h("h3",{text:"Observed facts"}),evidenceDetails(r.facts),h("h3",{text:"Relationships"}),evidenceDetails(r.relationships),
          h("h3",{text:"Opportunities"}),...(r.opportunities||[]).map(f=>h("p",{},f.title," ",button("Create action",async()=>{await post("actions",{finding_id:f.id});U().toast("Action created");}))))));
        search.field.addEventListener("input",paint);page.append(search.el,holder);paint();if(!data.records.length)page.append(h("p",{text:"Refresh evidence in Actions to populate observed resources."}));
      }
      if(mode==="policies"){
        const instruction=input("Describe the guardrail","textarea"), results=h("div");let currentId=null,currentVersion=0;
        const compile=async()=>{const r=await post("policies/preview",{instruction:instruction.field.value});results.replaceChildren(h("p",{text:"Required evidence: "+r.required_fields.join(", ")}),table(["Resource","Result","Missing evidence"],r.results.map(x=>[x.resource_id,label(x.result),x.missing_reason||x.missing_fields.join(", ")])));};
        page.append(panel("Write a policy",instruction.el,h("div",{class:"wf-buttons"},button("Preview affected resources",compile),button("Save draft",async()=>{await post("policies"+(currentId?"/"+currentId:""),{instruction:instruction.field.value,version:currentVersion});await open(mode);}),button("Activate policy",async()=>{await post("policies"+(currentId?"/"+currentId:""),{instruction:instruction.field.value,version:currentVersion,active:true});await post("evaluate");await open(mode);})),results));
        const p=await get("policies");page.append(panel("Policies",table(["Policy","Version","Status","Edit"],p.records.map(x=>[x.instruction,x.version,x.active?(x.has_draft?"Active with unpublished draft":"Active"):"Draft",button("Edit",()=>{instruction.field.value=x.instruction;currentId=x.id;currentVersion=x.version;instruction.field.focus();})]))));
        const v=await get("violations");page.append(panel("Resource results",...v.records.map(x=>h("details",{class:"wf-comment"},h("summary",{text:`${x.resource_id} · ${label(x.result)}`}),h("p",{text:"Missing evidence: "+(x.missing_fields.join(", ")||"None")}),button("Create action",async()=>{await post("actions",{source:"govern",finding_id:x.id});U().toast("Action created");}),exceptionForm(x)))));
      }
      if(mode==="economics")await economicsView(page);
      if(mode==="commitments")await commitmentsView(page);
      if(mode==="previews"){
        const account=input("AWS account"),region=input("AWS region","text","eu-central-1"),hours=input("Monthly operating hours","number","730"),file=input("Terraform plan JSON","file");file.field.accept=".json";
        page.append(panel("Review a proposed change",h("p",{text:"Upload the JSON output of terraform show -json. Only supported, non-sensitive configuration fields are retained."}),h("div",{class:"wf-form"},account.el,region.el,hours.el,file.el),button("Review plan",async()=>{
          const f=file.field.files[0];if(!f||f.size>4_500_000)throw Error("Choose a JSON plan smaller than 4.5 MB.");
          const r=await post("change-previews",{account_id:account.field.value,region:region.field.value,hours:hours.field.value,plan:JSON.parse(await f.text())});await open(mode);page.append(panel("Review result",evidenceDetails(r.result)));})));
        const previous=await get("change-previews");page.append(panel("Previous previews",...previous.records.map(p=>h("details",{class:"wf-comment"},h("summary",{text:`${p.account_id} · ${p.created_at} · ${p.result.priced_count}/${p.result.changed_count} configurations priced`}),evidenceDetails(p.result),button("Create review action",async()=>{await post("actions",{source:"preview",finding_id:p.id});U().toast("Review action created");})))));
      }
      if(mode==="efficiency"){
        const r=await get("efficiency");page.append(h("div",{class:"wf-kpis"},...[["Investigations",r.requests],["Technical successes",r.technical_successes],["Input tokens",r.input_tokens],["Output tokens",r.output_tokens]].map(([k,v])=>h("div",{class:"panel wf-kpi"},h("span",{text:k}),h("strong",{text:String(v)})))),h("p",{text:r.note}),
          h("p",{text:`${r.tool_calls} tool calls · ${r.latency_ms} ms total latency · ${r.known_athena_bytes_scanned} known Athena bytes scanned · ${r.runs_with_incomplete_usage} runs with incomplete metering`}),
          table(["When","Model","Technical status","Tool calls","Athena bytes","Time","Feedback","Model cost estimate"],r.runs.map(x=>[x.started_at,x.model,label(x.status),x.tool_calls,x.athena_bytes_scanned??"Unknown",`${x.duration_ms} ms`,x.rating===1?"Helpful":x.rating===-1?"Not helpful":"Not rated",x.estimated_model_usd===null?"Unknown":"$"+x.estimated_model_usd])));
      }
    }catch(e){page.append(h("div",{class:"notice error",text:e.message}));}
  }
  function exceptionForm(violation){const owner=input("Exception owner"),reason=input("Exception reason"),expiry=input("Exception expiry","date");return h("div",{class:"wf-form"},owner.el,reason.el,expiry.el,button("Save exception",async()=>{await post("exceptions/"+violation.id,{owner:owner.field.value,reason:reason.field.value,expires_on:expiry.field.value});await post("evaluate");await open("policies");}));}
  async function economicsView(page){
    const start=input("Start date","date","2026-10-01"),end=input("End date (exclusive)","date","2026-11-01"),metric=input("Business metric"),results=h("div");
    page.append(panel("Explore allocated costs",h("div",{class:"wf-form"},start.el,end.el,metric.el),button("Calculate",async()=>{const r=await get(`allocation?start=${encodeURIComponent(start.field.value)}&end=${encodeURIComponent(end.field.value)}&metric=${encodeURIComponent(metric.field.value)}`);
      results.replaceChildren(h("p",{text:`Total allocated: ${money(r.total_nanos)} · Rules version ${r.allocation_version}`}),table(["Team","Application","Cost"],r.rows.map(x=>[x.team,x.application,money(x.cost_nanos)])),table(["Team","Metric volume","Cost per unit"],r.unit_costs.map(x=>[x.team,x.volume??"Missing",x.cost_per_unit_usd===null?"Unavailable":"$"+x.cost_per_unit_usd])));}),results));
    try{const config=await get("allocation-rules"),account=input("Match account"),tag=input("Match tag key"),value=input("Match tag value"),team=input("Allocate to team"),app=input("Application"),shares=input("Shared percentages (team=percent, team=percent)"),usage=input("Shared usage metric");
      let editing=null;
      const saveRules=async rules=>{await post("allocation-rules",{rules,version:config.version});await open("economics");};
      page.append(panel("Ownership and allocation rules",table(["Order","Account / tags","Destination","Manage"],config.rules.map((r,i)=>[i+1,`${r.account_id||"Any account"} ${JSON.stringify(r.tags||{})}`,r.team||JSON.stringify(r.shares)||r.metric,h("div",{class:"wf-buttons"},
        button("Edit rule "+(i+1),()=>{editing=i;account.field.value=r.account_id||"";const t=Object.entries(r.tags||{});tag.field.value=t[0]?.[0]||"";value.field.value=t[0]?.[1]||"";team.field.value=r.team||"";app.field.value=r.application||"";shares.field.value=Object.entries(r.shares||{}).map(([k,v])=>`${k}=${v}`).join(", ");usage.field.value=r.metric||"";account.field.focus();}),
        button("Move up",async()=>{if(i===0)return;const rules=[...config.rules];[rules[i-1],rules[i]]=[rules[i],rules[i-1]];await saveRules(rules);}),
        button("Remove rule",()=>saveRules(config.rules.filter((_,index)=>index!==i))))])),
        h("div",{class:"wf-form"},account.el,tag.el,value.el,team.el,app.el,shares.el,usage.el),button("Add ordered rule",async()=>{const rule={account_id:account.field.value,tags:tag.field.value?{[tag.field.value]:value.field.value}:{},application:app.field.value};
          if(shares.field.value)rule.shares=Object.fromEntries(shares.field.value.split(",").map(x=>x.trim().split("=").map(y=>y.trim())));else if(usage.field.value)rule.metric=usage.field.value;else rule.team=team.field.value;
          if(editing!==null){rule.tags={...config.rules[editing].tags,...rule.tags};await saveRules(config.rules.map((r,i)=>i===editing?rule:r));}else await saveRules([...config.rules,rule]);})),h("p",{class:"muted",text:"Edit loads a rule into the form; saving updates its position. Rules apply in order, and every change keeps the previous version."}));
      const upload=input("Business metrics CSV","file");upload.field.accept=".csv";page.append(panel("Import business volumes",h("p",{text:"Columns: metric,team,start,end,value,unit. End dates are exclusive."}),upload.el,button("Import CSV",async()=>{const f=upload.field.files[0];if(!f||f.size>1_000_000)throw Error("Choose a CSV smaller than 1 MB.");await post("metrics",{csv:await f.text()});U().toast("Metrics imported");})));
    }catch(e){page.append(h("p",{class:"muted",text:e.message}));}
  }
  async function commitmentsView(page){
    const nativeAccount=input("Commitment account"),nativeRegion=input("Commitment region","text","eu-central-1"),nativeStart=input("Coverage start","date"),nativeEnd=input("Coverage end (exclusive)","date");
    page.append(panel("AWS recommendations and coverage",h("div",{class:"wf-form"},nativeAccount.el,nativeRegion.el,nativeStart.el,nativeEnd.el),button("Refresh from AWS",async()=>{await post("native-commitments",{account_id:nativeAccount.field.value,region:nativeRegion.field.value,start:nativeStart.field.value,end:nativeEnd.field.value});await open("commitments");})));
    const native=await get("native-commitments");for(const r of native.records)page.append(h("details",{class:"panel wf-panel"},h("summary",{text:`AWS evidence · ${r.account_id} · ${r.collected_at}`}),evidenceDetails(r.results)));
    const available=await get("commitment-evidence");
    const candidates=await get("actions"),picked=new Set(),selection=h("div");
    for(const a of candidates.records.filter(a=>a.source==="optimize"&&!['dismissed','closed'].includes(a.status))){const check=h("input",{type:"checkbox","aria-label":"Include "+a.title});check.addEventListener("change",()=>check.checked?picked.add(a.id):picked.delete(a.id));selection.append(h("label",{class:"wf-comment"},check,` ${a.title} · ${a.account_id}`));}
    const account=input("AWS account"),name=input("Scenario name"),evidence=select("Eligible demand evidence",[["","Select available evidence"],...available.records.map(r=>[r.id,`${r.account_id} · ${r.as_of} · ${r.source}`])]),demand=input("Demand change (%)","number","0"),hourly=input("New hourly commitment (USD)","number","0"),discount=input("Effective discount (%)","number","0");
    evidence.field.addEventListener("change",()=>{const row=available.records.find(r=>r.id===evidence.field.value);if(row)account.field.value=row.account_id;});
    page.append(panel("Compare a commitment scenario",h("p",{text:"Requires dated hourly eligible demand after existing commitments. Monthly savings estimates cannot substitute for hourly demand."}),h("div",{class:"wf-form"},account.el,name.el,evidence.el,demand.el,hourly.el,discount.el),h("h3",{text:"Include optimization changes"}),selection,button("Save comparison",async()=>{await post("scenarios",{account_id:account.field.value,name:name.field.value,evidence_id:evidence.field.value,action_ids:[...picked],demand_change_pct:demand.field.value,hourly_commitment_usd:hourly.field.value,discount_pct:discount.field.value});await open("commitments");})));
    const records=await get("scenarios");page.append(panel("Saved scenarios",...records.records.map(r=>h("details",{class:"wf-comment"},h("summary",{text:`${r.name} · ${r.account_id} · ${label(r.result.status)}`}),evidenceDetails(r.result),button("Create review action",async()=>{await post("actions",{source:"scenario",finding_id:r.id});U().toast("Review action created");})))));
  }
  function available(mode){return (U().state.status?.workflow_stages||["actions","savings","resources","governance","economics","commitments","previews","efficiency"]).includes(mode==="policies"?"governance":mode);}
  function links(entries){return h("div",{class:"wf-toolbar"},entries.filter(([,mode])=>available(mode)).map(([title,mode])=>button(title,()=>open(mode))));}
  function setup(){
    active=U().state.status?.workflow_enabled===true;
    document.getElementById("actionsNav").hidden=!active||!available("actions");if(!active)return;
    const oldOptimize=window.CostLensOptimize.render,oldGovern=window.CostLensGovern.render,oldRuns=window.CostLensAgent.renderRuns;
    if(setup.done)return;setup.done=true;
    window.CostLensOptimize.render=async()=>{await oldOptimize();document.getElementById("optimizePage").prepend(links([["Resource investigations","resources"],["Commitments","commitments"]]));};
    window.CostLensGovern.render=async()=>{await oldGovern();document.getElementById("governPage").prepend(links([["Continuous policies","policies"],["Change previews","previews"]]));};
    window.CostLensAgent.renderRuns=async()=>{await oldRuns();document.getElementById("runsPage").prepend(links([["Agent efficiency","efficiency"]]));};
    document.getElementById("visualizeTabs").append(links([["Teams & applications","economics"],["Resource investigations","resources"]]));
  }
  window.CostLensWorkflow={setup,renderActions,open};
})();
