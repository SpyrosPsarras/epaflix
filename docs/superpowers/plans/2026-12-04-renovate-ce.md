# Renovate CE Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Renovate starts a job within seconds of a rebase click, a green check, a PR edit or a push to `main`, keeps its cache between jobs, and Argo CD picks up a merge within about 40 seconds.

**Architecture:** Mend's official `mend-renovate-ce` Helm chart, rendered by kustomize `helmCharts` in `2-k3s/12.renovate`, replaces the CronJob. A GitHub App sends webhooks to `renovate.epaflix.com/webhook` through the Cloudflare tunnel; the chart's PVC on `truenas-iscsi` holds the SQLite job queue, the Renovate cache and the repository clone. Argo CD polls Git every 30 s.

**Tech Stack:** kustomize + Helm chart `mend-renovate-ce` 15.13.0 (`https://mend.github.io/renovate-ce-ee`), ksops/SOPS, Traefik `IngressRoute`, NetworkPolicy, kube-prometheus-stack `ServiceMonitor` and `PrometheusRule`, Loki ruler, Argo CD Helm values, Python `unittest`, promtool.

**Spec:** `docs/superpowers/specs/2026-12-04-renovate-ce-design.md`

## Global Constraints

- Chart `mend-renovate-ce` version `15.13.0`, repo `https://mend.github.io/renovate-ce-ee`, `releaseName: renovate`, `namespace: renovate`, `fullnameOverride: renovate`. The chart names the container `mend-renovate-ce` and labels pods `app.kubernetes.io/name: mend-renovate-ce`; the Service is `renovate`, port name `http` (80 → container 8080).
- Only `SpyrosPsarras/epaflix`: `mendRnvAutoDiscoverFilter: SpyrosPsarras/epaflix`.
- Renovate global config keeps today's values: `gitAuthor: 'Renovate Bot <renovate@epaflix.com>'`, `onboarding: false`, `requireConfig: 'required'`, and `allowedCommands` exactly the five regexes in today's `RENOVATE_ALLOWED_COMMANDS`. Added: `platformCommit: 'disabled'`, `ignorePrAuthor: true`, `repositoryCache: 'enabled'`, `persistRepoData: true`.
- `MEND_RNV_WEBHOOK_REQUEST_FOLLOW_UP=true`; `mendRnvCronJobSchedulerAll: '0 * * * *'`; `mendRnvPrometheusMetricsEnabled: true`.
- Secret `renovate-ce` (ksops, `renovate-ce.enc.yaml`) with the chart's keys: `mendRnvLicenseKey`, `mendRnvGithubAppId`, `mendRnvGithubAppKey`, `mendRnvWebhookSecret`. No value appears in output, logs, chat or Git in plain text.
- Public route: `websecure`, match exactly ``Host(`renovate.epaflix.com`) && Path(`/webhook`)``, middleware `security-headers` only.
- Argo CD: `timeout.reconciliation: 30s`, `timeout.reconciliation.jitter: 10s`. Argo CD stays on the `internal` entry point.
- Calls that differ from the spec: (a) the image is pinned by the chart version only, no digest, because a digest in `values.yaml` would drift from the chart Renovate bumps; (b) one switchover merge after the owner steps instead of a 0-replica first merge, because the chart hard-codes `replicas: 1` and the `renovate` Application self-heals; (c) `RenovateQueueStuck` replaces "no job finished in 2 hours" (Task 2 step 3).
- Live steps (marked **LIVE**) need Spyros's yes at the time: the PR push, the merge, closing the old Dependency Dashboard, and revoking nothing without him.
- Rebase onto `origin/main` before every commit. Conventional commit titles in plain language.

## Review Focus

