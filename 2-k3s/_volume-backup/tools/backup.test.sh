#!/bin/sh
# Behaviour tests for backup.sh and maintenance.sh with fake kubectl and restic.
# Run under busybox sh (CI: the pinned restic image). jq, timeout, stat, find and sha256sum must be on PATH.
# Most of the time is waiting, so without arguments it runs itself as 4 parallel shards: backup.test.sh [INDEX COUNT]
set -u
if [ $# = 0 ]; then
  pids='' bad=0
  for i in 0 1 2 3; do sh "$0" "$i" 4 & pids="$pids $!"; done
  for p in $pids; do wait "$p" || bad=1; done
  exit $bad
fi
INDEX=$1 COUNT=$2 n=0 rc=0
HERE=$(cd "$(dirname "$0")/.." && pwd)
ROOT=$(mktemp -d)
trap 'chmod -R u+rwx "$ROOT" 2>/dev/null; rm -rf "$ROOT"' EXIT
pass=0 fail=0

make_fakes() {
  mkdir -p "$ROOT/bin"
  cat >"$ROOT/bin/kubectl" <<'EOF'
#!/bin/sh
S=$FAKE_STATE
echo "kubectl $*" >>"$S/calls"
[ -f "$S/kube_fail" ] && { rm -f "$S/kube_fail"; sleep 20; exit 1; }
args=" $* "
case "$args" in
  *" scale "*)
    [ -f "$S/scale_sleep" ] && sleep "$(cat "$S/scale_sleep")"
    [ -f "$S/change_before_scale" ] && { rm -f "$S/change_before_scale"; echo 2 >"$S/replicas"; }
    from=$(echo "$args" | sed -n 's/.*--current-replicas=\([0-9]*\).*/\1/p')
    to=$(echo "$args" | sed -n 's/.* --replicas=\([0-9]*\).*/\1/p')
    if [ -f "$S/scale_timeout" ]; then
      n=$(cat "$S/scale_timeout"); [ "$n" -gt 0 ] && { echo $((n - 1)) >"$S/scale_timeout"; [ -f "$S/scale_lands" ] && { echo "$to" >"$S/replicas"; [ "$to" = 0 ] && : >"$S/pods"; }; exit 1; }
    fi
    cur=$(cat "$S/replicas")
    if [ "$cur" != "$from" ]; then echo "error: Expected replicas to be $from, was $cur" >&2; exit 1; fi
    echo "$to" >"$S/replicas"; echo $(( $(cat "$S/generation") + 1 )) >"$S/generation"
    if [ "$to" = 0 ]; then
      if [ -f "$S/pods_terminal" ]; then printf 'Succeeded\nFailed\n' >"$S/pods"; elif [ ! -f "$S/pods_stick" ]; then : >"$S/pods"; fi
    else echo Running >"$S/pods"; fi
    exit 0 ;;
  *" --subresource=scale "*) r=$(cat "$S/replicas"); [ "$r" = 0 ] || printf '%s' "$r"; exit 0 ;;
  *" get pods "*) cat "$S/pods"; exit 0 ;;
  *".metadata.generation"*) cat "$S/generation"; exit 0 ;;
esac
exit 0
EOF
  cat >"$ROOT/bin/restic" <<'EOF'
#!/bin/sh
S=$FAKE_STATE
echo "restic $*" >>"$S/calls"
args=" $* "
case "$args" in
  *" cat config "*)
    case "$args" in *" --no-lock "*) ;; *) [ -f "$S/stale_lock" ] && exit 11 ;; esac
    exit "$(cat "$S/cat_rc" 2>/dev/null || echo 0)" ;;
  *" backup "*)
    [ -f "$S/backup_hook" ] && sh "$S/backup_hook"
    if [ -f "$S/backup_sleep" ]; then trap '' TERM; sleep "$(cat "$S/backup_sleep")"; fi
    n=$(( $(cat "$S/backups" 2>/dev/null || echo 0) + 1 )); echo "$n" >"$S/backups"
    [ -f "$S/no_summary" ] || echo "{\"message_type\":\"summary\",\"snapshot_id\":\"snap$n\"}"
    rc=$(sed -n "${n}p" "$S/backup_rcs" 2>/dev/null); exit "${rc:-0}" ;;
  *" tag "*)
    c=$(cat "$S/tag_changed" 2>/dev/null || echo 1)
    [ "$c" = 1 ] && echo '{"message_type":"changed","old_snapshot_id":"x","new_snapshot_id":"newsnap"}'
    echo "{\"message_type\":\"summary\",\"changed_snapshots\":$c}"; exit 0 ;;
  *" check "*) exit "$(cat "$S/check_rc" 2>/dev/null || echo 0)" ;;
