# Volume Backups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nightly restic backups of 23 `truenas-iscsi` volumes to MinIO, TrueNAS replicas of Immich and MinIO on the other pool, alerts for missing, stale or failed backups, an off-site recovery kit, and tested restores.

**Architecture:** A table and a renderer in `2-k3s/_volume-backup/` write one CronJob per volume into each app's directory; Argo syncs them with the app. Live-copy jobs mount their PVC read-only with no API token; stop-app jobs reuse the Vaultwarden scale-to-zero pattern. TrueNAS local replication covers Immich and MinIO; a cron script alerts on stale replicas. A recovery-kit script on the owner's PC writes an `age -p` file for Google Drive.

**Tech Stack:** restic, MinIO, Kubernetes CronJobs, kustomize + ksops, Argo CD, PrometheusRule + promtool, Python 3 (renderer and tests), bash, TrueNAS `midclt`, age, Bitwarden CLI (owner's PC).

**Spec:** `docs/superpowers/specs/2026-12-06-volume-backups-design.md`

## Global Constraints

- Never read, mount, query or copy anything in namespaces `t3code-work`, `mcp-hub-work`, `t3code`. Kubernetes queries name allowed namespaces explicitly; no `-A`.
- No secret value or vault item name in git, logs, argv or chat. Scripts take vault item names from environment variables.
- Bucket `volume-backups`; repository `s3:https://minio.epaflix.com/volume-backups/<namespace>/<pvc>`; restic `--host <namespace> --tag <pvc>`.
- CronJob `backup-<pvc>` in the app's namespace; label `app.kubernetes.io/component: volume-backup`; `timeZone: Etc/UTC`; `concurrencyPolicy: Forbid`; `startingDeadlineSeconds: 900`; `activeDeadlineSeconds: 1800`; `backoffLimit: 0`.
- Pod: PVC mounted with `persistentVolumeClaim.readOnly: true`; required podAffinity to the app's pod labels; no hostPath; no `fsGroup`; `readOnlyRootFilesystem: true`; capabilities drop ALL; images pinned by digest.
- Live-copy jobs: `automountServiceAccountToken: false`, no Role. Stop-app jobs: Role on `deployments/scale` (`get`, `patch`) for one `resourceNames` entry and `pods` `list`.
- Start times 02:00 to 04:00 UTC; at most three starts per 10 minutes; a stop-app job never shares a slot with another job in its namespace.
- Sunday: `restic check --read-data`, then `forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune` only after a passing check.
- Replicas: `pithari/immich` → `mpara-tank-lan/replicas/immich` (task 3, properties on); `mpara-tank-lan/minio` → `pithari/replicas/minio` (task 1). Both LOCAL, PUSH, retention SOURCE.
- Pushing, opening the PR, merging, Argo syncs and TrueNAS changes need the owner's yes.

## Review Focus

1. A new `truenas-iscsi` PVC in an allowed namespace with no job and no exemption must alert. Test: Task 3 `Unbacked truenas-iscsi volume alerts`.
2. A stop-app job killed mid-copy must bring its app back. Test: Task 2 `test_stop_app_resume_trap` (script has an EXIT/TERM trap that scales back with bounded retries) plus the in-place drill in Task 6.
3. A table edit that lets a job mount writable, add hostPath, or keep a token must fail CI. Test: Task 2 `test_rendered_jobs_are_confined`.
4. Two jobs that would start together past the slot limit, or end after 04:30 UTC, must fail CI. Test: Task 2 `test_schedule_window`.
5. The recovery kit must not contain or print a value in clear. Test: Task 5 `kit is encrypted and values never reach stdout`.

---

### Task 1: MinIO bucket, user and vault items

**Files:**
- Create: `2-k3s/_volume-backup/minio-setup.sh`, `2-k3s/_volume-backup/minio-setup.test.py`

**Interfaces:**
- Produces: bucket `volume-backups`; MinIO user and policy `volume-backups-rw`; vault items for the MinIO key pair and the restic password (names given to the owner in chat, never in git).

- [ ] **Step 1: Write the failing test** `minio-setup.test.py`: `test_dry_run_masks_keys` runs `minio-setup.sh --dry-run` with no vault access and asserts the output has `mc mb --ignore-existing` for `volume-backups`, the policy JSON with actions `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:ListBucket`, `s3:GetBucketLocation`, `s3:ListBucketMultipartUploads`, `s3:ListMultipartUploadParts`, `s3:AbortMultipartUpload` on `arn:aws:s3:::volume-backups` and `/*`, and no string matching a key pattern. `test_item_names_come_from_env` asserts the script contains no literal vault item name and exits 2 when `VOLUME_BACKUP_MINIO_ITEM` or `MINIO_ADMIN_ITEM` is unset.
- [ ] **Step 2: Run** `python3 2-k3s/_volume-backup/minio-setup.test.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `minio-setup.sh [--dry-run]`** from `2-k3s/25.fytorium/minio-setup.sh`, reading both logins with `bw` by the names in `MINIO_ADMIN_ITEM` and `VOLUME_BACKUP_MINIO_ITEM`, reusing `2-k3s/25.fytorium/mc.Dockerfile` by path. Versioning suspended, anonymous none, policy attached once.
- [ ] **Step 4: Run the test.** Expected: PASS. Add the test to `.github/workflows/ci.yml` next to the other `python3 ... -v` tests.
- [ ] **Step 5: Create the vault items.** Read `2-k3s/13.t3code/env/vault-writes.md`, then create one login item (generated access key and secret key) and one password item (generated restic password) with `vault create`, generating values inside the command. Report the item names to the owner in chat.
- [ ] **Step 6: Commit** `feat(backup): MinIO setup for volume backups`.
- [ ] **Step 7: Owner step.** Owner runs `--dry-run`, then the script, from a LAN PC with `bw` unlocked and the two env vars set. Wait for "MinIO ready".

### Task 2: Renderer, jobs and per-namespace plumbing

**Files:**
- Create: `2-k3s/_volume-backup/volumes.yaml`, `2-k3s/_volume-backup/render.py`, `2-k3s/_volume-backup/template/` (CronJob, stop-app Role/RoleBinding/ServiceAccount, scripts ConfigMap with `backup.sh`), `2-k3s/_volume-backup/tools/render.test.py`, `2-k3s/_volume-backup/README.md`
- Create (rendered): `volume-backup.yaml` (CronJobs, stop-app RBAC, scripts ConfigMap, NetworkPolicy `volume-backup`) and `volume-backup.enc.yaml` (Secret `volume-backup`) in `07.authentik-deployment/`, `08.servarr/_shared/backup/` (Secret file in `08.servarr/_shared/secrets/`), `17.remote-pi/cpamanager/`, `35.discord/media/`, `35.discord/windmill/`, `36.home-assistant/`, `38.forgejo/`, `40.homelable/`
- Modify: the kustomization that owns each directory (`07.authentik-deployment`, `08.servarr`, `17.remote-pi`, `35.discord/media`, `35.discord/windmill`, `36.home-assistant`, `38.forgejo`, `40.homelable`) to list `volume-backup.yaml`, and the ksops generator it already uses (`08.servarr/_shared/secrets/ksops-generator.yaml`, `17.remote-pi/cpamanager/ksops-generator.yaml`, and each other directory's `ksops-generator.yaml`) to list `volume-backup.enc.yaml`; `2-k3s/11.argocd/apps/app-discord.yaml`, `app-remote-pi.yaml`, `app-homelable.yaml` (`ignoreDifferences` `/spec/replicas` on the stop-app Deployments, `RespectIgnoreDifferences=true`); `.github/workflows/ci.yml` (add `python3 2-k3s/_volume-backup/tools/render.test.py -v`)

**Interfaces:**
- Consumes: Task 1 vault items.
- Produces: `volumes.yaml` rows `{namespace, pvc, selector: {label: value}, mode: live|stop, deployment (stop only), runAsUser, runAsGroup, schedule}` and top-level `exempt: [{namespace, pvc, reason}]`; `render.py --check` exits 1 on drift; CronJobs `backup-<pvc>`.

- [ ] **Step 1: Write the table** from the spec's volume survey: 13 live rows, 10 stop rows, exemptions. Take `runAsUser`/`runAsGroup` from each app pod's security context (survey) and, where the app runs as root or unset, use the owner shown by `stat` on the mount root; confirm read access in Step 6.
- [ ] **Step 2: Write the failing test** `render.test.py`:
  - `test_rendered_matches_table`: `render.py --check` exits 0; every row has exactly one CronJob in its app's rendered file.
  - `test_rendered_jobs_are_confined`: each CronJob pod has one PVC volume, read-only both in the volume and the mount; no hostPath; no `fsGroup`; `readOnlyRootFilesystem`; required podAffinity equal to the row's selector; live rows `automountServiceAccountToken: false` and no Role in the file.
  - `test_stop_app_role_scope`: each stop row's Role allows only `get`, `patch` on `deployments/scale` with `resourceNames: [<deployment>]` and `list` on `pods`.
  - `test_stop_app_resume_trap`: `backup.sh` sets `trap ... EXIT` and `TERM`, scales back with at most 3 bounded attempts, and `shellcheck` passes on it.
  - `test_schedule_window`: all starts between 02:00 and 04:00 UTC, no 10-minute window with more than three starts, no stop row shares a slot with another row in its namespace, names ≤ 52 characters.
  - `test_secret_and_policy_per_namespace`: every namespace in the table has `volume-backup.enc.yaml` with a `sops` block and a rendered NetworkPolicy allowing only kube-dns 53 and Traefik `8443` (plus the API server for namespaces with stop rows).
  - `test_exemptions_documented`: every exempt row has a reason; no PVC is both a row and exempt.
- [ ] **Step 3: Run** the test. Expected: FAIL.
- [ ] **Step 4: Implement** `render.py` (stdlib + PyYAML, deterministic output, `--check`) and the template. `backup.sh` adapts `2-k3s/26.vaultwarden/scripts/backup.sh` for stop mode (bounded `kubectl`, record replicas, scale 0, wait for app pods gone, restic, resume in trap) and runs the restic sequence from the spec in both modes.
- [ ] **Step 5: Build the Secrets.** For each namespace, inside one `vault run` that maps the MinIO item and the restic item, pipe the Secret YAML into `sops --encrypt --input-type yaml --output-type yaml --filename-override <path> /dev/stdin` (public age recipient from `.sops.yaml`). Print only a fixed success line.
- [ ] **Step 6: Run the test.** Expected: PASS. Run `kustomize build --enable-helm --enable-alpha-plugins --enable-exec` on each touched app dir inside `vault run --name sops-age-k3s-cluster` with `SOPS_AGE_KEY` mapped and output discarded; expected exit 0. For each stop row, check with `kubectl -n <ns> exec` in the app pod that `runAsUser` can read every file (`find <mount> ! -readable` as that UID returns nothing).
- [ ] **Step 7: Commit** `feat(backup): nightly restic backups for truenas-iscsi volumes`.

### Task 3: Alerts

**Files:**
- Modify: `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml` (group `volume-backup`; exclude `backup-.+` from the all-CronJob failure rule near L1150-1177), `custom-alerts-tests.yaml`

**Interfaces:**
- Consumes: `kube_cronjob_info`, `kube_cronjob_created`, `kube_cronjob_status_last_successful_time`, `kube_job_owner`, `kube_job_failed`, `kube_job_status_start_time`, `kube_persistentvolumeclaim_info`.
- Produces: `VolumeBackupOverdue`, `VolumeBackupFailed`, `VolumeBackupMissing`; labels `severity: warning`, `component: volume-backup`; runbook `2-k3s/_volume-backup/README.md`.

- [ ] **Step 1: Write the failing promtool tests:**
  - `Volume backup older than 30 hours is overdue`: last success at 1000 s, eval past 30 h fires with `namespace`, `cronjob`; at 29 h silent.
  - `Volume backup that never succeeded is overdue after 30 hours`: CronJob created 31 h ago, no success series, fires; created 1 h ago, silent.
  - `Latest failed volume backup Job alerts once per CronJob`: two CronJobs, older Job failed then newer succeeded for one (silent), latest failed for the other (fires).
  - `All-CronJob failure rule ignores backup jobs`: a failed `backup-x` Job does not fire the existing generic rule.
  - `Unbacked truenas-iscsi volume alerts`: PVC `new-pvc` in `servarr` with no `backup-new-pvc` CronJob fires `VolumeBackupMissing`; PVC with a matching CronJob, an exempt PVC, `vaultwarden-data-pithari`, and a PVC in `t3code-work` stay silent.
- [ ] **Step 2: Run** the commands in the header of `custom-alerts-tests.yaml`. Expected: FAIL.
- [ ] **Step 3: Write the rules.** Missing rule: `kube_persistentvolumeclaim_info{storageclass="truenas-iscsi", namespace=~"<allowed>"} unless on (namespace, persistentvolumeclaim) label_replace(kube_cronjob_info{cronjob=~"backup-.+"}, "persistentvolumeclaim", "$1", "cronjob", "backup-(.+)")`, minus exempt PVCs listed in the rule; the allowed-namespace regex equals the namespaces in `volumes.yaml` plus `vaultwarden`.
- [ ] **Step 4: Run** `promtool check rules` and `promtool test rules`. Expected: PASS. Add `test_alert_namespaces_match_table` to `render.test.py` (allowed regex and exemptions in the rule equal the table's).
- [ ] **Step 5: Commit** `feat(observability): alert on missing, stale or failed volume backups`.

### Task 4: TrueNAS replicas and stale-replica alert

**Files:**
- Create: `0-truenas/scripts/replica-age-check.sh`, `.github/hooks/test-replica-age-check.sh`
- Modify: `.github/workflows/ci.yml` (after `test-keystatus-check.sh`), `README.md` "Storage maintenance" (one paragraph)

**Interfaces:**
- Produces: datasets `mpara-tank-lan/replicas`, `pithari/replicas`; replication tasks `immich to mpara`, `minio to pithari`; hourly cron `DISCORD_ENV_FILE=/mnt/mpara-tank-lan/scripts/discord-webhook.env /mnt/mpara-tank-lan/scripts/replica-age-check.sh` as root.

- [ ] **Step 1: Write** `test-replica-age-check.sh` in the style of `.github/hooks/test-keystatus-check.sh`, with fake `zfs`, `curl`, `date` on `PATH`: fresh replicas exit 0 and post nothing; a replica 31 h old posts once (high priority, names the dataset) and exits 1, a second run posts nothing; recovery posts once; `zfs` failure posts once and exits 1; missing Discord env exits 2.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement** the script: newest snapshot creation from `zfs list -H -p -t snapshot -o creation -s creation -d 1 <ds> | tail -1`, threshold 30 h, one state file per dataset, `notify()` copied from `keystatus-check.sh`.
- [ ] **Step 4: Run it.** Expected: PASS. Commit `feat(truenas): alert when a replica dataset goes stale`.
- [ ] **Step 5: Owner yes, then apply on TrueNAS:** create the two `replicas` datasets; add them to the excludes of snapshot tasks 1 and 3; create both replication tasks (LOCAL, PUSH, `auto: true`, bound snapshot task, retention SOURCE, `properties: true` for Immich, no target encryption); copy the script and create the cron job; `replication.run` each task and wait for SUCCESS. Query tasks only with `select` on named non-secret fields.
- [ ] **Step 6: Verify:** target snapshot lists match the source; `zfs get encryption,encryptionroot mpara-tank-lan/replicas/immich` shows `aes-256-gcm` with itself as root; `zfs load-key -n` on it succeeds with the key fed inside `vault run` and nothing printed; the script exits 0.

### Task 5: Recovery kit script

**Files:**
- Create: `.github/hooks/make-recovery-kit.sh`, `.github/hooks/test-make-recovery-kit.sh`
- Modify: `.github/workflows/ci.yml` (add the test), `.gitignore` if `artifacts/` is not ignored, `2-k3s/_volume-backup/README.md` (section "Recovery after losing the homelab")

**Interfaces:**
- Produces: `artifacts/recovery-kit.age`, decryptable with `age -d` and the owner's passphrase; plaintext is a YAML map with keys `restic_password`, `minio_access_key`, `minio_secret_key`, `drive_sync_password`, `drive_sync_salt`, `sops_age_key`.

- [ ] **Step 1: Write the failing test** with fake `bw` (returns fixed items) and real `age`: `kit decrypts to the six keys`; `kit is encrypted and values never reach stdout` (stdout, stderr and the process argv, captured via a wrapper, never contain a fixture value; the `.age` file does not contain them); `wrong or mismatched passphrase aborts and writes nothing`; `missing item env var exits 2`.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement** `make-recovery-kit.sh`: item names from env vars, `bw` lookups as in `2-k3s/25.fytorium/minio-setup.sh`, age key from `KEY_FILE` as in `print-age-key-backup.sh`, passphrase read twice with `read -s`, plaintext only in a pipe into `age -p`, verify by decrypting to a pipe and comparing a SHA-256 of the YAML, print the file path and the restore steps.
- [ ] **Step 4: Run it.** Expected: PASS. Commit `feat(backup): recovery kit for restoring without the homelab`.
- [ ] **Step 5: Owner step:** run the script, upload `artifacts/recovery-kit.age` to Google Drive, store the passphrase only in memory or on paper, delete the local file.

### Task 6: Acceptance

**Files:**
- Modify: `2-k3s/_volume-backup/README.md` (sections "Restore one volume", "Restore from Google Drive", with the commands used)

- [ ] **Step 1: First night.** For each row: latest Job `Complete`; `restic snapshots --latest 1` non-empty for `<namespace>/<pvc>`; record start and end times. Any job ending after 04:30 UTC goes in the report.
- [ ] **Step 2: In-place restore on `homelable`** (owner-approved downtime): run `backup-homelable-data-pithari` by hand (`kubectl create job --from`) while the app runs, and check it completes and brings the app back (this exercises the stop-app path); remove `automated` from `app-of-apps` and `homelable` exactly as README "Storage maintenance" does; scale to 0; from a throwaway pod mounting the PVC read-only with the namespace Secret, take one more restic snapshot (tag `drill`) and record a sorted `sha256sum` list, so snapshot and list describe the same stopped data; delete the PVC; restore `automated` on `homelable` only so Argo recreates the PVC empty; scale to 0 again; restore the `drill` snapshot with restic from a throwaway pod using the namespace Secret; compare checksums with the list; scale to 1; restore `automated` on `app-of-apps`. Keep the old PV and zvol until the owner says yes.
- [ ] **Step 3: Restore from Drive:** in a scratch directory, use only the recovery kit's values (`drive_sync_password`, `drive_sync_salt`) to `rclone copy` the task 1 copy of `volume-backups` from Drive; start a throwaway MinIO container on it; restore `homelable/homelable-data-pithari` with restic; compare with the Step 2 list. Delete the scratch data.
- [ ] **Step 4: Replicas:** one file from each replica's newest snapshot matches the same file in the source snapshot.
- [ ] **Step 5: Write the README sections and commit** `docs(backup): restore runbook, tested on homelable` before the PR merges; post-merge results go in the PR description.

### Delivery

- [ ] Rebase onto `origin/main`; after the owner's yes, push and open one PR; link it.
- [ ] After merge, Argo syncs (dry run first, as in AGENTS.md); run Tasks 4 Step 5, 5 Step 5 (owner) and 6.
- [ ] Final report: live resources by name, test results, first-night durations, exempt volumes (including `holyarrs-trial`), and the old homelable PV awaiting deletion.
