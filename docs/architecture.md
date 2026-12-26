# Architecture

The Dedicated Agent Orchestrator is organized into four strict layers:

1. **Clients**: Dashboard (React/Vite), OpenAI-compatible applications, Marcus, `agy` (via MCP), and future `jarvis`/embedded projects.
2. **Orchestrator Core (`app/`)**: Auth & scopes, OpenAI-compatible gateway, resource & model registries, deterministic router & GPU-slot queue, durable jobs, sequential pipeline runner, mode controller (`DAILY_SCHEDULE` / `PROJECT_MODE`), scheduler, MCP server, event bus, audit service, and persistence abstraction.
3. **Adapters (`app/adapters/`)**: `ResourceProvider` implementations for `localai`, `ollama`, `lmstudio`, `openai_compatible`, and opt-in cloud stubs (`openai`, `anthropic`, `gemini`).
4. **Resources**: Local Docker services, LAN servers, optional remote/VPN nodes, gaming PC, and opt-in cloud APIs.

## Provider-Neutral Interfaces

- `ResourceProvider` (`app/adapters/base.py`)
- `PersistenceBackend` (`app/database/base.py`)
- `IdentityProvider` (`app/auth/base.py`)
- `CallbackProvider` (`app/callbacks/base.py`)
