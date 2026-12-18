#!/usr/bin/env bash
# Content address for the public image inputs, independent of Git commit IDs.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
variant=${1:-}
case "$variant" in homelab|work) ;; runner)
  sha256sum runner/Dockerfile runner/Dockerfile.dockerignore runner/entrypoint.sh env/tools/os-packages.txt | sha256sum | cut -c1-32
  exit ;; *) exit 1 ;; esac
{
printf '%s\n' "$variant"
sha256sum env/Dockerfile env/Dockerfile.dockerignore env/tools/os-packages.txt \
  env/tools/install-cluster-tools.sh env/tools/package.json env/tools/package-lock.json \
  env/files/vault-client.py env/files/keeper-client.py env/files/vpn.sh env/files/isolated-guidance.md versions.env \
  env/files/cc-safety-net-install.py env/files/cc-safety-net.patch env/files/cc-safety-net-hashes.json
} | sha256sum | cut -c1-32