esac
exit 0
EOF
  chmod +x "$ROOT/bin/kubectl" "$ROOT/bin/restic"
}

setup() {
  n=$((n + 1)); T="$ROOT/t$n"
  mkdir -p "$T/state" "$T/work" "$T/data/sub" "$T/data/lost+found"
  echo hello >"$T/data/a.txt"; ln -s a.txt "$T/data/link"; mkfifo "$T/data/fifo"
  echo 1 >"$T/state/replicas"; echo 5 >"$T/state/generation"; echo Running >"$T/state/pods"; : >"$T/state/calls"
  export FAKE_STATE="$T/state" WORK="$T/work" MOUNT="$T/data" NAMESPACE=ns PVC=vol REPO_BASE=s3:http://x/volume-backups
  export DEPLOYMENT=app REPLICAS=1 SELECTOR=app=app STOP_WAIT=4 DOWNTIME_BUDGET=60 IGNORE_START=1 START=00:00 EXCLUDES=
  export KUBERNETES_SERVICE_HOST=10.0.0.1 KUBERNETES_SERVICE_PORT=443 PATH="$ROOT/bin:$BASE_PATH"
}

mine() { [ $((n % COUNT)) = "$INDEX" ]; }
run() { mine || return 0; rc=0; timeout 120 sh "$HERE/backup.sh" >"$T/out" 2>&1 || rc=$?; }
run_term_after() { mine || return 0; sh "$HERE/backup.sh" >"$T/out" 2>&1 & pid=$!; sleep "$1"; kill -TERM "$pid"; rc=0; wait "$pid" || rc=$?; }
calls() { cat "$FAKE_STATE/calls"; }
ok() { pass=$((pass + 1)); echo "PASS $1"; }
no() { fail=$((fail + 1)); echo "FAIL $1"; sed 's/^/    /' "$T/out" "$FAKE_STATE/calls" 2>/dev/null | tail -n 15; }
check() { mine || return 0; name=$1; shift; if "$@"; then ok "$name"; else no "$name"; fi; }
has() { calls | grep -q -- "$1"; }
order() { calls | grep -n -- "$1" | head -n 1 | cut -d: -f1; }

BASE_PATH=$PATH
REAL_RESTIC=$(command -v restic || true)
make_fakes

setup; export MODE=live; run
check test_live_success_tags_verified sh -c '[ '$rc' = 0 ] && grep -q new_snapshot_id=newsnap "'"$T"'/out" && ! grep -q "kubectl" "'"$T"'/state/calls"'

setup; export MODE=live; printf '3\n0\n' >"$FAKE_STATE/backup_rcs"; run
check test_live_exit_3_forgets_then_retries sh -c '[ '$rc' = 0 ] && grep -q "forget snap1" "'"$T"'/state/calls" && grep -q "tag --json --add verified snap2" "'"$T"'/state/calls"'

setup; export MODE=live; printf '3\n3\n' >"$FAKE_STATE/backup_rcs"; run
check test_live_second_exit_3_fails sh -c '[ '$rc' != 0 ] && grep -q "forget snap2" "'"$T"'/state/calls" && ! grep -q " tag " "'"$T"'/state/calls"'

setup; export MODE=live; echo 0 >"$FAKE_STATE/tag_changed"; run
check test_tag_without_change_fails test "$rc" != 0

setup; export MODE=stop; run
check test_stop_order sh -c '[ '$rc' = 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] && grep -q new_snapshot_id=newsnap "'"$T"'/out"'
check test_stop_order_sequence sh -c '
  c="'"$T"'/state/calls"; n() { grep -n -- "$1" "$c" | head -n 1 | cut -d: -f1; }
  [ "$(n "cat config")" -lt "$(n unlock)" ] && [ "$(n unlock)" -lt "$(n "current-replicas=1 --replicas=0")" ] &&
  [ "$(n "current-replicas=1 --replicas=0")" -lt "$(n " backup ")" ] && [ "$(n " backup ")" -lt "$(n "current-replicas=0 --replicas=1")" ] &&
  [ "$(n "current-replicas=0 --replicas=1")" -lt "$(n " tag ")" ]'

setup; export MODE=stop; echo 10 >"$FAKE_STATE/cat_rc"; run
check test_new_repo_inits_before_scaling sh -c 'c="'"$T"'/state/calls"; [ "$(grep -n "restic init" "$c" | cut -d: -f1)" -lt "$(grep -n "replicas=0" "$c" | head -n 1 | cut -d: -f1)" ]'

