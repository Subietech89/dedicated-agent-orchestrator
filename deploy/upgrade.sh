#!/usr/bin/env bash
set -euo pipefail

# Section 26.3 Upgrade workflow preserving the prior image tag until smoke checks pass.
NEW_TAG="${1:-}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
IMAGE_NAME="${IMAGE_NAME:-dedicated-agent-orchestrator}"

if [[ -z "${NEW_TAG}" ]]; then
  echo "Usage: $0 <new-version-tag>" >&2
  exit 1
fi

PREV_IMAGE="$(docker inspect orchestrator --format '{{.Config.Image}}' 2>/dev/null || echo "")"
echo "[upgrade] Previous image: ${PREV_IMAGE:-none}"
if [[ -n "${PREV_IMAGE}" ]]; then
  echo "${PREV_IMAGE}" > .previous_orchestrator_image
fi

echo "[upgrade] Step 1/4: Creating pre-upgrade backup..."
./deploy/backup.sh "pre-upgrade-${NEW_TAG}"

echo "[upgrade] Step 2/4: Building/pulling ${IMAGE_NAME}:${NEW_TAG}..."
ORCHESTRATOR_IMAGE_TAG="${NEW_TAG}" docker compose -f "${COMPOSE_FILE}" build

echo "[upgrade] Step 3/4: Restarting container with ${IMAGE_NAME}:${NEW_TAG}..."
ORCHESTRATOR_IMAGE_TAG="${NEW_TAG}" docker compose -f "${COMPOSE_FILE}" up -d

echo "[upgrade] Step 4/4: Running health verification..."
sleep 4
./deploy/verify.sh "${ORCHESTRATOR_VERIFY_URL:-http://127.0.0.1:8000}"

echo "[upgrade] Upgrade to ${IMAGE_NAME}:${NEW_TAG} verified successfully!"
