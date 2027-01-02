/* Presentational navigation icons and accessible behavior for the mobile drawer. */
(function () {
  "use strict";
  const paths = {
    chat: "M4 19V5M4 19h16M8 15v-4m4 4V7m4 8v-6m4 6V4",
    virtual: "M3 12V4h8l10 10-7 7L3 12zM7.5 8h.01",
    kpis: "M4 15a8 8 0 1 1 16 0M12 15l4-5M4 19h16",
    commitments: "M7 3h10v18l-5-3-5 3zM10 8h4M10 12h4",
    optimize: "M4 16l5-5 4 3 7-9M15 5h5v5M4 21h16",
    govern: "M12 3l8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3zM8 12l3 3 5-6",
    actions: "M9 5H5v16h14V5h-4M9 3h6v4H9zM8 12l2 2 5-4M8 18h8",
    anomalies: "M3 12h4l3-7 4 14 3-7h4",
    budgets: "M4 7h16v13H4zM4 7V4h12v3M16 12h4v4h-4z",
    architecture: "M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4",
    conversations: "M4 4h16v12H9l-5 4V4zM8 8h8M8 12h5",
    reports: "M5 3h10l4 4v14H5zM15 3v5h4M9 12h6M9 16h6",
    memory: "M8 4H6v4H3v3h3v3H3v3h3v3h4M16 4h2v4h3v3h-3v3h3v3h-3v3h-4M10 3v18M14 3v18",
    runs: "M9 3h6M12 3v4M18 7l2-2M12 10v4l3 2M20 14a8 8 0 1 1-16 0 8 8 0 0 1 16 0",
    dashboards: "M3 3h7v8H3zM14 3h7v5h-7zM3 15h7v6H3zM14 12h7v9h-7z",
    data: "M20 6c0 2-4 3-8 3S4 8 4 6s4-3 8-3 8 1 8 3zM4 6v6c0 2 4 3 8 3s8-1 8-3V6M4 12v6c0 2 4 3 8 3s8-1 8-3v-6",
    azure: "M7 18h10a4 4 0 0 0 .5-8A6 6 0 0 0 6 9.5 4.3 4.3 0 0 0 7 18z",
    onboarding: "M8 14H7a4 4 0 0 1 0-8 6 6 0 0 1 11 2 3 3 0 0 1 0 6h-2M12 11v10M8 17l4 4 4-4",
    users: "M16 20v-1a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v1M9.5 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM21 20v-1a4 4 0 0 0-3-3.9M15.5 4.2a3.5 3.5 0 0 1 0 6.6"
  };
  const nav = document.querySelector(".sidebar") || document.querySelector(".nav");  // both workspaces' menus
  nav.querySelectorAll(".nav-item").forEach(button => {
    const key = button.dataset.view || (button.id === "architectureNav" ? "architecture" : button.id === "usersNav" ? "users" : "onboarding");
    if (!paths[key]) return;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [key, value] of Object.entries({ viewBox: "0 0 24 24", class: "nav-icon", "aria-hidden": "true", fill: "none", stroke: "currentColor", "stroke-width": "1.6", "stroke-linecap": "round", "stroke-linejoin": "round" })) svg.setAttribute(key, value);
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", paths[key]); svg.append(path);
    button.querySelector(".dot")?.remove();
    button.prepend(svg);
  });
  function currentNavigation() {
    nav.querySelectorAll(".nav-item").forEach(button => {
      if (button.classList.contains("active")) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
  }
  currentNavigation();
  new MutationObserver(currentNavigation).observe(nav, { subtree: true, attributes: true, attributeFilter: ["class"] });

  const app = document.getElementById("app"), sidebar = document.getElementById("sidebar");
  const menu = document.getElementById("menuBtn"), main = document.querySelector("main");
  const mobile = window.matchMedia("(max-width: 900px)");
  let wasOpen = false;
  function drawerState() {
    const open = mobile.matches && app.classList.contains("nav-open");
    menu.setAttribute("aria-expanded", String(open));
    menu.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
    sidebar.inert = mobile.matches && !open;
    if (sidebar.inert) sidebar.setAttribute("aria-hidden", "true");
    else sidebar.removeAttribute("aria-hidden");
    if (open && !wasOpen) (nav.querySelector(".nav-item.active") || document.getElementById("newChat")).focus();
    if (!open && wasOpen && sidebar.contains(document.activeElement)) main.focus({ preventScroll: true });
    wasOpen = open;
  }
  drawerState();
  new MutationObserver(drawerState).observe(app, { attributes: true, attributeFilter: ["class"] });
  mobile.addEventListener("change", drawerState);
  document.addEventListener("keydown", event => {
    if (!mobile.matches || !app.classList.contains("nav-open")) return;
    if (event.key === "Escape") {
      event.preventDefault(); app.classList.remove("nav-open"); menu.focus(); return;
    }
    if (event.key !== "Tab") return;
    const focusable = [...sidebar.querySelectorAll("button, a[href], [tabindex='0']")]
      .filter(node => !node.disabled && node.getClientRects().length && !node.closest("[hidden]"));
    const first = focusable[0], last = focusable.at(-1);
    if (!first) return;
    if (event.shiftKey && (document.activeElement === first || !sidebar.contains(document.activeElement))) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || !sidebar.contains(document.activeElement))) {
      event.preventDefault(); first.focus();
    }
  });
})();
