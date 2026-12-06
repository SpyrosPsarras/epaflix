# Volume backups (A2): restic jobs per volume, ZFS replication for photos

Status: draft 3, 2026-12-06. Replaces the Velero design (drafts 1 and 2) after a four-member council agreed unanimously on restic jobs.

## Why

The data Spyros cannot rebuild lives on pithari. Most of it has one copy:

- 32 `truenas-iscsi` volumes in homelab namespaces (zvols under `pithari/k8s/iscsi/vols`). Only Vaultwarden has a backup. pithari's daily snapshots sit on the same pool and do not count as a copy.
- Immich photos, `pithari/immich` (69 GB): live and Google Drive.
- Fytorium photos, MinIO bucket `fytorium-photos` on `mpara-tank-lan/minio`: live and Drive. The bucket is the live data.

The goal is 3-2-1 for this data: three copies, two pools, one off site. Off site is the existing TrueNAS cloud sync task 1 (`mpara-tank-lan/minio` to Google Drive, encrypted, SYNC mode, "take snapshot" on, 07:00 Europe/Oslo).

## Goals

- Every in-scope `truenas-iscsi` volume is backed up daily with restic to MinIO and reaches Drive through task 1.
- Volumes holding a live database are copied while their app is stopped.
- Immich photos get a copy on `mpara-tank-lan`; MinIO gets a copy on `pithari`.
- Missing, stale or failed backups raise an alert, and so does a volume with no backup job.
- Recovery works after losing the whole homelab: the passwords needed to open the Drive copy exist outside it.
- One in-place restore and one restore from the Drive copy succeed before this is called done.

## Non-goals

- PBS off-site copy (A1) and pdm in PBS (A3).
- local-path and gpu-local volumes (on VM disks; covered by PBS and A1).
- Replacing the Vaultwarden and Paperless backup jobs.
- Backing up Kubernetes objects or Secrets. Manifests are in git; Secrets are in git (SOPS) or recreated by their operators.

## Anti-goals

- A backup component reads, mounts or copies anything in namespaces `t3code-work`, `mcp-hub-work` or `t3code`, or mounts node paths holding their volumes.
- A secret value or a vault item name lands in this public repo, a log or chat.
- A backup changes ownership or content of an app's live files.
- A volume silently goes without a backup.

## Decisions

- **O-3, restic CronJob per volume** (council, unanimous, 2026-12-06). Velero was dropped: its node agent mounts `/var/lib/kubelet/pods` on every worker and lists every pod on its node at startup (Velero v1.18.2 `pkg/cmd/cli/nodeagent/server.go` L180-203, L556-596). That path holds every pod's kubelet-managed volumes, `pods/<uid>/volumes/<plugin>/<volume>` (Kubernetes v1.36 `pkg/kubelet/kubelet_getters.go` L160-183). The local-path PVs on this cluster are of type `local` (checked on `t3code-homelab` and `observability` PVs), and those mount under that path too. That is "node paths holding their volumes" in the rule's words.
- **D1, one MinIO key and one restic password for all jobs** (owner). The agent generates both and stores them in the vault.
- **D2, a recovery kit in Google Drive** (owner): one file encrypted with `age -p` under a passphrase only Spyros knows, built on his PC so values never reach the agent.
- **In-place restore test on `homelable`** with a few minutes of downtime (owner).

## Constraints and facts (checked 2026-12-06)

- All 32 volumes are ReadWriteOnce. Kubernetes allows several pods on the same node to mount one; a pod on another node gets a multi-attach error.
- Existing pattern: `2-k3s/26.vaultwarden/backup.yaml` (required podAffinity to the app, read-only mount, scale-to-zero capture with a resume trap in `scripts/backup.sh`) and `2-k3s/33.paperless/backup.yaml` (no API token, `check --read-data` and `forget --prune` on Sundays, fixed `--host`). NetworkPolicy `paperless-backup` allows only DNS and Traefik `8443` egress; that is how backups reach `https://minio.epaflix.com`.
- Argo Applications `servarr` and `vaultwarden` ignore `/spec/replicas` on Deployments. `discord`, `remote-pi` and `homelable` do not, and all three self-heal.
- kubelet skips ownership changes on read-only CSI mounts (`pkg/volume/csi/csi_mounter.go` L470-471). Backup pods still set no `fsGroup`.
- CronJob names are limited to 52 characters. The longest in-scope PVC names (`cpa-manager-plus-data-pithari`, `home-assistant-config-pithari`) give 36 characters.
- TrueNAS replication with property replication on sends encrypted datasets raw (zettarepl `replication/run.py` L921-925); there is no separate raw field.
- Vaultwarden runs in this cluster on `vaultwarden-data-pithari`. The vault holds the restic password, the MinIO key and the task 1 encryption password and salt. `2-k3s/26.vaultwarden/OPERATIONS.md` L73-75: whole-host recovery needs an off-host password.

