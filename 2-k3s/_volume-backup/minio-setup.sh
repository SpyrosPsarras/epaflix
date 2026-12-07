#!/usr/bin/env bash
set +x
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fytorium="$here/../25.fytorium"
mc_image='fytorium-mc:RELEASE.2025-04-16T18-13-26Z'
bucket='volume-backups'

policy() {
  cat <<'JSON'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListMultipartUploadParts", "s3:AbortMultipartUpload"],
      "Resource": ["arn:aws:s3:::volume-backups/*"]
    },
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
      "Resource": ["arn:aws:s3:::volume-backups"]
    }
  ]
}
JSON
}

case "${1:-}" in
  --print-policy) policy; exit 0 ;;
  '') ;;
  *) echo 'Usage: minio-setup.sh [--print-policy]' >&2; exit 2 ;;
esac

for var in MINIO_ADMIN_ITEM VOLUME_BACKUP_ITEM; do
  if [ -z "${!var:-}" ]; then
    echo "Set $var to the vault item name; names stay out of the repo." >&2
    exit 2
  fi
done

runtime="${XDG_RUNTIME_DIR:-}"
if [ -z "$runtime" ] || [ "$(findmnt -no FSTYPE -T "$runtime" 2>/dev/null)" != tmpfs ]; then
  echo 'XDG_RUNTIME_DIR must be a tmpfs; credentials never touch disk.' >&2
  exit 2
fi
secret_dir="$(mktemp -d "$runtime/volume-backup-setup.XXXXXX")"
chmod 700 "$secret_dir"
trap 'rm -rf -- "$secret_dir"' EXIT

fail() {
  echo 'MinIO setup failed; check LAN access, bw unlock and Docker. Provider output withheld.' >&2
  exit 1
}

# Reads both logins inside python, writes the mc config and the new user's keys to the tmpfs, prints only the access key ID.
access_key="$(SECRET_DIR="$secret_dir" python3 - <<'PY'
import json, os, subprocess, sys
from urllib.parse import urlsplit

def login(name):
    items = json.loads(subprocess.run(["bw", "--nointeraction", "list", "items", "--search", name],
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=30).stdout)
    matches = [i for i in items if i.get("name") == name and i.get("type") == 1]
    if len(matches) != 1:
        sys.exit(1)
    user, password = matches[0]["login"]["username"], matches[0]["login"]["password"]
    if not user or not password:
        sys.exit(1)
    return user, password

url = os.environ.get("VOLUME_BACKUP_MINIO_URL", "https://minio.epaflix.com")
if urlsplit(url).scheme not in ("http", "https") or "@" in url:
    sys.exit(1)
admin_user, admin_password = login(os.environ["MINIO_ADMIN_ITEM"])
app_user, app_password = login(os.environ["VOLUME_BACKUP_ITEM"])
secret_dir = os.environ["SECRET_DIR"]
old = os.umask(0o077)
with open(os.path.join(secret_dir, "config.json"), "w") as f:
    json.dump({"version": "10", "aliases": {"vb": {"url": url, "accessKey": admin_user, "secretKey": admin_password,
                                                   "api": "s3v4", "path": "auto"}}}, f)
with open(os.path.join(secret_dir, "keys"), "w") as f:
    f.write(app_user + "\n" + app_password + "\n")
os.umask(old)
print(app_user)
PY
)" || fail

mc() {
  docker run --rm -i -v "$secret_dir/config.json:/root/.mc/config.json:ro" "$mc_image" "$@" 2>/dev/null
}

if ! docker image inspect "$mc_image" >/dev/null 2>&1; then
  docker build -q -t "$mc_image" -f "$fytorium/mc.Dockerfile" "$fytorium" >/dev/null || fail
fi

mc mb --ignore-existing "vb/$bucket" >/dev/null || fail
mc anonymous set none "vb/$bucket" >/dev/null || fail
policy | mc admin policy create vb volume-backups-rw /dev/stdin >/dev/null || fail
mc admin user add vb <"$secret_dir/keys" >/dev/null || fail
attached="$(mc --json admin user info vb "$access_key" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("policyName", ""))')" || fail
case ",$attached," in
  *,volume-backups-rw,*) ;;
  *) mc admin policy attach vb volume-backups-rw --user "$access_key" >/dev/null || fail ;;
esac
policy_info="$(mc admin policy info vb volume-backups-rw)" || fail
version_info="$(mc version info "vb/$bucket")" || fail
printf '%s\n%s\n' "$policy_info" "$version_info"
echo 'MinIO ready: bucket volume-backups (unversioned, private), user attached to volume-backups-rw.'
