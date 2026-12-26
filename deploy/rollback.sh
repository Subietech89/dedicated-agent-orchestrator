#!/usr/bin/env bash
set -euo pipefail

# Section 26.4 Rollback workflow: preserves failed logs, restores previous image and optional DB backup.
PREV_IMAGE_FILE=".previous_orchestrator_image"
BACKUP_TO_RESTORE="${1:-}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
LOG_OUT="./rollback-logs-$(date -u +%Y%m%dT%H%M%SZ).log"

echo "[rollback] Preserving logs from failed release -> ${LOG_OUT}"
docker logs orchestrator > "${LOG_OUT}" 2>&1 || true

if [[ ! -f "${PREV_IMAGE_FILE}" ]]; then
  echo "[rollback] ERROR: ${PREV_IMAGE_FILE} not found; specify ORCHESTRATOR_IMAGE_TAG manually." >&2
  exit 1
fi

PREV_IMAGE="$(cat "${PREV_IMAGE_FILE}")"
PREV_TAG="${PREV_IMAGE##*:}"
echo "[rollback] Rolling back to image: ${PREV_IMAGE} (tag=${PREV_TAG})"
ORCHESTRATOR_IMAGE_TAG="${PREV_TAG}" docker compose -f "${COMPOSE_FILE}" up -d --no-build

if [[ -n "${BACKUP_TO_RESTORE}" ]]; then
  echo "[rollback] Restoring database backup: ${BACKUP_TO_RESTORE}"
  ./deploy/restore.sh "${BACKUP_TO_RESTORE}"
fi

echo "[rollback] Checking health..."
sleep 4
docker exec orchestrator python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())"
echo "[rollback] Rollback completed. Review preserved logs: ${LOG_OUT}"
