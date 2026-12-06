# Volume Backups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nightly restic backups of 23 `truenas-iscsi` volumes to MinIO, TrueNAS replicas of Immich and MinIO on the other pool, alerts, an off-site recovery kit, and tested restores.

**Architecture:** A table and renderer in `2-k3s/_volume-backup/` write each app's backup objects into its directory. Live rows copy read-only with no API token; stop rows scale their Deployment through `/scale`, write a manifest, copy, verify and resume. A weekly per-namespace job checks and prunes without mounting volumes. TrueNAS replicates Immich and MinIO and checks replica and Drive sync freshness. A laptop script writes an `age -p` recovery kit.

**Tech Stack:** restic (busybox `sh`), kubectl, kustomize + ksops, Argo CD, PrometheusRule + promtool, Python 3 + PyYAML, Docker (tests), bash, TrueNAS `midclt`, age, Bitwarden CLI, rclone, Silo.

**Spec:** `docs/superpowers/specs/2026-12-06-volume-backups-design.md` (draft 5). Field values below come from it.

## Global Constraints

- Never read, mount, query or copy anything in `t3code-work`, `mcp-hub-work`, `t3code`. Kubernetes queries name namespaces; no `-A`.
- Secret values never in git, logs, argv or chat. Vault item names never in git or chat; scripts take them from environment variables.
- Repository `s3:https://minio.epaflix.com/volume-backups/<namespace>/<pvc>`, `--host <namespace> --tag <pvc>`, `--exclude <mount>/lost+found`; snapshots tagged `verified` only after a clean run; restores and retention use only `verified`.
- CronJob fields, pod confinement, reader modes, stop-mode steps 1-7, start-time rules and maintenance exactly as in the spec "Design" section.
- Images `restic/restic` and `alpine/kubectl` pinned by digest in each owning kustomization's `images:`.
- Pushing, opening PRs, merging, Argo syncs and TrueNAS changes need the owner's yes.

## Review Focus

1. A TERM during hashing or restic must resume the app. Test: Task 2 `test_term_during_hash_resumes_app`, `test_term_during_restic_resumes_app`.
2. A spec change or pod during the copy must forget the snapshot and fail. Test: Task 2 `test_generation_change_forgets_snapshot`.
3. Exit 3 must fail and leave no `verified` snapshot. Test: Task 2 `test_restic_exit_3_fails_and_forgets`.
4. A new `truenas-iscsi` PVC in any non-work namespace without a job or exemption must alert. Test: Task 3 `Unbacked truenas-iscsi volume alerts in any non-work namespace`.
5. A stop-app Deployment with no available replica must alert. Test: Task 3 `Stop-app Deployment unavailable alerts after 45 minutes`.

---

### Task 1: MinIO bucket, user and vault item

**Files:** Create `2-k3s/_volume-backup/minio-setup.sh`, `2-k3s/_volume-backup/minio-setup.test.py`

