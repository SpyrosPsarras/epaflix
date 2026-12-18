#!/usr/bin/env bash
set -euo pipefail
keys=${T3_RUNNER_KEYS:-/run/t3-runner}
ssh=$(getent passwd "$(id -u)" | cut -d: -f6)/.ssh
used=$HOME/.cache/t3-offload
mkdir -p "$ssh" "$used"
chmod 0700 "$ssh"
install -m 0600 "$keys/host" "$ssh/host"
install -m 0600 "$keys/authorized_keys" "$ssh/authorized_keys"
cat >"$ssh/sshd_config" <<EOF
Port 2222
HostKey $ssh/host
AuthorizedKeysFile $ssh/authorized_keys
PidFile none
UsePAM no
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
AllowAgentForwarding no
AllowTcpForwarding no
X11Forwarding no
PermitTunnel no
PrintMotd no
SetEnv HOME=$HOME
EOF
/usr/sbin/sshd -t -f "$ssh/sshd_config"
(
  while sleep 3600; do
    find "$used" -name '*.root' -mtime +7 | while read -r marker; do
      root=$(cat "$marker")
      [[ $root == "$HOME"/?* ]] && rm -rf -- "$root"
      rm -f -- "$marker"
    done
  done
) &
exec /usr/sbin/sshd -D -e -f "$ssh/sshd_config"
