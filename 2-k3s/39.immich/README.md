# Immich

Photos and videos for the owner and friends at https://immich.epaflix.com. Design: [docs/superpowers/specs/2026-11-27-immich-design.md](../../docs/superpowers/specs/2026-11-27-immich-design.md).

The official chart `oci://ghcr.io/immich-app/immich-charts/immich` runs the server, machine learning and Valkey. Each person has a private library. `server.publicUsers` is off, so users cannot list each other. Share links and shared albums still work when someone creates one.

## Login

Login goes only through Authentik OpenID, provider and application `immich` in the encrypted blueprint. Members of "Servarr users" and "authentik Admins" can log in, and Immich creates the account on first login. Scope `immich` sends `immich_role`: `admin` for "authentik Admins", `user` for everyone else. Immich applies it on every login. Password login and passkeys are off, so no one can log in around Authentik. There is no forward auth in front of Immich: the phone app and share links could not pass it.

Phone app: server URL `https://immich.epaflix.com`, then "Login with Authentik".

A fresh install with no users shows Immich's "Admin Registration" page to anyone, even with password login off, and `/api/auth/admin-sign-up` accepts the first caller as admin. Right after a fresh install, register there yourself with the exact email of your Authentik account and a random password you do not keep. Your first Authentik login then links to that account by email, and `immich_role: admin` keeps it admin. Afterwards the endpoint answers 400 "Admin setup is not available". Done on 2026-11-27.

To add a friend, add them to "Servarr users" in Authentik. To remove one, take them out of the group, then delete their user in Immich Administration. Immich keeps their photos until the user is deleted.

## Configuration

Immich reads its settings from Secret `immich-config` (key `immich-config.yaml`, in `secrets.enc.yaml`). With a config file, the web settings page is read-only: change settings there, not in the UI. Notable values:

- `oauth.defaultStorageQuota: null` is no quota. `0` would mean 0 GiB.
- `storageTemplate.enabled: false`: originals stay in `upload/<user id>/` and never move. Moves would leave extra copies in the Drive sync.
- `backup.database.enabled: false`: Immich's own dumps need superuser. `postgres-cluster` backups cover the database.

The OpenID client id and secret exist only in that Secret and in the Authentik blueprint. Change them in both in the same commit.

## Uploads over 100 MB

Public `*.epaflix.com` goes through Cloudflare, which refuses request bodies over 100 MB. Immich uploads a file in one request, so longer videos only finish on home Wi-Fi, where Pi-hole sends `immich.epaflix.com` to Traefik on `192.168.10.101`. The phone app keeps them queued until then. Keep "upload videos over cellular" off in the app. Resumable upload is Immich PR #22385; drop this section once it and app support ship.

## Storage

- Library: NFS `192.168.10.200:/mnt/pithari/immich`, PV `immich-library-pithari`, mounted at `/data`. The share maps every client to TrueNAS user `immich` 1001:1001, and the pods run as 1001.
- Dataset `pithari/immich` is encrypted with a key stored on TrueNAS. A copy of the key belongs in the vault (owner step). It is in the daily recursive `pithari` snapshots (30 days).
- Machine learning model cache: PVC `immich-ml-cache` on `truenas-iscsi`.

## Database

`immich` in `postgres-cluster`, role `immich` without superuser. The `Database` object creates `vector`, `vchord`, `cube` and `earthdistance`. After a VectorChord update (Renovate never auto-merges it), run as `postgres` in database `immich`:

```sql
ALTER EXTENSION vchord UPDATE;
REINDEX INDEX face_index;
REINDEX INDEX clip_index;
```

## Machine learning

Runs on `k3s-worker-64` with one time-slice of the RTX 2070 SUPER, shared with llama-server and Jellyfin. GPU memory is not split, and llama-server holds about 7.5 GiB of the 8 GiB while it answers and for 5 idle minutes after, then unloads the model. Kubernetes restarts a crashed machine learning pod. Smart search and face detection jobs that failed meanwhile stay failed: queue them again with Missing in Administration, Jobs. The nightly job only retries missing thumbnails and face clustering. If `ImmichMachineLearningDown` or out-of-memory errors repeat, move Immich machine learning to CPU (remove the GPU settings and use the image tag without `-cuda`).

## Offsite copy

TrueNAS cloud sync task `immich photos to Google Drive (encrypted)` copies `upload/` and `profile/` from `/mnt/pithari/immich` to Google Drive `/epaflix-offsite/immich` every day at 03:00. It uses COPY mode, so deletes in Immich never reach Drive, and Drive grows with everything ever uploaded. Encryption uses the same password and salt as task 1, so the existing offsite encryption credentials in the vault read both. TrueNAS's own alerts report a failed run.

Restore one user's originals: create a TrueNAS cloud sync PULL task from the same folder with the same encryption settings into an empty dataset, then upload the files to Immich again.

## Upgrades

Renovate groups the chart with the server and machine learning images and never auto-merges them. Read the release notes, then merge. Phone apps must run the same major and minor as the server.

Chart 0.14.0 is made for Immich v4 and runs the pinned v3.4.2 images here. It replaced `IMMICH_MACHINE_LEARNING_URL` with v4's `IMMICH_CONFIG_MACHINE_LEARNING_URLS`. v3.4.2 reads only the old name, so it falls back to its default `http://immich-machine-learning:3003`, the same address. Read the [v4 migration notes](https://immich.app/blog/v4-migration) before the v4 upgrade.
