# Volume Backups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Daily Velero file-system backups of every `truenas-iscsi` volume to MinIO, plus TrueNAS replication of the Immich and MinIO datasets to the other pool, with alerts and a tested restore.

**Architecture:** New Argo CD app `2-k3s/42.velero` renders the `vmware-tanzu/velero` chart through kustomize `helmCharts`, with SOPS secrets, a volume policy ConfigMap and an admission policy guarding the work namespaces. Two TrueNAS local replication tasks copy `pithari/immich` and `mpara-tank-lan/minio` across pools; a TrueNAS cron script alerts on stale replicas.

**Tech Stack:** Velero 1.18.2 (chart 12.2.5), velero-plugin-for-aws v1.14.x, kopia uploader, kustomize + ksops, Argo CD, PrometheusRule + promtool, TrueNAS middleware (`midclt`), bash.

**Spec:** `docs/superpowers/specs/2026-12-06-volume-backups-design.md`

## Global Constraints

- Never read, exec, copy or back up anything in namespaces `t3code-work`, `mcp-hub-work`, `t3code`.
- Velero chart `12.2.5` (Velero 1.18.2); AWS plugin `v1.14.x` (compatible with Velero 1.18.x per plugin README). Images pinned by digest.
- Bucket `velero-backups` on `https://minio.epaflix.com`, path-style.
- Secret `velero-repo-credentials`, key `repository-password`, must exist before Velero starts (else Velero creates it with `static-passw0rd`, `pkg/repository/keys/keys.go`).
- Schedules (UTC): `daily` 04:00 TTL 336h; `weekly` Sunday 04:15 TTL 1344h; `monthly` day 1 04:30 TTL 8760h. Chart names them `velero-daily`, `velero-weekly`, `velero-monthly`.
- Every schedule: `excludedNamespaces: [t3code-work, mcp-hub-work, t3code, velero]`, `excludedNamespaceScopedResources: [secrets]`, resource policy ConfigMap `velero-volume-policy`.
- Volume policy order: `storageClass [truenas-iscsi]` → fs-backup; `nfs: {}` → skip; `storageClass [local-path, gpu-local, media-storage]` → skip; `volumeTypes [emptyDir, hostPath, configmap, secret, projected, downwardAPI]` → skip.
- Replicas: `pithari/immich` → `mpara-tank-lan/replicas/immich` (raw, stays encrypted, 30 days); `mpara-tank-lan/minio` → `pithari/replicas/minio` (7 days). Exclude `mpara-tank-lan/replicas` from snapshot task 1 and `pithari/replicas` from task 3.
- No secret value in git, logs or chat. Credentials go through `vault run` into `sops`.
- Pushing, opening the PR, merging and Argo syncs need the owner's yes.

## Review Focus

1. A manual `velero backup create` with no namespace flags must be rejected, not silently copy the work namespaces. Test: Task 3 case `backup-all-namespaces-rejected`.
2. A Schedule edited later to drop `secrets` from the excludes must fail CI. Test: Task 2 `test_schedules_exclude_secrets`.
3. Velero running before `velero-repo-credentials` exists would encrypt with the static key. Test: Task 2 `test_repo_credentials_sync_before_velero` (sync wave of the Secret is lower than the Deployment).
4. A replica task that silently stops (disabled, deleted) must alert, not only a failed run. Test: Task 6 `stale replica alerts once, recovery notifies once`.
5. A new hand-made Secret in a backed-up namespace must not be lost silently on restore. Test: Task 5 `secrets-inventory.test.py` fails when a live Secret is missing from the README table.

---

### Task 1: MinIO bucket and user setup script (owner runs it)

**Files:**
- Create: `2-k3s/42.velero/minio-setup.sh`, `2-k3s/42.velero/minio-setup.test.py`
- Reuse: `2-k3s/25.fytorium/mc.Dockerfile` (reference it by path; do not copy)

**Interfaces:**
- Produces: bucket `velero-backups`, MinIO user whose access key is the username of vault item `velero - minio` (collection `homelab`), policy `velero-backups-rw`.

- [ ] **Step 1: Write the failing test** `minio-setup.test.py`, modelled on `2-k3s/25.fytorium/minio-setup.test.py` (throwaway MinIO container). Assertions:
  - `test_dry_run_prints_no_secrets`: `--dry-run` output contains `mc mb --ignore-existing velero/velero-backups` and masked keys only.
  - `test_velero_user_can_use_its_bucket`: with the app keys, put, get, list and delete in `velero-backups` succeed, and a multipart upload can be listed and aborted.
  - `test_velero_user_is_confined`: list, read, write and delete in another bucket fail.
  - `test_rerun_is_idempotent`: a second run exits 0 and attaches the policy once.
