"""SQLite store. One database file = one tenant (see docs/SECURITY.md)."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_items (
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    cloud TEXT NOT NULL,
    PRIMARY KEY (kind, item_id)
);

CREATE TABLE IF NOT EXISTS user_workspaces (
    user_id TEXT PRIMARY KEY,
    workspaces TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_uri TEXT NOT NULL,
    export_name TEXT NOT NULL,
    billing_period TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    export_timestamp TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    row_count INTEGER NOT NULL DEFAULT 0,
    unblended_total_nanos INTEGER NOT NULL DEFAULT 0,
    period_complete INTEGER NOT NULL DEFAULT 0,
    data_through TEXT,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_deliveries_period ON deliveries(export_name, billing_period, status);

CREATE TABLE IF NOT EXISTS line_items (
    delivery_id INTEGER NOT NULL REFERENCES deliveries(id),
    billing_period TEXT NOT NULL,
    line_item_id TEXT NOT NULL,
    payer_account_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    line_item_type TEXT NOT NULL,
    usage_date TEXT NOT NULL,
    service TEXT NOT NULL,
    usage_type TEXT NOT NULL,
    operation TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    region TEXT NOT NULL,
    usage_amount TEXT NOT NULL,
    unblended_nanos INTEGER NOT NULL,
    on_demand_nanos INTEGER NOT NULL,
    amortized_nanos INTEGER,
    resource_tags TEXT NOT NULL,
    PRIMARY KEY (billing_period, line_item_id)
);
CREATE INDEX IF NOT EXISTS ix_li_date ON line_items(usage_date);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    account_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS anomaly_states (
    anomaly_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

-- Azure cost anomalies found by CostLens in the Azure cost export (azure_anomalies.py): one row per finding, rewritten each hour.
-- feedback is a person's answer (yes, no, planned); no and planned close the finding.
CREATE TABLE IF NOT EXISTS cloud_anomalies (
    id TEXT PRIMARY KEY,
    cloud TEXT NOT NULL,
    data TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    feedback TEXT NOT NULL DEFAULT '',
    feedback_by TEXT NOT NULL DEFAULT '',
    feedback_at TEXT NOT NULL DEFAULT ''
);

-- Who hears about a new anomaly, by email: right away (at the hourly run that finds it) or once a day.
CREATE TABLE IF NOT EXISTS cloud_anomaly_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cloud TEXT NOT NULL,
    name TEXT NOT NULL,
    recipients TEXT NOT NULL,
    frequency TEXT NOT NULL,
    amount_nanos INTEGER,
    percentage REAL,
    join_with TEXT NOT NULL DEFAULT 'or',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_daily TEXT NOT NULL DEFAULT ''
);

-- Each finding is emailed once per alert and recipient; the outcome stays for the page.
CREATE TABLE IF NOT EXISTS cloud_anomaly_sent (
    alert_id INTEGER NOT NULL,
    anomaly_id TEXT NOT NULL,
    recipient TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    problem TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (alert_id, anomaly_id, recipient)
);

-- Cost monitors made in the Azure and Google Cloud workspaces, as AWS Cost Anomaly Detection has them (owner's request, 28 December 2026):
-- by subscription or project, by tag or label, or by CostLens business group; each value on its own (managed) or a chosen few added up (custom).
-- The built-in monitor, the whole bill by service, is not stored.
CREATE TABLE IF NOT EXISTS cloud_anomaly_monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cloud TEXT NOT NULL,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    dimension TEXT NOT NULL,
    vals TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- An alert that watches only some monitors; an alert with no rows here watches every monitor.
CREATE TABLE IF NOT EXISTS cloud_anomaly_alert_monitors (
    alert_id INTEGER NOT NULL,
    monitor TEXT NOT NULL,
    PRIMARY KEY (alert_id, monitor)
);

CREATE TABLE IF NOT EXISTS budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    source_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    budget_id INTEGER NOT NULL,
    threshold_key TEXT NOT NULL,
    period_start TEXT NOT NULL,
    recipients TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    delivery_status TEXT NOT NULL,
    delivery_detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (budget_id, threshold_key, period_start)
);

CREATE TABLE IF NOT EXISTS virtual_tags (
    key TEXT PRIMARY KEY,
    spec_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS environment_accounts (
    cloud TEXT NOT NULL,
    account TEXT NOT NULL,
    environment TEXT NOT NULL DEFAULT '',
    shared INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT '',
    product TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (cloud, account)
);

CREATE TABLE IF NOT EXISTS environment_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cloud TEXT NOT NULL,
    text TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS showback_settings (
    cloud TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS showback_closed (
    cloud TEXT NOT NULL,
    month TEXT NOT NULL,
    data_json TEXT NOT NULL,
    closed_by TEXT NOT NULL,
    closed_at TEXT NOT NULL,
    PRIMARY KEY (cloud, month)
);

CREATE TABLE IF NOT EXISTS virtual_tag_versions (
    key TEXT NOT NULL,
    version INTEGER NOT NULL,
    spec_json TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (key, version)
);

CREATE TABLE IF NOT EXISTS kpi_targets (
    kpi TEXT PRIMARY KEY,
    target TEXT,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Savings Plans bought through CostLens: each order is written down before AWS is asked, and never sent twice.
CREATE TABLE IF NOT EXISTS azure_sp_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL, order_json TEXT NOT NULL,
    status TEXT NOT NULL, order_id TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gcp_cud_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL, order_json TEXT NOT NULL,
    status TEXT NOT NULL, commitment TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sp_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL, order_json TEXT NOT NULL, offering_id TEXT NOT NULL,
    status TEXT NOT NULL, savings_plan_id TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);

-- The coverage policy: one row for each kind of Savings Plan it may keep at a target, and what each daily check found.
CREATE TABLE IF NOT EXISTS sp_policies (
    plan_type TEXT PRIMARY KEY, mode TEXT NOT NULL, settings_json TEXT NOT NULL, state_json TEXT NOT NULL DEFAULT '{}',
    updated_by TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sp_policy_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, plan_type TEXT NOT NULL, day TEXT NOT NULL, result TEXT NOT NULL, detail_json TEXT NOT NULL,
    token TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);

-- Ask in chat (Teams, then Slack): who a chat person is in CostLens, which channel is connected to which workspaces,
-- every question asked (also what keeps a message from being answered twice), and what a thread last showed.
CREATE TABLE IF NOT EXISTS chat_people (
    platform TEXT NOT NULL, tenant TEXT NOT NULL, person TEXT NOT NULL, user_id TEXT NOT NULL, email TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '', linked_at TEXT NOT NULL, PRIMARY KEY (platform, tenant, person));
CREATE TABLE IF NOT EXISTS chat_channels (
    platform TEXT NOT NULL, tenant TEXT NOT NULL, channel TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', workspaces TEXT NOT NULL,
    connected_by TEXT NOT NULL, connected_at TEXT NOT NULL, PRIMARY KEY (platform, tenant, channel));
CREATE TABLE IF NOT EXISTS chat_questions (
    platform TEXT NOT NULL, activity TEXT NOT NULL, tenant TEXT NOT NULL, place TEXT NOT NULL, kind TEXT NOT NULL, person TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT '', cloud TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (platform, activity));
CREATE INDEX IF NOT EXISTS chat_questions_day ON chat_questions(platform, created_at);
CREATE TABLE IF NOT EXISTS chat_threads (
    platform TEXT NOT NULL, thread TEXT NOT NULL, cloud TEXT NOT NULL, previous_json TEXT NOT NULL, conversation_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL, PRIMARY KEY (platform, thread));

-- GitHub repositories connected for their Terraform code. No credential is kept here.
CREATE TABLE IF NOT EXISTS repositories (
    id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT '',
    folder TEXT NOT NULL DEFAULT '',
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    UNIQUE(owner, name, branch, folder)
);

-- Goals people write in their own words, kept as the checked goal they were turned into.
CREATE TABLE IF NOT EXISTS kpi_goals (
    id INTEGER PRIMARY KEY,
    words TEXT NOT NULL,
    spec TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dashboards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    title TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    shared INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    query_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opt_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_uri TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    export_timestamp TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    coh_rows INTEGER NOT NULL DEFAULT 0,
    co_rows INTEGER NOT NULL DEFAULT 0,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coh_recommendations (
    delivery_id INTEGER NOT NULL REFERENCES opt_deliveries(id),
    recommendation_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    resource_arn TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    current_resource_type TEXT NOT NULL,
    current_summary TEXT NOT NULL,
    recommended_resource_type TEXT NOT NULL,
    recommended_summary TEXT NOT NULL,
    recommended_details TEXT NOT NULL,
    source TEXT NOT NULL,
    cost_before_nanos INTEGER NOT NULL,
    cost_after_nanos INTEGER NOT NULL,
    savings_before_nanos INTEGER NOT NULL,
    savings_after_nanos INTEGER NOT NULL,
    effort TEXT NOT NULL,
    restart_needed INTEGER NOT NULL,
    rollback_possible INTEGER NOT NULL,
    lookback_days INTEGER NOT NULL,
    last_refresh TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS co_ec2_recommendations (
    delivery_id INTEGER NOT NULL REFERENCES opt_deliveries(id),
    instance_arn TEXT PRIMARY KEY,
    resource_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    finding TEXT NOT NULL,
    current_type TEXT NOT NULL,
    current_on_demand_nanos INTEGER NOT NULL,
    cpu_max TEXT NOT NULL,
    memory_max TEXT NOT NULL,
    recommended_type TEXT NOT NULL,
    performance_risk TEXT NOT NULL,
    savings_nanos INTEGER NOT NULL,
    migration_effort TEXT NOT NULL,
    lookback_days INTEGER NOT NULL,
    last_refresh TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opt_states (
    finding_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opt_changes (
    finding_id TEXT PRIMARY KEY,
    recommendation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    account_id TEXT NOT NULL,
    account TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    action TEXT NOT NULL,
    recommended TEXT NOT NULL,
    estimate_nanos INTEGER NOT NULL,
    implemented_on TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conversations_user ON conversations(user_id, updated_at);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    run_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conv_messages ON conversation_messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_memories_user ON memories(user_id);

CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    conversation_id TEXT,
    started_at TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL,
    turns INTEGER NOT NULL,
    tool_calls INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    repaired INTEGER NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    trace_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    rating INTEGER,
    feedback TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_agent_runs_started ON agent_runs(started_at);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    trace_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_reports_user ON reports(user_id);

CREATE TABLE IF NOT EXISTS gov_policies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gov_exceptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    violation_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    reason TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_gov_exceptions ON gov_exceptions(violation_id);

CREATE TABLE IF NOT EXISTS gov_guardrail_states (
    guardrail_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    draft_sha TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gov_authored_rules (
    rule_key TEXT PRIMARY KEY,
    instruction TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gov_ledger_state (
    rule_key TEXT NOT NULL,
    account TEXT NOT NULL,
    region TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    outcome TEXT NOT NULL,
    since TEXT NOT NULL,
    cost_nanos INTEGER,
    PRIMARY KEY (rule_key, account, region, resource_id)
);
CREATE TABLE IF NOT EXISTS gov_ledger_events (
    day TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    account TEXT NOT NULL,
    region TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    change TEXT NOT NULL,
    at TEXT NOT NULL,
    instruction TEXT NOT NULL,
    kind TEXT NOT NULL,
    open_since TEXT,
    cost_nanos INTEGER,
    PRIMARY KEY (rule_key, account, region, resource_id, change, day)
);
CREATE TABLE IF NOT EXISTS gov_ledger_days (
    day TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    checked INTEGER NOT NULL,
    non_compliant INTEGER NOT NULL,
    compliant INTEGER NOT NULL,
    excepted INTEGER NOT NULL,
    unknown INTEGER NOT NULL,
    cost_nanos INTEGER,
    PRIMARY KEY (day, rule_key)
);
CREATE TABLE IF NOT EXISTS ai_provider_costs (
    provider TEXT NOT NULL,
    day TEXT NOT NULL,
    model TEXT NOT NULL,
    project TEXT NOT NULL,
    kind TEXT NOT NULL,
    nanos INTEGER NOT NULL,
    PRIMARY KEY (provider, day, model, project, kind)
);
CREATE TABLE IF NOT EXISTS ai_provider_usage (
    provider TEXT NOT NULL,
    day TEXT NOT NULL,
    model TEXT NOT NULL,
    project TEXT NOT NULL,
    kind TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    PRIMARY KEY (provider, day, model, project, kind)
);
CREATE TABLE IF NOT EXISTS ai_tool_seats (
    provider TEXT NOT NULL,
    user TEXT NOT NULL,
    plan TEXT NOT NULL,
    assigned_at TEXT,
    last_active TEXT,
    ending TEXT,
    PRIMARY KEY (provider, user)
);
CREATE TABLE IF NOT EXISTS ai_tool_summary (
    provider TEXT PRIMARY KEY,
    plan TEXT,
    seats INTEGER,
    bought INTEGER,
    seat_price_nanos INTEGER,
    price_source TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS ai_workloads (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    serves TEXT NOT NULL DEFAULT '',
    confirmed_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_workload_sources (
    source TEXT PRIMARY KEY,
    workload_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_workload_extras (
    workload_id TEXT PRIMARY KEY,
    apps TEXT NOT NULL DEFAULT '[]',
    people_nanos INTEGER NOT NULL DEFAULT 0,
    people_currency TEXT NOT NULL DEFAULT 'USD',
    tickets INTEGER,
    tickets_at TEXT
);
CREATE TABLE IF NOT EXISTS ai_workload_tickets (
    workload_id TEXT NOT NULL,
    day TEXT NOT NULL,
    tickets INTEGER NOT NULL,
    PRIMARY KEY (workload_id, day)
);
CREATE TABLE IF NOT EXISTS ai_people_map (
    person TEXT PRIMARY KEY,
    team TEXT NOT NULL DEFAULT '',
    cost_centre TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ai_cloud_tokens (
    cloud TEXT NOT NULL,
    hour TEXT NOT NULL,
    direction TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    PRIMARY KEY (cloud, hour, direction)
);
CREATE TABLE IF NOT EXISTS ai_cloud_tokens_read (
    cloud TEXT PRIMARY KEY,
    read_at TEXT NOT NULL,
    accounts INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_budgets (
    id TEXT PRIMARY KEY,
    spec TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_budget_state (
    budget_id TEXT PRIMARY KEY,
    measured TEXT NOT NULL,
    measured_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_budget_alerts (
    budget_id TEXT NOT NULL,
    period_start TEXT NOT NULL,
    percent INTEGER NOT NULL,
    on_what TEXT NOT NULL,
    value INTEGER NOT NULL,
    sent_to INTEGER NOT NULL,
    told_at TEXT NOT NULL,
    PRIMARY KEY (budget_id, period_start, percent, on_what)
);
CREATE TABLE IF NOT EXISTS saas_costs (
    vendor TEXT NOT NULL,
    day TEXT NOT NULL,
    product TEXT NOT NULL,
    meter TEXT NOT NULL,
    resource TEXT NOT NULL,
    paid_from TEXT NOT NULL,
    unit TEXT NOT NULL,
    quantity REAL,
    nanos INTEGER NOT NULL,
    list_nanos INTEGER,
    currency TEXT NOT NULL,
    PRIMARY KEY (vendor, day, product, meter, resource, paid_from)
);
CREATE TABLE IF NOT EXISTS saas_vendors (
    vendor TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    refreshed_at TEXT,
    error TEXT,
    error_at TEXT
);
CREATE TABLE IF NOT EXISTS ai_tool_days (
    provider TEXT NOT NULL,
    day TEXT NOT NULL,
    user TEXT NOT NULL,
    PRIMARY KEY (provider, day, user)
);
CREATE TABLE IF NOT EXISTS ai_tool_daily (
    provider TEXT NOT NULL,
    day TEXT NOT NULL,
    active INTEGER NOT NULL,
    PRIMARY KEY (provider, day)
);
CREATE TABLE IF NOT EXISTS ai_user_spend (
    provider TEXT NOT NULL,
    day TEXT NOT NULL,
    user TEXT NOT NULL,
    nanos INTEGER NOT NULL,
    PRIMARY KEY (provider, day, user)
);
CREATE TABLE IF NOT EXISTS ai_provider_hours (
    provider TEXT NOT NULL,
    hour TEXT NOT NULL,
    model TEXT NOT NULL,
    project TEXT NOT NULL,
    batch INTEGER NOT NULL,
    tokens INTEGER NOT NULL,
    PRIMARY KEY (provider, hour, model, project, batch)
);
CREATE TABLE IF NOT EXISTS ai_provider_status (
    provider TEXT PRIMARY KEY,
    refreshed_at TEXT,
    error TEXT,
    error_at TEXT
);
CREATE TABLE IF NOT EXISTS pipeline_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    hint TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS pipeline_key_uses (
    key_hash TEXT NOT NULL,
    used_at TEXT NOT NULL,
    repository TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (key_hash, used_at)
);
CREATE TABLE IF NOT EXISTS cost_budgets (
    id TEXT PRIMARY KEY,
    spec TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cost_budget_state (
    budget_id TEXT PRIMARY KEY,
    measured TEXT NOT NULL,
    measured_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    recommendation_id TEXT PRIMARY KEY,
    service TEXT NOT NULL,
    family TEXT NOT NULL,
    account TEXT NOT NULL,
    choice TEXT NOT NULL,
    status TEXT NOT NULL,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_digests (
    week TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL,
    sent INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS arch_maps (
    account TEXT PRIMARY KEY,
    scanned_at TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arch_resources (
    account TEXT NOT NULL,
    resource TEXT NOT NULL,
    app TEXT NOT NULL,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    stack TEXT,
    glue INTEGER NOT NULL DEFAULT 0,
    nanos INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    gone_at TEXT,
    PRIMARY KEY (account, resource)
);
CREATE TABLE IF NOT EXISTS arch_links (
    account TEXT NOT NULL,
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    why TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    gone_at TEXT,
    PRIMARY KEY (account, a, b)
);
CREATE TABLE IF NOT EXISTS arch_usage (
    account TEXT NOT NULL,
    resource TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL,
    days INTEGER NOT NULL,
    read_at TEXT NOT NULL,
    PRIMARY KEY (account, resource, metric)
);
CREATE TABLE IF NOT EXISTS arch_corrections (
    account TEXT NOT NULL,
    app TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    part_of TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account, app)
);
CREATE TABLE IF NOT EXISTS arch_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    app TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    part_of TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'accepted', 'dismissed')),
    found_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS arch_suggestions_account ON arch_suggestions(account, status);
CREATE TABLE IF NOT EXISTS environment_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cloud TEXT NOT NULL,
    account TEXT NOT NULL,
    environment TEXT NOT NULL DEFAULT '',
    shared INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT '',
    product TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'accepted', 'dismissed')),
    found_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS doc_reads (
    account TEXT PRIMARY KEY,
    read_at TEXT NOT NULL,
    read_by TEXT NOT NULL,
    github_pages INTEGER NOT NULL,
    confluence_pages INTEGER NOT NULL,
    mentions INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS doc_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arch_scans (
    account TEXT NOT NULL,
    scanned_at TEXT NOT NULL,
    applications INTEGER NOT NULL,
    resources INTEGER NOT NULL,
    links INTEGER NOT NULL,
    new INTEGER NOT NULL,
    gone INTEGER NOT NULL,
    PRIMARY KEY (account, scanned_at)
);
CREATE TABLE IF NOT EXISTS aws_connections (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    organization INTEGER NOT NULL,
    prefix TEXT NOT NULL UNIQUE,
    external_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    checked_at TEXT,
    result TEXT
);
CREATE TABLE IF NOT EXISTS automation_rules (
    id TEXT PRIMARY KEY,
    spec TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS automation_seen (
    state TEXT NOT NULL,
    account TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (state, account, resource_id)
);
CREATE TABLE IF NOT EXISTS automation_runs (
    rule_id TEXT NOT NULL,
    period TEXT NOT NULL,
    mode TEXT NOT NULL,
    found TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (rule_id, period)
);
CREATE TABLE IF NOT EXISTS cost_budget_alerts (
    budget_id TEXT NOT NULL,
    period_start TEXT NOT NULL,
    percent INTEGER NOT NULL,
    on_what TEXT NOT NULL,
    value INTEGER NOT NULL,
    sent_to INTEGER NOT NULL,
    told_at TEXT NOT NULL,
    PRIMARY KEY (budget_id, period_start, percent, on_what)
);
CREATE TABLE IF NOT EXISTS code_pulls (
    repository TEXT NOT NULL,
    number INTEGER NOT NULL,
    author TEXT NOT NULL,
    state TEXT NOT NULL,
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    result TEXT NOT NULL,
    new_breaches INTEGER NOT NULL,
    avoided INTEGER NOT NULL,
    fixed INTEGER NOT NULL,
    saved_nanos INTEGER NOT NULL,
    cost_nanos INTEGER,
    flagged TEXT NOT NULL,
    PRIMARY KEY (repository, number)
);
CREATE TABLE IF NOT EXISTS gov_rule_pull_requests (
    rule_key TEXT PRIMARY KEY,
    mode TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gov_suggestions_dismissed (
    rule_key TEXT PRIMARY KEY,
    dismissed_by TEXT NOT NULL,
    dismissed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gov_rule_exceptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_key TEXT NOT NULL,
    account TEXT NOT NULL,
    region TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    reason TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS rec_investigations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recommendation_id TEXT NOT NULL,
    service TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    verdict TEXT,
    confidence TEXT,
    answer TEXT NOT NULL DEFAULT '',
    trace_json TEXT NOT NULL DEFAULT '[]',
    model TEXT,
    run_id INTEGER
);
CREATE INDEX IF NOT EXISTS rec_investigations_rec ON rec_investigations(recommendation_id, id);
CREATE TABLE IF NOT EXISTS rec_facts (
    investigation_id INTEGER PRIMARY KEY,
    facts_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rec_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recommendation_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    trace_json TEXT NOT NULL DEFAULT '[]',
    run_id INTEGER
);
CREATE INDEX IF NOT EXISTS rec_questions_rec ON rec_questions(recommendation_id, id);
CREATE TABLE IF NOT EXISTS rec_outcomes (
    recommendation_id TEXT PRIMARY KEY,
    service TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    investigation_id INTEGER
);
-- Emails owed to someone, until they are sent (outbox.py). The body holds a one-time link, so it is blanked once sent or given up.
CREATE TABLE IF NOT EXISTS mail_outbox (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
    created_at TEXT NOT NULL, next_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, claimed_until TEXT,
    sent_at TEXT, last_error TEXT
);
CREATE INDEX IF NOT EXISTS mail_outbox_due ON mail_outbox(sent_at, next_at);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(db_path: str | Path, local: bool = False) -> sqlite3.Connection:
    """The application database, shared through S3 when COSTLENS_STATE_URI is set. local=True opens a file of this machine only, never
    shared: a throwaway database (the sample data) must never be saved over the application's (seen live on 29 December 2026)."""
    from . import shared_store
    if shared_store.enabled() and str(db_path) != ":memory:" and not local:
        return shared_store.connect(db_path)
    conn = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    from .workflow.storage import migrate
    migrate(conn)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def purge_audit(conn: sqlite3.Connection, retention_days: int) -> int:
    """Delete audit events older than the retention window. Returns rows removed."""
    if retention_days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).replace(microsecond=0).isoformat()
    cur = conn.execute("DELETE FROM audit_events WHERE ts < ?", (cutoff,))
    return cur.rowcount
