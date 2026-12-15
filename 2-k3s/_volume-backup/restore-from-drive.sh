#!/usr/bin/env bash
# Restore one volume's restic repository from the Google Drive copy of MinIO, without the homelab.
# Usage: restore-from-drive.sh [--keep] [--new-client] <kit.age> <namespace>/<pvc> <scratch-dir> [snapshot-id]
# Needs: age, rclone, docker, jq, python3 (PyYAML), sudo (tmpfs mount, ext4 journal check), findmnt, lsblk.
# Without --keep (drill mode) everything is deleted afterwards. With --keep a verified restore stays in a 0700 wrapper.
# Spec: docs/superpowers/specs/2026-12-06-volume-backups-design.md ("From Drive").
set +x
set -euo pipefail

keep=0 new_client=0
while [ "${1:-}" = --keep ] || [ "${1:-}" = --new-client ]; do
  [ "$1" = --keep ] && keep=1 || new_client=1
  shift
done
[ $# -ge 3 ] && [ $# -le 4 ] || { sed -n '3p' "$0" >&2; exit 2; }
kit=$1 target_repo=$2 scratch=$3 snapshot=${4:-}
here="$(cd "$(dirname "$0")" && pwd)"
repo_root="$(cd "$here/../.." && pwd)"
silo_image="$(sed -n 's/^ *image: *//p' "$repo_root/0-truenas/custom-apps/silo/docker-compose.yaml" | head -n 1)"
restic_image="$(python3 -c 'import sys, yaml; k = yaml.safe_load(open(sys.argv[1])); print(next("restic/restic:" + i["newTag"] for i in k["images"] if i["name"] == "restic/restic"))' "$repo_root/2-k3s/40.homelable/kustomization.yaml")"
port=19000
name="vb-restore-$$"
[[ $target_repo =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?/[a-z0-9]([-.a-z0-9]*[a-z0-9])?$ ]] || { echo 'Second argument is <namespace>/<pvc>.' >&2; exit 2; }

die() { echo "ERROR: $*" >&2; exit 1; }

# Every backing path of a block device must pass through a crypt layer.
crypt_everywhere() {
  lsblk -s -J -o NAME,TYPE "$1" | python3 -c '
import json, sys
def ok(n):
    if n["type"] == "crypt":
        return True
    kids = n.get("children") or []
    return bool(kids) and all(ok(k) for k in kids)
devs = json.load(sys.stdin)["blockdevices"]
sys.exit(0 if devs and all(ok(d) for d in devs) else 1)'
}

# The block devices holding the filesystem of a path; refuses layouts it cannot verify.
fs_devices() {
  local path=$1 fstype uuid dev
  fstype="$(findmnt -no FSTYPE -T "$path")"
  case "$fstype" in
    btrfs)
      uuid="$(findmnt -no UUID -T "$path")"
      [ -n "$uuid" ] && [ -d "/sys/fs/btrfs/$uuid/devices" ] || return 1
      for d in "/sys/fs/btrfs/$uuid/devices/"*; do echo "/dev/$(basename "$(readlink -f "$d")")"; done ;;
    ext4)
      dev="$(findmnt --nofsroot -no SOURCE -T "$path")"
      sudo dumpe2fs -h "$dev" 2>/dev/null | grep -q '^Journal device' && return 1
      echo "$dev" ;;
    xfs)
      xfs_info "$path" | grep -q 'log *=internal' || return 1
      findmnt --nofsroot -no SOURCE -T "$path" ;;
    *) return 1 ;;
  esac
}

encrypted_path() {
  local devs
  devs="$(fs_devices "$1")" && [ -n "$devs" ] || return 1
  while read -r d; do crypt_everywhere "$d" || return 1; done <<<"$devs"
}

check_swap() {
  local dev type n
  while read -r dev type _; do
    [ "$dev" = Filename ] && continue
    case "$dev" in
      /dev/zram*)
        n="/sys/block/$(basename "$dev")/backing_dev"
        if [ -e "$n" ]; then [ "$(cat "$n")" = none ] || return 1; fi ;;
      *)
        if [ "$type" = file ]; then encrypted_path "$dev" || return 1; else crypt_everywhere "$dev" || return 1; fi ;;
    esac
  done </proc/swaps
}

check_swap || die 'swap that is not zram (without backing_dev) or fully encrypted is active; run swapoff first.'
mkdir -p "$scratch"
encrypted_path "$scratch" || die "$scratch is not on a fully encrypted single-layout filesystem; the Drive copy holds plaintext S3 keys."

