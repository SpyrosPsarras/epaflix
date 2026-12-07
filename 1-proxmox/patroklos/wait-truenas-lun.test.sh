#!/usr/bin/env bash
# Checks wait-truenas-lun.sh with stubbed nc, iscsiadm, LVM, logger, sleep and timeout.
# No Proxmox, iSCSI or LVM state is changed.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
iqn=iqn.2005-10.org.freenas.ctl:k3s-worker-62

mkdir "$work/bin"
stub() { printf '#!/usr/bin/env bash\n%s\n' "$2" >"$work/bin/$1"; chmod +x "$work/bin/$1"; }
stub nc 'echo "nc $*" >>"$WORK/calls"; for p in ${CLOSED_PORTS:-}; do [ "$5" = "$p" ] && exit 1; done; exit 0'
stub iscsiadm 'echo "iscsiadm $*" >>"$WORK/calls"
case "$*" in
"-m session") [ -n "${SESSION_FAIL:-}" ] && exit 1
              [ -e "$WORK/session" ] || exit 21
              echo "tcp: [1] 192.168.10.200:3260,1 '"$iqn"' (non-flash)"; exit 0 ;;
*--login*) touch "$WORK/session" ;;
*--logout*) rm -f "$WORK/session" ;;
*" -R"*) n=$(( $(cat "$WORK/rescans" 2>/dev/null || echo 0) + 1 )); echo $n >"$WORK/rescans"
         [ -n "${VG_AFTER_RESCANS:-}" ] && [ "$n" -ge "$VG_AFTER_RESCANS" ] && touch "$WORK/vg" ;;
esac
exit 0'
stub vgs 'echo "vgs $*" >>"$WORK/calls"; [ -e "$WORK/vg" ]'
stub dmsetup 'echo "dmsetup $*" >>"$WORK/calls"; [ -n "${DM_FAIL:-}" ] && exit 1; echo "pve-root"; [ -e "$WORK/lv_active" ] && echo "truenas--w62-vm--1062--disk--0"; exit 0'
stub vgchange 'echo "vgchange $*" >>"$WORK/calls"; [ -n "${STICKY_LV:-}" ] || rm -f "$WORK/lv_active"'
stub logger 'echo "logger $*" >>"$WORK/calls"'
stub sleep ':'
stub timeout 'while [ $# -gt 0 ] && { [[ $1 == -* ]] || [[ $1 =~ ^[0-9]+$ ]]; }; do shift; done; exec "$@"'

# hook <phase> [VAR=value...]; state flags: session, vg, lv_active files. Leaves exit code in $rc.
hook() {
    local phase=$1; shift
    : >"$work/calls"; rm -f "$work/rescans"
    rc=0
    env WORK="$work" PATH="$work/bin:$PATH" WTL_WAIT=30 "$@" bash "$dir/wait-truenas-lun.sh" 1062 "$phase" 2>/dev/null || rc=$?
}
state() { rm -f "$work/session" "$work/vg" "$work/lv_active"; for f in "$@"; do touch "$work/$f"; done; }
count() { grep -c -- "$1" "$work/calls" || true; }
tagged() { [ "$(count '^logger ')" = "$(count '^logger -t wait-truenas-lun ')" ] && [ "$(count '^logger ')" -gt 0 ] || fail "logs_with_tag: $1"; }

state
hook pre-start VG_AFTER_RESCANS=2
[ "$rc" = 0 ] || fail "pre_start_logs_in_and_waits_for_vg: rc=$rc"
[ "$(count '--login')" = 1 ] || fail "pre_start_logs_in_and_waits_for_vg: one login expected"
grep -q -- "-T $iqn -p 192.168.10.200 --login" "$work/calls" || fail "login must name the target and portal"
[ "$(count ' -R')" = 2 ] || fail "pre_start_logs_in_and_waits_for_vg: must keep rescanning until the VG appears"
tagged pre-start

state session vg
hook pre-start
[ "$rc" = 0 ] && [ "$(count '--login')" = 0 ] || fail "pre_start_reuses_session: rc=$rc logins=$(count '--login')"

state
hook pre-start WTL_WAIT=0
[ "$rc" = 1 ] || fail "pre_start_times_out_and_cleans_up: rc=$rc"
grep -q "vgchange -an truenas-w62" "$work/calls" || fail "pre_start_times_out_and_cleans_up: no vgchange -an"
grep -q -- "-T $iqn -p 192.168.10.200 --logout" "$work/calls" || fail "pre_start_times_out_and_cleans_up: no logout of the target"
[ -e "$work/session" ] && fail "pre_start_times_out_and_cleans_up: session left behind"
tagged timeout

state
hook pre-start CLOSED_PORTS=2049 WTL_WAIT=0
[ "$rc" = 1 ] && [ "$(count '--login')" = 0 ] || fail "pre_start_waits_for_both_ports: rc=$rc logins=$(count '--login')"

state session vg lv_active
hook post-stop
[ "$rc" = 0 ] || fail "post_stop_logs_out_target_only: rc=$rc"
[ "$(grep -n 'vgchange -an truenas-w62' "$work/calls" | cut -d: -f1)" -lt "$(grep -n -- '--logout' "$work/calls" | cut -d: -f1)" ] \
    || fail "post_stop_logs_out_target_only: vgchange must come before logout"
grep -q -- "-T $iqn -p 192.168.10.200 --logout" "$work/calls" || fail "post_stop_logs_out_target_only: logout must name the target"
tagged post-stop

state session vg lv_active
hook post-stop STICKY_LV=1
[ "$rc" = 1 ] && [ "$(count '--logout')" = 0 ] && [ -e "$work/session" ] \
    || fail "post_stop_keeps_session_with_active_lv: rc=$rc logouts=$(count '--logout')"
grep -q '^logger -t wait-truenas-lun .*still mapped' "$work/calls" || fail "post_stop_keeps_session_with_active_lv: no failure log"

state
hook pre-start VG_AFTER_RESCANS=1 WTL_WAIT=0
[ "$rc" = 0 ] && [ -e "$work/session" ] || fail "a login that succeeds at the deadline must still check the VG, rc=$rc"

state session vg lv_active
hook post-stop DM_FAIL=1
[ "$rc" = 1 ] && [ "$(count '--logout')" = 0 ] || fail "a failed device-mapper check must keep the session, rc=$rc"

state session vg
hook post-stop SESSION_FAIL=1
[ "$rc" = 1 ] && [ "$(count '--logout')" = 0 ] || fail "an unreadable session list must not count as logged out, rc=$rc"

state session vg
hook pre-start CLOSED_PORTS=2049 WTL_WAIT=0
[ "$rc" = 1 ] && [ ! -e "$work/session" ] || fail "a port timeout with a session open must clean it up, rc=$rc"

state
hook post-stop
[ "$rc" = 0 ] || fail "post-stop with no session and no VG must succeed, rc=$rc"

for phase in post-start pre-stop; do
    state session vg
    hook "$phase"
    [ "$rc" = 0 ] && [ ! -s "$work/calls" ] || fail "other_phases_noop: $phase rc=$rc calls=$(cat "$work/calls")"
done

state
hook pre-start WTL_WAIT=0
[ "$rc" = 1 ] && [ "$(count '--login')" = 1 ] || fail "a login without the VG at the deadline must stop after one attempt, rc=$rc logins=$(count '--login')"

grep -rq -- '--logoutall' "$dir/wait-truenas-lun.sh" && fail "the hook must never use --logoutall"
echo "ok: wait-truenas-lun logs in, waits for the VG, cleans up on timeout, logs out only with no active LV"