setup; export MODE=stop; IGNORE_START=0; START=$(date -u -d @$(( $(date +%s) - 600 )) +%H:%M 2>/dev/null || date -u -r $(( $(date +%s) - 600 )) +%H:%M); export START; run
check test_late_start_fails_without_scaling sh -c '[ '$rc' != 0 ] && ! grep -q " scale " "'"$T"'/state/calls"'

setup; export MODE=stop; IGNORE_START=0; START=$(date -u -d @$(( $(date +%s) + 600 )) +%H:%M 2>/dev/null || date -u -r $(( $(date +%s) + 600 )) +%H:%M); export START; run
check test_early_start_fails_without_scaling sh -c '[ '$rc' != 0 ] && ! grep -q " scale " "'"$T"'/state/calls"'

setup; export MODE=stop; IGNORE_START=1; START=$(date -u -d @$(( $(date +%s) + 600 )) +%H:%M 2>/dev/null || date -u -r $(( $(date +%s) + 600 )) +%H:%M); export START; run
check test_ignore_start_skips_window test "$rc" = 0

setup; export MODE=stop; echo 2 >"$FAKE_STATE/replicas"; run
check test_wrong_starting_replicas_fails_without_scaling sh -c '[ '$rc' != 0 ] && ! grep -q " scale " "'"$T"'/state/calls"'

setup; export MODE=stop; touch "$FAKE_STATE/pods_stick"; run
check test_stop_wait_timeout_fails_and_resumes sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] && ! grep -q " backup " "'"$T"'/state/calls"'

setup; export MODE=stop; chmod 000 "$MOUNT/a.txt"; run; chmod 644 "$MOUNT/a.txt"
check test_ordinary_error_after_stop_resumes_app sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] && ! grep -q " backup " "'"$T"'/state/calls"'

setup; export MODE=stop; echo 'echo 9 > "$FAKE_STATE/generation"' >"$FAKE_STATE/backup_hook"; run
check test_generation_change_resumes_then_forgets sh -c '
  c="'"$T"'/state/calls"; [ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] &&
  [ "$(grep -n "replicas=1$" "$c" | tail -n 1 | cut -d: -f1)" -lt "$(grep -n "forget snap1" "$c" | cut -d: -f1)" ] && ! grep -q " tag " "$c"'

setup; export MODE=stop; echo 3 >"$FAKE_STATE/backup_rcs"; run
check test_restic_exit_3_fails_and_forgets sh -c '[ '$rc' != 0 ] && grep -q "forget snap1" "'"$T"'/state/calls" && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

setup; export MODE=stop; echo 1 >"$FAKE_STATE/backup_rcs"; touch "$FAKE_STATE/no_summary"; run
check test_forget_skipped_without_id sh -c '[ '$rc' != 0 ] && ! grep -q " forget " "'"$T"'/state/calls" && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

setup; export MODE=stop; echo 1 >"$FAKE_STATE/scale_timeout"; touch "$FAKE_STATE/scale_lands"; run
check test_stop_timeout_retries_until_definite sh -c '[ '$rc' = 0 ] && grep -q "unproven" "'"$T"'/out" && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

setup; export MODE=stop; echo 3 >"$FAKE_STATE/scale_timeout"; run
check test_three_unclear_stops_fail_unresolved_without_copy sh -c '[ '$rc' != 0 ] && grep -q unresolved "'"$T"'/out" && ! grep -q " backup " "'"$T"'/state/calls" && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

setup; export MODE=stop; echo 'echo 3 > "$FAKE_STATE/replicas"; echo Running > "$FAKE_STATE/pods"' >"$FAKE_STATE/backup_hook"; run
check test_concurrent_scale_change_not_overwritten sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 3 ]'

setup; export MODE=stop; echo 0 >"$FAKE_STATE/replicas"; run
check test_empty_replicas_read_as_zero sh -c '[ '$rc' != 0 ] && grep -q "has 0 replicas" "'"$T"'/out" && ! grep -q " scale " "'"$T"'/state/calls"'
setup; export MODE=stop; touch "$FAKE_STATE/kube_fail"; run
check test_failed_read_is_not_zero sh -c '[ '$rc' != 0 ] && ! grep -q "has 0 replicas" "'"$T"'/out" && ! grep -q " scale " "'"$T"'/state/calls"'


setup; export MODE=stop; echo 30 >"$FAKE_STATE/backup_sleep"; DOWNTIME_BUDGET=3; export DOWNTIME_BUDGET; run
check test_downtime_budget_expiry_resumes_and_forgets sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] && ! grep -q " tag " "'"$T"'/state/calls"'

