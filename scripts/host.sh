#!/usr/bin/env bash
# Serve IncidentGPT on localhost.
#
# The console is a ClusterIP service, so reaching it means port-forwarding.
# Three forwards, not one: the console's own deep links point at
# GRAFANA_BASE (localhost:3000) and CHAOS_BASE (localhost:2333), so without
# those two every "view metrics / logs / traces" link on the page is dead.
#
# Each forward is supervised rather than launched once. kubectl port-forward
# dies silently when its target pod restarts -- it does not reconnect, and the
# page it was serving simply stops loading. That failure has already aborted
# two evaluation runs; a responder's console should not have the same weakness.
set -uo pipefail

CLUSTER_NAME="${CLUSTER_NAME:-incidentgpt}"
WITH_POSTGRES="${WITH_POSTGRES:-0}"

RED=$'\033[31m'; GREEN=$'\033[32m'; DIM=$'\033[2m'; BOLD=$'\033[1m'; OFF=$'\033[0m'

log()  { printf '%s\n' "$*"; }
fail() { printf '%s%s%s\n' "$RED" "$*" "$OFF" >&2; exit 1; }

# --- preflight ------------------------------------------------------

command -v kubectl >/dev/null 2>&1 || fail "kubectl not found on PATH."

if ! docker info >/dev/null 2>&1; then
  fail "Docker is not running. Start Docker Desktop, then re-run this script."
fi

if ! docker ps --filter "label=io.x-k8s.kind.cluster=${CLUSTER_NAME}" \
     --format '{{.Names}}' | grep -q .; then
  fail "No running kind nodes for cluster '${CLUSTER_NAME}'.
Start them with:  docker start ${CLUSTER_NAME}-control-plane ${CLUSTER_NAME}-worker ${CLUSTER_NAME}-worker2
Or create the cluster per docs/running-locally.md."
fi

printf '%s' "Waiting for the Kubernetes API "
for _ in $(seq 1 60); do
  kubectl get nodes >/dev/null 2>&1 && break
  printf '.'; sleep 2
done
kubectl get nodes >/dev/null 2>&1 \
  || fail $'\nThe API server did not come up. `kubectl cluster-info` will say more.'
log " ${GREEN}ok${OFF}"

# Readiness is checked against the Deployment, not just pod existence: a pod
# that is Running but failing its probe serves 503s, and reporting that as
# "hosted" would be the same confident-wrong-value failure this project keeps
# finding elsewhere.
printf '%s' "Waiting for incidentgpt-core "
if kubectl -n incidentgpt rollout status deploy/incidentgpt-core \
     --timeout=180s >/dev/null 2>&1; then
  log "${GREEN}ok${OFF}"
else
  log "${RED}not ready${OFF}"
  kubectl -n incidentgpt get pods -l app=incidentgpt-core
  fail "Core is not serving. Check its logs: kubectl -n incidentgpt logs deploy/incidentgpt-core"
fi

# --- forwards -------------------------------------------------------

PIDS=()
cleanup() {
  log ""
  log "${DIM}Stopping forwards...${OFF}"
  for pid in "${PIDS[@]:-}"; do kill "$pid" 2>/dev/null; done
  wait 2>/dev/null
  exit 0
}
trap cleanup INT TERM

# Restarts the forward whenever it exits, so a pod restart costs a few
# seconds of downtime instead of a dead page and no explanation.
supervise() {
  local ns="$1" svc="$2" ports="$3" label="$4"
  while true; do
    kubectl -n "$ns" port-forward "svc/$svc" "$ports" >/dev/null 2>&1
    printf '%s[%s] forward dropped, reconnecting%s\n' "$DIM" "$label" "$OFF"
    sleep 2
  done
}

start() {  # ns svc ports label
  if kubectl -n "$1" get "svc/$2" >/dev/null 2>&1; then
    supervise "$@" & PIDS+=("$!")
  else
    printf '%s[%s] service not installed, skipping%s\n' "$DIM" "$4" "$OFF"
  fi
}

start incidentgpt incidentgpt-core 8000:8000 core
start monitoring  kps-grafana      3000:80   grafana
start chaos-mesh  chaos-dashboard  2333:2333 chaos
[ "$WITH_POSTGRES" = "1" ] && start incidentgpt postgres 5432:5432 postgres

# Don't claim a URL works before it does -- the forward takes a moment to bind.
printf '%s' "Opening ports "
for _ in $(seq 1 30); do
  curl -sf http://localhost:8000/health >/dev/null 2>&1 && break
  printf '.'; sleep 1
done
if curl -sf http://localhost:8000/health >/dev/null 2>&1; then
  log " ${GREEN}ok${OFF}"
else
  log " ${RED}core is not answering on :8000${OFF}"
fi

log ""
log "  ${BOLD}Triage console   http://localhost:8000${OFF}"
log "  ${DIM}Incident history http://localhost:8000/ui${OFF}"
log "  ${DIM}API reference    http://localhost:8000/docs${OFF}"
log "  ${DIM}Grafana          http://localhost:3000  (admin / admin)${OFF}"
log "  ${DIM}Chaos Mesh       http://localhost:2333${OFF}"
log ""
log "${DIM}Ctrl-C to stop.${OFF}"

wait
