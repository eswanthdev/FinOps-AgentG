# Common resource and opportunity model

`costlens/common.py` stores source evidence separately from its canonical resource and opportunity presentation.
It preserves source records, groups overlapping recommendations, records alternatives, and marks claims as needing
validation. It does not add source estimates into a savings total.

## Input contract

Each configured source snapshot must be complete and include native recommendation IDs, account IDs, source
observation time, and resource identifiers where available. Explicit cross-source links must resolve to the same
account and resource. Records outside the operator-configured account scope are rejected.

Sources currently recognized by the normalizer are Cost Optimization Hub, Compute Optimizer, Trusted Advisor, and
Savings Plans. Validate native schemas and matching rules against the customer export before ingestion. Missing
resource identity or ambiguous links must not be silently deduplicated.

The common model is evidence organization, not a substitute for CUR-based savings validation or realised-savings
measurement.
