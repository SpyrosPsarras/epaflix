#!/usr/bin/env bash
# Installs the unattended-upgrades drop-in on every k3s node over the homelab SSH aliases.
# GPU nodes (label gpu=nvidia) also get the NVIDIA reboot hook and the Saturday timer.
set -uo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
aptdir=/etc/apt/apt.conf.d
timer=apt-daily-upgrade.timer
failed=""

nodes=$(kubectl get nodes -o name) || exit 1
gpu_nodes=$(kubectl get nodes -l gpu=nvidia -o name) || exit 1

put() { ssh "$1" "sudo install -D -m 0644 /dev/stdin $3" <"$dir/$2"; }

apply() {
    put "$1" 52unattended-upgrades-homelab "$aptdir/52unattended-upgrades-homelab" &&
        ssh -n "$1" "apt-config dump Unattended-Upgrade::Allowed-Origins" | grep -F -- '-updates";' >/dev/null
}

apply_gpu() {
    put "$1" 53nvidia-reboot-homelab "$aptdir/53nvidia-reboot-homelab" &&
        put "$1" gpu-apt-daily-upgrade.conf "/etc/systemd/system/$timer.d/homelab.conf" &&
        ssh -n "$1" "sudo systemctl daemon-reload && sudo systemctl restart $timer" &&
        ssh -n "$1" "apt-config dump DPkg::Post-Invoke" | grep -F nvidia-smi >/dev/null &&
        ssh -n "$1" "systemctl show $timer -p TimersCalendar" | grep -F 'OnCalendar=Sat ' >/dev/null
}

for node in $nodes; do
    name=${node#node/}
    ok=1
    apply "$name" || ok=0
    if grep -qxF "$node" <<<"$gpu_nodes"; then apply_gpu "$name" || ok=0; fi
    if [ "$ok" = 1 ]; then
        echo "$name: ok"
    else
        echo "$name: FAILED" >&2
        failed="$failed $name"
    fi
done

[ -z "$failed" ] || { echo "not applied on:$failed" >&2; exit 1; }
