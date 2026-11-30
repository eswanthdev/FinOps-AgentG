# CostLens visual refresh

Implemented and deployed to the existing synthetic pilot from
`feature/investigator-agent` on 30 November 2026. Customer-source validation
remains separate from this release.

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

## Hosted release — 30 November 2026

Application commit: `e894dc674f654b80ad96c1605cbad817c7af0a0d`.
Resolved image: `sha256:5d5f0b176346f5c4851bf28543aa921391dbac7cd72b07accf521fb568c140b4`.
All 23 served HTML/CSS/JavaScript assets matched the committed source. The
application passed its health check and rejected unsigned workflow identity.
The existing worker remained running without restarts during the release check.

The four existing AgentCore runtimes use the identical application source tree
from `27e71dc892f2a3d49def9d0b91db74c25f5cec39`: coordinator version 12,
Visualize 11, Optimize 10 and Operate 13. Only release tooling changed between
these commits. Runtime roles, environments, network settings and feature settings
were retained. No IAM, Gateway or Lambda configuration was changed.

The release retains the previous app and worker containers and a transactional
SQLite backup. The backup was restored to a separate private file, reopened and
checked for integrity before the app switch. State and rollback locations are in
the ignored `var/application-release-<commit>.json` and private host receipts.
`deploy/aws/release_application.py` packages only an explicit Git commit; unrelated
customer deployment changes in the working tree are excluded.

The first release attempt stopped before switching the original containers
because Docker represented one unset OOM setting as `false`. The comparison was
corrected for that single equivalent default; a fresh release succeeded.
Fourteen application release tests and four runtime release tests passed.

Signed-in hosted verification completed:

- Visualize, Optimize, Govern, Actions, Architecture, anomalies, budgets and
  Agent runs loaded. All four Architecture tabs and a 390px mobile view were
  checked. No application JavaScript errors, failed API/static requests or
  document-level horizontal overflow were observed in the final browser review.
- Five protected read APIs returned HTTP 200 through the real Cognito/ALB
  session. Six key CSS/JavaScript assets were also compared with Git through HTTPS.
  The asynchronous Optimize coverage panel loaded successfully, with 36 service
  choices plus the All services option.
- Nine generated-key authentication cases passed inside the deployed image,
  covering valid signatures, expiry, wrong keys, missing/unsigned identity,
  signer, issuer and client mismatches. The live database passed integrity checks
  with migrations 1 and 2; no queued/running/failed jobs were present at inspection.
- The ALB target was healthy. A bounded post-release CloudWatch scan covered
  286 application log events with no error-like events or tracebacks.
- A read-only status request completed with one tool call and zero model calls
  or tokens. Trace `2f9356c03d926c91185cea4b497d4b51` correlated coordinator and
  Visualize through `runtime.invoke`, `agent.remote` and MCP `initialize`/`tools/call`
  spans in CloudWatch. This check did not run a managed model evaluation.

The broader offline suite produced 877 passes, three optional-dependency skips
and four passing subtests. One local ALB test could not run because the available
cryptography binary targets Python 3.12 while the local interpreter is 3.13;
the deployed-image authentication checks above passed with its installed dependencies.
The worker retains its pre-existing HTTP health probe, which is inappropriate for
the worker process; this release checked process stability and job state instead.

Automatic Bedrock diagram interpretation and AgentCore product memory retain their
existing configuration. Deploying the UI does not activate those optional services
or connect customer accounts.
