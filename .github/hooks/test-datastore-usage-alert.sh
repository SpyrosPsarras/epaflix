#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$repo_root/1-proxmox/pbs/datastore-usage-alert.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

stub="$tmp/stub-bin"
mkdir -p "$stub"
cat >"$stub/df" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [ "${STUB_DF_FAIL:-0}" = "1" ]; then
  echo "stub df: /mnt/VMs: No such file or directory" >&2
  exit 1
fi
total=1031959552   # 984 GiB in 1K blocks, the ext4 inside vm-1031-disk-1
pct="${DF_PCT:-80}"
used=$((total * pct / 100))
avail=$((total - used))
printf 'Filesystem 1024-blocks     Used Available Capacity Mounted on\n'
printf '/dev/mapper/pve--raid-vm--1031--disk--1 %d %d %d %d%% /mnt/VMs\n' \
  "$total" "$used" "$avail" "$pct"
SH
chmod +x "$stub/df"
cat >"$stub/findmnt" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [ "${STUB_FINDMNT_FAIL:-0}" = "1" ]; then
  exit 1
fi
echo /dev/mapper/pve--raid-vm--1031--disk--1
SH
chmod +x "$stub/findmnt"
cat >"$stub/curl" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
url="" data=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -d|--data|--data-binary) data="$2"; shift ;;
    http*) url="$1" ;;
  esac
  shift
done
printf '%s\t%s\n' "$url" "$(jq -c . <<<"$data" 2>/dev/null || echo INVALID_JSON)" >>"$POST_LOG"
if [ "${STUB_CURL_FAIL:-0}" = "1" ]; then
  echo "stub curl: connection refused" >&2
  exit 7
fi
SH
chmod +x "$stub/curl"

post_log="$tmp/post.log"
state="$tmp/state.level"
export POST_LOG="$post_log"
env_file="$tmp/discord-webhook.env"
printf '%s\n' 'DISCORD_WEBHOOK_URL=https://discord.test/api/webhooks/1/abc' 'DISCORD_ROLE_ID=42' >"$env_file"
export DISCORD_ENV_FILE="$env_file"

output="$tmp/out"
source "$(dirname "${BASH_SOURCE[0]}")/fixture-results.sh"

loud='(.content | startswith("<@&42> **")) and .allowed_mentions.roles == ["42"]'

# Each run checks the exit status, post count and optional JSON predicate.
expect_alert() {
  local pct=$1 status=$2 count=$3 name=$4 predicate=${5:-} rc=0 posts
  : >"$post_log"
  DF_PCT="$pct" WARN_PCT="${WARN_PCT:-85}" CRIT_PCT="${CRIT_PCT:-95}" \
    STATE_FILE="$state" PATH="$stub:$PATH" bash "$script" >"$output" 2>&1 || rc=$?
  posts=$(wc -l <"$post_log")
  if [[ $rc != "$status" || $posts -ne $count ]]; then
    fail "$name (rc=$rc, posts=$posts)"
  elif [[ -n $predicate ]] && ! cut -f2- "$post_log" | jq -e "$predicate" >/dev/null; then
    fail "$name (unexpected post)"
  else
    pass "$name"
  fi
}

expect_state() {
  local level=absent
  if [[ -e $state ]]; then
    level=$(cat "$state")
  fi
  if [[ $level == "$1" ]]; then
    pass "$2"
  else
    fail "$2 (state=$level, expected $1)"
  fi
}

expect_alert 80 0 0 "healthy datastore stays silent"
expect_state absent "healthy datastore has no state file"
expect_alert 87 1 1 "warn with usage, free space and datastore name" "$loud"' and
  .username == "PBS datastore" and
  (.content | contains("**PBS datastore VMs-NFS is 87% full**\n") and contains("127 GiB free") and contains("ENOSPC"))'
if [[ $(cut -f1 "$post_log") == "https://discord.test/api/webhooks/1/abc" ]]; then
  pass "warn uses configured webhook"
else
  fail "wrong webhook destination"
fi
expect_state 1 "warn level recorded"
expect_alert 87 0 0 "same-level rerun stays silent"
expect_alert 96 1 1 "escalation to critical pages" "$loud"
expect_state 2 "critical level recorded"
expect_alert 96 0 0 "sustained critical stays silent"
expect_alert 87 0 0 "de-escalation stays silent"
expect_state 1 "de-escalation resets the level"
expect_alert 96 1 1 "re-peak into critical pages again" "$loud"
expect_state 2 "re-peak restores critical level"
expect_alert 80 1 1 "recovery without a mention" '
  (.content | startswith("**PBS datastore VMs-NFS recovered**\n") and (contains("<@&") | not)) and
  .allowed_mentions == {parse: []} and .username == "PBS datastore"'
expect_state absent "recovery clears state"
expect_alert 80 0 0 "healthy store after recovery stays silent"

STUB_DF_FAIL=1 expect_alert 90 1 1 "unmeasurable datastore pages" "$loud"
STUB_DF_FAIL=1 expect_alert 80 1 1 "unmeasurable datastore pages again"
STUB_FINDMNT_FAIL=1 expect_alert 35 1 1 "unmounted datastore pages despite healthy root fs" \
  "$loud"' and (.content | contains("not a mountpoint"))'
STUB_FINDMNT_FAIL=1 expect_alert 35 1 1 "unmounted datastore pages again"

rm -f "$state"
STUB_CURL_FAIL=1 expect_alert 87 2 1 "failed delivery exits 2"
expect_state absent "failed delivery leaves no state so next run retries"
WARN_PCT=10 CRIT_PCT=20 expect_alert 25 1 1 "overridden thresholds" "$loud"
rm -f "$state"
DATASTORE_NAME=$'bad"quote\\back\nslash' expect_alert 87 1 1 "JSON escapes quotes, backslashes and newlines" \
  '.content | contains("**PBS datastore bad\"quote\\back\nslash is 87% full**")'

printf 'DISCORD_WEBHOOK_URL=https://discord.test/api/webhooks/1/abc\nDISCORD_ROLE_ID=\n' >"$tmp/empty.env"
for problem in missing empty; do
  rm -f "$state"
  DISCORD_ENV_FILE="$tmp/$problem.env" expect_alert 87 2 0 "$problem configuration prevents delivery"
  expect_state absent "$problem configuration leaves no state"
done

if [ -x "$script" ]; then
  pass "datastore-usage-alert.sh is executable for cron"
else
  fail "datastore-usage-alert.sh is executable for cron"
fi

finish_fixtures
