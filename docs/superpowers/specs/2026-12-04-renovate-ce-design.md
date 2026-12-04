# Renovate CE design

## Why

Renovate runs as an hourly CronJob (`2-k3s/12.renovate`). A rebase click, a green CI run or a merge to `main` waits for the next `:00`. `main` requires branches to be up to date (`strict: true`), so Renovate merges one PR per run, then rebases every other branch. On 2026-12-04 it merged at `:14` or `:15` each hour, and a rebase click took about 1h15 to 2h20 to reach the cluster. Spyros wants Renovate to act on a click within seconds and the whole path from click to deploy to be as short as possible, without giving up the semi-linear history that `strict` gives.

## Goals

- A rebase click, a PR edit, a green check on a `renovate/*` branch or a push to `main` starts a Renovate job within seconds.
- Each Renovate job is short: the dependency cache survives between jobs (S2).
- Argo CD starts deploying a merged change within about 40 seconds.
- Same behavior as today: same `.github/renovate.json`, same automerge rules, same breaking-change hold, same commit author, same `[renovate]` PR titles.
- The queue and job health reach Spyros through Prometheus and Discord.

## Non-goals

- Changing branch protection, merge methods or `rebaseWhen`.
- Grouping updates or changing which apps need review.
- Renovate on any repository other than `SpyrosPsarras/epaflix`.

## Anti-goals

- Any route that exposes more than the webhook path to the internet.
- Two Renovate instances pushing to the same branches at once.
- Losing the 12 open Renovate PRs or opening duplicates of them.
- Merge commits that branch off an older `main`.

## Constraints and facts

