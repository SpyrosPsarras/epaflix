#!/usr/bin/env bash
# Renovate runs this after it bumps the DoVi plugin commit in tdarr.yaml: it downloads
# each plugin from the URL the init container uses and rewrites plugins.sha256.
set -euo pipefail
python3 - "$(cd "$(dirname "$0")/../tdarr" && pwd)" <<'PY'
import hashlib, http.client, pathlib, re, sys, time, urllib.request
tdarr = pathlib.Path(sys.argv[1])
plugins = re.findall(r"-o (\S+/index\.js) (https://raw\.githubusercontent\.com/\S+)", (tdarr / "tdarr.yaml").read_text())
assert len(plugins) == 2, f"expected two plugin downloads, found {len(plugins)}"
def download(url):
    for delay in (5, 15, 30, 60, None):  # GitHub answers 503 now and then
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return response.read()
        except (OSError, http.client.HTTPException) as error:
            if delay is None or getattr(error, "code", 503) < 500:
                raise
            print(f"{error}, retrying in {delay} s", file=sys.stderr)
            time.sleep(delay)
lines = []
for path, url in plugins:
    lines.append(f"{hashlib.sha256(download(url)).hexdigest()}  {path}\n")
(tdarr / "plugins.sha256").write_text("".join(lines))
PY
