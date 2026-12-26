#!/usr/bin/env bash
set -euo pipefail

# Timestamped backup of Orchestrator SQLite DB + checksum + retention pruning.
BACKUP_DIR="${BACKUP_DIR:-./backups}"
CONTAINER_NAME="${CONTAINER_NAME:-orchestrator}"
DB_PATH_IN_CONTAINER="${DB_PATH_IN_CONTAINER:-/data/orchestrator.db}"
RETENTION_COUNT="${RETENTION_COUNT:-14}"
LABEL="${1:-manual}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/orchestrator-${LABEL}-${STAMP}.db"

mkdir -p "${BACKUP_DIR}"

echo "[backup] Creating consistent SQLite backup -> ${OUT_FILE}"
docker exec "${CONTAINER_NAME}" python -c "
import sqlite3, sys
src = sqlite3.connect('${DB_PATH_IN_CONTAINER}', timeout=10.0)
dst = sqlite3.connect('/tmp/orch_backup.db')
src.backup(dst)
dst.commit()
dst.close()
src.close()
"
docker cp "${CONTAINER_NAME}:/tmp/orch_backup.db" "${OUT_FILE}"
docker exec "${CONTAINER_NAME}" rm -f /tmp/orch_backup.db

sha256sum "${OUT_FILE}" > "${OUT_FILE}.sha256"
echo "[backup] Checksum written: ${OUT_FILE}.sha256"

# Write metadata JSON
cat > "${OUT_FILE}.meta.json" <<EOF
{
  "backup_file": "$(basename "${OUT_FILE}")",
  "label": "${LABEL}",
  "created_at": "${STAMP}",
  "container": "${CONTAINER_NAME}"
}
EOF

# Retain newest N backups
mapfile -t OLD_BACKUPS < <(ls -1t "${BACKUP_DIR}"/orchestrator-*.db 2>/dev/null | tail -n +"$((RETENTION_COUNT + 1))" || true)
for f in "${OLD_BACKUPS[@]}"; do
  echo "[backup] Pruning old backup: ${f}"
  rm -f "${f}" "${f}.sha256" "${f}.meta.json"
done

echo "[backup] Completed successfully: ${OUT_FILE}"
