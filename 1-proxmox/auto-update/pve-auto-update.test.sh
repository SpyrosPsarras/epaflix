#!/usr/bin/env bash
# Offline checks for pve-auto-update.sh. Every external call is a stubbed function.
set -uo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
export TZ=UTC

# Day 20000 is index 0 (shypowder); day 20003 is index 3 (patroklos).
day() { echo $(( $1 * 86400 + 4 * 3600 + 1800 )); }

source "$dir/pve-auto-update.sh"
eval "real_$(declare -f guest_exec)"

status_ok='[{"type":"cluster","name":"e-pavli","quorate":1},
 {"type":"node","name":"shypowder","online":1},{"type":"node","name":"takaros","online":1},
 {"type":"node","name":"evanthoulaki","online":1},{"type":"node","name":"patroklos","online":1}]'
res_ok='[
 {"type":"qemu","vmid":1064,"name":"k3s-worker-64","node":"shypowder","status":"running","template":0},
 {"type":"qemu","vmid":1066,"name":"k3s-worker-66","node":"shypowder","status":"running","template":0},
 {"type":"qemu","vmid":1041,"name":"nick","node":"shypowder","status":"running","template":0},
 {"type":"qemu","vmid":9000,"name":"tmpl","node":"shypowder","status":"stopped","template":1},
 {"type":"lxc","vmid":1034,"name":"pihole-shypowder","node":"shypowder","status":"running","template":0},
 {"type":"qemu","vmid":1052,"name":"k3s-master-52","node":"patroklos","status":"running","template":0},
 {"type":"qemu","vmid":1200,"name":"truenas","node":"patroklos","status":"running","template":0},
 {"type":"qemu","vmid":1051,"name":"k3s-master-51","node":"takaros","status":"running","template":0}]'
nodes_ok=$'k3s-master-51   <none>   True\nk3s-master-52   <none>   True\nk3s-worker-64   <none>   True\nk3s-worker-66   <none>   True'

reset() {
    rm -rf "$work/state" "$work/calls" "$work/mail" "$work/silences" "$work/backup-on" "$work/skew"; mkdir -p "$work/state"; : >"$work/calls"
    STATE=$work/state NODE=shypowder NOW=$(day 20000)
    STATUS=$status_ok RES=$res_ok TASKS='[]' NODES_OUT=$nodes_ok
    SIM_OUT=$'Inst pve-manager [9.2.25] (9.3.1 Proxmox:trixie)\nConf pve-manager'
    APT_RC=0 DRAIN_FAIL='' SILENCE_RC=0 NOT_READY_UNTIL=0 TRUENAS_UP_AFTER=0
    ONBOOT_STOPPED='' REBOOT_RC=0 UNCORDON_FAIL='' PRIMARY_MOVED_AT=0 TASKS_FAIL_NODE='' SIM_RC=0 SIM_BIG=0 APT_SECS=0
    CONFIG_FAIL='' CONFIG_BAD='' BACKUP_AFTER_APT=0 FAIL_DURING_STATUS=0 TASKS_OBJ=0
    BACKUP_ON_SILENCE=0 CLEAR_ON_NAP=0 BREAK_SILENCE_FILE=0 EXPIRE_FAIL='' LOCK_STRAY=0 CORDON_FAIL=''
    ESP_OUT='D2AA-F380 300' ESP_RC=0 VB_UNTIL=0 VB_NODE=k3s-worker-64 VB_FAIL=0 VB_SECS=0
}

