# API Reference

All endpoints except `GET /health` and `POST /api/auth/login` require authentication via session cookie, `Authorization: Bearer orch_...`, or `X-API-Key`.

## OpenAI-Compatible Gateway
- `GET /v1/models` (`read`) — returns only currently available models on healthy, enabled, unpaused resources (plus valid aliases).
- `POST /v1/chat/completions` (`execute`) — streaming and non-streaming chat completions with deterministic priority routing, GPU slot limits, pre-stream fallback, and strict no-retry-after-stream-start guarantees.

## System & Control Plane
- `GET /health` (unauthenticated)
- `GET /api/status` (`read`)
- `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`
- `GET/POST /api/auth/api-keys`, `POST /api/auth/api-keys/{id}/{revoke,rotate}` (`admin`)
- `GET/POST /api/auth/mcp-credentials`, `POST /api/auth/mcp-credentials/{id}/{revoke,rotate}` (`admin`)
- `GET/POST /api/resources`, `GET/PATCH /api/resources/{id}`, `POST /api/resources/{id}/{validate,activate,pause,resume,drain,disable}`
- `GET/PATCH /api/models`, `POST/DELETE /api/models/aliases`
- `GET/POST /api/jobs`, `GET /api/jobs/{id}`, `POST /api/jobs/{id}/{pause,resume,cancel,retry}`
- `GET/POST /api/pipelines`, `GET /api/pipelines/{id}`, `POST /api/pipelines/{id}/{pause,resume,cancel,retry,approve}`
- `GET/POST /api/pipelines/{id}/handoffs`, `GET /api/pipelines/{id}/summary`, `GET /api/continuity`
- `GET/POST /api/mode`
- `GET/POST/PATCH/DELETE /api/schedules`
- `GET/POST /api/personas`
- `GET /api/events` (SSE with `Last-Event-ID` replay), `GET /api/events/history` (polling fallback)
- `GET /api/audit`
- `GET /api/settings`, `GET /api/settings/export`
- `POST /api/network/verify` (read-only advisory DNS/HTTP check)
