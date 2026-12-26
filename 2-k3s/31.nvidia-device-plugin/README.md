# nvidia-device-plugin and GPU priority

One RTX 2070 SUPER (8 GiB) on k3s-worker-64. The device plugin shares it by time-slicing in 5 slots (`values.yaml`): Jellyfin, Strata (`ai/llama-server`), Immich ML, the GPU exporter and Whisper. Slots split GPU time, not memory.

## GPU priority (gpu-arbiter)

`gpu-arbiter` (private Forgejo repository `homelab/gpu-arbiter`) makes GPU work of a lower weight wait while work of a higher weight is active. The weights live in the ConfigMap `gpu-arbiter` in `gpu-arbiter.yaml`; a change applies within a minute, without restarts.

| App | Weight | How it is seen | Hold after last use | Max wait |
|---|---:|---|---:|---:|
| Jellyfin | 1 | watcher `servarr/gpu-arbiter-jellyfin` reads `/Sessions` every 10 s; a video transcode counts | 60 s | never waits |
| Immich ML | 2 | sidecar in front of `/predict` (port 3004) | 330 s | 30 s |
| Strata | 3 | sidecar in front of the completion paths (port 8081) | 330 s | 240 s, so paperless-ngx's 300 s AI timeout still covers the load after it |
| Whisper | 4 | sidecar in front of `/asr` and `/detect-language` (port 9001) | 90 s | none |

A request already running is never stopped, except a Strata answer that blocks Immich ML or Jellyfin past its unload wait: then Strata's pod is killed (see Memory). Jellyfin itself is unchanged. Its scheduled tasks (trickplay, chapter images) are not sessions, so the watcher does not see them.

See who holds the GPU: `kubectl -n gpu-arbiter get lease`. Every wait is one JSON log line from the `gpu-arbiter` container: `waiting` with the busy apps, then `going ahead` with the seconds waited.

### Memory

Measured on 2026-12-20: Strata 6,634 MiB loaded alone, Immich ML 2,942 MiB with all its models (CLIP, faces, OCR) under 8 parallel requests, Whisper `small` up to 916 MiB, Jellyfin not seen transcoding (about 300 MiB assumed for an NVENC context). Strata and Immich together do not fit in 8 GiB.

No app keeps memory free for another for good. Instead the arbiter makes room by weight:

- Immich ML (`need_mib` 2,942) and Jellyfin (300) read the card's free VRAM when they start work from cold. If it is short, they unload lower-weight apps, lowest weight first, until enough is free or 30 s have passed, then go ahead either way.
- Strata unloads through its own `POST /unload?wait=10`: it waits up to 10 s for a running or queued answer, then frees the GPU. Its next request loads Strata again (about 55 s from cold). Strata keeps its usual 1 GiB reserve (`vram-reserve-mib=1024`), counting every process on the card.
- **Hard kill.** If Strata answers 409 (an answer still running) or its memory doesn't come back within 5 s, the arbiter deletes the pods labelled `app=llama-server` in `ai`, with a 5 s grace period, and waits up to 10 s for the memory. The running answer fails, and its client has to retry. It is logged as `killed` and counted as `result="killed"`. For this, the Role `ai/gpu-arbiter-kill` lets Immich ML's and servarr's arbiter service accounts get, list and **delete any pod in `ai`**: Kubernetes can't narrow it to one label. The arbiter itself only ever deletes pods whose labels match `app=llama-server`.
- A killed Strata starts again and loads its model at once, because it serves pictures (`VISION=cpu`) and Strata's lazy start is text-only. It sizes its expert cache from the VRAM free at that moment, keeping its 1 GiB reserve, so it fits around Immich instead of crowding it out. It idle-unloads after 5 minutes.
- Whisper has no unload call. On the GPU it frees its VRAM after each request (`MODEL_UNLOAD_AFTER_REQUEST`), so it holds memory only while one 90-second piece runs.
- Immich is never unloaded by Jellyfin: 300 MiB fits beside it.
- Hold times follow each app's idle unload, so lower-weight work loads only after higher-weight apps have freed their memory.

Every eviction logs `evicting` and `evicted` (victim, free MiB before and after) and counts in `gpu_arbiter_evictions_total{by,victim,result}`, scraped by the PodMonitor `gpu-arbiter/gpu-arbiter` with the wait counters. These are first values. Tune them after a full day of per-process samples.

### Failure behaviour

- API unreachable: requests go ahead (fail open) and the sidecar logs it.
- Jellyfin check failing: the watcher holds Jellyfin's Lease (fail closed), so lower-weight work waits.
- Sidecar down: its app is unreachable through its Service until the pod restarts. The app's own probes still pass.

### Rollback

Set `targetPort: http` again on the Services `ai/llama-server`, `servarr/whisper-asr` and Immich ML (`39.immich/values.yaml`). For whisper-asr also allow port 9000 again in its NetworkPolicy. Traffic then skips the sidecars. Remove the sidecars and this directory's `gpu-arbiter.yaml` afterwards if wanted.
