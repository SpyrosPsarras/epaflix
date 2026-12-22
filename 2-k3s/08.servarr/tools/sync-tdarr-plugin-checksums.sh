#!/usr/bin/env bash
# Renovate runs this after it bumps the DoVi plugin commit in tdarr.yaml: it downloads
# each plugin from the URL the init container uses and rewrites plugins.sha256.
set -euo pipefail
python3 - "$(cd "$(dirname "$0")/../tdarr" && pwd)" <<'PY'
import hashlib, pathlib, re, sys, urllib.request
tdarr = pathlib.Path(sys.argv[1])
plugins = re.findall(r"-o (\S+/index\.js) (https://raw\.githubusercontent\.com/\S+)", (tdarr / "tdarr.yaml").read_text())
assert len(plugins) == 2, f"expected two plugin downloads, found {len(plugins)}"
lines = []
for path, url in plugins:
    with urllib.request.urlopen(url, timeout=60) as response:
        lines.append(f"{hashlib.sha256(response.read()).hexdigest()}  {path}\n")
(tdarr / "plugins.sha256").write_text("".join(lines))
PY
