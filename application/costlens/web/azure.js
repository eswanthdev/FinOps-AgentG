/* The Azure workspace. Kept apart from every AWS page: nothing here reads or shows AWS data.
   Azure modules are added here as they are built. */
(() => {
  "use strict";
  const U = () => window.CostLensUI;
  const el = (tag, attrs, ...kids) => U().h(tag, attrs, ...kids);

  function render() {
    const page = document.getElementById("azurePage");
    page.replaceChildren(
      el("div", { class: "page-head" }, el("h2", { text: "Azure" })),
      el("div", { class: "azure-empty" },
        el("p", { class: "azure-state", text: "Not connected yet" }),
        el("p", { text: "Azure costs will show here once an Azure cost export is connected. AWS figures are never mixed in." }),
        el("div", { class: "azure-actions" },
          el("button", { class: "btn", type: "button", text: "Back to AWS", onclick: () => window.CostLensCloud.set("aws") }),
          el("button", { class: "btn-ghost", type: "button", text: "How Azure will connect", onclick: () => U().how("How Azure will connect",
            "An Azure Cost Management export, in the FOCUS format, written daily to a storage account.",
            "Read-only access for CostLens to that storage account.",
            "Azure data is stored and shown separately from AWS data.") }))));
  }
  window.CostLensAzure = { render };
})();