## Volume survey (2026-12-06, files and owners read in the app pods)

| Namespace | PVC | Handling | Evidence |
| --- | --- | --- | --- |
| app-authentik | authentik-media-pvc-pithari | live copy | files only |
| forgejo | forgejo-data-pithari | live copy | database is Postgres |
| home-assistant | esphome-config-pithari, home-assistant-config-pithari, roborock-data-pithari | live copy | recorder is Postgres; no SQLite found |
| servarr | bazarr-config, lidarr-config, lingarr-config, prowlarr-config, radarr-config, jellyseerr-config, sonarr-config, soularr-data (all `-pithari`) | live copy | main databases are Postgres (`servarr-postgres`); `logs.db` files are logs |
| discord-media, discord-windmill | openclaw-state-pithari | stop app | `openclaw*.sqlite-wal` |
| remote-pi | cpa-manager-plus-data-pithari | stop app | `usage.sqlite-wal` |
| homelable | homelable-data-pithari | stop app | `homelab.db` |
| servarr | cleanuparr-config, navidrome-data, slskd-config, tdarr-server, qbittorrent-config (all `-pithari`) | stop app | SQLite with `-wal` or app state DBs |
| servarr | streamystats-data-pithari | stop app | embedded Postgres data directory |
| vaultwarden | vaultwarden-data-pithari | existing job | `vaultwarden-backup` |
| immich, paperless, renovate, servarr | immich-ml-cache, paperless-embed-model, paperless-llm-index, renovate-cache, jellysweep-cache-pithari, bazarr-autotranslate-logs-pithari | exempt | downloaded models, rebuildable index (`2-k3s/33.paperless/README.md` L109), caches, logs |
| holyarrs-trial | holyarrs-trial-config, holyarrs-trial-restore | exempt, reported | namespace has no manifests in git; the restore PVC is not mounted |

23 new jobs: 13 live copy, 10 stop-app (counting both openclaw volumes).

## Design

### Jobs

