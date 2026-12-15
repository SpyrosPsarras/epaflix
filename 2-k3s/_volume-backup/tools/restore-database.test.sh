#!/usr/bin/env bash
# restore-database.sh restores a real barman-cloud base backup with only the WAL it needs, and fails without it.
# Builds a small PostgreSQL cluster in the pinned image, backs it up to a local Silo with the pinned barman
# tools, copies only what restore-from-drive.sh downloads, and restores that. Needs docker and SILO: the path
# to the silo binary from the pinned image.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo_root="$(cd "$here/../../.." && pwd)"
helper="$here/../restore-database.sh"
postgres_image="$(sed -n 's/^ *imageName: *//p' "$repo_root/2-k3s/06.postgres/cluster/postgres-cluster.yaml" | head -n 1)"
plugin="$(grep -o 'plugin-barman-cloud/releases/download/v[0-9.]*' "$repo_root/2-k3s/06.postgres/operator-kustomization/kustomization.yaml" | head -n 1)"
barman_image="ghcr.io/cloudnative-pg/plugin-barman-cloud-sidecar:${plugin##*/}"
fail() { echo "FAIL: $*" >&2; exit 1; }
: "${SILO:?path to the silo binary}"

w="$(mktemp -d)"; pid=""
export S3_CREDENTIALS="$w/tool/s3-credentials"
# $w is 0700 and the runner's: containers that mount all of it run as root. The others mount single subdirectories.
as_root() { docker run --rm --user 0 --entrypoint bash -v "$w:/w" "$postgres_image" -ec "$1"; }
cleanup() {
  [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
  docker rm -f pg-src >/dev/null 2>&1 || true
  as_root 'rm -rf /w/*' >/dev/null 2>&1 || true
  rm -rf "$w"
}
trap cleanup EXIT

user="drill$RANDOM"; key="$(head -c 24 /dev/urandom | base64 | tr -d '/+=')"
mkdir -p "$w/full" "$w/partial" "$w/home"
as_root 'mkdir -p /w/src /w/run /w/tool /w/restored /w/restored2 && chown 26:26 /w/src /w/run /w/tool /w/restored /w/restored2
         chmod 0700 /w/src && chmod 0755 /w/tool /w/restored /w/restored2'
printf '[default]\naws_access_key_id = %s\naws_secret_access_key = %s\n' "$user" "$key" |
  docker run --rm -i --user 0 --entrypoint bash -v "$w:/w" "$postgres_image" -ec \
    'cat >/w/tool/s3-credentials; chown 26:26 /w/tool/s3-credentials; chmod 0400 /w/tool/s3-credentials'

serve() { # data dir, port
  HOME="$w/home" MINIO_ROOT_USER="$user" MINIO_ROOT_PASSWORD="$key" "$SILO" server "$1" --address "127.0.0.1:$2" \
    --console-address "127.0.0.1:$(($2 + 1))" >"$w/silo.log" 2>&1 &
  pid=$!
  for _ in $(seq 120); do curl -fs "http://127.0.0.1:$2/minio/health/ready" >/dev/null && return 0; sleep 0.5; done
  fail "silo did not start: $(tail -n 3 "$w/silo.log")"
}
stop() { kill "$pid"; wait "$pid" 2>/dev/null || true; pid=""; }
make_bucket() { # port, bucket: one signed S3 PUT
  python3 - "$1" "$2" "$user" "$key" <<'PY'
import datetime, hashlib, hmac, sys, urllib.request
port, bucket, ak, sk = sys.argv[1:]
now = datetime.datetime.now(datetime.timezone.utc); amz = now.strftime('%Y%m%dT%H%M%SZ'); day = amz[:8]
host = f'127.0.0.1:{port}'; empty = hashlib.sha256(b'').hexdigest(); scope = f'{day}/us-east-1/s3/aws4_request'
canon = f'PUT\n/{bucket}\n\nhost:{host}\nx-amz-content-sha256:{empty}\nx-amz-date:{amz}\n\nhost;x-amz-content-sha256;x-amz-date\n{empty}'
k = ('AWS4' + sk).encode()
for part in (day, 'us-east-1', 's3', 'aws4_request'):
    k = hmac.new(k, part.encode(), hashlib.sha256).digest()
sig = hmac.new(k, f'AWS4-HMAC-SHA256\n{amz}\n{scope}\n{hashlib.sha256(canon.encode()).hexdigest()}'.encode(), hashlib.sha256).hexdigest()
auth = f'AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature={sig}'
urllib.request.urlopen(urllib.request.Request(f'http://{host}/{bucket}', method='PUT',
                       headers={'Authorization': auth, 'x-amz-date': amz, 'x-amz-content-sha256': empty}))
PY
}
barman() { # tool, arguments: runs beside the source cluster, sharing its data directory and socket
  local tool=$1; shift
  docker run --rm --network host --user 26:26 --entrypoint "/venv/bin/$tool" -e HOME=/tmp \
    -e AWS_SHARED_CREDENTIALS_FILE=/tool/s3-credentials -v "$w/tool:/tool" -v "$w/src:/pgdata" -v "$w/run:/run/pg" \
    "$barman_image" --endpoint-url http://127.0.0.1:29800 "$@"
}

# A source cluster with a Forgejo-shaped database: 14 repositories owned by homelab.
serve "$w/full" 29800
make_bucket 29800 postgres-backups
docker run -d --name pg-src --user 26:26 -v "$w/src:/pgdata" -v "$w/run:/run/pg" --entrypoint bash "$postgres_image" -ec \
  'initdb -D /pgdata -U postgres -A trust >/dev/null
   exec postgres -D /pgdata -c listen_addresses= -c unix_socket_directories=/run/pg -c wal_level=replica \
     -c archive_mode=on -c archive_command=/bin/true' >/dev/null
for _ in $(seq 60); do docker exec pg-src pg_isready -q -h /run/pg && break; sleep 1; done
psql() { docker exec -i pg-src psql -h /run/pg -U postgres -X -q -v ON_ERROR_STOP=1 "$@"; }
psql -c 'create database forgejo'
psql -d forgejo <<'SQL'
create table "user" (id int primary key, lower_name text not null, type int not null);
create table repository (id int primary key, owner_id int not null references "user", lower_name text not null);
create index on repository (owner_id);
create table package (id int primary key);
insert into "user" values (1, 'homelab', 1), (2, 'someone', 0);
insert into repository select n, 1, 'repo-' || n from generate_series(1, 14) n;
insert into repository values (15, 2, 'elsewhere');
SQL

barman barman-cloud-backup --immediate-checkpoint --host /run/pg --user postgres -z s3://postgres-backups test-server
psql -c 'select pg_switch_wal()' >/dev/null
for f in $(docker exec pg-src ls /pgdata/pg_wal | grep -E '^[0-9A-F]{24}$'); do
  barman barman-cloud-wal-archive -z s3://postgres-backups test-server "/pgdata/pg_wal/$f"
done
docker rm -f pg-src >/dev/null
stop

# What restore-from-drive.sh downloads: bucket metadata and the base backup, then only the WAL it needs.
backup="$(ls "$w/full/postgres-backups/test-server/base")"
[[ $backup =~ ^[0-9]{8}T[0-9]{6}$ ]] || fail "expected one base backup, found: $backup"
cp -a "$w/full/.minio.sys" "$w/partial/"
mkdir -p "$w/partial/postgres-backups/test-server/base"
cp -a "$w/full/postgres-backups/test-server/base/$backup" "$w/partial/postgres-backups/test-server/base/"
serve "$w/partial" 29810
mapfile -t segments < <(bash "$helper" walrange http://127.0.0.1:29810 test-server "$backup")
stop
[ "${#segments[@]}" -ge 1 ] || fail 'walrange printed no segments'
for s in "${segments[@]}"; do
  src="$(find "$w/full/postgres-backups/test-server/wals" -maxdepth 2 -name "$s*" -print -quit)"
  [ -n "$src" ] || fail "segment $s was not archived"
  rel="${src#"$w/full/"}"; mkdir -p "$w/partial/$(dirname "$rel")"; cp -a "$src" "$w/partial/$rel"
done
echo "ok  walrange names ${#segments[@]} segment(s): ${segments[0]}..${segments[-1]}"

serve "$w/partial" 29810
out="$(EXPECT_REPOSITORIES=14 bash "$helper" restore http://127.0.0.1:29810 test-server "$backup" "$w/tool" "$w/restored" 2>&1)" ||
  fail "restore failed: $(tail -n 15 <<<"$out")"
grep -q '^forgejo: 14 repositories in homelab' <<<"$out" || fail "unexpected counts: $out"
grep -q 'pg_amcheck found no corruption' <<<"$out" || fail "no amcheck result: $out"
grep -q 'Database restore verified.' <<<"$out" || fail "$out"
echo 'ok  base backup plus its WAL restores, recovers to a consistent point, and every check passes'

set +e
EXPECT_REPOSITORIES=13 bash "$helper" restore http://127.0.0.1:29810 test-server "$backup" "$w/tool" "$w/restored2" >"$w/wrong.log" 2>&1; rc=$?
set -e
[ "$rc" != 0 ] && grep -q 'expected 13 repositories' "$w/wrong.log" || fail "a wrong repository count passed: $(tail -n 5 "$w/wrong.log")"
echo 'ok  a wrong repository count fails the drill'
stop

# Without the last segment the backup never becomes consistent: the drill must fail, not hang.
last="${segments[-1]}"
find "$w/partial/postgres-backups/test-server/wals" -maxdepth 2 -name "$last*" -exec rm -rf {} +
as_root 'mkdir -p /w/restored3 && chown 26:26 /w/restored3 && chmod 0755 /w/restored3'
serve "$w/partial" 29810
set +e
timeout 900 bash "$helper" restore http://127.0.0.1:29810 test-server "$backup" "$w/tool" "$w/restored3" >"$w/missing.log" 2>&1; rc=$?
set -e
stop
[ "$rc" != 0 ] && [ "$rc" != 124 ] || fail "a restore without $last should fail promptly, exit $rc: $(tail -n 5 "$w/missing.log")"
echo 'ok  a missing WAL segment fails the drill'
