# Volume backups (A2): Velero for pithari volumes, ZFS replication for photos

Status: draft 2, 2026-12-06. Owner picked O2 (Velero), O-a for Secrets and an in-place restore test on `homelable`.

## Why

The data Spyros cannot rebuild lives on pithari. Today most of it has one copy:

- 32 `truenas-iscsi` volumes (zvols under `pithari/k8s/iscsi/vols`, 23.9 GB used) outside the work namespaces. Only Vaultwarden has a backup. pithari's daily snapshots sit on the same pool and do not count as a copy.
- Immich photos, `pithari/immich` (69 GB): live and Google Drive, two copies.
- Fytorium photos, MinIO bucket `fytorium-photos` on `mpara-tank-lan/minio` (6.9 MiB): live and Drive, two copies. The bucket is the live data, not a backup.

The goal is 3-2-1 for this data: three copies, two pools, one off site. Off site is the existing TrueNAS cloud sync of `mpara-tank-lan/minio` to Google Drive (encrypted, 07:00 Oslo).

## Goals

- Every `truenas-iscsi` volume mounted by a running pod, outside the excluded namespaces, is backed up daily to MinIO and reaches Drive through the existing sync. New volumes are covered with no extra work.
- Immich photos get a third copy on `mpara-tank-lan`.
- MinIO (Fytorium photos plus the Postgres, Vaultwarden and Paperless backups) gets a copy on `pithari`.
- A failed or missing backup raises an alert.
- One restore is tested end to end before this is called done.

## Non-goals

- PBS off-site copy (A1) and adding pdm to PBS (A3). Separate work.
- local-path and gpu-local volumes (Prometheus, Loki, t3code-homelab home, GPU apps on worker-64). They live on VM disks and are covered by PBS and A1.
- Replacing the Vaultwarden and Paperless restic jobs. They keep running.
- Application-consistent backups. No app is stopped or frozen.

## Anti-goals

- Anything from namespaces `t3code-work`, `mcp-hub-work` or `t3code` is read or copied. The environment rules forbid it.
- A credential reaches git in plain text, a log or chat.
- Velero runs with its built-in default repository password.
- A backup fails without an alert.

## Constraints and facts (checked 2026-12-06)

- All 32 volumes are ReadWriteOnce. They are mounted on all five workers; servarr alone spans 61 to 65.
- `holyarrs-trial-restore` is not mounted by any running pod.
- Kubernetes is v1.36.5+k3s1. Velero 1.19.0 is released and tested on 1.36.5. The newest Helm chart, `vmware-tanzu/velero` 12.2.5, ships Velero 1.18.2 (expected compatible with 1.18 and later, tested up to 1.35). AWS plugin latest is v1.14.5.
- Velero file-system backup (docs v1.18): reads volumes through the node-agent DaemonSet from `/var/lib/kubelet/pods`, which is where k3s keeps them. It only backs up volumes mounted by a running pod. hostPath volumes are not supported; local-path PVs are hostPath. Volume policies can pick `fs-backup` or `skip` by `storageClass`, `nfs` and `volumeTypes`.
- Velero metrics include `backup_last_successful_timestamp`, `backup_failure_total` and `backup_partial_failure_total` (source, v1.19.0).
- MinIO admin credentials are not in this backend's vault scope. Creating a MinIO user and key is an owner step.
- TrueNAS runs on `Europe/Oslo` since 2026-12-06. Snapshot task 1 (`mpara-tank-lan`, recursive, 7 days, 00:00) and task 3 (`pithari`, recursive, 30 days, 00:45). zettarepl ships a local transport.
- Existing nightly jobs (UTC): Vaultwarden backup 02:30, Paperless backup 03:30, Postgres base backup 02:00.

## Approaches

- **O1: restic CronJob per volume,** like Paperless. About 25 CronJobs, each pinned to its app's node. Uses only tools already running. A new volume stays unprotected until someone adds its job.
- **O2, chosen: Velero file-system backup to MinIO.** One schedule covers every matching volume, new ones included. Costs a new component and the limits above.
- Ruled out: ZFS replication of the zvols (second pool, but Drive cannot read zvols, so no off-site copy); VolSync (point-in-time modes need CSI snapshots, and the democratic-csi snapshotter is off); k8up (its ReadWriteOnce handling was not checked).

Photos use TrueNAS local replication in both options. It is built in and copies a consistent snapshot.

## Design

### Velero

- App `2-k3s/42.velero`, Argo CD Application `velero`, same layout as `30.democratic-csi`: kustomize with `helmCharts`, SOPS secrets through the ksops generator, images pinned by digest, Renovate updates.
- Chart 12.2.5 with its Velero 1.18.2, plus `velero-plugin-for-aws` matching that release. Move to 1.19 when a chart ships it. (Call: no image override against a chart built for another version.)
- Node agent enabled. Backup storage location: bucket `velero-backups` on `https://minio.epaflix.com`, path-style S3, the same endpoint the other MinIO clients use. No volume snapshot location.
- Repository password: a random value generated once, stored in the vault and in a SOPS Secret `velero-repo-credentials` (key `repository-password`), present before Velero creates its first repository. The builder confirms Velero 1.18 uses a pre-created secret instead of its default.
- Volume policy ConfigMap, first match wins:
  1. `storageClass: [truenas-iscsi]` → `fs-backup`
  2. `nfs: {}` → `skip` (Immich library and Paperless data are covered elsewhere)
  3. `storageClass: [local-path, gpu-local, media-storage]` → `skip`
  4. `volumeTypes: [emptyDir, hostPath, configmap, secret, projected, downwardAPI]` → `skip`
