# gpu-arbiter

GPU priority by weight on the one shared GPU (k3s-worker-64, 8 GiB, time-sliced). Work of a lower weight waits while work of a higher weight is active. A lower number is a higher weight, and an app never waits for one with a lower weight.

Each app holds a Kubernetes Lease named `gpu-<app>` while it uses the GPU, and for `hold_seconds` after its last use. `kubectl -n <lease namespace> get lease` shows who holds one.

## Modes

- `gpu-arbiter proxy`: a sidecar in front of an app. A request to one of the app's GPU `paths` first waits until no higher-weight Lease is fresh, then goes through, and the app's Lease is renewed when it starts, every 10 s while it runs, and when it ends. Other paths, such as health checks, go straight through. A request already running is never stopped or paused. Responses stream through as they come.
- `gpu-arbiter jellyfin`: a small watcher. Every 10 s it reads Jellyfin's `/Sessions` and renews Jellyfin's Lease while a session transcodes video (`TranscodingInfo.IsVideoDirect` false with a `VideoCodec`). Direct play, audio-only transmux and music use no GPU. Jellyfin itself is unchanged and never waits.

## Failure behaviour

- Leases unreadable (API down, no permission, no token): the proxy lets the request through and logs `leases unreadable, going ahead`. The GPU is then shared as without the arbiter.
- Jellyfin check failed: the watcher holds Jellyfin's Lease and logs `jellyfin check failed, holding the lease`, so lower-weight work waits rather than slowing a film.
- `max_wait_seconds` above 0 caps the wait. After it the request goes through and logs `max wait reached, going ahead`.

Every decision is one JSON log line with the app name: `waiting` with the busy apps, `going ahead` with the seconds waited.

## Config

One ConfigMap, `gpu-arbiter` with the key `apps.json`, in the lease namespace. Every sidecar reads it through the API at start and then every minute, so a change in git applies within a minute, without restarts. An unreadable config keeps the last one. Before the first read, or for an app missing from it, nothing waits.

```json
{
  "jellyfin": {"weight": 1, "hold_seconds": 60},
  "immich":   {"weight": 2, "hold_seconds": 300, "max_wait_seconds": 30, "paths": ["/predict"]},
  "strata":   {"weight": 3, "hold_seconds": 330, "paths": ["/v1/chat/completions"]},
  "whisper":  {"weight": 4, "hold_seconds": 60, "paths": ["/asr", "/detect-language"]}
}
```

Set `hold_seconds` to the time the app keeps its model in GPU memory after its last request, so lower-weight work loads only once that memory is free.

Environment: `APP` (this app's name in the config), `LEASE_NAMESPACE` (default `gpu-arbiter`), `HOSTNAME` (the Lease holder). Proxy mode also uses `LISTEN` (default `:8080`) and `UPSTREAM` (such as `http://127.0.0.1:9000`). Jellyfin mode uses `JELLYFIN_URL` and `JELLYFIN_API_KEY`.

The service account needs `get`, `list`, `create` and `update` on `leases`, and `get` on the ConfigMap `gpu-arbiter`, in the lease namespace.

## Build

`Dockerfile` runs `go vet` and the unit tests, then builds a static binary into a distroless non-root image. `build-gpu-arbiter.yml` checks that the image starts, then publishes `ghcr.io/spyrospsarras/gpu-arbiter:<commit>` and `:latest` from main.
