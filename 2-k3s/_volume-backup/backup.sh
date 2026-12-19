#!/bin/sh
# Nightly restic backup of one volume. Spec: docs/superpowers/specs/2026-12-06-volume-backups-design.md
set -eu
umask 077

: "${MODE:?}" "${NAMESPACE:?}" "${PVC:?}" "${MOUNT:?}" "${REPO_BASE:?}"
WORK=${WORK:-/work}
EXCLUDES=${EXCLUDES:-}
mkdir -p "$WORK/tmp" "$WORK/cache"
export TMPDIR="$WORK/tmp" HOME="$WORK" RESTIC_CACHE_DIR="$WORK/cache"
export RESTIC_REPOSITORY="$REPO_BASE/$NAMESPACE/$PVC"
export PATH="/tools:$PATH"

child=""
paused=false
watchdog=""
snapshot=""
finalize=false
stopped=false

log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }

stop_child() {
  [ -n "$child" ] || return 0
  kill -TERM "$child" 2>/dev/null || true
  i=0
  while kill -0 "$child" 2>/dev/null && [ "$i" -lt 10 ]; do sleep 1; i=$((i + 1)); done
  kill -KILL "$child" 2>/dev/null || true
  wait "$child" 2>/dev/null || true
  child=""
}

# Runs a long step in the background so TERM reaches the trap at once; returns its exit code.
bg() {
  "$@" &
  child=$!
  rc=0
  wait "$child" || rc=$?
  child=""
  return "$rc"
}

kube() { timeout -k 1 10 kubectl --request-timeout=5s -n "$NAMESPACE" "$@"; }

replicas() {
  out=$(kube get deployment "$DEPLOYMENT" --subresource=scale -o 'jsonpath={.spec.replicas}') || return 1
  printf '%s\n' "${out:-0}"
}

scale() {
  from=$1 to=$2
  kube scale "deployment/$DEPLOYMENT" "--current-replicas=$from" "--replicas=$to" >/dev/null 2>"$WORK/scale.err"
}

live_pods() {
  out=$(kube get pods -l "$SELECTOR" -o 'jsonpath={range .items[*]}{.status.phase}{"\n"}{end}') || return 1
  printf '%s\n' "$out" | grep -cvE '^(Succeeded|Failed|)$' || true
}

resume() {
  attempt=1
  while [ "$attempt" -le 3 ]; do
    if scale 0 "$REPLICAS"; then paused=false; log "resumed $DEPLOYMENT"; return 0; fi
    now=$(replicas) || now=""
    if [ "$now" = "$REPLICAS" ]; then
      paused=false
      # A first resume that finds the app already up means the stop never landed.
      if [ "$stopped" = true ] || [ "$attempt" -gt 1 ]; then log "resumed $DEPLOYMENT"; else log "$DEPLOYMENT was never stopped; still at $REPLICAS"; fi
      return 0
    fi
    if [ -n "$now" ] && [ "$now" != 0 ]; then
      paused=false
      log "ERROR: $DEPLOYMENT replicas changed to $now by someone else; left as found"
      return 1
    fi
    [ "$attempt" -lt 3 ] && sleep 2
    attempt=$((attempt + 1))
  done
  log "ERROR: resume of $DEPLOYMENT failed; scale it to $REPLICAS"
  return 1
}

