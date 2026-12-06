# Volume backups (A2): restic jobs per volume, ZFS replication for photos

Status: draft 4, 2026-12-06. Restic jobs per volume (council, unanimous). Draft 4 folds in council round 2.

## Why

The data Spyros cannot rebuild lives on pithari. Most of it has one copy:

- 32 `truenas-iscsi` volumes in homelab namespaces (zvols under `pithari/k8s/iscsi/vols`). Only Vaultwarden has a backup. pithari's daily snapshots sit on the same pool and do not count as a copy.
- Immich photos, `pithari/immich` (69 GB): live and Google Drive.
- Fytorium photos, MinIO bucket `fytorium-photos` on `mpara-tank-lan/minio`: live and Drive. The bucket is the live data.

The goal is 3-2-1: three copies, two pools, one off site. Off site is the existing TrueNAS cloud sync task "minio buckets to Google Drive (encrypted)" (id 1): it copies the MinIO data directory `/mnt/mpara-tank-lan/minio` to Drive folder `epaflix-offsite/minio`, encrypted (contents and file names), SYNC mode, from a temporary ZFS snapshot, at 07:00 Europe/Oslo. Below it is called "the Drive sync".

## Goals

- Every in-scope `truenas-iscsi` volume is backed up nightly with restic to MinIO and reaches Drive through the Drive sync.
- Volumes holding a live database are copied while their app is stopped, and the app comes back.
- Immich photos get a copy on `mpara-tank-lan`; MinIO gets a copy on `pithari`.
- An alert fires for a missing, stale or failed backup, for a volume with no backup job, and for an app left stopped.
- Recovery works after losing the whole homelab.
- One in-place restore and one restore from the Drive copy succeed before this is called done.

## Non-goals

- PBS off-site copy (A1), pdm in PBS (A3), local-path and gpu-local volumes.
- Replacing the Vaultwarden and Paperless backup jobs.
- Backing up Kubernetes objects or Secrets.

## Anti-goals

- A backup component reads, mounts or copies anything in namespaces `t3code-work`, `mcp-hub-work` or `t3code`, or mounts node paths holding their volumes.
- A secret value or a vault item name lands in this public repo, a log, argv or chat.
- A backup changes ownership or content of an app's live files.
- A volume silently goes without a backup, or an app silently stays stopped.

## Decisions

- **Restic CronJob per volume** (council, unanimous). Velero was dropped: its node agent mounts `/var/lib/kubelet/pods` on every worker and lists every pod on its node at startup (Velero v1.18.2 `pkg/cmd/cli/nodeagent/server.go` L180-203, L556-596). That path holds every pod's kubelet volumes, `pods/<uid>/volumes/<plugin>/<volume>` (Kubernetes v1.36 `pkg/kubelet/kubelet_getters.go` L160-183), including this cluster's local-path PVs, which are of type `local`.
- **D1, one MinIO key and one restic password** (owner). The agent generates them into one vault login item (access key as username, secret key as password, restic password as a custom field).
- **D2, a recovery kit in Google Drive** (owner): one `age -p` file under a passphrase only Spyros knows, built on his laptop so values never reach the agent.
- **In-place restore test on `homelable`**, downtime accepted (owner).
- **Scoped replica ignores in Argo** (call): the broad `/spec/replicas` ignore in `app-servarr` becomes a list of the stop-app Deployments, with `RespectIgnoreDifferences=true`. Other servarr Deployments then follow git's replica count again; a manual scale there is reverted by self-heal. Without the narrowing, `RespectIgnoreDifferences` would stop git from ever setting any servarr replica count.

## Constraints and facts (checked 2026-12-06)