- [ ] **Step 2: Run** `python3 2-k3s/42.velero/minio-setup.test.py -v`. Expected: FAIL, script missing.
- [ ] **Step 3: Implement `minio-setup.sh [--dry-run]`** following the Fytorium script: admin login from vault item `MinIO Object Store` (folder Personal), app keys from `velero - minio`. Policy actions on `arn:aws:s3:::velero-backups` and `/*`: `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`, `s3:ListBucket`, `s3:GetBucketLocation`, `s3:ListBucketMultipartUploads`, `s3:ListMultipartUploadParts`, `s3:AbortMultipartUpload`. Versioning suspended, anonymous access none. Fixed failure message, provider output withheld.
- [ ] **Step 4: Run the test.** Expected: PASS.
- [ ] **Step 5: Add** `python3 2-k3s/42.velero/minio-setup.test.py -v` next to the Fytorium test in `.github/workflows/ci.yml` if that test runs there; otherwise leave CI unchanged.
- [ ] **Step 6: Commit** `feat(velero): MinIO bucket setup script for Velero backups`.
- [ ] **Step 7: Owner step.** Ask the owner to create vault item `velero - minio` in collection `homelab`, with a new access key as its username and a generated secret key as its password, then run `./2-k3s/42.velero/minio-setup.sh --dry-run` and `./2-k3s/42.velero/minio-setup.sh` from a LAN PC. Wait for "MinIO ready".

### Task 2: Velero app under Argo CD

**Files:**
- Create in `2-k3s/42.velero/`: `namespace.yaml`, `kustomization.yaml`, `helm-values.yaml`, `ksops-generator.yaml`, `velero-secrets.enc.yaml`, `volume-policy.yaml`, `tools/manifests.test.py`
- Create: `2-k3s/11.argocd/apps/app-velero.yaml`
- Modify: `2-k3s/11.argocd/apps/kustomization.yaml` (add `app-velero.yaml`), `.github/workflows/ci.yml` (add `python3 2-k3s/42.velero/tools/manifests.test.py -v` after the overlook line)

**Interfaces:**
- Consumes: Task 1 bucket and vault item `velero - minio`.
- Produces: namespace `velero`; Secrets `velero-cloud-credentials` (key `cloud`, AWS credentials file) and `velero-repo-credentials` (key `repository-password`); ConfigMap `velero-volume-policy` (key `policy.yaml`); Schedules `velero-daily|weekly|monthly`; Velero metrics Service scraped by a chart ServiceMonitor.

- [ ] **Step 1: Write the failing test** `tools/manifests.test.py`. It runs `helm template velero velero --repo https://vmware-tanzu.github.io/helm-charts --version 12.2.5 -n velero -f helm-values.yaml --include-crds` and loads `volume-policy.yaml`, `kustomization.yaml`, `velero-secrets.enc.yaml` (YAML only, no decryption). Tests:
  - `test_chart_pin`: kustomization pins chart `velero` `12.2.5`, `releaseName: velero`, `includeCRDs: true`; values set `upgradeCRDs: false`.
  - `test_node_agent_and_no_snapshots`: a DaemonSet `node-agent` exists mounting `/var/lib/kubelet/pods`; no `VolumeSnapshotLocation`; `configuration.uploaderType == kopia`; `configuration.defaultVolumesToFsBackup is True`.
  - `test_storage_location`: BackupStorageLocation provider `aws`, bucket `velero-backups`, config `s3Url: https://minio.epaflix.com`, `s3ForcePathStyle: "true"`, `region: minio`; credentials `existingSecret: velero-cloud-credentials`.
  - `test_schedules`: exactly `velero-daily` (`0 4 * * *`, ttl `336h0m0s`), `velero-weekly` (`15 4 * * 0`, `1344h0m0s`), `velero-monthly` (`30 4 1 * *`, `8760h0m0s`).
  - `test_schedules_exclude_work_namespaces`: each template's `excludedNamespaces` ⊇ `{t3code-work, mcp-hub-work, t3code, velero}` and `includedNamespaces == ["*"]`.
  - `test_schedules_exclude_secrets`: each template's `excludedNamespaceScopedResources` contains `secrets`.
  - `test_schedules_use_volume_policy`: each template's `resourcePolicy == {kind: configmap, name: velero-volume-policy}`.
  - `test_volume_policy_order`: parsed `policy.yaml` has `version: v1` and the four `volumePolicies` in the Global Constraints order with those actions.
  - `test_repo_credentials_sync_before_velero`: both Secrets in the encrypted file carry `argocd.argoproj.io/sync-wave: "-1"` and the encrypted file has a `sops` block; the Velero Deployment has no lower wave.
  - `test_images_pinned`: every rendered image (server, node-agent, plugin init container, kubectl) is pinned by `@sha256:` through the kustomization `images` list.
