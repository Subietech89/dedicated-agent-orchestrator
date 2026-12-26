-- Rollback for migration 0001: drop all application tables except schema_migrations.

DROP TABLE IF EXISTS config_history;
DROP TABLE IF EXISTS settings;
DROP TABLE IF EXISTS sse_events;
DROP TABLE IF EXISTS audit_events;
DROP TABLE IF EXISTS schedules;
DROP TABLE IF EXISTS system_mode;
DROP TABLE IF EXISTS handoffs;
DROP TABLE IF EXISTS pipeline_steps;
DROP TABLE IF EXISTS pipelines;
DROP TABLE IF EXISTS personas;
DROP TABLE IF EXISTS jobs;
DROP TABLE IF EXISTS health_results;
DROP TABLE IF EXISTS model_aliases;
DROP TABLE IF EXISTS models;
DROP TABLE IF EXISTS resources;
DROP TABLE IF EXISTS workspaces;
DROP TABLE IF EXISTS provider_credentials;
DROP TABLE IF EXISTS mcp_credentials;
DROP TABLE IF EXISTS api_keys;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS users;