- All 32 volumes are ReadWriteOnce ext4 (`2-k3s/30.democratic-csi/helm-values.yaml` L46), `Retain`, `WaitForFirstConsumer`. Each root has `lost+found`, root-owned, mode 0700.
- Several pods on one node may mount an RWO volume; a pod on another node gets a multi-attach error.
- `restic/restic` is Alpine with busybox `sh`; no bash, no kubectl. Vaultwarden copies tools from initContainers into an emptyDir (`2-k3s/26.vaultwarden/backup.yaml` L68-90).
- `kubectl scale deployment/x` GETs the Deployment first; `kubectl get|patch --subresource=scale` touches only `deployments/scale`.
- A shell runs a trap only after the foreground command ends; Vaultwarden runs long steps in the background and `wait`s (`scripts/backup.sh` `bounded`).
- restic exits 3 when it could not read some files.
- API-server egress rule to copy: `2-k3s/16.reloader/network-policy.yaml` L26-31 (10.0.0.51-53, TCP 6443). Traefik `8443` egress reaches `https://minio.epaflix.com` (`2-k3s/33.paperless/network-policy.yaml`).
- `app-servarr` ignores `/spec/replicas` for all Deployments but has no `RespectIgnoreDifferences`; `app-discord`, `app-remote-pi`, `app-homelable` self-heal and ignore nothing. Renovate automerges 00:00-04:00 UTC in winter (`.github/renovate.json` L18-26), inside the backup window.
- kubelet skips ownership changes on read-only CSI mounts (`pkg/volume/csi/csi_mounter.go` L470-471); democratic-csi honours read-only publish.
- MinIO here is Silo with `xl-single` on-disk format (`0-truenas/custom-apps/silo/README.md`). The Drive copy is that disk layout, not plain objects; reading it needs `.minio.sys` and the Silo root credentials.
- TrueNAS: snapshot task `mpara-tank-lan` (id 1, recursive, 7 days, 00:00) and `pithari` (id 3, recursive, 30 days, 00:45), both `allow_empty: true`. Free: pithari 43.5 TB, mpara-tank-lan 39 TB. Replication with property replication sends encrypted datasets raw (zettarepl `replication/run.py` L921-925). The full replication object includes an encryption key field.
- `0-truenas/scripts/keystatus-check.sh` passes the Discord webhook URL in curl argv; new scripts must not.
- Vaultwarden runs in this cluster on `vaultwarden-data-pithari`; `2-k3s/26.vaultwarden/OPERATIONS.md` L73-75 requires an off-host password for whole-host recovery.

## Volume survey (2026-12-06, files and owners read in the app pods)

| Namespace | PVC | Mode | Evidence |
| --- | --- | --- | --- |
| app-authentik | authentik-media-pvc-pithari | live | files only; mounted by the worker pod |
| forgejo | forgejo-data-pithari | live | database is Postgres |
| home-assistant | esphome-config-pithari, home-assistant-config-pithari, roborock-data-pithari | live | recorder is Postgres; no SQLite found |
| servarr | bazarr-config, lidarr-config, lingarr-config, prowlarr-config, radarr-config, jellyseerr-config, sonarr-config, soularr-data (`-pithari`) | live | main databases in `servarr-postgres`; `logs.db` are logs |
| discord-media, discord-windmill | openclaw-state-pithari | stop | `openclaw*.sqlite-wal` |
| remote-pi | cpa-manager-plus-data-pithari | stop | `usage.sqlite-wal` |
| homelable | homelable-data-pithari | stop | `homelab.db` |
| servarr | cleanuparr-config, navidrome-data, slskd-config, tdarr-server, qbittorrent-config (`-pithari`) | stop | SQLite with `-wal` or app state DBs |
| servarr | streamystats-data-pithari | stop | embedded Postgres data directory |
| vaultwarden | vaultwarden-data-pithari | existing job | `vaultwarden-backup` |
| immich, paperless, renovate, servarr | immich-ml-cache, paperless-embed-model, paperless-llm-index, renovate-cache, jellysweep-cache-pithari, bazarr-autotranslate-logs-pithari | exempt | downloaded models, rebuildable index (`2-k3s/33.paperless/README.md` L109), caches, logs |
| holyarrs-trial | holyarrs-trial-config, holyarrs-trial-restore | exempt, reported | no manifests in git; restore PVC not mounted |

23 new jobs: 13 live, 10 stop.

## Design

### Jobs

