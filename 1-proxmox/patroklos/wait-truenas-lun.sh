#!/usr/bin/env bash
# wait-truenas-lun.sh - Proxmox hookscript for VM 1062 (k3s-worker-62) on patroklos.
#
# 1062's root disk is LVM volume group truenas-w62 on a zvol that TrueNAS (VM 1200, same
# host) exports over iSCSI. Proxmox has only an lvm storage for it, no iscsi storage, so
# pvestatd never logs in by itself and this hook owns the session.
# pre-start waits for TrueNAS (iSCSI and NFS ports), logs in and waits for the volume
# group, because Proxmox activates volumes only after pre-start. On failure it cleans up,
# so a failed start leaves no session.
# post-stop deactivates the volume group and logs out of this target only, while TrueNAS
# is still up (1062 stops first), so the host never holds a session to a stopped target.
# It never logs out while a logical volume is still active, which would pull the device
# from under it; it keeps the session and fails instead. Planned TrueNAS outages still
# check by hand that 1062 is stopped, the VG inactive and no session left.
#
# Every iSCSI and LVM call runs under timeout -k. Logs go to the journal with tag
# wait-truenas-lun and to the task log.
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
has_session() { timeout -k 5 30 iscsiadm -m session 2>/dev/null | awk -v t="$TARGET_IQN" '$4 == t { f = 1 } END { exit !f }'; }
vg_present() { timeout -k 5 30 vgs --noheadings -o vg_name "$VG" >/dev/null 2>&1; }

# Deactivate the VG, then log out only if no LV is active. Returns 0 when no session is left.
cleanup() {
    timeout -k 5 60 vgchange -an "$VG" >/dev/null 2>&1
    if vg_present; then
        local active
        if ! active=$(timeout -k 5 30 lvs --noheadings -o lv_active "$VG" 2>/dev/null); then
            log "cannot read LV state of $VG, keeping the session"
            return 1
        fi
        if grep -qw active <<<"$active"; then
            log "a logical volume in $VG is still active, keeping the session"
            return 1
        fi
    fi
    if has_session; then
        node --logout >/dev/null 2>&1 || log "logout of $TARGET_IQN failed"
    fi
    if has_session; then
        log "session to $TARGET_IQN still present"
        return 1
    fi
    log "$VG inactive, no session to $TARGET_IQN"
}

case "$phase" in
pre-start)
    deadline=$((SECONDS + WAIT))
    until ports_open; do
        if ((SECONDS >= deadline)); then
            log "TrueNAS ports 3260 and 2049 not open after ${WAIT}s, not starting"
            exit 1
        fi
        sleep 5
    done
    if ! has_session; then
        node --login >/dev/null 2>&1 || log "login to $TARGET_IQN failed, retrying"
    fi
    while :; do
        if has_session; then
            node -R >/dev/null 2>&1
            if vg_present; then
                log "$VG present"
                exit 0
            fi
        else
            node --login >/dev/null 2>&1
        fi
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
