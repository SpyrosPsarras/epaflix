# Immich

Photos and videos for the owner and friends at https://immich.epaflix.com. Design: [docs/superpowers/specs/2026-11-27-immich-design.md](../../docs/superpowers/specs/2026-11-27-immich-design.md).

The official chart `oci://ghcr.io/immich-app/immich-charts/immich`, from our copy with a bundled schema (see [Chart](#chart)), runs the server, machine learning and Valkey. Each person has a private library. `server.publicUsers` is off, so users cannot list each other. Share links and shared albums still work when someone creates one.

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

Renovate groups the server and machine learning images and never auto-merges them. Read the release notes, then merge. Phone apps must run the same major and minor as the server.

## Chart

The chart comes from `oci://ghcr.io/spyrospsarras/charts/immich`, a copy of the upstream chart with one change. Upstream's `values.schema.json` points `$defs.common` at the bjw-s common schema on raw.githubusercontent.com. Since Helm 4.3.3 (security fix GHSA-93vf-7wpc-3qjq), Helm refuses every external `$ref`, so the upstream chart fails `helm template`, also in Argo CD 3.6.6, which ships that Helm. The package already holds the same schema, self-contained, as `charts/common/values.schema.json`, with that URL as its `$id`. [`chart/bundle_schema.py`](chart/bundle_schema.py) copies it under `$defs.common_bundled`, so the `$ref` resolves inside the document. The render is byte-identical to the upstream chart's, and the schema still rejects invalid values. Upstream issue: [immich-app/immich-charts#428](https://github.com/immich-app/immich-charts/issues/428).

`.github/workflows/build-immich-chart.yml` builds the copy for the version in `kustomization.yaml` and publishes each version once. The `# renovate:` line above that version tracks upstream chart tags, and its PR never auto-merges. When it opens:

- If the new release has no external `$ref` (`helm pull oci://ghcr.io/immich-app/immich-charts/immich --version <new> --untar` and `grep -o '"\$ref": *"http[^"]*' immich/values.schema.json` finds nothing), drop the copy. Set `repo: oci://ghcr.io/immich-app/immich-charts` back, and delete `chart/`, the workflow, this section and the two Renovate entries for `ghcr.io/immich-app/immich-charts/immich`.
- Otherwise, run the `build-immich-chart` workflow by hand on the Renovate branch (workflow dispatch, which publishes, unlike the PR run). CI on the PR pulls the new version from our registry and fails until it exists. Then re-run the PR's checks, read the chart's release notes as for any Immich upgrade, merge, and check that Argo CD syncs `immich`.
