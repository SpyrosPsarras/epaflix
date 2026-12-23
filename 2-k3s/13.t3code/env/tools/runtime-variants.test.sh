#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/2-k3s"
for name in 13.t3code 13.t3code-homelab 13.t3code-work; do
  cp -r "$root/../$name" "$tmp/2-k3s/$name"
done
tools=$tmp/2-k3s/13.t3code/env/tools
homelab=$(bash "$tools/runtime-tag.sh" homelab)
work=$(bash "$tools/runtime-tag.sh" work)
[[ $work != "$homelab" ]]
for invalid in '' mixed invalid; do
  if bash "$tools/runtime-tag.sh" $invalid; then exit 1; fi
done
for input in env/Dockerfile env/Dockerfile.dockerignore env/tools/os-packages.txt \
    env/tools/install-cluster-tools.sh env/tools/package.json env/tools/package-lock.json \
    env/files/vault-client.py env/files/keeper-client.py env/files/vpn.sh env/files/isolated-guidance.md versions.env \
    env/files/cc-safety-net-install.py env/files/cc-safety-net.patch env/files/cc-safety-net-hashes.json; do
  printf '\n' >>"$tmp/2-k3s/13.t3code/$input"
  next_homelab=$(bash "$tools/runtime-tag.sh" homelab)
  next_work=$(bash "$tools/runtime-tag.sh" work)
  [[ $next_homelab != "$homelab" && $next_work != "$work" ]]
  homelab=$next_homelab; work=$next_work
  bash "$tools/sync-runtime-image.sh"
  grep -q "t3-runtime:work-inputs-$work" "$tmp/2-k3s/13.t3code-work/statefulset.yaml"
done
runner=$(bash "$tools/runtime-tag.sh" runner)
[[ $runner != "$homelab" && $runner != "$work" ]]
for input in runner/Dockerfile runner/Dockerfile.dockerignore runner/entrypoint.sh env/tools/os-packages.txt; do
  printf '\n' >>"$tmp/2-k3s/13.t3code/$input"
  next_runner=$(bash "$tools/runtime-tag.sh" runner)
  [[ $next_runner != "$runner" ]]
  runner=$next_runner
  bash "$tools/sync-runtime-image.sh"
  grep -q "t3-runtime:runner-inputs-$runner" "$tmp/2-k3s/13.t3code/runner/runner.yaml"
done
printf '\n' >>"$tmp/2-k3s/13.t3code/runner/t3-offload"
[[ $(bash "$tools/runtime-tag.sh" runner) == "$runner" ]]
bash "$tools/sync-runtime-image.sh"
cmp "$root/../13.t3code-homelab/statefulset.yaml" "$tmp/2-k3s/13.t3code-homelab/statefulset.yaml"
echo 'ok: two variant tags and a runner tag, no default, all public image inputs and generated references'
