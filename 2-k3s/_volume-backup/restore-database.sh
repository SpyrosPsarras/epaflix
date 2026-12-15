#!/usr/bin/env bash
# Restore one CloudNativePG barman-cloud base backup outside the cluster and check it.
#
#   restore-database.sh walrange <endpoint> <server> <backup-id>
#       Prints the WAL segment names that backup needs to reach a consistent state.
#   restore-database.sh segments <backup-id> < backup.json
#       The same, from barman-cloud-backup-show --format json output on stdin. Needs no docker.
#   restore-database.sh restore <endpoint> <server> <backup-id> <work> <pgdata>
#       Restores the base backup into <pgdata> (an empty directory), replays exactly those WAL segments,
#       starts PostgreSQL with no network, waits for the promotion and checks every database.
#       CHECK_DATABASES (default forgejo) lists databases read in full with pg_amcheck and pg_dump.
#       EXPECT_REPOSITORIES, if set, is the number of Forgejo repositories the homelab organisation must own.
#
# <endpoint> is an S3 URL on loopback that serves the bucket postgres-backups (a local Silo).
# S3_CREDENTIALS names an AWS shared credentials file readable by uid 26; keep it on tmpfs. It is mounted
# read-only into each barman container. <work> receives the fetched WAL. Every container runs as uid 26,
# the user of both images, so <work> and <pgdata> must be writable by uid 26.
# Needs docker. Spec: docs/superpowers/specs/2026-12-06-volume-backups-design.md ("Database from Drive").
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo_root="$(cd "$here/../.." && pwd)"
postgres_image="${POSTGRES_IMAGE:-$(sed -n 's/^ *imageName: *//p' "$repo_root/2-k3s/06.postgres/cluster/postgres-cluster.yaml" | head -n 1)}"
plugin="$(grep -o 'plugin-barman-cloud/releases/download/v[0-9.]*' "$repo_root/2-k3s/06.postgres/operator-kustomization/kustomization.yaml" | head -n 1)"
barman_image="${BARMAN_IMAGE:-ghcr.io/cloudnative-pg/plugin-barman-cloud-sidecar:${plugin##*/}}"
die() { echo "ERROR: $*" >&2; exit 1; }

