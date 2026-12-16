#!/usr/bin/env bash
# Renovate runs this after it bumps a custom integration's *_VERSION in
# home-assistant.yaml: it downloads each pinned zip from the URL the init
# container uses and writes its SHA-256 into the matching *_SHA256. The same
# goes for each dashboard card file pinned with install_card.
set -euo pipefail
manifest="$(cd "$(dirname "$0")/.." && pwd)/home-assistant.yaml"
python3 - "$manifest" "${HA_GITHUB:-https://github.com}" <<'PY'
import hashlib, re, shlex, sys, urllib.request
path, github = sys.argv[1], sys.argv[2]
text = open(path).read()
calls = re.findall(r"^\s*(install_component|install_card) (\S.*)$", text, re.M)
assert calls, "no install_component calls"
for kind, call in calls:
    args = shlex.split(call)
    if kind == "install_card":
        args = [args[0], args[1], None, args[2], args[3]]
    repo, asset, version_var, sha_var = args[1], args[2], args[3].lstrip("$"), args[4].lstrip("$")
    prefix = args[5] if len(args) > 5 else "v"
    [version] = re.findall(rf"- name: {version_var}\n(?:\s*#.*\n)?\s*value: \"([^\"]+)\"", text)
    tag = prefix + version
    if kind == "install_card":
        url = f"{github}/{repo}/releases/download/{tag}/{args[0]}.js"
    elif len(args) > 6 and args[6]:
        url = f"{github}/{repo}/archive/refs/tags/{tag}.zip"
    else:
        url = f"{github}/{repo}/releases/download/{tag}/{asset}"
    with urllib.request.urlopen(url, timeout=60) as response:
        sha = hashlib.sha256(response.read()).hexdigest()
    text, count = re.subn(rf"(- name: {sha_var}\n\s*value: )\"[0-9a-f]*\"", rf'\g<1>"{sha}"', text)
    assert count == 1, f"expected exactly one {sha_var}"
    print(f"{sha_var}={sha} ({url})")
open(path, "w").write(text)
PY
