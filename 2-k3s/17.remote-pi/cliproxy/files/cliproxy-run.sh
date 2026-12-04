#!/bin/sh
# Start CLIProxyAPI only while ha.py says this pod holds the lease, and stop it
# within 4 seconds once that ends. The loop keeps the container alive, so a pod
# that becomes active again skips kubelet's restart backoff.
set -u

HA_DIR=${HA_DIR:-/ha}
READY=$HA_DIR/ready
RUNNING=$HA_DIR/running
child=

stop_child() {
  [ -n "$child" ] || return 0
  kill -TERM "$child" 2>/dev/null
  for _ in 1 2 3; do
    kill -0 "$child" 2>/dev/null || break
    sleep 1
  done
  kill -KILL "$child" 2>/dev/null
  wait "$child" 2>/dev/null
  child=
  rm -f "$RUNNING"
}

trap 'stop_child; exit 0' TERM INT

rm -f "$RUNNING"
while :; do
  while [ ! -f "$READY" ]; do sleep 1; done
  echo "cliproxy-run: lease held, starting CLIProxyAPI"
  touch "$RUNNING"
  ./CLIProxyAPI &
  child=$!
  while [ -f "$READY" ] && kill -0 "$child" 2>/dev/null; do sleep 1; done
  if kill -0 "$child" 2>/dev/null; then
    echo "cliproxy-run: lease lost, stopping CLIProxyAPI"
  else
    echo "cliproxy-run: CLIProxyAPI exited"
    sleep 2
  fi
  stop_child
done