segments() { # backup id: barman-cloud-backup-show JSON on stdin
  python3 -c '
import json, sys
data = json.load(sys.stdin)
# barman wraps the backup under the server name it recorded, which need not be the one asked for.
# Take the only backup in the output and require it to be the requested one.
entries = [data] if "begin_wal" in data else [v for v in data.values() if isinstance(v, dict) and "begin_wal" in v]
if len(entries) != 1 or entries[0].get("backup_id") != sys.argv[1]:
    sys.exit("barman-cloud-backup-show did not describe backup " + sys.argv[1])
info = entries[0]
begin, end = info["begin_wal"], info["end_wal"]
if begin[:8] != end[:8]:
    sys.exit("the backup spans a timeline switch; restore it by hand")
size = 0x100000000 // (16 * 1024 * 1024)  # segments per log file at 16 MB, the cluster setting
first = int(begin[8:16], 16) * size + int(begin[16:], 16)
last = int(end[8:16], 16) * size + int(end[16:], 16)
if not 0 <= last - first < 64:
    sys.exit("unexpected WAL range %s..%s" % (begin, end))
for n in range(first, last + 1):
    print("%s%08X%08X" % (begin[:8], n // size, n % size))' "$1"
}

mode=${1:-}
if [ "$mode" = segments ]; then
  [[ ${2:-} =~ ^[0-9]{8}T[0-9]{6}$ ]] || die 'bad backup id'
  segments "$2"; exit 0
fi
endpoint=${2:-}; server=${3:-}; backup=${4:-}
[[ $endpoint =~ ^http://127\.0\.0\.1:[0-9]+$ ]] || die 'endpoint must be http://127.0.0.1:<port>'
[[ $server =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'bad server name'
[[ $backup =~ ^[0-9]{8}T[0-9]{6}$ ]] || die 'bad backup id'
[ -f "${S3_CREDENTIALS:-}" ] || die 'S3_CREDENTIALS must name the credentials file'

barman() { # tool [docker options] -- tool arguments
  local tool=$1 opts=(); shift
  while [ "$1" != -- ]; do opts+=("$1"); shift; done; shift
  docker run --rm --network host --user 26:26 --entrypoint "/venv/bin/$tool" -e HOME=/tmp \
    -e AWS_SHARED_CREDENTIALS_FILE=/run/s3-credentials -v "$S3_CREDENTIALS:/run/s3-credentials:ro" \
    "${opts[@]}" "$barman_image" --endpoint-url "$endpoint" "$@"
}

walrange() {
  barman barman-cloud-backup-show -- --format json s3://postgres-backups "$server" "$backup" | segments "$backup"
}

case "$mode" in
  walrange) walrange; exit 0 ;;
  restore) work=${5:-}; pgdata=${6:-}
    [ -d "$work" ] || die 'work must be a directory'
    [ -d "$pgdata" ] && [ -z "$(ls -A "$pgdata")" ] || die 'pgdata must be an empty directory' ;;
  *) sed -n '3,9p' "$0" >&2; exit 2 ;;
esac

name="pg-drill-$$"
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; }
trap cleanup EXIT
mapfile -t segments < <(walrange)
[ "${#segments[@]}" -gt 0 ] || die 'no WAL range'

echo "Restoring base backup $backup of $server, then ${#segments[@]} WAL segment(s)."
barman barman-cloud-restore -v "$pgdata:/pgdata" -- s3://postgres-backups "$server" "$backup" /pgdata
# Only this run's segments: start from an empty directory.
docker run --rm --user 26:26 --entrypoint bash -v "$work:/work" "$postgres_image" -ec 'rm -rf /work/wal; mkdir /work/wal'
for s in "${segments[@]}"; do
  barman barman-cloud-wal-restore -v "$work:/work" -- s3://postgres-backups "$server" "$s" "/work/wal/$s"
done

# The cluster's own configuration expects the operator (certificates, log paths, preloaded extensions).
# Replace it in this disposable copy: socket only, stop at the first consistent point on the backup's timeline.
docker run --rm -i --user 26:26 --entrypoint bash -v "$pgdata:/pgdata" "$postgres_image" -ec '
  : >/pgdata/postgresql.auto.conf
  rm -f /pgdata/standby.signal
  touch /pgdata/recovery.signal
  printf "local all all trust\n" >/pgdata/drill_hba.conf
  : >/pgdata/drill_ident.conf
  cat >/pgdata/drill.conf
  chmod 0700 /pgdata' <<'CONF'
listen_addresses = ''
unix_socket_directories = '/tmp'
hba_file = '/pgdata/drill_hba.conf'
ident_file = '/pgdata/drill_ident.conf'
restore_command = 'cp /wal/%f %p'
recovery_target = 'immediate'
recovery_target_action = 'promote'
recovery_target_timeline = 'current'
hot_standby = off
archive_mode = off
ssl = off
shared_preload_libraries = ''
logging_collector = off
log_destination = 'stderr'
CONF
docker run -d --name "$name" --network none --user 26:26 -v "$pgdata:/pgdata" -v "$work/wal:/wal:ro" \
  --entrypoint postgres "$postgres_image" -D /pgdata -c config_file=/pgdata/drill.conf >/dev/null

sql() { docker exec "$name" psql -h /tmp -U postgres -X -A -t -v ON_ERROR_STOP=1 "$@"; }
for _ in $(seq 300); do
  if [ "$(docker inspect -f '{{.State.Running}}' "$name")" != true ]; then
    docker logs --tail 20 "$name" >&2; die 'PostgreSQL stopped during recovery.'
  fi
  [ "$(sql -d postgres -c 'select pg_is_in_recovery()' 2>/dev/null || true)" = f ] && break
  sleep 2
done
[ "$(sql -d postgres -c 'select pg_is_in_recovery()')" = f ] || die 'recovery did not finish within 10 minutes.'
echo "Recovered and promoted: $(sql -d postgres -c 'select pg_postmaster_start_time()::text')."

failed=0
mapfile -t databases < <(sql -d postgres -c 'select datname from pg_database where datallowconn and not datistemplate order by 1')
for db in "${databases[@]}"; do
  sql -d "$db" -c 'select 1' >/dev/null || { echo "database $db: does not accept connections"; failed=1; }
done
echo "${#databases[@]} databases accept connections."

IFS=, read -r -a checks <<<"${CHECK_DATABASES:-forgejo}"
for db in "${checks[@]}"; do
  if ! printf '%s\n' "${databases[@]}" | grep -qx "$db"; then echo "database $db: missing"; failed=1; continue; fi
  if docker exec "$name" pg_amcheck -h /tmp -U postgres --install-missing --heapallindexed --database "$db" >/dev/null; then
    echo "database $db: pg_amcheck found no corruption"
  else echo "database $db: pg_amcheck FAILED"; failed=1; fi
  if docker exec "$name" pg_dump -h /tmp -U postgres -d "$db" -f /dev/null; then
    echo "database $db: every table read in full"
  else echo "database $db: pg_dump FAILED"; failed=1; fi
done

if printf '%s\n' "${databases[@]}" | grep -qx forgejo; then
  repos="$(sql -d forgejo -c "select count(*) from repository r join \"user\" u on u.id = r.owner_id where u.lower_name = 'homelab'")"
  echo "forgejo: $repos repositories in homelab, $(sql -d forgejo -c 'select count(*) from "user"') users, $(sql -d forgejo -c 'select count(*) from package') packages"
  if [ -n "${EXPECT_REPOSITORIES:-}" ] && [ "$repos" != "$EXPECT_REPOSITORIES" ]; then
    echo "forgejo: expected $EXPECT_REPOSITORIES repositories in homelab"; failed=1
  fi
fi
docker stop -t 60 "$name" >/dev/null
[ "$failed" = 0 ] || die 'the restored cluster failed a check.'
echo 'Database restore verified.'
