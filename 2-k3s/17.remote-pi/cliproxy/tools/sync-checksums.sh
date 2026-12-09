#!/usr/bin/env bash
# Renovate runs this after it bumps a plugin version in deployment.yaml: it
# copies each pinned zip's SHA-256 from the release's checksums.txt into the
# fetch-plugin.sh args.
set -euo pipefail
deployment="$(cd "$(dirname "$0")/.." && pwd)/deployment.yaml"
python3 - "$deployment" "${CLIPROXY_GITHUB:-https://github.com}" <<'PY'
import re, sys, urllib.request
path, github = sys.argv[1], sys.argv[2]
text = open(path).read()
pin = re.compile(r"(?P<head>- /scripts/fetch-plugin\.sh\n\s*args:\n\s*- (?P<id>[\w-]+)\n(?:\s*#.*\n)*\s*- \"(?P<version>[^\"]+)\"\n\s*- )(?P<sha>[0-9a-f]{64})(?P<tail>\n\s*- (?P<repo>[\w.-]+/[\w.-]+)\n)")

def sync(match):
    asset = f"{match['id']}_{match['version']}_linux_amd64.zip"
    url = f"{github}/{match['repo']}/releases/download/v{match['version']}/checksums.txt"
    with urllib.request.urlopen(url, timeout=30) as response:
        sums = {name.lstrip("*"): sha for sha, name in (line.split() for line in response.read().decode().splitlines() if len(line.split()) == 2)}
    sha = sums[asset].lower()
    assert re.fullmatch(r"[0-9a-f]{64}", sha), f"unexpected checksum for {asset}: {sha}"
    print(f"{match['id']} {match['version']}: {sha}")
    return match['head'] + sha + match['tail']

text, count = pin.subn(sync, text)
assert count == text.count("- /scripts/fetch-plugin.sh"), "a fetch-plugin.sh initContainer did not match the expected args shape"
assert count, "no fetch-plugin.sh initContainers"
open(path, "w").write(text)
PY
