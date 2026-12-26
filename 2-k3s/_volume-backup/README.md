# Volume backups

Nightly restic backups of the `truenas-iscsi` app volumes to MinIO bucket `volume-backups`, one repository per volume at `volume-backups/<namespace>/<pvc>`. The TrueNAS cloud sync of `mpara-tank-lan/minio` carries them to Google Drive. Design: `docs/superpowers/specs/2026-12-06-volume-backups-design.md`.

## How it works

- `volumes.yaml` lists every backed-up volume and every exempt one. `render.py` writes `volume-backup.yaml` into each app directory: one CronJob `backup-<pvc>` per volume, stop-mode RBAC, a weekly `backup-maintenance` CronJob and NetworkPolicy `volume-backup`. Edit the table, run `python3 2-k3s/_volume-backup/render.py`, commit both. The scripts ConfigMap comes from `kustomization.yaml` here, a component each app includes, so a script edit needs no render. CI fails on drift.
- Each job mounts only its volume, read-only, as root with only `DAC_READ_SEARCH`, on the node where the app runs (podAffinity), with the app's tolerations, so it can follow the app onto the tainted GPU node. It reaches MinIO through Traefik.
- `live` rows are copied while the app runs. `stop` rows (live databases) scale the Deployment to 0 with `kubectl scale --current-replicas`, write `.backup-manifest` (type, owner, mode, link target and sha256 of every entry), back up, scale back and tag the snapshot `verified`. A failed run forgets its snapshot. Rows whose Deployment has `replicas: 0` in git run as `idle`: no affinity, no scaling.
- A row's `excludes` lists names, matched at any depth (`node_modules`, `*.tmp`), and `/paths` from the volume root (`/.npm`). restic skips them and a stop row's manifest leaves them out, so a restore lacks them and its manifest still matches. `render.py` rejects other forms.
- `backup-maintenance` runs Sundays at 08:00 UTC: `check --read-data`, then forget unverified snapshots older than 7 days, forget verified ones beyond 14 daily, 8 weekly and 12 monthly, and `prune`.
- Credentials come from Secret `volume-backup` in each namespace (SOPS, one shared MinIO key and restic password from the vault).

## Alerts

- `VolumeBackupOverdue` / `VolumeBackupFailed`: read the latest Job's log (`kubectl -n <ns> logs job/<job>`). A stop-mode job logs `resumed <deployment>`; if it does not, check the app's replicas.
- `VolumeBackupMissing`: a new `truenas-iscsi` volume has no row. Add it to `volumes.yaml` (or to `exempt` with a reason) and render.
- `VolumeBackupSuspended`: a backup CronJob has been suspended for 72 hours.
- An app left at 0 replicas by a killed job fires its own `*Down` alert. Scale it back: `kubectl -n <ns> scale deploy <name> --replicas=1`.

## Run a backup by hand

Stop-mode jobs refuse to stop their app outside their start window unless `IGNORE_START=1`:

```sh
kubectl -n <ns> create job <name> --from=cronjob/backup-<pvc> --dry-run=client -o yaml \
  | kubectl set env --local -f - IGNORE_START=1 -o yaml | kubectl -n <ns> create -f -
```

## Restore one volume

Restore into the app's own volume only with the app stopped and Argo paused, following the in-place steps in the design's Acceptance section. In short: pause `app-of-apps` and the app's Application, suspend `backup-<pvc>` and `backup-maintenance`, note a `verified` snapshot ID, scale to 0, delete every finished Job pod that mounts the claim, delete the claim (the PV stays, `Retain`), let Argo recreate it, run a root restore pod labelled `app.kubernetes.io/component: volume-backup` with the namespace Secret:

```sh
restic restore <id>:/data --target /restore
restic dump <id> /work/.backup-manifest > /tmp/manifest     # stop rows
```

Apply the root's owner and mode from `restic ls --json <id> /data`, compare with the manifest, delete the restore pod, scale up, resume automation.

## Recovery after losing the homelab

The recovery kit `recovery-kit.age` in Google Drive holds what a restore needs when nothing at home is left: the restic password, the MinIO key, the Drive sync encryption password and salt, the Google OAuth client, the Silo root login and the SOPS age key (which decrypts this repo's Secrets, including the Vaultwarden and Paperless restic passwords). Only Spyros knows its passphrase.

- Build it on the laptop from a repo checkout with `bw` unlocked and `bw sync` done: set `KIT_BACKUP_ITEM`, `KIT_DRIVE_ITEM` and `KIT_SILO_ITEM` to the vault item names (and optionally `KIT_OAUTH_ITEM` for a Google OAuth client; without it, a restore runs with `--new-client`), run `.github/hooks/make-recovery-kit.sh`, upload `artifacts/recovery-kit.age` to Google Drive and delete the local file. Rebuild it after every SOPS age key rotation or credential change.
- Restore with `2-k3s/_volume-backup/restore-from-drive.sh [--keep] [--new-client] <kit> <namespace>/<pvc> <scratch-dir> [snapshot-id]` on a Linux machine with `age`, `rclone`, `docker`, `jq`, `python3` and `sudo`. Without a snapshot ID it lists the verified snapshots and asks. It refuses unencrypted swap and scratch storage, mounts a `noswap` tmpfs for every secret, logs in to Google with the local browser only, copies `.minio.sys` and that volume's repository `volume-backups/<namespace>/<pvc>` from Drive folder `/epaflix-offsite/minio` (rclone crypt, standard file name encryption), starts the Silo image pinned in `inputs/infra/release.json` on loopback and restores with the pinned restic image. Docker pulls these public images without the machine's registry logins, so a stale login cannot block a recovery. `--keep` keeps the verified files in a `0700` folder for copying onto the recreated volume; without it everything is deleted.
- The database cluster is restored the same way with `restore-from-drive.sh [--keep] [--new-client] --database <kit> postgres-cluster-pg18 <scratch-dir> [backup-id]`. It downloads the newest CloudNativePG base backup from Drive (about 1.1 GB today) and only the WAL segments that backup needs, restores it with the pinned barman tools and starts PostgreSQL with no network, stopped at the first consistent point. Every database must accept connections, and `forgejo` is read in full with `pg_amcheck` and `pg_dump`. Set `EXPECT_REPOSITORIES` to also check how many repositories the `homelab` organisation owns. Give it a scratch filesystem of at least 10 GB; it holds every app's database. `restore-database.sh` does the restore and checks, and `tools/restore-database.test.sh` exercises both against a small cluster in CI.
- Google deletes an OAuth client that has not been used for 6 months. If the login fails, create a new Desktop-app client following rclone's "Making your own client_id" (rclone.org/drive) and rerun with `--new-client`, which asks for it with hidden input.
