#!/usr/bin/env bash
set -euo pipefail

# Verify checksum, stop container, restore SQLite DB, clear WAL/SHM, restart & verify health.
BACKUP_FILE="${1:-}"
CONTAINER_NAME="${CONTAINER_NAME:-orchestrator}"
DB_PATH_IN_CONTAINER="${DB_PATH_IN_CONTAINER:-/data/orchestrator.db}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"

if [[ -z "${BACKUP_FILE}" || ! -f "${BACKUP_FILE}" ]]; then
  echo "Usage: $0 <path-to-backup.db>" >&2
  exit 1
fi

if [[ -f "${BACKUP_FILE}.sha256" ]]; then
  echo "[restore] Verifying SHA-256 checksum..."
  (cd "$(dirname "${BACKUP_FILE}")" && sha256sum -c "$(basename "${BACKUP_FILE}.sha256")")
else
  echo "[restore] WARNING: no .sha256 file found alongside ${BACKUP_FILE}" >&2
fi

echo "[restore] Stopping ${CONTAINER_NAME}..."
docker compose -f "${COMPOSE_FILE}" stop "${CONTAINER_NAME}"

DATA_VOLUME="$(docker inspect "${CONTAINER_NAME}" --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}')"
if [[ -z "${DATA_VOLUME}" ]]; then
  echo "[restore] ERROR: could not resolve /data Docker volume name" >&2
  exit 1
fi

echo "[restore] Restoring ${BACKUP_FILE} into volume ${DATA_VOLUME}..."
docker run --rm \
  -v "${DATA_VOLUME}:/data" \
  -v "$(cd "$(dirname "${BACKUP_FILE}")" && pwd):/backup:ro" \
  alpine sh -c "rm -f /data/orchestrator.db-wal /data/orchestrator.db-shm && cp /backup/$(basename "${BACKUP_FILE}") /data/orchestrator.db && chown 10001:10001 /data/orchestrator.db"

echo "[restore] Starting ${CONTAINER_NAME}..."
docker compose -f "${COMPOSE_FILE}" start "${CONTAINER_NAME}"
echo "[restore] Waiting for health check..."
sleep 4
docker exec "${CONTAINER_NAME}" python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())"
echo "[restore] Restore completed cleanly."
