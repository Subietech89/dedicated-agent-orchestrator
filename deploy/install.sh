#!/usr/bin/env bash
set -euo pipefail

# Pre-flight install script. Does NOT modify Tailscale, Cloudflare, Caddy, Unbound, or OPNsense.
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
ENV_FILE="${ENV_FILE:-.env}"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "[install] ERROR: ${ENV_FILE} not found. Copy .env.example to .env and configure secrets first." >&2
  exit 1
fi

if grep -q "change-me-in-production" "${ENV_FILE}"; then
  echo "[install] ERROR: Placeholder ORCHESTRATOR_SECRET_KEY detected in ${ENV_FILE}." >&2
  exit 1
fi

if grep -q "change-me-local-admin-password" "${ENV_FILE}"; then
  echo "[install] ERROR: Placeholder ORCHESTRATOR_ADMIN_PASSWORD detected in ${ENV_FILE}." >&2
  exit 1
fi

echo "[install] Validating Docker Compose config..."
docker compose -f "${COMPOSE_FILE}" config >/dev/null

echo "[install] Building and starting orchestrator..."
docker compose -f "${COMPOSE_FILE}" up -d --build

echo "[install] Waiting for /health..."
for i in $(seq 1 15); do
  if docker exec orchestrator python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" >/dev/null 2>&1; then
    echo "[install] Orchestrator is healthy!"
    echo "[install] Next: configure Caddy/DNS manually using deploy/caddy/Caddyfile.example and run ./deploy/verify.sh"
    exit 0
  fi
  sleep 2
done

echo "[install] ERROR: Orchestrator did not become healthy in time." >&2
exit 1
