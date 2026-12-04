# CLIProxyAPI

Git owns the deployment only: the image, plugin binaries, env, mounts and secrets.
The proxy config and credentials live in the `cliproxy` Postgres database. Change
them in the management panel. To restore them, recover the CNPG cluster to a point
in time.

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
- Plugin state in `plugins/kpatdev-quota-router-data` and `plugins/pi-bridge-data`
  is copied to table `cliproxy_plugin_state` in the `cliproxy` database every
  5 seconds and on shutdown. The new holder restores it before CLIProxyAPI starts.
- Measured in a scratch namespace on 2026-12-04: deleting the active pod left the
  Service without a backend for about 7 seconds. Cutting the active pod off the
  network took about 25 seconds and lost the last 4 seconds of token counts.
- `CLIProxyNoActivePod` fires when the Service has no ready backend for 2 minutes.

```sh
kubectl -n remote-pi get lease cliproxy-leader
kubectl -n remote-pi get pods -l app.kubernetes.io/name=cliproxy -L cliproxy-role
```