- [ ] **Step 2: Run** `python3 2-k3s/42.velero/tools/manifests.test.py -v`. Expected: FAIL, files missing.
- [ ] **Step 3: Write** `namespace.yaml`, `kustomization.yaml` (layout of `2-k3s/30.democratic-csi/kustomization.yaml`), `helm-values.yaml`, `volume-policy.yaml`, `ksops-generator.yaml`, `app-velero.yaml` (copy of `app-democratic-csi.yaml` with path `2-k3s/42.velero`, namespace `velero`, `syncOptions: [ServerSideApply=true, CreateNamespace=false]`). Values: `deployNodeAgent: true`, `snapshotsEnabled: false`, `upgradeCRDs: false`, plugin `velero/velero-plugin-for-aws:v1.14.<latest>` as init container mounting `/target`, `metrics.serviceMonitor.enabled: true`, schedules as tested, node-agent tolerations so it runs on every worker.
- [ ] **Step 4: Create vault item** `velero - repo password` with a generated value, following `2-k3s/13.t3code/env/vault-writes.md`.
- [ ] **Step 5: Build `velero-secrets.enc.yaml`** inside one `vault run` per item (`velero - minio`, `velero - repo password`, `sops-age-k3s-cluster`), writing the two Secrets in memory and piping into `sops --encrypt --input-type yaml --output-type yaml --filename-override 2-k3s/42.velero/velero-secrets.enc.yaml /dev/stdin`. The `cloud` key holds `[default]\naws_access_key_id=…\naws_secret_access_key=…`. Print only a fixed success line.
- [ ] **Step 6: Run the test.** Expected: PASS. Also `kustomize build --enable-helm --enable-alpha-plugins --enable-exec 2-k3s/42.velero` under `vault run --name sops-age-k3s-cluster` with output discarded; expected exit 0.
- [ ] **Step 7: Commit** `feat(velero): Velero app with file-system backups of truenas-iscsi volumes`.

### Task 3: Admission policy guarding the work namespaces

**Files:**
- Create: `2-k3s/42.velero/work-namespace-guard.yaml` (ValidatingAdmissionPolicy + Binding, `failurePolicy: Fail`, `validationActions: [Deny]`), `2-k3s/42.velero/work-namespace-guard.test.sh`
- Modify: `2-k3s/42.velero/kustomization.yaml` (add the resource)

**Interfaces:**
- Consumes: Velero CRDs from Task 2.
- Produces: policy `velero-work-namespace-guard` matching `velero.io` `backups`, `schedules`, `restores` on CREATE and UPDATE.

Rule, for Backup `spec`, Schedule `spec.template`, Restore `spec`: let `inc` be `includedNamespaces` (empty means all). Reject if `inc` contains any work namespace; reject if `inc` is empty or contains `*` and `excludedNamespaces` lacks any work namespace; for Restore also reject if a `namespaceMapping` key or value is a work namespace. Work namespaces: `t3code-work`, `mcp-hub-work`, `t3code`.

- [ ] **Step 1: Write** `work-namespace-guard.test.sh`: each case runs `kubectl apply --dry-run=server -f -` with an inline object in namespace `velero` and checks the exit code. Cases: `backup-all-namespaces-rejected` (no namespace fields), `backup-star-without-excludes-rejected`, `backup-includes-t3code-rejected`, `backup-star-with-excludes-accepted`, `backup-homelable-only-accepted`, `schedule-without-excludes-rejected`, `restore-mapping-into-t3code-work-rejected`, `restore-homelable-accepted`. Output one `PASS name` or `FAIL name` per case; exit 1 on any FAIL.
- [ ] **Step 2: Run it before merge.** The script first checks that CRD `backups.velero.io` exists and exits 1 with `velero CRDs not installed` otherwise, so a missing CRD never counts as a rejection. Expected now: FAIL with that message.
- [ ] **Step 3: Implement the policy** with CEL; use `has()` guards for absent fields.
- [ ] **Step 4: After merge and sync, run the test.** Expected: all PASS.
- [ ] **Step 5: Commit** `feat(velero): reject Velero objects that can reach the work namespaces`.

### Task 4: Alerts

**Files:**
- Modify: `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml` (new group `velero`), `2-k3s/10.observability/alertmanager-config/custom-alerts-tests.yaml`

