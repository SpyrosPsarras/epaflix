#!/usr/bin/env bash
# shellcheck disable=SC2034  # rc is read inside the eval'd checks
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$repo_root/0-truenas/scripts/offsite-check.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
stub="$tmp/bin"
mkdir -p "$stub"

cat >"$stub/zfs" <<'SH'
#!/usr/bin/env bash
ds="${*: -1}"
[ "${STUB_ZFS_FAIL:-}" = "$ds" ] && { echo "cannot open '$ds'" >&2; exit 1; }
age="${STUB_AGE:-3600}"
[ "${STUB_OLD:-}" = "$ds" ] && age=$((31 * 3600))
echo $((STUB_NOW - 90000))
echo $((STUB_NOW - age))
SH
cat >"$stub/midclt" <<'SH'
#!/usr/bin/env bash
[ "${STUB_MIDCLT_FAIL:-0}" = 1 ] && exit 1
cat "$STUB_JOB"
SH
cat >"$stub/date" <<'SH'
#!/usr/bin/env bash
echo "$STUB_NOW"
SH
cat >"$stub/curl" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CURL_ARGV"
body=""
while [ "$#" -gt 0 ]; do
  case "$1" in --data-binary) body="$2"; shift ;; esac
  shift
done
config="$(cat)"
printf '%s\t%s\n' "$config" "$(jq -c . <<<"$body")" >>"$POST_LOG"
SH
chmod +x "$stub"/*

export PATH="$stub:$PATH" STATE_DIR="$tmp/state" POST_LOG="$tmp/posts" CURL_ARGV="$tmp/argv" STUB_JOB="$tmp/job.json"
printf '%s\n' 'DISCORD_WEBHOOK_URL=https://discord.test/api/webhooks/1/secret' 'DISCORD_ROLE_ID=42' >"$tmp/env"
export DISCORD_ENV_FILE="$tmp/env"
export STUB_NOW=2000000000

job() { # state method dry_run finished_epoch [task id; default: tasks 1, 2 and 4]
  jq --arg s "$1" --arg m "$2" --argjson d "$3" --argjson t "$4" --argjson ids "[${5:-1,2,4}]" '
    [$ids[] as $id | {id: $id, job: {state: $s, method: $m, arguments: [$id, {dry_run: $d}],
      time_finished: (if $t == 0 then null else {"$date": ($t * 1000)} end)}}] as $new
    | [.[] | select(.id as $id | $ids | index($id) | not)] + $new | sort_by(.id)' \
    <(if [ -n "${5:-}" ] && [ -s "$STUB_JOB" ]; then cat "$STUB_JOB"; else echo '[]'; fi) >"$STUB_JOB.new"
  mv "$STUB_JOB.new" "$STUB_JOB"
}
drop() { jq --argjson id "$1" '[.[] | select(.id != $id)]' "$STUB_JOB" >"$STUB_JOB.new" && mv "$STUB_JOB.new" "$STUB_JOB"; }
reset() { rm -rf "$STATE_DIR" "$POST_LOG" "$CURL_ARGV" "$STUB_JOB"; : >"$POST_LOG"; : >"$CURL_ARGV"; unset STUB_OLD STUB_ZFS_FAIL STUB_MIDCLT_FAIL; STUB_NOW=2000000000; }
run() { rc=0; bash "$script" >/dev/null 2>&1 || rc=$?; }
posts() { wc -l <"$POST_LOG" | tr -d ' '; }

pass=0 failc=0
check() { if eval "$2"; then pass=$((pass + 1)); echo "ok - $1"; else failc=$((failc + 1)); echo "not ok - $1" >&2; cat "$POST_LOG" >&2; fi; }

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); run
check "fresh replicas and Drive sync exit 0 and post nothing" '[ $rc = 0 ] && [ "$(posts)" = 0 ]'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); export STUB_OLD=pithari/replicas/minio; run
check "stale replica posts once naming it and exits 1" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && grep -q "pithari/replicas/minio" "$POST_LOG"'
run
check "second run while stale posts nothing" '[ $rc = 1 ] && [ "$(posts)" = 1 ]'
unset STUB_OLD; run
check "recovery posts once" '[ $rc = 0 ] && [ "$(posts)" = 2 ] && tail -n 1 "$POST_LOG" | grep -q "pithari/replicas/minio"'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); run
job RUNNING cloudsync.sync false 0; STUB_NOW=$((2000000000 + 20 * 3600)); run
check "running sync keeps the stored success and stays silent within 30 h" '[ $rc = 0 ] && [ "$(posts)" = 0 ]'
STUB_NOW=$((2000000000 + 32 * 3600)); job FAILED cloudsync.sync false $((STUB_NOW - 60)) 1; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)) 2,4; run
check "failed sync after 30 h since the stored success posts once" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && grep -q "Drive sync" "$POST_LOG"'

reset; job SUCCESS cloudsync.sync true $((STUB_NOW - 60)); run
STUB_NOW=$((2000000000 + 31 * 3600)); job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)) 2,4; run
check "dry-run success never counts and no stored time after 30 h posts" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && [ ! -s "$STATE_DIR/drive-last-success" ]'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); export STUB_ZFS_FAIL=mpara-tank-lan/replicas/immich; run
check "zfs failure posts once and exits 1" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && grep -q "mpara-tank-lan/replicas/immich" "$POST_LOG"'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); export STUB_MIDCLT_FAIL=1; run
check "midclt failure posts once and exits 1" '[ $rc = 1 ] && [ "$(posts)" = 1 ]'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); export STUB_OLD=pithari/replicas/minio; run
check "webhook URL never appears in curl argv" '! grep -q "discord.test" "$CURL_ARGV" && grep -q "discord.test" "$POST_LOG"'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); run
job FAILED cloudsync.sync false $((STUB_NOW - 60)) 2; STUB_NOW=$((2000000000 + 31 * 3600)); job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)) 1,4; run
check "stale task 2 alone posts once naming task 2 and exits 1" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && grep -q "task 2" "$POST_LOG" && grep -q "pithari/immich" "$POST_LOG"'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)) 1,2; job RUNNING cloudsync.sync false 0 4; run
STUB_NOW=$((2000000000 + 90 * 3600)); job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)) 1,2; run
check "first upload of task 4 still running after 90 h stays silent" '[ $rc = 0 ] && [ "$(posts)" = 0 ]'
STUB_NOW=$((2000000000 + 97 * 3600)); job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)) 1,2; run
check "first upload of task 4 running past 96 h posts once" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && grep -q "task 4" "$POST_LOG"'

reset; job SUCCESS cloudsync.sync false $((STUB_NOW - 3600)); drop 4; run
check "missing task 4 posts once naming it" '[ $rc = 1 ] && [ "$(posts)" = 1 ] && grep -q "task 4" "$POST_LOG" && grep -q "does not exist" "$POST_LOG"'

reset; rc=0; DISCORD_ENV_FILE="$tmp/missing" bash "$script" >/dev/null 2>&1 || rc=$?
check "missing Discord env exits 2" '[ $rc = 2 ]'

echo "passed $pass, failed $failc"
[ "$failc" = 0 ]
