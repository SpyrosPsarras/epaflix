#!/usr/bin/env bash
# Nightly Proxmox node update, one node per night. See 1-proxmox/auto-update/README.md.
#   pve-auto-update run [--now]   drain this node's k3s VMs, dist-upgrade, reboot
#   pve-auto-update after-boot    finish a run after the reboot
set -uo pipefail

ROTATION=(shypowder takaros evanthoulaki patroklos)
STATE=${STATE:-/etc/pve/auto-update}
NODE=${NODE:-$(hostname -s)}
CUTOFF_HOUR=6
DRAIN_FLAGS=(--ignore-daemonsets --delete-emptydir-data --pod-selector=drain.epaflix.com/skip!=true --grace-period=60 --timeout=5m)
AM=(-n observability exec statefulset/alertmanager-kube-prometheus-stack-alertmanager -c alertmanager --
    amtool --alertmanager.url=http://localhost:9093)
TRUENAS=(192.168.10.200 3260)

pvesh_json() { pvesh get "$@" --output-format json; }
guest_exec() {
    local node=$1 vmid=$2 a pid s i
    shift 2
    local args=()
    for a in "$@"; do args+=(--command "$a"); done
    pid=$(pvesh create "/nodes/$node/qemu/$vmid/agent/exec" "${args[@]}" --output-format json | py 'print(d["pid"])') || return 125
    for ((i = 0; i < 400; i++)); do
        s=$(pvesh get "/nodes/$node/qemu/$vmid/agent/exec-status" --pid "$pid" --output-format json) || return 125
        if py 'sys.exit(0 if d.get("exited") else 1)' <<<"$s"; then
            py 'sys.stdout.write(d.get("out-data", "")); sys.stderr.write(d.get("err-data", ""))' <<<"$s"
            return "$(py 'print(d.get("exitcode", 125))' <<<"$s")"
        fi
        sleep 1
    done
    return 124
}
apt_run() {
    case $1 in
        update) apt-get update -qq ;;
        simulate) apt-get -s dist-upgrade ;;
        upgrade) DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confdef \
            -o Dpkg::Options::=--force-confold dist-upgrade ;;
    esac
}
notify() { mail -s "pve-auto-update: $NODE $1" root <<<"$2"; }
do_reboot() { systemctl reboot; }
port_open() { timeout 3 bash -c "</dev/tcp/$1/$2" 2>/dev/null; }
now() { date +%s; }
nap() { sleep "$1"; }

py() { python3 -c "import json, sys; d = json.load(sys.stdin); $1" "${@:2}"; }
log() { echo "pve-auto-update: $*"; }
hour() { date -d "@$(now)" +%-H; }

skip() { log "skipped: $1"; notify skipped "$1"; exit 0; }

silence_id() { cat "$STATE/silence-$NODE" 2>/dev/null; }

failed() {
    log "failed: $1"
    printf '%s %s: %s\n' "$(date -d "@$(now)" '+%F %T')" "$NODE" "$1" >"$STATE/failed"
    local id
    id=$(silence_id) && [[ -n $id ]] && kubectl_remote "${AM[@]}" silence expire "$id" >/dev/null
    rm -f "$STATE/silence-$NODE" "$STATE/pending-$NODE"
    notify failed "$1. The rotation is stopped until /etc/pve/auto-update/failed is removed. Log: journalctl -u pve-auto-update -u pve-auto-update-boot"
    exit 1
}

# Running VMs, as "node vmid name" lines.
running_vms() {
    pvesh_json /cluster/resources --type vm | py '
for g in d:
    if g["type"] == "qemu" and g["status"] == "running" and not g.get("template"):
        print(g["node"], g["vmid"], g["name"])'
}
local_k3s() { running_vms | awk -v n="$NODE" '$1 == n && $3 ~ /^k3s-/ {print $3}'; }
remote_master() { running_vms | awk -v n="$NODE" '$1 != n && $3 ~ /^k3s-master-/ {print $1, $2; exit}'; }
kubectl_remote() {
    local m
    m=$(remote_master)
    [[ -n $m ]] || return 125
    guest_exec ${m} k3s kubectl "$@"
}
# "name unschedulable ready" lines for every k3s node.
k3s_nodes() {
    kubectl_remote get nodes --no-headers \
        '-o=custom-columns=N:.metadata.name,U:.spec.unschedulable,R:.status.conditions[?(@.type=="Ready")].status'
}

cluster_ok() {
    pvesh_json /cluster/status | python3 -c '
import json, sys
d = json.load(sys.stdin)
want = set(sys.argv[1:])
online = {x["name"] for x in d if x.get("type") == "node" and x.get("online")}
quorate = any(x.get("type") == "cluster" and x.get("quorate") for x in d)
sys.exit(0 if quorate and want <= online else 1)' "${ROTATION[@]}"
}
backup_running() {
    pvesh_json /cluster/tasks | py 'sys.exit(0 if any(t["type"] == "vzdump" and "endtime" not in t for t in d) else 1)'
}

