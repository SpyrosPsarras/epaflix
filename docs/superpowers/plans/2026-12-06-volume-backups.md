# Volume Backups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nightly restic backups of 23 `truenas-iscsi` volumes (12 live, 11 stop) to MinIO, TrueNAS replicas of Immich and MinIO on the other pool, alerts, an off-site recovery kit, and tested restores.

**Architecture:** A table and renderer in `2-k3s/_volume-backup/` write each app's backup objects into its directory. Live rows copy read-only with no API token; stop rows scale their Deployment through `/scale`, write a manifest, copy, verify and resume. A weekly per-namespace job checks and prunes without mounting volumes. TrueNAS replicates Immich and MinIO and checks replica and Drive sync freshness. A laptop script writes an `age -p` recovery kit.

**Tech Stack:** restic (busybox `sh`), kubectl, kustomize + ksops, Argo CD, PrometheusRule + promtool, Python 3 + PyYAML, shellcheck (`shellcheck-py` in a venv locally), bash, TrueNAS `midclt`, age, Bitwarden CLI, rclone, Silo.

**Spec:** `docs/superpowers/specs/2026-12-06-volume-backups-design.md` (draft 23). Field values below come from it.

## Global Constraints

- Never read, mount, query or copy anything in `t3code-work`, `mcp-hub-work`, `t3code`. Kubernetes queries name namespaces; no `-A`.
- Secret values never in git, logs, argv or chat. Vault item names never in git or chat; scripts take them from environment variables.
- Repository `s3:https://minio.epaflix.com/volume-backups/<namespace>/<pvc>`, `--host <namespace> --tag <pvc>`, `--exclude <mount>/lost+found`; snapshots tagged `verified` (via `tag --json`, `changed_snapshots == 1`) only after a clean run; restores check `verified` on the exact ID first; retention per the spec's maintenance section.
- CronJob fields, pod confinement, reader modes, stop-mode steps 1-8, start-time rules and maintenance exactly as in the spec "Design" section.
- Images `restic/restic` and `alpine/kubectl` pinned by digest in each owning kustomization's `images:`.
- Pushing, opening PRs, merging, Argo syncs and TrueNAS changes need the owner's yes.

## Review Focus

1. A TERM during hashing or restic must resume the app, even if the child ignores TERM. Test: Task 2 `test_term_during_hash_resumes_app`, `test_term_during_restic_resumes_app` (fake child ignores TERM).
2. A spec change or pod during the copy must resume the app first, then forget the snapshot and fail. Test: Task 2 `test_generation_change_resumes_then_forgets`.
3. Exit 3 must fail (stop) or retry once (live) and leave no snapshot from the failed run. Test: Task 2 `test_restic_exit_3_fails_and_forgets`, `test_live_exit_3_forgets_then_retries`.
4. A new `truenas-iscsi` PVC in any non-work namespace without a job or exemption must alert. Test: Task 3 `Unbacked truenas-iscsi volume alerts in any non-work namespace`.
5. A backup CronJob left suspended must alert. Test: Task 3 `Backup CronJob suspended for 72 hours alerts`.

---

### Task 1: MinIO bucket, user and vault item

**Files:** Create `2-k3s/_volume-backup/minio-setup.sh` (no CI test: a one-shot owner script; its run prints the attached policy with `mc admin policy info`, which the owner checks shows only `volume-backups`).

