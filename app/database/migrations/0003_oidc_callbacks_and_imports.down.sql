-- Rollback migration 0003: Drop OIDC state, callback deliveries, and added columns.

DROP INDEX IF EXISTS idx_users_idp_subject;
DROP INDEX IF EXISTS idx_callback_deliveries_target;
DROP INDEX IF EXISTS idx_callback_deliveries_status;
DROP TABLE IF EXISTS callback_deliveries;
DROP TABLE IF EXISTS oidc_auth_states;

ALTER TABLE jobs DROP COLUMN callback_url;
ALTER TABLE jobs DROP COLUMN result_json;
ALTER TABLE pipelines DROP COLUMN callback_url;
