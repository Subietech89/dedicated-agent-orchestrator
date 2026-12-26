# Provider Adapters

Built-in adapters registered in `app/adapters/registry.py`:
- `localai` — `/readyz` health (falls back to `/v1/models`), OpenAI-compatible chat & streaming.
- `ollama` — `/api/version` health, `/api/tags` discovery, OpenAI-compatible chat & streaming.
- `lmstudio` — `/v1/models` health & discovery, OpenAI-compatible chat & streaming.
- `openai_compatible` — generic OpenAI-compatible HTTP endpoint.
- `openai`, `anthropic`, `gemini` — cloud adapters flagged `is_cloud=True` and **blocked by default** unless `ORCHESTRATOR_ALLOW_CLOUD_PROVIDERS=true` and explicitly allowed per workspace/request.

New adapters implement `ResourceProvider` in `app/adapters/base.py` and register via `AdapterRegistry.register()`.
