# Renovate

Mend Renovate Community Edition (`mend-renovate-ce` Helm chart) runs Renovate for `SpyrosPsarras/epaflix`, the three public image packaging repos (`airvpn-bluetit`, `llama-prism-image`, `openclaw-discord-image`), `windmill-screener` and `t3-runtime`. A GitHub App sends webhooks, so a rebase checkbox, a PR edit, a finished check or a push to `main` starts a job within seconds. A scheduled job at minute 20 of every hour catches new upstream releases, which send no webhook. Design: `docs/superpowers/specs/2026-12-04-renovate-ce-design.md`.

## What runs

- Deployment `renovate`, one pod, container `mend-renovate-ce`. Renovate's settings for the repo stay in `.github/renovate.json`; the server-wide ones are `renovate.config` in `values.yaml`.
- Renovate CE warns in its log when the node disk passes 90% (`mendRnvDiskUsageWarnThreshold`). The worker root disks sit at 70 to 80% in normal use and the NodeFilesystem alerts already cover them, so the default 70% only added noise.
- PVC `renovate-cache` (`truenas-iscsi`) at `/tmp/renovate`: the SQLite job queue, the Renovate cache and the repository clone, so a job does not start from nothing. The full debug log of every job is also there, in `logs/`; Loki has only the server's own log. Renovate deletes job logs after 14 days (`mendRnvLogHistoryTTLDays`), every night at 00:00 UTC. The rest of `/tmp` is RAM.
- Commits keep the author `Renovate Bot <renovate@epaflix.com>`. Renovate CE passes the App bot as `gitAuthor` in `RENOVATE_CONFIG`, so the server-wide `config.js` value is ignored; the `RENOVATE_GIT_AUTHOR` env on the Deployment overrides it (`platformCommit: disabled`).

## GitHub App

App `epaflix-homelab-renovate` on the personal account, installed on `SpyrosPsarras/epaflix` and the five packaging repos, and an "Always allow" bypass actor on the `owner-only` ruleset so it can push `renovate/*`.

- Repository permissions: Administration read, Checks write, Commit statuses write, Contents write, Dependabot alerts read, Issues write, Metadata read, Pull requests write, Workflows write.
- Events: Check run, Check suite, Issues, Pull request, Push, Repository, Security advisory, Status.
- Webhook: `https://renovate.epaflix.com/webhook`. Only that path is public (`ingressroute.yaml`); Renovate CE rejects deliveries without the webhook secret.
- The homelab vault item for the App holds fields `app-id`, `webhook-secret`, `license-key`, `api-secret` and the private key `.pem` attachment. `renovate-ce.enc.yaml` is built from it.

To set up a new App, run the owner wizard kept in the handoffs folder (`renovate-ce-github-app.sh`), then rebuild `renovate-ce.enc.yaml` from the vault item with `vault run` and `sops -e`, without printing values.

If webhooks seem lost, open the App's settings, Advanced, Recent deliveries. A delivery that did not get 200 can be redelivered there.

## Automerge

Renovate turns on GitHub auto-merge (`platformAutomerge`), so GitHub merges a Renovate PR as soon as the required checks pass. Renovate CE 15.13.0 does not act on check webhooks, so without this a green PR would wait for the hourly job. Renovate CE starts a job on a push to `main` only when the push changes a Renovate config file, so `.github/workflows/renovate-kick.yml` runs on every push to `main` on the in-cluster runner and asks the Jobs API (`/api/v1/repos/SpyrosPsarras%2Fepaflix/-/jobs/run`, cluster-internal, Actions secret `RENOVATE_CE_API_SECRET`) for a job. That job rebases the PRs that now conflict with `main`. While a job runs, the API only marks that job, which misses the push, so the workflow retries every 30 s until a new job is queued. The required check `renovate-breaking-change/hold` stays pending on PRs whose release notes flag a breaking change; add label `renovate:breaking-reviewed` to release one.

A PR that is only behind `main` is not rebased (`rebaseWhen: conflicted`) and `main` does not require it to be up to date, so green PRs merge without waiting for each other. CI on `main` tests the combination after the merge, and Argo CD deploys it only when that passes. A PR you merge by hand can therefore carry old test results: tick its rebase box and wait for green first.

## Alerts

- `RenovateUnavailable`: no available replica for 10 minutes.
- `RenovateQueueStuck`: a queued job has waited over 30 minutes.
- `RenovateDashboardWriteFailed` (Loki): Renovate could not write the Dependency Dashboard.

## Argo CD

Argo CD checks Git every 30 s with up to 10 s jitter (`2-k3s/11.argocd/helm-values.yaml`), so a commit on branch `deployed` reaches the cluster within about 40 seconds. CI moves `deployed` to a merge about 2 minutes after it lands on `main`. Argo CD stays LAN-only.

## Measured

On 2026-12-04, when every merge still made Renovate rebase the other PRs and Argo CD followed `main`, PR #2626 (nvidia_gpu_exporter 1.18.0 to 1.19.0), times in UTC:

| Step | Time | After the previous step |
|---|---|---|
| Renovate pushed the rebase | 14:53:44 | |
| GitHub auto-merged it, CI green | 14:57:10 | 3 min 26 s |
| `renovate-kick` ran | 14:57:14 | 4 s |
| Next Renovate job started | 14:57:32 | 22 s after the merge |
| Argo CD started the sync | 14:58:07 | 57 s after the merge |
| New pod running | 14:58:30 | 80 s after the merge |

A Renovate job takes 11 to 15 minutes, mostly ghcr.io tag lookups at 1 request per second, so each auto-merge PR took about 17 minutes from one merge to the next. Before Renovate CE it was about an hour.

## Forgejo

Renovate CE serves only GitHub. CronJob `renovate-forgejo` (`forgejo/`) runs the open-source Renovate image against the private Forgejo repositories, four times a night between 02:15 and 05:15 Europe/Athens. It logs in as the restricted bot `homelab-renovate`, which has write access to each private repository it serves; its token is in `renovate-forgejo.enc.yaml`. Only repositories with a `renovate.json` are processed (`requireConfig`), with no onboarding PR.

Nothing auto-merges on Forgejo: the private repositories have no checks that run on PRs. A dependency PR in an image repository is reviewed and merged by hand; the push to `main` starts its release, and the GitOps digest PR then comes from Renovate CE here, as for every other image. A `homelab-infra` PR is merged, then its offline checks run on the merged commit (`release/offline.py`) before anything is applied by hand.

A lookup-only run on 2026-12-17 found every dependency in `homelab-infra`, `homelab-sync` and `vpn-picker` and no lookup failures, so it now opens PRs; set `RENOVATE_DRY_RUN=lookup` again to only log. Read a run with `kubectl -n renovate logs job/<job>`. Its NetworkPolicy allows DNS, Forgejo through Traefik's internal entrypoint and public HTTPS, nothing else. It has no GitHub token, and Renovate's GitHub release and tag lookups need one, so the private repositories track upstream versions through registry tags instead (for example gitleaks through `ghcr.io/gitleaks/gitleaks`).
