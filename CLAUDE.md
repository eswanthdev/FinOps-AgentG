# CostLens

CostLens is an evidence-backed FinOps investigation agent for AWS. Target data flow:

```text
CUR / FOCUS, Storage Lens, Compute Optimizer, Cost Optimization Hub
                         -> S3 -> Athena -> Investigation Agent
```

No sample billing dataset or source credentials belong in the repository. Treat live source registration and IAM scope
as operator configuration, not model input.

## Folders

- `application/` holds the program: `costlens/`, `tests/`, `docs/` and the Dockerfiles. It is released as an image.
- `infrastructure/` holds what exists in AWS. Only `infrastructure/us-east-1/` is live; its README lists every stack.
- Keep the two apart: no AWS templates or deployment scripts in `application/`, no product code in `infrastructure/`.
- `var/` at the top is git-ignored local configuration.

## Run and test

Requires Python 3.11+. Run the `costlens` commands from `application/`, and `pytest` from the top folder or `application/`.

```powershell
python -m costlens ingest --source <delivery-folder> --db <database-file>
python -m costlens status --db <database-file>
python -m costlens serve --db <database-file> --port 8765
python -m pytest -q
```

## Architecture

Paths are inside `application/`.

- `costlens/ingest/` validates and ingests CUR and recommendation source deliveries.
- `costlens/query/model.py` defines the validated `CostQuery`; query backends must enforce fixed scope.
- `costlens/query/engine.py` implements local exact-money exploration; `query/athena.py` is the scoped cloud backend.
- `costlens/agent/` contains the bounded investigator, specialist routing, and read-only tool contracts.
- `costlens/workflow/` contains application-owned workflow state, authorization, and source refresh jobs.
- `costlens/web/` contains the static application UI.
- `docs/README.md` indexes data-source, security, and workflow documentation.

## Coding rules

- Money is integer nano-USD. Do not use floats for money; round half-even only for display.
- Only validated `CostQuery` objects reach query engines. Never accept model-provided SQL.
- Keep account, team, date, and source scopes operator-controlled.
- UI inserts data with `textContent`; do not pass untrusted values to `innerHTML`.
- Workers get a fixed allow-list of typed, bounded tools. Reject all other calls.
- Never add overlapping savings claims. Keep estimated and realised savings separate.
- If evidence is insufficient, say so. Do not invent findings or amounts.
- The investigator must remain read-only; money in answers must be present in tool evidence.
- Buying a Savings Plan is the only write to AWS (owner's decision, 19 December 2026). It lives in `costlens/workflow/purchases.py` alone:
  an administrator, a typed confirmation, an operator limit, and a record before and after. It is never an agent tool.
- Buying an Azure savings plan (owner's decision, 23 December 2026) has the same rails, in `costlens/workflow/azure_purchases.py` alone:
  its own Azure identity (`AzureBuyerSecretName`; the reader identity never buys), Azure's validate check first, an administrator, a
  typed confirmation, an operator limit, and a record before and after. It is never an agent tool. Reservations are bought in the portal.
- Buying a Google Cloud committed use discount (owner's decision, 24 December 2026) has the same rails, in `costlens/workflow/gcp_purchases.py`
  alone: its own Google identity (`costlens-buyer`, reached only from the web function's role; the reader never buys), an administrator, a
  typed confirmation (the number of vCPUs), and a record before and after. The owner set no amount limit for Google Cloud (24 December
  2026); an operator may still set one with `COSTLENS_BUY_GCP_MAX_VCPU`. It is never an agent tool. Only resource-based Compute Engine
  commitments are bought here; spend-based commitments are bought in the Google console.
- Actions are standing clean-up rules (owner's decision, 21 December 2026), in `costlens/workflow/automations.py` alone. They may later change
  resources, but only with every rail: watch mode first, acting switched on by an administrator with a typed confirmation, a snapshot before any
  delete with an undo, scope by account, Region and tag, the `costlens:keep` tag always wins, a cap per run, a record of every run, and never an
  agent tool. Disks wait 7 days by default. Until acting is built and approved, rules only watch and call no AWS operation that changes anything.
- One-off changes (resize, stop one idle server) live in Optimize, with the work queue reached from there.
- Match surrounding style and add focused tests for behavior changes.

## Look of the screens

Agreed with the owner on 17 December 2026. Colours and type are in `web/design.css`, the Visualize screens in `web/visualize.css`.

- Show first, explain on request: a page opens with a number and a picture. Explanations go into `CostLensUI.how(...)`.
- The frame is white and ink. Colour marks a kind of cost and stays the same for it; no green or tinted panels as decoration.
- One topic at a time. Long lists start with five lines and a search. No capitals for labels, no repeated titles.
- Check each screen at 1440 and 390 pixels, in light and dark.

## Way of working (development phase)

Agreed with the owner on 15 December 2026, until the product goes to production. Speed matters more than avoiding every mistake.

- Work on one long-lived branch, `feature/visualize-live-dashboards`. Push to it, release from it, test on the live site, and fix forward or roll back.
- Azure work is on `feature/azure` and may be released from there too (owner's decision, 21 December 2026). One rule keeps the two from
  dropping each other's work: **a release must contain everything that is live.** Before releasing from either branch, fetch and merge the
  other one, resolve conflicts, and run the tests. The image build enforces it and names the missing commits.
- Work on `feature/azure` never pushes to `feature/visualize-live-dashboards`: a colleague works there (owner's decision, 21 December 2026).
  Before **every change** on `feature/azure` and **every release** from it: `git fetch origin`, merge `origin/feature/visualize-live-dashboards`
  and `origin/feature/azure` into `feature/azure`, resolve conflicts, run the tests, then push `feature/azure` only.
  `infrastructure/azure/release-azure.ps1` checks this before it pushes and stops if either branch has work the release lacks.
  The live branch takes Azure work the same way, by merging `origin/feature/azure` before its own release.
- Deploy the site template from the commit being released, never an older copy: an older template deletes what newer work added.
- Open a pull request to `main` only when the owner is confident in the branch. Do not raise or update one for every change.
- No approval needed: pushing to the working branch, building images, releasing to the live site, and routine updates of the three
  `infrastructure/us-east-1/` stacks. Run the tests first and report what was released.
- Ask first: deleting data or AWS resources, noticeable new AWS cost, changes to sign-in, permissions or access, and merging to `main`.
- To roll back, set `ImageTag` on the `costlens` stack to the previous tag.

## Safety

- Outside the list above, do not create or change AWS resources, export configuration, or paid services without explicit approval.
- Never request credentials in chat or commit them. Read AWS and SMTP credentials from approved local configuration.
- Preserve unrelated work and report what is implemented, tested, and still unconfigured.
