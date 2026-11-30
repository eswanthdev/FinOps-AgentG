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
  function measurementWindow(window) {
    if (!window) return "Awaiting evidence";
    const format = new Intl.DateTimeFormat("en", {month:"short", day:"numeric", year:"numeric", timeZone:"UTC"});
    const lastDay = new Date(window.end + "T00:00:00Z");
    lastDay.setUTCDate(lastDay.getUTCDate() - 1);
    return format.format(new Date(window.start + "T00:00:00Z")) + " – " + format.format(lastDay);
  }
  function savingsExplanation(action) {
    return action.verification?.reason || (action.implementation
      ? "Implementation recorded. Recalculate from evidence to check savings."
      : "Record implementation to begin measurement.");
  }
  function savingsCalculation(verification) {
    const calculation = verification.calculation;
    const sentence = h("p",{text:verification.reason});
    if (!calculation) return panel("Savings calculation",sentence);
    const inputs = h("details",{},h("summary",{text:"Billing and configuration evidence"}),evidenceDetails(verification));
    return panel("Savings calculation",sentence,table(["Measure","Result"],[
      ["Baseline period",measurementWindow(verification.baseline)],
      ["Measurement period",measurementWindow(verification.measured)],
      ["Cost at the baseline rate for measured usage",money(calculation.expected_old_rate_nanos)],
      ["Cost in the measurement period",money(calculation.subsequent_cost_nanos)],
      ["Usage-normalized savings in the measurement period",money(verification.realised_nanos)],
      ["Normalized monthly savings (730 hours)",money(verification.monthly_nanos)],
    ]),inputs);
  }
  async function actionDetails(action, page=document.getElementById("actionsPage")) {
    const detail=await get("actions/"+action.id);action=detail.record;
    const owner=input("Owner", "text", action.owner), team=input("Team", "text", action.team), due=input("Due date","date",action.due_date);
    const priority=select("Priority",["low","normal","high","urgent"],action.priority);
    const comment=input("Comment","textarea"), reason=input("Decision / implementation note","textarea");
    const implemented=input("Implementation date","date",action.implementation?.date || "");
    implemented.field.readOnly=Boolean(action.implementation);
    const status=select("Workflow status",[action.status,...detail.allowed_transitions],action.status);
    const plan=input("Implementation plan","textarea",typeof action.plan==="string"?action.plan:JSON.stringify(action.plan,null,2));
    const initialPlan=plan.field.value;
    plan.field.readOnly=Boolean(action.implementation);
    const refreshImplementationFields=()=>{
      const recording=status.field.value==="implemented"&&!action.implementation;
      implemented.el.hidden=!recording&&!action.implementation;
      implemented.field.required=recording;
    };
    status.field.addEventListener("change",refreshImplementationFields);
    refreshImplementationFields();
    const save=async()=>{
      if (!implemented.field.reportValidity()) return;
      const changes={owner:owner.field.value,team:team.field.value,due_date:due.field.value,priority:priority.field.value,
        comment:comment.field.value,reason:reason.field.value,implemented_on:implemented.field.value};
      if (status.field.value!==action.status) changes.status=status.field.value;
      if (plan.field.value!==initialPlan) changes.plan=plan.field.value;
      await post("actions/"+action.id,{version:action.version,changes});
      U().toast("Action saved");
      U().showView("actions");
    };
    page.replaceChildren(heading(action.title,`${action.account_id} · ${action.service} · ${action.resource_id}`,button("Back to actions",()=>U().showView("actions")),window.CostLensTriage?.entry("action",action.id)),
      h("div",{class:"wf-detail-grid"},panel("Ownership and progress",h("div",{class:"wf-form"},owner.el,team.el,due.el,priority.el,status.el,implemented.el,reason.el,comment.el),button("Save changes",save)),
        panel("Evidence and decision",h("p",{text:"Potential monthly saving: "+money(action.estimate_nanos)}),h("p",{text:"Savings assessment: "+label(action.verification?.state||"waiting")}),
          plan.el,action.implementation?null:h("p",{class:"muted",text:"Changing the plan requires another review."}),h("h3",{text:"Risks and blockers"}),evidenceDetails([...action.risks,...action.blockers]),
          h("h3",{text:"Approval"}),evidenceDetails(action.approval),action.implementation?h("p",{text:action.implementation.note}):null)),
      panel("Conversation and history",...(action.comments||[]).map(c=>h("article",{class:"wf-comment"},h("strong",{text:c.actor}),h("p",{text:c.text}),h("small",{text:c.at}))),table(["Revision","Actor","Recorded"],detail.history.map(r=>[r.version,r.actor,r.created_at]))),
      action.verification?savingsCalculation(action.verification):h("p",{class:"muted",text:savingsExplanation(action)}));
  }
  async function addFindings() {
    const page=document.getElementById("actionsPage");page.replaceChildren(heading("Choose opportunities","Actions retain links to the original finding and evidence.",button("Back",renderActions)));
    const data=await get("findings");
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
      const views=["Overview","Work queue","Savings","Activity",...(window.CostLensTriage?.enabled()?["Triage"]:[])];
      if(!views.includes(tab))tab="Overview";
      for(const name of views)nav.append(button(name,async()=>{tab=name;await renderActions();},"wf-tab"+(tab===name?" active":"")));
      page.append(nav);
      if(tab==="Triage") {await window.CostLensTriage.queue(page);}
      else if(tab==="Overview") {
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
        const recalculate=button("Recalculate from evidence",async()=>{
          recalculate.textContent="Checking billing and configuration…";
          try {await post("verify-savings");await renderActions();}
          finally {recalculate.textContent="Recalculate from evidence";}
        });
        if (["administrator","approver"].includes(data.access.role)) page.append(recalculate);
        page.append(h("p",{class:"muted",text:"Savings verification requires matching configuration and sufficient billing observations."}),
          table(["Action","Team","Assessment","Measured savings","Period","Explanation"],data.actions.map(a=>[button(a.title,()=>actionDetails(a),"wf-link"),a.team||"Unallocated",label(a.verification?.state||"waiting"),money(a.verification?.realised_nanos),measurementWindow(a.verification?.measured),savingsExplanation(a)])));
      } else {const events=await get("activity");page.append(table(["When","Who","Event","Details"],events.events.map(e=>[e.created_at,e.actor,label(e.kind),Object.entries(e.detail).map(([k,v])=>`${label(k)}: ${v}`).join(" · ")])));}
    } catch(e){page.append(h("div",{class:"notice error",text:e.message}));}
  }
  async function open(mode) {
    const titles={sources:"Source deliveries and jobs",resources:"Resource investigations",policies:"Continuous governance",economics:"Teams, applications & unit costs",commitments:"Commitment planning",previews:"Change previews",efficiency:"Agent efficiency"};
    const parent={sources:"actions",resources:"chat",policies:"govern",economics:"chat",commitments:"optimize",previews:"govern",efficiency:"runs"}[mode];
    U().showView("workflow",{parent,title:titles[mode],awsBilling:mode==="commitments"});
    const page=document.getElementById("workflowPage");
    page.replaceChildren(heading(titles[mode],null));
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
          window.CostLensTriage?.entry("resource",r.id),h("h3",{text:"Opportunities"}),...(r.opportunities||[]).map(f=>h("p",{},f.title," ",button("Create action",async()=>{await post("actions",{finding_id:f.id});U().toast("Action created");}))))));
        search.field.addEventListener("input",paint);page.append(search.el,holder);paint();if(!data.records.length)page.append(h("p",{text:"Refresh evidence in Actions to populate observed resources."}));
      }
      if(mode==="policies"){
        const instruction=input("Describe the guardrail","textarea"), results=h("div");let currentId=null,currentVersion=0;
        const compile=async()=>{const r=await post("policies/preview",{instruction:instruction.field.value});results.replaceChildren(h("p",{text:"Required evidence: "+r.required_fields.join(", ")}),table(["Resource","Result","Missing evidence"],r.results.map(x=>[x.resource_id,label(x.result),x.missing_reason||x.missing_fields.join(", ")])));};
        page.append(panel("Write a policy",instruction.el,h("div",{class:"wf-buttons"},button("Preview affected resources",compile),button("Save draft",async()=>{await post("policies"+(currentId?"/"+currentId:""),{instruction:instruction.field.value,version:currentVersion});await open(mode);}),button("Activate policy",async()=>{await post("policies"+(currentId?"/"+currentId:""),{instruction:instruction.field.value,version:currentVersion,active:true});await post("evaluate");await open(mode);})),results));
        const p=await get("policies");page.append(panel("Policies",table(["Policy","Version","Status","Edit"],p.records.map(x=>[x.instruction,x.version,x.active?(x.has_draft?"Active with unpublished draft":"Active"):"Draft",button("Edit",()=>{instruction.field.value=x.instruction;currentId=x.id;currentVersion=x.version;instruction.field.focus();})]))));
        const v=await get("violations");
        const policies=new Map(p.records.map(policy=>[policy.id,policy]));
        const resultsPanel=panel("Resource results");
        const statusFilter=select("Filter policy results",["All","non_compliant","compliant","unknown","excepted"],"All");
        const resultsList=h("div");
        const paintResults=()=>resultsList.replaceChildren(...v.records
          .filter(result=>statusFilter.field.value==="All"||result.result===statusFilter.field.value)
          .map(result=>{
            const policy=policies.get(result.policy_id);
            const condition=policy?.effective?.instruction||policy?.instruction;
            const finding=h("details",{class:"wf-comment"},
              h("summary",{text:`${result.resource_id} · ${label(result.result)}`}),
              condition?h("p",{text:condition}):null,
              h("p",{text:`Account ${result.account_id} · Observed ${result.observed_at||"date unavailable"}`}),
              result.missing_reason?h("p",{text:result.missing_reason}):null,
              result.missing_fields.length?h("p",{text:"Missing evidence: "+result.missing_fields.join(", ")}):null);
            const triage=window.CostLensTriage?.entry("govern",result.id);if(triage)finding.append(triage);
            if(result.result==="non_compliant"){
              finding.append(button("Create action",async()=>{await post("actions",{source:"govern",finding_id:result.id});U().toast("Action created");}),exceptionForm(result));
            }
            return finding;
          }));
        statusFilter.field.addEventListener("change",paintResults);
        resultsPanel.append(statusFilter.el,resultsList);
        paintResults();
        page.append(resultsPanel);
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
    const config=await get("commitment-reports");
    if(!config.accounts.length||!config.regions.length){
      page.append(panel("AWS account",h("p",{text:"No AWS billing account is registered for your access."})));
      return;
    }
    const dropdown=(label, options)=>select(label, options);
    const account=dropdown("AWS account",config.accounts);
    const region=dropdown("Inventory region",config.regions);
    const scope=dropdown("Account scope",config.payer?[["PAYER","Payer"],["LINKED","Linked account"]]:[["LINKED","Linked account"]]);
    const planType=dropdown("Savings Plans type",Object.entries(config.plan_types));
    const service=dropdown("Reservation service",Object.entries(config.reservation_services));
    const term=dropdown("Term",[["ONE_YEAR","1 year"],["THREE_YEARS","3 years"]]);
    const payment=dropdown("Payment option",[["NO_UPFRONT","No upfront"],["PARTIAL_UPFRONT","Partial upfront"],["ALL_UPFRONT","All upfront"]]);
    const lookback=select("Lookback period",[["SEVEN_DAYS","7 days"],["THIRTY_DAYS","30 days"],["SIXTY_DAYS","60 days"]],"THIRTY_DAYS");
    const start=input("Start date","date",config.start);
    const through=input("End date","date",config.through);
    const granularity=dropdown("Granularity",[["DAILY","Daily"],["MONTHLY","Monthly"]]);
    const families=[["savings_plans","Savings Plans"],["reservations","Reservations"]];
    const views=[["recommendations","Recommendations"],["coverage","Coverage"],["utilization","Utilization"],["inventory","Inventory"]];
    let family="savings_plans",view="recommendations",request=0;
    const controls=h("div",{class:"wf-form"});
    const result=h("div",{"aria-live":"polite"});
    const familyBar=h("div",{class:"wf-tabs","aria-label":"Commitment type"});
    const viewBar=h("div",{class:"wf-tabs","aria-label":"Commitment report"});
    const scenarios=h("details",{class:"panel wf-panel"},h("summary",{text:"CostLens planning scenarios"}));
    scenarios.addEventListener("toggle",async()=>{
      if (!scenarios.open||scenarios.childElementCount>1) return;
      try { await commitmentScenarios(scenarios); }
      catch (error) {scenarios.append(h("p",{class:"notice error",text:error.message}));}
    });
    const fields={scope,term,payment,lookback,start,through,granularity,service,plan_type:planType};
    async function load(){
      const current=++request;
      const params=new URLSearchParams({family,view,account:account.field.value,region:region.field.value});
      for(const [key,field] of Object.entries(fields)){
        if(controls.contains(field.el)) params.set(key,field.field.value);
      }
      result.replaceChildren(h("p",{role:"status",text:"Loading report from AWS…"}));
      try {
        const response=await get("commitment-reports?"+params);
        if(current===request) renderCommitmentReport(result,family,view,response);
      } catch(error) {
        if(current===request) result.replaceChildren(h("p",{class:"notice error",text:error.message}));
      }
    }
    function paint(){
      const tabs=(bar,options,selected,set)=>bar.replaceChildren(...options.map(([key,title])=>{
        const control=button(title,async()=>{set(key);paint();await load();},"wf-tab"+(selected===key?" active":""));
        control.setAttribute("aria-pressed",String(selected===key));
        return control;
      }));
      tabs(familyBar,families,family,value=>{family=value;});
      tabs(viewBar,views,view,value=>{view=value;});
      const savings=family==="savings_plans";
      const inventory=view==="inventory";
      for(const option of service.field.options)option.hidden=inventory&&!["EC2","RDS"].includes(option.text);
      if(!savings&&service.field.selectedOptions[0].hidden)service.field.selectedIndex=0;
      controls.replaceChildren(account.el,...(inventory?[region.el]:[scope.el]),...(!savings?[service.el]:[]),
        ...(view==="recommendations"?[...(savings?[planType.el]:[]),term.el,payment.el,lookback.el]
          :inventory?[]:[start.el,through.el,granularity.el]));
    }
    page.append(familyBar,viewBar,panel("Report filters",controls,button("Load from AWS",load)),result,scenarios);
    paint();
    await load();
  }
  function awsNumber(value, suffix=""){
    return value===undefined||value===null||value===""?"—":String(value)+suffix;
  }
  function awsCurrency(value,currency="USD"){
    if(value===undefined||value===null||value==="")return "—";
    return new Intl.NumberFormat("en-US",{style:"currency",currency,maximumFractionDigits:4}).format(Number(value));
  }
  function renderCommitmentReport(container,family,view,response){
    container.replaceChildren();
    if(response.status==="unavailable"){
      container.append(panel("AWS report unavailable",h("p",{text:response.message}),h("p",{class:"muted",text:response.reason})));
      return;
    }
    const savings=family==="savings_plans";
    const pages=response.pages;
    let columns=[],rows=[],metrics=[];
    const percent=value=>awsNumber(value,"%");
    const dates=range=>range?`${range.Start} – ${range.End} (exclusive)`:"—";
    if(view==="recommendations"&&savings){
      const recommendation=pages[0]?.SavingsPlansPurchaseRecommendation;
      const summary=recommendation?.SavingsPlansPurchaseRecommendationSummary;
      if(summary)metrics=[["Recommended hourly commitment",awsCurrency(summary.HourlyCommitmentToPurchase,summary.CurrencyCode)],
        ["Estimated monthly savings",awsCurrency(summary.EstimatedMonthlySavingsAmount,summary.CurrencyCode)],
        ["Estimated savings",percent(summary.EstimatedSavingsPercentage)],
        ["Estimated ROI",percent(summary.EstimatedROI)]];
      columns=["Account","Region","Instance family","Hourly commitment","Upfront cost","Est. monthly savings","Est. utilization"];
      rows=pages.flatMap(p=>p.SavingsPlansPurchaseRecommendation?.SavingsPlansPurchaseRecommendationDetails||[]).map(r=>[
        r.AccountId,r.SavingsPlansDetails?.Region,r.SavingsPlansDetails?.InstanceFamily,
        awsCurrency(r.HourlyCommitmentToPurchase,r.CurrencyCode),awsCurrency(r.UpfrontCost,r.CurrencyCode),
        awsCurrency(r.EstimatedMonthlySavingsAmount,r.CurrencyCode),percent(r.EstimatedAverageUtilization)]);
    } else if(view==="recommendations"){
      const summary=pages[0]?.Recommendations?.map(r=>r.RecommendationSummary).filter(Boolean)||[];
      if(summary.length===1)metrics=[["Estimated monthly savings",awsCurrency(summary[0].TotalEstimatedMonthlySavingsAmount,summary[0].CurrencyCode)],
        ["Estimated savings",percent(summary[0].TotalEstimatedMonthlySavingsPercentage)]];
      columns=["Account","Instance or node type","Region","Recommended units","Upfront cost","Est. monthly savings"];
      rows=pages.flatMap(p=>(p.Recommendations||[]).flatMap(r=>r.RecommendationDetails||[])).map(r=>{
        const instance=Object.values(r.InstanceDetails||{})[0]||{};
        return [r.AccountId,instance.InstanceType||instance.NodeType||instance.InstanceClass,instance.Region,
          r.RecommendedNumberOfInstancesToPurchase||r.RecommendedNumberOfCapacityUnitsToPurchase,
          awsCurrency(r.UpfrontCost,r.CurrencyCode),awsCurrency(r.EstimatedMonthlySavingsAmount,r.CurrencyCode)];
      });
    } else if(view==="coverage"&&savings){
      columns=["Period","Coverage","Covered spend","On-Demand spend","Total eligible spend"];
      rows=pages.flatMap(p=>p.SavingsPlansCoverages||[]).map(r=>[dates(r.TimePeriod),percent(r.Coverage?.CoveragePercentage),
        awsCurrency(r.Coverage?.SpendCoveredBySavingsPlans),awsCurrency(r.Coverage?.OnDemandCost),awsCurrency(r.Coverage?.TotalCost)]);
    } else if(view==="coverage"){
      columns=["Period","Coverage","Reserved hours","On-Demand hours","Total running hours"];
      rows=pages.flatMap(p=>p.CoveragesByTime||[]).map(r=>{
        const hours=r.Total?.CoverageHours;
        return [dates(r.TimePeriod),percent(hours?.CoverageHoursPercentage),hours?.ReservedHours,hours?.OnDemandHours,hours?.TotalRunningHours];
      });
    } else if(view==="utilization"&&savings){
      const total=pages[0]?.Total;
      if(total)metrics=[["Utilization",percent(total.Utilization?.UtilizationPercentage)],["Net savings",awsCurrency(total.Savings?.NetSavings)]];
      columns=["Period","Utilization","Used commitment","Unused commitment","Net savings"];
      rows=pages.flatMap(p=>p.SavingsPlansUtilizationsByTime||[]).map(r=>[dates(r.TimePeriod),
        percent(r.Utilization?.UtilizationPercentage),awsCurrency(r.Utilization?.UsedCommitment),awsCurrency(r.Utilization?.UnusedCommitment),awsCurrency(r.Savings?.NetSavings)]);
    } else if(view==="utilization"){
      const total=pages[0]?.Total;
      if(total)metrics=[["Utilization",percent(total.UtilizationPercentage)],["Net savings",awsCurrency(total.NetRISavings)]];
      columns=["Period","Utilization","Purchased hours","Used hours","Unused hours","Net savings"];
      rows=pages.flatMap(p=>p.UtilizationsByTime||[]).map(r=>[dates(r.TimePeriod),percent(r.Total?.UtilizationPercentage),
        r.Total?.PurchasedHours,r.Total?.TotalActualHours,r.Total?.UnusedHours,awsCurrency(r.Total?.NetRISavings)]);
    } else if(savings){
      columns=["Savings Plan ID","Plan type","State","Start","End","Hourly commitment"];
      rows=pages.flatMap(p=>p.savingsPlans||[]).map(r=>[r.savingsPlanId,r.savingsPlanType,r.state,r.start,r.end,awsCurrency(r.commitment,r.currency)]);
    } else {
      columns=["Reservation ID","Instance type","State","Count","Start","End"];
      rows=pages.flatMap(p=>p.ReservedInstances||p.ReservedDBInstances||[]).map(r=>[
        r.ReservedInstancesId||r.ReservedDBInstanceId,r.InstanceType||r.DBInstanceClass,r.State,r.InstanceCount??r.DBInstanceCount,
        r.Start||r.StartTime,r.End||(r.StartTime&&r.Duration?new Date(Date.parse(r.StartTime)+r.Duration*1000).toISOString():"—")]);
    }
    const reportName={recommendations:"Recommendations",coverage:"Coverage report",utilization:"Utilization report",inventory:"Inventory"}[view];
    const details=h("details",{},h("summary",{text:"AWS API response"}),evidenceDetails(pages));
    container.append(panel(reportName,h("p",{class:"muted",text:`AWS account ${response.account_id} · Retrieved ${new Date(response.collected_at).toLocaleString()}`}),
      response.status==="incomplete"?h("p",{class:"notice",text:"AWS returned more pages than this view can display. Narrow the filters for a complete report."}):null,
      metrics.length?h("div",{class:"wf-kpis"},metrics.map(([name,value])=>h("div",{class:"wf-kpi"},h("span",{text:name}),h("strong",{text:value})))):null,
      rows.length?table(columns,rows):h("p",{text:"AWS returned no records for these filters."}),details));
  }
  async function commitmentScenarios(page){
    const available=await get("commitment-evidence");
    const candidates=await get("actions"),picked=new Set(),selection=h("div");
    for(const a of candidates.records.filter(a=>a.source==="optimize"&&!['dismissed','closed'].includes(a.status))){const check=h("input",{type:"checkbox","aria-label":"Include "+a.title});check.addEventListener("change",()=>check.checked?picked.add(a.id):picked.delete(a.id));selection.append(h("label",{class:"wf-comment"},check,` ${a.title} · ${a.account_id}`));}
    const account=input("AWS account"),name=input("Scenario name"),evidence=select("Eligible demand evidence",[["","Select available evidence"],...available.records.map(r=>[r.id,`${r.account_id} · ${r.as_of} · ${r.synthetic?"Synthetic scenario":r.source}`])]),demand=input("Demand change (%)","number","0"),hourly=input("New hourly commitment (USD)","number","0"),discount=input("Effective discount (%)","number","0");
    evidence.field.addEventListener("change",()=>{const row=available.records.find(r=>r.id===evidence.field.value);if(row)account.field.value=row.account_id;});
    page.append(panel("Compare a commitment scenario",h("p",{text:"Requires dated hourly eligible demand after existing commitments. Monthly savings estimates cannot substitute for hourly demand."}),h("div",{class:"wf-form"},account.el,name.el,evidence.el,demand.el,hourly.el,discount.el),h("h3",{text:"Include optimization changes"}),selection,button("Save comparison",async()=>{await post("scenarios",{account_id:account.field.value,name:name.field.value,evidence_id:evidence.field.value,action_ids:[...picked],demand_change_pct:demand.field.value,hourly_commitment_usd:hourly.field.value,discount_pct:discount.field.value});await open("commitments");})));
    const records=await get("scenarios");page.append(panel("Saved scenarios",...records.records.map(r=>h("details",{class:"wf-comment"},h("summary",{text:`${r.name} · ${r.account_id} · ${label(r.result.status)}`}),evidenceDetails(r.result),button("Create review action",async()=>{await post("actions",{source:"scenario",finding_id:r.id});U().toast("Review action created");})))));
  }
  function available(mode){return (U().state.status?.workflow_stages||["actions","savings","resources","governance","economics","commitments","previews","efficiency"]).includes(mode==="policies"?"governance":mode);}
  function links(entries){return h("nav",{class:"wf-toolbar workspace-links","aria-label":"Related workspace views"},entries.filter(([,mode])=>available(mode)).map(([title,mode])=>button(title,()=>open(mode))));}
  function addLinks(page, entries){
    const navigation=links(entries),title=page.querySelector(":scope > .module-heading, :scope > .gov-heading, :scope > .page-head");
    if(title)title.after(navigation);else page.prepend(navigation);
  }
  function setup(){
    active=U().state.status?.workflow_enabled===true;
    document.getElementById("actionsNav").hidden=!active||!available("actions");if(!active)return;
    const oldOptimize=window.CostLensOptimize.render,oldGovern=window.CostLensGovern.render,oldRuns=window.CostLensAgent.renderRuns;
    if(setup.done)return;setup.done=true;
    window.CostLensOptimize.render=async()=>{await oldOptimize();addLinks(document.getElementById("optimizePage"),[["Resource investigations","resources"],["Commitments","commitments"]]);};
    window.CostLensGovern.render=async()=>{await oldGovern();addLinks(document.getElementById("governPage"),[["Continuous policies","policies"],["Change previews","previews"]]);};
    window.CostLensAgent.renderRuns=async()=>{await oldRuns();addLinks(document.getElementById("runsPage"),[["Agent efficiency","efficiency"]]);};
    document.getElementById("view-chat").prepend(links([["Teams & applications","economics"],["Resource investigations","resources"]]));
  }
  async function showAction(id){U().showView("workflow",{parent:"actions",title:"Action"});await actionDetails({id},document.getElementById("workflowPage"));}
  window.CostLensWorkflow={setup,renderActions,open,showAction};
})();
