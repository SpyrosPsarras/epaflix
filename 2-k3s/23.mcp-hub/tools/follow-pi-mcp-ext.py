#!/usr/bin/env python3
"""Keep this desktop's Pi on the @jangmanj/pi-mcp-ext pin the T3 runtimes use in main.

  follow-pi-mcp-ext.py [pin URL]   install the pinned version if Pi has another one
  follow-pi-mcp-ext.py --selftest  check the pin-to-source mapping offline

Run it daily on one desktop; ~/.pi syncs the result to the others. The pin is
our fork commit (github:SpyrosPsarras/pi-mcp-ext#sha) or an npm version. Pi
treats the git and npm sources as different packages, so the new one is
installed first and the old one removed after, keeping one working, and the
old entry's filters (extensions, skills, ...) move to the new one.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

PACKAGE = "@jangmanj/pi-mcp-ext"
PIN_URL = "https://raw.githubusercontent.com/SpyrosPsarras/epaflix/main/2-k3s/13.t3code/env/tools/package.json"
FORK = "SpyrosPsarras/pi-mcp-ext"
OURS = re.compile(r"^(npm:@jangmanj/pi-mcp-ext|git:github\.com/SpyrosPsarras/pi-mcp-ext)(@.+)?$")


def source(spec):
    if spec.startswith("github:"):
        repo, _, ref = spec.removeprefix("github:").partition("#")
        if repo == FORK and re.fullmatch(r"[0-9a-f]{40}", ref):
            return f"git:github.com/{repo}@{ref}"
    elif re.fullmatch(r"\d+\.\d+\.\d+", spec):
        return f"npm:{PACKAGE}@{spec}"
    raise ValueError(f"unsupported {PACKAGE} pin: {spec!r}")


def filters(settings):
    for entry in settings.get("packages", []):
        if isinstance(entry, dict) and isinstance(entry.get("source"), str) and OURS.match(entry["source"]):
            return {key: value for key, value in entry.items() if key != "source"}
    return {}


def installed(settings):
    entries = [entry.get("source") if isinstance(entry, dict) else entry for entry in settings.get("packages", [])]
    return [entry for entry in entries if isinstance(entry, str) and OURS.match(entry)]


def main(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        target = source(json.load(response)["dependencies"][PACKAGE])
    settings = Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent")).expanduser() / "settings.json"
    current = json.loads(settings.read_text())
    before, kept = installed(current), filters(current)
    if before == [target]:
        print(f"follow-pi-mcp-ext: already on {target}")
        return
    subprocess.run(["pi", "install", target], check=True)
    if kept:
        after = json.loads(settings.read_text())
        after["packages"] = [{"source": target, **kept} if entry == target else entry for entry in after["packages"]]
        staged = settings.with_name(settings.name + ".follow-pi-mcp-ext")
        staged.write_text(json.dumps(after, indent=2) + "\n")
        os.replace(staged, settings)
    for entry in installed(json.loads(settings.read_text())):
        if entry != target:
            subprocess.run(["pi", "remove", entry], check=True)
    print(f"follow-pi-mcp-ext: {', '.join(before) or 'none'} -> {target}")


def _selftest():
    sha = "926ae3d9ef5c4897be7a90f52b414799581fa0a0"
    assert source(f"github:SpyrosPsarras/pi-mcp-ext#{sha}") == f"git:github.com/SpyrosPsarras/pi-mcp-ext@{sha}"
    assert source("0.3.0") == "npm:@jangmanj/pi-mcp-ext@0.3.0"
    for bad in ("^0.3.0", "github:SpyrosPsarras/pi-mcp-ext", "github:evil/pi-mcp-ext#" + sha, "latest", ""):
        try:
            source(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    settings = {"packages": ["npm:pi-mcp-extension", "npm:@jangmanj/pi-mcp-ext", {"source": f"git:github.com/{FORK}@{sha}"},
                             f"git:github.com/evil/pi-mcp-ext@{sha}", "npm:@jangmanj/pi-mcp-ext-other", "/local/pi-mcp-ext",
                             {"skills": []}]}
    assert installed(settings) == ["npm:@jangmanj/pi-mcp-ext", f"git:github.com/{FORK}@{sha}"], installed(settings)
    settings["packages"][2]["extensions"] = []
    assert filters(settings) == {"extensions": []}, filters(settings)
    assert filters({"packages": ["npm:@jangmanj/pi-mcp-ext", {"source": "npm:other", "skills": []}]}) == {}
    print("follow-pi-mcp-ext selftest OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        _selftest()
    else:
        main(sys.argv[1] if len(sys.argv) > 1 else PIN_URL)
