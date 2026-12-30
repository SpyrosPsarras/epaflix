# SnapOtter

[SnapOtter](https://github.com/snapotter-hq/SnapOtter) converts and edits PDF, image, video and audio files. It runs at https://snapotter.epaflix.com, on the LAN and on the internet.

## Login

Two Authentik gates, both for `authentik Admins` and `Servarr users`:

1. Traefik forward auth, application `snapotter-forwardauth`. Nobody else reaches SnapOtter at all, including its API and its own password login, which the free version cannot turn off.
2. SnapOtter's OpenID login, application `snapotter`. SnapOtter creates the account on the first login, with role `user`. It does not read Authentik groups, so an admin gives other roles under Settings > Users.

Removing someone from the groups stops the first gate at their next Authentik check, within about an hour. API keys work only inside the cluster, because forward auth stops them at Traefik.

Authentik is the only way in through Traefik. The home page sends visitors without a session straight to the OpenID login, and Traefik answers SnapOtter's password login with 403. After a logout, or if the OpenID login fails, SnapOtter's login page still shows the password fields, but they do not work.

The local user `admin` is the way in when Authentik is down: run `kubectl -n snapotter port-forward svc/snapotter 1349` and open http://localhost:1349. Its random password is `DEFAULT_PASSWORD` in `secrets.enc.yaml`, which is only read on the first boot.

The OIDC client id and secret exist in `secrets.enc.yaml` and in `2-k3s/07.authentik-deployment/authentik-iac-blueprint.enc.yaml`. Change them in both in the same commit.

## Data

- Users, settings, pipelines and job history are in database `snapotter` on `postgres-cluster`. Upstream documents Postgres 17; 2.4.0 was tested on 18 before the deploy. The role owns its database and nothing else, so SnapOtter runs in its single-role mode.
- Files that users save are on PVC `snapotter-data`, up to 20 GB per user, backed up nightly without `/ai`, `/logs` and `/.home`. The volume is 500 GB on TrueNAS pool `pithari` and takes space only as files are saved. It can grow but not shrink. The backup job stops after 30 minutes, so after hundreds of GB of new files it needs a few nights to catch up; `VolumeBackupOverdue` tells.
- Uploads and results that nobody saves are in an emptyDir and go away with the pod.
- The job queue is a Valkey sidecar without storage. A restart drops queued jobs.

## Uploads over 100 MB

From the internet, traffic goes through Cloudflare, which refuses request bodies over 100 MB. At home, Pi-hole sends the name straight to Traefik and there is no such limit.

## AI tools

They run on the CPU (`SNAPOTTER_GPU=0`), because the GPU is full with llama-server, Immich and Jellyfin. The larger packs are not installed. An admin can add them under Settings > AI Features; all of them need about 30 GB. SnapOtter runs its own models and cannot use llama-server.

## Network

The pod reaches DNS, Postgres, Traefik (for Authentik) and public HTTP and HTTPS. LAN and cluster addresses are closed, so URL import cannot read them. Analytics and crash reports are off.

## Updates

Renovate merges updates by itself, majors too. A release whose notes flag a breaking change waits for review. An update migrates the database one way: to roll back, restore database `snapotter` from the daily `postgres-cluster` backup together with the older image; changes since that backup are lost.