secret_dir="$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/vb-secrets.XXXXXX")"
sudo mount -t tmpfs -o "noswap,mode=0700,uid=$(id -u),gid=$(id -g),size=64m" tmpfs "$secret_dir"
run_dir="$(mktemp -d "$scratch/run.XXXXXX")"
wrapper="$(mktemp -d "$scratch/restore.XXXXXX")"
chmod 700 "$run_dir" "$wrapper"
restore_dir="$wrapper/data"
mkdir "$restore_dir"
ok=0

cleanup() {
  rc=$?
  set +e
  docker rm -f "$name" "$name-probe" >/dev/null 2>&1
  docker run --rm -v "$run_dir:/w" --entrypoint sh "$restic_image" -c 'rm -rf /w/* /w/.[!.]*' >/dev/null 2>&1
  rm -rf -- "$run_dir"
  if [ "$keep" != 1 ] || [ "$ok" != 1 ]; then
    docker run --rm -v "$wrapper:/w" --entrypoint rm "$restic_image" -rf /w/data >/dev/null 2>&1
    rm -rf -- "$wrapper"
  fi
  sudo umount "$secret_dir" && rmdir "$secret_dir"
  left=""
  for p in "$run_dir" "$secret_dir"; do [ -e "$p" ] && left="$left $p"; done
  if [ "$keep" != 1 ] || [ "$ok" != 1 ]; then [ -e "$wrapper" ] && left="$left $wrapper"; fi
  if [ -n "$left" ]; then echo "ERROR: cleanup left:$left" >&2; rc=1; fi
  exit "$rc"
}
trap cleanup EXIT

echo 'Decrypting the kit (age asks for the passphrase):'
age -d "$kit" >"$secret_dir/kit.yaml"
if [ "$new_client" = 1 ]; then
  read -r -s -p 'Replacement Google OAuth client ID: ' cid; echo
  read -r -s -p 'Replacement Google OAuth client secret: ' csec; echo
  printf '%s\n%s\n' "$cid" "$csec" >"$secret_dir/client"
  unset cid csec
fi
SECRET_DIR="$secret_dir" python3 - <<'PY'
import os, subprocess, yaml
d = os.environ["SECRET_DIR"]
k = yaml.safe_load(open(os.path.join(d, "kit.yaml")))
cid, csec = k.get("drive_client_id"), k.get("drive_client_secret")
if os.path.exists(os.path.join(d, "client")):
    cid, csec = open(os.path.join(d, "client")).read().split("\n")[:2]
if not cid or not csec:
    raise SystemExit("The kit has no Google OAuth client; rerun with --new-client.")
def obscure(value):
    return subprocess.run(["rclone", "obscure", "-"], input=value, capture_output=True, text=True, check=True).stdout.strip()
def write(name, text):
    with open(os.path.join(d, name), "w") as f:
        f.write(text)
write("rclone.conf", "\n".join([
    "[drive]", "type = drive", f"client_id = {cid}", f"client_secret = {csec}", "scope = drive.readonly", "",
    "[crypt]", "type = crypt", "remote = drive:/epaflix-offsite/minio", "filename_encryption = standard",
    "directory_name_encryption = true", f"password = {obscure(k['drive_sync_password'])}",
    f"password2 = {obscure(k['drive_sync_salt'])}", ""]))
write("restic-password", k["restic_password"])
write("aws", f"[default]\naws_access_key_id = {k['minio_access_key']}\naws_secret_access_key = {k['minio_secret_key']}\n")
write("silo-user", k["silo_root_user"])
write("silo-password", k["silo_root_password"])
PY
rm -f "$secret_dir/kit.yaml" "$secret_dir/client"

conf=(--config "$secret_dir/rclone.conf")
echo 'Google login (local browser only):'
timeout 600 rclone --auto-confirm "${conf[@]}" config reconnect drive: </dev/null || die 'Google login failed; rerun with --new-client if Google deleted the OAuth client.'

# Only this volume's repository: Silo serves one repository copied out of the bucket, and the rest stays in Drive.
need=0
for p in .minio.sys "volume-backups/$target_repo"; do
  bytes="$(rclone "${conf[@]}" size --json "crypt:$p" | jq -r .bytes)"
  need=$((need + bytes))
done
avail=$(( $(df -P -k "$scratch" | awk 'NR == 2 {print $4}') * 1024 ))
[ "$avail" -gt $((need + need / 10)) ] || die "not enough space in $scratch for the $need-byte download."
rclone "${conf[@]}" copy crypt:.minio.sys "$run_dir/.minio.sys"
[ "$(rclone "${conf[@]}" size --json "crypt:volume-backups/$target_repo" | jq -r .count)" -gt 0 ] || die "Drive has no repository for $target_repo."
rclone "${conf[@]}" copy "crypt:volume-backups/$target_repo" "$run_dir/volume-backups/$target_repo"

