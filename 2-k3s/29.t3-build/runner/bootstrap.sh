#!/usr/bin/env bash
# Assembles the runner's tools from pins. Runs once per pod, before the runner starts.
# Every download is checked against a SHA-256 here. Both checkouts must be the exact pinned commit.
set -euo pipefail
umask 022
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
root=${RUNNER_ROOT:-/opt/runner}
# Init containers can run again on the same pod and volume. Start clean every time.
for part in bin dl deps epaflix tools; do
  [[ ! -e $root/$part ]] || { chmod -R u+w "$root/$part"; rm -rf "$root/$part"; }
done
mkdir -p "$root/bin" "$root/dl"

fetch() { # url sha256 file
  curl -fsSL --retry 3 --max-time 300 -o "$3" "$1"
  echo "$2  $3" | sha256sum -c - >/dev/null
}

fetch https://dl.k8s.io/release/v1.36.5/bin/linux/amd64/kubectl \
  33bc88a24c3b09cf55bfd59e6ca977881b61fc3f25ab65bc80c65b430248648e "$root/bin/kubectl"
fetch https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv5.8.3/kustomize_v5.8.3_linux_amd64.tar.gz \
  cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61 "$root/dl/kustomize.tgz"
tar -xzf "$root/dl/kustomize.tgz" -C "$root/bin" kustomize
fetch https://github.com/google/go-containerregistry/releases/download/v0.22.1/go-containerregistry_Linux_x86_64.tar.gz \
  0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0 "$root/dl/crane.tgz"
tar -xzf "$root/dl/crane.tgz" -C "$root/bin" crane
echo "8e75c326adb43b053cfd78b9b987663f8f4fe4557f4d3915905643f25c730992  $root/bin/crane" | sha256sum -c - >/dev/null

echo 'PyYAML==6.0.3 --hash=sha256:ba1cc08a7ccde2d2ec775841541641e4548226580ab850948cbfda66a1befcdc' |
  python3 -m pip install --disable-pip-version-check --no-cache-dir --target "$root/deps" \
    --require-hashes --only-binary=:all: --no-deps -r /dev/stdin

checkout() { # directory url commit [credential directory]
  git init -q "$1"
  if [[ -n ${4:-} ]]; then
    # The helper names files, not values. It is removed again after the fetch.
    git -C "$1" config credential.helper \
      "!f() { test \"\$1\" = get && printf 'username=%s\npassword=%s\n' \"\$(cat $4/username)\" \"\$(cat $4/password)\"; }; f"
  fi
  git -C "$1" -c http.followRedirects=false fetch -q --depth=1 "$2" "$3"
  git -C "$1" checkout -q --detach FETCH_HEAD
  [[ $(git -C "$1" rev-parse HEAD) == "$3" ]]
  [[ -z ${4:-} ]] || git -C "$1" config --unset credential.helper
}

# The reviewed sandbox manifests the tools compare the live cluster with.
checkout "$root/epaflix" https://github.com/SpyrosPsarras/epaflix.git "$EPAFLIX_COMMIT"
# The release tools, from the private repository with its read-only account.
checkout "$root/tools" https://git.epaflix.com/homelab/homelab-infra.git "$TOOLS_COMMIT" /credentials/tools-reader
install -m 0555 "$root/tools/release/runner/vault" "$root/bin/vault"

chmod 0555 "$root/bin/kubectl" "$root/bin/kustomize" "$root/bin/crane"
rm -rf "$root/dl"
