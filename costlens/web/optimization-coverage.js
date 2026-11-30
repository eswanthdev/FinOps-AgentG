/* Reviewed check coverage and real AWS proposals, separate from measured savings. */
(function () {
  "use strict";
  const U = () => window.CostLensUI;
  const h = (...args) => U().h(...args);
  const labels = {evidence: "Configuration check", review: "Architecture review", native: "AWS recommendations", commitments: "Commitments", governance: "Governance",
    evaluated: "Evaluated", needs_evidence: "Needs evidence", no_inventory: "No inventory", opportunity: "Review opportunity", provider_recommendation: "AWS proposal"};
  const text = value => labels[value] || String(value || "Unknown").replaceAll("_", " ");
  const amount = value => value == null ? "Not estimated" : new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"}).format(Number(value) / 1e9);
  function button(label, fn) { const b=h("button",{class:"btn",type:"button",text:label}); b.addEventListener("click",async()=>{b.disabled=true;try{await fn();}catch(e){U().toast(e.message);}finally{b.disabled=false;}});return b; }
  function picker(label, values) { return h("label",{class:"ctl"},h("span",{text:label}),h("select",{"aria-label":label},values.map(v=>h("option",{value:v,text:v})))); }
  function finding(row, writable) {
    const facts=row.evidence || row.source_claims || {};
    return h("details",{class:"opt-check", "data-coverage-finding":row.id},
      h("summary",{},h("strong",{text:row.title}),h("span",{class:"muted",text:` ${row.account_id} · ${row.region || "Global"} · ${row.synthetic ? "Synthetic evidence" : text(row.state)}`})),
      h("p",{text:row.action_plan || row.reason || "Review the provider evidence before planning a change."}),
      h("p",{class:"muted",text:`Source: ${row.source || row.source_kind || "Registered export"} · Observed: ${row.observed_at || "Unavailable"}`}),
      row.source_claim_nanos != null ? h("p",{text:`AWS monthly estimate: ${amount(row.source_claim_nanos)}. Unverified and excluded from counted savings.`}) : h("p",{class:"muted",text:"Savings not estimated. Configuration alone does not establish a financial benefit."}),
      row.blockers?.length ? h("p",{class:"notice",text:row.blockers.join(" ")}) : null,
      h("details",{},h("summary",{text:"Supporting evidence"}),h("pre",{class:"opt-check-evidence",text:JSON.stringify(facts,null,2)})),
      row.documentation?h("a",{href:row.documentation,target:"_blank",rel:"noopener noreferrer",text:"AWS documentation"}):null,
      window.CostLensTriage?.entry("optimization",row.id),
      writable?button("Create action",async()=>{await U().api("/api/workflow/actions",{method:"POST",body:{source:"optimization",finding_id:row.id,request_key:crypto.randomUUID()}});U().toast("Action saved in the work queue.");}):null);
  }
  async function render(container, service) {
    container.replaceChildren(h("p",{class:"muted",text:"Loading service checks and AWS proposals…"}));
    try {
      const result=await U().api("/api/workflow/optimization?service="+encodeURIComponent(service));
      if(!container.isConnected)return;
      const name=service==="all"?"All services":result.services.find(s=>s.key===result.service)?.label || service;
      const config=picker("Recommendation account",result.accounts), region=picker("Recommendation region",result.regions);
      const refresh=button("Refresh AWS recommendations",async()=>{
        const response=await U().api("/api/workflow/optimization/refresh",{method:"POST",body:{account:config.querySelector("select").value,region:region.querySelector("select").value,request_key:crypto.randomUUID()}});
        U().toast(response.refresh_status==="ok"?"AWS recommendation snapshot refreshed.":response.refresh_error || "Refresh incomplete. Previous evidence retained.");
        await render(container,service);
      });
      refresh.disabled=!result.can_refresh || !result.accounts.length || !result.regions.length;
      const checks=h("details",{class:"calc panel"},h("summary",{text:`Checks and evidence coverage · ${result.checks.length}`}),
        h("div",{class:"calc-body"},h("p",{class:"muted",text:`Reviewed against AWS documentation on ${result.reviewed_on}. Review items are guidance, not detected resource findings.`}),
          result.checks.map(c=>h("details",{class:"opt-check","data-check":c.id},
            h("summary",{},h("strong",{text:c.title}),h("span",{class:"muted",text:` · ${text(c.state)}`})),
            h("p",{text:c.guidance}),h("p",{class:"muted",text:c.mode==="evidence"?`${c.resources} resources · ${c.evaluated} evaluated · ${c.opportunities} flagged for review · ${c.needs_evidence} need evidence`:text(c.mode)}),
            c.requires.length?h("p",{class:"muted",text:"Required evidence: "+c.requires.map(text).join(", ")}):null,
            c.missing.length?h("p",{class:"notice",text:"Missing: "+c.missing.map(text).join(", ")}):null,
            c.evidence_issues.length?h("p",{class:"notice",text:c.evidence_issues.join(" ")}):null,
            h("a",{href:c.documentation,target:"_blank",rel:"noopener noreferrer",text:"AWS documentation"})))));
      const rows=[...result.findings,...result.provider_findings];
      container.replaceChildren(h("div",{class:"card"},
        h("div",{class:"card-head"},h("div",{},h("h3",{text:`${name} recommendations`}),h("p",{class:"muted",text:"Configuration checks and provider proposals. Estimates require billing validation; engineers implement changes."}))),
        h("div",{class:"opt-coverage-body"},
          h("div",{class:"opt-refresh"},config,region,refresh),
          !result.accounts.length?h("p",{class:"muted",text:"Register AWS collector accounts and regions to refresh live recommendations. Existing evidence checks remain available."}):null,
          h("p",{class:"muted",text:"Refresh uses Cost Optimization Hub for the selected account and region. Enrollment and AWS-supported resource types apply."}),
          result.sources.map(s=>h("p",{class:s.refresh_status==="ok"?"muted":"notice",text:`AWS ${s.account_id} · ${s.region} · ${s.collected_at || "No complete snapshot"} · ${s.refresh_error || text(s.refresh_status)}`})),
          rows.length?rows.map(r=>finding(r,result.access.role!=="viewer")):h("p",{text:"No additional resource recommendations in the available evidence. This does not establish that the service has no savings opportunities."}),checks)));
    } catch(e) { container.replaceChildren(h("p",{class:"notice error",text:"Service coverage is unavailable: "+e.message})); }
  }
  window.CostLensOptimizationCoverage={render};
})();
