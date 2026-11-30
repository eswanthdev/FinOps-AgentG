"""Application-owned v1 contracts. Decimal quantities use strings; money uses nanos.

Runtime validation is performed by access, native source, workflow and query services.
Model tools are read-only projections of these contracts, never mutation authorities.
"""
from typing import TypedDict, Literal, NotRequired


class Access(TypedDict):
    user_id: str
    workspace_id: str
    role: Literal["viewer", "operator", "approver", "administrator"]
    accounts: list[str]
    teams: list[str]
    unrestricted: bool


class ScopedRecord(TypedDict):
    id: str
    version: int
    account_id: str
    team: str


class SourceDelivery(TypedDict):
    source_id: str
    generation: str
    observed_start: str | None
    observed_end: str | None
    completeness: str
    finality: str
    adapter_version: str
    manifest: dict
    objects: list[dict]


class ResourceEvidence(ScopedRecord):
    resource_id: str
    service: str
    region: str
    facts: dict
    observed_at: str | None
    fact_observed_at: dict[str, str | None]
    fact_sources: dict[str, str]
    relationships: list[dict]


class VerificationResult(TypedDict):
    state: Literal["waiting", "provisional", "verified", "partly_realised", "not_realised", "cannot_verify"]
    reason: str
    realised_nanos: int | None
    monthly_nanos: int | None
    evidence_hash: str
    methodology: str
    calculation: NotRequired[dict]


class ActionRecord(ScopedRecord):
    source: str
    source_id: str
    evidence_ref: str
    evidence_hash: str
    status: Literal["identified", "in_review", "approved", "implemented", "measuring", "closed", "deferred", "dismissed"]
    owner: str
    due_date: str
    priority: str
    estimate_nanos: int | None
    plan: str | dict | None
    approval: dict | None
    implementation: dict | None
    verification: VerificationResult | None


class AllocationRule(TypedDict, total=False):
    account_id: str
    tags: dict[str, str]
    team: str
    shares: dict[str, str]
    metric: str
    application: str


class BusinessMetric(TypedDict):
    metric: str
    team: str
    start: str
    end: str
    value: str
    unit: str


class CommitmentScenario(ScopedRecord):
    name: str
    evidence_id: str
    action_ids: list[str]
    result: dict


class PlanReview(ScopedRecord):
    result: dict  # Sanitized allowlist only; raw Terraform plans are never persisted.


class CompanyContext(TypedDict):
    id: str
    version: int
    workspace_id: str
    name: str
    description: str
    business_priorities: str
    compliance_requirements: str
    evidence_type: Literal["documented"]


class ProductContext(ScopedRecord):
    workspace_id: str
    account_ids: list[str]
    name: str
    description: str
    owner: str
    environment: str
    business_metric: str
    availability_target: str
    performance_requirements: str
    recovery_requirements: str
    maintenance_window: str
    repository_url: str
    iac_path: str
    notes: str
    archived: bool
    evidence_type: Literal["documented"]


class DiscoveryAccount(TypedDict):
    """Public registration; external IDs and session credentials are excluded."""
    id: str
    version: int
    account_id: str
    name: str
    regions: list[str]
    collectors: list[str]
    enabled: bool
    interval_hours: int
    external_id_configured: bool
    role_arn: NotRequired[str]  # Administrators only.


class DiscoveredResource(TypedDict):
    id: str
    resource_id: str
    account_id: str  # Authorized observation account; may differ from owner.
    region: str
    service: str
    resource_type: str
    facts: dict
    tags: dict[str, str]
    observed_at: str
    provenance: dict
    observation_status: Literal["observed"]


class DiscoveryCoverage(TypedDict):
    account_id: str
    region: str
    collector: str
    status: str
    reason: str
    generation_id: str | None
    last_attempt_at: str | None
    last_success_at: str | None
    retained_previous: bool