1. A `postUpgradeTasks` group (`t3code runtime inputs`, `openclaw-discord image`, `llama-prism`) on the CE image: `installTools: node` must still install Node and run the `sync-*.sh` script (Task 5 step 6 watches the next such job).
2. An open PR authored by `SpyrosPsarras`: the App must update it in place, not open a second PR on the same branch (Task 5 step 5).
3. The Dependency Dashboard (#31) was opened by `SpyrosPsarras`: the App may open a new one. Expected: one dashboard; close #31 with Spyros's yes once the new one exists (Task 5 step 7).
4. A webhook that arrives while a job runs: a follow-up job must run after it (Task 5 step 5 ticks a second checkbox during a job).
5. Renovate job output reaching Loki under the new container name, so `RenovateDashboardWriteFailed` still sees `Could not ensure issue` (Task 5 step 6 checks a job log line in Loki).

---

### Task 1: Renovate CE manifests

**Files:**
- Create: `2-k3s/12.renovate/values.yaml`, `2-k3s/12.renovate/ingressroute.yaml`, `2-k3s/12.renovate/network-policy.yaml`, `2-k3s/12.renovate/servicemonitor.yaml`, `2-k3s/12.renovate/ksops-generator.yaml`, `2-k3s/12.renovate/tools/manifests.test.py`
- Modify: `2-k3s/12.renovate/kustomization.yaml`, `.github/workflows/ci.yml` (hook list line ~86; remove `2-k3s/12.renovate` from "Kustomize build (sops-free dirs)")
- Delete: `2-k3s/12.renovate/cronjob.yaml` (move `RENOVATE_ALLOWED_COMMANDS` into `values.yaml` first), `2-k3s/12.renovate/secret-app.yaml`

**Interfaces:**
- Produces: Deployment `renovate`, Service `renovate:80`, PVC `renovate-cache`, Secret name `renovate-ce` (filled in Task 4), pod label `app.kubernetes.io/name: mend-renovate-ce`, container `mend-renovate-ce`.

- [ ] **Step 1: Write `tools/manifests.test.py`** (pattern: `2-k3s/36.home-assistant/tools/manifests.test.py`), reading YAML only:
  - `test_chart`: `kustomization.yaml` `helmCharts == [{name: mend-renovate-ce, repo: https://mend.github.io/renovate-ce-ee, version: "15.13.0", releaseName: renovate, namespace: renovate, valuesFile: values.yaml}]`, `generators == [ksops-generator.yaml]`, no `cronjob.yaml` or `secret-app.yaml` in `resources` or on disk.
  - `test_values`: `fullnameOverride == "renovate"`, `renovate.existingSecret == "renovate-ce"`, `mendRnvAcceptTos == "y"`, `mendRnvPlatform == "github"`, `mendRnvAutoDiscoverFilter == "SpyrosPsarras/epaflix"`, `mendRnvCronJobSchedulerAll == "0 * * * *"`, `mendRnvPrometheusMetricsEnabled` true, `{"name": "MEND_RNV_WEBHOOK_REQUEST_FOLLOW_UP", "value": "true"}` in `extraEnvVars`, `cachePersistence == {enabled: true, storageClass: truenas-iscsi, ...}`.
  - `test_global_config`: `renovate.config` contains `platformCommit: 'disabled'`, `ignorePrAuthor: true`, `gitAuthor: 'Renovate Bot <renovate@epaflix.com>'`, `persistRepoData: true`, `repositoryCache: 'enabled'`, and each of the five `allowedCommands` regexes from today's CronJob, copied verbatim.
  - `test_webhook_route`: one `IngressRoute`, `entryPoints == ["websecure"]`, one route, `match` equal to the Global Constraints route string, middleware names `== ["security-headers"]`, service `renovate` port 80.
  - `test_network_policy`: pod selector `app.kubernetes.io/name: mend-renovate-ce`, ingress `from` is exactly Traefik (`traefik-system`, `app.kubernetes.io/name: traefik`) and Prometheus (`observability`, `app.kubernetes.io/name: prometheus`), port 8080.
  - `test_service_monitor`: label `release: kube-prometheus-stack`, selector `app.kubernetes.io/name: mend-renovate-ce`, endpoint `port: http`, `path: /metrics`.
- [ ] **Step 2:** `python3 2-k3s/12.renovate/tools/manifests.test.py -v`. Expected: FAIL (files missing).
- [ ] **Step 3: Write the manifests** to the test. In `values.yaml` also: `image.useFull: false` (today's image installs tools on demand, as the CE default image does), resources `requests: {cpu: 100m, memory: 4Gi}` as today, `cachePersistence.size: 10Gi` (pack is 126 MiB; the rest is cache), an `extraVolumes`/`extraVolumeMounts` RAM `emptyDir` at `/tmp` so scratch stays off the node disk (#1075; the chart mounts the PVC at `/tmp/renovate`), and `podSecurityContext.fsGroup` matching the image's user (read it with `/scripts/t3-run ghcr.io/mend/renovate-ce:15.13.0 -- id`). The ksops generator lists `renovate-ce.enc.yaml`.
- [ ] **Step 4:** Test passes. Then `helm template renovate mend-renovate-ce --repo https://mend.github.io/renovate-ce-ee --version 15.13.0 -n renovate -f 2-k3s/12.renovate/values.yaml` and check by reading: env has `MEND_RNV_SQLITE_FILE_PATH=/tmp/renovate/renovate-ce.sqlite`, the four secret keys from `renovate-ce`, the PVC mount at `/tmp/renovate` and the RAM `/tmp`.
- [ ] **Step 5:** Add the test to the ci.yml hook list after the home-assistant line; drop `2-k3s/12.renovate` from the sops-free list. Run `python3 .github/hooks/test-servarr-network-policies.py` and the YAML parse step's script locally if it covers new files.
- [ ] **Step 6: Commit** `feat(renovate): Renovate CE from Mend's chart replaces the hourly CronJob`.

### Task 2: Renovate config, alerts and the Loki rule

**Files:**
- Modify: `.github/renovate.json` (the "Update the self-hosted Renovate image weekly" rule), `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml`, `custom-alerts-tests.yaml`, `loki-log-alerts.yaml:200`

- [ ] **Step 1: Write promtool tests** in `custom-alerts-tests.yaml`:
  - `RenovateUnavailable` fires after 10m of `kube_deployment_status_replicas_available{namespace="renovate",deployment="renovate"} 0`, and with the series absent; silent at 1.
  - `RenovateQueueStuck` fires when `mend_renovate_queue_max_wait{type="requested"}` stays above 1800 for 5m; silent at 600. Use the queue-type label name read from the live `/metrics` in Task 5 if it differs, and fix the test then.
- [ ] **Step 2:** Run the ci.yml "Alert rule tests (promtool)" script locally. Expected: FAIL (rules missing).
- [ ] **Step 3: Add group `renovate`** to `custom-alerts.yaml`, in the `LlamaServerDown` style: `RenovateUnavailable` `(max(kube_deployment_status_replicas_available{namespace="renovate",deployment="renovate"}) or vector(0)) == 0`, `for: 10m`; `RenovateQueueStuck` `max(mend_renovate_queue_max_wait) > 1800`, `for: 5m`. Both `severity: warning`, `component: renovate`, a description that says where to look (pod log in `renovate`, the App's Recent deliveries). This replaces the spec's "no job finished in 2 hours": CE exports no finished-job metric, and the hourly scheduler enqueues a job, so a stuck worker shows as queue wait.
- [ ] **Step 4:** promtool tests pass.
- [ ] **Step 5:** `loki-log-alerts.yaml`: `container="renovate"` → `container="mend-renovate-ce"`. `renovate.json`: the self-update rule's `matchPackageNames` → `["mend-renovate-ce"]`, keep its weekly schedule and `fetchChangeLogs: "off"`, rewrite its description in one line. Run `python3 .github/hooks/test-loki-log-alerts.py` and `npx --yes --package renovate -- renovate-config-validator .github/renovate.json` (or the CI equivalent). Expected: pass.
- [ ] **Step 6: Commit** `feat(observability): alerts when Renovate CE is down or its queue stalls`.

### Task 3: Argo CD polls every 30 seconds

**Files:**
- Modify: `2-k3s/11.argocd/helm-values.yaml` (`configs.cm`)

- [ ] **Step 1:** Add `timeout.reconciliation: 30s` and `timeout.reconciliation.jitter: 10s` under `configs.cm`.
- [ ] **Step 2:** `kustomize build --enable-helm 2-k3s/11.argocd | rg 'timeout.reconciliation'`. Expected: both keys in `argocd-cm`.
- [ ] **Step 3: Commit** `feat(argocd): pick up merges within about 40 seconds`.

### Task 4: Owner steps and the secret

**Files:**
- Create: `~/handoffs/renovate-ce-github-app.sh` (not committed), `2-k3s/12.renovate/renovate-ce.enc.yaml`, `2-k3s/12.renovate/README.md`

- [ ] **Step 1:** Read `2-k3s/13.t3code/env/vault-writes.md`. Create vault item `renovate-ce-github-app` with a generated webhook secret field and the license key from Mend's docs, inside one `vault create` command that never prints them.
- [ ] **Step 2:** Load the `wizard` skill and write the handoff wizard: create the App on the personal account (name not "Renovate"; permissions and events exactly as the spec lists; webhook URL `https://renovate.epaflix.com/webhook`; secret from the vault item), install it on `SpyrosPsarras/epaflix` only, attach the App ID and the private key `.pem` to the vault item, add the App to the `owner-only` ruleset as "Always allow".
- [ ] **Step 3:** After Spyros runs it: check with `gh api repos/SpyrosPsarras/epaflix/rulesets/16705934 --jq .bypass_actors` that an `Integration` actor is present.
- [ ] **Step 4:** Build `renovate-ce.enc.yaml` inside `vault run ... -- sh -c '...'`: write the Secret with the four chart keys and `sops -e -i` it (the age recipient in `.sops.yaml` is public). Check with `./.github/hooks/check-sops-encrypted.sh` and `rg -c 'ENC\[' 2-k3s/12.renovate/renovate-ce.enc.yaml` (4).
- [ ] **Step 5:** README: what runs, the App's permissions and events, the webhook route, the owner steps, how to re-deliver a webhook, the alerts, the switchover, and a "Measured" section filled in Task 5.
- [ ] **Step 6: Commit** `docs(renovate): GitHub App setup and the encrypted App secret`.

### Task 5: LIVE. PR, switchover and measurement

- [ ] **Step 1:** Rebase, run Task 1–3 tests, push and open the PR with Spyros's yes. Body ends with the model and harness. Link it; watch checks.
- [ ] **Step 2: LIVE**, with Spyros's yes to merge: merge when `kubectl -n renovate get jobs` shows none active, so Argo's prune does not cut a CronJob run mid-push.
- [ ] **Step 3:** Within 3 minutes: `kubectl -n renovate get deploy,pvc,pod` shows `renovate` 1/1 and the PVC Bound; the CronJob is gone. `kubectl -n argocd get cm argocd-cm -o jsonpath='{.data.timeout\.reconciliation}'` prints `30s`.
- [ ] **Step 4:** Spyros re-delivers the App's ping under Advanced, Recent deliveries. Expected: 200. Prometheus target `renovate` up; read the queue metrics' label names and fix the Task 2 test if needed.
- [ ] **Step 5:** Spyros ticks the rebase box on one auto-merge PR. Record: tick time, CE log line for the job start, push time of the rebase, CI finish, merge time, Argo sync time of the app it touches. While that job runs, he ticks a second PR; expected a follow-up job. Expected: no duplicate PRs (`gh pr list --label renovate` count stays the same or drops).
- [ ] **Step 6:** Over the next jobs: one with `postUpgradeTasks` succeeds; `{namespace="renovate", container="mend-renovate-ce"}` in Loki shows Renovate job lines; a second job's log shows cache hits and a shorter duration than the first.
- [ ] **Step 7: LIVE**, with Spyros's yes: close Dependency Dashboard #31 if the App opened a new one, and delete the live Secret `renovate/renovate-secrets`, which `secret-app.yaml` created by hand and Argo does not prune. Revoking the PAT stays his call.
- [ ] **Step 8:** Write the measured times into README "Measured", commit `docs(renovate): measured click-to-deploy times`, push to the same PR if open, otherwise a follow-up PR with Spyros's yes.
- [ ] **Step 9:** When `gh pr list --label renovate --json author` shows no `SpyrosPsarras` author, a follow-up PR removes `ignorePrAuthor: true` and its test line.
