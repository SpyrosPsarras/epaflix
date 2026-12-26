# Servarr image update policy

A digest identifies bytes, but Renovate resolves an untagged entry against `latest`, so an application major can arrive as an auto-merged digest update. Pin `newTag: version@sha256:...` in `2-k3s/08.servarr/kustomization.yaml`, not separate `newTag` and `digest` fields: Renovate marks that combination `invalid-dependency-specification`. Use the digest of the multi-arch index, not of one platform.

LinuxServer images use the clean three-component tag. Docker versioning treats `-ls324` as a compatibility suffix, so it would reject a candidate ending in `-ls400`. They come from ghcr.io/linuxserver, not lscr.io, which answers Renovate's tag lookups with HTTP 429. qBittorrent needs regex versioning, so its numeric build suffix counts as a patch; the regex excludes the separate `lt2` variant.

Every update in the images block auto-merges on green CI, majors too, except for the manual-review images below. The required `renovate-breaking-change/hold` check holds any Renovate PR whose release notes carry a breaking-change heading or `BREAKING CHANGE`; add label `renovate:breaking-reviewed` to release it. A release that ships a migration without flagging it in its notes still merges.

## Exceptions

| Entry with a special update policy | Evidence and policy |
| --- | --- |
| Byparr | `byparr/byparr.yaml` mounts only `/dev/shm` from an `emptyDir`, with no persistent config or database connection. Its pinned image labels identify source commit `cb2a862386e92f141e8aa3b58f8532ef2fc36ed0`; neither published 2.0 release tag matches the digest. Keep digest updates enabled for this ephemeral browser service. |
| airvpn-bluetit | `images/airvpn-bluetit/Dockerfile` in [SpyrosPsarras/airvpn-bluetit](https://github.com/SpyrosPsarras/airvpn-bluetit) pins AirVPN Suite 2.1.0 with a checksum. `entrypoint.sh` regenerates daemon config and starts Bluetit. The bundled Python agent writes JSON observations and Prometheus output, not relational migrations. The registry publishes `latest` and commit hashes only. Keep digest updates; the vendored Suite has its own Renovate manager and checksum review in that repo. |
| mt-translate | Self-built in the private `homelab/mt-translate` repository: stateless, no volume but `/tmp`, models pinned by Hugging Face commit in `build_models.py` and baked into the image. The private registry publishes `latest` and `candidate-<commit>-<digest>` tags only. Keep digest updates: each release runs the contract tests and translates with the real models, read-only and without a network, before `latest` moves. |
| vpn-picker | The Dockerfile in the private `homelab/vpn-picker` repository installs Python and ping, with no database driver. `vpn_picker.py` persists validated JSON verdicts, rankings and measured bases through atomic file replacement. It does not run relational migrations. The private registry publishes `latest` and `candidate-<commit>-<digest>` tags only. Keep digest updates. This is persistent JSON state, not a claim that the service is stateless. |
| HolyArrs | `holyarrs/holyarrs` replaced Sonarr, Radarr, Bazarr and Seerr on 2026-12-06. It ships several releases a day and a release can migrate its SQLite database without a way back. Since 2026-12-16 Renovate auto-merges every update, majors too, by owner decision. Roll back by restoring `holyarrs-config-pithari` from its daily volume backup with the older image. |
| Streamystats AIO | Added since the original issue; owns PostgreSQL data. The current digest matches `latest` and commit `1a154af6e59b5f6a5407f1e18704cc6bd5ac15bf`, but none of the six published release tags, v2.18.0 through v2.20.0. Require review for every update until a matching release is adopted. |

Paths in the table are relative to `2-k3s/08.servarr/` unless they start with `images/`. The evidence is scoped to these deployed configurations and source versions. Reassess an exception if it gains a database or persistent migration mechanism.

## Regression check

Install the deployed Renovate version in a temporary directory, then run from the repository root:

```sh
v=$(kubectl -n renovate exec deploy/renovate -- renovate --version) && [ -n "$v" ] &&
  npm install --prefix /tmp/servarr-renovate --ignore-scripts --no-audit --no-fund "renovate@$v" &&
  RENOVATE_ROOT=/tmp/servarr-renovate/node_modules/renovate node .github/hooks/test-servarr-renovate.mjs
```

The check invokes Renovate's actual Kustomize extractor, versioning APIs, update classifier and ordered package rules. It checks valid digest-bearing dependencies, major classification, patch discovery, automerge for every update type, and the manual-review exceptions (Streamystats). Registry tag-to-digest checks are separate because tags can legitimately be rebuilt after this change.