- Renovate today: `ghcr.io/renovatebot/renovate:44.199.2`, CronJob `0 * * * *`, `concurrencyPolicy: Forbid`, `activeDeadlineSeconds: 1800`, cache and `/tmp` in RAM `emptyDir`s. Authenticates with a fine-grained PAT, so PRs are authored by `SpyrosPsarras`. `RENOVATE_GIT_AUTHOR` is `Renovate Bot <renovate@epaflix.com>`. `RENOVATE_ALLOWED_COMMANDS` lists five `sync-*.sh` scripts that `postUpgradeTasks` run, two of them with `installTools: node`.
- A run takes 13 to 27 minutes. ghcr.io is limited to 1 request per second (immich-machine-learning alone needs 235 pages).
- Renovate already updates `.github/workflows/`: 7 Renovate commits touched it in the 60 days to 2026-12-04 (helm, prometheus, docker/login-action). The `renovate.json` descriptions that say the PAT lacks Workflows write (#486) are stale. The App's Workflows write keeps today's behavior.
- Rulesets: `PR required (merge-commit, rebased)` on `main` allows only merge commits. `owner-only` blocks creating, updating and deleting every branch except `main` and `bots/**` for anyone without the repository admin role (role 5, bypass always). Classic protection on `main`: required checks `validate` and `no-merge-commits`, `strict: true`, admins enforced.
- GitHub Apps can be bypass actors on a repository ruleset (GitHub docs, "Creating rulesets for a repository", Granting bypass permissions).
- `ignorePrAuthor` is global-only in Renovate (`lib/config/options/index.ts`), so it must be set on the server, not in `renovate.json`.
- `platformCommit` defaults to `auto`, which commits through the GitHub API when Renovate runs as an App. Renovate's docs: "When using platform commits, GitHub determines the git author string to use and Renovate's own gitAuthor is ignored."
- A `POST https://renovate.epaflix.com/webhook` with a `GitHub-Hookshot` user agent reached Traefik through Cloudflare on 2026-12-04 (404, no `cf-mitigated` header), so Cloudflare did not challenge it from the cluster's egress. GitHub's own deliveries are confirmed after setup.
- `renovate-breaking-change.yml` sets a pending `renovate-breaking-change/hold` status, which is not required; that is why `platformAutomerge` stays `false`.
- Mend Renovate Community Edition (`ghcr.io/mend/renovate-ce`, 15.13.0 on 2026-11-30, bundling Renovate CLI 44.262.1) is one server container that receives GitHub App webhooks, queues jobs in SQLite and runs Renovate itself. It needs a GitHub App with these repository permissions: Administration read, Checks write, Commit statuses write, Contents write, Issues write, Metadata read, Pull requests write, Workflows write; organization Members read. Events: Security advisory, Check run, Check suite, Issues, Pull request, Push, Repository, Status. Up to 10 repositories run on the unregistered license key printed in Mend's docs. Source: `mend/renovate-ce-ee` `docs/setup-for-github.md` and `docs/configuration-options.md`.
- Relevant CE settings: `MEND_RNV_ACCEPT_TOS`, `MEND_RNV_LICENSE_KEY`, `MEND_RNV_PLATFORM=github`, `MEND_RNV_GITHUB_APP_ID`, `MEND_RNV_GITHUB_APP_KEY`, `MEND_RNV_WEBHOOK_SECRET`, `MEND_RNV_WEBHOOK_REQUEST_FOLLOW_UP` (off by default; without it an event that arrives during a job gets no follow-up job), `MEND_RNV_CRON_JOB_SCHEDULER_ALL` (hourly by default in CE), `MEND_RNV_SQLITE_FILE_PATH` (default `/tmp/database.sqlite`), `MEND_RNV_AUTODISCOVER_FILTER`, `MEND_RNV_API_ENABLE_PROMETHEUS_METRICS` (metrics include `mend_renovate_queue_size` and `mend_renovate_job_wait_time`). `RENOVATE_*` variables configure the bundled Renovate.
- The default CE image has no preinstalled tools; the `-full` image has Node and others.
- Public traffic reaches Traefik through the Cloudflare tunnel (`2-k3s/18.cloudflare-tunnel`), which sends every host to Traefik. `*.epaflix.com` already resolves publicly to Cloudflare, so a new public host needs no DNS change. Public routes use the `websecure` entry point; LAN-only routes use `internal`. `navidrome` already exposes a path-limited public route without Authentik.
- Argo CD is LAN-only on purpose: `2-k3s/11.argocd/ingress.yaml` keeps it off the tunnel "even with OIDC" after the 2026-10-02 exposure audit. It polls Git every 120 s (`timeout.reconciliation`). It has no webhook today.
- The in-cluster GitHub runner (`2-k3s/22.gh-runner`, label `epaflix`) runs with `automountServiceAccountToken: false`.
- StorageClasses: `truenas-iscsi` (democratic-csi), `local-path` (default).

## Approaches

1. **Renovate CE with GitHub App webhooks (chosen).** Mend's standard event-driven server. Seconds to start a job. Costs a GitHub App, a public webhook path and a closed-source image with a license key.
2. **Keep the CronJob, trigger it from GitHub Actions on the in-cluster runner (S1).** No App and no public path, but the runner pickup adds about 10 to 30 s, it needs new RBAC on a runner that has no cluster access today, and it is home-made.
3. **Run the CronJob every 15 minutes (O2).** Still up to 15 minutes before a click is seen, and runs overlap with `Forbid`.

Spyros chose 1, with S2 and anything else that shortens click to deploy.

For Argo CD: a public route for only `/api/webhook` (seconds) or a 30-second poll (about 40 s, stays LAN-only). Spyros chose the poll.

## Design

### Renovate CE

- Replace `2-k3s/12.renovate/cronjob.yaml` with a one-replica Deployment of `ghcr.io/mend/renovate-ce`, `strategy: Recreate`, pinned by tag and digest and tracked by Renovate. A Service on port 8080.
- Environment: everything the CronJob sets today except `RENOVATE_TOKEN` and `RENOVATE_PLATFORM`, plus `MEND_RNV_ACCEPT_TOS=y`, `MEND_RNV_PLATFORM=github`, `MEND_RNV_AUTODISCOVER_FILTER=SpyrosPsarras/epaflix`, `MEND_RNV_WEBHOOK_REQUEST_FOLLOW_UP=true`, `MEND_RNV_API_ENABLE_PROMETHEUS_METRICS=true`, `MEND_RNV_SQLITE_FILE_PATH` on the volume below, the cache directory on the volume below and `RENOVATE_REPOSITORY_CACHE=enabled`. Keep `RENOVATE_GIT_AUTHOR` unchanged and set `RENOVATE_PLATFORM_COMMIT=disabled`, so commits keep the `renovate@epaflix.com` author and Renovate does not treat its own earlier commits as edited by someone else (builder's call: signed App commits were not asked for).
- `RENOVATE_IGNORE_PR_AUTHOR=true` on the Deployment while switching over, so the App adopts the open PRs that `SpyrosPsarras` authored instead of opening duplicates. Remove it once every open Renovate PR is authored by the App.
- Secret `renovate-ce` through ksops from a SOPS file, the same as `2-k3s/18.cloudflare-tunnel`: App ID, App private key, webhook secret, license key. The unregistered license key is public in Mend's docs; it still goes in the Secret so the value lives in one place.
- Keep the hourly `MEND_RNV_CRON_JOB_SCHEDULER_ALL` as the fallback for missed webhooks and for new upstream releases, which send no webhook.

### Persistent cache (S2)

- One PVC on `truenas-iscsi`, mounted for the SQLite job database and the Renovate cache directory. Size is the builder's call after measuring the current cache.
- `/tmp` scratch stays a RAM `emptyDir`, as #1075 decided.

### Webhook route

- An `IngressRoute` on `websecure` for `Host(\`renovate.epaflix.com\`) && Path(\`/webhook\`)` to the Service, with the `security-headers` middleware and no Authentik (GitHub cannot log in). Nothing else on that host is routed. CE checks every delivery against the webhook secret.
- A NetworkPolicy that lets only Traefik and Prometheus reach port 8080.

### Argo CD polling

- `2-k3s/11.argocd/helm-values.yaml`: `timeout.reconciliation: 30s` and `timeout.reconciliation.jitter: 10s` (today 120s and 60s, so up to 3 minutes). Argo CD stays LAN-only, as the 2026-10-02 audit decided; Spyros chose this over a public `/api/webhook` route because half a minute does not matter.

### Observability

- A ServiceMonitor for `/metrics`.
- Alerts to Discord: no Renovate job finished in 2 hours; `mend_renovate_queue_size` above 0 for 30 minutes; the pod not ready for 10 minutes.

### Owner steps (wizard)

A hidden-input wizard walks Spyros through:

1. Create the GitHub App on the personal account with the permissions and events above, webhook URL `https://renovate.epaflix.com/webhook`, a generated webhook secret.
2. Install it on `SpyrosPsarras/epaflix` only.
3. Store the App ID, private key and webhook secret in the vault, then write the SOPS file from the vault without printing values.
4. Add the App as an "Always allow" bypass actor on the `owner-only` ruleset.
5. Check that the App's ping delivery under Advanced, Recent deliveries got a 200.

### Switchover

1. Merge the PR with the Deployment scaled to 0 and the CronJob still running.
2. Owner steps.
3. Suspend the CronJob, scale the Deployment to 1, watch the first jobs, then delete the CronJob, `secret-app.yaml` and the PAT's Renovate use. Revoking the PAT is Spyros's call.
4. Measure click to rebase, click to merge and merge to deploy, and write the numbers in `2-k3s/12.renovate/README.md`.

## Left to the builder

- `-full` image or the default image with Renovate's own tool install, whichever runs the `installTools: node` `postUpgradeTasks`.
- PVC size and the exact cache directory variable.
- Whether the `PR required` ruleset's `require_extra_approval_for_unattributed_changes` affects PRs from the App.
- How CE reports job results, for the "no job finished" alert.
- `fsGroup` for CE's container user on the iSCSI volume.
