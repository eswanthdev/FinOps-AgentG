/* Administrator-owned connection setup. All modules remain enabled. */
(() => {
  "use strict";
  const {h, api, showView} = window.CostLensUI;
  const endpoint = "/api/workflow/onboarding";
  const labels = {draft:"Not validated", validating:"Validating", validated:"Checks passed", ready:"Ready", needs_attention:"Needs attention", waiting_for_data:"Waiting for data", passed:"Passed", failed:"Needs attention", waiting:"Waiting for data"};
  const kinds = {cur:"Cost and Usage Report (CUR 2.0)", "cost-optimization-hub":"Cost Optimization Hub", "compute-optimizer":"Compute Optimizer", "trusted-advisor":"Trusted Advisor", "business-metrics":"Business metrics"};
  let record, draft, step = 0, timer, active = false, busy = false, fieldId = 0;
  const root = () => document.getElementById("workflowPage");
  const field = (label, value, onChange, hint, options) => {
    const input = options ? h("select", {onchange:e=>onChange(e.target.value)}, Object.entries(options).map(([v,t])=>h("option", {value:v,text:t})))
      : h("input", {type:"text", value:String(value ?? ""), oninput:e=>onChange(e.target.value)});
    input.value = String(value ?? "");
    input.setAttribute("aria-label",label);
    const hintId="onboardingHint"+(++fieldId);
    if(hint) input.setAttribute("aria-describedby",hintId);
    return h("label", {class:"ob-field"}, label, input, hint ? h("small", {id:hintId,text:hint}) : null);
  };
  const button = (label, action, primary=false, disabled=false) => h("button", {type:"button", class:"ob-button"+(primary?" primary":""), text:label, disabled:disabled||busy, onclick:action});
  const status = s => h("span", {class:"ob-status "+s,text:labels[s]||s});
  const source = () => ({id:"customer-cur",kind:"cur",bucket:"",prefix:"cur/",manifest_suffix:"Manifest.json",freshness_hours:48,discovery:"manifest"});
  function copyConfig(c) {
    if (!c) return {account_id:"",region:"eu-central-1",accounts:[],sources:[source()],athena:{database:"",table:"",workgroup:"",results_uri:"",table_uri:""}};
    return {...c,accounts:[...c.accounts],athena:{...c.athena},sources:c.sources.map(s=>Object.fromEntries(["id","kind","bucket","prefix","manifest_suffix","freshness_hours","discovery"].map(k=>[k,s[k]])))};
  }
  function error(message) {
    const box = document.getElementById("onboardingError");
    if (box) { box.hidden=false; box.textContent=message; box.focus(); }
  }
  async function request(action, body={}) {
    if (busy) return;
    busy=true;
    root().querySelectorAll("button").forEach(b=>{b.disabled=true;});
    try {
      record=await api(endpoint+"/"+action,{method:"POST",body:{version:record.version,request_key:crypto.randomUUID(),...body}});
      if (action==="save") { draft=copyConfig(record.config); step=2; }
      if (action==="finish") step=3;
      busy=false; if(active && document.getElementById("onboardingShell")){draw();poll();}
    } catch (e) { busy=false; if(active && document.getElementById("onboardingShell")){draw();error(e.message);} }
  }
  function poll() {
    clearTimeout(timer);
    if (!active || step<2 || !["validating","waiting_for_data","needs_attention"].includes(record.status)) return;
    timer=setTimeout(async()=>{
      if (!active || document.getElementById("view-workflow").hidden || !document.getElementById("onboardingShell")) return;
      try { record=await api(endpoint); if(active && document.getElementById("onboardingShell")){draw();poll();} }
      catch(e) { error(e.message); }
    },record.status==="validating"?2000:30000);
  }
  function draw() {
    const shell=h("div",{id:"onboardingShell",class:"ob-shell"});
    root().replaceChildren(shell);
    shell.append(h("div",{class:"page-head"},h("h2",{text:"Connect your AWS data"}),h("p",{class:"muted",text:"All modules are enabled. Validate your connection and export data before marking onboarding ready."})),
      h("div",{class:"ob-modules"},["Visualize","Optimize","Govern","Actions","Anomalies","Budgets & forecasting"].map(n=>h("span",{text:n+" · Enabled"}))),
      h("ol",{class:"ob-steps","aria-label":"Onboarding steps"},["1. AWS connection","2. Export buckets","3. Validation","4. Finish"].map((name,i)=>h("li",{"aria-current":i===step?"step":null,text:name}))),
      h("div",{id:"onboardingError",class:"notice error",role:"alert",tabindex:"-1",hidden:true}));
    if (record.notice) shell.append(h("p",{class:"notice",text:record.notice}));
    const panel=h("div",{class:"ob-panel"}); shell.append(panel);
    if (step===0) {
      panel.append(h("h3",{text:"AWS account and query connection"}),h("p",{class:"muted",text:"Use the IAM role already attached to this installation. An administrator must provision its permissions and the Athena workgroup. Access keys are never requested or stored."}),
        h("div",{class:"ob-fields"},
          field("Deployment AWS account ID",draft.account_id,v=>draft.account_id=v.trim(),"The account running the CostLens worker."),
          field("AWS region",draft.region,v=>draft.region=v.trim()),
          field("Expected billing account IDs",draft.accounts.join(", "),v=>draft.accounts=v.split(/[\s,]+/).filter(Boolean),"Comma-separated payer or linked accounts expected in this CUR delivery."),
          field("Athena workgroup",draft.athena.workgroup,v=>draft.athena.workgroup=v.trim()),
          field("Athena database",draft.athena.database,v=>draft.athena.database=v.trim()),
          field("CUR table",draft.athena.table,v=>draft.athena.table=v.trim()),
          field("CUR table S3 location",draft.athena.table_uri,v=>draft.athena.table_uri=v.trim(),"Exact Glue table location, inside the CUR export prefix; end with /."),
          field("Athena results S3 prefix",draft.athena.results_uri,v=>draft.athena.results_uri=v.trim(),"Use a separate application-owned bucket; end with /.")),
        h("div",{class:"ob-buttons"},button("Continue to exports",()=>{step=1;draw();},true),record.version?button("View saved validation",()=>{step=record.status==="ready"?3:2;draw();poll();}):null));
    } else if (step===1) {
      panel.append(h("h3",{text:"Register export buckets"}),h("p",{class:"muted",text:"Register one authoritative CUR source and any recommendation exports. Each prefix is read-only. Export creation and Storage Lens publishing are managed in AWS."}));
      draft.sources.forEach((s,i)=>{
        const block=h("div",{class:"ob-source"},h("h4",{text:"Export "+(i+1)}),h("div",{class:"ob-fields"},
          field("Source ID "+(i+1),s.id,v=>s.id=v.trim()),
          field("Export type "+(i+1),s.kind,v=>{s.kind=v;if(v!=="compute-optimizer")s.discovery="manifest";draw();},null,kinds),
          field("S3 bucket "+(i+1),s.bucket,v=>s.bucket=v.trim()),
          field("S3 prefix "+(i+1),s.prefix,v=>s.prefix=v.trim(),"Explicit export prefix ending in /."),
          field("Manifest filename suffix "+(i+1),s.manifest_suffix,v=>s.manifest_suffix=v.trim()),
          field("Expected freshness in hours "+(i+1),s.freshness_hours,v=>s.freshness_hours=Number(v),"Maximum delivery age: 1–744 hours."),
          s.kind==="compute-optimizer"?field("Delivery discovery "+(i+1),s.discovery,v=>s.discovery=v,null,{manifest:"Manifest files","compute-optimizer-jobs":"Completed Compute Optimizer export jobs"}):null),
          draft.sources.length>1?button("Remove export "+(i+1),()=>{draft.sources.splice(i,1);draw();}):null);
        panel.append(block);
      });
      panel.append(h("div",{class:"ob-buttons"},button("Back",()=>{step=0;draw();}),button("Add export",()=>{draft.sources.push({...source(),id:"source-"+(draft.sources.length+1),kind:"cost-optimization-hub",prefix:"exports/"});draw();},false,draft.sources.length>=10),button("Save connection",()=>request("save",{config:draft}),true)));
    } else {
      panel.append(h("h3",{text:step===3?"Connection ready":"Validate AWS access and exports"}),status(record.status),
        h("p",{class:"muted",text:record.status==="validating"?"The background worker is checking this saved configuration. You can leave and return; progress is saved.":"Checks use the worker's AWS credentials. Athena runs one bounded read query and writes its result to the configured application bucket."}));
      if(record.checked_at) panel.append(h("p",{class:"muted",text:"Last checked: "+new Date(record.checked_at).toLocaleString()}));
      (record.checks||[]).forEach(c=>panel.append(h("div",{class:"ob-check"},h("strong",{text:c.name}),status(c.status),h("p",{text:c.message}),c.remedy?h("p",{class:"muted",text:c.remedy}):null,c.query_execution_id?h("small",{text:"Athena execution: "+c.query_execution_id}):null)));
      if (record.status==="ready") panel.append(h("p",{text:"Export discovery is scheduled. All modules remain enabled. Individual features still require their own API permissions, telemetry or billing history; onboarding validation does not verify savings or compliance."}));
      if(record.status==="validating") panel.append(h("p",{class:"muted",text:"If this stays queued, check that the workflow worker is running with the same persistent database."}));
      panel.append(h("div",{class:"ob-buttons"},button("Edit connection",()=>{draft=copyConfig(record.config);step=0;draw();}),
        button(record.status==="validating"?"Restart validation":"Run validation",()=>request("validate"),true),
        button("Refresh status",async()=>{try{record=await api(endpoint);draw();poll();}catch(e){error(e.message);}}),
        record.status!=="ready"?button("Finish onboarding",()=>request("finish"),true,record.status!=="validated"):null));
    }
  }
  async function render() {
    active=true; clearTimeout(timer);
    showView("workflow",{parent:"onboarding",title:"AWS onboarding"});
    document.getElementById("topbarTitle").textContent="AWS onboarding";
    document.getElementById("onboardingNav").classList.add("active");
    root().replaceChildren(h("p",{text:"Loading AWS connection…"}));
    try { record=await api(endpoint);if(!active)return;draft=copyConfig(record.config);step=record.status==="ready"?3:record.version?2:0;draw();poll(); }
    catch(e) { if(active)root().replaceChildren(h("div",{class:"notice error",role:"alert",text:e.message})); }
  }
  document.addEventListener("DOMContentLoaded",()=>{
    document.getElementById("onboardingNav").addEventListener("click",render);
    document.querySelectorAll(".nav-item[data-view]").forEach(b=>b.addEventListener("click",()=>{active=false;clearTimeout(timer);document.getElementById("onboardingNav").classList.remove("active");}));
  });
})();
