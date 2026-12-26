# Security Boundaries

- **Non-root container**: Runs as UID `10001` (`orchestrator`), no Docker socket, no host filesystem mounts.
- **No silent infrastructure edits**: `InfrastructureGuardrail` forbids automatic mutations of Tailscale, Cloudflare, DNS, Caddy, Unbound, OPNsense, Omada, VLANs, DHCP, routers, firewalls, Docker socket, or host filesystem.
- **Strict auth separation**: Human session cookies (`HttpOnly`, `SameSite=Lax`, configurable `Secure`), machine API keys (`orch_...`), and dedicated MCP credentials (`mcp_...`).
- **Rate limiting**: Sliding-window lockout on repeated failed logins.
- **Prompt privacy**: Prompts are NOT stored in job payloads by default (`ORCHESTRATOR_LOG_PROMPTS=false`).
- **SSRF protection**: Callback destinations must pass non-private IP checks and an explicit allowlist.
- **Cloud privacy**: Cloud adapters are disabled globally by default and require explicit opt-in.