pvesh_json() {
    case $1 in
        /cluster/status) (( FAIL_DURING_STATUS )) && echo other >"$STATE/failed"; echo "$STATUS" ;;
        /cluster/resources) echo "$RES" ;;
        /nodes/*/tasks)
            (( TASKS_OBJ )) && { echo '{}'; return 0; }
            [[ -f $work/backup-on && $1 == /nodes/takaros/tasks ]] && { echo '[{"type":"vzdump"}]'; return 0; }
            [[ $TASKS_FAIL_NODE == "${1#/nodes/}" || $TASKS_FAIL_NODE == "${1%/tasks}" || $1 == "/nodes/$TASKS_FAIL_NODE/tasks" ]] && return 1
            python3 -c 'import json,sys
print(json.dumps([t for t in json.loads(sys.argv[1]) if t["node"] == sys.argv[2] and "endtime" not in t]))' "$TASKS" "$(cut -d/ -f3 <<<"$1")" ;;
        /cluster/tasks) return 9 ;;
        /nodes/*/config)
            [[ -n $CONFIG_FAIL && $1 == *"/$CONFIG_FAIL/"* ]] && return 1
            [[ -n $CONFIG_BAD && $1 == *"/$CONFIG_BAD/"* ]] && { echo 'not json'; return 0; }
            echo '{"onboot":1}' ;;
        *) return 9 ;;
    esac
}
guest_exec() {
    local node=$1 vmid=$2; shift 2
    echo "guest_exec $node $vmid $*" >>"$work/calls"
    case "$*" in
        *'get nodes'*)
            if (( NOW < NOT_READY_UNTIL )); then sed 's/True$/False/' <<<"$NODES_OUT"; else echo "$NODES_OUT"; fi ;;
        *'get pods -A -l cnpg.io/instanceRole=primary'*)
            if (( NOW < PRIMARY_MOVED_AT )); then echo "postgres-cluster-11 k3s-worker-64 True"
            else echo "postgres-cluster-11 k3s-worker-63 True"; fi ;;
        *'get clusters.postgresql.cnpg.io'*) echo "Cluster in healthy state" ;;
        *' drain '*)
            [[ -f $STATE/pending-$NODE ]] || return 7
            [[ -z $DRAIN_FAIL || " $* " != *" $DRAIN_FAIL "* ]] ;;
        *' uncordon '*) [[ -z $UNCORDON_FAIL || " $* " != *" $UNCORDON_FAIL "* ]] ;;
        *' cordon '*) [[ -z $CORDON_FAIL || " $* " != *" $CORDON_FAIL "* ]] ;;
        *'silence expire'*) [[ -z $EXPIRE_FAIL || " $* " != *" $EXPIRE_FAIL "* ]] ;;
        *'get pods -A -l app.kubernetes.io/component=volume-backup'*)
            echo $(( $(cat "$work/skew" 2>/dev/null || echo 0) + VB_SECS )) >"$work/skew"
            (( VB_FAIL )) && return 1
            (( NOW < VB_UNTIL )) && echo "$VB_NODE"
            echo '<none>' ;;
        *'silence add'*)
            [[ " $* " == *" -q "* ]] && return 1
            (( SILENCE_RC == 0 )) || return "$SILENCE_RC"
            echo x >>"$work/silences"
            local n; n=$(wc -l <"$work/silences")
            (( n == BACKUP_ON_SILENCE )) && touch "$work/backup-on"
            (( n == BREAK_SILENCE_FILE )) && { rm -f "$STATE/silence-$NODE"; mkdir "$STATE/silence-$NODE"; }
            echo "silence-$n" ;;
        *) return 0 ;;
    esac
}
apt_run() {
    echo "apt_run $1" >>"$work/calls"
    [[ $1 == update ]] && (( LOCK_STRAY )) && touch "$STATE/lock/stray"
    case $1 in
        simulate)
            if (( SIM_BIG )); then for ((i = 0; i < 20000; i++)); do echo "Inst pkg$i [1] (2 x)"; done; else echo "$SIM_OUT"; fi
            return "$SIM_RC" ;;
        upgrade)
            nap "$APT_SECS"
            (( BACKUP_AFTER_APT )) && TASKS='[{"type":"vzdump","node":"takaros","starttime":1}]'
            return "$APT_RC" ;;
    esac
}
notify() { echo "notify $1" >>"$work/calls"; echo "$2" >>"$work/mail"; }
esp_free() { echo "esp_free" >>"$work/calls"; [[ -z $ESP_OUT ]] || echo "$ESP_OUT"; return "$ESP_RC"; }
do_reboot() { echo "do_reboot $NOW" >>"$work/calls"; return "$REBOOT_RC"; }
port_open() { echo "port_open $*" >>"$work/calls"; (( NOW - $(cut -d' ' -f1 "$STATE/pending-$NODE") >= TRUENAS_UP_AFTER )); }
now() { echo $(( NOW + $(cat "$work/skew" 2>/dev/null || echo 0) )); }
nap() { NOW=$((NOW + $1)); (( CLEAR_ON_NAP )) && rm -f "$work/backup-on"; }

