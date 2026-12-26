# Dedicated Agent Orchestrator

A private, extensible, provider-neutral AI orchestration control plane ("Brain") for coordinating local, remote, self-hosted, and cloud compute resources, sequential multi-agent pipelines, background jobs, and operational workflows.

> **Network posture:** Private LAN-first (optional remote/VPN access when explicitly opted in)
> **Version:** `0.3.0` (Workspace Studio, Failover Brain, Generic OIDC SSO, Persisted Webhooks + JobWorker, Declarative YAML/JSON Import, GPU Node Toggle Scripts & Optional Node.js Runtime)

## Key Capabilities

- **Provider-Neutral Control Plane**: Clean interfaces (`ResourceProvider`, `PersistenceBackend`, `IdentityProvider`, `CallbackProvider`) so backends, databases, identity services, and deployment hosts can be replaced without rewriting core logic.
- **Workspace Studio & Failover Brain**: 3-pane desktop / tabbed mobile project studio with 6 curated scaffolds (`scaffolds/`), sandboxed file manager, agentic builder runtime, multimodal media generation (`LocalAI` + `ComfyUI`), read-only `docker-socket-proxy` diagnostics with approval-gated proposals, and persistent Brain Memory (`KnowledgeService`).
- **True Background Preemption & Auto-Resume**: Engaging `PROJECT_MODE` pauses queued background jobs so project/gaming work gets full GPU resources, then automatically re-queues them when returning to `DAILY_SCHEDULE`.
- **Authenticated OpenAI-Compatible Gateway**: `GET /v1/models`, `POST /v1/chat/completions`, and `POST /v1/images/generations` with deterministic priority routing, least-loaded tie-breaking, per-resource concurrency & single-GPU-slot enforcement, safe pre-stream fallback, and strict no-retry-after-stream-start guarantees.
- **Multi-Provider Adapter Layer**: LocalAI, Ollama, LM Studio, ComfyUI, generic OpenAI-compatible HTTP, plus opt-in cloud adapters (OpenAI, Anthropic, Gemini — **disabled by default**).
- **6-Step Add Remote Resource Workflow**: Register in `CONFIGURED` (disabled) → live validation → review declared vs. observed capabilities → explicit activation.
- **Durable Jobs, `JobWorker` & Persisted Webhooks**: SQLite WAL persistence with safe pre-migration backups + checksums, restart recovery, cron/interval schedules, background `JobWorker` (`llm_chat` & `pipeline` jobs), and HMAC-signed persisted webhook callbacks (`callback_deliveries`) with allowlist/SSRF protection and retry UI.
- **Generic OIDC SSO**: Standards-compliant **Authorization Code + PKCE (`S256`) + JWKS** SSO working with Pocket ID, Authentik, Authelia, or Keycloak — with local admin password login kept as break-glass fallback and machine API/MCP keys completely independent.
- **Declarative Config Import**: Idempotent YAML/JSON import (`resources.yaml`, `pipelines.yaml`, or secret-free JSON exports) via `POST /api/settings/import`, UI Settings tab, or startup `ORCHESTRATOR_BOOTSTRAP_CONFIG_DIR` (rejects plaintext secrets).
- **On-Demand GPU Node Scripts**: Cross-platform `deploy/gpu-node-toggle.sh` (Linux/macOS) and `deploy/gpu-node-toggle.ps1` (Windows) supporting `status`, `pause`, `drain`, `drain-then-pause`, `resume`, and `toggle` with a scoped `control` API key.
- **Dedicated MCP Server**: 19 versioned, scope-checked, audited JSON-RPC 2.0 tools at `POST /mcp` (and standalone CLI mode).
- **Dark Cyberpunk Mobile Dashboard**: Responsive React + TypeScript dashboard with SSE live telemetry (`Last-Event-ID` reconnect + polling fallback) and zero external CDNs.

## Quick Start (Local Development)

```bash
cp .env.example .env
make install
docker compose -f docker-compose.dev.yml up --build
```

To include Node.js 22 / `npm` / `npx` inside the runtime image for JS/TS workspace builds:

```bash
ORCHESTRATOR_INCLUDE_NODE=true docker compose up --build
# or:
docker build --build-arg INCLUDE_NODE=true -t dedicated-agent-orchestrator:0.3.0-node .
```

Or run backend + mock provider directly:

```bash
make mock-provider   # terminal 1: http://localhost:8081
make dev             # terminal 2: http://localhost:8000
```

## Security & Infrastructure Guardrails

- **Never modifies infrastructure automatically**: Tailscale, Cloudflare, DNS, Caddy, Unbound, OPNsense, Omada, VLANs, DHCP, firewall rules, and Docker host settings are strictly out-of-band.
- **No raw Docker socket mounted** (only optional read-only `docker-socket-proxy` with `POST=0`), no host root filesystem mounts, non-root container user.
- **Cloud routing disabled by default** (`ORCHESTRATOR_ALLOW_CLOUD_PROVIDERS=false`).
- **Centralized secret redaction** across structured logs, handoffs, audit details, and SSE events; provider credentials are encrypted at rest with Fernet.

## Documentation

- [OIDC SSO Setup](docs/OIDC_SSO.md)
- [GPU Node Toggle Scripts](docs/GPU_NODE_SCRIPTS.md)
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