setup; export MODE=stop; echo 30 >"$FAKE_STATE/backup_sleep"; run_term_after 3
check test_term_during_restic_resumes_app sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

setup; export MODE=stop; mkdir -p "$T/slow"; printf '#!/bin/sh\ntrap "" TERM\nsleep 30\n' >"$T/slow/sha256sum"; chmod +x "$T/slow/sha256sum"
PATH="$T/slow:$PATH" run_term_after 3
check test_term_during_hash_resumes_app sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

setup; export MODE=stop; echo 'echo 9 > "$FAKE_STATE/scale_timeout"' >"$FAKE_STATE/backup_hook"; run
check test_resume_failure_exits_non_zero sh -c '[ '$rc' != 0 ] && grep -q " tag " "'"$T"'/state/calls"'

setup; export MODE=stop; run
check test_manifest_entries sh -c '
  m="'"$T"'/work/.backup-manifest"
  grep -qE "^entry directory .* '"'"'?\.'"'"'?$" "$m" && [ "$(grep -cE "^entry directory .* '"'"'?\.'"'"'?$" "$m")" = 1 ] && grep -q "a.txt" "$m" && grep -q "link'"'"' -> '"'"'a.txt" "$m" &&
  grep -q "^[0-9a-f]\{64\}  ./a.txt" "$m" && ! grep -q "lost+found" "$m" && ! grep -q fifo "$m"'

setup; export MODE=stop; mkdir -p "$MOUNT/sub/deep" "$MOUNT/x/cache"
echo s >"$MOUNT/sub/deep/f"; echo c >"$MOUNT/x/cache/f"; echo t >"$MOUNT/z.tmp"; echo k >"$MOUNT/x/keep"
EXCLUDES='/sub cache *.tmp'; export EXCLUDES; run
check test_excludes_reach_restic_and_manifest sh -c '
  m="'"$T"'/work/.backup-manifest"; c="'"$T"'/state/calls"
  [ '$rc' = 0 ] && grep -qF -- "--exclude '"$T"'/data/sub --exclude '"$T"'/data/**/cache --exclude '"$T"'/data/**/*.tmp" "$c" &&
  grep -q "^[0-9a-f]\{64\}  ./x/keep" "$m" && grep -q "./x'"'"'\?$" "$m" &&
  ! grep -q "sub" "$m" && ! grep -q "cache" "$m" && ! grep -q "z.tmp" "$m"'

setup; export MODE=live; EXCLUDES='node_modules /a.txt'; export EXCLUDES; run
check test_live_excludes_reach_restic sh -c '[ '$rc' = 0 ] && grep -qF -- "--exclude '"$T"'/data/**/node_modules --exclude '"$T"'/data/a.txt" "'"$T"'/state/calls"'

if [ -n "$REAL_RESTIC" ]; then
  setup; export MODE=stop
  mkdir -p "$MOUNT/deep/cache" "$MOUNT/keep/data" "$MOUNT/x" "$MOUNT/sub/s" "$T/realbin"
  echo y >"$MOUNT/deep/cache/y"; echo f >"$MOUNT/keep/cache"; echo d >"$MOUNT/keep/data/d"
  echo t >"$MOUNT/x/z.tmp"; echo t >"$MOUNT/top.tmp"; echo h >"$MOUNT/keep/.hidden"; echo k >"$MOUNT/keep/k"; echo s >"$MOUNT/sub/s/f"
  cp "$ROOT/bin/kubectl" "$T/realbin/"; ln -s "$REAL_RESTIC" "$T/realbin/restic"
  EXCLUDES='/sub cache data *.tmp .*'; REPO_BASE="$T/repo"; RESTIC_PASSWORD=test; export EXCLUDES REPO_BASE RESTIC_PASSWORD
  PATH="$T/realbin:$BASE_PATH"; run
  "$REAL_RESTIC" -q -r "$T/repo/ns/vol" --cache-dir "$T/work/cache" restore latest --target "$T/restored" >/dev/null 2>&1
  (cd "$T/restored$MOUNT" && {
    stat -c 'entry %F %u %g %a %N' .
    find . -mindepth 1 -xdev -path ./lost+found -prune -o ! -type s ! -type p ! -type b ! -type c -exec stat -c 'entry %F %u %g %a %N' {} + | sort
    find . -xdev -path ./lost+found -prune -o -type f -exec sha256sum {} + | sort -k 2; }) >"$T/manifest.actual" 2>/dev/null
  PATH="$ROOT/bin:$BASE_PATH"
  check test_real_restic_excludes_match_restored_manifest sh -c '
    m="'"$T"'/work/.backup-manifest"
    [ '$rc' = 0 ] && cmp -s "$m" "'"$T"'/manifest.actual" && grep -q "  ./keep/k$" "$m" &&
    ! grep -q -e cache -e "keep/data" -e "\.tmp" -e "/sub" -e "\.hidden" "$m"'
