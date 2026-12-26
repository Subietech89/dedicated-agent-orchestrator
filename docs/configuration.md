# Configuration & Secrets

## Layers
1. **Deployment config**: Environment variables prefixed with `ORCHESTRATOR_` (see `.env.example`).
2. **Runtime config**: Stored in SQLite (resources, models, aliases, schedules, personas, mode policy). Exportable safely via `GET /api/settings/export` (zero secrets/hashes).
3. **Secrets**: Encrypted at rest with Fernet (`ORCHESTRATOR_SECRET_KEY`), never logged, never displayed after creation, and scrubbed from audit records, handoffs, and SSE events via `SecretRedactor`.

## Defaults
- `ORCHESTRATOR_ALLOW_CLOUD_PROVIDERS=false`
- `ORCHESTRATOR_LOG_PROMPTS=false`
- `ORCHESTRATOR_HEALTH_INTERVAL_SECONDS=20`
- `ORCHESTRATOR_MODE_GRACE_PERIOD_SECONDS=300`
