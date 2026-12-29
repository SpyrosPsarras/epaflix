#!/usr/bin/env bash
# Renovate runs this in every SnapOtter update PR. When the new release has the MCP route, it applies mcp.patch
# (hub route, network policy, docs), which also removes the Renovate rule and test for this script, and then
# deletes itself and the patch. A release without the route changes nothing.
# Renovate's container has bash, curl and git, but no python3.
set -euo pipefail
cd "$(dirname "$0")/../../.."
app=2-k3s/43.snapotter
version=$(sed -nE '/name: snapotter\/snapotter$/{n;s/^ *newTag: ([0-9.]+)@.*/\1/p}' "$app/kustomization.yaml")
[[ $version ]] || { echo "no snapotter/snapotter version in $app/kustomization.yaml" >&2; exit 1; }
url="${SNAPOTTER_RAW:-https://raw.githubusercontent.com/snapotter-hq/SnapOtter}/v$version/apps/api/src/routes/mcp.ts"
reply=$(curl -sSL --retry 3 --max-time 60 -w '\n%{http_code}' "$url")
case ${reply##*$'\n'} in
  200) [[ $reply == */api/v1/mcp* ]] || { echo "$url no longer names /api/v1/mcp, check it by hand" >&2; exit 1; } ;;
  404) echo "SnapOtter $version has no MCP route"; exit 0 ;;
  *) echo "$url answered HTTP ${reply##*$'\n'}" >&2; exit 1 ;;
esac
git apply "$app/tools/mcp.patch"
rm "$app/tools/mcp.patch" "$app/tools/enable-mcp.sh"
echo "SnapOtter $version has the MCP route, applied mcp.patch"
