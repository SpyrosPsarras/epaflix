#!/usr/bin/env bash
# pbs-datastore-hook.sh - Proxmox hookscript for the PBS container (LXC 1031) on patroklos.
#
# The datastores live on TrueNAS (VM 1200, same host) as NFS exports, each mounted on
# the host by a noauto fstab entry and bind-mounted into the CT:
#   VMs-NFS  mpara-tank-lan/pbs          /mnt/pbs-datastore  CT /mnt/VMs          (mp0)
#   offsite  mpara-tank-lan/pbs-offsite  /mnt/pbs-offsite    CT /mnt/offsite/store (mp1)
# At boot TrueNAS is still starting, so pre-start waits for every export instead of
# starting PBS on an empty local directory (those directories are chattr +i, so nothing
# can write to rpool by mistake).
# post-stop unmounts while TrueNAS is still up (it starts first and stops last), so
# the host does not keep a hard NFS mount that would hang its shutdown.
#
# A hard mount blocks on an unreachable server. Mount state comes from
# /proc/self/mountinfo, which never touches NFS. Every call that does touch it runs
# under timeout -k (NFS waits are killable with SIGKILL), and umount runs with -c so
# it does not stat or readlink the path first.
#
# Install on patroklos:
#   install -m 0755 pbs-datastore-hook.sh /var/lib/vz/snippets/
#   pct set 1031 --hookscript local:snippets/pbs-datastore-hook.sh
set -u

# Proxmox runs post-stop inside LXC's private mount namespace, where umount would only
# drop a private copy. Re-run in the host namespace (PID 1's) so mount and umount are real.
if [ "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ]; then
    exec nsenter --mount=/proc/1/ns/mnt -- "$BASH" "$0" "$@"
fi

# "host mount point|NFS source|entry that must exist inside it"
MOUNTS=(
    "${PBS_DATASTORE_MNT:-/mnt/pbs-datastore}|${PBS_DATASTORE_SRC:-192.168.10.200:/mnt/mpara-tank-lan/pbs}|.chunks"
    "${PBS_OFFSITE_MNT:-/mnt/pbs-offsite}|${PBS_OFFSITE_SRC:-192.168.10.200:/mnt/mpara-tank-lan/pbs-offsite}|.chunks"
)
WAIT="${PBS_DATASTORE_WAIT:-600}"
vmid="$1" phase="$2"

# Source of the top mount on MNT, empty if none. mountinfo: field 5 is the mount point,
# the source follows the fstype after the "-" separator.
# shortcut: no octal unescaping, fine while MNT and SRC have no spaces.
mount_source() {
    awk -v m="$MNT" '$5 == m { for (i = 7; i < NF; i++) if ($i == "-") src = $(i + 2) } END { print src }' /proc/self/mountinfo
}
is_mounted() { [ -n "$(mount_source)" ]; }

unmount() {
    timeout -k 5 30 umount -c "$MNT" ||
        timeout -k 5 30 umount -c -f "$MNT" ||
        timeout -k 5 30 umount -c -l "$MNT"
    ! is_mounted
}

# ready MNT SRC MARK: MNT is the TrueNAS export SRC and MARK exists inside it.
ready() {
    MNT="$1"
    is_mounted || timeout -k 5 60 mount "$MNT" 2>/dev/null
    is_mounted || return 1
    # Only the TrueNAS export counts: a local mount with .chunks would put backups on rpool.
    [ "$(mount_source)" = "$2" ] && timeout -k 5 10 test -e "$MNT/$3" && return 0
    # Mounted but not the datastore: do not leave it mounted for a CT that will not start.
    unmount
    return 1
}

case "$phase" in
pre-start)
    deadline=$((SECONDS + WAIT))
    for entry in "${MOUNTS[@]}"; do
        IFS='|' read -r mnt src mark <<<"$entry"
        until ready "$mnt" "$src" "$mark"; do
            if ((SECONDS >= deadline)); then
                echo "CT $vmid: $mnt is not mounted from $src or has no $mark after ${WAIT}s, not starting PBS" >&2
                exit 1
            fi
            sleep 10
        done
    done
    exit 0
    ;;
post-stop)
    failed=0
    for entry in "${MOUNTS[@]}"; do
        IFS='|' read -r MNT _ _ <<<"$entry"
        if is_mounted && ! unmount; then
            echo "CT $vmid: $MNT is still mounted after umount, umount -f and umount -l" >&2
            failed=1
        fi
    done
    exit "$failed"
    ;;
esac
exit 0
