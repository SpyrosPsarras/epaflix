# Actions Runner Controller design

## Why

One self-hosted runner (`2-k3s/22.gh-runner`, label `epaflix`) runs both `dns-tripwire` and `renovate-kick`. Since #2642, `renovate-kick` can wait up to 32 minutes for a running Renovate job, and `dns-tripwire` queues behind it. Spyros chose GitHub's Actions Runner Controller (ARC) over a second hand-made runner.

## Goals

- Each self-hosted job gets a fresh runner pod, created on demand and deleted after the job.
- `renovate-kick` never blocks `dns-tripwire`.
- The SSH key for the Pi-holes and Proxmox nodes stays on the runners that need it.

## Non-goals

- Running other workflows on self-hosted runners.
- Docker-in-Docker or Kubernetes container mode.

## Design

- GitHub's charts `gha-runner-scale-set-controller` and `gha-runner-scale-set` 0.15.1, from `oci://ghcr.io/actions/actions-runner-controller-charts`, rendered by kustomize `helmCharts` in `2-k3s/22.gh-runner`. The controller runs in namespace `arc-systems` (release `arc`, service account `arc-gha-rs-controller`); the scale sets and their pods in `gh-runner`.
- Two scale sets, 0 idle and at most 3 runners each:
  - `arc-epaflix` for `dns-tripwire`: mounts `gh-runner-secrets` `id_ed25519` and trusts the Pi-hole and Proxmox host keys, as the old runner did.
  - `arc-renovate` for `renovate-kick`: no SSH key. Its pods carry label `epaflix.com/runner: renovate`, which the Renovate NetworkPolicy admits.
- Workflows use the scale set name alone: `runs-on: arc-epaflix` and `runs-on: arc-renovate`. Distinct names keep jobs off the old runner during the switch.
- GitHub login: a new private GitHub App `epaflix-homelab-runners` on the personal account, installed on `epaflix` only, with repository Administration read and write and Metadata read. Secret `arc-github-app` (`github_app_id`, `github_app_installation_id`, `github_app_private_key`) through ksops from the App's vault item.
- The runner image stays pinned through the kustomization `images` block, which also rewrites the scale set CRs.
- The Argo CD Application gains `SkipDryRunOnMissingResource=true`, so the scale sets sync together with their CRDs.
- After a `dns-tripwire` and a `renovate-kick` run pass on ARC, the old Deployment and its runner registration are removed. Deleting PVC `gh-runner-data-pithari` waits for Spyros.

## Approaches

1. ARC (chosen): GitHub's supported autoscaler, one fresh pod per job.
2. A second hand-made runner Deployment for `renovate-kick`: smallest, but two long-lived runners to keep.
3. A cluster-side retry loop so `renovate-kick` never waits on a runner: home-made code.
