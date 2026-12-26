-- Migration 0001: Initial schema for Dedicated Agent Orchestrator
-- All timestamps are UTC ISO-8601 strings.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    scopes_json TEXT NOT NULL,
    identity_provider TEXT NOT NULL DEFAULT 'local',
    external_subject TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL,
    owner_user_id TEXT,
    revoked INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_credentials (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL,
    owner_user_id TEXT,
    revoked INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_credentials (
    ref TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    encrypted_value TEXT NOT NULL,
    masked_preview TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    tag TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    allow_cloud INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resources (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    provider_type TEXT NOT NULL,
    base_url TEXT NOT NULL,
    health_url TEXT,
    network_location TEXT NOT NULL,
    tls_verify INTEGER NOT NULL DEFAULT 1,
    auth_ref TEXT,
    declared_vram_gb REAL,
    is_gpu INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 50,
    max_concurrent_requests INTEGER NOT NULL DEFAULT 1,
    gpu_slot_limit INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'CONFIGURED',
    enabled INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0,
    pause_reason TEXT,
    background_eligible INTEGER NOT NULL DEFAULT 1,
    project_eligible INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT '',
    supported_models_json TEXT NOT NULL DEFAULT '[]',
    declared_capabilities_json TEXT NOT NULL DEFAULT '{}',
    observed_capabilities_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '[]',
    last_health_check_at TEXT,
    last_capability_check_at TEXT,
    last_successful_request_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    resource_id TEXT NOT NULL,
    provider_model_name TEXT NOT NULL,
    display_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '[]',
    max_concurrent_requests INTEGER,
    background_eligible INTEGER NOT NULL DEFAULT 1,
    project_eligible INTEGER NOT NULL DEFAULT 1,
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (resource_id, provider_model_name),
    FOREIGN KEY (resource_id) REFERENCES resources(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS model_aliases (
    alias TEXT PRIMARY KEY,
    target_model TEXT NOT NULL,
    preferred_resource_ids_json TEXT NOT NULL DEFAULT '[]',
    fallback_resource_ids_json TEXT NOT NULL DEFAULT '[]',
    required_capabilities_json TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS health_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_id TEXT NOT NULL,
    state TEXT NOT NULL,
    network_reachable INTEGER NOT NULL,
    backend_ready INTEGER NOT NULL,
    models_available INTEGER NOT NULL,
    latency_ms REAL,
    error TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',
    checked_at TEXT NOT NULL,
    FOREIGN KEY (resource_id) REFERENCES resources(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_health_results_resource_time
    ON health_results (resource_id, checked_at DESC);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    request_type TEXT NOT NULL,
    workspace TEXT NOT NULL DEFAULT '[Home]',
    priority INTEGER NOT NULL DEFAULT 50,
    workload_class TEXT NOT NULL DEFAULT 'project',
    requested_model TEXT,
    selected_resource_id TEXT,
    routing_reason TEXT,
    state TEXT NOT NULL DEFAULT 'QUEUED',
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 0,
    timeout_seconds REAL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_ref TEXT,
    error_text TEXT,
    audit_metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_state_priority
    ON jobs (state, priority DESC, created_at ASC);

CREATE TABLE IF NOT EXISTS personas (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    system_prompt TEXT NOT NULL,
    default_model TEXT,
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    read_only INTEGER NOT NULL DEFAULT 1,
    timeout_seconds REAL NOT NULL DEFAULT 120,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipelines (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    brief TEXT NOT NULL,
    workspace TEXT NOT NULL DEFAULT '[Home]',
    state TEXT NOT NULL DEFAULT 'DRAFT',
    priority INTEGER NOT NULL DEFAULT 80,
    current_step_index INTEGER NOT NULL DEFAULT 0,
    total_steps INTEGER NOT NULL DEFAULT 0,
    allow_cloud INTEGER NOT NULL DEFAULT 0,
    summary TEXT,
    error_text TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_steps (
    id TEXT PRIMARY KEY,
    pipeline_id TEXT NOT NULL,
    step_index INTEGER NOT NULL,
    name TEXT NOT NULL,
    persona_id TEXT,
    model_preference TEXT,
    prompt_template TEXT NOT NULL DEFAULT '',
    requires_human_approval INTEGER NOT NULL DEFAULT 0,
    allow_skip_on_fail INTEGER NOT NULL DEFAULT 0,
    timeout_seconds REAL NOT NULL DEFAULT 120,
    max_retries INTEGER NOT NULL DEFAULT 1,
    retry_count INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'QUEUED',
    selected_resource_id TEXT,
    output_text TEXT,
    error_text TEXT,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (pipeline_id, step_index),
    FOREIGN KEY (pipeline_id) REFERENCES pipelines(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS handoffs (
    id TEXT PRIMARY KEY,
    pipeline_id TEXT NOT NULL,
    step_id TEXT,
    step_index INTEGER,
    author TEXT NOT NULL,
    workspace TEXT NOT NULL DEFAULT '[Home]',
    what_changed TEXT NOT NULL DEFAULT '',
    files_changed_json TEXT NOT NULL DEFAULT '[]',
    handoff_report TEXT NOT NULL,
    pass_fail TEXT NOT NULL DEFAULT 'INFO',
    open_issues_json TEXT NOT NULL DEFAULT '[]',
    recommended_next_action TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (pipeline_id) REFERENCES pipelines(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_handoffs_pipeline_time
    ON handoffs (pipeline_id, created_at DESC);

CREATE TABLE IF NOT EXISTS system_mode (
    id TEXT PRIMARY KEY,
    current_mode TEXT NOT NULL,
    manual_override INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    grace_period_seconds INTEGER NOT NULL DEFAULT 300,
    last_project_activity_at TEXT,
    changed_by TEXT NOT NULL DEFAULT 'system',
    changed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    target_type TEXT NOT NULL,
    target_payload_json TEXT NOT NULL DEFAULT '{}',
    workspace TEXT NOT NULL DEFAULT '[Home]',
    priority INTEGER NOT NULL DEFAULT 20,
    allowed_modes_json TEXT NOT NULL DEFAULT '["DAILY_SCHEDULE"]',
    expression TEXT NOT NULL,
    expression_type TEXT NOT NULL DEFAULT 'interval',
    max_overlap INTEGER NOT NULL DEFAULT 1,
    retry_limit INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    next_run_at TEXT,
    last_status TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    request_id TEXT,
    status TEXT NOT NULL DEFAULT 'success',
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_events_time
    ON audit_events (created_at DESC);

CREATE TABLE IF NOT EXISTS sse_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    summary TEXT NOT NULL,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
