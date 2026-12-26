#!/usr/bin/env bash
set -euo pipefail

# Read-only verification script (never mutates DNS, Caddy, VPN, firewall, or Docker config).
BASE_URL="${1:-http://127.0.0.1:8000}"

if [[ -n "${ORCHESTRATOR_VERIFY_HOSTNAME:-}" ]]; then
  HOSTNAME_CHECK="${ORCHESTRATOR_VERIFY_HOSTNAME}"
else
  HOSTNAME_CHECK="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.urlparse(sys.argv[1]).hostname or "localhost")' "${BASE_URL}")"
fi

echo "[verify] Checking liveness endpoint ${BASE_URL}/health ..."
HEALTH="$(curl -sfS "${BASE_URL}/health")"
echo "[verify] /health -> ${HEALTH}"

echo "[verify] Verifying unauthenticated /v1/models is rejected (expect 401)..."
STATUS_CODE="$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}/v1/models")"
if [[ "${STATUS_CODE}" != "401" ]]; then
  echo "[verify] ERROR: Expected HTTP 401 on unauthenticated /v1/models, got ${STATUS_CODE}" >&2
  exit 1
fi
echo "[verify] Unauthenticated /v1/models properly rejected (401)"

echo "[verify] Verifying unauthenticated /mcp is rejected (expect 401)..."
MCP_CODE="$(curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "${BASE_URL}/mcp")"
if [[ "${MCP_CODE}" != "401" ]]; then
  echo "[verify] ERROR: Expected HTTP 401 on unauthenticated /mcp, got ${MCP_CODE}" >&2
  exit 1
fi
echo "[verify] Unauthenticated /mcp properly rejected (401)"

echo "[verify] Advisory DNS check for ${HOSTNAME_CHECK}:"
getent hosts "${HOSTNAME_CHECK}" || echo "[verify] (INFO) ${HOSTNAME_CHECK} does not resolve in this environment"

echo "[verify] All automated read-only checks passed."