docker run -d --name "$name" --user "$(id -u):$(id -g)" -p "127.0.0.1:$port:9000" \
  -v "$run_dir:/data1" -v "$secret_dir/silo-user:/run/silo-user:ro" -v "$secret_dir/silo-password:/run/silo-password:ro" \
  -e MINIO_ROOT_USER_FILE=/run/silo-user -e MINIO_ROOT_PASSWORD_FILE=/run/silo-password \
  "$silo_image" server /data1 >/dev/null

export RESTIC_REPOSITORY="s3:http://127.0.0.1:$port/volume-backups/$target_repo"
restic() {
  docker run --rm --network host -e RESTIC_REPOSITORY -e RESTIC_PASSWORD_FILE=/s/restic-password \
    -e AWS_SHARED_CREDENTIALS_FILE=/s/aws -v "$secret_dir:/s:ro" -v "$restore_dir:/restore" \
    "$restic_image" --no-lock --no-cache "$@"
}
# One bounded probe; restic's own backoff waits for Silo inside it.
if ! timeout 120 docker run --rm --name "$name-probe" --network host -e RESTIC_REPOSITORY -e RESTIC_PASSWORD_FILE=/s/restic-password \
    -e AWS_SHARED_CREDENTIALS_FILE=/s/aws -v "$secret_dir:/s:ro" "$restic_image" --no-lock --no-cache cat config >/dev/null; then
  docker rm -f "$name-probe" >/dev/null 2>&1
  die 'the local Silo did not answer with the repository within 2 minutes.'
fi

if [ -z "$snapshot" ]; then
  restic snapshots --tag verified --json | jq -r '.[] | "\(.short_id)  \(.time)"'
  read -r -p 'Snapshot ID to restore: ' snapshot
fi
restic snapshots --json "$snapshot" | jq -e '.[0].tags | index("verified")' >/dev/null || die "snapshot $snapshot is not tagged verified."
size="$(restic stats --mode restore-size --json "$snapshot" | jq -r .total_size)"
avail=$(( $(df -P -k "$scratch" | awk 'NR == 2 {print $4}') * 1024 ))
[ "$avail" -gt "$size" ] || die "not enough space for the $size-byte restore."

restic restore --verify --target /restore "$snapshot:/data"
root="$(restic ls --json "$snapshot" /data | jq -c 'select(.path == "/data")' | head -n 1)"
mode="$(jq -r .permissions <<<"$root" | python3 -c '
import sys
s = sys.stdin.read().strip()
prefix, perm = s[:-9], s[-9:]
bits = sum(1 << (8 - i) for i, c in enumerate(perm) if c != "-")
bits |= (0o4000 if "u" in prefix else 0) | (0o2000 if "g" in prefix else 0) | (0o1000 if "t" in prefix else 0)
print(oct(bits)[2:])')"
docker run --rm -v "$restore_dir:/restore" --entrypoint sh "$restic_image" -c \
  "chown $(jq -r .uid <<<"$root"):$(jq -r .gid <<<"$root") /restore && chmod $mode /restore"

if restic ls "$snapshot" /work/.backup-manifest >/dev/null 2>&1; then
  restic dump "$snapshot" /work/.backup-manifest >"$secret_dir/manifest.expected"
  # Same commands as write_manifest in backup.sh, run in the same image. A row's excluded paths are not in the
  # snapshot, so they are absent here too and need no prune.
  docker run --rm -v "$restore_dir:/restore:ro" --entrypoint sh "$restic_image" -c '
    cd /restore
    stat -c "entry %F %u %g %a %N" .
    find . -mindepth 1 -xdev -path ./lost+found -prune -o ! -type s ! -type p ! -type b ! -type c -exec stat -c "entry %F %u %g %a %N" {} + | sort
    find . -xdev -path ./lost+found -prune -o -type f -exec sha256sum {} + | sort -k 2' >"$secret_dir/manifest.actual"
  diff -q "$secret_dir/manifest.expected" "$secret_dir/manifest.actual" >/dev/null || die 'restored files differ from the snapshot manifest.'
  echo 'Manifest matches: type, owner, group, mode, link target and sha256 of every entry.'
else
  echo 'Live row: restic restore --verify checked every file against the snapshot.'
fi
ok=1
if [ "$keep" = 1 ]; then echo "Verified restore kept in $restore_dir (inside 0700 $wrapper)."; else echo 'Drill passed; cleaning up.'; fi
