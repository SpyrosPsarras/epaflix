# Actions Runner Controller Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Self-hosted jobs run on ARC scale sets `arc-epaflix` and `arc-renovate`, so `renovate-kick` never blocks `dns-tripwire`.

**Architecture:** GitHub's ARC controller and two runner scale sets, rendered by kustomize `helmCharts` in `2-k3s/22.gh-runner` and synced by the existing `gh-runner` Argo CD Application.

**Tech Stack:** ARC charts 0.15.1, kustomize, ksops/SOPS, Argo CD, Python `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-04-arc-runners-design.md`

## Global Constraints

- Controller: release `arc`, namespace `arc-systems`, service account `arc-gha-rs-controller`. Scale sets in `gh-runner`, `minRunners: 0`, `maxRunners: 3`.
- Secret `arc-github-app` with keys `github_app_id`, `github_app_installation_id`, `github_app_private_key`; no value in output or Git in plain text.
- Live steps (App creation, merge, old runner removal) follow Spyros's "full send"; PVC deletion waits for his yes.

## Review Focus

1. First sync: the scale set CRs must not fail the dry run before their CRDs exist (Application `SkipDryRunOnMissingResource=true`).
2. `dns-tripwire` on `arc-epaflix`: `ssh` to the Pi-holes must still work (key mounted, host keys trusted); proven by one live run.
3. `renovate-kick` on `arc-renovate`: the Renovate NetworkPolicy must admit the new pods; proven by one live run.

---

### Task 1: ARC manifests and workflow moves

**Files:** `2-k3s/22.gh-runner/{kustomization.yaml,arc-namespace.yaml,scale-set-epaflix.yaml,scale-set-renovate.yaml,ksops-generator.yaml,tools/manifests.test.py}`, `2-k3s/11.argocd/apps/app-gh-runner.yaml`, `2-k3s/12.renovate/{network-policy.yaml,tools/manifests.test.py}`, `.github/workflows/{dns-tripwire.yml,renovate-kick.yml,ci.yml}`

- [ ] Write `2-k3s/22.gh-runner/tools/manifests.test.py`: helmCharts entries and namespaces, both scale set values (name, URL, secret, min 0, max 3, controller SA), SSH key only on `arc-epaflix`, label `epaflix.com/runner: renovate` only on `arc-renovate`, workflows' `runs-on`, Application sync option, secret keys encrypted. Update the Renovate test's NetworkPolicy and `runs-on` expectations. Run: FAIL.
- [ ] Write the manifests; run the tests: PASS. `kustomize build --enable-helm` without the ksops generator renders an `AutoscalingRunnerSet` per scale set with the pinned runner image.
- [ ] Add the test to `ci.yml`; commit.

### Task 2: LIVE. App, secret, switch

- [ ] Vault item for the App; Spyros creates the App from a pre-filled link and attaches its key; read the installation ID with the App JWT.
- [ ] Build `arc-github-app.enc.yaml` from the vault; tests pass; PR; merge.
- [ ] Listener pods run in `arc-systems`; one `dns-tripwire` and one `renovate-kick` run succeed on ARC pods.
- [ ] Remove the old Deployment from Git and the cluster, deregister runner `epaflix-gh-runner`, drop `gh-runner` from the README storage-maintenance scale list; follow-up PR. Ask before deleting PVC `gh-runner-data-pithari`.
