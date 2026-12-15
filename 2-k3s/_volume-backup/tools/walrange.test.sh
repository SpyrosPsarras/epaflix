#!/usr/bin/env bash
# restore-database.sh segments: which WAL segments a base backup needs, from barman-cloud-backup-show JSON.
# barman wraps the backup under the server name it recorded, so the key is not relied on. No docker needed.
set -euo pipefail
helper="$(cd "$(dirname "$0")/.." && pwd)/restore-database.sh"
id=20261215T020001
fail() { echo "FAIL: $*" >&2; exit 1; }
show() { # key, backup id, begin, end
  printf '{"%s": {"backup_id": "%s", "begin_wal": "%s", "end_wal": "%s", "status": "DONE"}}' "$@"
}

got="$(show pg-a $id 0000000D00000153000000A3 0000000D00000153000000A5 | bash "$helper" segments $id | tr '\n' ' ')"
[ "$got" = '0000000D00000153000000A3 0000000D00000153000000A4 0000000D00000153000000A5 ' ] || fail "plain range: $got"
for key in cloud null postgres-cluster; do
  got="$(show $key $id 0000000D00000153000000A3 0000000D00000153000000A3 | bash "$helper" segments $id)"
  [ "$got" = 0000000D00000153000000A3 ] || fail "output keyed by '$key': $got"
done
got="$(show pg-a $id 0000000D00000153000000FF 0000000D0000015400000001 | bash "$helper" segments $id | tr '\n' ' ')"
[ "$got" = '0000000D00000153000000FF 0000000D0000015400000000 0000000D0000015400000001 ' ] || fail "across a log file: $got"
for bad in '0000000D00000153000000A3 0000000E00000153000000A4' '0000000D00000153000000A5 0000000D00000153000000A3' \
           '0000000D0000015300000000 0000000D0000015400000000'; do
  set +e; show pg-a $id $bad | bash "$helper" segments $id >/dev/null 2>&1; rc=$?; set -e
  [ "$rc" != 0 ] || fail "range $bad should be refused"
done
set +e; show pg-a 20261214T020001 0000000D00000153000000A3 0000000D00000153000000A5 | bash "$helper" segments $id >/dev/null 2>&1; rc=$?; set -e
[ "$rc" != 0 ] || fail 'output for another backup should be refused'
two='{"a": {"backup_id": "'$id'", "begin_wal": "0000000D00000153000000A3", "end_wal": "0000000D00000153000000A3"}, "b": {"backup_id": "'$id'", "begin_wal": "0000000D00000153000000A3", "end_wal": "0000000D00000153000000A3"}}'
set +e; printf '%s' "$two" | bash "$helper" segments $id >/dev/null 2>&1; rc=$?; set -e
[ "$rc" != 0 ] || fail 'output with two backups should be refused'
echo 'ok  WAL segments from barman-cloud-backup-show JSON'
