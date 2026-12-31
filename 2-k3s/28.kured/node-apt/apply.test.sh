#!/usr/bin/env bash
# Checks the apt and timer drop-ins and apply.sh with stubbed kubectl/ssh.
# No node is touched.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
conf="$dir/52unattended-upgrades-homelab"
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir "$work/none" "$work/bin"
printf 'Dir::Etc::parts "%s/none";\nDir::Etc::main "%s/none";\n' "$work" "$work" >"$work/apt.conf"
dump=$(APT_CONFIG="$work/apt.conf" apt-config -c "$conf" dump)
grep -qF 'Unattended-Upgrade::Allowed-Origins:: "${distro_id}:${distro_codename}-updates";' <<<"$dump" \
    || fail "the drop-in must allow the -updates pocket"
grep -qF 'Unattended-Upgrade::Remove-Unused-Dependencies "true";' <<<"$dump" \
    || fail "the drop-in must autoremove unused dependencies like the old job did"

# The hook as apt parses it, run by sh like apt does, with a stubbed nvidia-smi.
hook=$(APT_CONFIG="$work/apt.conf" apt-config -c "$dir/53nvidia-reboot-homelab" dump DPkg::Post-Invoke \
    | sed -n 's/^DPkg::Post-Invoke:: "\(.*\)";$/\1/p')
[[ $hook == *' /run/reboot-required '* ]] || fail "the hook must set the file kured watches"
run_hook() { # <nvidia-smi exit code> <flag path>
    printf '#!/bin/sh\nexit %s\n' "$1" >"$work/bin/nvidia-smi"
    chmod +x "$work/bin/nvidia-smi"
    PATH="$work/bin:$PATH" sh -c "${hook//\/run\/reboot-required/$2}" 2>/dev/null
}
run_hook 0 "$work/flag" || fail "the hook must succeed when the driver works"
[ ! -e "$work/flag" ] || fail "a working driver must not ask for a reboot"
run_hook 18 "$work/flag" || fail "the hook must succeed when the driver is broken"
[ -e "$work/flag" ] || fail "a driver mismatch must ask for a reboot"
run_hook 18 "$work/missing/flag" || fail "the hook must never fail the update"

cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
case "$*" in
    *gpu=nvidia*) echo node/k3s-b ;;
    *) printf 'node/k3s-a\nnode/k3s-b\n' ;;
esac
STUB
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
[ "$1" = -n ] && shift
node=$1; shift
echo "$node $*" >>"$WORK/calls"
[ "$BROKEN" = "$node" ] && [[ "$*" == "$SILENT"* ]] && exit 0
case "$*" in
    *"install "*) cat >"$WORK/$node.${*##*/}" ;;
    *Allowed-Origins) sed -n 's/^\t\(".*-updates";\)$/Unattended-Upgrade::Allowed-Origins:: \1/p' "$WORK/$node.52unattended-upgrades-homelab" ;;
    *Post-Invoke) grep ^DPkg "$WORK/$node.53nvidia-reboot-homelab" ;;
    *TimersCalendar) sed -n 's/^\(OnCalendar=..*\)$/TimersCalendar={ \1 }/p' "$WORK/$node.homelab.conf" ;;
esac
STUB
chmod +x "$work/bin/kubectl" "$work/bin/ssh"

run() { # [node] [start of the command that answers nothing on that node]
    : >"$work/calls"
    WORK="$work" PATH="$work/bin:$PATH" BROKEN="${1:-}" SILENT="${2:-}" bash "$dir/apply.sh" >"$work/out" 2>&1
}

run || fail "apply.sh failed on healthy nodes: $(cat "$work/out")"
for n in k3s-a k3s-b; do
    cmp -s "$conf" "$work/$n.52unattended-upgrades-homelab" || fail "$n did not receive the drop-in"
done
grep -q '/etc/apt/apt.conf.d/52unattended-upgrades-homelab' "$work/calls" \
    || fail "apply.sh must install to /etc/apt/apt.conf.d/52unattended-upgrades-homelab"
cmp -s "$dir/53nvidia-reboot-homelab" "$work/k3s-b.53nvidia-reboot-homelab" || fail "the GPU node did not receive the hook"
cmp -s "$dir/gpu-apt-daily-upgrade.conf" "$work/k3s-b.homelab.conf" || fail "the GPU node did not receive the timer"
grep -q '/etc/apt/apt.conf.d/53nvidia-reboot-homelab' "$work/calls" || fail "wrong path for the hook"
grep -q '/etc/systemd/system/apt-daily-upgrade.timer.d/homelab.conf' "$work/calls" || fail "wrong path for the timer drop-in"
if grep '^k3s-a ' "$work/calls" | grep -E '53nvidia|systemctl'; then fail "a node without a GPU must keep its daily updates"; fi

if run k3s-a "apt-config dump Unattended"; then fail "apply.sh must fail when a node does not report the -updates origin"; fi
grep -q '^k3s-b ' "$work/calls" || fail "one bad node must not stop the rest"
grep -q 'k3s-a' "$work/out" || fail "the failing node must be named"
if run k3s-b "apt-config dump DPkg"; then fail "apply.sh must fail when the GPU node does not report the hook"; fi
if run k3s-b "systemctl show"; then fail "apply.sh must fail when the GPU node does not report the Saturday timer"; fi

echo "node-apt tests OK"
