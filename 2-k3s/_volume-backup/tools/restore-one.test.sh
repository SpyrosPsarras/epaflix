#!/usr/bin/env bash
# restore-from-drive.sh downloads one volume's repository, not the whole bucket.
# 1. It refuses a target that is not <namespace>/<pvc>.
# 2. The pinned Silo serves a restic repository copied out of a larger bucket, together with .minio.sys,
#    and restic restores it. Needs SILO and RESTIC: paths to the binaries from the pinned images.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
script="$here/../restore-from-drive.sh"
fail() { echo "FAIL: $*" >&2; exit 1; }

for bad in volume '../x' 'ns/../pvc' 'ns/pvc/extra' 'NS/pvc' '-x/pvc' 'ns/pvc-' ''; do
  set +e; bash "$script" kit.age "$bad" /nonexistent >/dev/null 2>&1; rc=$?; set -e
  [ "$rc" = 2 ] || fail "target '$bad' should be refused with exit 2, got $rc"
done
for bad in 'Bad_Name' 'ns/pvc' '-x' 'postgres-cluster-pg18 /x 2026' 'postgres-cluster-pg18 /x 20261215T02'; do
  set +e; bash "$script" --database kit.age $bad /nonexistent >/dev/null 2>&1; rc=$?; set -e
  [ "$rc" = 2 ] || fail "database target '$bad' should be refused with exit 2, got $rc"
done
echo 'ok  invalid targets are refused'

: "${SILO:?path to the silo binary}" "${RESTIC:?path to the restic binary}"
work="$(mktemp -d)"; pid=""
trap '[ -z "$pid" ] || kill "$pid" 2>/dev/null; rm -rf "$work"' EXIT
export HOME="$work/home" MINIO_ROOT_USER="drill-$RANDOM" MINIO_ROOT_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -d '/+=')"
export AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD" RESTIC_PASSWORD="$(head -c 24 /dev/urandom | base64)"
mkdir -p "$HOME" "$work/full" "$work/partial" "$work/src/a" "$work/src/b" "$work/out"
head -c 2000000 /dev/urandom >"$work/src/a/blob"; echo b >"$work/src/b/note"

serve() {
  "$SILO" server "$1" --address "127.0.0.1:$2" --console-address "127.0.0.1:$(($2 + 1))" >"$work/silo.log" 2>&1 &
  pid=$!
  for _ in $(seq 120); do curl -fs "http://127.0.0.1:$2/minio/health/ready" >/dev/null && return 0; sleep 0.5; done
  fail "silo did not start: $(tail -n 3 "$work/silo.log")"
}
stop() { kill "$pid"; wait "$pid" 2>/dev/null || true; pid=""; }

serve "$work/full" 29700
for v in a b; do
  RESTIC_REPOSITORY="s3:http://127.0.0.1:29700/volume-backups/ns-$v/pvc-$v" "$RESTIC" init -q
  RESTIC_REPOSITORY="s3:http://127.0.0.1:29700/volume-backups/ns-$v/pvc-$v" "$RESTIC" backup -q --tag verified "$work/src/$v" >/dev/null
done
stop

# What the script copies from Drive: the bucket metadata and one repository's prefix.
cp -a "$work/full/.minio.sys" "$work/partial/"
mkdir -p "$work/partial/volume-backups/ns-a"
cp -a "$work/full/volume-backups/ns-a/pvc-a" "$work/partial/volume-backups/ns-a/"

serve "$work/partial" 29710
export RESTIC_REPOSITORY="s3:http://127.0.0.1:29710/volume-backups/ns-a/pvc-a"
id="$("$RESTIC" --no-lock --no-cache snapshots --tag verified --json | python3 -c 'import json,sys; s=json.load(sys.stdin); assert len(s)==1, s; print(s[0]["short_id"])')"
"$RESTIC" --no-lock --no-cache restore --verify --target "$work/out" "$id" >/dev/null
cmp "$work/src/a/blob" "$(find "$work/out" -name blob -print -quit)" || fail 'restored file differs'
RESTIC_REPOSITORY="s3:http://127.0.0.1:29710/volume-backups/ns-b/pvc-b" "$RESTIC" --no-lock --no-cache cat config >/dev/null 2>&1 &&
  fail 'a repository that was not copied answered'
stop
echo 'ok  silo serves one repository copied out of the bucket, and restic restores it'
