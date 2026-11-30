/* Customer-authored architecture references, kept separate from live evidence. */
(() => {
  "use strict";
  const U=()=>window.CostLensUI, h=(...args)=>U().h(...args);
  const categories={product:"Product architecture",shared_network:"Shared network",organization:"Multi-account setup"};
  const get=path=>U().api("/api/workflow/architecture"+path);
  const context=(path,body)=>U().api("/api/workflow/context"+path,body===undefined?undefined:{method:"POST",body});
  const tabs={company:"Company & products",diagrams:"Diagrams",accounts:"Linked accounts",resources:"Discovered resources"};
  const introductions={company:"Give recommendations the business context they need: ownership, priorities and product requirements.",diagrams:"A shared library of product architecture, network diagrams and your multi-account setup.",accounts:"Connect existing AWS roles to discover configuration across the accounts you manage.",resources:"Explore observed resources and relationships, with collection coverage alongside every result."};
  function button(text,run,cls="btn") {
    const b=h("button",{type:"button",class:cls,text});
    b.addEventListener("click",async()=>{b.disabled=true;try{await run();}catch(e){U().toast(e.message);}finally{b.disabled=false;}});return b;
  }
  function screen(title,tab="diagrams") {
    U().showView("workflow",{parent:"architecture",title:"Architecture"});
    const page=document.getElementById("workflowPage");
    const nav=h("div",{class:"wf-tabs context-tabs",role:"tablist","aria-label":"Architecture views"});
    for(const [key,label] of Object.entries(tabs)){
      const item=button(label,()=>open(key),"wf-tab"+(key===tab?" active":""));
      item.id="context-tab-"+key;item.setAttribute("role","tab");item.setAttribute("aria-controls","context-panel");item.setAttribute("aria-selected",String(key===tab));item.tabIndex=key===tab?0:-1;
      item.addEventListener("keydown",async event=>{
        const keys=Object.keys(tabs),index=keys.indexOf(key);
        const next=event.key==="ArrowRight"?keys[(index+1)%keys.length]:event.key==="ArrowLeft"?keys[(index+keys.length-1)%keys.length]:event.key==="Home"?keys[0]:event.key==="End"?keys[keys.length-1]:null;
        if(next){event.preventDefault();await open(next);document.getElementById("context-tab-"+next)?.focus();}
      });nav.append(item);
    }
    const panel=h("div",{id:"context-panel",class:"context-page",role:"tabpanel","aria-labelledby":"context-tab-"+tab});
    page.replaceChildren(h("div",{class:"wf-heading context-heading"},h("div",{},h("p",{class:"wf-eyebrow",text:"WORKSPACE KNOWLEDGE"}),h("h1",{text:title}),h("p",{class:"muted",text:introductions[tab]})),h("span",{class:"context-boundary",text:tab==="resources"||tab==="accounts"?"Read-only AWS discovery":"Documented architecture"})),nav,panel);
    return panel;
  }
  function field(label,type,value="") {
    const node=h(type==="textarea"?"textarea":"input",{type:type==="textarea"?undefined:type,"aria-label":label});node.value=value;
    return {node,element:h("label",{class:"wf-field"},h("span",{text:label}),node)};
  }
  const parts=value=>value.split(/[,\n]/).map(v=>v.trim()).filter(Boolean);
  async function open(tab="diagrams") {
    if(typeof tab!=="string")tab="diagrams";
    return tab==="company"?companyView():tab==="accounts"?accountsView():tab==="resources"?resourcesView():diagrams();
  }
  const section=(title,...children)=>h("section",{class:"panel context-section"},h("div",{class:"context-section-heading"},h("h2",{text:title})),...children);
  const badge=(label,status="neutral")=>h("span",{class:"context-badge",dataset:{status},text:label});
  const loading=text=>h("p",{class:"context-loading",role:"status",text:text||"Loading…"});
  const problem=(error,retry)=>h("div",{class:"context-error"},h("p",{class:"notice error",role:"alert",text:error.message||String(error)}),retry?button("Try again",retry):null);
  const empty=(title,text)=>h("div",{class:"wf-empty"},h("h3",{text:title}),h("p",{text}));
  const readable=value=>value===undefined||value===null||value===""?"Not recorded":typeof value==="object"?JSON.stringify(value):String(value);
  function facts(items){return h("dl",{class:"context-facts"},...items.map(([label,value])=>h("div",{},h("dt",{text:label}),h("dd",{text:readable(value)}))));}
  function selectField(label,options,value=""){
    const node=h("select",{"aria-label":label},...options.map(([key,text])=>h("option",{value:key,text})));node.value=value;
    return {node,element:h("label",{class:"wf-field"},h("span",{text:label}),node)};
  }
  function formFields(spec,row){
    const grid=h("div",{class:"wf-form"}),fields={};
    const keys=spec.map(item=>item[0]),groups=keys.includes("business_metric")?{name:"Product identity",business_metric:"Operational requirements",repository_url:"Repository & notes"}:keys.includes("business_priorities")?{name:"Company profile",business_priorities:"Priorities & requirements"}:keys.includes("role_arn")?{name:"Account details",role_arn:"Discovery access",regions:"Discovery scope & schedule"}:{};
    for(const [key,label,type="text",required=false] of spec){
      if(groups[key])grid.append(h("h3",{class:"context-form-divider",text:groups[key]}));
      const value=Array.isArray(row[key])?row[key].join(", "):row[key]??"",f=field(label,type,value);
      f.node.required=required;f.node.name=key;if(type!=="number")f.node.maxLength=type==="textarea"?4000:1000;
      fields[key]=f.node;grid.append(f.element);
    }
    return {grid,fields};
  }
  function editableForm(title,spec,row,saveLabel,cancel,save){
    const form=h("form",{class:"panel context-section context-form"}),{grid,fields}=formFields(spec,row),feedback=h("p",{class:"notice error",role:"alert",hidden:true});
    const submit=h("button",{type:"submit",class:"btn context-primary",text:saveLabel}),extras=h("div",{class:"context-form-extra"});
    let fingerprint="",requestKey="";
    form.append(h("h2",{text:title}),grid,extras,feedback,h("div",{class:"wf-buttons context-form-actions"},submit,button("Cancel",cancel)));
    form.addEventListener("submit",async event=>{
      event.preventDefault();if(!form.reportValidity())return;submit.disabled=true;feedback.hidden=true;
      try{
        const metadata=Object.fromEntries(Object.entries(fields).map(([key,node])=>[key,node.value.trim()]));
        // Retry the same submission with the same key; a changed form is a new request.
        const next=JSON.stringify(metadata)+Array.from(extras.querySelectorAll("input,select")).map(n=>n.type==="checkbox"?String(n.checked):n.value).join("|");
        if(next!==fingerprint){fingerprint=next;requestKey=crypto.randomUUID();}
        await save(metadata,requestKey);
      }catch(error){feedback.textContent=error.message;feedback.hidden=false;feedback.scrollIntoView({block:"nearest"});}finally{submit.disabled=false;}
    });
    return {form,fields,extras};
  }
  async function companyView(){
    const page=screen("Company & products","company"),company=h("div",{},loading("Loading company context…")),products=h("div",{},loading("Loading products…"));
    page.append(h("p",{class:"context-intro",text:"Record the priorities and constraints that should guide recommendations. This context does not establish resource ownership or confirm live configuration."}),company,products);
    await Promise.all([loadCompany(company),loadProducts(products)]);
  }
  async function loadCompany(holder){
    try{
      const data=await context("/company");if(!holder.isConnected)return;const row=data.record||{};
      const profile=h("section",{class:"panel context-section context-company"},h("div",{class:"context-company-profile"},h("p",{class:"wf-eyebrow",text:"COMPANY CONTEXT"}),row.name?h("h2",{text:row.name}):h("h2",{text:"Company"}),
        h("p",{class:"context-company-description",text:row.description||data.reason||"No company context recorded yet."}),
        data.can_edit?button(row.version?"Edit company":"Add company context",()=>editCompany(holder,row),"btn"+(row.version?"":" context-primary")):h("p",{class:"muted",text:"Company context is read-only for your role."})),
        h("div",{class:"context-company-priorities"},facts([["Business priorities",row.business_priorities],["Compliance requirements",row.compliance_requirements]])));
      holder.replaceChildren(profile);
    }catch(error){if(holder.isConnected)holder.replaceChildren(section("Company",problem(error,()=>loadCompany(holder))));}
  }
  function editCompany(holder,row){
    const {form}=editableForm("Company context",[["name","Company name","text",true],["description","Company description","textarea"],["business_priorities","Business priorities","textarea"],["compliance_requirements","Compliance requirements","textarea"]],row,"Save company",()=>loadCompany(holder),async(metadata,key)=>{
      await context("/company",{metadata,version:row.version||0,request_key:key});await loadCompany(holder);U().toast("Company context saved");
    });holder.replaceChildren(form);
  }
  async function loadProducts(holder){
    try{
      const data=await context("/products");if(!holder.isConnected)return;
      const search=field("Search products","search"),archived=h("input",{type:"checkbox","aria-label":"Include archived products"}),cards=h("div",{class:"context-grid"});
      const paint=()=>{
        const rows=(data.records||[]).filter(r=>(archived.checked||!r.archived)&&[r.name,r.owner,r.team,...(r.account_ids||[])].join(" ").toLowerCase().includes(search.node.value.toLowerCase()));
        cards.replaceChildren(...rows.map(row=>h("article",{class:"context-card context-product"},h("div",{class:"context-card-heading"},h("h3",{text:row.name}),badge(row.archived?"Archived":row.environment||"Product",row.archived?"neutral":"active")),
          h("p",{class:"context-product-description",text:row.description||"Add a description to explain this product's purpose."}),
          facts([["Owner",row.owner],["Team",row.team],["AWS accounts",(row.account_ids||[]).join(", ")]]),
          h("details",{class:"context-details"},h("summary",{text:"Requirements & repository"}),facts([["Business metric",row.business_metric],["Availability target",row.availability_target],["Performance requirements",row.performance_requirements],["Recovery requirements",row.recovery_requirements],["Maintenance window",row.maintenance_window],["Repository",row.repository_url],["IaC path",row.iac_path],["Notes",row.notes]])),
          productMemory(row),
          h("div",{class:"wf-buttons"},data.can_edit?button("Edit "+row.name,()=>editProduct(holder,row)):null,!row.archived?button("Ask about this product",()=>U().ask("Explain the architecture of product "+row.name.replace(/[\[\]]/g,"")+". [product:"+row.id+"]",{fresh:true})):null))));
        if(!rows.length)cards.append(empty("No products in this view","Add a product with its owner, AWS account scope and operational requirements."));
      };
      search.node.addEventListener("input",paint);archived.addEventListener("change",paint);
      holder.replaceChildren(section("Products & applications",h("div",{class:"wf-toolbar context-filterbar"},search.element,h("label",{class:"context-check"},archived," Include archived"),data.can_edit?button("Add product",()=>editProduct(holder,{}),"btn context-primary"):null),cards));paint();
    }catch(error){if(holder.isConnected)holder.replaceChildren(section("Products & applications",problem(error,()=>loadProducts(holder))));}
  }
  function editProduct(holder,row){
    const spec=[["name","Product name","text",true],["description","Product description","textarea"],["owner","Product owner","text",true],["team","Product team"],["account_ids","Product AWS account IDs (comma separated)","text",true],["environment","Environment"],["business_metric","Business metric"],["availability_target","Availability target"],["performance_requirements","Performance requirements","textarea"],["recovery_requirements","Recovery requirements","textarea"],["maintenance_window","Maintenance window"],["repository_url","Repository URL (HTTPS)","url"],["iac_path","IaC path"],["notes","Product notes","textarea"]];
    const archive=h("input",{type:"checkbox","aria-label":"Archive product"});archive.checked=Boolean(row.archived);
    const {form,fields,extras}=editableForm(row.id?"Edit product":"Add product",spec,row,"Save product",()=>loadProducts(holder),async(metadata,key)=>{
      metadata.account_ids=parts(metadata.account_ids);metadata.archived=archive.checked;
      if(!metadata.account_ids.length||metadata.account_ids.some(id=>!/^\d{12}$/.test(id)))throw new Error("Enter one or more 12-digit AWS account IDs.");
      if(metadata.repository_url&&!/^https:\/\//i.test(metadata.repository_url))throw new Error("Use an HTTPS repository URL.");
      await context("/products"+(row.id?"/"+encodeURIComponent(row.id):""),{metadata,version:row.version||0,request_key:key});await loadProducts(holder);U().toast("Product saved");
    });
    fields.account_ids.inputMode="text";
    extras.append(h("label",{class:"context-check"},archive," Archive product"),h("p",{class:"muted",text:"Repository details are reference information. Saving a product does not connect to GitHub or change AWS resources."}));holder.replaceChildren(form);
  }
  function productMemory(row){
    const holder=h("div",{class:"context-memory-body"}),details=h("details",{class:"context-details context-memory"},h("summary",{text:"Agent memory"}),holder);
    let loaded=false;
    details.addEventListener("toggle",()=>{if(details.open&&!loaded){loaded=true;loadProductMemory(holder,row);}});
    return details;
  }
  async function loadProductMemory(holder,row){
    holder.replaceChildren(loading("Checking reviewed product memory…"));
    try{
      const data=await context("/products/"+encodeURIComponent(row.id)+"/memory");if(!holder.isConnected)return;
      const labels={off:"Not configured",configured:"Ready to sync",blocked:"Review needed",pending:"Sync queued",ready:data.current?"Current context synced":"Saved context is stale",failed:"Sync failed",stale:"Saved context is stale"};
      const feedback=h("p",{class:"notice error",role:"alert",hidden:true});let requestKey=crypto.randomUUID();
      const controls=h("div",{class:"wf-buttons"},button("Refresh memory status",()=>loadProductMemory(holder,row)));
      if(data.can_sync&&data.status!=="pending"&&!row.archived&&Number.isInteger(data.product_version))controls.append(button("Sync reviewed context",async()=>{
        feedback.hidden=true;
        try{await context("/products/"+encodeURIComponent(row.id)+"/memory",{version:data.product_version,request_key:requestKey});requestKey=crypto.randomUUID();await loadProductMemory(holder,row);U().toast("Product memory sync queued");}
        catch(error){feedback.textContent=error.message;feedback.hidden=false;}
      }));
      holder.replaceChildren(h("p",{class:"context-state",dataset:{status:data.status},role:"status",text:labels[data.status]||readable(data.status)}),h("p",{text:data.reason||"Only reviewed, current product context is eligible for agent memory."}),
        facts([["Current reviewed diagrams",data.accepted_diagrams??0],["Product revision",data.product_version??row.version],...(data.last_synced_at?[["Last synced",data.last_synced_at]]:[])]),
        h("p",{class:"muted",text:"Agent memory contains reviewed architecture context. It is separate from live AWS observations and does not establish compliance."}),feedback,controls);
    }catch(error){if(holder.isConnected)holder.replaceChildren(problem(error,()=>loadProductMemory(holder,row)));}
  }
  async function accountsView(){
    const page=screen("Linked accounts","accounts"),holder=h("div",{},loading("Loading linked accounts…"));page.append(h("p",{class:"context-intro",text:"Register existing roles that allow read-only configuration discovery. CostLens does not create roles, enable telemetry or change customer infrastructure here."}),holder);await loadAccounts(holder);
  }
  async function loadAccounts(holder){
    try{
      const data=await context("/accounts");if(!holder.isConnected)return;
      const cards=h("div",{class:"context-grid"});
      for(const row of data.records||[]){
        const status=h("p",{class:"context-job-status",role:"status"}),canDiscover=data.can_discover===true||(data.can_discover===undefined&&data.can_edit===true);
        let discoveryKey=crypto.randomUUID();
        const discover=canDiscover&&row.enabled?button("Discover "+(row.name||row.account_id),async()=>{
          const result=await context("/accounts/"+encodeURIComponent(row.id||row.account_id)+"/discover",{request_key:discoveryKey});
          discoveryKey=crypto.randomUUID();
          status.textContent="Discovery "+(result.status==="pending"?"queued":readable(result.status))+". Refresh Discovered resources to see observations when the worker completes.";
          status.append(" ",button("View discovered resources",()=>open("resources"),"wf-link"));
        }):null;
        cards.append(h("article",{class:"context-card context-account"},h("div",{class:"context-card-heading"},h("h2",{text:row.name||row.account_id}),badge(row.enabled?"Enabled":"Disabled",row.enabled?"active":"neutral")),
          facts([["Account",row.account_id],["Regions",(row.regions||[]).join(", ")],["Collectors",(row.collectors||[]).map(v=>({ec2:"EC2 & EBS",network:"VPC & network",rds:"RDS",elb:"Load balancers",s3:"S3"}[v]||v)).join(", ")],["Schedule",row.interval_hours?"Every "+row.interval_hours+" hours":"Manual discovery"],["External ID",row.external_id_configured?"Configured":"Not configured"],...(row.role_arn?[["Read role",row.role_arn]]:[])]),
          h("div",{class:"wf-buttons"},data.can_edit?button("Edit "+(row.name||row.account_id),()=>editAccount(holder,row)):null,discover),status));
      }
      holder.replaceChildren(h("div",{class:"wf-toolbar context-filterbar"},data.can_edit?button("Link account",()=>editAccount(holder,{}),"btn context-primary"):h("p",{class:"muted",text:"Account registration is read-only for your role."}),button("Refresh accounts",()=>loadAccounts(holder))),cards);
      if(!(data.records||[]).length)cards.append(empty("No linked accounts","An administrator can register an existing read-only role and the regions to discover."));
    }catch(error){if(holder.isConnected)holder.replaceChildren(problem(error,()=>loadAccounts(holder)));}
  }
  function editAccount(holder,row){
    const defaults={regions:[],collectors:["ec2","network","rds","elb"],enabled:true,interval_hours:0,...row};
    const enabled=h("input",{type:"checkbox","aria-label":"Enable discovery"});enabled.checked=Boolean(defaults.enabled);
    const selections=Object.entries({ec2:"EC2 & EBS",network:"VPC & network",rds:"RDS",elb:"Load balancers",s3:"S3"}).map(([key,label])=>{
      const node=h("input",{type:"checkbox","aria-label":label});node.checked=defaults.collectors.includes(key);return {key,node,element:h("label",{class:"context-check"},node," "+label)};
    });
    const {form,fields,extras}=editableForm(row.id?"Edit linked account":"Link AWS account",[["name","Account name","text",true],["account_id","AWS account ID","text",true],["role_arn","Read-only role ARN","text",true],["external_id","External ID (leave blank to keep existing)","password"],["regions","AWS regions (comma separated)","text",true],["interval_hours","Discovery interval in hours (0 for manual)","number"]],defaults,"Save account",()=>loadAccounts(holder),async(metadata,key)=>{
      metadata.regions=parts(metadata.regions);metadata.collectors=selections.filter(v=>v.node.checked).map(v=>v.key);metadata.enabled=enabled.checked;metadata.interval_hours=Number(metadata.interval_hours);
      if(!/^\d{12}$/.test(metadata.account_id))throw new Error("Enter a 12-digit AWS account ID.");
      if(!metadata.regions.length)throw new Error("Choose at least one AWS region.");
      if(!metadata.collectors.length)throw new Error("Choose at least one configuration collector.");
      await context("/accounts"+(row.id?"/"+encodeURIComponent(row.id):""),{metadata,version:row.version||0,request_key:key});await loadAccounts(holder);U().toast("Linked account saved");
    });
    fields.account_id.pattern="[0-9]{12}";fields.account_id.inputMode="numeric";fields.account_id.readOnly=Boolean(row.id);fields.external_id.autocomplete="new-password";
    fields.interval_hours.min="0";fields.interval_hours.max="168";fields.interval_hours.step="1";
    extras.append(h("fieldset",{class:"context-collectors"},h("legend",{text:"Configuration collectors"}),...selections.map(v=>v.element)),h("label",{class:"context-check"},enabled," Enable discovery"),h("p",{class:"muted",text:"Use an existing role limited to the required read operations. External IDs are never displayed after saving. A value of 0 keeps discovery manual."}));holder.replaceChildren(form);
  }
  async function resourcesView(){
    const page=screen("Discovered resources","resources"),holder=h("div",{},loading("Loading observed configuration…"));page.append(h("p",{class:"context-intro",text:"Observed AWS configuration and relationships, with collection coverage. Missing, stale or failed observations do not establish compliance or inactivity."}),holder);await loadResources(holder);
  }
  async function loadResources(holder,selected="all"){
    holder.replaceChildren(loading("Loading observed configuration…"));
    try{
      const [inventory,linked]=await Promise.allSettled([context("/topology"+(selected==="all"?"":"?account="+encodeURIComponent(selected))),context("/accounts")]);
      if(inventory.status!=="fulfilled")throw inventory.reason;
      const data=inventory.value;if(!holder.isConnected)return;
      const registrations=linked.status==="fulfilled"?(linked.value.records||[]):(data.registrations||[]);
      const resources=data.resources||[],coverage=data.coverage||[],relationships=data.relationships||[];
      const accountIds=[...new Set([...registrations.map(r=>r.account_id),...resources.map(r=>r.account_id),...coverage.map(r=>r.account_id),...(selected==="all"?[]:[selected])])].filter(Boolean).sort();
      const account=selectField("Discovery account",[["all","All permitted accounts"],...accountIds.map(v=>[v,v])],selected),service=selectField("Discovered service",[["all","All services"],...[...new Set(resources.map(r=>r.service))].filter(Boolean).sort().map(v=>[v,v])],"all"),search=field("Search discovered resources","search");
      const coverageHolder=h("div",{class:"context-grid"}),resourceHolder=h("div",{class:"context-grid"}),count=h("p",{class:"muted",role:"status"});let limit=50;
      const more=button("Show more resources",()=>{limit+=50;paint();});
      const paint=()=>{
        const scoped=resources.filter(r=>(account.node.value==="all"||r.account_id===account.node.value)&&(service.node.value==="all"||r.service===service.node.value)&&[r.name,r.resource_id,r.arn,r.region,r.resource_type].join(" ").toLowerCase().includes(search.node.value.toLowerCase()));
        count.textContent=`Showing ${Math.min(scoped.length,limit)} of ${scoped.length} recorded resources in this view.`;more.hidden=scoped.length<=limit;
        resourceHolder.replaceChildren(...scoped.slice(0,limit).map(row=>{
          const related=relationships.filter(r=>r.source===(row.arn||row.id)||r.target===(row.arn||row.id));
          return h("article",{class:"context-card"},h("h3",{text:row.name||row.resource_id||row.arn||row.id}),h("p",{class:"context-resource-id",text:row.arn||row.id}),row.current_refresh_status?h("p",{class:"context-state",text:"Collection status: "+row.current_refresh_status.replaceAll("_"," ")}):null,facts([["Observed through account / region",[row.account_id,row.region].filter(Boolean).join(" · ")],...(row.owner_account_id&&row.owner_account_id!==row.account_id?[["Owner account",row.owner_account_id]]:[]),["Service / type",[row.service,row.resource_type].filter(Boolean).join(" · ")],["Observed",row.observed_at],["Source",[row.provenance?.source,row.provenance?.operation].filter(Boolean).join(" · ")]]),
            h("details",{class:"context-details"},h("summary",{text:"Configuration & tags"}),facts(Object.entries(row.facts||{})),Object.keys(row.tags||{}).length?h("div",{},h("h4",{text:"Tags"}),facts(Object.entries(row.tags))):h("p",{class:"muted",text:"No tags recorded."})),
            h("details",{class:"context-details"},h("summary",{text:`Observed relationships (${related.length})`}),related.length?h("ul",{class:"context-relationships"},...related.map(r=>h("li",{},h("strong",{text:r.kind}),h("p",{text:r.source+" → "+r.target}),r.unresolved||String(r.source).startsWith("aws-ref:")||String(r.target).startsWith("aws-ref:")?h("p",{class:"notice",text:"Unresolved resource reference. The related resource has not been identified by this observation."}):null,h("p",{class:"muted",text:[r.observed_at,r.provenance?.operation].filter(Boolean).join(" · ")})))):h("p",{class:"muted",text:"No relationship was established by the collected configuration. This does not establish that the resource has no dependencies."})));
        }));
        if(!scoped.length)resourceHolder.append(empty("No resources in this view","Run discovery for a linked account, then refresh this view. Check collection coverage before interpreting an empty result."));
        const rows=coverage.filter(r=>account.node.value==="all"||r.account_id===account.node.value);
        coverageHolder.replaceChildren(...rows.map(row=>h("article",{class:"context-card context-coverage",dataset:{status:row.status,freshness:row.freshness||"unknown"}},h("h3",{text:[row.account_id,row.region,row.collector].filter(Boolean).join(" · ")}),h("p",{class:"context-state",text:readable(row.status).replaceAll("_"," ")}),row.reason?h("p",{text:row.reason}):null,facts([["Freshness",row.freshness||"unknown"],["Evidence age",Number.isFinite(row.age_hours)?row.age_hours.toFixed(1)+" hours":null],["Last attempt",row.last_attempt_at],["Last successful observation",row.last_success_at]]),row.retained_previous?h("p",{class:"notice",text:"Showing previously collected evidence. This refresh did not replace it."}):null)));
        if(!rows.length)coverageHolder.append(h("p",{class:"muted",text:"No collection coverage recorded yet."}));
      };
      account.node.addEventListener("change",()=>loadResources(holder,account.node.value));
      for(const node of [service.node,search.node])node.addEventListener(node===search.node?"input":"change",()=>{limit=50;paint();});
      const runs=(data.last_runs||[]).map(row=>h("li",{text:[row.account_id,readable(row.status).replaceAll("_"," "),row.started_at,row.finished_at].filter(Boolean).join(" · ")}));
      const limits=data.truncation||{},limitText=[Number.isFinite(limits.resource_limit)?limits.resource_limit+" resources":null,Number.isFinite(limits.relationship_limit)?limits.relationship_limit+" relationships":null].filter(Boolean).join(" and ");
      const truncatedText="Discovery results are truncated. Counts and relationships shown are partial. "+(selected==="all"?"Select an account to load its scope. ":"This account exceeds the response limit. ")+"Review collector coverage before drawing conclusions."+(limitText?" Response limits: "+limitText+".":"");
      holder.replaceChildren(...(data.truncated?[h("p",{class:"notice",role:"status",text:truncatedText})]:[]),h("div",{class:"wf-toolbar context-filterbar"},account.element,service.element,search.element,button("Refresh discovery results",()=>loadResources(holder,selected))),section("Collection coverage",coverageHolder),section("Observed resources",count,resourceHolder,more),h("details",{class:"context-details"},h("summary",{text:"Recent discovery runs"}),runs.length?h("ul",{},...runs):h("p",{class:"muted",text:"No discovery runs recorded."})));paint();
    }catch(error){if(holder.isConnected)holder.replaceChildren(problem(error,()=>loadResources(holder,selected)));}
  }
  async function diagrams() {
    const page=screen("Architecture library");
    try {
      const data=await get("");
      if(!page.isConnected||U().state.view!=="workflow")return;
      const category=h("select",{"aria-label":"Architecture category"},h("option",{value:"all",text:"All diagrams"}),...Object.entries(categories).map(([value,text])=>h("option",{value,text})));
      const search=field("Search architecture","search"), archived=h("input",{type:"checkbox","aria-label":"Include archived diagrams"}),holder=h("div",{class:"architecture-grid"}),count=h("p",{class:"context-result-count",role:"status"});
      const paint=()=>{
        const rows=data.records.filter(r=>(archived.checked||!r.archived)&&(category.value==="all"||r.category===category.value)&&[r.title,r.product,r.owner,...r.account_ids].join(" ").toLowerCase().includes(search.node.value.toLowerCase()));
        count.textContent=rows.length+" diagram"+(rows.length===1?"":"s")+" in this view";
        holder.replaceChildren(...rows.map(r=>h("article",{class:"panel context-diagram-card"},h("div",{class:"context-card-heading"},h("p",{class:"wf-eyebrow",text:categories[r.category]}),badge(r.archived?"Archived":r.review_status==="needs_review"?"Review due":"Reviewed",r.archived?"neutral":r.review_status==="needs_review"?"warning":"active")),
          h("h2",{},button(r.title,()=>show(r.id),"wf-link")),h("p",{class:"context-diagram-product",text:r.product||"Shared architecture"}),
          facts([["Owner",r.owner],["Scope",r.account_ids.length+" account"+(r.account_ids.length===1?"":"s")]]),
          h("div",{class:"context-card-footer"},h("span",{text:"Reviewed "+r.reviewed_on}),h("span",{text:"Revision "+r.version})))));
        if(!rows.length)holder.append(h("div",{class:"wf-empty"},h("h2",{text:"No diagrams in this view"}),h("p",{text:"Add a product diagram, shared network or organization overview. Match its scope to the accounts and resources it describes."})));
      };
      search.node.addEventListener("input",paint);category.addEventListener("change",paint);archived.addEventListener("change",paint);
      page.append(h("div",{class:"wf-toolbar context-filterbar"},search.element,h("label",{class:"wf-field"},h("span",{text:"Category"}),category),h("label",{class:"context-check"},archived," Include archived"),data.can_edit?button("Add architecture",()=>edit(),"btn context-primary"):null),count,holder);paint();
    } catch(e){page.append(h("p",{class:"notice error",role:"alert",text:e.message}));}
  }
  async function show(id) {
    const page=screen("Architecture reference");
    try {
      const {record:r,history,can_edit}=await get("/"+encodeURIComponent(id));
      page.append(h("div",{class:"wf-buttons"},button("Back to library",open),can_edit?button("Edit architecture",()=>edit(r)):null),
        h("section",{class:"panel context-section context-reference"},h("div",{class:"context-card-heading"},h("p",{class:"wf-eyebrow",text:categories[r.category]}),badge(r.archived?"Archived":r.review_status==="needs_review"?"Review due":"Reviewed",r.archived?"neutral":r.review_status==="needs_review"?"warning":"active")),h("h2",{text:r.title}),
          facts([["Product",r.product||"Shared"],["Owner",r.owner],["Accounts",r.account_ids.join(", ")],["Team",r.team||"Account-wide"],["Services",r.services.join(", ")||"All services in scope"],["Resources",r.resource_ids.join(", ")||"All resources in scope"]]),
          h("p",{class:"context-review-note",text:`Last reviewed ${r.reviewed_on}; review every ${r.review_after_days} days.`}),h("p",{class:"architecture-notes",text:r.notes||"No additional context recorded."}),
          r.url?h("a",{href:r.url,target:"_blank",rel:"noopener noreferrer",text:"Open linked architecture document"}):null));
      if(r.attachment){
        const url="/api/workflow/architecture/"+r.id+"/file";
        page.append(h("section",{class:"panel context-section context-preview"},h("div",{class:"context-card-heading"},h("h2",{text:r.attachment.name}),h("a",{href:url,download:r.attachment.name,text:"Download diagram"})),r.attachment.mime.startsWith("image/")?h("div",{class:"context-preview-canvas"},h("img",{class:"architecture-image",src:url,alt:r.title})):h("p",{text:"PDF reference · download to inspect the diagram."})));
      }
      const interpretation=h("div",{class:"context-interpretation"});page.append(interpretation);loadInterpretation(interpretation,r);
      page.append(h("details",{class:"triage-history"},h("summary",{text:"Version history"}),h("ul",{},history.map(v=>h("li",{text:`Revision ${v.version} · ${v.actor} · ${v.created_at}`})))));
    } catch(e){page.append(h("p",{class:"notice error",role:"alert",text:e.message}));}
  }
  const architecturePost=(id,path,body)=>U().api("/api/workflow/architecture/"+encodeURIComponent(id)+path,{method:"POST",body});
  function sourceCitation(diagram,record,item){
    const page=Number(item.page),label="Source page "+(Number.isInteger(page)&&page>0?page:"unavailable");
    return h("div",{class:"interpretation-citation"},item.evidence_text?h("p",{text:item.evidence_text}):null,
      diagram.attachment&&!record.stale&&Number.isInteger(page)&&page>0?h("a",{href:"/api/workflow/architecture/"+encodeURIComponent(diagram.id)+"/file#page="+page,target:"_blank",rel:"noopener noreferrer",text:label+" · open original"}):h("span",{text:label+" · diagram revision "+record.diagram_version}));
  }
  function extractionView(diagram,record){
    const draft=record.extraction||{},accepted=record.status==="accepted"&&!record.stale,names=new Map((draft.nodes||[]).map(n=>[n.id,n.label]));
    return h("div",{class:"interpretation-evidence"},h("h3",{text:"Summary"}),h("p",{class:"architecture-notes",text:draft.summary||"No summary available."}),
      h("details",{class:"context-details",open:true},h("summary",{text:(accepted?"Reviewed":"Inferred")+" components ("+(draft.nodes||[]).length+")"}),
        h("div",{class:"context-grid"},...(draft.nodes||[]).map(node=>h("article",{class:"context-card"},h("h4",{text:node.label}),facts([["AWS service",node.service],["Account shown",node.account_id],["Region shown",node.region],["Resource identifier shown",node.resource_id]]),sourceCitation(diagram,record,node))))),
      h("details",{class:"context-details"},h("summary",{text:(accepted?"Reviewed":"Inferred")+" connections ("+(draft.edges||[]).length+")"}),
        h("ul",{class:"interpretation-connections"},...(draft.edges||[]).map(edge=>h("li",{},h("strong",{text:(names.get(edge.source)||edge.source)+" → "+(names.get(edge.target)||edge.target)}),h("p",{text:edge.relationship}),sourceCitation(diagram,record,edge))))),
      h("h3",{text:"Uncertainties"}),(draft.uncertainties||[]).length?h("ul",{},...draft.uncertainties.map(text=>h("li",{text}))):h("p",{class:"muted",text:"No uncertainties were recorded. Confirm the interpretation against the source document."}));
  }
  async function loadInterpretation(holder,diagram){
    holder.replaceChildren(section("Diagram interpretation",loading("Loading interpretation status…")));
    try{
      const data=await get("/"+encodeURIComponent(diagram.id)+"/interpretation");if(!holder.isConnected)return;
      const record=data.record,status=record?.effective_status||record?.status||(data.configured?"not_interpreted":"off");
      const labels={off:"Interpretation unavailable",not_interpreted:"Not interpreted",queued:"Interpretation queued",running:"Interpreting diagram",draft:"Review needed",accepted:"Reviewed interpretation",rejected:"Interpretation rejected",failed:"Interpretation failed",stale:"Interpretation is stale"};
      const feedback=h("p",{class:"notice error",role:"alert",hidden:true}),controls=h("div",{class:"wf-buttons"});let lastFingerprint="",requestKey="";
      const send=async(path,body)=>{
        feedback.hidden=true;const next=JSON.stringify({path,body});if(next!==lastFingerprint){lastFingerprint=next;requestKey=crypto.randomUUID();}
        try{await architecturePost(diagram.id,path,{...body,request_key:requestKey});await loadInterpretation(holder,diagram);return true;}
        catch(error){feedback.textContent=error.message;feedback.hidden=false;return false;}
      };
      if(data.can_interpret&&!['queued','running'].includes(status))controls.append(button(record?"Interpret again":"Interpret diagram",()=>send("/interpret",{version:diagram.version}),"btn context-primary"));
      controls.append(button("Refresh interpretation",()=>show(diagram.id)));
      const panel=section("Diagram interpretation",h("p",{class:"interpretation-state",dataset:{status},role:"status",text:labels[status]||readable(status)}),
        h("p",{text:record?.reason||data.reason||"Model interpretations require human review before they become product context."}),
        h("p",{class:"muted",text:"This describes the uploaded document. Even after review, components and connections are documented architecture, not observed AWS resources or traffic."}),controls,feedback);
      if(!data.configured&&record)panel.append(h("p",{class:"notice",text:data.reason||"Automatic interpretation is not configured for this installation. Existing interpretations remain available for review."}));
      if(record?.extraction){
        if(record.stale)panel.append(h("p",{class:"notice",text:"The diagram or product changed after this interpretation. Review a new interpretation before using it as current context. Source citations below refer to the earlier revision."}));
        panel.append(extractionView(diagram,record),facts([["Diagram revision",record.diagram_version],["Reviewed by",record.reviewed_by],["Reviewed at",record.reviewed_at]]));
        if(data.can_review&&!record.stale&&record.status==="draft"){
          const note=field("Interpretation review note (optional)","textarea");
          const review=(decision,extraction)=>send("/interpretation/review",{interpretation_id:record.id,version:record.version,decision,reason:note.node.value.trim(),...(extraction?{extraction}:{})});
          panel.append(note.element,h("div",{class:"wf-buttons interpretation-review-actions"},
            button("Edit interpretation",()=>editInterpretation(holder,diagram,data)),
            button("Accept reviewed interpretation",()=>review("accept"),"btn context-primary"),button("Reject interpretation",()=>review("reject"))));
        }
      }
      if((data.history||[]).length)panel.append(h("details",{class:"context-details interpretation-history"},h("summary",{text:"Interpretation history"}),h("ul",{},...data.history.map(r=>h("li",{text:`Interpretation revision ${r.version} · ${r.effective_status||r.status} · ${r.reviewed_at||r.created_at||"Date unavailable"}`})))));
      holder.replaceChildren(panel);
    }catch(error){if(holder.isConnected)holder.replaceChildren(section("Diagram interpretation",problem(error,()=>loadInterpretation(holder,diagram))));}
  }
  function editInterpretation(holder,diagram,data){
    const record=data.record,draft=JSON.parse(JSON.stringify(record.extraction)),form=h("form",{class:"panel context-section interpretation-editor"}),feedback=h("p",{class:"notice error",role:"alert",hidden:true});
    const summary=field("Interpretation summary","textarea",draft.summary),uncertainties=field("Uncertainties (one per line)","textarea",(draft.uncertainties||[]).join("\n")),note=field("Interpretation review note (optional)","textarea");summary.node.required=true;summary.node.maxLength=3000;
    const nodes=h("div",{class:"interpretation-editor-list"}),edges=h("div",{class:"interpretation-editor-list"});
    const control=(label,type,value,change,required=false)=>{
      const input=field(label,type,value);input.node.required=required;
      if(type==="number"){input.node.min="1";input.node.step="1";}else input.node.maxLength=type==="textarea"?2000:500;
      input.node.addEventListener("input",()=>change(type==="number"?Number(input.node.value):input.node.value));return input.element;
    };
    const paint=()=>{
      nodes.replaceChildren(...draft.nodes.map((node,index)=>h("fieldset",{class:"interpretation-editor-row"},h("legend",{text:"Component "+(index+1)}),h("div",{class:"wf-form"},
        ...[["label","name","text",true],["service","AWS service","text"],["account_id","account shown","text"],["region","region shown","text"],["resource_id","resource identifier shown","text"],["page","source page","number",true],["evidence_text","source evidence","textarea",true]].map(([key,label,type,required])=>control("Component "+(index+1)+" "+label,type,node[key],value=>{node[key]=value;},required))),
        button("Remove component "+(index+1),()=>{if(draft.edges.some(e=>e.source===node.id||e.target===node.id)){feedback.textContent="Remove this component's connections before removing the component.";feedback.hidden=false;return;}draft.nodes.splice(index,1);paint();}))));
      edges.replaceChildren(...draft.edges.map((edge,index)=>{
        const options=[["","Choose a component"],...draft.nodes.map(n=>[n.id,n.label||"Unnamed component"])],source=selectField("Connection "+(index+1)+" from",options,edge.source),target=selectField("Connection "+(index+1)+" to",options,edge.target);
        source.node.required=true;target.node.required=true;source.node.addEventListener("change",()=>{edge.source=source.node.value;});target.node.addEventListener("change",()=>{edge.target=target.node.value;});
        return h("fieldset",{class:"interpretation-editor-row"},h("legend",{text:"Connection "+(index+1)}),h("div",{class:"wf-form"},source.element,target.element,
          control("Connection "+(index+1)+" relationship","text",edge.relationship,value=>{edge.relationship=value;},true),control("Connection "+(index+1)+" source page","number",edge.page,value=>{edge.page=value;},true),control("Connection "+(index+1)+" source evidence","textarea",edge.evidence_text,value=>{edge.evidence_text=value;},true)),button("Remove connection "+(index+1),()=>{draft.edges.splice(index,1);paint();}));
      }));
    };
    const submit=h("button",{type:"submit",class:"btn context-primary",text:"Accept reviewed interpretation"});let previous="",requestKey="";
    form.append(h("h2",{text:"Review interpretation"}),h("p",{text:"Correct the draft against the source diagram. Leave identifiers blank when the document does not establish them. Accepting saves the complete edited interpretation as reviewed document context."}),summary.element,h("h3",{text:"Components"}),nodes,
      button("Add component",()=>{if(draft.nodes.length>=40)throw new Error("An interpretation supports up to 40 components.");draft.nodes.push({id:"node-"+crypto.randomUUID().slice(0,8),label:"",service:"",account_id:"",region:"",resource_id:"",evidence_text:"",page:1});paint();}),
      h("h3",{text:"Connections"}),edges,button("Add connection",()=>{if(draft.edges.length>=80)throw new Error("An interpretation supports up to 80 connections.");draft.edges.push({source:"",target:"",relationship:"",evidence_text:"",page:1});paint();}),uncertainties.element,note.element,feedback,h("div",{class:"wf-buttons"},submit,button("Cancel review edits",()=>loadInterpretation(holder,diagram))));
    form.addEventListener("submit",async event=>{
      event.preventDefault();if(!form.reportValidity())return;submit.disabled=true;feedback.hidden=true;
      try{
        draft.summary=summary.node.value.trim();draft.uncertainties=uncertainties.node.value.split("\n").map(v=>v.trim()).filter(Boolean);
        if(draft.uncertainties.length>20)throw new Error("Keep up to 20 uncertainty notes.");
        const body={interpretation_id:record.id,version:record.version,decision:"accept",extraction:draft,reason:note.node.value.trim()},fingerprint=JSON.stringify(body);
        if(fingerprint!==previous){previous=fingerprint;requestKey=crypto.randomUUID();}
        await architecturePost(diagram.id,"/interpretation/review",{...body,request_key:requestKey});await loadInterpretation(holder,diagram);U().toast("Reviewed interpretation accepted");
      }catch(error){feedback.textContent=error.message;feedback.hidden=false;}finally{submit.disabled=false;}
    });
    holder.replaceChildren(form);paint();
  }
  async function encodeFile(file) {
    if(file.size>5*1024*1024)throw new Error("Diagrams must be at most 5 MiB.");
    const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(",")[1]);reader.onerror=()=>reject(new Error("Could not read the diagram."));reader.readAsDataURL(file);});
    return {name:file.name,mime:file.type,data};
  }
  async function edit(row={}) {
    const page=screen(row.id?"Edit architecture":"Add architecture");
    const form=h("form",{class:"panel context-section context-form context-diagram-form"}),grid=h("div",{class:"wf-form"});
    const fields={};
    for(const [key,title,type,value] of [
      ["title","Diagram title","text",row.title||""],["product","Product / application","text",row.product||""],
      ["owner","Architecture owner","text",row.owner||""],["team","Team scope (optional)","text",row.team||""],
      ["account_ids","AWS account IDs (comma separated)","text",(row.account_ids||[]).join(", ")],
      ["services","Services (optional, comma separated)","text",(row.services||[]).join(", ")],
      ["resource_ids","Resource IDs (optional, comma separated)","text",(row.resource_ids||[]).join(", ")],
      ["url","Architecture document URL (HTTPS)","url",row.url||""],
      ["reviewed_on","Last reviewed","date",row.reviewed_on||new Date().toISOString().slice(0,10)],
      ["review_after_days","Review interval (days)","number",row.review_after_days||90],
      ["notes","Dependencies, traffic paths and constraints","textarea",row.notes||""]]){
      const groups={title:"Reference details",account_ids:"Account & resource scope",url:"Source & review schedule",notes:"Architecture context"};
      if(groups[key])grid.append(h("h3",{class:"context-form-divider",text:groups[key]}));
      const f=field(title,type,value);fields[key]=f.node;grid.append(f.element);
    }
    for(const key of ["title","owner","account_ids","reviewed_on","review_after_days"])fields[key].required=true;
    fields.review_after_days.min="1";fields.review_after_days.max="365";fields.notes.maxLength=4000;
    const product=selectField("Linked product (optional)",[["","No linked product"]],"");
    product.node.disabled=true;
    const productHint=h("p",{class:"muted",text:"Loading products…"});
    const category=h("select",{"aria-label":"Diagram type"},...Object.entries(categories).map(([value,text])=>h("option",{value,text})));category.value=row.category||"product";
    const upload=field("Upload diagram (PNG, JPEG, WebP or PDF; 5 MiB)","file");upload.node.accept="image/png,image/jpeg,image/webp,application/pdf";
    const archive=h("input",{type:"checkbox","aria-label":"Archive diagram"});archive.checked=Boolean(row.archived);
    const remove=h("input",{type:"checkbox","aria-label":"Remove uploaded diagram"});
    const save=h("button",{type:"submit",class:"btn context-primary",text:"Save architecture"}),feedback=h("p",{class:"notice error",role:"alert",hidden:true});
    upload.element.classList.add("context-upload");
    form.append(h("div",{class:"wf-form"},h("label",{class:"wf-field"},h("span",{text:"Diagram type"}),category),product.element),productHint,grid,upload.element,
      h("p",{class:"muted",text:"Upload a diagram, provide a document link, or both. Access requires permission for every account listed. When interpretation is configured, uploads linked to an active product are queued for a draft that needs your review. External document links are not fetched."}),
      row.attachment?h("label",{class:"context-check"},remove," Remove uploaded diagram (keep a document link)"):null,
      h("label",{class:"context-check"},archive," Archive diagram"),feedback,h("div",{class:"wf-buttons context-form-actions"},save,button("Cancel",open)));
    form.addEventListener("submit",async event=>{
      event.preventDefault();if(!form.reportValidity())return;save.disabled=true;feedback.hidden=true;
      try {
        const metadata=Object.fromEntries(Object.entries(fields).map(([key,node])=>[key,node.value]));
        Object.assign(metadata,{category:category.value,archived:archive.checked,review_after_days:Number(fields.review_after_days.value)});
        if(!product.node.disabled)metadata.product_id=product.node.value;else if(row.product_id)metadata.product_id=row.product_id;
        for(const key of ["account_ids","services","resource_ids"])metadata[key]=parts(metadata[key]);
        const body={metadata,version:row.version||0,request_key:crypto.randomUUID()};
        if(upload.node.files[0])body.attachment=await encodeFile(upload.node.files[0]);else if(remove.checked)body.attachment=null;
        const saved=await U().api("/api/workflow/architecture"+(row.id?"/"+row.id:""),{method:"POST",body});
        await show(saved.id);U().toast("Architecture saved");
      } catch(e){feedback.textContent=e.message;feedback.hidden=false;}finally{save.disabled=false;}
    });
    page.append(form);
    try{
      const data=await context("/products");if(!page.isConnected)return;
      const rows=(data.records||[]).filter(r=>!r.archived||r.id===row.product_id);
      product.node.replaceChildren(h("option",{value:"",text:"No linked product"}),...rows.map(r=>h("option",{value:r.id,text:r.name+(r.archived?" (archived)":"")})));
      if(row.product_id&&!rows.some(r=>r.id===row.product_id))product.node.append(h("option",{value:row.product_id,text:"Existing linked product (unavailable)"}));
      product.node.value=row.product_id||"";product.node.disabled=false;productHint.textContent="Link a saved product or keep the free-text product label below. A linked diagram must use the product's team and a subset of its AWS accounts.";
      product.node.addEventListener("change",()=>{const selected=rows.find(r=>r.id===product.node.value);if(selected)fields.product.value=selected.name;});
    }catch(error){productHint.textContent="Product linking is unavailable. You can still save the diagram and its product label.";}
  }
  function setup(){const nav=document.getElementById("architectureNav");nav.hidden=!(U().state.status?.workflow_enabled&&U().state.status.workflow_stages?.includes("architecture"));if(!setup.done){nav.addEventListener("click",open);setup.done=true;}}
  window.CostLensArchitecture={setup,open,show};
})();
