#!/usr/bin/env bash
# Generic On-Demand GPU Node Toggle Script (Linux / macOS)
# Calls Orchestrator pause/resume/drain/status endpoints using a scoped API key.
#
# Environment variables (overridden by CLI flags):
#   ORCHESTRATOR_URL          Base URL of the orchestrator (e.g. https://orchestrator.lan.example)
#   ORCHESTRATOR_API_KEY      Scoped API key (recommend: read,control)
#   ORCHESTRATOR_RESOURCE_ID  Target resource ID (e.g. node-2-gaming-pc)
#
# Usage:
#   gpu-node-toggle.sh [pause|resume|drain|drain-then-pause|toggle|status] [options]
#
# Options:
#   --url URL          Orchestrator base URL
#   --api-key KEY      API key (prefer ORCHESTRATOR_API_KEY env var)
#   --resource ID      Target resource ID
#   --reason TEXT      Reason recorded on pause/drain (default: "on-demand gaming/work toggle")
#   --timeout SEC      Max seconds to wait during drain-then-pause (default: 60)
#   --insecure         Pass -k to curl for self-signed LAN certificates
#   -h, --help         Show this help

set -euo pipefail

ACTION="${1:-status}"
if [[ "${ACTION}" == "-h" || "${ACTION}" == "--help" ]]; then
  sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
fi
if [[ $# -gt 0 ]]; then
  shift
fi

BASE_URL="${ORCHESTRATOR_URL:-}"
API_KEY="${ORCHESTRATOR_API_KEY:-}"
RESOURCE_ID="${ORCHESTRATOR_RESOURCE_ID:-}"
REASON="on-demand gaming/work toggle"
TIMEOUT=60
INSECURE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) BASE_URL="${2:-}"; shift 2 ;;
    --api-key) API_KEY="${2:-}"; shift 2 ;;
    --resource) RESOURCE_ID="${2:-}"; shift 2 ;;
    --reason) REASON="${2:-}"; shift 2 ;;
    --timeout) TIMEOUT="${2:-60}"; shift 2 ;;
    --insecure) INSECURE=1; shift ;;
    -h|--help)
      sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

BASE_URL="${BASE_URL%/}"
if [[ -z "${BASE_URL}" || -z "${API_KEY}" || -z "${RESOURCE_ID}" ]]; then
  echo "Error: ORCHESTRATOR_URL, ORCHESTRATOR_API_KEY, and ORCHESTRATOR_RESOURCE_ID are required." >&2
  exit 2
fi

CURL_OPTS=(-sS --fail-with-body -H "Authorization: Bearer ${API_KEY}" -H "Content-Type: application/json")
if [[ "${INSECURE}" -eq 1 ]]; then
  CURL_OPTS+=(-k)
fi

json_get() {
  local json="$1"
  local path="$2"
  if command -v jq >/dev/null 2>&1; then
    printf '%s' "${json}" | jq -r "(${path}) | if . == null then empty else tostring end"
  else
    python3 -c '
import json, sys
data = json.loads(sys.argv[1])
keys = sys.argv[2].lstrip(".").split(".")
cur = data
for k in keys:
    if isinstance(cur, dict):
        cur = cur.get(k)
    else:
        cur = None
        break
print("" if cur is None else ("true" if cur is True else ("false" if cur is False else cur)))
' "${json}" "${path}"
  fi
}

api_get() {
  curl "${CURL_OPTS[@]}" "${BASE_URL}/api/resources/${RESOURCE_ID}"
}

api_post() {
  local endpoint="$1"
  local body="${2:-}"
  if [[ -n "${body}" ]]; then
    curl "${CURL_OPTS[@]}" -X POST -d "${body}" "${BASE_URL}/api/resources/${RESOURCE_ID}/${endpoint}"
  else
    curl "${CURL_OPTS[@]}" -X POST "${BASE_URL}/api/resources/${RESOURCE_ID}/${endpoint}"
  fi
}

json_reason_body() {
  python3 -c 'import json, sys; print(json.dumps({"reason": sys.argv[1]}))' "${REASON}"
}

print_status() {
  local data="$1"
  local state paused active
  state="$(json_get "${data}" ".state")"
  paused="$(json_get "${data}" ".paused")"
  active="$(json_get "${data}" ".runtime_usage.active_requests")"
  printf 'resource=%s state=%s paused=%s active_requests=%s\n' \
    "${RESOURCE_ID}" "${state}" "${paused}" "${active:-0}"
}

case "${ACTION}" in
  status)
    resp="$(api_get)"
    print_status "${resp}"
    ;;
  pause)
    resp="$(api_post "pause" "$(json_reason_body)")"
    print_status "${resp}"
    ;;
  resume)
    resp="$(api_post "resume")"
    print_status "${resp}"
    ;;
  drain)
    resp="$(api_post "drain" "$(json_reason_body)")"
    print_status "${resp}"
    ;;
  drain-then-pause)
    api_post "drain" "$(json_reason_body)" >/dev/null
    echo "Draining ${RESOURCE_ID} (timeout ${TIMEOUT}s)..."
    deadline=$(( $(date +%s) + TIMEOUT ))
    while true; do
      resp="$(api_get)"
      active="$(json_get "${resp}" ".runtime_usage.active_requests")"
      active="${active:-0}"
      if [[ "${active}" == "0" ]]; then
        break
      fi
      if [[ "$(date +%s)" -ge "${deadline}" ]]; then
        echo "Drain timeout reached with ${active} active request(s); pausing anyway." >&2
        break
      fi
      sleep 2
    done
    resp="$(api_post "pause" "$(json_reason_body)")"
    print_status "${resp}"
    ;;
  toggle)
    resp="$(api_get)"
    paused="$(json_get "${resp}" ".paused")"
    if [[ "${paused}" == "true" ]]; then
      resp="$(api_post "resume")"
    else
      resp="$(api_post "pause" "$(json_reason_body)")"
    fi
    print_status "${resp}"
    ;;
  *)
    echo "Unknown action: ${ACTION} (expected: status|pause|resume|drain|drain-then-pause|toggle)" >&2
    exit 2
    ;;
esac
