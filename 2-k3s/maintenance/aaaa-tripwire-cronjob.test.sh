#!/usr/bin/env bash
# Guards the nightly aaaa-tripwire CronJob against the two silent rots:
# the mirror drifting from the promoted script, and the CronJob losing
# its wiring (secret mount, schedule, deps, alert). No cluster is touched.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
release="$here/../../inputs/infra/release.json"
mirror="$here/files/aaaa-tripwire.sh"
cronjob="$here/aaaa-tripwire-cronjob.yaml"
alerts="$here/../../2-k3s/10.observability/alertmanager-config/custom-alerts.yaml"
kustomization="$here/kustomization.yaml"

fail() { echo "FAIL: $*" >&2; exit 1; }

# The mirror must be the script promoted from homelab-infra (inputs/infra/README.md).
# A hand edit here would make the nightly run check rules nobody reviewed there.
want=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["files"]["aaaa-tripwire.sh"])' "$release")
[[ $(sha256sum "$mirror" | cut -d' ' -f1) == "$want" ]] \
    || fail "files/aaaa-tripwire.sh differs from the promoted input - promote it from homelab-infra instead of editing it"

bash -n "$mirror" || fail "the mirrored tripwire script does not parse"

grep -q 'PIHOLES="${PIHOLES:-192.168.10.32 192.168.10.33 192.168.10.34 192.168.10.35}"' "$mirror" \
    || fail "the mirror no longer pins the four Pi-hole IPs"

# CronJob wiring.
grep -q 'ssh-keyscan -t ed25519 192.168.10.32 192.168.10.33 192.168.10.34 192.168.10.35 ' "$cronjob" \
    || fail "the CronJob must trust the host keys of all four Pi-holes"
grep -q 'secretName: aaaa-tripwire-ssh' "$cronjob" \
    || fail "the CronJob no longer mounts the SSH key Secret"
grep -q 'name: aaaa-tripwire-script' "$cronjob" \
    || fail "the CronJob no longer mounts the script ConfigMap"
grep -q 'schedule: "40 3 \* \* \*"' "$cronjob" \
    || fail "the nightly schedule moved - update the alert description and this test together"
grep -q 'openssh-client bind-tools bash iproute2' "$cronjob" \
    || fail "the job image lost one of its runtime deps (ssh/dig/bash/ip)"

# The mirror must actually be generated from this overlay, and the
# CronJob applied from it.
grep -q 'aaaa-tripwire-cronjob.yaml' "$kustomization" \
    || fail "kustomization.yaml no longer applies the CronJob"
grep -q 'files/aaaa-tripwire.sh' "$kustomization" \
    || fail "kustomization.yaml no longer generates the script ConfigMap"

# The alert must exist with the right namespace/job selector, or a failed
# nightly run would be silent (the ntfy-canary #1108 class).
grep -q 'AaaaTripwireCheckFailed' "$alerts" \
    || fail "the AaaaTripwireCheckFailed alert is gone from custom-alerts.yaml"
grep -q 'kube_job_failed{namespace="kube-system", job_name=~"aaaa-tripwire.\*"}' "$alerts" \
    || fail "the alert no longer selects aaaa-tripwire jobs in kube-system"

echo "aaaa-tripwire-cronjob tests OK"