**Interfaces:**
- Consumes: metrics `velero_backup_last_successful_timestamp{schedule}`, `velero_backup_failure_total{schedule}`, `velero_backup_partial_failure_total{schedule}`, `kube_deployment_created{namespace="velero",deployment="velero"}`.
- Produces: alerts `VeleroBackupOverdue`, `VeleroBackupFailed`, labels `severity: warning`, `component: velero`, runbook `2-k3s/42.velero/README.md`.

- [ ] **Step 1: Write the failing promtool tests:**
  - `Velero daily backup older than 30 hours is overdue`: last success at t=0, eval at 30h+6m fires `VeleroBackupOverdue`; at 29h silent.
  - `Velero that never succeeded is overdue once the deployment is 30 hours old`: no timestamp series, deployment created 31h ago, fires; created 1h ago, silent.
  - `Failed Velero backup alerts`: `velero_backup_failure_total{schedule="velero-daily"}` goes 0→1, fires `VeleroBackupFailed` with `schedule` label after `for: 5m`.
  - `Partially failed Velero backup alerts`: same with `velero_backup_partial_failure_total`.
  - `Steady Velero counters do not alert`: counters flat at 3 for 2h, silent.
- [ ] **Step 2: Run** the commands from the header of `custom-alerts-tests.yaml`. Expected: FAIL, rules missing.
- [ ] **Step 3: Write the two rules** following the Paperless backup rules' style; failure rule uses `increase(...[1h]) > 0`.
- [ ] **Step 4: Run** `promtool check rules` and `promtool test rules`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(observability): alert on overdue or failed Velero backups`.

### Task 5: Secrets left out of backups

**Files:**
- Create: `2-k3s/42.velero/README.md` (section "Secrets not in backups"), `2-k3s/42.velero/tools/secrets-inventory.test.py`

**Interfaces:**
- Produces: README table with columns `Namespace | Secret | Recreate from` (vault item name or repo command/file; never a value).

Live candidates found on 2026-12-06 (names only; Secrets with ownerReferences, Argo tracking, Helm release, cert-manager or service-account-token type excluded): `argocd/argocd-redis`, `argocd/sops-age`, `cert-manager/letsencrypt-dns-private-key`, `holyarrs-trial/holyarrs-trial-bootstrap|configarr|oidc`, `kube-system/aaaa-tripwire-ssh`, `kube-system/k3s-serving`, `kube-system/nebula-sync`, `mcp-hub-homelab/mcp-hub-gmail|mcp-hub-google-upstream|mcp-hub-instance|mcp-hub-searxng|mcp-hub-skills|skills-git`, `observability/kube-prometheus-stack-admission`, `postgres-system/postgres-app-user|postgres-superuser`, `t3code-homelab/t3-build-kubeconfig|t3-runtime-grants|t3-runtime-inputs|vaultwarden-agent`, `tailscale/subnet-router-state`. `holyarrs-trial` has no manifests in the repo.

- [ ] **Step 1: Write** `secrets-inventory.test.py`: reads Secret metadata only (`kubectl get secrets -A -o json`, drops `data` before use), skips namespaces `t3code-work`, `mcp-hub-work`, `t3code`, `velero`, applies the filter above, and fails listing any `namespace/name` missing from the README table. Not in CI (needs the cluster).
- [ ] **Step 2: Run it.** Expected: FAIL, README missing.
- [ ] **Step 3: For each candidate,** read the files that reference it (`rg -l <name> --glob '!*.enc.yaml'`) and write its row. Rows for Secrets regenerated by their controller (`k3s-serving`, `kube-prometheus-stack-admission`, `letsencrypt-dns-private-key`, `subnet-router-state`) say what regenerates them and what that costs (for example, Tailscale re-auth). If no recreate path exists (expected for `holyarrs-trial`), write "no recreate path" and list it for the owner in the final report.
- [ ] **Step 4: Run the test.** Expected: PASS.
- [ ] **Step 5: Commit** `docs(velero): list Secrets a restore must recreate`.

### Task 6: Photo and MinIO replicas on TrueNAS

**Files:**
- Create: `0-truenas/scripts/replica-age-check.sh`, `.github/hooks/test-replica-age-check.sh`
- Modify: `.github/workflows/ci.yml` (add `./.github/hooks/test-replica-age-check.sh` after `test-keystatus-check.sh`), `README.md` section "Storage maintenance" (one paragraph on the replicas)

**Interfaces:**
- Produces: TrueNAS datasets `mpara-tank-lan/replicas`, `pithari/replicas`; two replication tasks; cron job running `/mnt/mpara-tank-lan/scripts/replica-age-check.sh` hourly as root with `DISCORD_ENV_FILE=/mnt/mpara-tank-lan/scripts/discord-webhook.env`.

- [ ] **Step 1: Write** `test-replica-age-check.sh` in the style of `.github/hooks/test-keystatus-check.sh`, with fake `zfs`, `curl` and `date` on `PATH`. Cases: `fresh replicas exit 0 and post nothing`; `stale replica alerts once` (newest snapshot 31h old: one high-priority post naming the dataset, exit 1, second run posts nothing); `recovery notifies once`; `missing dataset alerts` (zfs fails: one post, exit 1); `missing Discord env exits 2`.
- [ ] **Step 2: Run it.** Expected: FAIL, script missing.
- [ ] **Step 3: Implement** `replica-age-check.sh`: datasets `mpara-tank-lan/replicas/immich` and `pithari/replicas/minio`, threshold 30h, newest snapshot from `zfs list -H -p -t snapshot -o creation -s creation -d 1 <ds> | tail -1`, one state file per dataset, `notify()` copied from `keystatus-check.sh`.
- [ ] **Step 4: Run the test.** Expected: PASS. Commit `feat(truenas): alert when a replica dataset goes stale`.
- [ ] **Step 5: Confirm the raw-send option.** Run `ssh truenas sudo -n midclt call replication.query` and read the replication task schema (`midclt call core.get_methods` entry for `replication.create`) and `zettarepl` for the field that sends encrypted datasets raw. If none exists, stop and report to the owner before creating any task.
- [ ] **Step 6: Owner yes, then apply on TrueNAS:** create datasets `mpara-tank-lan/replicas` and `pithari/replicas`; add them to the excludes of snapshot tasks 1 and 3; create task `immich to mpara` (`pithari/immich` → `mpara-tank-lan/replicas/immich`, transport LOCAL, periodic snapshot task 3, retention SOURCE, raw) and task `minio to pithari` (`mpara-tank-lan/minio` → `pithari/replicas/minio`, LOCAL, task 1, retention SOURCE); copy the script to `/mnt/mpara-tank-lan/scripts/`; create the hourly cron job. Run both replication tasks once (`replication.run`) and wait for SUCCESS.
- [ ] **Step 7: Verify:** `zfs list -t snapshot -r` shows the source's snapshots on both targets; `zfs get keystatus,encryption mpara-tank-lan/replicas/immich` shows `aes-256-gcm`; the script exits 0.

### Task 7: Restore tests and runbook

**Files:**
- Modify: `2-k3s/42.velero/README.md` (sections "Restore into a scratch namespace", "Restore in place", "Check the replicas")

**Interfaces:**
- Consumes: a completed `velero-daily` backup containing namespace `homelable` (volume `homelable-data-pithari`).

- [ ] **Step 1: Wait for the first `velero-daily` run** after merge and sync. Check `velero backup get` shows `Completed` with 0 errors and the backup log lists `homelable-data-pithari`. Record start and end time; if it ends after 04:50 UTC, report to the owner (spec: move schedules earlier).
- [ ] **Step 2: Scratch restore:** restore `homelable` with `--namespace-mappings homelable:homelable-restore-test`, excluding `ingresses`, `ingressroutes.traefik.io`, `cronjobs` and cluster-scoped resources. Compare `find <mount> -type f | wc -l` and a sorted `sha256sum` list between the live and restored volumes via `kubectl exec`. Expected: identical, allowing only files changed after the backup time. Delete namespace `homelable-restore-test` and its released PV.
- [ ] **Step 3: In-place restore (owner approved downtime):** record the checksum list; remove `automated` from Applications `app-of-apps` and `homelable`; scale homelable to 0; delete PVC `homelable-data-pithari`; restore only `persistentvolumeclaims` and `persistentvolumes` for namespace `homelable` from the same backup; scale back; restore `automated` exactly as before. Expected: checksums match the backup; app answers on its URL.
- [ ] **Step 4: Replicas:** read one file from the newest snapshot of `pithari/replicas/minio` and of `mpara-tank-lan/replicas/immich` (key loaded only for the check, then unloaded) and compare `sha256sum` with the source snapshot of the same name.
- [ ] **Step 5: Write the three README sections** with the exact commands used.
- [ ] **Step 6: Commit** `docs(velero): restore runbook, tested on homelable`.

### Delivery

- [ ] Rebase onto `origin/main`, push branch and open one PR after the owner's yes. Link it.
- [ ] After the owner merges, sync `velero` through Argo (dry run first, as in AGENTS.md) and run Task 3 Step 4, then Task 7.
- [ ] Final report: live resources by name, test results, the first backup's duration and size, Secrets with no recreate path.
