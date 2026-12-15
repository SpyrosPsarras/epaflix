#!/usr/bin/env bash
# restore-database.sh segments: which WAL segments a base backup needs, from barman-cloud-backup-show JSON.
# barman 3.x keys that JSON by server name. No docker needed.
set -euo pipefail
helper="$(cd "$(dirname "$0")/.." && pwd)/restore-database.sh"
fail() { echo "FAIL: $*" >&2; exit 1; }
show() { printf '{"%s": {"backup_id": "20261215T020001", "begin_wal": "%s", "end_wal": "%s", "status": "DONE"}}' "$@"; }

got="$(show pg-a 0000000D00000153000000A3 0000000D00000153000000A5 | bash "$helper" segments pg-a | tr '\n' ' ')"
[ "$got" = '0000000D00000153000000A3 0000000D00000153000000A4 0000000D00000153000000A5 ' ] || fail "plain range: $got"
got="$(show pg-a 0000000D00000153000000FF 0000000D0000015400000001 | bash "$helper" segments pg-a | tr '\n' ' ')"
[ "$got" = '0000000D00000153000000FF 0000000D0000015400000000 0000000D0000015400000001 ' ] || fail "across a log file: $got"
got="$(show pg-a 0000000D00000153000000A3 0000000D00000153000000A3 | bash "$helper" segments pg-a)"
[ "$got" = 0000000D00000153000000A3 ] || fail "single segment: $got"
for bad in '0000000D00000153000000A3 0000000E00000153000000A4' '0000000D00000153000000A5 0000000D00000153000000A3' \
           '0000000D0000015300000000 0000000D0000015400000000'; do
  set +e; show pg-a $bad | bash "$helper" segments pg-a >/dev/null 2>&1; rc=$?; set -e
  [ "$rc" != 0 ] || fail "range $bad should be refused"
done
set +e; show 20261215T020001 0000000D00000153000000A3 0000000D00000153000000A5 | bash "$helper" segments pg-a >/dev/null 2>&1; rc=$?; set -e
[ "$rc" != 0 ] || fail 'JSON keyed by anything but the server name should be refused'
echo 'ok  WAL segments from barman-cloud-backup-show JSON'
