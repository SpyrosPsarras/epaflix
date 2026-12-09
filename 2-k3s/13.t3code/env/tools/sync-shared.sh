#!/usr/bin/env bash
# Copy the inputs the T3 component and overlays share with 23.mcp-hub and
# 1-proxmox/ssh. Kustomize refuses to read above its root, so the copies live
# here. Run after editing 1-proxmox/ssh/homelab.conf,
# 23.mcp-hub/tools/hub_clients.py or 23.mcp-hub/files/hub_services.py.
# `--check` exits 1 on drift.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
pairs=(
  "$here/../../23.mcp-hub/tools/hub_clients.py:$here/files/hub_clients.py"
  "$here/../../23.mcp-hub/files/hub_services.py:$here/../../23.mcp-hub/tools/hub_services.py"
  "$here/../../23.mcp-hub/files/hub_services.py:$here/files/hub_services.py"
  "$here/../../../1-proxmox/ssh/homelab.conf:$here/../../13.t3code-homelab/files/homelab-ssh.conf"
)
rc=0
for pair in "${pairs[@]}"; do
  src=${pair%%:*}; dst=${pair##*:}
  if [[ ${1:-} == --check ]]; then
    cmp -s "$src" "$dst" || { echo "drift: $dst" >&2; rc=1; }
  else
    cp -p "$src" "$dst"
  fi
done
exit $rc
