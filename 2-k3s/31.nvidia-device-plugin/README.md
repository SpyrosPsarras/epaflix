# nvidia-device-plugin and GPU priority

One RTX 2070 SUPER (8 GiB) on k3s-worker-64. The device plugin shares it by time-slicing in 5 slots (`values.yaml`): Jellyfin, Strata (`ai/llama-server`), Immich ML, the GPU exporter and Whisper. Slots split GPU time, not memory.

## GPU priority (gpu-arbiter)

`images/gpu-arbiter` makes GPU work of a lower weight wait while work of a higher weight is active. The weights live in the ConfigMap `gpu-arbiter` in `gpu-arbiter.yaml`; a change applies within a minute, without restarts.

| App | Weight | How it is seen | Hold after last use | Max wait |
|---|---:|---|---:|---:|
| Jellyfin | 1 | watcher `servarr/gpu-arbiter-jellyfin` reads `/Sessions` every 10 s; a video transcode counts | 60 s | never waits |
| Immich ML | 2 | sidecar in front of `/predict` (port 3004) | 330 s | 30 s |
| Strata | 3 | sidecar in front of the completion paths (port 8081) | 330 s | 300 s |
| Whisper | 4 | sidecar in front of `/asr` and `/detect-language` (port 9001) | 90 s | none |

A request already running is never stopped. Jellyfin itself is unchanged. Its scheduled tasks (trickplay, chapter images) are not sessions, so the watcher does not see them.

See who holds the GPU: `kubectl -n gpu-arbiter get lease`. Every wait is one JSON log line from the `gpu-arbiter` container: `waiting` with the busy apps, then `going ahead` with the seconds waited.

### Memory

Measured on 2026-12-20: Strata 6,634 MiB loaded alone, Immich ML 2,942 MiB with all its models (CLIP, faces, OCR) under 8 parallel requests, Whisper `small` up to 916 MiB, Jellyfin not seen transcoding (about 300 MiB assumed for an NVENC context). Strata and Immich together do not fit in 8 GiB.

- Strata keeps 3.5 GiB free (`vram-reserve-mib=3584` in `32.ai/llama-server.yaml`), counting every process on the card, so Immich (which never waits for Strata) can still load. Strata then loads at about 4.2 GiB.
- Hold times follow each app's idle unload, so Whisper loads only after Strata and Immich have freed their memory.

These are first values. Tune them after a full day of per-process samples.

### Failure behaviour

- API unreachable: requests go ahead (fail open) and the sidecar logs it.
- Jellyfin check failing: the watcher holds Jellyfin's Lease (fail closed), so lower-weight work waits.
- Sidecar down: its app is unreachable through its Service until the pod restarts. The app's own probes still pass.

### Rollback

Set `targetPort: http` again on the Services `ai/llama-server`, `servarr/whisper-asr` and Immich ML (`39.immich/values.yaml`). For whisper-asr also allow port 9000 again in its NetworkPolicy. Traffic then skips the sidecars. Remove the sidecars and this directory's `gpu-arbiter.yaml` afterwards if wanted.
