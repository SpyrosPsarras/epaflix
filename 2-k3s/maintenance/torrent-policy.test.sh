#!/usr/bin/env bash
# Guards the Git-owned tracker-rule table and its wiring into the hit-and-run checks.
# No cluster is touched.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
servarr="$here/../08.servarr"
rules="$servarr/qbittorrent/tracker-rules.json"
kustomization="$servarr/kustomization.yaml"
helpers="$here/files/tracker_rules.py"
hnr_check="$here/files/torrent-hnr-check.py"
hnr_cronjob="$here/torrent-hnr-check-cronjob.yaml"

fail() { echo "FAIL: $*" >&2; exit 1; }

python3 -m json.tool "$rules" >/dev/null || fail "tracker-rules.json is not valid JSON"

grep -q 'tracker-rules.json=qbittorrent/tracker-rules.json' "$kustomization" \
    || fail "kustomization.yaml no longer generates the tracker-rules ConfigMap"
grep -A4 'name: tracker-rules$' "$kustomization" | grep -q 'disableNameSuffixHash: true' \
    || fail "the tracker-rules ConfigMap lost its fixed name, which the hit-and-run CronJobs mount"

TRACKER_RULES="$rules" python3 "$helpers" --selftest | grep -qx 'selftest OK' \
    || fail "tracker_rules.py --selftest failed"

TRACKER_RULES="$rules" python3 "$hnr_check" --selftest | grep -qx 'selftest OK' \
    || fail "torrent-hnr-check.py --selftest failed"
grep -q 'files/torrent-hnr-check.py' "$here/kustomization.yaml" \
    && grep -q 'files/tracker_rules.py' "$here/kustomization.yaml" \
    || fail "kustomization.yaml no longer generates torrent-hnr-check-script with both files"
[ "$(grep -c 'mountPath: /rules' "$hnr_cronjob")" = 2 ] \
    || fail "both hit-and-run CronJobs must mount tracker-rules at /rules"

echo "torrent-policy tests OK"
