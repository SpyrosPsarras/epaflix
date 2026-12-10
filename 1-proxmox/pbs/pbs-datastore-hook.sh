#!/usr/bin/env bash
# pbs-datastore-hook.sh - Proxmox hookscript for the PBS container (LXC 1031) on patroklos.
#
# The datastore VMs-NFS lives on TrueNAS (VM 1200, same host) as the NFS export
# mpara-tank-lan/pbs, mounted on the host at /mnt/pbs-datastore (noauto fstab entry)
# and bind-mounted into the CT as /mnt/VMs. At boot TrueNAS is still starting, so
# pre-start waits for the export instead of starting PBS on the empty local directory
# (that directory is chattr +i, so nothing can write to rpool by mistake).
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

MNT="${PBS_DATASTORE_MNT:-/mnt/pbs-datastore}"
SRC="${PBS_DATASTORE_SRC:-192.168.10.200:/mnt/mpara-tank-lan/pbs}"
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

case "$phase" in
pre-start)
    deadline=$((SECONDS + WAIT))
    while :; do
        is_mounted || timeout -k 5 60 mount "$MNT" 2>/dev/null
        if is_mounted; then
            # Only the TrueNAS export counts: a local mount with .chunks would put backups on rpool.
            [ "$(mount_source)" = "$SRC" ] && timeout -k 5 10 test -d "$MNT/.chunks" && exit 0
            # Mounted but not the datastore: do not leave it mounted for a CT that will not start.
            unmount
        fi
        ((SECONDS < deadline)) || break
        sleep 10
    done
    echo "CT $vmid: $MNT is not mounted or has no .chunks after ${WAIT}s, not starting PBS" >&2
    exit 1
    ;;
post-stop)
    if is_mounted && ! unmount; then
        echo "CT $vmid: $MNT is still mounted after umount, umount -f and umount -l" >&2
        exit 1
    fi
    ;;
esac
exit 0
