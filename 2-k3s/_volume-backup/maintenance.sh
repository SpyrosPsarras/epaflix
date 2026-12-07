#!/bin/sh
# Weekly check and prune of one namespace's volume-backup repositories. Mounts no volume.
set -eu
umask 077

: "${NAMESPACE:?}" "${PVCS:?}" "${REPO_BASE:?}"
WORK=${WORK:-/work}
mkdir -p "$WORK/tmp" "$WORK/cache"
export TMPDIR="$WORK/tmp" HOME="$WORK" RESTIC_CACHE_DIR="$WORK/cache"

failed=0
for pvc in $PVCS; do
  export RESTIC_REPOSITORY="$REPO_BASE/$NAMESPACE/$pvc"
  rc=0
  restic --no-lock cat config >/dev/null 2>&1 || rc=$?
  if [ "$rc" = 10 ]; then echo "$pvc: no repository yet"; continue; fi
  if [ "$rc" != 0 ]; then echo "$pvc: ERROR repository check (restic exit $rc)"; failed=1; continue; fi
  if ! restic unlock >/dev/null || ! restic check --read-data >/dev/null; then
    echo "$pvc: ERROR check failed; nothing forgotten or pruned"
    failed=1
    continue
  fi
  if restic forget --keep-tag verified --keep-within 7d >/dev/null &&
     restic forget --tag verified --keep-daily 14 --keep-weekly 8 --keep-monthly 12 >/dev/null &&
     restic prune >/dev/null; then
    echo "$pvc: checked and pruned"
  else
    echo "$pvc: ERROR forget or prune failed"
    failed=1
  fi
done
exit "$failed"
