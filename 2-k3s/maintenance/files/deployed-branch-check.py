"""Fail when a merge to main has waited over 30 minutes without reaching branch `deployed`, which Argo CD follows."""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

URL = os.environ.get("COMPARE_URL", "https://api.github.com/repos/SpyrosPsarras/epaflix/compare/deployed...main")


def stuck(compare, now):
    if compare["status"] not in ("ahead", "identical"):
        return f"deployed has commits that main lacks ({compare['status']})"
    # A PR's own commits are older than its merge, so only merge commits tell how long main has waited.
    merges = [(datetime.fromisoformat(c["commit"]["committer"]["date"]), c["sha"][:9])
              for c in compare["commits"] if len(c["parents"]) > 1]
    if merges and now - min(merges)[0] > timedelta(minutes=30):
        return f"{len(merges)} merge(s) not deployed, the oldest is {min(merges)[1]} from {min(merges)[0]:%Y-%m-%d %H:%M} UTC"
    return None


if __name__ == "__main__":
    with urllib.request.urlopen(URL, timeout=30) as response:
        problem = stuck(json.load(response), datetime.now(timezone.utc))
    if problem:
        sys.exit(f"STUCK: {problem}. Open the newest ci run on main: rerun its failed jobs if it was a flake, else fix main with a PR.")
    print("deployed is up to date with main")
