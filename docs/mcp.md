# MCP Server (`POST /mcp`)

The dedicated MCP JSON-RPC 2.0 server accepts **only** dedicated MCP credentials (`mcp_...`). Every mutating call is scope-checked and audited.

| Tool | Access | Scope | Purpose |
|---|---|---|---|
| `orchestrator.get_status` | read | `read` | Health, mode, resource counts, queue summary, models |
| `orchestrator.list_resources` | read | `read` | List registered compute resources |
| `orchestrator.validate_resource` | write | `control` | Validate endpoint and discover models/capabilities |
| `orchestrator.pause_resource` | write | `control` | Block new routed work on a resource |
| `orchestrator.resume_resource` | write | `control` | Resume a paused/draining resource |
| `orchestrator.get_mode` | read | `read` | Inspect current mode and override state |
| `orchestrator.set_mode` | write | `control` | Switch `DAILY_SCHEDULE` / `PROJECT_MODE` |
| `orchestrator.submit_pipeline` | write | `execute` | Launch sequential pipeline |
| `orchestrator.get_pipeline` | read | `read` | Read pipeline status, steps, and handoffs |
| `orchestrator.list_handoffs` | read | `read` | List redacted handoff records |
| `orchestrator.post_handoff` | write | `execute` | Append structured handoff report |
| `orchestrator.pause_pipeline` | write | `control` | Pause running/queued pipeline |
| `orchestrator.resume_pipeline` | write | `control` | Resume paused pipeline |
| `orchestrator.retry_pipeline_step` | write | `control` | Retry failed or specified step |

Standalone mode: `python -m app.mcp` (listens on `MCP_PORT`, default `8001`).
