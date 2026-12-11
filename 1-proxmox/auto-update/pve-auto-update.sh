#!/usr/bin/env bash
# Nightly Proxmox node update, one node per night. See 1-proxmox/auto-update/README.md.
#   pve-auto-update run [--now]   drain this node's k3s VMs, dist-upgrade, reboot
#   pve-auto-update after-boot    finish a run after the reboot
set -uo pipefail

ROTATION=(shypowder takaros evanthoulaki patroklos)
STATE=${STATE:-/etc/pve/auto-update}
NODE=${NODE:-$(hostname -s)}
CUTOFF_HOUR=6
ESP_MIN_MB=150
DRAIN_FLAGS=(--ignore-daemonsets --delete-emptydir-data --pod-selector=drain.epaflix.com/skip!=true --grace-period=60 --timeout=15m)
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
    local deadline=$(( $(now) + ${GUEST_TIMEOUT:-400} ))
    while (( $(now) < deadline )); do
        s=$(pvesh get "/nodes/$node/qemu/$vmid/agent/exec-status" --pid "$pid" --output-format json) || return 125
        if py 'sys.exit(0 if d.get("exited") else 1)' <<<"$s"; then
            py 'sys.stdout.write(d.get("out-data", "")); sys.stderr.write(d.get("err-data", ""))' <<<"$s"
            return "$(py 'print(d.get("exitcode", 125))' <<<"$s")"
        fi
        nap 1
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
# "uuid free-MB" for every ESP proxmox-boot-tool copies kernels to; none when the node does not use it.
esp_free() {
    local uuid mnt free
    [[ -s /etc/kernel/proxmox-boot-uuids ]] || return 0
    mnt=$(mktemp -d) || return 1
    while read -r uuid _; do
        [[ -n $uuid ]] || continue
        mount -o ro "/dev/disk/by-uuid/$uuid" "$mnt" || { rmdir "$mnt"; return 1; }
        free=$(df -Pm "$mnt" | awk 'NR == 2 {print $4}')
        umount "$mnt" || return 1
        [[ $free =~ ^[0-9]+$ ]] || { rmdir "$mnt"; return 1; }
        echo "$uuid $free"
    done </etc/kernel/proxmox-boot-uuids
    rmdir "$mnt"
}
notify() { mail -s "pve-auto-update: $NODE $1" root <<<"$2"; }
do_reboot() { systemctl reboot; }
port_open() { timeout 3 bash -c "</dev/tcp/$1/$2" 2>/dev/null; }
now() { date +%s; }
nap() { sleep "$1"; }

py() { python3 -c "import json, sys; d = json.load(sys.stdin); $1" "${@:2}"; }
# Like py, but fails unless the JSON is a list.
pylist() { python3 -c "import json, sys; d = json.load(sys.stdin); isinstance(d, list) or sys.exit(3); $1" "${@:2}"; }
log() { echo "pve-auto-update: $*"; }
hour() { TZ=UTC date -d "@$(now)" +%-H; }

LOCKED=0
# Removes this run's pending marker and the lock; prints what it could not remove.
release() {
    local stuck=''
    LOCKED=0
    if rm -f "$STATE/pending-$NODE" 2>/dev/null; then
        rmdir "$STATE/lock" 2>/dev/null || stuck+=" $STATE/lock"
    else
        stuck+=" $STATE/pending-$NODE $STATE/lock (kept)"
    fi
    [[ -z $stuck ]] || { echo "$stuck"; return 1; }
}
skip() {
    local reason=$1 stuck
    log "skipped: $reason"
    if (( LOCKED )); then
        stuck=$(release) || reason+="; could not remove$stuck, which blocks every run"
    fi
    notify skipped "$reason"
    exit 0
}

VMS=''
SILENCE_ID=''
OLD_SILENCE=''

