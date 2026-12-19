#!/usr/bin/env bash
# Builds artifacts/recovery-kit.age: everything needed to restore the volume backups from Google Drive
# after losing the homelab, encrypted with a passphrase age asks for on the terminal.
# Run on the laptop with the Bitwarden CLI unlocked. Item names come from the environment, never the repo.
# Spec: docs/superpowers/specs/2026-12-06-volume-backups-design.md ("Recovery kit").
set +x
set -euo pipefail

for var in KIT_BACKUP_ITEM KIT_DRIVE_ITEM KIT_SILO_ITEM; do
  if [ -z "${!var:-}" ]; then
    echo "Set $var to the vault item name (backup login, Drive sync encryption, Silo root login; KIT_OAUTH_ITEM for a Google OAuth client is optional)." >&2
    exit 2
  fi
done
cd "$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
KEY_FILE="${KEY_FILE:-$HOME/.config/sops/age/k3s-cluster.txt}"
out="${KIT_OUT:-artifacts/recovery-kit.age}"
grep -q 'AGE-SECRET-KEY-1' "$KEY_FILE" || { echo "$KEY_FILE does not hold the SOPS age key." >&2; exit 2; }
command -v age >/dev/null && command -v bw >/dev/null || { echo 'age and bw are required.' >&2; exit 2; }
# Check before the pipeline: age prompts for the passphrase while bw runs, so a locked vault would waste both prompts.
bw_status="$(bw --nointeraction status 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status", ""))' 2>/dev/null || true)"
if [ "$bw_status" != unlocked ]; then
  echo "The Bitwarden CLI is ${bw_status:-not reachable}. Run 'bw unlock', export BW_SESSION, then run this again." >&2
  exit 2
fi
runtime="${XDG_RUNTIME_DIR:-}"
if [ -z "$runtime" ] || { [ "${KIT_ALLOW_NON_TMPFS:-0}" != 1 ] && [ "$(findmnt -no FSTYPE -T "$runtime")" != tmpfs ]; }; then
  echo 'XDG_RUNTIME_DIR must be a tmpfs.' >&2
  exit 2
fi
private="$(mktemp -d "$runtime/recovery-kit.XXXXXX")"
trap 'rm -rf -- "$private"' EXIT
mkdir -p "$(dirname "$out")"

build() {
  KIT_HASH_FILE="$private/sha256" python3 - <<'PY'
import hashlib, json, os, subprocess, sys
import yaml

def item(var):
    name = os.environ[var]
    items = json.loads(subprocess.run(["bw", "--nointeraction", "list", "items", "--search", name], stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, check=True, timeout=30).stdout)
    matches = [i for i in items if i.get("name") == name and i.get("type") == 1]
    if len(matches) != 1:
        sys.exit(f"expected one login named by {var}")
    return matches[0]

def field(i, name):
    values = [f["value"] for f in i.get("fields") or [] if f.get("name") == name]
    if len(values) != 1 or not values[0]:
        sys.exit(f"missing field {name}")
    return values[0]

backup, drive, silo = (item(v) for v in ("KIT_BACKUP_ITEM", "KIT_DRIVE_ITEM", "KIT_SILO_ITEM"))
kit = {
    "restic_password": field(backup, "restic-password"),
    "minio_access_key": backup["login"]["username"],
    "minio_secret_key": backup["login"]["password"],
    "drive_sync_password": drive["login"]["password"],
    "drive_sync_salt": field(drive, "salt"),
    "silo_root_user": silo["login"]["username"],
    "silo_root_password": silo["login"]["password"],
    "sops_age_key": open(os.path.expanduser(os.environ["KEY_FILE"])).read(),
}
if os.environ.get("KIT_OAUTH_ITEM"):
    oauth = item("KIT_OAUTH_ITEM")
    kit["drive_client_id"], kit["drive_client_secret"] = oauth["login"]["username"], oauth["login"]["password"]
if not all(kit.values()):
    sys.exit("an item is missing a value")
text = yaml.safe_dump(kit, sort_keys=True)
with open(os.environ["KIT_HASH_FILE"], "w") as f:
    f.write(hashlib.sha256(text.encode()).hexdigest())
sys.stdout.write(text)
PY
}

export KEY_FILE
if ! build | age -p -o "$out"; then
  rm -f -- "$out"
  echo 'Building the kit failed; nothing was written.' >&2
  exit 1
fi
echo 'Decrypt once to verify (age asks for the passphrase again):' >&2
if [ "$(age -d "$out" | sha256sum | cut -d' ' -f1)" != "$(cat "$private/sha256")" ]; then
  rm -f -- "$out"
  echo 'Verification failed; the kit was deleted.' >&2
  exit 1
fi
cat <<EOF
Wrote $out. Upload it to Google Drive, keep the passphrase off every device, then delete the local file.
Restore steps: 2-k3s/_volume-backup/README.md ("Recovery after losing the homelab").
Rebuild the kit after every SOPS age key rotation or credential change.
EOF
