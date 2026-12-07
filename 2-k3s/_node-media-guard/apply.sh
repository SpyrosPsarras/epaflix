#!/usr/bin/env bash
# Installs the media mount guard and its k3s-agent drop-in on the named workers over the
# homelab SSH aliases. It reloads systemd but does not restart k3s-agent, so the guard
# takes effect at each agent's next start.
set -uo pipefail
[ $# -gt 0 ] || { echo "usage: $0 <node>..." >&2; exit 2; }
dir=$(cd "$(dirname "$0")" && pwd)
dropin=/etc/systemd/system/k3s-agent.service.d/media-guard.conf
failed=""

for node in "$@"; do
    if ssh "$node" "sudo install -m 0755 /dev/stdin /usr/local/sbin/k3s-media-guard" <"$dir/k3s-media-guard.sh" &&
        out=$(ssh "$node" "sudo install -D -m 0644 /dev/stdin $dropin && sudo systemctl daemon-reload && systemctl show k3s-agent -p DropInPaths" <"$dir/media-guard.conf") &&
        grep -qF "$dropin" <<<"$out"; then
        echo "$node: ok"
    else
        echo "$node: FAILED" >&2
        failed="$failed $node"
    fi
done

[ -z "$failed" ] || { echo "not applied on:$failed" >&2; exit 1; }