run() {
    local force=0 vm id
    [[ ${1:-} == --now ]] && force=1
    if (( ! force )); then
        [[ ${ROTATION[$(( $(now) / 86400 % ${#ROTATION[@]} ))]} == "$NODE" ]] || { log "not $NODE's night"; exit 0; }
        (( $(hour) < CUTOFF_HOUR )) || { log "started after 0$CUTOFF_HOUR:00"; exit 0; }
    fi
    [[ ! -e $STATE/failed ]] || skip "an earlier run failed: $(cat "$STATE/failed")"
    cluster_ok || skip "the cluster is not quorate or a node is offline"
    mkdir -p "$STATE" && touch "$STATE/.write-check" || skip "$STATE is not writable"
    while backup_running; do
        (( ! force && $(hour) < CUTOFF_HOUR )) || skip "a vzdump backup is still running"
        nap 60
    done
    [[ -n $(remote_master) ]] || skip "no k3s master is running on another node"
    local nodes
    nodes=$(k3s_nodes) || skip "cannot read k3s nodes"
    awk 'NF != 3 || $2 != "<none>" || $3 != "True" {bad = 1} END {exit bad}' <<<"$nodes" \
        || skip "a k3s node is not Ready or is cordoned: $(awk '$2 != "<none>" || $3 != "True"' <<<"$nodes" | tr -s ' ' | paste -sd ';')"
    apt_run update || skip "apt-get update failed"
    if ! apt_run simulate | grep -q '^Inst '; then log "nothing to upgrade"; exit 0; fi

    id=$(kubectl_remote "${AM[@]}" silence add 'alertname=~.+' 'alertname!=Watchdog' --duration=75m \
        --author=pve-auto-update "--comment=$NODE nightly update" -q) && [[ -n $id ]] \
        || skip "could not add the Alertmanager silence"
    echo "$id" >"$STATE/silence-$NODE"

    local vms
    vms=$(local_k3s | paste -sd ' ')
    for vm in $vms; do
        if ! kubectl_remote drain "$vm" "${DRAIN_FLAGS[@]}"; then
            for vm in $vms; do kubectl_remote uncordon "$vm"; done
            failed "draining $vm failed"
        fi
    done
    echo "$(now) $vms" | sed 's/ $//' >"$STATE/pending-$NODE"
    if ! apt_run upgrade; then
        for vm in $vms; do kubectl_remote uncordon "$vm"; done
        failed "apt-get dist-upgrade failed"
    fi
    log "upgraded; rebooting"
    do_reboot
}

after_boot() {
    [[ -f $STATE/pending-$NODE ]] || exit 0
    local started vms vm waited ready down
    read -r started vms <"$STATE/pending-$NODE"
    if [[ $NODE == patroklos ]]; then
        until port_open "${TRUENAS[@]}" || (( $(now) - started > 600 )); do nap 5; done
        local secs=$(( $(now) - started ))
        (( secs <= 600 )) || failed "TrueNAS iSCSI did not answer within 600 s of the reboot (${secs} s)"
        log "TrueNAS iSCSI answered ${secs} s after the reboot"
    fi
    waited=$(now)
    while :; do
        ready=1
        for vm in $vms; do
            k3s_nodes 2>/dev/null | awk -v v="$vm" '$1 == v && $3 == "True" {f = 1} END {exit !f}' || ready=0
        done
        (( ready )) && break
        if (( $(now) - waited >= 1800 )); then
            for vm in $vms; do kubectl_remote uncordon "$vm"; done
            failed "k3s nodes $vms were not Ready 30 minutes after boot"
        fi
        nap 15
    done
    for vm in $vms; do kubectl_remote uncordon "$vm" || failed "uncordon $vm failed"; done
    down=$(pvesh_json /cluster/resources --type vm | py '
for g in d:
    if g["node"] == sys.argv[1] and g["status"] != "running" and not g.get("template"):
        print(g["type"], g["vmid"], g["name"])' "$NODE" | while read -r type vmid name; do
            pvesh_json "/nodes/$NODE/$type/$vmid/config" | py 'sys.exit(0 if d.get("onboot") else 1)' && echo "$name"
        done | paste -sd ' ')
    [[ -z $down ]] || failed "onboot guests not running after boot: $down"
    rm -f "$STATE/pending-$NODE"
    log "done: $vms Ready and uncordoned, all onboot guests running"
}

main() {
    case ${1:-} in
        run) shift; run "$@" ;;
        after-boot) after_boot ;;
        *) echo "usage: pve-auto-update run [--now] | after-boot" >&2; exit 2 ;;
    esac
}

[[ ${BASH_SOURCE[0]} == "$0" ]] && main "$@"