- Schedules, all namespaces except `t3code-work`, `mcp-hub-work`, `t3code`, `velero`:
  - `daily` at 04:00 UTC, TTL 14 days
  - `weekly` Sunday 04:15 UTC, TTL 56 days
  - `monthly` day 1 04:30 UTC, TTL 365 days

  This mirrors the Paperless retention (14 daily, 8 weekly, 12 monthly). The MinIO Drive sync (TrueNAS cloud sync task 1) runs at 07:00 Oslo since 2026-12-06, which is 06:00 UTC in winter and 05:00 UTC in summer. `2026-11-27-immich-design.md` still says 22:00; that was Los Angeles time and is outdated. All three schedules start after the existing jobs and before 05:00 UTC. The build measures the first runs; if a run ends after 04:50 UTC, move the schedules earlier.
- Work namespaces (call): a `ValidatingAdmissionPolicy` in `42.velero` rejects any Velero `Backup`, `Schedule` or `Restore` whose namespace scope can reach `t3code-work`, `mcp-hub-work` or `t3code`. A manual `velero backup create` without the excludes then fails instead of copying them. The node agent still mounts `/var/lib/kubelet/pods` on every worker, like Alloy mounts `/var/log/pods`.
- Kubernetes objects: Velero always stores the namespace's objects with the volume data. The Velero docs (v1.18, backup storage locations) say Velero encrypts neither these objects nor snapshots; only file-system backup data is encrypted with the repository password. `mpara-tank-lan/minio` has ZFS encryption off. Owner decision (O-a): exclude `secrets` from every backup, so no Secret value lands in MinIO.
- Because of O-a, the build lists every Secret in the backed-up namespaces that neither comes from git (SOPS or plain manifests) nor is created by an operator or controller. One known example: `cloudflare-origin-cert`, created by `05.traefik-deployment/certificates/apply-cloudflare-cert.sh`. The README gets a table of these Secrets with the vault item or command that recreates each one, never the values. A restore needs Argo to have synced the namespace's Secrets first.

### MinIO setup (owner step)

A script modelled on `2-k3s/25.fytorium/minio-setup.sh`, with `--dry-run`: create bucket `velero-backups`, versioning suspended, no anonymous access, a policy limited to that bucket, and user `velero` whose keys come from a new vault item `velero - minio` in collection `homelab`. The owner creates the vault item and runs the script; the agent then builds the SOPS Secret for the AWS plugin credentials file inside `vault run`.

### Alerts

Replication tasks (call): a TrueNAS cron script, like `0-truenas/scripts/keystatus-check.sh`, posts to Discord when the newest snapshot on either replica dataset is older than 30 hours. TrueNAS's own alerts cover failed runs; the script covers a task that stopped running.

In `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml`, with tests in `custom-alerts-tests.yaml`, following the Paperless backup rules:

- `VeleroBackupOverdue`: no successful backup of schedule `daily` in 30 hours, or never.
- `VeleroBackupFailed`: `backup_failure_total` or `backup_partial_failure_total` increased for any schedule.
- A ServiceMonitor scrapes the Velero server metrics.

### Photos: TrueNAS local replication

- `pithari/immich` → `mpara-tank-lan/replicas/immich`. Raw send, so the copy stays encrypted with the existing key (in the vault as `truenas - pithari-immich dataset key`). Uses task 3's snapshots, runs after them, keeps the same 30 days.
- `mpara-tank-lan/minio` → `pithari/replicas/minio`. Uses task 1's snapshots, keeps 7 days. This copy is from 00:00 Oslo, so it lags the 03:30 to 05:00 backups by a day. Accepted.
- Add `mpara-tank-lan/replicas` to task 1's excludes and `pithari/replicas` to task 3's excludes, so no local task writes snapshots into a replication target.
- Both datasets stay out of the Drive cloud sync. Immich and MinIO already reach Drive from their source datasets.

### Restore test (done criteria)

Argo syncs every app automatically, and several have `selfHeal` and `prune`. In a real restore into the original namespace, Argo recreates an empty PVC before Velero runs, and Velero skips PVCs that exist. The README therefore gets an in-place runbook: remove `automated` from `app-of-apps` and the app's Application (as README "Storage maintenance" does), scale the workload to 0, delete the PVC, restore only the PVC and its data, restore `automated`. Scratch restores leave out Ingress, IngressRoute, CronJob and cluster-scoped objects.

- Restore namespace `homelable` from the latest `daily` backup into a scratch namespace with a namespace mapping, and compare file counts and checksums of its volume with the live one. Delete the scratch namespace afterwards.
- Owner decision: run the in-place runbook once on `homelable` itself. A few minutes of downtime are accepted. Record checksums before and compare after; the data must match the backup.
- Read one file from each replica dataset and compare it with the source.
- Document both procedures in `2-k3s/42.velero/README.md`.

## Known gaps

- `holyarrs-trial-restore` and any other volume not mounted by a running pod is skipped silently.
- Apps that keep a database file on their volume may be copied mid-write.
- Immich ends at three copies; the Drive copy uses COPY mode, so photos deleted locally stay on Drive.

## Left to the builder

- Helm values details, resource requests, node-agent tolerations.
- Exact alert expressions and test cases.
- How the setup script reads the vault item, following the Fytorium pattern.
- Restore commands and README wording.
