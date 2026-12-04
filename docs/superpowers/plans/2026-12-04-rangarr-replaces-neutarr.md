# Rangarr replaces Neutarr and radarr-missing-search: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One upstream container, Rangarr, does the scheduled missing-item searches for Sonarr and Radarr. Neutarr, the `radarr-missing-search` CronJob and the Neutarr drift check go away, and so does the custom code they need.

**Architecture:** Rangarr 0.11.0 (`judochinx/rangarr`, MIT) runs as a one-replica Deployment in `servarr`. It is configured only through environment variables and reads the Sonarr and Radarr API keys from the existing `unpackerr-secret`. It keeps no state. Each hour it reads `/wanted/missing`, skips items whose `lastSearchTime` falls inside the retry window and sends a search command. It listens on no port, so it needs no Service, NetworkPolicy, IngressRoute, DNS record or Authentik app.

**Tech stack:** Kustomize, Argo CD (`servarr`, `maintenance`, `observability`, `authentik`: auto-sync, prune, selfHeal), SOPS/KSOPS, Loki ruler, Renovate.

**Spec:** this document. Evidence comes from the 2026-12-04 investigation: git history (#131, #1028, #1225, #1228, #1908, #1928, #2645), live reads of `servarr`, and the Rangarr v0.11.0 source.

## Current state (live, 2026-12-04)

| Component | What it does today |
| --- | --- |
| `deploy/neutarr` (`iampuid0/neutarr:1.11.1`) | Sonarr missing hunt only: 1 season pack per hour, monitored only, future episodes skipped. Radarr, Lidarr, Swaparr and every upgrade hunt are off. In the last 48h every cycle logged `Found 0 unprocessed seasons with missing episodes out of 22`, so it searched nothing. |
| `cronjob/radarr-missing-search` | Daily at 05:20. 3 movies per run, `monitored && !hasFile && isAvailable`. Custom Python script. Reuses `unpackerr-secret/UN_RADARR_0_API_KEY`. |
| `cronjob/neutarr-config-drift` plus alert `NeutarrConfigDriftCheckFailed` | Weekly comparison of the SOPS seed with live `/config`. Exists only because Neutarr rewrites its own config. |
| Authentik blueprint | `neutarr-proxyprovider`, `neutarr-admins-binding`, `neutarr-servarr-binding` (absent), and a `neutarr` entry in the embedded outpost's provider list. The `neutarr` application itself is not in the blueprint. |
| Radarr | 14 monitored missing movies, 9 with `lastSearchTime`. |
| Sonarr | 398 monitored missing episodes. |

## Global constraints

- The repo is public. No secrets, employer names or internal endpoints in files. API keys come only from `secretKeyRef`. Decrypted SOPS files live only in a `mktemp -d` directory with mode 700 and are deleted after use.
- Image is pinned in `2-k3s/08.servarr/kustomization.yaml` `images:`: `judochinx/rangarr` `newTag: 0.11.0@sha256:056f2f952345866604a22dd2eb28ab6ff87f9b7dc379b9c53ea22876b56c4c75`. Docker Hub `0.11.0` and `latest` both resolve to this digest.
- Pod securityContext: `runAsNonRoot: true`, `runAsUser: 65532`, `runAsGroup: 65532`. The image sets `USER nonroot` by name, so the UID must be explicit. Container: `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`.
- Behaviour parity: missing searches only, upgrade searches off.
- One PR. Argo applies it on merge. Live steps outside Argo (scratch dry run, CronJob deletion, Pi-hole push, PV cleanup) each need the owner's yes. Exception: the owner pre-approved one manual `authentik-blueprint-check` Job run after the `authentik` sync (2026-12-04).
- Commit only the paths each task names. The worktree may hold unrelated untracked files.

## Precondition

- **P1.** Since 2026-12-04 05:35 UTC the `authentik-blueprint-check` CronJob fails, so Argo app `authentik` shows Degraded. The cause is `server dry-run: authentik refused the check credential (403)`. The blueprint itself is not the problem: the check credential lacks permission. The first failure came two hours after Renovate moved Authentik to 2026.11.0 (9060b59b, 03:25 UTC). The 403 is DRF's generic text and doesn't name a model, so the endpoint's permission gate probably changed in that release. The owner chose to fix it in a separate PR before this one merges (2026-12-04). Done in #2647: the role lacked `authentik_blueprints.add_blueprintinstance` and the user-login-stage permissions. A manual check Job passed after the merge.

## Decisions

- **D1. Scope.** Remove Neutarr, `radarr-missing-search`, `neutarr-config-drift`, `NeutarrConfigDriftCheckFailed`, the `neutarr-config-seed` Secret, the `neutarr.epaflix.com` route, DNS records and Authentik entries. Keep `sonarr-alias-search`, `seadexarr`, `sonarr-regrab-census` and Cleanuparr. Rangarr does not do their jobs.
- **D2. Secrets.** Reuse `unpackerr-secret` keys `UN_SONARR_0_API_KEY` and `UN_RADARR_0_API_KEY`. No new SOPS file. Deployment annotation `secret.reloader.stakater.com/reload: "unpackerr-secret"`.
- **D3. Settings.** Only values that differ from Rangarr's defaults. The run interval (`run_interval_minutes`) stays at its 60-minute default, and the stagger between commands stays at its 30-second default.

  | Env | Value | Why |
  | --- | --- | --- |
  | `TZ` | `Europe/Oslo` | Same as every servarr app. |
  | `RANGARR_CONFIG_SOURCE` | `env` | No config file or volume. |
  | `RANGARR_GLOBAL_MISSING_BATCH_SIZE` | `2` | `_allocate_slots` (`main.py:74`) treats it as a global limit and sorts equal-weight instances by name. With `1`, Radarr would win every slot until its eligible list was empty. With `2`, each instance gets one slot when both have work. When only one has work, it gets both. |
  | `RANGARR_GLOBAL_UPGRADE_BATCH_SIZE` | `0` | Parity. |
  | `RANGARR_GLOBAL_RETRY_INTERVAL_DAYS_MISSING` | `7` | Neutarr's processed list expired after 7 days. |
  | `RANGARR_GLOBAL_SEASON_PACKS` | `true` | Neutarr used season packs. Airing seasons fall back to one search per episode. |
  | `RANGARR_INSTANCE_0_*` | `Sonarr`, `sonarr`, `http://sonarr:8989`, key from D2 | |
  | `RANGARR_INSTANCE_1_*` | `Radarr`, `radarr`, `http://radarr:7878`, key from D2 | |

- **D4. Search rate.** Rangarr sends at most 2 commands per cycle. With one cycle an hour that is 48 a day, plus 2 more each time the pod restarts, because a new process runs a cycle at once.
  - Radarr: today 3 movies a day. With Rangarr, up to 24 a day while Sonarr has work, and up to 48 when it has none.
  - Sonarr: today up to 24 season searches a day. With Rangarr, up to 24 while Radarr has work, and up to 48 when it has none.

  Task 1 measures N, the backlog eligible at dry-run time. Without restarts, the first week searches at most 336 of it, and clearing it takes about N/2 hours. Items that age past the 7-day window become eligible again after that. Each command still fans out to every indexer the *arr app has enabled. The owner approves these numbers before merge.
- **D5. Observability.** The new group `rangarr` goes at the end of `loki-log-alerts.yaml`, after `cluster-fatal`, so `test-log-pipeline-regexes.sh` still finds `ServarrErrorSpike`'s pipeline. `ServarrErrorSpike` does not see Rangarr: its regex wants `+01:00`, Rangarr prints `%z` (`+0100`), and a failed cycle logs only a few errors against a threshold of 25 in 5 minutes. A healthy cycle logs none. Two rules, both `severity: warning`, `component: servarr`:
  - `RangarrStalled`: `absent_over_time({namespace="servarr", container="rangarr"} |= "--- Cycle complete" [3h])`, `for: 15m`. Fires when the pod is gone, crash-looping or stuck. Rangarr has no port, so it can't have a readiness probe, and a `kube_deployment_status_replicas_available` rule would miss a crash loop. Kube-prometheus default rules (`KubePodCrashLooping`) also cover crash loops.
  - `RangarrErrors`: `sum(count_over_time({namespace="servarr", container="rangarr"} |= "[ERROR]" [2h])) > 0`. Catches the one-time `Skipping instance.` at start (`main.py:588`), and fetch or search-command failures mid-cycle, which `arr.py` catches and logs while the cycle still completes. The description says: a dropped instance stays dropped until `kubectl -n servarr rollout restart deploy/rangarr`, and the alert resolving after 2h does not mean the instance came back.
  - Rangarr gives each instance only 3 connection attempts, 10s apart, at start. A node reboot that restarts Rangarr and Sonarr together would drop Sonarr routinely. An init container `wait-for-arrs` (`busybox:1.36`, already used in servarr) loops `wget -q -T 5 -O /dev/null http://sonarr:8989/ping && wget -q -T 5 -O /dev/null http://radarr:7878/ping` every 10s until both succeed. `/ping` needs no API key, and both return 200 today. Once running, Rangarr keeps an instance that fails mid-cycle and retries it the next hour.
- **D6. CronJob removal.** `2-k3s/maintenance/kustomization.yaml:56-62` puts `Prune=false` on every CronJob, on purpose (#2645). Argo will not delete `radarr-missing-search` or `neutarr-config-drift`, but it will prune their script ConfigMap and the seed Secret, so a leftover run would fail. Right after the `maintenance` sync, the owner approves `kubectl -n servarr delete cronjob radarr-missing-search neutarr-config-drift`.
- **D7. Storage.** Argo prunes PVC `neutarr-config-pithari`. Before merge, the owner approves that prune and the bound PV's `persistentVolumeReclaimPolicy` is re-read (it was `Retain` on 2026-12-04). Deleting the Released PV and its zvol is a later owner step.
- **D8. Authentik.** Use the repo's retire pattern. In the encrypted blueprint, set `neutarr-proxyprovider` to `state: absent` with `identifiers` only, no `attrs` (`check_authentik_blueprint.py:267` rejects `attrs` on an absent entry, and #940 showed the delete is then skipped). Remove `neutarr-admins-binding` and `neutarr-servarr-binding`. Remove the `neutarr` line from the embedded outpost's `providers` list in the same edit. A `!Find` that resolves to nothing makes the whole blueprint no-op (#1228). Add an `authentik_core.application` entry with id `neutarr-application`, `state: absent` and identifiers `slug: neutarr` only, the same way `cleanuparr-application` was retired.

  The edit runs from the repo root as one `set -euo pipefail` script inside one `vault run --name sops-age-k3s-cluster`. `vault run` discards stdout, so results go to `"$r"/result`, where `r` is a `mktemp -d -p .` directory made before the run and passed as an argument: `vault run … -- bash <script> "$r"`.
  1. Create a mode-700 `mktemp -d` directory `t` outside the worktree. Before anything else, install `trap 'shred -u "$t"/* 2>/dev/null || :; rm -rf -- "$t"' EXIT`.
  2. `sops -d --output "$t"/bp.orig.yaml <tracked path>`, then `cp "$t"/bp.orig.yaml "$t"/bp.yaml`.
  3. Edit `"$t"/bp.yaml` with a Python text edit. It asserts that it changed exactly one provider block, two binding blocks, one outpost `providers` line, and added one application entry. If any count is wrong it exits non-zero. It writes the counts to `"$r"/result`.
  4. Run `python3 2-k3s/07.authentik-deployment/files/check_authentik_blueprint.py --path <tracked path> < "$t"/bp.yaml`. It must exit 0.
  5. `rc=0; cmp -s "$t"/bp.orig.yaml "$t"/bp.yaml || rc=$?; [ "$rc" -eq 1 ] || exit 1`. Exit 1 means the files differ. 0 (no edit) and 2 (comparison failed) both stop the script. Fresh ciphertext always differs, so only the plaintext comparison proves the edit happened.
  6. Run `sops encrypt --filename-override <tracked path> --output "$t"/bp.enc.yaml "$t"/bp.yaml`, then `mv "$t"/bp.enc.yaml <tracked path>`.
  7. `echo ok >> "$r"/result`.

  Success means `vault run` reports exit code 0 and `"$r"/result` ends with `ok`. Anything else is a failure, and the tracked file is unchanged unless step 6 ran. The script prints nothing else. The plaintext holds a token. Delete `r` afterwards.
- **D9. Renovate.** Every Rangarr update needs review, following the existing manual-image convention (Seerr, Streamystats). Reason: Rangarr is 0.x, minor releases have broken config before (0.2.0, 0.9.0), and a renamed env var could silently fall back to defaults (batch 20, upgrades 10). It releases about every two months. Add a package rule with a `description`, `matchFileNames: ["2-k3s/08.servarr/kustomization.yaml"]`, `matchDatasources: ["docker"]`, `matchPackageNames: ["judochinx/rangarr"]`, `automerge: false`. Add `judochinx/rangarr` to the `manual` set in `.github/hooks/test-servarr-renovate.mjs`, and add a row to the exceptions table in `docs/servarr-image-pins.md`. Three parts of that regression check are already stale on main, and this PR fixes them so the check can run:
  - The test expects `ghcr.io/haveagitgat/tdarr` and `ghcr.io/haveagitgat/tdarr_node` to auto-merge, but `.github/renovate.json:266-271` disables that. Add both to the `manual` set. The production rule stays.
  - `test-servarr-renovate.mjs:49` asserts `platformAutomerge === false`. f51677e6 set it to `true` today, so assert it equals the config's `platformAutomerge`.
  - The pins doc's install line reads `newTag` from `2-k3s/12.renovate/kustomization.yaml`, which now holds only the Mend chart. Read the version with `kubectl -n renovate exec deploy/renovate -- renovate --version` (44.262.1 on 2026-12-04), and fail if it is empty. Update the header comment on `test-servarr-renovate.mjs:1` to match.
- **D10. Rollback.** Revert the PR except `authentik-iac-blueprint.enc.yaml`. Restoring the old blueprint would bring back bindings that `!Find` the deleted `neutarr` application, so the whole blueprint would no-op (#1228). Argo recreates Neutarr and both CronJobs. Neutarr gets a fresh PVC seeded from the restored SOPS seed, so search behaviour returns. Runtime state not in the seed (history, tallies) does not come back. Neutarr's web UI stays behind a forward-auth gate with no provider until a follow-up blueprint PR declares the provider, application and admin binding. With the owner's yes, re-push Pi-hole.

## Review focus

1. **Season-pack retry.** Sonarr must update `lastSearchTime` on every episode of a season after a `SeasonSearch`. Otherwise a season would be searched every hour. Verified on live Sonarr 4.0.20 (2026-12-04), using the season packs Neutarr sent. In 19 of the 20 seasons with several missing episodes, every missing episode has the same `lastSearchTime` to the second. The 20th season has one episode with no `lastSearchTime`, and that episode aired after the season was last searched. Task 4 Step 3 confirms this again on Rangarr's first search.
2. **Sonarr or Radarr down when Rangarr starts.** `wait-for-arrs` holds the pod in Init, so no cycle runs and `RangarrStalled` fires after 3h (Task 3 fixture). If an instance passes `/ping` but fails Rangarr's API check, Rangarr drops it and `RangarrErrors` fires (Task 3 fixture).
3. **An instance restarts while Rangarr runs.** The fetch fails, Rangarr logs `[ERROR]` and keeps the instance for the next cycle. `RangarrErrors` fires once and resolves.
4. **Nothing eligible.** The cycle sends nothing but still logs `--- Cycle complete` (`main.py:544`), so `RangarrStalled` stays quiet.
5. **Radarr `isAvailable`.** Rangarr skips `isAvailable: false` and accepts a record with no such field (`arr.py:551`). The old CronJob rejected a missing field. Task 1 compares the counts.

---

### Task 1: Pre-merge dry run (scratch, owner-approved)

Result (2026-12-04): `Instances: 2`, no errors. N = 1, a single Sonarr season pack. Radarr A = 0, B = 0, absent total = 0, C = 7. Neutarr and the CronJob had searched all 7 available movies within the last 3 days. The owner approved D4.

Nothing is committed. It measures the backlog and checks the D3 settings against live data.

- [ ] **Step 1:** With the owner's yes, write a Pod manifest to a `mktemp -d -p .` directory. Use the Task 2 pod spec: init container, securityContext, D2 `secretKeyRef`s and D3 env. Set `namespace: servarr` and the full image `judochinx/rangarr:0.11.0@sha256:056f2f952345866604a22dd2eb28ab6ff87f9b7dc379b9c53ea22876b56c4c75`, because a raw apply skips Kustomize. Name it `rangarr-dryrun`, label it `app: rangarr-dryrun`, and set `restartPolicy: Never`. Override `RANGARR_GLOBAL_DRY_RUN=true`, `RANGARR_GLOBAL_MISSING_BATCH_SIZE=-1` and `RANGARR_GLOBAL_STAGGER_INTERVAL_SECONDS=1`. Apply it with `kubectl apply -f`.
- [ ] **Step 2:** Wait for the first `--- Cycle complete` line, then save `kubectl -n servarr logs rangarr-dryrun` into the temp directory. Expect:
  - the start line shows `Instances: 2`, and no line contains `Skipping instance`
  - a `Total search batch: N item(s)` line. N is the backlog eligible now (D4). If the line is missing, there were no candidates.
  - season items titled `… Season NN` (SeasonSearch) and episode items titled `SxxEyy` (EpisodeSearch for airing seasons)
  - no `[ERROR]`
- [ ] **Step 3:** Count Radarr's own parity set with a read-only call. Inside the radarr container, read the API key from `/config/config.xml` and call `GET /api/v3/wanted/missing?monitored=true&pageSize=1000`. Print only counts:
  - A: `isAvailable == true` and no `lastSearchTime` in the last 7 days
  - B: `isAvailable` absent and no `lastSearchTime` in the last 7 days
  - the total with `isAvailable` absent
  - C: the old CronJob's set from `GET /api/v3/movie`, using `monitored && !hasFile && isAvailable` exactly as the CronJob does, with no retry filter

  A and B come from `/wanted/missing`, read across all pages. Expect Rangarr's Radarr candidate count to equal A + B. Report any record with `isAvailable` absent to the owner as a parity difference.
- [ ] **Step 4:** Show the owner N, the instance split, the Step 3 counts and the D4 ceilings. Get approval for D4.
- [ ] **Step 5:** `kubectl -n servarr delete pod rangarr-dryrun` (this pod only), then delete the temp directory. The PR body records counts, not titles.

### Task 2: Add Rangarr, remove Neutarr and both CronJobs

**Files:**
- Create: `2-k3s/08.servarr/rangarr/rangarr.yaml`. Deployment `rangarr`: `replicas: 1`, `strategy: Recreate`, labels `app: rangarr`, the D2 annotation, the D5 init container `wait-for-arrs`, D3 env, the securityContext from Global constraints, requests `cpu: 10m, memory: 64Mi`, limit `memory: 256Mi`.
- Modify: `2-k3s/08.servarr/kustomization.yaml`. Replace the four `neutarr/*` resources with `rangarr/rangarr.yaml`. Replace the `iampuid0/neutarr` image entry with the `judochinx/rangarr` pin.
- Delete: `2-k3s/08.servarr/neutarr/` (4 files) and `2-k3s/08.servarr/_shared/secrets/neutarr-config-seed.enc.yaml`. Drop the seed's entry from `_shared/secrets/ksops-generator.yaml`.
- Delete: `2-k3s/maintenance/neutarr-config-drift-cronjob.yaml` and `2-k3s/maintenance/radarr-missing-search-cronjob.yaml`, and drop both from `2-k3s/maintenance/kustomization.yaml`.
- Modify: `2-k3s/07.authentik-deployment/authentik-iac-blueprint.enc.yaml` with the D8 script.
- Modify: `1-proxmox/pihole/dnsmasq.d/10-epaflix.conf` and `1-proxmox/pihole/unbound.conf.d/no-aaaa-leak.conf`. Drop the `neutarr.epaflix.com` lines.
- Modify: `README.md:128`. Remove `neutarr` from the storage-maintenance scale list. Don't add `rangarr`, which has no volume.
- Modify: `docs/servarr-image-pins.md:38`. Change "Neutarr already has a release pin" to Rangarr.
- Modify: `.github/renovate.json`, `.github/hooks/test-servarr-renovate.mjs` and `docs/servarr-image-pins.md` (D9).

- [ ] **Step 1:** Make the changes above.
- [ ] **Step 2:** Through `vault run --name sops-age-k3s-cluster …`, run `bash .github/hooks/render-tier.sh <tier> true` for `2-k3s/08.servarr`, `2-k3s/maintenance` and `2-k3s/07.authentik-deployment`. It adds `--enable-helm` and shreds the render. Expect exit 0 for each.
- [ ] **Step 3:** Run `python3 .github/hooks/test-servarr-network-policies.py`, `python3 2-k3s/08.servarr/tools/manifests.test.py -v`, `./.github/hooks/check-sops-encrypted.sh --full-tree`, `./.github/hooks/test-check-authentik-blueprint.sh` and `bash 1-proxmox/pihole/push.test.sh`. Then run the Renovate regression check as fixed in D9, with the install in a `mktemp -d` directory. Expect all to pass, including `PASS judochinx/rangarr`.
- [ ] **Step 4:** Commit `feat(servarr): Rangarr replaces Neutarr and the Radarr missing-search CronJob`.

### Task 3: Alerts

**Files:**
- Modify: `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml`. Delete group `neutarr-config-drift` (lines 381-399), and drop `neutarr-config-drift|` from the `owner_name=~` regex at line 1219.
- Modify: `2-k3s/10.observability/alertmanager-config/custom-alerts-tests.yaml`. Delete any `NeutarrConfigDriftCheckFailed` cases.
- Modify: `2-k3s/10.observability/alertmanager-config/loki-log-alerts.yaml`. Add group `rangarr` at the end, with `RangarrStalled` and `RangarrErrors` (D5).
- Modify: `.github/hooks/fixtures/log-alert-rules.yaml`. Every case has `namespace: servarr`, `container: rangarr`, `entries:` equal to its line count, and single-quoted lines. Append four cases at the end of the file:

  | Case | `alert` | Lines | `fires` | `slot_minutes` |
  | --- | --- | --- | --- | --- |
  | `rangarr-error-fires` | `RangarrErrors` | `'2026-12-04T10:00:00+0100 [ERROR] [Sonarr] Could not connect after 3 attempts. Skipping instance.'`, `'2026-12-04T10:00:01+0100 [INFO] --- Starting search cycle ---'` | `true` | 150 |
  | `rangarr-info-quiet` | `RangarrErrors` | the Starting line, `'2026-12-04T10:00:02+0100 [INFO] --- Cycle complete (missing, upgrade). Next: missing in 60m, upgrade in 60m. ---'` | `false` | 150 |
  | `rangarr-cycling-quiet` | `RangarrStalled` | the Starting line, the Cycle complete line | `false` | 240 |
  | `rangarr-stalled-fires` | `RangarrStalled` | the Starting line only | `true` | 240 |

- [ ] **Step 1:** Make the changes above.
- [ ] **Step 2:** Run both promtool shards as in `.github/workflows/ci.yml:340-360`, and `bash .github/hooks/render-tier.sh 2-k3s/10.observability true` through the vault-run wrapper. Expect PASS and exit 0. `test-loki-log-alerts.py` needs Docker and `test-log-pipeline-regexes.sh` needs Go, and this pod has neither, so both run in CI only. The PR waits for those jobs to be green.
- [ ] **Step 3:** `git grep -n -i -e neutarr -e radarr-missing-search -- ':!docs/superpowers/**'`. Expect no matches. The encrypted blueprint can't match, because its content is ciphertext.
- [ ] **Step 4:** Commit `feat(observability): alert when Rangarr stops cycling or logs errors`.

### Task 4: Ship and verify live

- [ ] **Step 1:** Open the PR with the problem, the fix, Task 1 counts, the D4 approval, the D7 approval, the council table, and the model and harness line. Merge after CI is green and the owner says so.
- [ ] **Step 2:** Confirm Argo's last operation on `servarr`, `observability` and `authentik` ran at the merge SHA and they report `Synced`. Expect `deploy/rangarr` at 1/1 with the reloader annotation, its first log lines to show `Instances: 2` with no `Skipping instance`, a first `--- Cycle complete`, and `deploy/neutarr` gone. `maintenance` stays `OutOfSync` because of D6. Its health was already `Degraded` before this PR, since 2026-12-04 18:55 UTC, when Job `first-dates-star-download-29940173` failed. That Job is unrelated to this change, and `authentik` was `Degraded` because of P1. Compare against those baselines. Confirm its operation ran at the merge SHA and that its only resources needing pruning are the two CronJobs. With the owner's yes, `kubectl -n servarr delete cronjob radarr-missing-search neutarr-config-drift`, then confirm `maintenance` reports `Synced`.
- [ ] **Step 2b:** If P1 is fixed, run `kubectl -n app-authentik create job --from=cronjob/authentik-blueprint-check rangarr-cutover-check` (pre-approved) and expect it to complete. Either way, ask the owner to confirm in Authentik Admin → Blueprints that the iac blueprint's last apply is later than the sync and successful, and that the `neutarr` provider and application are gone.
- [ ] **Step 3:** Within 6h of the first live `SeasonSearch` (a `Season NN` title in Rangarr's logs), confirm that the season's missing episodes all have a `lastSearchTime` at or after that cycle's `--- Starting search cycle ---` log time. Rangarr logs that line before it sends any command. Sonarr's `/api/v3/command` is an in-memory queue that drops finished commands after about 5 minutes, so it can't serve as history. If no season pack is searched in the first 6h, record the check as pending and repeat it after the first one. Read Sonarr `GET /api/v3/episode?seriesId=…` in a command that prints only timestamps. Also confirm no season title repeats in Rangarr's logs. If a title repeats, set `RANGARR_GLOBAL_SEASON_PACKS=false` in a follow-up PR.
- [ ] **Step 4:** With the owner's yes, `bash 1-proxmox/pihole/push.sh`. Expect it to finish on all Pi-holes.
- [ ] **Step 5:** After 48h, check:
  - Rangarr logs an hourly `Cycle complete` and no `[ERROR]`
  - no `radarr-missing-search-*` Job exists in `servarr`, and Radarr's logs around 05:20 show no `Performing search for 3 movies`. Radarr's command API keeps finished commands for only 5 minutes, so it can't show this.
  - Prowlarr's logs show no new 429 or indexer-disabled events
- [ ] **Step 6:** After 14 clean days, ask the owner whether to delete the Released PV `pvc-4716eab2-…` and its TrueNAS zvol (D7).

## Out of scope

- Upgrade searches, including custom-format-score upgrades for Radarr's 37 cutoff-unmet movies. The owner decides after 14 days of parity.
- Lidarr: Neutarr had it disabled.
- Killarr: Cleanuparr already handles stalled downloads.
- `max_queue_size` and `active_hours`: Neutarr had neither.
