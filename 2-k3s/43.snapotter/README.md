# SnapOtter

[SnapOtter](https://github.com/snapotter-hq/SnapOtter) converts and edits PDF, image, video and audio files. It runs at https://snapotter.epaflix.com on Traefik's internal entrypoint only (LAN and Tailscale).

## Login

Sign in with Authentik. The policy binding on Authentik application `snapotter` admits only `authentik Admins`, and SnapOtter makes every new SSO user an admin (`OIDC_DEFAULT_ROLE`). Before binding another group, change that to `user`: SnapOtter does not read Authentik groups.

The free version cannot turn its own password login off. The local user `admin` has the random password `DEFAULT_PASSWORD` from `secrets.enc.yaml`, which is only read on the first boot.

The OIDC client id and secret exist in `secrets.enc.yaml` and in `2-k3s/07.authentik-deployment/authentik-iac-blueprint.enc.yaml`. Change them in both in the same commit.

## Data

- Users, settings, pipelines and job history are in database `snapotter` on `postgres-cluster`. Upstream documents Postgres 17; 2.4.0 was tested on 18 before the deploy. The role owns its database and nothing else, so SnapOtter runs in its single-role mode.
- Files that users save are on PVC `snapotter-data`, backed up nightly without `/ai`, `/logs` and `/.home`.
- Uploads and results that nobody saves are in an emptyDir and go away with the pod.
- The job queue is a Valkey sidecar without storage. A restart drops queued jobs.

## AI tools

They run on the CPU (`SNAPOTTER_GPU=0`), because the GPU is full with llama-server, Immich and Jellyfin. The larger packs are not installed. An admin can add them under Settings > AI Features; all of them need about 30 GB, more than the 20 GB volume. SnapOtter runs its own models and cannot use llama-server.

## Network

The pod reaches DNS, Postgres, Traefik (for Authentik) and public HTTP and HTTPS. LAN and cluster addresses are closed, so URL import cannot read them. Analytics and crash reports are off.

## Updates

Renovate merges updates by itself, majors too. A release whose notes flag a breaking change waits for review. An update migrates the database one way: to roll back, restore database `snapotter` from the daily `postgres-cluster` backup together with the older image; changes since that backup are lost.
