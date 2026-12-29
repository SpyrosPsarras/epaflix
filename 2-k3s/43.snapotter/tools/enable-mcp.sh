#!/usr/bin/env bash
# Renovate runs this in every SnapOtter update PR. When the new release has the MCP route, it applies mcp.patch
# (hub route, network policy, docs), which also removes the Renovate rule and test for this script, and then
# deletes itself and the patch. A release without the route changes nothing.
set -euo pipefail
cd "$(dirname "$0")/../../.."
app=2-k3s/43.snapotter
rc=0
python3 - "$app/kustomization.yaml" "${SNAPOTTER_RAW:-https://raw.githubusercontent.com/snapotter-hq/SnapOtter}" <<'PY' || rc=$?
import re, sys, urllib.error, urllib.request
[version] = re.findall(r"name: snapotter/snapotter\n\s+newTag: ([0-9.]+)@", open(sys.argv[1]).read())
url = f"{sys.argv[2]}/v{version}/apps/api/src/routes/mcp.ts"
try:
    with urllib.request.urlopen(url, timeout=60) as response:
        found = "/api/v1/mcp" in response.read().decode()
except urllib.error.HTTPError as error:
    if error.code != 404:
        raise
    found = False
print(f"SnapOtter {version} {'has' if found else 'does not have'} the MCP route ({url})")
sys.exit(0 if found else 3)
PY
if [[ $rc == 3 ]]; then exit 0; fi
if [[ $rc != 0 ]]; then exit "$rc"; fi
git apply "$app/tools/mcp.patch"
rm "$app/tools/mcp.patch" "$app/tools/enable-mcp.sh"
