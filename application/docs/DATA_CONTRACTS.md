# Data contracts

The application accepts customer data only through explicit source adapters. This checkout includes:

- CUR 2.0 local delivery ingestion and an explicitly listed local CUR CSV snapshot adapter.
- Local Cost Optimization Hub and Compute Optimizer snapshot parsing.
- Registered S3 source access for configured native deliveries.
- Typed `CostQuery` requests for local SQLite and scoped Athena backends.

Adapters validate required columns, account scope, currencies, timestamps, identifiers, delivery integrity, and
revision ordering. A rejected or incomplete delivery must not replace the last active billing period.

## Native source onboarding

Before enabling an additional source, record its provider schema/version, key fields, account/resource identity,
timestamp semantics, partitioning, currency and completeness rules. Add a dedicated parser and tests against the
customer-provided schema. Do not rename or reshape a source manifest merely to fit an internal test contract.

The repository does not contain customer exports or schema samples. See [AWS data platform](AWS_DATA_PLATFORM.md)
for the onboarding inputs required before configuring live Athena tables.
