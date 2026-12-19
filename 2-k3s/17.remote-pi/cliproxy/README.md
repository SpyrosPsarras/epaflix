# CLIProxyAPI

Git owns the deployment only: the image, plugin binaries, env, mounts and secrets.
The proxy config and credentials live in the `cliproxy` Postgres database. Change
them in the management panel. To restore them, recover the CNPG cluster to a point
in time.

The pod and heartbeat scripts run from the private code image `homelab/proxy-runtime` (`image/cliproxy` on Forgejo), pinned by digest in `../kustomization.yaml`; `files/` here is only the rollback copy. To change a script, open a pull request there: agents push the branch and call the Forgejo API with the vault item `git.epaflix.com` through `vault run`, merging releases the image, then pin the new digest here and mirror the file into `files/`.

On a fresh database without a backup, set `plugins.enabled: true` in the panel.
The default is `false`, which loads no plugins.

Plugins come from the `fetch-*` initContainers in `deployment.yaml`, because the
plugins volume is an emptyDir and a plugin installed from the store is gone after
a restart. Each plugin's settings live in `plugins.configs.<id>` in the panel.

Set `server.max-request-body-bytes` to `33554432` (32 MiB) in the panel. The default
`0` is unlimited. Plugin hooks that read the request body get their own copy before
a plugin can refuse it, so one oversized request could run the pod out of memory.
Upstream pi-bridge asks for a nonzero limit before it is loaded. Requests above the
limit get HTTP 413; base64 and JSON leave room for about 24 MiB of inline media.

Stay on v8.0.x until Copilot is migrated. v8.1.0 added a built-in Copilot provider,
and the host then skips the `cliproxyapi-copilot` plugin's executor for `copilot`.
The plugin's credentials store `github_access_token`, which the built-in executor
does not read, so Copilot requests fail after the bump until the accounts are
signed in again through the built-in provider.

## Team Routing

The `team-routing` scheduler plugin answers 429 with `Retry-After` instead of
sending a request when its cached quota reading shows the account's plan quota
spent. For Claude it also stops an account after Anthropic marks a reply as paid
extra usage, until a new 5-hour window starts. Pi waits and retries
(`retry.provider` in `2-k3s/13.t3code/env/files/pi-setup.py`).

In best-effort mode this cuts extra usage but does not stop all of it. Requests
sent at the same moment, or before the next quota reading (every 5 minutes), can
still be billed. Codex has no paid-reply block, only the quota reading.

Panel settings, with kpatdev-quota-router switched off because both plugins pick
accounts:

```yaml
plugins:
  configs:
    kpatdev-quota-router:
      enabled: false
    team-routing:
      enabled: true
      state_dir: /CLIProxyAPI/plugins/team-routing-data
```

Its policy lives in `team-routing.json` in that folder. Set it in the plugin's
dashboard (PLUGINS > Team Routing):

- Turn off `require_extra_usage_disabled`. The default blocks every account whose
  organization has extra usage switched on.
- Keep `record_routing_events` off. Its journals grow to 8 MiB each, and the `ha`
  sidecar copies changed files to Postgres every 5 seconds.

A pod whose download failed starts without the plugin, and extra usage is billed
again. After a rollout, check that the active pod loaded it:

```sh
kubectl -n remote-pi logs -l app.kubernetes.io/name=cliproxy,cliproxy-role=active \
  -c cliproxy --tail=-1 | grep 'plugin registered plugin_id=team-routing'
```

## Failover

Two pods run on different nodes, and on different Proxmox hosts
(`topology.kubernetes.io/zone`) when both takaros and evanthoulaki are up. Only the pod that holds Lease `cliproxy-leader`
runs CLIProxyAPI. The other has its plugins downloaded and waits. Two running
copies would spend the same OAuth refresh tokens, and CLIProxyAPI reads Postgres
only at startup (upstream issues #2054 and #7803), so they never run together.

- The `ha` sidecar (`files/ha.py`) renews the lease every 2 seconds. If it cannot
  renew for 10 seconds it removes `/ha/ready`, and `files/cliproxy-run.sh` stops
  CLIProxyAPI within 4 seconds. A standby takes the lease once it has seen the
  lease unchanged for 20 seconds, then removes the active label from the old pod.
- Service `cliproxy` selects `cliproxy-role=active`. The lease holder adds that
  label once port 8317 answers.
- Plugin state in `plugins/kpatdev-quota-router-data`, `plugins/pi-bridge-data`
  and `plugins/team-routing-data` is copied to table `cliproxy_plugin_state` in
  the `cliproxy` database every 5 seconds and on shutdown. The new holder restores it before CLIProxyAPI starts.
- Measured in a scratch namespace on 2026-12-04: deleting the active pod left the
  Service without a backend for about 7 seconds. Cutting the active pod off the
  network took about 25 seconds and lost the last 4 seconds of token counts.
- `CLIProxyNoActivePod` fires when the Service has no ready backend for 2 minutes.

```sh
kubectl -n remote-pi get lease cliproxy-leader
kubectl -n remote-pi get pods -l app.kubernetes.io/name=cliproxy -L cliproxy-role
```
