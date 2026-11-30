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
