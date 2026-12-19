#!/usr/bin/env bash
# Pins from ../../versions.env. This image targets the existing amd64 workers.
set -euo pipefail
source "${T3_VERSIONS_FILE:-$(dirname "$0")/versions.env}"
[[ $(dpkg --print-architecture) == amd64 ]]
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# GitHub release downloads intermittently 504 or reset the connection (CI exit codes 22 and 56).
curl() { command curl --retry 5 --retry-all-errors --retry-delay 5 "$@"; }
helm_tgz="helm-v${HELM_VERSION}-linux-amd64.tar.gz"
curl -fsSL -o "$tmp/$helm_tgz" "https://get.helm.sh/$helm_tgz"
curl -fsSL -o "$tmp/$helm_tgz.sha256sum" "https://get.helm.sh/$helm_tgz.sha256sum"
(cd "$tmp" && sha256sum -c "$helm_tgz.sha256sum")
tar -xzf "$tmp/$helm_tgz" -C "$tmp"
install -m 0755 "$tmp/linux-amd64/helm" /usr/local/bin/helm
kustomize_url="https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}"
archive="kustomize_v${KUSTOMIZE_VERSION}_linux_amd64.tar.gz"
curl -fsSL -o "$tmp/$archive" "$kustomize_url/$archive"
curl -fsSL -o "$tmp/checksums.txt" "$kustomize_url/checksums.txt"
(cd "$tmp" && sha256sum --check --ignore-missing checksums.txt)
tar -xz -f "$tmp/$archive" -C "$tmp" kustomize
install -m 0755 "$tmp/kustomize" /usr/local/bin/kustomize
curl -fsSL -o "$tmp/argocd-linux-amd64" "https://github.com/argoproj/argo-cd/releases/download/v${ARGOCD_VERSION}/argocd-linux-amd64"
curl -fsSL -o "$tmp/cli_checksums.txt" "https://github.com/argoproj/argo-cd/releases/download/v${ARGOCD_VERSION}/cli_checksums.txt"
(cd "$tmp" && sha256sum --check --ignore-missing cli_checksums.txt)
curl -fsSL -o "$tmp/sops-v${SOPS_VERSION}.linux.amd64" "https://github.com/getsops/sops/releases/download/v${SOPS_VERSION}/sops-v${SOPS_VERSION}.linux.amd64"
curl -fsSL -o "$tmp/sops-checksums.txt" "https://github.com/getsops/sops/releases/download/v${SOPS_VERSION}/sops-v${SOPS_VERSION}.checksums.txt"
(cd "$tmp" && sha256sum --check --ignore-missing sops-checksums.txt)
install -m 0755 "$tmp/argocd-linux-amd64" /usr/local/bin/argocd
install -m 0755 "$tmp/sops-v${SOPS_VERSION}.linux.amd64" /usr/local/bin/sops
gh_url="https://github.com/cli/cli/releases/download/v${GH_VERSION}"
gh_tgz="gh_${GH_VERSION}_linux_amd64.tar.gz"
curl -fsSL -o "$tmp/$gh_tgz" "$gh_url/$gh_tgz"
curl -fsSL -o "$tmp/gh-checksums.txt" "$gh_url/gh_${GH_VERSION}_checksums.txt"
(cd "$tmp" && sha256sum --check --ignore-missing gh-checksums.txt)
tar -xzf "$tmp/$gh_tgz" -C "$tmp"
install -m 0755 "$tmp/gh_${GH_VERSION}_linux_amd64/bin/gh" /usr/local/bin/gh
tea_xz="tea-${TEA_VERSION}-linux-amd64.xz"
curl -fsSL -o "$tmp/$tea_xz" "https://dl.gitea.com/tea/${TEA_VERSION}/$tea_xz"
curl -fsSL -o "$tmp/$tea_xz.sha256" "https://dl.gitea.com/tea/${TEA_VERSION}/$tea_xz.sha256"
(cd "$tmp" && sha256sum -c "$tea_xz.sha256")
xz -d "$tmp/$tea_xz"
install -m 0755 "$tmp/tea-${TEA_VERSION}-linux-amd64" /usr/local/bin/tea
# Codeberg publishes no fj checksums, so versions.env pins the archive's SHA-256.
curl -fsSL -o "$tmp/fj.tar.gz" "https://codeberg.org/forgejo-contrib/forgejo-cli/releases/download/v${FJ_VERSION}/forgejo-cli-x86_64-linux.tar.gz"
echo "$FJ_SHA256  $tmp/fj.tar.gz" | sha256sum -c
tar -xzf "$tmp/fj.tar.gz" -C "$tmp" fj
install -m 0755 "$tmp/fj" /usr/local/bin/fj
if [[ ${T3_RUNTIME_VARIANT:-} == work ]]; then
  kubelogin_url="https://github.com/Azure/kubelogin/releases/download/v${KUBELOGIN_VERSION}"
  curl -fsSL -o "$tmp/kubelogin-linux-amd64.zip" "$kubelogin_url/kubelogin-linux-amd64.zip"
  curl -fsSL -o "$tmp/kubelogin-linux-amd64.zip.sha256" "$kubelogin_url/kubelogin-linux-amd64.zip.sha256"
  (cd "$tmp" && sha256sum -c kubelogin-linux-amd64.zip.sha256)
  unzip -q "$tmp/kubelogin-linux-amd64.zip" -d "$tmp/kubelogin"
  install -m 0755 "$tmp/kubelogin/bin/linux_amd64/kubelogin" /usr/local/bin/kubelogin
fi