called() { grep -q -- "$1" "$work/calls"; }
run_main() { ( main "$@" ) >"$work/out" 2>&1; }
# Guest status changes for after-boot tests.
guests_after_boot() {
    RES=$(python3 -c 'import json,sys
r=json.loads(sys.argv[1])
for g in r:
    if g["name"] in sys.argv[2].split(): g["status"]="stopped"
print(json.dumps(r))' "$res_ok" "$ONBOOT_STOPPED")
}

# ---- run ----

reset; NODE=takaros
run_main run || fail "not_today: must exit 0"
[[ ! -s $work/calls ]] || fail "not_today: no call expected, got $(cat "$work/calls")"

reset; touch "$STATE/failed"
run_main run
called 'notify skipped' || fail "failed_marker: must report a skip"
called 'drain' && fail "failed_marker: must not drain"
called 'apt_run' && fail "failed_marker: must not run apt"

reset; STATUS=${status_ok/\"quorate\":1/\"quorate\":0}
run_main run; called 'notify skipped' || fail "not_quorate: must report a skip"
called 'apt_run' && fail "not_quorate: must not run apt"
reset; STATUS=${status_ok/\"name\":\"patroklos\",\"online\":1/\"name\":\"patroklos\",\"online\":0}
run_main run; called 'notify skipped' || fail "node_offline: must report a skip"

reset; TASKS='[{"type":"vzdump","node":"evanthoulaki","starttime":1}]'
run_main run
called 'notify skipped' || fail "backup_running: must skip once 06:00 passes"
grep -q -i backup "$work/mail" || fail "backup_running: the report must name the backup"
called 'apt_run' && fail "backup_running: must not run apt"
reset; TASKS='[{"type":"vzdump","node":"evanthoulaki","starttime":1,"endtime":2}]'
run_main run; called 'notify skipped' && fail "backup_finished: a finished backup must not block"

reset; NODES_OUT=${nodes_ok/k3s-master-52   <none>   True/k3s-master-52   true   True}
run_main run; called 'notify skipped' || fail "k3s_cordoned: must report a skip"
called ' drain ' && fail "k3s_cordoned: must not drain"
reset; NODES_OUT=${nodes_ok/k3s-master-52   <none>   True/k3s-master-52   <none>   False}
run_main run; called 'notify skipped' || fail "k3s_not_ready: must report a skip"

reset; SIM_OUT='0 upgraded, 0 newly installed'
run_main run || fail "nothing_to_do: must exit 0"
called 'notify' && fail "nothing_to_do: must not report"
called 'silence add' && fail "nothing_to_do: must not silence"
called ' drain ' && fail "nothing_to_do: must not drain"

reset; SIM_OUT=$'0 upgraded, 0 newly installed\n3 not fully installed or removed.\nConf initramfs-tools (0.148.4 Debian:13.8/stable [all])'
run_main run || fail "half_upgrade: must exit 0: $(cat "$work/out")"
called 'apt_run upgrade' || fail "half_upgrade: unconfigured packages must be finished"
called 'do_reboot' || fail "half_upgrade: must reboot"

reset; ESP_OUT=$'AAAA-1111 300\nD2AA-F380 0'
run_main run
called 'notify skipped' || fail "esp_full: must report a skip"
grep -q 'D2AA-F380 0 MB' "$work/mail" || fail "esp_full: the report must name the ESP"
called 'silence add' && fail "esp_full: must not silence"
called ' cordon ' && fail "esp_full: must not cordon"
called 'apt_run upgrade' && fail "esp_full: must not upgrade"
[[ -d $STATE/lock || -e $STATE/failed ]] && fail "esp_full: must leave neither lock nor failed marker"

reset; ESP_OUT='D2AA-F380 149'
run_main run; called 'notify skipped' || fail "esp_low: 149 MB must skip"
reset; ESP_OUT='D2AA-F380 150'
run_main run || fail "esp_enough: 150 MB must run: $(cat "$work/out")"
called 'notify skipped' && fail "esp_enough: must not skip"

reset; ESP_RC=1 ESP_OUT=''
run_main run; called 'notify skipped' || fail "esp_unreadable: must report a skip"
called ' cordon ' && fail "esp_unreadable: must not cordon"

reset; ESP_OUT=''
run_main run || fail "no_proxmox_boot: a node without synced ESPs must run: $(cat "$work/out")"
called 'do_reboot' || fail "no_proxmox_boot: must reboot"

reset; SIM_OUT='0 upgraded, 0 newly installed'
run_main run
called 'esp_free' && fail "nothing_to_do: the ESP check must not run without work"

grep -qx 'OnCalendar=\*-\*-\* 05:00:00 UTC' "$dir/pve-auto-update.timer" || fail "timer: must start at 05:00 UTC"

# 2027-07-01 is day 21000 (shypowder) and in Oslo summer time.
reset; NOW=$(( 21000 * 86400 + 5 * 3600 ))
TZ=Europe/Oslo run_main run || fail "utc_cutoff: 05:00 UTC must run in summer: $(cat "$work/out")"
called 'do_reboot' || fail "utc_cutoff: 05:00 UTC must reboot in summer: $(cat "$work/out")"
reset; NOW=$(( 21000 * 86400 + 6 * 3600 ))
TZ=Europe/Oslo run_main run || fail "utc_cutoff: must exit 0 after the cutoff"
grep -q 'started after' "$work/out" || fail "utc_cutoff: 06:00 UTC must be past the cutoff"
[[ ! -s $work/calls ]] || fail "utc_cutoff: no call expected after the cutoff"

reset; VB_UNTIL=$(( NOW + 600 ))
run_main run || fail "backup_on_node: must exit 0: $(cat "$work/out")"
(( $(grep -c 'component=volume-backup' "$work/calls") > 1 )) || fail "backup_on_node: must wait for the backup pod"
[[ $(grep -n ' cordon ' "$work/calls" | tail -1 | cut -d: -f1) -lt $(grep -n 'component=volume-backup' "$work/calls" | head -1 | cut -d: -f1) ]] \
    || fail "backup_on_node: must wait after cordoning"
[[ $(grep -n ' drain ' "$work/calls" | head -1 | cut -d: -f1) -gt $(grep -n 'component=volume-backup' "$work/calls" | tail -1 | cut -d: -f1) ]] \
    || fail "backup_on_node: drains must start after the backup finished"
grep -q 'waited .* s for volume backups' "$work/out" || fail "backup_on_node: must log the wait"

reset; VB_UNTIL=$(( NOW + 2200 ))
run_main run && fail "backup_stuck: a backup still on this node after 35 minutes must fail"
called ' drain ' && fail "backup_stuck: must not drain"
called 'uncordon k3s-worker-64' || fail "backup_stuck: must uncordon"
[[ -f $STATE/failed ]] || fail "backup_stuck: must write the failed marker"

reset; VB_UNTIL=$(( NOW + 99999 )) VB_NODE=k3s-worker-63 VB_SECS=9
run_main run || fail "backup_elsewhere: must exit 0: $(cat "$work/out")"
(( $(grep -c 'component=volume-backup' "$work/calls") == 1 )) || fail "backup_elsewhere: a backup on another node must not wait"
grep -q 'for volume backups' "$work/out" && fail "backup_elsewhere: a slow query without a wait must not log a wait"

reset; VB_FAIL=1
run_main run && fail "backup_query_fails: an unreadable backup list must fail after 35 minutes"
(( $(grep -c 'component=volume-backup' "$work/calls") > 1 )) || fail "backup_query_fails: must retry"
called ' drain ' && fail "backup_query_fails: must not drain"

reset; RES=$(python3 -c 'import json,sys
r=json.loads(sys.argv[1]); print(json.dumps([g for g in r if g["name"] not in ("k3s-master-51","k3s-master-52")]))' "$res_ok")
run_main run; called 'notify skipped' || fail "no_remote_master: must report a skip"
called 'guest_exec' && fail "no_remote_master: must not call a guest"

reset; SILENCE_RC=1
run_main run; called 'notify skipped' || fail "silence_failed: must report a skip"
called ' drain ' && fail "silence_failed: must not drain"

reset; DRAIN_FAIL=k3s-worker-66
run_main run && fail "drain_partial: must exit non-zero"
called 'uncordon k3s-worker-64' || fail "drain_partial: k3s-worker-64 must be uncordoned"
called 'uncordon k3s-worker-66' || fail "drain_partial: k3s-worker-66 must be uncordoned"
called 'silence expire silence-1' || fail "drain_partial: the silence must expire"
[[ -f $STATE/failed ]] || fail "drain_partial: must write the failed marker"
called 'notify failed' || fail "drain_partial: must report"
called 'apt_run upgrade' && fail "drain_partial: must not upgrade"
called 'do_reboot' && fail "drain_partial: must not reboot"

reset; PRIMARY_MOVED_AT=$(( NOW + 300 ))
run_main run || fail "primary_moves: must exit 0: $(cat "$work/out")"
(( $(grep -c 'cnpg.io/instanceRole=primary' "$work/calls") > 1 )) || fail "primary_moves: must wait for the primary to leave this node"
[[ $(grep -n ' drain ' "$work/calls" | head -1 | cut -d: -f1) -gt $(grep -n 'cnpg.io/instanceRole=primary' "$work/calls" | tail -1 | cut -d: -f1) ]] \
    || fail "primary_moves: drains must start after the primary moved"

reset; PRIMARY_MOVED_AT=$(( NOW + 700 ))
run_main run && fail "primary_stuck: a primary still on this node after 10 minutes must fail"
called ' drain ' && fail "primary_stuck: must not drain"
called 'uncordon k3s-worker-64' || fail "primary_stuck: must uncordon"

reset; CORDON_FAIL=k3s-worker-66
run_main run && fail "cordon_fails: must exit non-zero"
called ' drain ' && fail "cordon_fails: must not drain"
called 'uncordon k3s-worker-64' || fail "cordon_fails: must uncordon what it cordoned"
[[ -f $STATE/failed ]] || fail "cordon_fails: must write the failed marker"

reset; APT_RC=100
run_main run && fail "apt_fails: must exit non-zero"
called 'uncordon k3s-worker-64' || fail "apt_fails: must uncordon"
called 'silence expire' || fail "apt_fails: the silence must expire"
[[ -f $STATE/failed ]] || fail "apt_fails: must write the failed marker"
called 'notify failed' || fail "apt_fails: must report"
called 'do_reboot' && fail "apt_fails: must not reboot"
[[ -f $STATE/pending-shypowder ]] && fail "apt_fails: must not leave a pending marker"

reset
run_main run || fail "happy_path: must exit 0: $(cat "$work/out")"
grep -Eq 'guest_exec (patroklos 1052|takaros 1051) k3s kubectl' "$work/calls" || fail "happy_path: kubectl must run on a master on another node"
called 'guest_exec shypowder' && fail "happy_path: kubectl must not run on this node"
called "silence add alertname=~.+ alertname!=Watchdog --duration=5h --author=pve-auto-update --comment=shypowder nightly update" || fail "happy_path: the first silence must cover the whole pre-reboot window"
called "silence add alertname=~.+ alertname!=Watchdog --duration=75m --author=pve-auto-update --comment=shypowder nightly update, reboot" || fail "happy_path: the reboot silence"
[[ $(cat "$STATE/silence-shypowder") == silence-2 ]] || fail "happy_path: the renewed silence ID must be saved"
called 'silence expire silence-1' || fail "happy_path: the first silence must be replaced before the reboot"
[[ -d $STATE/lock ]] || fail "happy_path: the lock must be held through the reboot"
called 'drain k3s-worker-64 --ignore-daemonsets --delete-emptydir-data --pod-selector=drain.epaflix.com/skip!=true --grace-period=60 --timeout=15m' \
    || fail "happy_path: drain flags"
called 'drain k3s-worker-66' || fail "happy_path: k3s-worker-66 must be drained"
first_drain=$(grep -n ' drain ' "$work/calls" | head -1 | cut -d: -f1)
for vm in k3s-worker-64 k3s-worker-66; do
    c=$(grep -n " kubectl cordon $vm" "$work/calls" | head -1 | cut -d: -f1)
    [[ -n $c && $c -lt $first_drain ]] || fail "happy_path: $vm must be cordoned before the first drain"
done
called 'drain nick' && fail "happy_path: only k3s VMs are drained"
[[ $(cat "$STATE/pending-shypowder") == "$(day 20000) k3s-worker-64 k3s-worker-66" ]] || fail "happy_path: pending marker"
called 'apt_run upgrade' || fail "happy_path: must upgrade"
called 'do_reboot' || fail "happy_path: must reboot"
called 'notify' && fail "happy_path: success must be quiet"
[[ $(grep -n 'apt_run upgrade' "$work/calls" | cut -d: -f1) -gt $(grep -n ' drain k3s-worker-66' "$work/calls" | cut -d: -f1) ]] \
    || fail "happy_path: upgrade must come after the drains"

reset; NODE=patroklos NOW=$(day 20003)
run_main run || fail "own_master: must exit 0: $(cat "$work/out")"
called 'guest_exec patroklos' && fail "own_master: kubectl must not use the master on the node being drained"
called 'guest_exec takaros 1051 k3s kubectl' || fail "own_master: kubectl must use the takaros master"
called 'drain k3s-master-52' || fail "own_master: patroklos's k3s VM must be drained"

reset; NODE=patroklos NOW=$(day 20003) APT_SECS=480
run_main run || fail "reboot_time: must exit 0"
[[ $(cut -d' ' -f1 "$STATE/pending-patroklos") == $(( $(day 20003) + 480 )) ]] \
    || fail "reboot_time: pending must hold the time of the reboot, not of the start"
called "do_reboot $(( $(day 20003) + 480 ))" || fail "reboot_time: reboot must follow the upgrade"

reset; mkdir "$STATE/lock"
run_main run; called 'notify skipped' || fail "locked: a held lock must block a new run"
called 'apt_run' && fail "locked: must not run apt"
[[ -d $STATE/lock ]] || fail "locked: must not release a lock it does not hold"

reset; NODES_OUT=${nodes_ok/k3s-master-52   <none>   True/k3s-master-52   true   True}
run_main run; [[ -d $STATE/lock ]] && fail "skip_releases_lock: a skip must release the lock"
reset; SIM_OUT='0 upgraded'
run_main run; [[ -d $STATE/lock ]] && fail "nothing_releases_lock: nothing to do must release the lock"

reset; TASKS_FAIL_NODE=patroklos
run_main run; called 'notify skipped' || fail "tasks_unreadable: must report a skip"
called 'apt_run' && fail "tasks_unreadable: must not run apt"

reset; BACKUP_AFTER_APT=1
run_main run && fail "backup_during_upgrade: must exit non-zero"
called 'do_reboot' && fail "backup_during_upgrade: must not reboot while a backup runs"
called 'uncordon k3s-worker-64' || fail "backup_during_upgrade: must uncordon"
[[ -f $STATE/failed ]] || fail "backup_during_upgrade: must write the failed marker"

reset; FAIL_DURING_STATUS=1
run_main run; called 'apt_run' && fail "failed_after_check: a failed marker written before the lock must stop the run"
[[ -d $STATE/lock ]] && fail "failed_after_check: must release the lock"

reset; TASKS_OBJ=1
( export PYTHONOPTIMIZE=1; run_main run ); called 'notify skipped' || fail "tasks_object: a task reply that is not a list must skip, even with python -O"

reset; SIM_OUT='0 upgraded' LOCK_STRAY=1
run_main run; grep -q "$STATE/lock" "$work/mail" 2>/dev/null || fail "lock_stuck_nothing: a lock that cannot be released must be reported"

reset; BACKUP_ON_SILENCE=2 CLEAR_ON_NAP=1
run_main run || fail "backup_during_renewal: must exit 0: $(cat "$work/out")"
[[ $(wc -l <"$work/silences") == 3 ]] || fail "backup_during_renewal: must wait and renew again before rebooting"
called 'do_reboot' || fail "backup_during_renewal: must reboot once the backup ends"

reset; BREAK_SILENCE_FILE=2
run_main run && fail "renewal_write_fails: must exit non-zero"
called 'silence expire silence-1' || fail "renewal_write_fails: the first silence must expire"
called 'silence expire silence-2' || fail "renewal_write_fails: the new silence must expire"

reset; EXPIRE_FAIL=silence-1 REBOOT_RC=1
run_main run
[[ $(grep -c 'silence expire silence-1' "$work/calls") -ge 2 ]] || fail "old_expire_fails: abort must retry the earlier silence"
grep -q silence-1 "$work/mail" || fail "old_expire_fails: the report must name the earlier silence"

reset; EXPIRE_FAIL=silence-1 BACKUP_ON_SILENCE=2 CLEAR_ON_NAP=1 REBOOT_RC=1
run_main run
grep -q silence-1 "$work/mail" || fail "old_expire_twice: an unexpired silence must survive a second renewal"

reset; REBOOT_RC=1
run_main run && fail "reboot_fails: must exit non-zero"
called 'uncordon k3s-worker-66' || fail "reboot_fails: must uncordon"
called 'silence expire' || fail "reboot_fails: the silence must expire"

reset; mkdir "$STATE/silence-shypowder"
run_main run && fail "silence_write_fails: must exit non-zero"
called 'silence expire silence-1' || fail "silence_write_fails: must expire the silence by its ID"
called ' drain ' && fail "silence_write_fails: must not drain"

reset; SIM_RC=100
run_main run; called 'notify skipped' || fail "simulate_fails: must report a skip"
called 'apt_run upgrade' && fail "simulate_fails: must not upgrade"

reset; SIM_BIG=1
run_main run || fail "simulate_big: must exit 0: $(cat "$work/out")"
called 'apt_run upgrade' || fail "simulate_big: a long package list must still upgrade"

reset; NODE=takaros
run_main run --now || fail "now_flag: must exit 0"
called 'apt_run upgrade' || fail "now_flag: --now must run on a node that is not today's"
reset; NOW=$(( $(day 20000) + 3 * 3600 ))
run_main run; called 'apt_run' && fail "after_cutoff: a run started after 06:00 must not run"
reset; NOW=$(( $(day 20000) + 3 * 3600 ))
run_main run --now; called 'apt_run upgrade' || fail "now_flag: --now must ignore the 06:00 cutoff"
reset; touch "$STATE/failed"; NODE=takaros
run_main run --now; called 'apt_run' && fail "now_flag: --now must still respect the failed marker"

# ---- after-boot ----
pending() { echo "$1 k3s-worker-64 k3s-worker-66" >"$STATE/pending-$NODE"; echo 0f00d-silence >"$STATE/silence-$NODE"; mkdir -p "$STATE/lock"; }

reset
run_main after-boot || fail "no_pending: must exit 0"
[[ ! -s $work/calls ]] || fail "no_pending: no call expected, got $(cat "$work/calls")"

reset; pending "$NOW"
run_main after-boot || fail "happy_boot: must exit 0: $(cat "$work/out")"
called 'uncordon k3s-worker-64' || fail "happy_boot: must uncordon k3s-worker-64"
called 'uncordon k3s-worker-66' || fail "happy_boot: must uncordon k3s-worker-66"
[[ -f $STATE/pending-shypowder ]] && fail "happy_boot: must remove the pending marker"
[[ -d $STATE/lock ]] && fail "happy_boot: must release the lock"
[[ -f $STATE/failed ]] && fail "happy_boot: must not fail"
called 'notify' && fail "happy_boot: success must be quiet"
called 'silence expire' && fail "happy_boot: the silence runs out on its own"
called 'port_open' && fail "happy_boot: only patroklos waits for TrueNAS"

reset; pending "$NOW"; NOT_READY_UNTIL=$(( NOW + 1801 ))
run_main after-boot && fail "k3s_timeout: must exit non-zero"
[[ -f $STATE/failed ]] || fail "k3s_timeout: must write the failed marker"
called 'silence expire 0f00d-silence' || fail "k3s_timeout: the silence must expire"
called 'notify failed' || fail "k3s_timeout: must report"
called 'uncordon k3s-worker-64' || fail "k3s_timeout: must still try to uncordon"
[[ -f $STATE/pending-shypowder ]] && fail "k3s_timeout: must remove the pending marker"
reset; pending "$NOW"; NOT_READY_UNTIL=$(( NOW + 600 ))
run_main after-boot || fail "k3s_late: Ready after 10 minutes must succeed"

reset; pending "$NOW"; ONBOOT_STOPPED=nick; guests_after_boot
run_main after-boot && fail "guest_down: must exit non-zero"
grep -q nick "$work/mail" || fail "guest_down: the report must name the guest"
reset; pending "$NOW"; UNCORDON_FAIL=k3s-worker-64
run_main after-boot && fail "uncordon_partial: must exit non-zero"
called 'uncordon k3s-worker-66' || fail "uncordon_partial: must still uncordon k3s-worker-66"
grep -q k3s-worker-64 "$work/mail" || fail "uncordon_partial: the report must name the cordoned node"
[[ -f $STATE/pending-shypowder ]] || fail "uncordon_partial: must keep the pending marker while a node is cordoned"
[[ -d $STATE/lock ]] || fail "uncordon_partial: must keep the lock while a node is cordoned"
grep -q 'pending-shypowder' "$work/mail" || fail "uncordon_partial: the report must say which markers to remove"

reset; pending "$NOW"; NOT_READY_UNTIL=$(( NOW + 1801 )); mkdir "$STATE/failed"
run_main after-boot
[[ -f $STATE/pending-shypowder ]] || fail "failed_unwritable: without a failed marker the pending marker must stay"
[[ -d $STATE/lock ]] || fail "failed_unwritable: without a failed marker the lock must stay"

reset; pending "$NOW"; touch "$STATE/lock/stray"
run_main after-boot && fail "release_fails: a lock that cannot be removed must fail"
grep -q lock "$work/mail" || fail "release_fails: the report must name the lock"

reset; mkdir -p "$STATE/lock" "$STATE/pending-shypowder/x"
out=$(release) && fail "release_pending_stuck: must fail when the pending marker stays"
[[ -d $STATE/lock ]] || fail "release_pending_stuck: must keep the lock while the pending marker stays"
[[ $out == *pending-shypowder* && $out == *lock* ]] || fail "release_pending_stuck: must name the marker and the kept lock: $out"

reset; pending "$NOW"; RES='not json'
run_main after-boot && fail "resources_unparsable: unreadable guest status must fail"

reset; pending "$NOW"; ONBOOT_STOPPED=nick; guests_after_boot; CONFIG_FAIL=1041
run_main after-boot && fail "config_unreadable: an unreadable guest config must fail"
grep -q nick "$work/mail" || fail "config_unreadable: the report must name the guest"

reset; pending "$NOW"; ONBOOT_STOPPED=nick; guests_after_boot; CONFIG_BAD=1041
run_main after-boot && fail "config_unparsable: an unparsable guest config must fail"

reset; pending "$NOW"; ONBOOT_STOPPED=tmpl; guests_after_boot
run_main after-boot || fail "template_stopped: a stopped template is not a down guest"

reset; NODE=patroklos; pending "$NOW"; TRUENAS_UP_AFTER=601
run_main after-boot && fail "truenas_slow: over 600 s must fail"
grep -q -i truenas "$work/mail" || fail "truenas_slow: the report must name TrueNAS"
called 'uncordon k3s-worker-64' || fail "truenas_slow: must uncordon"
reset; NODE=patroklos; pending "$NOW"; TRUENAS_UP_AFTER=300
run_main after-boot || fail "truenas_ok: 300 s must succeed: $(cat "$work/out")"
grep -q 'TrueNAS iSCSI answered 30[0-4] s' "$work/out" || fail "truenas_ok: must log the seconds: $(cat "$work/out")"

# ---- guest_exec polling ----
POLLS=0 EXIT_AFTER=0
pvesh() {
    case $1 in
        create) echo '{"pid":7}' ;;
        get) POLLS=$((POLLS + 1))
            if (( NOW - START >= EXIT_AFTER )); then echo '{"exited":1,"exitcode":0,"out-data":"ok"}'; else echo '{"exited":0}'; fi ;;
    esac
}
NOW=1000 START=1000 EXIT_AFTER=1000
out=$(GUEST_TIMEOUT=1200 real_guest_exec takaros 1051 k3s kubectl drain x) || fail "guest_slow: a command that ends after 1000 s within a 1200 s deadline must succeed"
NOW=1000 START=1000 EXIT_AFTER=1000
real_guest_exec takaros 1051 k3s kubectl get nodes >/dev/null; rc=$?
[[ $rc == 124 ]] || fail "guest_deadline: the default deadline must stop polling before 1000 s (rc $rc)"
unset -f pvesh

echo "pve-auto-update.test.sh: ok"