- [ ] **Step 1: Write the failing test** `test_policy_is_bucket_scoped`: `minio-setup.sh --print-policy` emits JSON whose only resources are `arn:aws:s3:::volume-backups` and `/*`, with actions `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:ListBucket`, `s3:GetBucketLocation`, `s3:ListBucketMultipartUploads`, `s3:ListMultipartUploadParts`, `s3:AbortMultipartUpload`.
- [ ] **Step 2: Run** `python3 2-k3s/_volume-backup/minio-setup.test.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** from `2-k3s/25.fytorium/minio-setup.sh`: `bw` lookups by `MINIO_ADMIN_ITEM` and `VOLUME_BACKUP_ITEM`, `mc.Dockerfile` by path, secret key to `mc admin user add` on stdin only, versioning suspended, anonymous none, policy attached once, fixed failure message, no output naming items.
- [ ] **Step 4: Run the test.** Expected: PASS. Add it to `.github/workflows/ci.yml` beside the other `python3 ... -v` tests.
- [ ] **Step 5: Create the vault item** after reading `2-k3s/13.t3code/env/vault-writes.md`: in one `sh -c`, generate the 20-character access key, 40-character secret key and 40-character restic password, build the item JSON (login in collection `homelab`, restic password as hidden custom field `restic-password`) and pass it with `vault create --input-env VAULT_DOCUMENT`. Tell the owner the item exists, by purpose.
- [ ] **Step 6: Commit** `feat(backup): MinIO setup for volume backups`; copy the script to `~/handoffs/`.
- [ ] **Step 7: Owner steps** on `laptop-ts`: put the Silo root credentials from `/mnt/mpara-tank-lan/silo/silo.env` into a vault login; run the script with `bw` unlocked and both env vars set. Wait for "MinIO ready".

### Task 2: Table, renderer, jobs and plumbing

**Files:**
- Create in `2-k3s/_volume-backup/`: `volumes.yaml`, `render.py`, `template/` (backup CronJob, maintenance CronJob, stop RBAC, NetworkPolicy, script ConfigMap), `backup.sh`, `maintenance.sh`, `tools/render.test.py`, `tools/backup.test.sh`, `README.md`
- Create (rendered) `volume-backup.yaml` and `volume-backup.enc.yaml` in `07.authentik-deployment/`, `08.servarr/_shared/backup/` (Secret in `08.servarr/_shared/secrets/`), `17.remote-pi/cpamanager/`, `35.discord/media/`, `35.discord/windmill/`, `36.home-assistant/`, `38.forgejo/`, `40.homelable/`
- Modify: owning kustomizations (`07.authentik-deployment`, `08.servarr`, `17.remote-pi`, `35.discord/media`, `35.discord/windmill`, `36.home-assistant`, `38.forgejo`, `40.homelable`) and their existing ksops generators; `2-k3s/11.argocd/apps/app-servarr.yaml`, `app-discord.yaml`, `app-remote-pi.yaml`, `app-homelable.yaml`; `.github/hooks/test-servarr-network-policies.py` (allow `volume-backup`); `.github/workflows/ci.yml` (`render.py --check`, `render.test.py`, `backup.test.sh`); `README.md` "Storage maintenance"; `2-k3s/08.servarr/navidrome/README.md`

**Interfaces:** rows `{namespace, pvc, selector, mode, deployment, replicas, stopWaitSeconds, reader: app|root-read, runAsUser, runAsGroup, start, callers: [{cron, timeZone}]}`, `exempt: [{namespace, pvc, reason}]`; `render.py [--check]`; `backup.sh` env `MODE`, `MOUNT`, `PVC`, `DEPLOYMENT`, `REPLICAS`, `SELECTOR`, `STOP_WAIT`; `maintenance.sh` env `NAMESPACE`, `PVCS`.

- [ ] **Step 1: Pre-checks.** For every servarr Deployment, compare live `spec.replicas` (`kubectl -n servarr get deploy`) with git; show differences to the owner before going on. For each stop row and each live row, list owners in the mount (`kubectl -n <ns> exec <app pod> -- find <mount> -xdev ! -path '*/lost+found*' -printf '%U:%G %m\n' | sort | uniq -c`); rows with several owners or files unreadable to the app uid get `reader: root-read`.
- [ ] **Step 2: Write the table** from the spec survey and Step 1. Selectors from each app's pod labels (authentik: worker). `stopWaitSeconds` = app grace + 30 (min 60). `callers` from the spec list plus any CronJob in the namespace that calls the app.
- [ ] **Step 3: Write the failing tests.** `tools/render.test.py`:
  - `test_jobs_are_confined`: one PVC volume, read-only in volume and mount; no hostPath; no `fsGroup`; `readOnlyRootFilesystem`; capabilities exactly drop ALL, plus add `DAC_READ_SEARCH` only for `root-read`; podAffinity equals selector; live rows `automountServiceAccountToken: false` and no RoleBinding for their ServiceAccount; maintenance CronJob mounts no PVC.
  - `test_stop_role_scope`: rules exactly `apps` `deployments/scale` `get`,`patch` and `apps` `deployments` `get`, both with `resourceNames: [<deployment>]`, and `""` `pods` `list`.
  - `test_schedule_window`: starts 02:00-03:40 UTC; ≤ 3 per 10 min; stop rows ≥ 10 min after the previous same-namespace start; no caller (converted to UTC for every day of a year) starts in [start, start + 10 min]; names ≤ 52.
  - `test_namespace_plumbing`: Secret file with a `sops` block; NetworkPolicy with no ingress and egress only kube-dns 53, Traefik 8443, and 10.0.0.51-53:6443 where stop rows exist; every rendered pod template carries the selector label.
  - `test_argo_replica_ignores`: the four Applications ignore `/spec/replicas` for exactly their stop-app Deployments (with namespace where needed) and set `RespectIgnoreDifferences=true`.
  - `test_cronjobs_suspended`: every rendered CronJob has `suspend: true` (flipped in Task 6 Step 2).
  `tools/backup.test.sh` runs `backup.sh` and `maintenance.sh` inside the digest-pinned restic image (`docker run`, fake `kubectl` and `restic` first on `PATH`):
  - `test_live_retries_once_on_exit_3_then_fails`; `test_live_success_tags_verified`;
  - `test_stop_order` (call log: get scale, patch 0, pods gone, manifest, restic, patch `REPLICAS`, tag verified);
  - `test_term_during_hash_resumes_app`, `test_term_during_restic_resumes_app` (TERM sent; patch `REPLICAS` within 40 s; child killed; exit non-zero);
  - `test_generation_change_forgets_snapshot`; `test_restic_exit_3_fails_and_forgets`;
  - `test_wrong_starting_replicas_fails_without_scaling`; `test_patch_timeout_reconciles_from_scale`;
  - `test_manifest_entries` (files, dirs, symlinks with type, sha256, uid, gid, mode; `lost+found` absent; unreadable file fails);
  - `test_maintenance_prunes_only_after_check`.
- [ ] **Step 4: Run both.** Expected: FAIL.
- [ ] **Step 5: Implement** `render.py` (deterministic, `--check`, embeds `backup.sh` and `maintenance.sh` into the ConfigMap), the template, `backup.sh` and `maintenance.sh` (POSIX `sh`, `shellcheck -s sh` clean, `timeout -k 1 10 kubectl --request-timeout=5s`, explicit kubeconfig as in `2-k3s/26.vaultwarden/scripts/backup.sh`, `restic init` only on `cat config` exit 10). Update the four Applications, `test-servarr-network-policies.py`, README "Storage maintenance" (pause automation, suspend `backup-*`, drain, reverse) and the Navidrome README.
- [ ] **Step 6: Build the Secrets.** Per namespace, one `vault run` on the volume-backup login with `--username-env`, `--password-env` and `--field restic-password=...`; the child pipes the Secret YAML into `sops --encrypt --input-type yaml --output-type yaml --filename-override <path> /dev/stdin > <path>`. Fixed success line only.
- [ ] **Step 7: Run all tests,** plus `.github/hooks/test-servarr-network-policies.py`, `2-k3s/08.servarr/tools/manifests.test.py`, `2-k3s/35.discord/tools/manifests.test.py`, `2-k3s/36.home-assistant/tools/manifests.test.py`. Expected: PASS. Build each touched kustomization with `--enable-helm --enable-alpha-plugins --enable-exec` inside `vault run` on the SOPS age key item with `SOPS_AGE_KEY` mapped (AGENTS.md recipe), output discarded; expected exit 0.
- [ ] **Step 8: Commit** `feat(backup): nightly restic backups for truenas-iscsi volumes`.

### Task 3: Alerts

**Files:** Modify `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml` (group `volume-backup`; the all-CronJob failure rule near L1150-1177 excludes `owner_name=~"backup-.+"` in the table's namespaces only), `custom-alerts-tests.yaml`, `2-k3s/_volume-backup/tools/render.test.py`

**Interfaces:** consumes `kube_cronjob_info`, `kube_cronjob_created`, `kube_cronjob_spec_suspend`, `kube_cronjob_status_last_successful_time`, `kube_job_owner`, `kube_job_failed`, `kube_job_status_start_time`, `kube_persistentvolumeclaim_info`, `kube_deployment_status_replicas_available`. Produces `VolumeBackupOverdue`, `VolumeBackupFailed`, `VolumeBackupMissing`, `VolumeBackupAppDown`; `severity: warning`, `component: volume-backup`, runbook `2-k3s/_volume-backup/README.md`.

- [ ] **Step 1: Write the failing promtool tests:** overdue 30 h after a success at t=1000 s (silent at 29 h); `backup-maintenance` overdue only after 8 days; never-succeeded CronJob 31 h old fires, 1 h old silent, suspended silent; latest failed Job per CronJob fires, older failure then success silent; generic rule silent for a failed `backup-x` Job in a table namespace and still fires for one in another namespace; `Unbacked truenas-iscsi volume alerts in any non-work namespace` (PVC in a namespace absent from the table fires; matched, exempt, `vaultwarden-data-pithari` and `t3code-work` PVCs silent); `Stop-app Deployment unavailable alerts after 45 minutes` (silent at 44 min; non-table Deployment silent).
- [ ] **Step 2: Run** the commands in the header of `custom-alerts-tests.yaml`. Expected: FAIL.
- [ ] **Step 3: Write the rules** with `namespace!~"t3code|t3code-work|mcp-hub-work"` on every selector; exemptions and stop-app Deployments as exact pairs.
- [ ] **Step 4: Run** `promtool check rules` and `promtool test rules`. Expected: PASS. Add `test_alert_lists_match_table` to `render.test.py`.
- [ ] **Step 5: Commit** `feat(observability): alert on missing, stale or failed volume backups and unavailable apps`.

### Task 4: TrueNAS replicas and off-site freshness check

**Files:** Create `0-truenas/scripts/offsite-check.sh`, `.github/hooks/test-offsite-check.sh`; modify `.github/workflows/ci.yml` (after `test-keystatus-check.sh`), `README.md` "Storage maintenance" (one paragraph)

- [ ] **Step 1: Write the failing test** (fake `zfs`, `midclt`, `curl`, `date`; fake curl records argv and stdin): all fresh → exit 0, no post; replica 31 h old → one post naming it, exit 1, second run silent; Drive sync last success 31 h old → one post; recovery posts once; `zfs` or `midclt` failure posts once, exit 1; missing env exits 2; webhook URL never in curl argv.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement:** replicas via `zfs list -H -p -t snapshot -o creation -s creation -d 1 <ds> | tail -1`; Drive sync via `midclt call cloudsync.query '[["id","=",1]]' '{"select":["id","job"]}'` (`job.state == SUCCESS`, `job.time_finished`); 30 h; one state file per check; `jq` body as in `keystatus-check.sh`; `curl -K -` with the URL on stdin.
- [ ] **Step 4: Run.** Expected: PASS. Commit `feat(truenas): alert when replicas or the Drive sync go stale`.
- [ ] **Step 5: Owner yes, then apply:** create both `replicas` datasets; add `mpara-tank-lan/replicas` to snapshot task id 1's exclude and `pithari/replicas` to id 3's; create both replication tasks per spec; copy the script; hourly root cron `DISCORD_ENV_FILE=/mnt/mpara-tank-lan/scripts/discord-webhook.env /mnt/mpara-tank-lan/scripts/offsite-check.sh`; `replication.run` each and wait for SUCCESS. Query with `select` on non-secret fields only.
- [ ] **Step 6: Verify** per the spec's "Replicas" acceptance bullet; script exits 0.

### Task 5: Recovery kit and Drive restore scripts

**Files:** Create `.github/hooks/make-recovery-kit.sh`, `.github/hooks/test-make-recovery-kit.sh`, `2-k3s/_volume-backup/restore-from-drive.sh`; modify `.github/workflows/ci.yml`, `2-k3s/_volume-backup/README.md` ("Recovery after losing the homelab": Drive folder `/epaflix-offsite/minio`, rclone crypt with standard filename encryption, Silo image from `0-truenas/custom-apps/silo/docker-compose.yaml`, rebuild after key rotation)

**Interfaces:** kit YAML keys `restic_password`, `minio_access_key`, `minio_secret_key`, `drive_sync_password`, `drive_sync_salt`, `silo_root_user`, `silo_root_password`, `sops_age_key`. `restore-from-drive.sh <kit> <namespace>/<pvc> <snapshot-id> <scratch-dir>`.

- [ ] **Step 1: Write the failing test** with fake `bw` and fake `age` (records argv, saves stdin): `age` argv is exactly `-p -o artifacts/recovery-kit.age`; stdin holds the eight keys; no fixture value in stdout, stderr or any argv; missing env var exits 2 before any `bw` call; failed verify deletes the output.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** both scripts per the spec ("Recovery kit", "From Drive"). `restore-from-drive.sh`: `df` against remote size + volume size, kit decrypted to a `0600` file on tmpfs, `rclone obscure -` on stdin for crypt passwords, env-only rclone config with the owner's interactive Drive login, copy `.minio.sys` and `volume-backups`, Silo on `127.0.0.1` with `docker -e MINIO_ROOT_USER -e MINIO_ROOT_PASSWORD`, root restore of `<id>:<mount>`, manifest comparison, cleanup trap.
- [ ] **Step 4: Run.** Expected: PASS. Commit `feat(backup): recovery kit and restore-from-Drive scripts`; copy both scripts to `~/handoffs/`.
- [ ] **Step 5: Owner step** on `laptop-ts`: run `make-recovery-kit.sh`, upload the file to Google Drive, delete the local copy.

### Task 6: Acceptance

**Files:** `2-k3s/_volume-backup/README.md` ("Restore one volume", "Restore from Google Drive") written in Task 2 from the spec; corrections after the drills go in a follow-up commit, results in the PR descriptions.

- [ ] **Step 1: Canary** per the spec, after the first PR syncs.
- [ ] **Step 2: Second PR:** `render.py` default `suspend: false`, `test_cronjobs_suspended` inverted; owner merges; Argo syncs.
- [ ] **Step 3: First night** per the spec.
- [ ] **Step 4: In place on `homelable`** per the spec, including rollback readiness.
- [ ] **Step 5: From Drive:** the owner runs `restore-from-drive.sh` on `laptop-ts` with the drill snapshot ID after the next successful Drive sync and reports the comparison.
- [ ] **Step 6: Replicas** per the spec, the day after the first night.

### Delivery

- [ ] Rebase onto `origin/main`; after the owner's yes, push and open PR 1 (Tasks 1-5, CronJobs suspended); link it. After the canary, PR 2 (unsuspend).
- [ ] After each merge, Argo syncs (dry run first, as in AGENTS.md).
- [ ] Final report: live resources by name, test results, canary and first-night durations, exempt volumes (including `holyarrs-trial`), old homelable PV awaiting deletion.
