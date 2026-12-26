#!/usr/bin/env bash
set -euo pipefail

# Section 26.2 Safe Hivekeep inspection, stop, volume backup, checksum, and listing verification.
# This script NEVER removes Hivekeep — remove it manually only after verifying the orchestrator.
HIVEKEEP_CONTAINER="${1:-hivekeep}"
OUT_DIR="${BACKUP_DIR:-./backups/hivekeep-$(date -u +%Y%m%dT%H%M%SZ)}"

mkdir -p "${OUT_DIR}"

echo "[hivekeep-backup] Inspecting container '${HIVEKEEP_CONTAINER}'..."
docker inspect "${HIVEKEEP_CONTAINER}" > "${OUT_DIR}/container-inspect.json"

echo "[hivekeep-backup] Recording volume mounts..."
docker inspect "${HIVEKEEP_CONTAINER}" --format '{{json .Mounts}}' > "${OUT_DIR}/mounts.json"

VOLUMES="$(docker inspect "${HIVEKEEP_CONTAINER}" --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{"\n"}}{{end}}{{end}}')"

echo "[hivekeep-backup] Stopping '${HIVEKEEP_CONTAINER}' cleanly..."
docker stop "${HIVEKEEP_CONTAINER}"

for VOL in ${VOLUMES}; do
  echo "[hivekeep-backup] Backing up volume: ${VOL}"
  ARCHIVE="${OUT_DIR}/${VOL}.tar.gz"
  docker run --rm -v "${VOL}:/source:ro" -v "$(cd "${OUT_DIR}" && pwd):/backup" alpine \
    tar -czf "/backup/${VOL}.tar.gz" -C /source .
  sha256sum "${ARCHIVE}" > "${ARCHIVE}.sha256"
  tar -tzf "${ARCHIVE}" | head -n 20 > "${ARCHIVE}.listing.txt"
done

echo "[hivekeep-backup] Backup saved in ${OUT_DIR}."
echo "[hivekeep-backup] Reminder: preserve old Caddy/Unbound config and DO NOT remove Hivekeep until orchestrator is verified."
