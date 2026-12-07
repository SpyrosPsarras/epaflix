# Servarr image update policy

Issue #1129 corrects #540's claim that every other servarr image was version-pinned or safe to roll back. Sonarr, Radarr, Prowlarr and Bazarr were digest-only. A digest identifies bytes, but Renovate resolves an untagged entry against `latest`, so an application major can arrive as an auto-merged digest update.

## Release pins

Registry checks on 2026-09-15 resolved each tag below to the existing digest in `2-k3s/08.servarr/kustomization.yaml`. This change preserves image contents. Use `newTag: version@sha256:...`, not separate `newTag` and `digest` fields: Renovate 43.33.2 marks that combination `invalid-dependency-specification`.

| Image | Tag | Existing digest prefix |
| --- | --- | --- |
| linuxserver/sonarr | 4.0.19 | 82172b363f9e |
| linuxserver/radarr | 6.3.0 | fe051413dfd9 |
| linuxserver/prowlarr | 2.5.2 | c7502a75b021 |
| linuxserver/bazarr | 1.6.1 | d24bd0048c75 |
| cleanuparr/cleanuparr | 2.10.6 | 8136c3beda7a |
| hotio/unpackerr | release-0.15.2 | 724c702e8172 |
| zelak312/bazarr_autotranslate | v1.0.0 | 5388463f8e45 |
| qbittorrentofficial/qbittorrent-nox | 5.2.3-1 | 9ebb534fe30ba |

Lidarr `3.1.6` (`d5707cfe084d`) and exportarr `v2.3.0` (`af535d94061c`) were resolved from ghcr.io on 2026-11-04. Their pins use the multi-arch OCI index digests, not a platform manifest. Lidarr uses the LinuxServer clean tag described below.

Navidrome `0.64.2` was resolved from Docker Hub on 2026-11-05 as `sha256:38dc2727bfcfd5ede290f8ada114fc90368146f265ae4701ddddbcbe2a44ee52`. The `navidrome/navidrome` pin uses the multi-arch OCI index digest, not a platform manifest.

Digarr `2.2.1` was resolved from ghcr.io on 2026-11-08 as `sha256:6192ceaea41065d36d05a29d643da0787cd1479da930d4502eca94e602d09889`. The `ghcr.io/iuliandita/digarr` pin uses the multi-arch OCI index digest, covering Linux amd64 and arm64, not a platform manifest. The v2.2.1 upgrade notes add no database migrations or proxy-auth changes; media-server connections to private LAN and Kubernetes service addresses remain allowed. Loopback and Tailscale addresses now require `DIGARR_MEDIA_SERVER_ALLOW_LOCAL=true`, which this deployment does not need.

slskd `0.26.2` (`sha256:d0963a3e5b16facd295bf4f2156dad0182f246b1b21a032cae12f5494c694843`), Soularr `v1.2.3` (`sha256:e448d49d0ca6091a35653ff9198ebb4a3acf42abfc2f2056490a9a0f0cffd210`) and gluetun `v3.41.3` (`sha256:fa19cc76b2af13d57a8d3dc3066f2ada061b1c761b8aecf989b3877c0486e027`) were resolved from Docker Hub on 2026-11-27. All three pins use the multi-arch OCI index digest. gluetun matches the tag SearXNG runs in `2-k3s/14.searxng`.

Configarr was added with release `1.38.0`, verified against ghcr.io as `sha256:36d15adcc815557409a9437bc51468edfd1ac05ef6b46336dff650a56d2cc6a3`. Its `version@sha256` pin follows the repo-wide automerge policy in `.github/renovate.json`.

LinuxServer publishes clean three-component tags alongside build tags. Docker versioning treats `-ls324` as a compatibility suffix, so `4.0.19.2979-ls324` would reject a candidate ending in `-ls400`. Clean tags avoid that filter and allow same-version rebuild digests. Unpackerr needs regex versioning for `release-`; qBittorrent needs it to treat its numeric image-build suffix as a patch instead of a fixed compatibility suffix. The regex excludes qBittorrent's separate `lt2` variant.

The LinuxServer images come from ghcr.io/linuxserver, not lscr.io. Renovate's lookups of the lscr.io names failed on the Dependency Dashboard (issue #31), and its logs showed lscr.io answering tag-list and blob requests with HTTP 429. ghcr.io serves the same digests.

Digest, patch and minor updates in this images block auto-merge on green CI, except for the manual-review images below. Major updates wait for review. The required `renovate-breaking-change/hold` check holds any Renovate PR whose release notes carry a breaking-change heading or `BREAKING CHANGE`; add label `renovate:breaking-reviewed` to release it. A release that ships a migration without flagging it in its notes still merges.

## Scope and exceptions

All twelve originally listed digest-only entries were assessed. CleanUparr and Jellyfin had persistent application config, so they were pinned rather than assumed safe. Jellyfin's k3s Deployment is pinned to k3s-worker-64 and keeps the same 12.4 image tag as its former TrueNAS compose. The registry resolved that tag to `sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771` on 2026-11-03; the kustomization pins it alongside the tag. Unpackerr, Bazarr Autotranslate and qBittorrent are also pinned without relying on an absence-of-migrations claim. Rangarr has a release pin. Homarr and Sonarr2 are no longer in this checkout.

