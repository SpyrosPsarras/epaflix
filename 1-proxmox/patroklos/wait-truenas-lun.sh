#!/usr/bin/env bash
# wait-truenas-lun.sh - Proxmox hookscript for VM 1062 (k3s-worker-62) on patroklos.
#
# 1062's root disk is LVM volume group truenas-w62 on a zvol that TrueNAS (VM 1200, same
# host) exports over iSCSI. Proxmox has only an lvm storage for it, no iscsi storage, so
# pvestatd never logs in by itself and this hook owns the session.
# pre-start waits for TrueNAS (iSCSI and NFS ports), logs in and waits for the volume
# group, because Proxmox activates volumes only after pre-start. If it gives up, it tries
# to clean up the session it may have opened.
# post-stop deactivates the volume group and logs out of this target only, while TrueNAS
# is still up (1062 stops first). It never logs out while a device of the volume group is
# still mapped, which would pull the disk from under it; it keeps the session and fails.
# Proxmox only warns on a post-stop failure and can fail a start after pre-start without
# running post-stop, so planned TrueNAS outages still check by hand that 1062 is stopped,
# the VG inactive and no session left.
#
# Every iSCSI and LVM call runs under timeout -k. A login waits 150 s, longer than the
# initial login retry window of the node record (initial_login_retry_max 8 x login_timeout
# 15 s = 120 s, the defaults; the install checks them). A login that still times out is
# logged as uncertain.
# Logs go to the journal with tag wait-truenas-lun and to the task log.
#
# Install on patroklos:
#   install -m 0755 wait-truenas-lun.sh /var/lib/vz/snippets/
#   qm set 1062 --hookscript local:snippets/wait-truenas-lun.sh
set -u

PORTAL="${WTL_PORTAL:-192.168.10.200}"
TARGET_IQN="${WTL_TARGET_IQN:-iqn.2005-10.org.freenas.ctl:k3s-worker-62}"
VG="${WTL_VG:-truenas-w62}"
WAIT="${WTL_WAIT:-600}"
vmid="$1" phase="$2"

log() { logger -t wait-truenas-lun "VM $vmid $phase: $*"; echo "wait-truenas-lun: $*" >&2; }
ports_open() { nc -z -w 2 "$PORTAL" 3260 && nc -z -w 2 "$PORTAL" 2049; }
node() { timeout -k 5 60 iscsiadm -m node -T "$TARGET_IQN" -p "$PORTAL" "$@"; }
login() { timeout -k 5 150 iscsiadm -m node -T "$TARGET_IQN" -p "$PORTAL" --login; }
vg_present() { timeout -k 5 30 vgs --noheadings -o vg_name "$VG" >/dev/null 2>&1; }

# 0 = a session to the target exists, 1 = none, 2 = unknown (iscsiadm failed).
session() {
    local out rc=0
    out=$(timeout -k 5 30 iscsiadm -m session 2>/dev/null) || rc=$?
    [ "$rc" = 0 ] || [ "$rc" = 21 ] || return 2
    rc=0
    awk -v t="$TARGET_IQN" '$4 == t { f = 1 } END { exit !f }' <<<"$out" || rc=$?
    case $rc in 0 | 1) return "$rc" ;; *) return 2 ;; esac
}

# 0 = no device-mapper device of VG is mapped, 1 = some are or the check failed.
# dm names double each "-" of the VG and LV names: truenas-w62/root -> truenas--w62-root.
vg_unmapped() {
    local names prefix
    names=$(timeout -k 5 30 dmsetup info -c --noheadings -o name 2>/dev/null) || return 1
    prefix="${VG//-/--}-"
    while IFS= read -r name; do
        [[ $name == "$prefix"* ]] && return 1
    done <<<"$names"
    return 0
}

# Deactivate the VG, then log out only when nothing of it is mapped. 0 = no session left.
cleanup() {
    timeout -k 5 60 vgchange -an "$VG" >/dev/null 2>&1
    if ! vg_unmapped; then
        log "a device of $VG is still mapped or the check failed, keeping the session"
        return 1
    fi
    session
    case $? in
    0) ;;
    1) log "$VG inactive, no session to $TARGET_IQN"; return 0 ;;
    *) log "cannot list iSCSI sessions"; return 1 ;;
    esac
    node --logout >/dev/null 2>&1 || log "logout of $TARGET_IQN failed"
    session
    case $? in
    1) log "$VG inactive, logged out of $TARGET_IQN"; return 0 ;;
    *) log "session to $TARGET_IQN still present or unknown"; return 1 ;;
    esac
}

case "$phase" in
pre-start)
    deadline=$((SECONDS + WAIT))
    until ports_open; do
        if ((SECONDS >= deadline)); then
            log "TrueNAS ports 3260 and 2049 not open after ${WAIT}s, not starting"
            cleanup
            exit 1
        fi
        sleep 5
    done
    while :; do
        session
        case $? in
        0)
            node -R >/dev/null 2>&1
            if vg_present; then
                log "$VG present"
                exit 0
            fi
            ;;
        1)
            rc=0
            login >/dev/null 2>&1 || rc=$?
            case $rc in
            0) continue ;; # check the VG once before the deadline can end the wait
            124 | 137) log "login to $TARGET_IQN timed out, its state is uncertain" ;;
            *) log "login to $TARGET_IQN failed, retrying" ;;
            esac
            ;;
        esac
        ((SECONDS < deadline)) || break
        sleep 5
    done
    log "$VG not present after ${WAIT}s, not starting"
    cleanup
    exit 1
    ;;
post-stop)
    cleanup || exit 1
    ;;
esac
exit 0
