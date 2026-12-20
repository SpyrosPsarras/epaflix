# gpu-arbiter

GPU priority by weight on the one shared GPU (k3s-worker-64, 8 GiB, time-sliced). Work of a lower weight waits while work of a higher weight is active. A lower number is a higher weight, and an app never waits for one with a lower weight.

Each app holds a Kubernetes Lease named `gpu-<app>` while it uses the GPU, and for `hold_seconds` after its last use. `kubectl -n <lease namespace> get lease` shows who holds one.

## Modes

- `gpu-arbiter proxy`: a sidecar in front of an app. A request to one of the app's GPU `paths` first waits until no higher-weight Lease is fresh, then goes through, and the app's Lease is renewed when it starts, every 10 s while it runs, and when it ends. Other paths, such as health checks, go straight through. A request already running is never stopped or paused. Responses stream through as they come.
- `gpu-arbiter jellyfin`: a small watcher. Every 10 s it reads Jellyfin's `/Sessions` and renews Jellyfin's Lease while a session transcodes video (`TranscodingInfo.IsVideoDirect` false with a `VideoCodec`). Direct play, audio-only transmux and music use no GPU. Jellyfin itself is unchanged and never waits.

## Making room by weight

Waiting is not enough when a higher-weight app needs memory that a lower-weight one holds. When an app with a `need_mib` starts work while its own Lease is stale (so its models are unloaded), it reads the card's free VRAM. If less than `need_mib` is free, it asks lower-weight apps that have an `unload_url` to unload (fresh Lease or not: a startup probe can load a model outside the arbiter), lowest weight first. After each unload it gives the freed memory up to 5 s to show, then moves to the next app if still short. Waiting and making room share one budget: what `max_wait_seconds` left (30 s without one), reading VRAM included. Then it goes ahead either way. The proxy does this before the request; the Jellyfin watcher when a transcode starts, after renewing Jellyfin's Lease.

Free VRAM comes from `nvidia_gpu_exporter`, which runs `nvidia-smi` on every scrape (`GPU_METRICS_URL`). An unload is a JSON `POST` to the app's `unload_url`, such as Strata's `POST /unload?wait=20`, which waits up to 20 s for a running answer and then frees the GPU; its next request loads the model again.

If an app is still short after its unload (an answer kept it busy past the unload's wait, so it answered 409, or the memory didn't come back), and the app has a `kill_selector`, the arbiter deletes the pods in `kill_namespace` whose labels match it, with a 5 s grace period, and waits up to 10 s for the memory. The selector may only be `key=value` pairs, and a pod is deleted only if its own labels match every pair, whatever the API returned. A request running in the killed app fails; its client has to retry. The service account then needs `get`, `list` and `delete` on `pods` in that namespace, which Kubernetes cannot narrow to one label.

Each eviction logs `evicting` (victim, free and needed MiB) and `evicted` (result, free MiB before and after).

## Metrics

`METRICS_LISTEN` (default `:9102`) serves Prometheus counters:

- `gpu_arbiter_evictions_total{by,victim,result}`: `result` is `ok`, `error` (the unload failed, nothing killed) or `killed`
- `gpu_arbiter_waits_total{app,reason}`: requests that waited, by why they went ahead (`clear`, `max_wait`, `api_error`)
- `gpu_arbiter_wait_seconds_total{app}`

## Failure behaviour

- Leases unreadable (API down, no permission, no token): the proxy lets the request through and logs `leases unreadable, going ahead`. The GPU is then shared as without the arbiter.
- Jellyfin check failed: the watcher holds Jellyfin's Lease and logs `jellyfin check failed, holding the lease`, so lower-weight work waits rather than slowing a film.
- Free VRAM unreadable: no eviction; the request goes ahead and logs `free VRAM unreadable, going ahead`.
- `max_wait_seconds` above 0 caps the wait. After it the request goes through and logs `max wait reached, going ahead`.

Every decision is one JSON log line with the app name: `waiting` with the busy apps, `going ahead` with the seconds waited.

## Config

One ConfigMap, `gpu-arbiter` with the key `apps.json`, in the lease namespace. Every sidecar reads it through the API at start and then every minute, so a change in git applies within a minute, without restarts. An unreadable config keeps the last one. Before the first read, or for an app missing from it, nothing waits.

```json
{
  "jellyfin": {"weight": 1, "hold_seconds": 60},
  "immich":   {"weight": 2, "hold_seconds": 330, "max_wait_seconds": 30, "need_mib": 2942, "paths": ["/predict"]},
  "strata":   {"weight": 3, "hold_seconds": 330, "paths": ["/v1/chat/completions"],
               "unload_url": "http://llama-server.ai.svc.cluster.local:8080/unload?wait=20"},
  "whisper":  {"weight": 4, "hold_seconds": 60, "paths": ["/asr", "/detect-language"]}
}
```

Set `hold_seconds` to the time the app keeps its model in GPU memory after its last request, so lower-weight work loads only once that memory is free.

Environment: `APP` (this app's name in the config), `LEASE_NAMESPACE` (default `gpu-arbiter`), `HOSTNAME` (the Lease holder). Proxy mode also uses `LISTEN` (default `:8080`) and `UPSTREAM` (such as `http://127.0.0.1:9000`). Jellyfin mode uses `JELLYFIN_URL` and `JELLYFIN_API_KEY`. Both use `GPU_METRICS_URL` and `METRICS_LISTEN`.

The service account needs `get`, `list`, `create` and `update` on `leases`, and `get` on the ConfigMap `gpu-arbiter`, in the lease namespace.

## Build

`Dockerfile` runs `go vet` and the unit tests, then builds a static binary into a distroless non-root image. `build-gpu-arbiter.yml` checks that the image starts, then publishes `ghcr.io/spyrospsarras/gpu-arbiter:<commit>` and `:latest` from main.