else
  echo "SKIP test_real_restic_excludes_match_restored_manifest (no restic on PATH)"
fi

setup; export MODE=stop; echo 3 >"$FAKE_STATE/scale_timeout"; run
check test_stop_that_never_landed_is_not_called_resumed sh -c '[ '$rc' != 0 ] && grep -q "was never stopped" "'"$T"'/out" && ! grep -q "resumed app" "'"$T"'/out"'

setup; export MODE=stop; echo 'echo 4 > "$FAKE_STATE/scale_sleep"' >"$FAKE_STATE/backup_hook"; run_term_after 2
check test_term_after_restic_finished_forgets_snapshot sh -c '
  c="'"$T"'/state/calls"; [ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] && grep -q "forget snap1" "$c" && ! grep -q " tag " "$c"'

setup; export MODE=live; mkdir -p "$T/slow"
printf '#!/bin/sh\ncase "$*" in *snapshot_id*) trap "" TERM; sleep 4 ;; esac\nexec %s "$@"\n' "$(command -v jq)" >"$T/slow/jq"; chmod +x "$T/slow/jq"
PATH="$T/slow:$PATH" run_term_after 2
check test_term_while_reading_the_snapshot_id_forgets_it sh -c '[ '$rc' != 0 ] && grep -q "forget snap1" "'"$T"'/state/calls" && ! grep -q " tag " "'"$T"'/state/calls"'

setup; export PVCS="vol other"; printf '1\n' >"$FAKE_STATE/check_rc"; rc=0; sh "$HERE/maintenance.sh" >"$T/out" 2>&1 || rc=$?
check test_maintenance_failed_check_skips_prune sh -c '[ '$rc' != 0 ] && ! grep -q "forget\|prune" "'"$T"'/state/calls"'

setup; export PVCS="vol"; rc=0; sh "$HERE/maintenance.sh" >"$T/out" 2>&1 || rc=$?
check test_maintenance_order sh -c '
  c="'"$T"'/state/calls"; n() { grep -n -- "$1" "$c" | head -n 1 | cut -d: -f1; }
  [ '$rc' = 0 ] && [ "$(n "cat config")" -lt "$(n unlock)" ] && [ "$(n unlock)" -lt "$(n "check --read-data")" ] &&
  [ "$(n "check --read-data")" -lt "$(n "keep-tag verified --keep-within 7d")" ] &&
  [ "$(n "keep-within 7d")" -lt "$(n "tag verified --keep-daily 14")" ] && [ "$(n "keep-daily 14")" -lt "$(n "restic prune")" ]'

setup; export MODE=live; touch "$FAKE_STATE/stale_lock"; run
check test_stale_exclusive_lock_does_not_block_probe test "$rc" = 0

setup; export MODE=stop; touch "$FAKE_STATE/pods_terminal"; run
check test_terminal_pods_ignored sh -c '[ '$rc' = 0 ] && grep -q " backup " "'"$T"'/state/calls"'

setup; export MODE=stop; touch "$FAKE_STATE/change_before_scale"; run
check test_first_stop_rejected_no_resume sh -c '[ '$rc' != 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 2 ] && ! grep -q "current-replicas=0" "'"$T"'/state/calls"'

setup; export MODE=stop; printf 'echo 1 > "$FAKE_STATE/scale_timeout"; touch "$FAKE_STATE/scale_lands"\n' >"$FAKE_STATE/backup_hook"; run
check test_resume_timeout_then_resumed_is_success sh -c '[ '$rc' = 0 ] && [ "$(cat "'"$T"'/state/replicas")" = 1 ] && grep -q " tag " "'"$T"'/state/calls"'

setup; export MODE=stop; echo 3 >"$FAKE_STATE/scale_timeout"; echo 4 >"$FAKE_STATE/scale_sleep"; run_term_after 2
check test_term_during_unclear_stop_reconciles_then_fails sh -c '[ '$rc' != 0 ] && ! grep -q " backup " "'"$T"'/state/calls" && [ "$(cat "'"$T"'/state/replicas")" = 1 ]'

echo "passed $pass, failed $fail"
[ "$fail" = 0 ] && [ "$pass" -gt 0 ]
