#!/usr/bin/env bash
# shellcheck disable=SC2034  # rc is read inside the eval'd checks
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$repo_root/.github/hooks/make-recovery-kit.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/run" "$tmp/art"

cat >"$tmp/bin/bw" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$ARGV_LOG"
case "$*" in
  *status*) echo "{\"status\":\"${FAKE_BW_STATUS:-unlocked}\"}" ;;
  *"list items"*)
    args="$*"; name="${args##*--search }"
    case "$name" in
      backup-item) echo '[{"name":"backup-item","type":1,"login":{"username":"FIX_AK","password":"FIX_SK"},"fields":[{"name":"restic-password","value":"FIX_RP"}]}]' ;;
      drive-item) echo '[{"name":"drive-item","type":1,"login":{"username":"","password":"FIX_DP"},"fields":[{"name":"salt","value":"FIX_SALT"}]}]' ;;
      silo-item) echo '[{"name":"silo-item","type":1,"login":{"username":"FIX_SU","password":"FIX_SP"}}]' ;;
      oauth-item) echo '[{"name":"oauth-item","type":1,"login":{"username":"FIX_CID","password":"FIX_CS"}}]' ;;
      *) echo '[]' ;;
    esac ;;
esac
SH
cat >"$tmp/bin/age" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$ARGV_LOG"
if [ "$1" = -d ]; then
  if [ "${FAKE_AGE_CORRUPT:-0}" = 1 ]; then echo garbage; else cat "$AGE_STORE"; fi
  exit 0
fi
out=""
while [ "$#" -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; esac; shift; done
cat >"$AGE_STORE"
echo "age-encrypted" >"$out"
SH
chmod +x "$tmp/bin/bw" "$tmp/bin/age"
printf 'AGE-SECRET-KEY-1FIXAGEKEY\n' >"$tmp/key.txt"

export PATH="$tmp/bin:$PATH" ARGV_LOG="$tmp/argv" AGE_STORE="$tmp/store" XDG_RUNTIME_DIR="$tmp/run" BW_SESSION=x
export KIT_BACKUP_ITEM=backup-item KIT_DRIVE_ITEM=drive-item KIT_SILO_ITEM=silo-item KIT_OAUTH_ITEM=oauth-item
export KEY_FILE="$tmp/key.txt" KIT_OUT="$tmp/art/recovery-kit.age" KIT_ALLOW_NON_TMPFS=1
FIXTURES="FIX_AK FIX_SK FIX_RP FIX_DP FIX_SALT FIX_SU FIX_SP FIX_CID FIX_CS FIXAGEKEY"

pass=0 failc=0
check() { if eval "$2"; then pass=$((pass + 1)); echo "ok - $1"; else failc=$((failc + 1)); echo "not ok - $1" >&2; sed "s/^/    /" "$tmp/out" >&2; fi; }
clean() { rm -f "$ARGV_LOG" "$AGE_STORE" "$KIT_OUT" "$tmp/out"; }
leaks() { for f in $FIXTURES; do grep -q "$f" "$tmp/out" "$ARGV_LOG" 2>/dev/null && return 0; done; return 1; }

clean; rc=0; bash "$script" >"$tmp/out" 2>&1 || rc=$?
check "kit is written and verified" '[ $rc = 0 ] && [ -s "$KIT_OUT" ]'
check "plaintext reaches age only on stdin, with the ten keys" \
  'python3 -c "import sys,yaml; d=yaml.safe_load(open(sys.argv[1])); assert sorted(d)==sorted([\"restic_password\",\"minio_access_key\",\"minio_secret_key\",\"drive_sync_password\",\"drive_sync_salt\",\"drive_client_id\",\"drive_client_secret\",\"silo_root_user\",\"silo_root_password\",\"sops_age_key\"]) and d[\"drive_sync_salt\"]==\"FIX_SALT\"" "$AGE_STORE"'
check "age is asked for a passphrase-encrypted output" 'grep -q -- "-p -o $KIT_OUT" "$ARGV_LOG"'
check "no value reaches stdout, stderr or any argv" '! leaks'

clean; rc=0; FAKE_AGE_CORRUPT=1 bash "$script" >"$tmp/out" 2>&1 || rc=$?
check "failed verify deletes the output" '[ $rc != 0 ] && [ ! -e "$KIT_OUT" ]'

clean; rc=0; env -u KIT_SILO_ITEM bash "$script" >"$tmp/out" 2>&1 || rc=$?
check "missing item variable exits 2 before any bw call" '[ $rc = 2 ] && [ ! -s "$ARGV_LOG" ] && grep -q KIT_SILO_ITEM "$tmp/out"'

clean; rc=0; env -u KIT_OAUTH_ITEM bash "$script" >"$tmp/out" 2>&1 || rc=$?
check "OAuth client is optional" '[ $rc = 0 ] && python3 -c "import sys,yaml; d=yaml.safe_load(open(sys.argv[1])); assert \"drive_client_id\" not in d and len(d)==8" "$AGE_STORE"'

clean; rc=0; bash "$script" >"$tmp/out" 2>&1 || rc=$?
check "OAuth client is included when named" 'python3 -c "import sys,yaml; d=yaml.safe_load(open(sys.argv[1])); assert d[\"drive_client_id\"]==\"FIX_CID\"" "$AGE_STORE"'

for state in locked unauthenticated; do
  clean; rc=0; FAKE_BW_STATUS=$state bash "$script" >"$tmp/out" 2>&1 || rc=$?
  check "bw $state exits 2 before age asks for a passphrase" \
    '[ $rc = 2 ] && ! grep -q -- "-p -o" "$ARGV_LOG" && ! grep -q "list items" "$ARGV_LOG" && grep -q "bw unlock" "$tmp/out"'
done

echo "passed $pass, failed $failc"
[ "$failc" = 0 ]