- Table `2-k3s/_volume-backup/volumes.yaml` (one row per volume: namespace, PVC, app pod selector, mode, Deployment and replicas for stop rows, `runAsUser`, `runAsGroup`, start time, conflicting CronJobs; plus `exempt` pairs with reasons). Renderer `2-k3s/_volume-backup/render.py` writes `volume-backup.yaml` into each app directory from one template; CI runs `render.py --check`. (Call: kustomize cannot stamp a template per row, and a local Helm chart outside each app root is blocked by kustomize's load restrictor, which Argo does not relax.)
- CronJob `backup-<pvc>`, explicit `metadata.namespace`, label `app.kubernetes.io/component: volume-backup`, `timeZone: Etc/UTC`, `concurrencyPolicy: Forbid`, `startingDeadlineSeconds: 900`, `backoffLimit: 0`, `activeDeadlineSeconds: 1800`, `terminationGracePeriodSeconds: 120`.
- Pod: main container `restic/restic` (pinned by digest) running `backup.sh`, POSIX `sh`. Stop rows add an initContainer copying `kubectl` from `alpine/kubectl` (pinned) into an emptyDir, as Vaultwarden does. Volumes: the PVC with `persistentVolumeClaim.readOnly: true` and a read-only mount, an emptyDir for `TMPDIR`, `HOME` and the restic cache, the namespace Secret `volume-backup`. Required podAffinity to the app pod. No hostPath, no `fsGroup`, `readOnlyRootFilesystem`, capabilities drop ALL. `runAsGroup` is the app's `fsGroup` where it has one.
- Live rows: `automountServiceAccountToken: false`, default ServiceAccount, no RoleBinding.
- Stop rows: ServiceAccount `backup-<pvc>`, Role with `get` and `patch` on `deployments/scale` for `resourceNames: [<deployment>]` and `list` on pods. `backup.sh` in stop mode:
  1. `kubectl get --subresource=scale` must show the table's replica count; otherwise fail (the app is already stopped or changed).
  2. Patch `/scale` to 0; wait up to 120 s until no pod matches the app selector.
  3. Write `.backup-manifest` in the emptyDir: for every file, sha256, owner, group, mode and path relative to the mount.
  4. Run `restic backup <mount> <manifest>` in the background and `wait`.
  5. Check that no app pod appeared during the copy; if one did, fail the job.
  6. Patch `/scale` back to the table's replica count, up to 3 attempts with bounded `kubectl` calls.
  7. Run Sunday maintenance after the app is back.
  An EXIT/TERM trap resumes the app if steps 2 to 6 were interrupted; with restic in the background, TERM reaches the trap at once, and the resume budget (at most 70 s) fits the 120 s grace. A SIGKILL, OOM kill or node loss skips the trap; `VolumeBackupAppStopped` covers that.
- Restic: repository `s3:https://minio.epaflix.com/volume-backups/<namespace>/<pvc>`, `--host <namespace>`, `--tag <pvc>`, `--exclude <mount>/lost+found`. `restic init` when `restic cat config` fails. Any non-zero restic exit, including 3, fails the job. Sundays: `restic check --read-data`, then `forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune` only after a passing check.
- Start times 02:00 to 03:40 UTC, at most three starts per 10 minutes, a stop row never within 10 minutes of another row in its namespace or of a CronJob that calls its app (for example `homelable/homelab-sync` 03:30, servarr `cleanuparr-queuecleaner-health` :25, `cleanuparr-policy` :40, `qbt-stuck-torrent-check` :55, `seadexarr-import` every 15 minutes). Latest end: 03:40 + 15 min start delay + 30 min + 2 min grace = 04:27 UTC, before the Drive sync at 05:00 UTC in summer.
- Per namespace: Secret `volume-backup` (keys `access-key`, `secret-key`, `password`), SOPS-encrypted beside the rendered file and listed in the ksops generator that directory's kustomization already uses; NetworkPolicy `volume-backup` selecting the component label: no ingress, egress to kube-dns 53 and Traefik `8443`, plus the API-server rule for namespaces with stop rows.
- Argo: `ignoreDifferences` on `/spec/replicas` for exactly the stop-app Deployments, with `RespectIgnoreDifferences=true`, in `app-servarr` (replacing its broad ignore), `app-discord`, `app-remote-pi`, `app-homelable`. app-of-apps syncs these Application changes before the apps sync the jobs.
- README "Storage maintenance": suspend all `backup-*` CronJobs in the listed namespaces and wait for their Jobs before stopping TrueNAS, and unsuspend after.

### MinIO

Bucket `volume-backups`, versioning suspended, no anonymous access, one user with a policy limited to that bucket (get, put, delete, list, multipart). Spyros runs a setup script once on his laptop, because the MinIO admin login is outside the agent's vault scope. The script takes vault item names from environment variables and prints no item names.

### Alerts

In `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml`, with promtool tests. All selectors use `namespace!~"t3code|t3code-work|mcp-hub-work"`, which reads no new series from those namespaces (existing rules already evaluate them).

- `VolumeBackupOverdue`: a `backup-.+` CronJob with no success in 30 hours, or none once it is 30 hours old.
- `VolumeBackupFailed`: the latest Job of each `backup-.+` CronJob failed (latest per CronJob through `kube_job_owner`). The existing all-CronJob failure rule excludes `owner_name=~"backup-.+"`.
- `VolumeBackupMissing`: a `truenas-iscsi` PVC with no `backup-<pvc>` CronJob (`label_replace` join), minus exact namespace/PVC exemptions written in the rule (the exempt rows, `vaultwarden/vaultwarden-data-pithari`, and `democratic-csi/iscsi-smoke` if it exists).
- `VolumeBackupAppStopped`: a stop-app Deployment from the table with `kube_deployment_spec_replicas == 0` for 45 minutes. Runbook: scale it back to the table's count.

### Photos and MinIO: TrueNAS local replication

- `pithari/immich` → `mpara-tank-lan/replicas/immich`: LOCAL, PUSH, `auto`, bound to snapshot task `pithari` (id 3), retention SOURCE, property replication on, no target encryption (raw send keeps the source key).
- `mpara-tank-lan/minio` → `pithari/replicas/minio`: LOCAL, PUSH, `auto`, bound to snapshot task `mpara-tank-lan` (id 1), retention SOURCE. It lags the nightly backups by a day.
- Exclude `mpara-tank-lan/replicas` from snapshot task `mpara-tank-lan` and `pithari/replicas` from snapshot task `pithari`.
- A TrueNAS cron script posts to Discord when the newest snapshot on either replica is older than 30 hours, passing the webhook URL to curl through a config on stdin, never argv.
- Query replication tasks only with `select` on named non-secret fields.

### Recovery kit (D2)

A script for Spyros's laptop (Bitwarden CLI unlocked), built like `.github/hooks/print-age-key-backup.sh`. It reads, by item names given in environment variables: the volume-backup login (MinIO key and restic password), the Drive sync encryption password and salt, the Silo root credentials, and the SOPS age key from its key file. It pipes the YAML into `age -p -o artifacts/recovery-kit.age` (age prompts for the passphrase twice on the terminal), then decrypts once (age prompts again) and compares a SHA-256 of the YAML. Values never reach stdout, argv or the agent. The README lists the non-secret settings needed with it: Drive folder `epaflix-offsite/minio`, rclone crypt with standard filename encryption, the Silo image from `0-truenas/custom-apps/silo/docker-compose.yaml`. Spyros uploads the file to Google Drive and keeps the passphrase off any device.

### Acceptance

- **Canary, right after sync:** run one live job and `backup-homelable-data-pithari` by hand; both complete, homelable comes back Ready, the manifest is in the snapshot. Only then leave the schedules running.
- **First night:** every row's latest Job is `Complete`, every repository has a snapshot from that night, no job ended after 04:30 UTC.
- **In place on `homelable`:** suspend its CronJob and wait for no active Job; run the production job by hand and note the snapshot ID from its log; pause `app-of-apps` and `homelable` automation, scale to 0; delete the PVC; sync only the PVC; run a restore pod (root, `CAP_CHOWN`, `CAP_FOWNER`, `CAP_DAC_OVERRIDE`) as the volume's first consumer; `restic restore <id>`; compare sha256, owner, group and mode with the snapshot's `.backup-manifest`; scale to 1 and check homelable answers with its data; restore automation and unsuspend. Data written between the snapshot and the stop is lost (accepted). If a step fails, rebind the retained old PV. Delete the old PV and zvol only after Spyros says yes.
- **From Drive (Spyros, on his laptop, with a script from `~/handoffs/`):** wait for the next Drive sync after the drill snapshot; check free disk; with his Google login and the kit's values, rclone-copy `.minio.sys` and `volume-backups` from the crypt remote; start the pinned Silo image on it with the kit's root credentials; restore `homelable/homelable-data-pithari` at the drill snapshot ID; compare with the manifest. Delete the scratch copy.
- **Replicas:** source and target snapshot `guid` match for the newest common snapshot of each replica; `zfs load-key -n` on `mpara-tank-lan/replicas/immich` succeeds with the key fed inside `vault run`; nothing is mounted or unlocked.

## Known gaps

- Live rows are copied while the app writes; files changed mid-copy may be inconsistent. Every volume with a live database is a stop row.
- Stop rows stop their app nightly for the copy (minutes).
- The Drive sync runs in SYNC mode: a deleted MinIO object disappears from Drive at the next run and stays in the Drive trash for 30 days.

## Left to the builder

- Exact start times, resource requests, alert expressions, test cases, template details beyond the fields above, README wording.