| Entry with a special update policy | Evidence and policy |
| --- | --- |
| Byparr | `byparr/byparr.yaml` mounts only `/dev/shm` from an `emptyDir`, with no persistent config or database connection. Its pinned image labels identify source commit `cb2a862386e92f141e8aa3b58f8532ef2fc36ed0`; neither published 2.0 release tag matches the digest. Keep digest updates enabled for this ephemeral browser service. |
| airvpn-bluetit | `images/airvpn-bluetit/Dockerfile` pins AirVPN Suite 2.1.0 with a checksum. `entrypoint.sh` regenerates daemon config and starts Bluetit. The bundled Python agent writes JSON observations and Prometheus output, not relational migrations. The registry publishes `latest` and commit hashes only. Keep digest updates; the vendored Suite has its own Renovate manager and checksum review. |
| vpn-picker | `images/vpn-picker/Dockerfile` installs Python and ping, with no database driver. `vpn_picker.py` persists validated JSON verdicts, rankings and measured bases through atomic file replacement. It does not run relational migrations. The registry publishes `latest` and commit hashes only. Keep digest updates. This is persistent JSON state, not a claim that the service is stateless. |
| Lingarr | Self-built batch-contract overlay (`ghcr.io/spyrospsarras/lingarr`, upstream release 1.5.0 commit 1d451c6 + `images/lingarr/batch-contract.patch`) pinned by digest. Revert condition in the images block comment; excluded from Renovate, both the overlay image and the upstream base digest (`images/lingarr/Dockerfile` FROM - the upstream `:main` tag regressed twice, PRs #1368 and #1434). Update signal: upstream-release-watch row #270, baselined at release 1.5.0; the build guard fails closed on a commit/digest mismatch. |
| Jellysweep | Self-built collection-members overlay (`ghcr.io/spyrospsarras/jellysweep`, `images/jellysweep/collection-direct-members.patch` for Jellyfin 12 over upstream source). `images/jellysweep/Dockerfile` builds release v0.16.2, commit `0dc52d3`, which includes #440. The Deployment pins tag `0dc52d3-collection-direct-members-e6203e1604a9b7b86a95a09d4afd8093498d1c84` and digest `sha256:3f2cbe8cef80883a264d0e2e6d56b62813672fd59b6de238231f0f051e087b70`. The Deployment requests `replicas: 1` and runs without dry-run. The overlay image and its upstream Dockerfile base are excluded from Renovate. Release watch #2060 checks both fixes before returning to upstream. |
| Seerr | `ghcr.io/seerr-team/seerr:preview-new-oidc`, pinned to `sha256:6970dc3fbfa1d335583937f1bc85794266a8d8a4c5b348716fede906085fc540`, revision `b1312ccd8776de04420a825f23b3f2d9aab2f2f9` (2026-11-07). This is the image of seerr-team/seerr#2715. Release v3.5.1 has no OIDC code, and OIDC through Authentik is Seerr's only login. The pin replaced the unpinned `fallenbagel/jellyseerr:preview-OIDC` build from September 2025, which lacked the availability-sync fixes seerr-team/seerr#2302 and #2334. Every update needs review: take a `pg_dump` of the `jellyseerr` database first, because preview builds add database migrations without a rollback. Move to a release tag once a release contains OIDC. |
| HolyArrs | `holyarrs/holyarrs` replaced Sonarr, Radarr, Bazarr and Seerr on 2026-12-06. It ships several releases a day and a release can migrate its SQLite database without a way back. Every update needs review: take a backup in Settings > Backups first. |
| Rangarr | `judochinx/rangarr` is a 0.x release whose minor versions have broken its config before (0.2.0, 0.9.0). It is configured only through environment variables, and an unknown or renamed variable falls back to defaults without an error, which would raise the search rate. Every update needs review against its changelog. |
| Streamystats AIO | Added since the original issue; owns PostgreSQL data. The current digest matches `latest` and commit `1a154af6e59b5f6a5407f1e18704cc6bd5ac15bf`, but none of the six published release tags, v2.18.0 through v2.20.0. Require review for every update until a matching release is adopted. |

Paths in the table are relative to `2-k3s/08.servarr/` unless they start with `images/`. The evidence is scoped to these deployed configurations and source versions. Reassess an exception if it gains a database or persistent migration mechanism.

## Regression check

Install the deployed Renovate version in a temporary directory, then run from the repository root:

```sh
v=$(kubectl -n renovate exec deploy/renovate -- renovate --version) && [ -n "$v" ] &&
  npm install --prefix /tmp/servarr-renovate --ignore-scripts --no-audit --no-fund "renovate@$v" &&
  RENOVATE_ROOT=/tmp/servarr-renovate/node_modules/renovate node .github/hooks/test-servarr-renovate.mjs
```

The check invokes Renovate's actual Kustomize extractor, versioning APIs, update classifier and ordered package rules. It checks valid digest-bearing dependencies, Sonarr 4 to 5 classification, patch discovery, automerge for digest, patch and minor updates but not majors, and the manual-review exceptions (Seerr, Streamystats, Rangarr, HolyArrs and Tdarr). Registry tag-to-digest checks are separate because tags can legitimately be rebuilt after this change.

The issue's withdrawn `imagePullPolicy` item does not require a manifest change. A changed digest changes the pod template and starts a rollout regardless of pull policy.

Tdarr server and node were added at `3.08.00` (`ghcr.io/haveagitgat/tdarr@sha256:84743e5ae433a5b49cb463b2dff2679eb02f0cac24fb88c830f49bf8aa9f1c04`, `ghcr.io/haveagitgat/tdarr_node@sha256:25153299cc9c2fcd99202cc36171c2e42ba7ef11823959c018e5c5bf2733581f`). Renovate group `tdarr` moves both together without automerge; bump `tdarr/plugins.sha256` and the plugin commit only after checking the DoVi plugins against the new release.
