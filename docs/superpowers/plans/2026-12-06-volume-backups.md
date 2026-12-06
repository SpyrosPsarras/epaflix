# Volume Backups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nightly restic backups of 23 `truenas-iscsi` volumes to MinIO, TrueNAS replicas of Immich and MinIO on the other pool, alerts, an off-site recovery kit, and tested restores.

**Architecture:** A table and renderer in `2-k3s/_volume-backup/` write one CronJob per volume into each app's directory. Live rows mount read-only with no API token; stop rows scale their Deployment through `/scale`, write a checksum manifest, copy, and resume. TrueNAS local replication covers Immich and MinIO. A laptop script writes an `age -p` recovery kit for Google Drive.

**Tech Stack:** restic (busybox `sh`), kubectl, kustomize + ksops, Argo CD, PrometheusRule + promtool, Python 3 + PyYAML, bash, TrueNAS `midclt`, age, Bitwarden CLI, rclone, Silo.

**Spec:** `docs/superpowers/specs/2026-12-06-volume-backups-design.md` (draft 4)

## Global Constraints

- Never read, mount, query or copy anything in `t3code-work`, `mcp-hub-work`, `t3code`. Kubernetes queries name namespaces; no `-A`.
- No secret value or vault item name in git, logs, argv or chat. Scripts take item names from environment variables and print none.
- Bucket `volume-backups`; repo `s3:https://minio.epaflix.com/volume-backups/<namespace>/<pvc>`; restic `--host <namespace> --tag <pvc> --exclude <mount>/lost+found`; any non-zero restic exit fails the job.
- CronJob `backup-<pvc>`: explicit namespace, label `app.kubernetes.io/component: volume-backup`, `timeZone: Etc/UTC`, `concurrencyPolicy: Forbid`, `startingDeadlineSeconds: 900`, `backoffLimit: 0`, `activeDeadlineSeconds: 1800`, `terminationGracePeriodSeconds: 120`.
- Pod: `restic/restic` and `alpine/kubectl` pinned by digest in each kustomization's `images:`; PVC `readOnly` in volume and mount; required podAffinity to the app pod; no hostPath; no `fsGroup`; `readOnlyRootFilesystem`; drop ALL; `TMPDIR`, `HOME`, `RESTIC_CACHE_DIR` on an emptyDir.
- Live rows: `automountServiceAccountToken: false`, no RoleBinding. Stop rows: Role `get`,`patch` on `deployments/scale` with one `resourceNames` entry, `list` on pods.
- Starts 02:00-03:40 UTC; ≤ 3 starts per 10 min; stop rows ≥ 10 min from other rows in the namespace and from CronJobs calling their app.
- Sunday: `check --read-data`, then `forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune` only after a passing check, after the app is back.
- Pushing, opening the PR, merging, Argo syncs and TrueNAS changes need the owner's yes.

## Review Focus

1. A TERM during the copy must scale the app back. Test: Task 2 `test_term_during_copy_resumes_app`.
2. An app pod reappearing during the copy (Argo, manual scale) must fail the job. Test: Task 2 `test_app_reappearing_fails_job`.
3. A new `truenas-iscsi` PVC in any non-work namespace without a job or exemption must alert. Test: Task 3 `Unbacked truenas-iscsi volume alerts in any non-work namespace`.
4. An app left at 0 replicas must alert. Test: Task 3 `Stop-app Deployment at zero alerts after 45 minutes`.
5. Unreadable files must fail the job, not pass quietly. Test: Task 2 `test_restic_exit_3_fails_job`.

---

### Task 1: MinIO bucket, user and vault item

**Files:** Create `2-k3s/_volume-backup/minio-setup.sh`, `2-k3s/_volume-backup/minio-setup.test.py`

**Interfaces:** Produces bucket `volume-backups`, policy `volume-backups-rw`, MinIO user named by the vault login's username.

