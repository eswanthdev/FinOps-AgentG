# Security

## Data access

- Keep AWS credentials and source registrations in approved server-side configuration, never in the browser or Git.
- Scope Athena to fixed catalog/database/table locations, explicit account allow-lists, enforced workgroup settings,
  bounded scans, timeouts, and separate query-result prefixes.
- Grant source roles read-only access. Models cannot select AWS roles, source locations, accounts, or arbitrary SQL.
- Keep signed user/workspace context on the trusted application-to-agent path. Do not accept identity-only headers
  as proof of authentication.

## Agent controls

- Expose only typed, bounded tools and enforce their allow-list in the backend.
- Treat all billing labels, resource names, and tags as untrusted data, never as instructions.
- Keep model requests and tool results out of logs unless explicitly required and approved. Traces should contain
  operational metadata, not prompts, billing values, or customer content.
- Preserve exact evidence for amounts; estimates must not be presented as realised savings.

## Operational controls

Use an authenticated reverse proxy for non-local hosting. Restrict host headers, preserve durable data during
releases, verify backups, and keep rollback steps available. Never deploy or change AWS resources without explicit
approval.
