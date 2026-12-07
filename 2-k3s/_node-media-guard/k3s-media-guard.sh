#!/usr/bin/env bash
# k3s-media-guard - ExecStartPre of k3s-agent on every worker (drop-in media-guard.conf).
#
# Media pods (tdarr-node, Jellyfin, HolyArrs) use hostPath /mnt/k3s-media, type Directory.
# Without the TrueNAS NFS mount they would write into the empty local directory, and
# DaemonSets ignore a cordon. So k3s-agent starts only when the export is mounted there.
# A failure makes systemd restart the agent every 5 s (Restart=always), so after a power
# cut the workers wait for TrueNAS on their own.
#
# Mount state comes from /proc/self/mountinfo, which never touches NFS, so a hung hard
# mount cannot block the check. The mount itself runs under timeout -k.
#
# Install: bash 2-k3s/_node-media-guard/apply.sh <node>...
set -u
MOUNTINFO="${MEDIA_GUARD_MOUNTINFO:-/proc/self/mountinfo}"
MNT="${MEDIA_GUARD_PATH:-/mnt/k3s-media}"
SRC="${MEDIA_GUARD_SOURCE:-192.168.10.200:/mnt/mpara-tank-lan/media}"
WANT="nfs4 $SRC"

log() { logger -t k3s-media-guard "$*"; echo "k3s-media-guard: $*" >&2; }

# "fstype source" of the top mount on MNT, empty if none. Fields 1 and 2 are the mount
# and parent IDs, field 5 the mount point; fstype and source follow the "-" separator.
# Row order is not stacking order, so the top mount is the one at MNT that is no other
# MNT mount's parent. Field 4 is the mount's root inside its filesystem; a bind mount of
# a subdirectory has a root other than "/" and does not count as the export.
# shortcut: no octal unescaping, fine while MNT and SRC have no spaces.
top_mount() {
    awk -v m="$MNT" '$5 == m {
        for (i = 7; i < NF; i++) if ($i == "-") desc[$1] = $(i + 1) " " $(i + 2) ($4 == "/" ? "" : " root=" $4)
        parent[$2] = 1
    }
    END { for (id in desc) if (!(id in parent)) print desc[id] }' "$MOUNTINFO"
}

current=$(top_mount)
if [ "$current" = "$WANT" ]; then
    log "ok: $MNT is $WANT"
    exit 0
fi
if [ -n "$current" ]; then
    log "refusing: $MNT has '$current' mounted, expected '$WANT'"
    exit 1
fi
if ! timeout -k 5 60 mount "$MNT"; then
    log "mount $MNT failed"
    exit 1
fi
current=$(top_mount)
if [ "$current" = "$WANT" ]; then
    log "ok: mounted $MNT from $SRC"
    exit 0
fi
log "after mount, $MNT has '$current', expected '$WANT'"
exit 1