- [ ] **Step 1: Implement** from `2-k3s/25.fytorium/minio-setup.sh`: `bw` lookups by `MINIO_ADMIN_ITEM` and `VOLUME_BACKUP_ITEM`, builds `2-k3s/25.fytorium/mc.Dockerfile` by repo path, gives `mc` the admin alias as a `config.json` written by `python3` `json.dump` from the environment on a private tmpfs, bind-mounted read-only as that single file into a writable config directory (never `docker -e MC_HOST_...` or argv), policy actions `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:ListBucket`, `s3:GetBucketLocation`, `s3:ListBucketMultipartUploads`, `s3:ListMultipartUploadParts`, `s3:AbortMultipartUpload` on `arn:aws:s3:::volume-backups` and `/*`, secret key to `mc admin user add` on stdin only, bucket left unversioned (no `mc version enable|suspend`, so drop the template's L52 call and L82 dry-run line; print `mc version info`), anonymous none, policy attached once, `mc` stderr dropped and stdout (policy and version info) printed only when the call exits 0, fixed failure message, no output naming items. `shellcheck` clean.
- [ ] **Step 2: Create the vault item** after reading `2-k3s/13.t3code/env/vault-writes.md`: in one `sh -c`, generate the 20-character access key, 40-character secret key and 40-character restic password, build the login JSON (restic password as hidden custom field `restic-password`) and pass it with `vault create --input-env VAULT_DOCUMENT`. Tell the owner the item exists, by purpose.
- [ ] **Step 3: Commit** `feat(backup): MinIO setup for volume backups`.
- [ ] **Step 4: Owner steps** on `laptop-ts`, from a checkout of the PR 1 branch once it is pushed (Delivery), before PR 1 merges, after `bw sync`: put the Silo root credentials from `/mnt/mpara-tank-lan/silo/silo.env` into a vault login; run the script with `bw` unlocked and both env vars set. Wait for "MinIO ready".

### Task 2: Table, renderer, jobs and plumbing

**Files:**
- Create in `2-k3s/_volume-backup/`: `volumes.yaml`, `render.py`, `template/` (backup CronJob, maintenance CronJob, stop RBAC, NetworkPolicy, script ConfigMap), `backup.sh`, `maintenance.sh`, `tools/render.test.py`, `tools/backup.test.sh`, `README.md`
- Create (rendered) `volume-backup.yaml` and `volume-backup.enc.yaml` in `07.authentik-deployment/`, `08.servarr/_shared/backup/` (Secret in `08.servarr/_shared/secrets/`), `17.remote-pi/cpamanager/`, `35.discord/media/`, `35.discord/windmill/`, `36.home-assistant/`, `38.forgejo/`, `40.homelable/`
- Modify: owning kustomizations (`07.authentik-deployment`, `08.servarr`, `17.remote-pi`, `35.discord/media`, `35.discord/windmill`, `36.home-assistant`, `38.forgejo`, `40.homelable`) and their existing ksops generators; `2-k3s/11.argocd/apps/app-servarr.yaml` (add `RespectIgnoreDifferences=true` only), `app-discord.yaml`, `app-remote-pi.yaml`, `app-homelable.yaml`, `app-forgejo.yaml` (named replica ignores + the option); `.github/hooks/test-servarr-network-policies.py` (allow `volume-backup`); `.github/workflows/ci.yml` (`render.py --check`, `render.test.py`, `backup.test.sh`); `README.md` "Storage maintenance"; `2-k3s/08.servarr/navidrome/README.md`

**Interfaces:** rows `{namespace, pvc, selector, mode, deployment, replicas, stopWaitSeconds, downtimeBudgetSeconds, startupSeconds, reader: app|root-read, runAsUser, runAsGroup, start, callers: [{cron, timeZone}]}`, `exempt: [{namespace, pvc, reason}]`; `render.py [--check]`; `backup.sh` env `MODE`, `NAMESPACE`, `PVC`, `MOUNT`, `START` (HH:MM UTC), `IGNORE_START`, `DEPLOYMENT`, `REPLICAS`, `SELECTOR`, `STOP_WAIT`, `DOWNTIME_BUDGET`; repository URL built from `NAMESPACE` and `PVC`; `maintenance.sh` env `NAMESPACE`, `PVCS`.

- [ ] **Step 1: File-owner survey.** For each row whose app mounts the whole PVC, in the app pod (for rows whose app mounts subPaths, such as Tdarr, in a throwaway read-only pod running as `runAsUser: 0` with only `DAC_READ_SEARCH` added, on the app's node, mounting the whole PVC): `kubectl -n <ns> exec <pod> -c <container> -- find <mount> -xdev -path <mount>/lost+found -prune -o -exec stat -c '%u:%g %a' {} +`, saved to a file; check the `kubectl` exit status before tallying with `sort | uniq -c`. Rows with several owners, or files the app uid cannot read, get `reader: root-read`.
- [ ] **Step 2: Write the table** from the spec survey (12 live, 11 stop including Forgejo, 8 exempt) and Step 1. Selectors from each app's pod labels (authentik: worker). `stopWaitSeconds` = app grace + 30 (min 60). `startupSeconds` per the spec's rule (init and sidecar startup-probe limits added, plus the largest per-main-container sum of startup limit + readiness delay + period, + 30; min 60; qBittorrent 280), read from the Deployment YAML in git. `downtimeBudgetSeconds` qBittorrent 300. `callers` from the spec list plus any CronJob in any namespace of this repo (outside `13.t3code-work`) that calls the app; Forgejo gets `homelab-sync`.
- [ ] **Step 3: Write the failing tests.** `tools/render.test.py`:
  - `test_jobs_are_confined`: one PVC volume, read-only in volume and mount; no hostPath; no `fsGroup`; `readOnlyRootFilesystem`; capabilities exactly drop ALL, plus add `DAC_READ_SEARCH` only for `root-read`; podAffinity equals the row's app selector and the backup pod carries only the component label, never the app's labels; live rows `automountServiceAccountToken: false` and no RoleBinding for their ServiceAccount; maintenance CronJob mounts no PVC.
  - `test_stop_role_scope`: rules exactly `apps` `deployments/scale` `get`,`update` and `apps` `deployments` `get`, both with `resourceNames: [<deployment>]`, and `""` `pods` `list`.
  - `test_startup_covers_probes`: each row's `startupSeconds` is at least the spec's rule computed from the app's Deployment YAML in git (no SOPS render).
  - `test_schedule_window`: starts 02:00-03:40 UTC; ≤ 3 per 10 min; stop rows ≥ 10 min after the previous same-namespace start; no caller (converted to UTC for every day of a year) starts in [start, start + 2 min + downtimeBudget + 1.5 min + startup] inclusive; names ≤ 52.
  - `test_namespace_plumbing`: Secret file with a `sops` block; NetworkPolicy with no ingress and egress only kube-dns 53, Traefik 8443, and 10.0.0.51-53:6443 where stop rows exist; every rendered pod template carries the component label.
  - `test_argo_replica_ignores`: `app-servarr` keeps its broad Deployment `/spec/replicas` ignore and sets `RespectIgnoreDifferences=true`; `app-discord`, `app-remote-pi`, `app-homelable`, `app-forgejo` keep their existing ignores, add `/spec/replicas` for exactly their stop-app Deployments (with namespace where needed) and set the option.
  `tools/backup.test.sh` runs `backup.sh` and `maintenance.sh` under busybox `sh` and busybox tools, with fake `kubectl` and `restic` first on `PATH`; the fake `kubectl` prints an empty replica value at 0 and, on a `--current-replicas` mismatch, prints kubectl's real `error: Expected replicas to be <n>, was <m>` to stderr with a non-zero exit. Runner from `$TEST_RUNNER`: CI uses `docker run --rm --entrypoint sh -v ...` on the digest-pinned restic image; locally, pipe a tar of the test files into `/scripts/t3-run alpine:<same Alpine release> -- sh -c 'apk add --no-cache jq && tar x && sh tools/backup.test.sh'`. The unreadable-file case runs as uid 65534.
  - `test_live_success_tags_verified` (logs `new_snapshot_id`); `test_live_exit_3_forgets_then_retries`; `test_tag_without_change_fails`;
  - `test_stop_order` (call log: `--no-lock cat config`, unlock, start-time guard, read replicas, `scale --current-replicas=REPLICAS --replicas=0`, pods gone, manifest, restic, generation check, `scale --current-replicas=0 --replicas=REPLICAS`, tag); `test_new_repo_inits_before_scaling` (cat config exits 10 → init → unlock, all before any scale call);
  - `test_ordinary_error_after_stop_resumes_app` (manifest read error: resume scale called, exit non-zero); `test_resume_failure_exits_non_zero`;
  - `test_late_start_fails_without_scaling`; `test_early_start_fails_without_scaling`; `test_ignore_start_skips_window` (before and after the window); `test_concurrent_scale_change_not_overwritten` (`--current-replicas` rejected on stop: no resume, job fails; changed count on resume: left as found, job fails); `test_empty_replicas_read_as_zero` (exit 0 + empty = 0; non-zero exit = failed read); `test_stop_timeout_retries_until_definite`; `test_three_unclear_stops_fail_unresolved_without_copy`; `test_term_during_unclear_stop_reconciles_then_fails`; `test_resume_timeout_then_resumed_is_success`; `test_downtime_budget_expiry_resumes_and_forgets`; `test_terminal_pods_ignored`; `test_stale_exclusive_lock_does_not_block_probe` (fake `cat config` without `--no-lock` exits 11); `test_stop_wait_timeout_fails_and_resumes`;
  - `test_term_during_hash_resumes_app`, `test_term_during_restic_resumes_app` (fake child ignores TERM; KILL after 10 s; resume scale within 60 s; exit non-zero);
  - `test_generation_change_resumes_then_forgets`; `test_restic_exit_3_fails_and_forgets`; `test_forget_skipped_without_id`;
  - `test_wrong_starting_replicas_fails_without_scaling`;
  - `test_manifest_entries` (`.` root entry, files, dirs, symlinks with type, sha256, link target, uid, gid, mode; a FIFO fixture is skipped; `lost+found` absent; unreadable file fails);
  - `test_maintenance_order` (cat config, unlock, check, the two forgets, then `prune`; failed check skips all three).
- [ ] **Step 4: Run both.** Expected: FAIL.
- [ ] **Step 5: Implement** `render.py` (deterministic, `--check`, embeds `backup.sh` and `maintenance.sh` into the ConfigMap), the template, `backup.sh` and `maintenance.sh` (POSIX `sh`, `shellcheck -s sh` clean, `timeout -k 1 10 kubectl --request-timeout=5s`, explicit kubeconfig as in `2-k3s/26.vaultwarden/scripts/backup.sh`, `kubectl scale --current-replicas` for stop and resume, start-time guard placed right before the stop, `restic init` only on `cat config` exit 10, `IGNORE_START=1` skips the start-time window, never the replica check). All CronJobs render `suspend: true` for PR 1. Update the five Applications, `test-servarr-network-policies.py`, README "Storage maintenance" (pause automation, suspend `backup-*`, drain, reverse) and the Navidrome README.
- [ ] **Step 6: Build the Secrets.** Per namespace, one `vault run` on the volume-backup login with `--username-env`, `--password-env` and `--field restic-password=...`; the child pipes the Secret YAML into `sops --encrypt --input-type yaml --output-type yaml --filename-override <path> /dev/stdin > <path>`. Fixed success line only.
- [ ] **Step 7: Run all tests,** plus `.github/hooks/test-servarr-network-policies.py`, `2-k3s/08.servarr/tools/manifests.test.py`, `2-k3s/35.discord/tools/manifests.test.py`, `2-k3s/36.home-assistant/tools/manifests.test.py`. Expected: PASS. Build each touched kustomization with `--enable-helm --enable-alpha-plugins --enable-exec` inside `vault run` on the SOPS age key item with `SOPS_AGE_KEY` mapped (AGENTS.md recipe), output discarded; expected exit 0.
- [ ] **Step 8: Commit** `feat(backup): nightly restic backups for truenas-iscsi volumes`.

### Task 3: Alerts

**Files:** Modify `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml` (group `volume-backup`; the all-CronJob failure rule near L1150-1177 excludes `owner_name=~"backup-.+"` in the table's namespaces only), `custom-alerts-tests.yaml`, `2-k3s/_volume-backup/tools/render.test.py`

**Interfaces:** consumes `kube_cronjob_info`, `kube_cronjob_created`, `kube_cronjob_spec_suspend`, `kube_cronjob_status_last_successful_time`, `kube_job_owner`, `kube_job_failed`, `kube_job_status_start_time`, `kube_persistentvolumeclaim_info`, `kube_deployment_status_replicas_available`. Produces `VolumeBackupOverdue`, `VolumeBackupFailed`, `VolumeBackupMissing`, `VolumeBackupSuspended` (`severity: warning`, `component: volume-backup`, runbook `2-k3s/_volume-backup/README.md`) and `StreamystatsDown`, `OpenclawMediaDown`, `OpenclawWindmillDown` in the `QbittorrentDown` pattern (`custom-alerts.yaml` L1722-1723, no `up` series).

- [ ] **Step 1: Write the failing promtool tests:** overdue 30 h after a success at t=1000 s (silent at 29 h); `backup-maintenance` overdue only after 8 days; never-succeeded CronJob 31 h old fires, 1 h old silent, suspended silent; latest failed Job per CronJob fires, older failure then success silent; generic rule silent for a failed `backup-x` Job in a table namespace and still fires for one in another namespace; `Unbacked truenas-iscsi volume alerts in any non-work namespace` (PVC in a namespace absent from the table fires; matched, exempt, `vaultwarden-data-pithari` and `t3code-work` PVCs silent); `Backup CronJob suspended for 72 hours alerts` (silent at 71 h); `StreamystatsDown` fires after 15 minutes at 0 available and stays silent with 1 available and no `up` series (the other two share its pattern); `Overdue silent while suspended within 30 h` (CronJob created 40 h ago, unsuspended 2 h ago, no success: silent).
- [ ] **Step 2: Run** the commands in the header of `custom-alerts-tests.yaml`. Expected: FAIL.
- [ ] **Step 3: Write the rules** with `namespace!~"t3code|t3code-work|mcp-hub-work"` on every selector; exemptions and stop-app Deployments as exact pairs.
- [ ] **Step 4: Run** `promtool check rules` and `promtool test rules`. Expected: PASS. Add `test_alert_lists_match_table` to `render.test.py`.
- [ ] **Step 5: Commit** `feat(observability): alert on missing, stale, failed or suspended volume backups`.

### Task 4: TrueNAS replicas and off-site freshness check

**Files:** Create `0-truenas/scripts/offsite-check.sh`, `.github/hooks/test-offsite-check.sh`; modify `.github/workflows/ci.yml` (after `test-keystatus-check.sh`), `README.md` "Storage maintenance" (one paragraph)

- [ ] **Step 1: Write the failing test** (fake `zfs`, `midclt`, `curl`, `date`; fake curl records argv and stdin): all fresh → exit 0, no post; replica 31 h old → one post naming it, exit 1, second run silent; Drive sync `SUCCESS` from `cloudsync.sync` without `dry_run` stores its finish time; a `SUCCESS` with `dry_run` true, `RUNNING` or `FAILED` job keeps the stored time; no stored time after 30 h of runs posts once; with a stored time, silent until 30 h after it, then posts once; recovery posts once; `zfs` or `midclt` failure posts once, exit 1; missing env exits 2; webhook URL never in curl argv.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement:** replicas via `zfs list -H -p -t snapshot -o creation -s creation -d 1 <ds> | tail -1`; Drive sync via `midclt call cloudsync.query '[["id","=",1]]' '{"select":["id","job"]}'`, storing `job.time_finished` only when `job.state == SUCCESS`, `job.method == "cloudsync.sync"` and `job.arguments[1].dry_run` is not true (the test fixture uses that shape); 30 h from the stored time; one state file per check; `jq` body as in `keystatus-check.sh`; `curl -K -` with the URL on stdin.
- [ ] **Step 4: Run.** Expected: PASS. Commit `feat(truenas): alert when replicas or the Drive sync go stale`.
- [ ] **Step 5: Owner yes, then apply:** create both `replicas` datasets; add `mpara-tank-lan/replicas` to snapshot task id 1's exclude and `pithari/replicas` to id 3's; create both replication tasks per spec; copy the script; hourly root cron `DISCORD_ENV_FILE=/mnt/mpara-tank-lan/scripts/discord-webhook.env /mnt/mpara-tank-lan/scripts/offsite-check.sh`; `replication.run` each and wait for SUCCESS. Query with `select` on non-secret fields only.
- [ ] **Step 6: Verify** per the spec's "Replicas" acceptance bullet; script exits 0.

### Task 5: Recovery kit and Drive restore scripts

**Files:** Create `.github/hooks/make-recovery-kit.sh`, `.github/hooks/test-make-recovery-kit.sh`, `2-k3s/_volume-backup/restore-from-drive.sh`; modify `.github/workflows/ci.yml`, `2-k3s/_volume-backup/README.md` ("Recovery after losing the homelab": Drive folder `/epaflix-offsite/minio`, rclone crypt with standard filename encryption, Silo image from `0-truenas/custom-apps/silo/docker-compose.yaml`, rebuild after key rotation, Google deletes an OAuth client unused for 6 months so a recovery may need a new one per rclone.org/drive "Making your own client_id")

**Interfaces:** `restore-from-drive.sh [--keep] [--new-client] <kit> <namespace>/<pvc> <scratch-dir> [snapshot-id]` (the run directory is always removed; `--keep` keeps only the `0700` wrapper with the verified restore directory; without a snapshot ID it lists verified snapshots and asks). Kit YAML keys `restic_password`, `minio_access_key`, `minio_secret_key`, `drive_sync_password`, `drive_sync_salt`, `drive_client_id`, `drive_client_secret`, `silo_root_user`, `silo_root_password`, `sops_age_key`.

- [ ] **Step 1: Write the failing test** with fake `bw` and fake `age` (records argv, saves stdin): plaintext reaches `age` only on stdin, with the ten keys; no fixture value in stdout, stderr or any argv; missing env var exits 2 before any `bw` call; failed verify deletes the output.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** both scripts per the spec ("Recovery kit", "From Drive"). `restore-from-drive.sh`: a swap check (zram whose `backing_dev` reads `none` or is absent on a confirmed zram device, never on a read error; or `crypt` on every backing path) and an encrypted-scratch check (btrfs members from `/sys/fs/btrfs/<fsid>/devices/`, ext4 or xfs from `findmnt --nofsroot -no SOURCE` only with an internal journal or log, any other type refused; `crypt` on every backing path of each; empty or unverifiable lists refused), a `noswap` private tmpfs mounted with `sudo` and unmounted in the trap, a fresh `mktemp -d` run directory and a sibling `0700` wrapper holding the restore directory for each run, `df` against `rclone size` of the crypt paths after login and against `restic stats --mode restore-size <id>` before restore, kit and rclone config on a private tmpfs (`--config`), both rclone remotes written with `printf` into that config, crypt passwords via `rclone obscure -` on stdin, replacement OAuth client accepted at a hidden prompt, token via `rclone --auto-confirm --config <tmpfs file> config reconnect` with nothing on stdin under a 10-minute timeout (stop on failure), no `rclone config create`; a check that no kit value appears in any rclone, restic or sudo argv or in any variable passed through `env -i`, Drive remote with `scope = drive.readonly`, copy `.minio.sys` and `volume-backups`, Silo detached (`docker run -d`, never `-t`) on `127.0.0.1` as the laptop user's uid/gid, data bind-mounted at `/data1` with `server /data1` and `MINIO_ROOT_USER_FILE`/`MINIO_ROOT_PASSWORD_FILE` bind-mounted from tmpfs; one `timeout 120 env -i ... restic --no-lock cat config` before any other restic call; every restic call through `env -i` (after `sudo` for privileged calls) holding only `PATH`, `HOME`, `RESTIC_REPOSITORY` (loopback Silo), `RESTIC_PASSWORD_FILE` and `AWS_SHARED_CREDENTIALS_FILE` on tmpfs, `--no-lock` on every read (fail if Silo does not answer), `verified` check on the ID, one `sudo env -i PATH=... HOME=... RESTIC_REPOSITORY=... RESTIC_PASSWORD_FILE=... AWS_SHARED_CREDENTIALS_FILE=... "$(command -v restic)" --no-lock --no-cache restore --verify --target "$restore_dir" <id>:<mount>`, with `sudo`, root uid/gid/mode applied from `restic ls --json` (mode from the `permissions` string, setgid and sticky included) in both modes, then for stop rows the manifest comparison under `sudo` skipping `lost+found`, all before the cleanup trap, which on every exit path removes the Silo container, the run directory, the whole tmpfs directory, and the `0700` wrapper with its restore directory (under `sudo`) unless `--keep` is set and every check passed, exiting non-zero if anything remains.
- [ ] **Step 4: Run.** Expected: PASS. Commit `feat(backup): recovery kit and restore-from-Drive scripts`.
- [ ] **Step 5: Owner step** on `laptop-ts`, from a checkout of the PR 1 branch once pushed: create a Google Cloud OAuth client (Desktop app) per rclone.org/drive "Making your own client_id" and store its ID and secret in the vault; then `bw sync` and run `make-recovery-kit.sh`, upload the file to Google Drive, delete the local copy.

### Task 6: Acceptance

**Files:** `2-k3s/_volume-backup/README.md` ("Restore one volume", "Restore from Google Drive") written in Task 2 from the spec; corrections after the drills go in a follow-up commit, results in the PR descriptions.

- [ ] **Step 1: Canary** per the spec, after the first PR syncs.
- [ ] **Step 2: Second PR:** `render.py` default `suspend: false`; check the rendered diff touches only `suspend`; owner merges; Argo syncs.
- [ ] **Step 3: First night** per the spec.
- [ ] **Step 4: In place on `homelable`** per the spec, including rollback readiness.
- [ ] **Step 5: From Drive:** the owner runs `restore-from-drive.sh` on `laptop-ts` with the drill snapshot ID after the next successful Drive sync and reports the comparison.
- [ ] **Step 6: Replicas** per the spec, the day after the first night.

### Delivery

- [ ] Rebase onto `origin/main`; after the owner's yes, push and open PR 1 (Tasks 1-5, CronJobs suspended); link it. The owner runs Task 1 Step 4 from the pushed branch before merge (the bucket must exist for the canary). After the canary, PR 2 (unsuspend), merged within a day so the first night follows.
- [ ] After each merge, Argo syncs (dry run first, as in AGENTS.md).
- [ ] Final report: live resources by name, test results, canary and first-night durations, exempt volumes (including `holyarrs-trial`), the homelable PV in the PVC's current `spec.volumeName` marked live and kept, and the other retained PV and zvol offered for deletion.