- [ ] **Step 1: Write the failing test:** `test_missing_item_env_exits_2` (unset `MINIO_ADMIN_ITEM` or `VOLUME_BACKUP_ITEM` → exit 2, message names the variable); `test_policy_is_bucket_scoped` (`--print-policy` emits JSON whose only resources are `arn:aws:s3:::volume-backups` and `/*` with actions `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:ListBucket`, `s3:GetBucketLocation`, `s3:ListBucketMultipartUploads`, `s3:ListMultipartUploadParts`, `s3:AbortMultipartUpload`).
- [ ] **Step 2: Run** `python3 2-k3s/_volume-backup/minio-setup.test.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** from `2-k3s/25.fytorium/minio-setup.sh` (bw lookup, `mc.Dockerfile` by path, fixed failure message), item names from the two env vars, no dry-run lines that print item names. Versioning suspended, anonymous none, policy attached once.
- [ ] **Step 4: Run the test.** Expected: PASS. Add it to `.github/workflows/ci.yml` beside the other `python3 ... -v` tests.
- [ ] **Step 5: Create the vault item** after reading `2-k3s/13.t3code/env/vault-writes.md`: one login in collection `homelab`, generated access key as username, secret key as password, restic password as custom field `restic-password`, all generated inside the `vault create` command. Tell the owner only that the item exists in `homelab`, by purpose.
- [ ] **Step 6: Commit** `feat(backup): MinIO setup for volume backups`; copy the script to `~/handoffs/`.
- [ ] **Step 7: Owner step** on `laptop-ts`: run the script with `bw` unlocked and both env vars set. Wait for "MinIO ready".

### Task 2: Table, renderer, jobs and plumbing

**Files:**
- Create in `2-k3s/_volume-backup/`: `volumes.yaml`, `render.py`, `template/` (CronJob, stop-mode ServiceAccount/Role/RoleBinding, NetworkPolicy), `backup.sh`, `tools/render.test.py`, `tools/backup.test.sh`, `README.md`
- Create (rendered) `volume-backup.yaml` and `volume-backup.enc.yaml` in `07.authentik-deployment/`, `08.servarr/_shared/backup/` (Secret in `08.servarr/_shared/secrets/`), `17.remote-pi/cpamanager/`, `35.discord/media/`, `35.discord/windmill/`, `36.home-assistant/`, `38.forgejo/`, `40.homelable/`; `backup.sh` goes into a ConfigMap generated in each of those kustomizations
- Modify: the owning kustomizations (`07.authentik-deployment`, `08.servarr`, `17.remote-pi`, `35.discord/media`, `35.discord/windmill`, `36.home-assistant`, `38.forgejo`, `40.homelable`) and their existing ksops generators (`08.servarr/_shared/secrets/ksops-generator.yaml`, `17.remote-pi/cpamanager/ksops-generator.yaml`, each other directory's `ksops-generator.yaml`); `2-k3s/11.argocd/apps/app-servarr.yaml` (replace the broad replicas ignore with the named stop-app Deployments, add `RespectIgnoreDifferences=true`), `app-discord.yaml`, `app-remote-pi.yaml`, `app-homelable.yaml` (same, for theirs); `.github/hooks/test-servarr-network-policies.py` (allow `volume-backup`); `.github/workflows/ci.yml` (`render.py --check`, `render.test.py`, `backup.test.sh`); `README.md` "Storage maintenance" (suspend and drain `backup-*` before TrueNAS work)

**Interfaces:**
- Produces: rows `{namespace, pvc, selector, mode: live|stop, deployment, replicas, runAsUser, runAsGroup, start, conflicts: [cron expr]}`, `exempt: [{namespace, pvc, reason}]`; `render.py [--check]`; `backup.sh` driven by env `MODE`, `MOUNT`, `DEPLOYMENT`, `REPLICAS`, `SELECTOR`, `PVC`.

- [ ] **Step 1: Write the table** from the spec survey (13 live, 10 stop, 8 exempt). Selectors from each app's pod labels (authentik: the worker pod). `runAsUser` from the pod's security context, else the mount root's owner; `runAsGroup` = the app's `fsGroup` where set. `replicas` from git. `conflicts`: every CronJob in the namespace that calls the stop row's app (`rg` the namespace's CronJobs for the service name).
- [ ] **Step 2: Write the failing tests.** `tools/render.test.py`:
  - `test_jobs_are_confined`: per CronJob, exactly one PVC volume, read-only in volume and mount; no hostPath; no `fsGroup`; `readOnlyRootFilesystem`; podAffinity equals the row selector; live rows have `automountServiceAccountToken: false` and no RoleBinding names their pod's ServiceAccount; images carry digests after kustomize `images:`.
  - `test_stop_role_scope`: Role rules are exactly `deployments/scale` `get`,`patch` with `resourceNames: [<deployment>]` and `pods` `list`.
  - `test_schedule_window`: starts in 02:00-03:40, ≤ 3 per 10 min, stop rows ≥ 10 min from same-namespace rows and from `conflicts`, names ≤ 52.
  - `test_namespace_plumbing`: each table namespace has a Secret file with a `sops` block and a NetworkPolicy with no ingress, egress only kube-dns 53, Traefik 8443 and (stop namespaces) 10.0.0.51-53:6443.
  - `test_argo_replica_ignores`: the four Applications ignore `/spec/replicas` for exactly their stop-app Deployments and set `RespectIgnoreDifferences=true`.
  `tools/backup.test.sh` runs `backup.sh` under busybox `sh` with fake `kubectl` and `restic` on `PATH`:
  - `test_live_backup_runs_restic_once`; `test_restic_exit_3_fails_job`;
  - `test_stop_resumes_after_backup_before_maintenance` (call log order: scale 0, restic backup, scale `REPLICAS`, then check/forget on Sunday);
  - `test_term_during_copy_resumes_app` (fake restic sleeps; send TERM; scale `REPLICAS` called within 70 s; exit non-zero);
  - `test_app_reappearing_fails_job` (fake `kubectl get pods` returns a pod after backup; job exits non-zero, app resumed);
  - `test_wrong_starting_replicas_fails_without_scaling`;
  - `test_manifest_lists_hash_owner_mode` (manifest lines for fixture files).
- [ ] **Step 3: Run both.** Expected: FAIL.
- [ ] **Step 4: Implement** `render.py` (deterministic, `--check`), the template, and `backup.sh` (POSIX `sh`, `shellcheck -s sh` clean): stop mode per spec steps 1-7 with `kubectl get|patch --subresource=scale`, every `kubectl` call through a `timeout` wrapper, restic in the background with `wait`, trap on EXIT/TERM/INT that resumes when paused.
- [ ] **Step 5: Build the Secrets.** Per namespace, one `vault run` on the volume-backup login with `--username-env`, `--password-env`, `--field restic-password=...`; the child writes the Secret YAML to `sops --encrypt --input-type yaml --output-type yaml --filename-override <path> /dev/stdin > <path>`. Print a fixed success line only.
- [ ] **Step 6: Run the tests and existing manifest tests** (`.github/hooks/test-servarr-network-policies.py`, `2-k3s/08.servarr/tools/manifests.test.py`, `2-k3s/35.discord/tools/manifests.test.py`, `2-k3s/36.home-assistant/tools/manifests.test.py`). Expected: PASS. Build each touched kustomization with `--enable-helm --enable-alpha-plugins --enable-exec` inside `vault run --name sops-age-k3s-cluster --password-env VAULT_SOPS_AGE_KEY -- sh -c 'SOPS_AGE_KEY="$VAULT_SOPS_AGE_KEY" ...'`, output discarded; expected exit 0.
- [ ] **Step 7: Commit** `feat(backup): nightly restic backups for truenas-iscsi volumes`.

### Task 3: Alerts

**Files:** Modify `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml` (group `volume-backup`; add `owner_name!~"backup-.+"` to the all-CronJob failure rule near L1150-1177), `custom-alerts-tests.yaml`, `2-k3s/_volume-backup/tools/render.test.py`

**Interfaces:** Consumes `kube_cronjob_info`, `kube_cronjob_created`, `kube_cronjob_status_last_successful_time`, `kube_job_owner`, `kube_job_failed`, `kube_job_status_start_time`, `kube_persistentvolumeclaim_info`, `kube_deployment_spec_replicas`. Produces `VolumeBackupOverdue`, `VolumeBackupFailed`, `VolumeBackupMissing`, `VolumeBackupAppStopped`; `severity: warning`, `component: volume-backup`, runbook `2-k3s/_volume-backup/README.md`.

- [ ] **Step 1: Write the failing promtool tests:** overdue at 30 h after a success at t=1000 s (silent at 29 h); never-succeeded CronJob 31 h old fires, 1 h old silent; latest-failed Job per CronJob fires, older failure followed by success silent; generic failure rule silent for a failed `backup-x` Job; `Unbacked truenas-iscsi volume alerts in any non-work namespace` (new PVC in a namespace absent from the table fires; matched, exempt, `vaultwarden-data-pithari` and `t3code-work` PVCs silent); `Stop-app Deployment at zero alerts after 45 minutes` (silent at 44 min; a non-table Deployment at 0 silent).
- [ ] **Step 2: Run** the commands in the header of `custom-alerts-tests.yaml`. Expected: FAIL.
- [ ] **Step 3: Write the rules** with `namespace!~"t3code|t3code-work|mcp-hub-work"` on every selector; exemptions and stop-app Deployments as exact `namespace`/name pairs.
- [ ] **Step 4: Run** `promtool check rules` and `promtool test rules`. Expected: PASS. Add `test_alert_lists_match_table` to `render.test.py` (exemptions and stop-app pairs in the rules equal the table's).
- [ ] **Step 5: Commit** `feat(observability): alert on missing, stale or failed volume backups and stopped apps`.

### Task 4: TrueNAS replicas and stale-replica alert

**Files:** Create `0-truenas/scripts/replica-age-check.sh`, `.github/hooks/test-replica-age-check.sh`; modify `.github/workflows/ci.yml` (after `test-keystatus-check.sh`), `README.md` "Storage maintenance" (one paragraph on replicas)

**Interfaces:** Produces datasets `mpara-tank-lan/replicas`, `pithari/replicas`; tasks `immich to mpara`, `minio to pithari`; hourly root cron `DISCORD_ENV_FILE=/mnt/mpara-tank-lan/scripts/discord-webhook.env /mnt/mpara-tank-lan/scripts/replica-age-check.sh`.

- [ ] **Step 1: Write the failing test** (fake `zfs`, `curl`, `date`; fake curl records argv and stdin): fresh replicas exit 0, no post; 31 h old posts once and exits 1, second run silent; recovery posts once; `zfs` failure posts once, exits 1; missing env exits 2; the webhook URL never appears in curl argv.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement:** newest snapshot via `zfs list -H -p -t snapshot -o creation -s creation -d 1 <ds> | tail -1`; 30 h; one state file per dataset; JSON body built with `jq` as in `keystatus-check.sh`; URL passed with `curl -K -` (`url = "..."` on stdin).
- [ ] **Step 4: Run.** Expected: PASS. Commit `feat(truenas): alert when a replica dataset goes stale`.
- [ ] **Step 5: Owner yes, then apply:** create both `replicas` datasets; add `mpara-tank-lan/replicas` to snapshot task id 1's exclude and `pithari/replicas` to id 3's; create both replication tasks per spec (`properties: true` for Immich, no target encryption); copy the script; create the cron job; `replication.run` each and wait for SUCCESS. Query with `select` on non-secret fields only.
- [ ] **Step 6: Verify:** newest common snapshot `guid` equal on source and target for both; `zfs get -H encryption,encryptionroot,keystatus mpara-tank-lan/replicas/immich` shows `aes-256-gcm`, itself, `unavailable`; `zfs load-key -n` succeeds with the key inside `vault run`; script exits 0.

### Task 5: Recovery kit and Drive restore scripts

**Files:** Create `.github/hooks/make-recovery-kit.sh`, `.github/hooks/test-make-recovery-kit.sh`, `2-k3s/_volume-backup/restore-from-drive.sh`; modify `.github/workflows/ci.yml`, `2-k3s/_volume-backup/README.md` ("Recovery after losing the homelab": Drive folder `epaflix-offsite/minio`, rclone crypt with standard filename encryption, Silo image from `0-truenas/custom-apps/silo/docker-compose.yaml`)

**Interfaces:** `artifacts/recovery-kit.age` decrypts to YAML keys `restic_password`, `minio_access_key`, `minio_secret_key`, `drive_sync_password`, `drive_sync_salt`, `silo_root_user`, `silo_root_password`, `sops_age_key`. `restore-from-drive.sh <kit> <namespace>/<pvc> <snapshot-id> <scratch-dir>`.

- [ ] **Step 1: Write the failing test** with fake `bw` and fake `age` (fake records argv; reads stdin to a file the test inspects): plaintext reaches `age` only on stdin with the eight keys; `age` argv is `-p -o artifacts/recovery-kit.age`; no fixture value in stdout, stderr or any argv; a missing env var exits 2 before any `bw` call; a failed verify deletes the output.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `make-recovery-kit.sh` (bw lookups as in `25.fytorium/minio-setup.sh`, age key from `KEY_FILE` as in `print-age-key-backup.sh`, `age -p` prompts by itself, verify with `age -d | sha256sum`). Implement `restore-from-drive.sh`: `df` check against the remote size, `age -d` the kit into a private tmpfs file, rclone with an env-only config (Drive remote authorised in the session, crypt remote from kit values), copy `.minio.sys` and `volume-backups`, start the pinned Silo container on it with the kit's root credentials, `restic restore` the snapshot into the scratch dir, compare with its `.backup-manifest`, stop the container, remove the tmpfs file.
- [ ] **Step 4: Run.** Expected: PASS. Commit `feat(backup): recovery kit and restore-from-Drive scripts`; copy both scripts to `~/handoffs/`.
- [ ] **Step 5: Owner step** on `laptop-ts`: run `make-recovery-kit.sh`, upload the file to Google Drive, delete the local copy.

### Task 6: Acceptance

**Files:** Modify `2-k3s/_volume-backup/README.md` ("Restore one volume", "Restore from Google Drive") before merge with the planned commands; afterwards record results in the PR description and fix any wrong command in a follow-up commit.

- [ ] **Step 1: Canary** right after Argo syncs (app-of-apps first, then each app): `kubectl create job --from=cronjob/backup-forgejo-data-pithari` and `--from=cronjob/backup-homelable-data-pithari`; both `Complete`; homelable Ready; `restic ls latest` shows `.backup-manifest`. If either fails, suspend all `backup-*` CronJobs before 02:00 UTC.
- [ ] **Step 2: First night:** every row's latest Job `Complete`, a snapshot dated that night in every repo, no end after 04:30 UTC.
- [ ] **Step 3: In place on `homelable`** exactly as the spec's acceptance bullet: suspend CronJob, production job by hand, note snapshot ID, pause automation, scale 0, delete PVC, sync only the PVC, root restore pod as first consumer, compare with the manifest (sha256, owner, group, mode), scale 1, check data in the app, restore automation, unsuspend. Old PV kept until the owner's yes.
- [ ] **Step 4: From Drive:** after the next Drive sync finishes, the owner runs `restore-from-drive.sh` with the drill snapshot ID on `laptop-ts` and reports the comparison result.
- [ ] **Step 5: Replicas:** Task 4 Step 6 checks pass on the day after the first night.

### Delivery

- [ ] Rebase onto `origin/main`; after the owner's yes, push and open one PR; link it.
- [ ] After merge: Argo syncs (dry run first, as in AGENTS.md), app-of-apps before the apps; then Task 4 Step 5, Task 5 Step 5 (owner), Task 6.
- [ ] Final report: live resources by name, test results, first-night durations, exempt volumes (including `holyarrs-trial`), old homelable PV awaiting deletion.
