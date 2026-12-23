#!/usr/bin/env python3
"""Print `job=true|false` for each ci.yml job a PR can skip, from its changed files on stdin (--all: every job is needed).

`checks` always runs. A push to main runs every job, and only that lets a commit deploy, so a folder missing here
delays a deploy instead of letting a bad one through.
"""
import sys

# A change to one of these runs every job.
SHARED = (".github/workflows/ci.yml", ".github/scripts/", ".github/hooks/requirements.txt")
# Path prefixes each job reads.
JOBS = {
    "restores": ("2-k3s/_volume-backup/", "2-k3s/06.postgres/", "2-k3s/40.homelable/kustomization.yaml", "inputs/infra/release.json"),
    "alerts": ("2-k3s/10.observability/alertmanager-config/",),
    "log-alerts": ("2-k3s/10.observability/", ".github/hooks/test-loki-log-alerts.py", ".github/hooks/fixtures/"),
    "hub-and-windmill": ("2-k3s/23.mcp-hub/", "2-k3s/34.windmill/", "2-k3s/13.t3code/env/", "2-k3s/11.argocd/apps/",
                         "2-k3s/26.vaultwarden/", "2-k3s/38.forgejo/", "inputs/infra/", ".github/renovate.json"),
    "t3-tests": ("2-k3s/13.t3code", "2-k3s/29.t3-build/", "2-k3s/25.fytorium/", "2-k3s/17.remote-pi/cliproxy/files/",
                 "2-k3s/17.remote-pi/cliproxy/tools/", "2-k3s/17.remote-pi/search-guard/", "2-k3s/11.argocd/apps/",
                 ".github/workflows/build-t3-runtime.yml"),
    "t3-runner": ("2-k3s/13.t3code/",),
    "kube-vip": ("2-k3s/01.kube-vip/",),
}


def needed(changed):
    everything = any(f.startswith(SHARED) for f in changed)
    return {job: everything or any(f.startswith(paths) for f in changed) for job, paths in JOBS.items()}


if __name__ == "__main__":
    jobs = dict.fromkeys(JOBS, True) if sys.argv[1:] == ["--all"] else needed(sys.stdin.read().splitlines())
    for job, run in jobs.items():
        print(f"{job}={str(run).lower()}")