- A table `2-k3s/_volume-backup/volumes.yaml` lists each in-scope volume: namespace, PVC, app selector labels, Deployment name for stop-app volumes, `runAsUser`/`runAsGroup`, schedule slot. A renderer `2-k3s/_volume-backup/render.py` writes `volume-backup.yaml` into each app directory from one template. CI re-renders and fails on drift. (Call: kustomize cannot stamp one template per row, and a local Helm chart outside each app root is blocked by kustomize's load restrictor, which Argo does not relax.)
- Each job: CronJob `backup-<pvc>` in the app's namespace, `timeZone: Etc/UTC`, `concurrencyPolicy: Forbid`, `startingDeadlineSeconds: 900`, `activeDeadlineSeconds: 1800`, `backoffLimit: 0`. One pod, image `restic/restic` pinned by digest, mounting only its PVC with `persistentVolumeClaim.readOnly: true` and `readOnly: true`, an emptyDir for the restic cache, and the namespace Secret `volume-backup`. Required podAffinity to the app's pod labels, so it lands on the node where the volume is attached. No hostPath, no `fsGroup`, `readOnlyRootFilesystem`, all capabilities dropped.
- Live-copy jobs set `automountServiceAccountToken: false` and have no Role.
- Stop-app jobs follow `2-k3s/26.vaultwarden/scripts/backup.sh`: a ServiceAccount with a Role limited to `get`/`patch` on `deployments/scale` for the one named Deployment and `list` on pods; record replicas, scale to 0, wait for the app pod to be gone, run restic, scale back in an exit trap with bounded retries. The job mounts the volume at pod start while the app still runs (same node, so no multi-attach), then stops the app. If the app is already at 0 when the job starts, affinity cannot be met: the pod stays Pending and the overdue alert fires. Add `/spec/replicas` to `ignoreDifferences` with `RespectIgnoreDifferences=true` for the stop-app Deployments in `app-discord`, `app-remote-pi` and `app-homelable`.
- Restic: repository `s3:https://minio.epaflix.com/volume-backups/<namespace>/<pvc>`, `--host <namespace>`, `--tag <pvc>`. First run `restic init` if `restic cat config` fails. Daily `restic backup`. Sundays: `restic check --read-data`, then `forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune` only if the check passed (`sh -e`), as Paperless does.
- Schedules: start times between 02:00 and 04:00 UTC, spread so no more than three jobs start in the same 10 minutes and stop-app jobs never share a slot with another job in their namespace. With `activeDeadlineSeconds: 1800`, every run ends before 04:30 UTC, ahead of task 1 at 05:00 UTC in summer.
- Per namespace: Secret `volume-backup` (keys `access-key`, `secret-key`, `password`), SOPS-encrypted in the app's directory and listed in its ksops generator; NetworkPolicy `volume-backup` selecting `app.kubernetes.io/component: volume-backup` with egress to kube-dns 53 and Traefik `8443` only, plus the Kubernetes API for stop-app jobs (copy the rule from `2-k3s/26.vaultwarden/network-policy.yaml`).

### MinIO

Bucket `volume-backups`, versioning suspended, no anonymous access, one user with a policy limited to that bucket (get, put, delete, list, multipart). The agent generates the access key, secret key and restic password and stores them in the vault. Spyros runs a setup script once from a LAN PC, because the MinIO admin login is outside the agent's vault scope. The script takes vault item names from environment variables, not from the repo.

### Alerts

In `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml`, with promtool tests:

- `VolumeBackupOverdue`: for each CronJob matching `backup-.+`, no successful run in 30 hours, or never once the CronJob is 30 hours old.
- `VolumeBackupFailed`: the latest Job of each `backup-.+` CronJob failed, joined through `kube_job_owner` on `(namespace, job_name)`. Exclude `backup-.+` from the existing all-CronJob failure rule (about L1150-1177), as it already excludes `paperless-backup` and `vaultwarden-backup`.
- `VolumeBackupMissing`: `kube_persistentvolumeclaim_info{storageclass="truenas-iscsi"}` in the allowed namespaces with no matching `backup-<pvc>` CronJob (joined with `label_replace`), minus an exemption list written in the rule: the exempt PVCs above and `vaultwarden-data-pithari`.

### Photos and MinIO: TrueNAS local replication

- `pithari/immich` → `mpara-tank-lan/replicas/immich`, LOCAL, PUSH, bound to snapshot task 3, retention SOURCE, property replication on (raw send keeps the encryption).
- `mpara-tank-lan/minio` → `pithari/replicas/minio`, LOCAL, PUSH, bound to task 1, retention SOURCE. It lags the nightly backups by a day.
- Exclude `mpara-tank-lan/replicas` from snapshot task 1 and `pithari/replicas` from task 3.
- A TrueNAS cron script like `0-truenas/scripts/keystatus-check.sh` posts to Discord when the newest snapshot on either replica is older than 30 hours.
- Query replication tasks only by named non-secret fields; the full object has an encryption key field.

### Recovery kit (D2)

A script run on Spyros's PC with the Bitwarden CLI unlocked, following `2-k3s/25.fytorium/minio-setup.sh` and `.github/hooks/print-age-key-backup.sh`. It reads the restic password, the MinIO key pair, the task 1 encryption password and salt, and the SOPS age key, takes item names from environment variables, asks for a passphrase twice with hidden input, writes `recovery-kit.age` with `age -p` into git-ignored `artifacts/`, verifies it decrypts, and prints restore steps. Spyros uploads the file to Google Drive. Values never reach stdout, argv or the agent.

### Acceptance

- First nightly run: every row of the table has a successful Job, and restic `snapshots --latest 1` exists for each `<namespace>/<pvc>` repository.
- In place on `homelable`: pause Argo for `app-of-apps` and `homelable`, scale to 0, run the backup job by hand, record a sorted `sha256sum` list from a throwaway pod mounting the PVC, delete the PVC (the zvol stays because `truenas-iscsi` uses `Retain`), let Argo recreate it, restore with restic into the empty volume from a throwaway pod, compare checksums, scale up, resume Argo. Delete the old PV and zvol only after the checksums match and Spyros says yes.
- From Drive: download the task 1 copy of `volume-backups` with rclone using only the recovery kit's values, decrypt, start a throwaway MinIO on it, restore `homelable-data-pithari` with restic, compare checksums.
- Replicas: one file from each replica's newest snapshot matches its source; `zfs load-key -n` on `mpara-tank-lan/replicas/immich` succeeds with the key fed inside `vault run`.

## Known gaps

- Live-copy volumes are copied while the app writes; files changed mid-copy may be inconsistent. The table puts every volume with a live database in stop-app.
- A stop-app job stops its app for the length of the copy, nightly.
- Task 1 runs in SYNC mode: a deleted MinIO object is deleted on Drive at the next run and stays in the Drive trash for 30 days.

## Left to the builder

- Exact slot assignment, resource requests, alert expressions and test cases.
- Template details beyond the fields fixed above.
- README wording.
