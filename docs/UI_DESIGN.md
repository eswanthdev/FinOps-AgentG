# CostLens visual refresh

Implemented locally on `feature/investigator-agent`, 30 November 2026. This
document records local verification, not a hosted deployment.

## Design

The application uses a dark teal navigation rail, a light cool-gray canvas,
white content surfaces, consistent system typography and restrained teal accents.
The system's dark appearance is also supported. Financial values retain their
existing formatting and evidence labels.

- Shared spacing, cards, tables, controls, status labels and focus states cover
  Visualize, Optimize, Govern, Actions, budgets, anomalies and workspace screens.
- Visualize has a clearer starting point and a consistent query composer.
- Optimize leads with its savings overview, then service selection and evidence.
  The assistant follows recommendations. Estimated and realised values remain separate.
- Govern groups its overview, policy authoring, filters and resource results.
- Architecture has company/product cards, a diagram library, grouped forms,
  interpretation review panels, memory states and discovery coverage.
- Related workspace views appear below page headings; the conversation has its
  own compact secondary navigation.
- Mobile navigation includes hidden-drawer focus isolation, trapped Tab navigation,
  Escape dismissal, focus restoration and current-page indication. A skip link
  supports keyboard users on desktop. Reduced-motion preferences are respected.

## Implementation boundaries

`costlens/web/design.css` supplies shared tokens and layout refinements, loaded
after the existing base and context styles. `module-design.css` contains scoped
Optimize/Govern refinements. `context.css` owns Architecture components.
`shell.js` supplies fixed SVG navigation icons and drawer accessibility behavior;
it does not make requests or change application data.

The three new assets are explicitly listed in the server's static-file allowlist.
The Content Security Policy is unchanged. No external fonts, icon libraries,
runtime dependencies, AWS resources or business calculations were introduced.
Existing authorization, review decisions, API submissions and financial grounding
remain in their original application services.

## Verification

Local checks completed on 30 November 2026:

- Eight existing regressions passed: static asset/CSP delivery, cost explorer
  controls, optimization evidence, guardrail review, budget creation, Action
  assignment/review, diagram interpretation review and company/product linking.
- Four simulated-cloud regressions passed: native anomaly setup, AWS budget
  management/forecasting, advanced budget settings and commitment report filters.
  These tests use fake AWS clients and perform no live operations.
- Three tests in `tests/test_design_ui.py` passed for keyboard navigation,
  hidden drawer isolation, current-page indication and architecture keyboard tabs.
- A synthetic local browser review captured 42 views at desktop, 390px mobile,
  820px tablet and dark appearance. Six focused captures verified the final
  contrast, form spacing, product title alignment and empty-state adjustments.
  There were no JavaScript errors, failed requests or document-level horizontal
  overflow in the final review. Wide data tables retain their own scroll areas.
- The synthetic cost explorer total remained **$18,561.93**. Source labels and
  unavailable/evidence states remained visible.
- JavaScript syntax and scoped Git whitespace checks passed.

The browser checks require Playwright and an existing Chromium-compatible browser,
configured through `COSTLENS_CHROME` on Windows. The lightweight shell checks can
be rerun with `python -m pytest tests/test_design_ui.py -q -p no:cacheprovider`.
The wider visual review used a separate synthetic database outside the checkout;
it did not touch customer data or the hosted pilot.