cleanup() {
  rc=$?
  trap - EXIT TERM INT
  [ -n "$watchdog" ] && kill "$watchdog" 2>/dev/null || true
  stop_child
  if [ "$paused" = true ]; then resume || rc=1; fi
  # A backup that ran but was neither tagged nor forgotten: forget whatever snapshot restic wrote.
  if [ "$finalize" = true ]; then forget "$(snapshot_id 2>/dev/null || true)"; rc=1; fi
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 143' TERM INT

write_kubeconfig() {
  export KUBECONFIG="$WORK/kubeconfig"
  cat >"$KUBECONFIG" <<EOF
apiVersion: v1
kind: Config
clusters:
- name: local
  cluster:
    server: https://${KUBERNETES_SERVICE_HOST:?}:${KUBERNETES_SERVICE_PORT:?}
    certificate-authority: /var/run/secrets/kubernetes.io/serviceaccount/ca.crt
users:
- name: backup
  user:
    tokenFile: /var/run/secrets/kubernetes.io/serviceaccount/token
contexts:
- name: backup
  context: {cluster: local, user: backup, namespace: $NAMESPACE}
current-context: backup
EOF
}

preflight() {
  rc=0
  restic --no-lock cat config >/dev/null 2>&1 || rc=$?
  if [ "$rc" = 10 ]; then
    restic init >/dev/null
  elif [ "$rc" != 0 ]; then
    log "ERROR: repository check failed (restic exit $rc)"
    return 1
  fi
  restic unlock >/dev/null
}

in_window() {
  [ "${IGNORE_START:-0}" = 1 ] && return 0
  now=$(date -u +%H:%M)
  n=$(( $(echo "$now" | cut -d: -f1 | sed 's/^0//') * 60 + $(echo "$now" | cut -d: -f2 | sed 's/^0//') ))
  s=$(( $(echo "$START" | cut -d: -f1 | sed 's/^0//') * 60 + $(echo "$START" | cut -d: -f2 | sed 's/^0//') ))
  [ "$n" -ge "$s" ] && [ "$n" -le $((s + 2)) ]
}

# EXCLUDES holds names (any depth below MOUNT) and /paths (from MOUNT); render.py allows only forms restic and find agree on.
write_manifest() {
  cd "$MOUNT"
  set -f --
  for e in $EXCLUDES; do
    case $e in /*) set -- "$@" -path ".$e" -prune -o ;; *) set -- "$@" -name "$e" -prune -o ;; esac
  done
  set +f
  stat -c 'entry %F %u %g %a %N' . >"$WORK/manifest.root"
  find . -mindepth 1 -xdev -path ./lost+found -prune -o "$@" ! -type s ! -type p ! -type b ! -type c -exec stat -c 'entry %F %u %g %a %N' {} + >"$WORK/manifest.entries"
  find . -mindepth 1 -xdev -path ./lost+found -prune -o "$@" -type f -exec sha256sum {} + >"$WORK/manifest.sums"
  sort "$WORK/manifest.entries" >"$WORK/manifest.entries.sorted"
  sort -k 2 "$WORK/manifest.sums" >"$WORK/manifest.sums.sorted"
  cat "$WORK/manifest.root" "$WORK/manifest.entries.sorted" "$WORK/manifest.sums.sorted" >"$WORK/.backup-manifest"
}

backup() {
  finalize=true
  set -f
  for e in $EXCLUDES; do
    case $e in /*) set -- "$@" --exclude "$MOUNT$e" ;; *) set -- "$@" --exclude "$MOUNT/**/$e" ;; esac
  done
  set +f
  bg restic backup --json --host "$NAMESPACE" --tag "$PVC" --exclude "$MOUNT/lost+found" "$@" >"$WORK/backup.json"
}

snapshot_id() { jq -r 'select(.message_type == "summary") | .snapshot_id // empty' "$WORK/backup.json" | tail -n 1; }

forget() {
  finalize=false
  [ -n "$1" ] || return 0
  timeout -k 1 60 restic forget "$1" >/dev/null 2>&1 || log "WARNING: could not forget snapshot $1"
}

tag_verified() {
  restic tag --json --add verified "$1" >"$WORK/tag.json"
  changed=$(jq -r 'select(.message_type == "summary") | .changed_snapshots' "$WORK/tag.json" | tail -n 1)
  new=$(jq -r 'select(.message_type == "changed") | .new_snapshot_id' "$WORK/tag.json" | tail -n 1)
  if [ "$changed" != 1 ] || [ -z "$new" ]; then
    log "ERROR: tagging $1 verified did not change exactly one snapshot"
    return 1
  fi
  finalize=false
  log "verified snapshot new_snapshot_id=$new"
}

run_live() {
  preflight
  attempt=1
  while :; do
    rc=0
    backup "$MOUNT" || rc=$?
    snapshot=$(snapshot_id)
    [ "$rc" = 0 ] && break
    forget "$snapshot"
    if [ "$rc" = 3 ] && [ "$attempt" = 1 ]; then attempt=2; log "restic exit 3, retrying once"; continue; fi
    log "ERROR: restic backup exit $rc"
    return 1
  done
  tag_verified "$snapshot"
}

run_stop() {
  write_kubeconfig
  preflight
  in_window || { log "ERROR: outside the start window ($START UTC); app not stopped"; return 1; }
  now=$(replicas)
  [ "$now" = "$REPLICAS" ] || { log "ERROR: $DEPLOYMENT has $now replicas, expected $REPLICAS; app not stopped"; return 1; }

  paused=true
  ( sleep "$DOWNTIME_BUDGET"; log "ERROR: downtime budget of ${DOWNTIME_BUDGET}s spent"; kill -TERM $$ ) &
  watchdog=$!
  stopped=false
  attempt=1
  while [ "$attempt" -le 3 ]; do
    if scale "$REPLICAS" 0; then stopped=true; break; fi
    if grep -q 'Expected replicas to be' "$WORK/scale.err"; then
      if [ "$attempt" = 1 ]; then paused=false; log "ERROR: $DEPLOYMENT changed by someone else; app not stopped"; return 1; fi
      if grep -q ", was 0" "$WORK/scale.err"; then stopped=true; log "stop landed on an earlier attempt (unproven)"; break; fi
      paused=false; log "ERROR: $DEPLOYMENT changed by someone else during the stop"; return 1
    fi
    attempt=$((attempt + 1))
  done
  [ "$stopped" = true ] || { log "ERROR: stop of $DEPLOYMENT unresolved"; return 1; }

  waited=0
  while [ "$(live_pods)" != 0 ]; do
    [ "$waited" -ge "$STOP_WAIT" ] && { log "ERROR: $DEPLOYMENT pods still running after ${STOP_WAIT}s"; return 1; }
    sleep 2; waited=$((waited + 2))
  done
  generation=$(kube get deployment "$DEPLOYMENT" -o 'jsonpath={.metadata.generation}')
  log "stopped $DEPLOYMENT"

  bg write_manifest
  rc=0
  backup "$MOUNT" "$WORK/.backup-manifest" || rc=$?
  snapshot=$(snapshot_id)
  clean=true
  [ "$rc" = 0 ] || { clean=false; log "ERROR: restic backup exit $rc"; }
  if [ "$(kube get deployment "$DEPLOYMENT" -o 'jsonpath={.metadata.generation}')" != "$generation" ] || [ "$(live_pods)" != 0 ]; then
    clean=false; log "ERROR: $DEPLOYMENT changed during the copy"
  fi

  kill "$watchdog" 2>/dev/null || true
  watchdog=""
  resumed=true
  resume || resumed=false
  if [ "$clean" = false ]; then forget "$snapshot"; return 1; fi
  tag_verified "$snapshot"
  [ "$resumed" = true ]
}

case "$MODE" in
  live|idle) run_live ;;
  stop) run_stop ;;
  *) log "ERROR: unknown MODE $MODE"; exit 2 ;;
esac
