-- Migration 0003: Persisted webhook callback deliveries, OIDC PKCE state, and job/pipeline callback columns.

CREATE TABLE IF NOT EXISTS callback_deliveries (
    id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    destination_url TEXT NOT NULL,
    idempotency_key TEXT,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    status_code INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_callback_deliveries_target
    ON callback_deliveries (target_type, target_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_callback_deliveries_status
    ON callback_deliveries (status, updated_at DESC);

CREATE TABLE IF NOT EXISTS oidc_auth_states (
    state TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    code_verifier TEXT NOT NULL,
    redirect_to TEXT NOT NULL DEFAULT '/',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

ALTER TABLE jobs ADD COLUMN callback_url TEXT;
ALTER TABLE jobs ADD COLUMN result_json TEXT;
ALTER TABLE pipelines ADD COLUMN callback_url TEXT;

CREATE INDEX IF NOT EXISTS idx_users_idp_subject
    ON users (identity_provider, external_subject);
