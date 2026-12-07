#!/usr/bin/env bash
# Checks k3s-media-guard.sh and apply.sh with stubbed mount, logger, timeout and ssh.
# No node is touched.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

export_line='36 25 0:48 / /mnt/k3s-media rw,relatime shared:1 - nfs4 192.168.10.200:/mnt/mpara-tank-lan/media rw,vers=4.2'
other_line='36 25 0:48 / /mnt/k3s-media rw,relatime shared:1 - nfs4 192.168.10.200:/mnt/other rw,vers=4.2'
ext4_line='36 25 8:1 / /mnt/k3s-media rw,relatime shared:1 - ext4 /dev/sda1 rw'
sub_line='37 36 0:49 / /mnt/k3s-media/x rw,relatime shared:2 - nfs4 192.168.10.200:/mnt/mpara-tank-lan/media rw'

mkdir "$work/bin"
cat >"$work/bin/mount" <<'STUB'
#!/usr/bin/env bash
echo "mount $*" >>"$WORK/calls"
case "$MOUNT_MODE" in
ok) echo "$EXPORT_LINE" >>"$WORK/mountinfo" ;;
wrong) echo "$OTHER_LINE" >>"$WORK/mountinfo" ;;
fail) exit 32 ;;
esac
STUB
cat >"$work/bin/logger" <<'STUB'
#!/usr/bin/env bash
echo "logger $*" >>"$WORK/calls"
STUB
cat >"$work/bin/timeout" <<'STUB'
#!/usr/bin/env bash
echo "timeout $*" >>"$WORK/calls"
while [ $# -gt 0 ] && { [[ $1 == -* ]] || [[ $1 =~ ^[0-9]+$ ]]; }; do shift; done
exec "$@"
STUB
for touch in findmnt stat; do
    printf '#!/usr/bin/env bash\necho "TOUCHED %s" >>"$WORK/calls"\nexit 1\n' "$touch" >"$work/bin/$touch"
done
chmod +x "$work/bin/"*

# guard <mount mode> <mountinfo lines...>; leaves the exit code in $rc
guard() {
    local mode=$1; shift
    : >"$work/calls"; printf '%s\n' "$@" >"$work/mountinfo"
    rc=0
    WORK="$work" PATH="$work/bin:$PATH" MOUNT_MODE="$mode" EXPORT_LINE="$export_line" OTHER_LINE="$other_line" \
        MEDIA_GUARD_MOUNTINFO="$work/mountinfo" bash "$dir/k3s-media-guard.sh" 2>/dev/null || rc=$?
    ! grep -q TOUCHED "$work/calls" || fail "guard_never_touches_path: the guard called findmnt or stat"
    grep -q '^logger -t k3s-media-guard ' "$work/calls" || fail "logs_with_tag: no logger -t k3s-media-guard line"
}
mounts() { grep -c '^mount ' "$work/calls" || true; }

guard none "$export_line"
[ "$rc" = 0 ] && [ "$(mounts)" = 0 ] || fail "guard_passes_on_export: rc=$rc mounts=$(mounts)"

guard ok ""
[ "$rc" = 0 ] && [ "$(mounts)" = 1 ] || fail "guard_mounts_when_absent: rc=$rc mounts=$(mounts)"
grep -qx 'mount /mnt/k3s-media' "$work/calls" || fail "guard_mounts_when_absent: must mount /mnt/k3s-media"
grep -qx 'timeout -k 5 60 mount /mnt/k3s-media' "$work/calls" || fail "guard_mounts_when_absent: the mount must run under timeout -k 5 60"

guard fail ""
[ "$rc" = 1 ] || fail "guard_fails_when_mount_fails: rc=$rc"

guard wrong ""
[ "$rc" = 1 ] || fail "guard_fails_on_wrong_source_after_mount: rc=$rc"

guard ok "$ext4_line"
[ "$rc" = 1 ] && [ "$(mounts)" = 0 ] || fail "guard_refuses_foreign_mount: rc=$rc mounts=$(mounts)"

guard ok "$other_line"
[ "$rc" = 1 ] && [ "$(mounts)" = 0 ] || fail "guard_refuses_foreign_mount (other export): rc=$rc mounts=$(mounts)"

guard ok "$sub_line"
[ "$rc" = 0 ] && [ "$(mounts)" = 1 ] || fail "guard_ignores_submounts: rc=$rc mounts=$(mounts)"

stacked_ext4='40 36 8:1 / /mnt/k3s-media rw,relatime shared:3 - ext4 /dev/sda1 rw'
guard none "$stacked_ext4" "$export_line"
[ "$rc" = 1 ] || fail "the top mount decides: ext4 stacked over the export (listed first) must fail, rc=$rc"
bind_sub='42 36 0:48 /tv /mnt/k3s-media rw,relatime shared:5 - nfs4 192.168.10.200:/mnt/mpara-tank-lan/media rw'
guard none "$bind_sub"
[ "$rc" = 1 ] && [ "$(mounts)" = 0 ] || fail "a bind mount of a subdirectory of the export must not count, rc=$rc"
stacked_export='41 40 0:50 / /mnt/k3s-media rw,relatime shared:4 - nfs4 192.168.10.200:/mnt/mpara-tank-lan/media rw'
guard none "$stacked_export" "$stacked_ext4"
[ "$rc" = 0 ] || fail "the top mount decides: the export stacked over ext4 must pass, rc=$rc"

# apply.sh
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
node=$1; shift
echo "$node $*" >>"$WORK/calls"
cat >>"$WORK/$node.in"
[ "${BROKEN:-}" = "$node" ] && exit 1
case "$*" in *DropInPaths*) echo "DropInPaths=/etc/systemd/system/k3s-agent.service.d/media-guard.conf" ;; esac
STUB
chmod +x "$work/bin/ssh"
apply() { : >"$work/calls"; rm -f "$work"/*.in; WORK="$work" PATH="$work/bin:$PATH" BROKEN="${BROKEN:-}" bash "$dir/apply.sh" "$@" >"$work/out" 2>&1; }

apply 2>/dev/null && fail "apply.sh must refuse to run without nodes" || true
apply k3s-a k3s-b || fail "apply.sh failed on healthy nodes: $(cat "$work/out")"
for n in k3s-a k3s-b; do
    grep -qx "$n: ok" "$work/out" || fail "apply.sh must report $n: ok"
    grep -qF 'top_mount()' "$work/$n.in" || fail "$n did not receive the guard"
    grep -qF 'ExecStartPre=/usr/local/sbin/k3s-media-guard' "$work/$n.in" || fail "$n did not receive the drop-in"
done
grep -q 'install -m 0755 /dev/stdin /usr/local/sbin/k3s-media-guard' "$work/calls" || fail "apply.sh must install the guard to /usr/local/sbin"
grep -q 'daemon-reload' "$work/calls" || fail "apply.sh must reload systemd"
! grep -qE 'restart|systemctl (start|stop)' "$work/calls" || fail "apply.sh must not restart k3s-agent"
BROKEN=k3s-b apply k3s-a k3s-b && fail "apply.sh must fail when a node fails"
grep -qx 'k3s-b: FAILED' "$work/out" || fail "apply.sh must report k3s-b: FAILED"

echo "ok: media guard passes only on the export, never stats the path, refuses foreign mounts; apply.sh installs without restart"
