# Agent contracts

The coordinator routes questions to three bounded roles:

- **Visualize:** typed billing and coverage queries.
- **Optimize:** recommendation evidence and savings analysis.
- **Operate:** workflow evidence, governance, and reviewable plans.

Each role has a fixed tool allow-list enforced by the runtime, not only by its model schema. Account/team scope is
provided by trusted application context and cannot be widened by a question or tool argument. Specialist calls are
bounded by turn, tool, token, and time budgets.

The investigator is read-only. It cannot approve work, change a workflow status, apply infrastructure, or purchase
commitments. Amounts and percentages in answers must be present in current tool evidence. The cloud runtime falls
back only where its caller explicitly provides a safe deterministic response; it does not invent missing data.

Live source adapters and operator registrations determine which evidence each role can actually access.

## Deployment and visibility

All four agents run in one AgentCore runtime (`COSTLENS_AGENT_ROLE=combined`). The coordinator runs only the
specialists a question needs; the others are reported as skipped. Every answer includes an **Agents** panel:
the coordinator's routing, then each specialist's task, status, tool calls, Athena bytes scanned, tokens and duration.
While a question runs, the UI shows which specialists the coordinator routed it to. Running the specialists as
separate runtimes (`COSTLENS_AGENT_ROLE=coordinator` plus `COSTLENS_SPECIALIST_ARNS`) is supported by the code
but not deployed.
