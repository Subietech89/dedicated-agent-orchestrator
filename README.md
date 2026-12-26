# Dedicated Agent Orchestrator

A private, extensible, provider-neutral AI orchestration control plane ("Brain") for coordinating local, remote, self-hosted, and cloud compute resources, sequential multi-agent pipelines, background jobs, and operational workflows.

> **Network posture:** Private LAN-first (optional remote/VPN access when explicitly opted in)
> **Version:** `0.2.0` (Workspace Studio, Build Blueprints, Agentic Builder, Media Generation, Preemption Auto-Resume, Read-Only Docker Manager & `agy` Failover Brain)

## Key Capabilities

- **Provider-Neutral Control Plane**: Clean interfaces (`ResourceProvider`, `PersistenceBackend`, `IdentityProvider`, `CallbackProvider`) so backends, databases, identity services, and deployment hosts can be replaced without rewriting core logic.
- **Authenticated OpenAI-Compatible Gateway**: `GET /v1/models` and `POST /v1/chat/completions` (streaming & non-streaming) with deterministic priority routing, least-loaded tie-breaking, per-resource concurrency & single-GPU-slot enforcement, safe pre-stream fallback, and strict no-retry-after-stream-start guarantees.
- **Multi-Provider Adapter Layer**: LocalAI, Ollama, LM Studio, generic OpenAI-compatible HTTP, plus opt-in cloud adapters (OpenAI, Anthropic, Gemini — **disabled by default**).
- **6-Step Add Remote Resource Workflow**: Register in `CONFIGURED` (disabled) → live validation (URL, DNS, reachability, TLS, auth, health, model discovery, capabilities) → review declared vs. observed capabilities → explicit activation.
- **Durable Jobs, Modes & Schedules**: SQLite WAL persistence with safe pre-migration backups + checksums, restart recovery, `DAILY_SCHEDULE` / `PROJECT_MODE` preemption with configurable idle grace period, and cron/interval schedules.
- **Sequential Multi-Agent Pipelines**: Baton-pass workflows (`Architect → Coder → Reviewer → Tester`) with persisted handoffs, human review gates, retry/pause/resume/cancel, workspace tags (`[Home]` / `[Work]`), and **"Where We Left Off"** continuity summaries.
- **Dedicated MCP Server**: 14 versioned, scope-checked, audited JSON-RPC 2.0 tools at `POST /mcp` (and standalone CLI mode) for `agy` and approved automation.
- **Dark Cyberpunk Mobile Dashboard**: Responsive React + TypeScript dashboard with SSE live telemetry (`Last-Event-ID` reconnect + polling fallback), all 16 primary views, and Galaxy S25 Ultra mobile friendliness.
- **Safe Deployment & Operations**: Multi-stage non-root Docker image, Compose templates (dev/staging/prod), read-only infrastructure verification, and explicit `install.sh`, `upgrade.sh`, `rollback.sh`, `backup.sh`, `restore.sh`, `verify.sh`, and `hivekeep-backup.sh` scripts.

## Quick Start (Local Development)

```bash
cp .env.example .env
make install
docker compose -f docker-compose.dev.yml up --build
```

Or run backend + mock provider directly:

```bash
make mock-provider   # terminal 1: http://localhost:8081
make dev             # terminal 2: http://localhost:8000
```

## Security & Infrastructure Guardrails

- **Never modifies infrastructure automatically**: Tailscale, Cloudflare, DNS, Caddy, Unbound, OPNsense, Omada, VLANs, DHCP, firewall rules, and Docker host settings are strictly out-of-band.
- **No Docker socket mounted**, no host root filesystem mounts, non-root container user.
- **Cloud routing disabled by default** (`ORCHESTRATOR_ALLOW_CLOUD_PROVIDERS=false`).
- **Centralized secret redaction** across structured logs, handoffs, audit details, and SSE events; provider credentials are encrypted at rest with Fernet.

## Documentation

- [Architecture](docs/architecture.md)
- [API Reference](docs/api.md)
- [MCP Server Tools](docs/mcp.md)
- [Provider Adapters](docs/adapters.md)
- [Configuration & Secrets](docs/configuration.md)
- [Security Boundaries](docs/security.md)
- [Backup & Restore](docs/backup-restore.md)
- [Deployment Guide](docs/deployment.md)
- [Operations Runbook](docs/operations-runbook.md)

## License

MIT — see [LICENSE](LICENSE).