# Post-drain failure: try every uncordon and the silence expiry, mark the rotation failed, report.
abort() {
    local reason=$1 vm left=''
    log "failed: $reason"
    for vm in $VMS; do kubectl_remote uncordon "$vm" >/dev/null || left+=" $vm"; done
    [[ -z $SILENCE_ID ]] && SILENCE_ID=$(cat "$STATE/silence-$NODE" 2>/dev/null)
    local sid
    for sid in $SILENCE_ID $OLD_SILENCE; do
        kubectl_remote "${AM[@]}" silence expire "$sid" >/dev/null || reason+="; the silence $sid could not be expired"
    done
    [[ -n $left ]] && reason+="; still cordoned:$left"
    local marked=1
    printf '%s %s: %s\n' "$(date -d "@$(now)" '+%F %T')" "$NODE" "$reason" >"$STATE/failed" \
        || { marked=0; reason+="; could not write $STATE/failed"; }
    rm -f "$STATE/silence-$NODE"
    local stuck
    if (( marked )) && [[ -z $left ]]; then
        stuck=$(release) || reason+="; could not remove$stuck, which blocks every run"
    else
        reason+=". $STATE/pending-$NODE and $STATE/lock are kept and block every run; remove them once the nodes are uncordoned"
    fi
    notify failed "$reason. The rotation is stopped until /etc/pve/auto-update/failed is removed. Log: journalctl -u pve-auto-update -u pve-auto-update-boot"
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

# Succeeds when every CNPG cluster is healthy and every primary is Ready off this node's k3s VMs.
primaries_moved() {
    local p ph
    p=$(kubectl_remote get pods -A -l cnpg.io/instanceRole=primary --no-headers \
        '-o=custom-columns=N:.metadata.name,NODE:.spec.nodeName,R:.status.conditions[?(@.type=="Ready")].status') || return 1
    ph=$(kubectl_remote get clusters.postgresql.cnpg.io -A --no-headers '-o=custom-columns=P:.status.phase') || return 1
    [[ -z $(grep -v '^Cluster in healthy state *$' <<<"$ph") ]] || return 1
    awk -v vms=" $VMS " 'index(vms, " " $2 " ") || $3 != "True" {bad = 1} END {exit bad}' <<<"$p"
}

# Prints how many unfinished volume-backup pods run on this node's k3s VMs.
backups_on_node() {
    local p
    p=$(kubectl_remote get pods -A -l app.kubernetes.io/component=volume-backup \
        --field-selector=status.phase!=Succeeded,status.phase!=Failed --no-headers '-o=custom-columns=NODE:.spec.nodeName') || return 1
    awk -v vms=" $VMS " 'index(vms, " " $1 " ") {n++} END {print n + 0}' <<<"$p"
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
# Prints "running" or "idle"; fails when any node's task list cannot be read.
backups() {
    local n count
    for n in "${ROTATION[@]}"; do
        count=$(pvesh_json "/nodes/$n/tasks" --source active --typefilter vzdump | pylist 'print(len(d))') || return 1
        (( count == 0 )) || { echo running; return 0; }
    done
    echo idle
}

run() {
    local force=0 vm b others sim waited nodes esp low
    [[ ${1:-} == --now ]] && force=1
    if (( ! force )); then
        [[ ${ROTATION[$(( $(now) / 86400 % ${#ROTATION[@]} ))]} == "$NODE" ]] || { log "not $NODE's night"; exit 0; }
        (( $(hour) < CUTOFF_HOUR )) || { log "started after 0$CUTOFF_HOUR:00 UTC"; exit 0; }
    fi
    [[ ! -e $STATE/failed ]] || skip "an earlier run failed: $(cat "$STATE/failed")"
    cluster_ok || skip "the cluster is not quorate or a node is offline"
    [[ ! -d $STATE/lock ]] || skip "an earlier update is not finished: $(cd "$STATE" && ls pending-* 2>/dev/null | paste -sd ' ')"
    mkdir -p "$STATE" && mkdir "$STATE/lock" || skip "cannot take $STATE/lock"
    LOCKED=1
    [[ ! -e $STATE/failed ]] || skip "an earlier run failed: $(cat "$STATE/failed")"
    while :; do
        b=$(backups) || skip "cannot read the cluster task list"
        [[ $b == idle ]] && break
        (( ! force && $(hour) < CUTOFF_HOUR )) || skip "a vzdump backup is still running"
        nap 60
    done
    [[ -n $(remote_master) ]] || skip "no k3s master is running on another node"
    nodes=$(k3s_nodes) || skip "cannot read k3s nodes"
    awk 'NF != 3 || $2 != "<none>" || $3 != "True" {bad = 1} END {exit bad}' <<<"$nodes" \
        || skip "a k3s node is not Ready or is cordoned: $(awk '$2 != "<none>" || $3 != "True"' <<<"$nodes" | tr -s ' ' | paste -sd ';')"
    apt_run update || skip "apt-get update failed"
    sim=$(apt_run simulate) || skip "apt-get -s dist-upgrade failed"
    if ! grep -Eq '^(Inst|Conf) ' <<<"$sim"; then
        log "nothing to upgrade"
        local stuck
        stuck=$(release) || { notify failed "could not remove$stuck after a run with nothing to upgrade; it blocks every run"; exit 1; }
        exit 0
    fi
    esp=$(esp_free) || skip "cannot read the free space of the ESPs in /etc/kernel/proxmox-boot-uuids"
    low=$(awk -v min="$ESP_MIN_MB" 'NF == 2 && $2 < min {print $1 " " $2 " MB"}' <<<"$esp" | paste -sd ',')
    [[ -z $low ]] || skip "ESP with less than $ESP_MIN_MB MB free, a new kernel would not fit: $low"

    VMS=$(local_k3s | paste -sd ' ')
    echo "$(now) $VMS" >"$STATE/pending-$NODE" || skip "cannot write $STATE/pending-$NODE"
    SILENCE_ID=$(kubectl_remote "${AM[@]}" silence add 'alertname=~.+' 'alertname!=Watchdog' --duration=5h \
        --author=pve-auto-update "--comment=$NODE nightly update")
    [[ -n $SILENCE_ID ]] || { rm -f "$STATE/pending-$NODE"; skip "could not add the Alertmanager silence"; }
    echo "$SILENCE_ID" >"$STATE/silence-$NODE" || abort "cannot write $STATE/silence-$NODE"

    for vm in $VMS; do
        kubectl_remote cordon "$vm" || abort "cordoning $vm failed"
    done
    local cordoned n napped
    cordoned=$(now)
    until primaries_moved; do
        (( $(now) - cordoned < 600 )) || abort "a CNPG primary was not Ready off this node 10 minutes after cordoning"
        nap 15
    done
    waited=$(now) napped=0
    until n=$(backups_on_node) && (( n == 0 )); do
        (( $(now) - cordoned < 2100 )) || abort "volume backups on this node did not finish, or could not be listed, 35 minutes after cordoning"
        nap 15
        napped=1
    done
    (( ! napped )) || log "waited $(( $(now) - waited )) s for volume backups on this node"
    for vm in $VMS; do
        GUEST_TIMEOUT=1200 kubectl_remote drain "$vm" "${DRAIN_FLAGS[@]}" || abort "draining $vm failed"
    done
    apt_run upgrade || abort "apt-get dist-upgrade failed"
    waited=$(now)
    while :; do
        b=$(backups) || abort "cannot read the cluster task list before the reboot"
        if [[ $b == running ]]; then
            (( $(now) - waited < 5400 )) || abort "a vzdump backup kept running for 90 minutes after the upgrade"
            nap 60
            continue
        fi
        local prev=$SILENCE_ID
        OLD_SILENCE+=" $prev"
        SILENCE_ID=$(kubectl_remote "${AM[@]}" silence add 'alertname=~.+' 'alertname!=Watchdog' --duration=75m \
            --author=pve-auto-update "--comment=$NODE nightly update, reboot")
        [[ -n $SILENCE_ID ]] || abort "could not renew the Alertmanager silence"
        echo "$SILENCE_ID" >"$STATE/silence-$NODE" || abort "cannot write $STATE/silence-$NODE"
        if kubectl_remote "${AM[@]}" silence expire "$prev" >/dev/null; then
            OLD_SILENCE=${OLD_SILENCE/ $prev/}
        else
            log "could not expire the earlier silence $prev; it runs out on its own"
        fi
        b=$(backups) || abort "cannot read the cluster task list before the reboot"
        [[ $b == idle ]] && break
    done
    echo "$(now) $VMS" >"$STATE/pending-$NODE" || abort "cannot write $STATE/pending-$NODE"
    log "upgraded; rebooting"
    do_reboot || abort "the reboot request failed"
}

after_boot() {
    [[ -f $STATE/pending-$NODE ]] || exit 0
    local started vm waited ready res down left='' secs
    read -r started VMS <"$STATE/pending-$NODE"
    SILENCE_ID=$(cat "$STATE/silence-$NODE" 2>/dev/null)
    if [[ $NODE == patroklos ]]; then
        until port_open "${TRUENAS[@]}" || (( $(now) - started > 600 )); do nap 5; done
        secs=$(( $(now) - started ))
        (( secs <= 600 )) || abort "TrueNAS iSCSI did not answer within 600 s of the reboot (${secs} s)"
        log "TrueNAS iSCSI answered ${secs} s after the reboot"
    fi
    waited=$(now)
    while :; do
        ready=1
        for vm in $VMS; do
            k3s_nodes 2>/dev/null | awk -v v="$vm" '$1 == v && $3 == "True" {f = 1} END {exit !f}' || ready=0
        done
        (( ready )) && break
        (( $(now) - waited < 1800 )) || abort "k3s nodes $VMS were not Ready 30 minutes after boot"
        nap 15
    done
    for vm in $VMS; do kubectl_remote uncordon "$vm" >/dev/null || left+=" $vm"; done
    [[ -z $left ]] || abort "uncordon failed for:$left"
    res=$(pvesh_json /cluster/resources --type vm) || abort "cannot read guest status after boot"
    local stopped
    stopped=$(pylist '
for g in d:
    if g["node"] == sys.argv[1] and g.get("status") != "running" and not g.get("template"):
        print(g["type"], g["vmid"], g.get("name") or g["vmid"])' "$NODE" <<<"$res") || abort "cannot parse guest status after boot"
    down=$(while read -r type vmid name; do
            [[ -n $type ]] || continue
            cfg=$(pvesh_json "/nodes/$NODE/$type/$vmid/config") || { echo "$name (config unreadable)"; continue; }
            onboot=$(py 'print(1 if d.get("onboot") else 0)' <<<"$cfg") || { echo "$name (config unreadable)"; continue; }
            [[ $onboot == 1 ]] && echo "$name"
        done <<<"$stopped" | paste -sd ' ')
    [[ -z $down ]] || abort "onboot guests not running after boot: $down"
    local stuck
    if ! stuck=$(release); then
        notify failed "the update finished but could not remove$stuck; remove it by hand, every run is blocked until then"
        exit 1
    fi
    log "done: $VMS Ready and uncordoned, all onboot guests running"
}

main() {
    case ${1:-} in
        run) shift; run "$@" ;;
        after-boot) after_boot ;;
        *) echo "usage: pve-auto-update run [--now] | after-boot" >&2; exit 2 ;;
    esac
}

[[ ${BASH_SOURCE[0]} == "$0" ]] && main "$@"
