# GPU apps on k3s

Jellyfin belongs to the `servarr` Argo application. llama-server and Open WebUI belong to the `ai` application in this directory. Open WebUI's Valkey container runs in the same pod. Jellyfin and llama-server run on the GPU node `k3s-worker-64`; Open WebUI needs no GPU and runs on the general workers.

## Storage and scheduling

Jellyfin's `/config` and Open WebUI's data were copied from TrueNAS once on 2026-11-03. Size, file count and owners matched the source:

| App | Node directory | Container directory |
| --- | --- | --- |
| Jellyfin | `/srv/jellyfin/config` | `/config` |
| Jellyfin | `/srv/llama-models/jellyfin` (SSD) | `/cache`, `/cache/transcodes`, `/config/transcodes` |
| Open WebUI | none: `truenas-iscsi` volume `open-webui-data-pithari` | `/app/backend/data` |
| llama-server | `/srv/llama-models` (see below) | `/models`, `/data` |

## Local model

llama-server runs [Strata](https://github.com/Niko1221/Strata) (`ghcr.io/niko1221/strata`, the `cuda13` image) with ISTA-DASLab's `Qwen4-35B-A3B-GSQ-RCO-IQ3_S` GGUF and the Q8_0 n-gram table that Strata pins for that build. Strata keeps the most-used experts on the 8 GiB card, the other experts in pinned RAM where the CPU computes them, and reads the n-gram table from disk. It answers to `qwen4-35b-a3b` (`aliases` in `files/run-defaults.json`, generated into the `llama-server-run-defaults` ConfigMap; a change restarts llama-server). Strata also answers requests for any other model name. `API_KEY=none` serves without a key on purpose, as llama-server did before. Without a key Strata answers only to Host names it knows, so `STRATA_ALLOWED_HOSTS` lists the Service names; a client that reaches it under another name gets HTTP 403.

Settings come from a scratch test on 2026-12-10 (Strata 0.2.29, engine 0.1.77) with this exact pod spec: 51 to 64 tokens per second on short answers, 1,373 tokens per second reading a 91K-token prompt with one fact in the middle (answered correctly), and 52 tokens per second generating at that length. About 2,100 of the 10,240 experts fit on the card. The pod pins about 16 GiB that the node cannot reclaim, so its request equals its limit.

It reads photos since 2026-12-12 (`VISION=cpu`): the picture reader `mmproj-BF16.gguf` (Unsloth, the file Strata pins for GGUF builds) sits in `/srv/llama-models/qwen4` and runs on the CPU. In a scratch test with this spec it added about 1.1 GiB that cannot be reclaimed (17.1 GiB in total, so the limit is 20 GiB) and answered a 1024x768 image in 10 s the first time, about 1 s from cache. Photos reach it through CLIProxy's `local-qwen4-35b-a3b` as well, and T3 Code accepts pasted photos because `pi-setup.py` maps that name to models.dev's Qwen4-35B-A3B entry, which lists image input. When Jellyfin and Immich ML peak together the node can run out of memory and evict one of them; the owner accepted that risk.

The context is 204,800 tokens (`CONTEXT`) since a scratch test on 2026-12-24 with this pod spec (Strata 0.2.41, engine 0.1.93). Strata keeps 16,384 tokens of the context cache on the card and all of it in pinned RAM, so RAM sets the limit, not the card. A 202,794-token prompt was read in 107 s (1,894 tokens per second) with three hidden facts answered correctly. The pod then held 18.8 GiB that cannot be reclaimed and the node had 1.8 GiB free, with Immich ML and Jellyfin idle. If both peak while the model is loaded, the node can run out of memory; the owner accepted that risk. 131,072 leaves about 0.8 GiB more. `LOCAL_MODEL_CONTEXT_WINDOW` in `2-k3s/13.t3code/env/files/pi-setup.py` must match `CONTEXT`.

After 5 idle minutes (`idle-unload=300`) Strata unloads the model and frees the GPU for Immich ML and Jellyfin. The first answer after that takes about 1 minute (55 to 86 seconds in tests), because the experts are read and pinned again. Health probes do not wake it. `vram-reserve-mib=1024` leaves 1 GiB of the card to the other apps while the model is loaded. A restart is Ready in about 2 minutes. The first start after a new Strata release or new model files takes longer, because Strata hashes both files and prepares its engine files in `/data`; the startup probe allows 15 minutes.

Renovate proposes new `ghcr.io/niko1221/strata` tags with the same `-cuda13` suffix and waits for a review. GitHub runners have no GPU, so the first real test is the startup probe: it asks for 17 plus 25 and needs `42`. A release that fails it never becomes ready, and `LlamaServerDown` posts to Discord after 15 minutes. To roll back, revert the Renovate PR.

The model files do not ship in Git. They live on a separate 223 GB disk of VM 1064 on shypowder's `local-ssd` (`scsi1`, `backup=0`, see `1-proxmox/shypowder/README.md`), which also holds Jellyfin's cache in its `jellyfin` folder, mounted at `/srv/llama-models` on `k3s-worker-64`. Every file there can be downloaded again. On an empty disk, as the `ubuntu` user (UID 1000):

```sh
install -d /srv/llama-models/qwen4 /srv/llama-models/strata-data/config/strata /srv/llama-models/strata-marks
cd /srv/llama-models/qwen4
curl -fL -O https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF/resolve/5ad37d0645bfce69cab202c1077fad1243e25bed/Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00001-of-00002.gguf
curl -fL -O https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF/resolve/5ad37d0645bfce69cab202c1077fad1243e25bed/ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf
curl -fL -O https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/85a51187d937d87d799be9a10fa30732ee31432c/mmproj-BF16.gguf
sha256sum -c <<'SUMS'
4177fa7433d4f4d98a079d2520ae85316151ed883b2a2f2fd1ab05d18c2d73c6  Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00001-of-00002.gguf
537fac733dd303202d4d13e517fd27eb0726b4e6452a45ae6540fa5db067ba0e  Qwen4-35B-A3B-ngram-Q8_0.gguf
db3ccef727493272bd338ca87a3e186caaf5fe442118de1c561f7e07ac15a70e  mmproj-BF16.gguf
SUMS
```

| Path under `/srv/llama-models` | Container path | Holds |
| --- | --- | --- |
| `qwen4` | `/models` (read-only) | the two model files and the picture reader |
| `strata-data` | `/data` | Strata's prepared engine files, presets and logs |
| `strata-marks` | `/opt/strata/terminal/marks` | finish marks, so the model files are hashed once |

k3s-agent on `k3s-worker-64` runs with `LimitMEMLOCK=infinity` (`/etc/systemd/system/k3s-agent.service.d/memlock.conf`), so Strata can pin its experts.

### Rollback to Bonsai

Revert the switch PR. The previous setup, PrismML's Ternary Bonsai 2.5 27B `PTQ1_0-mtp` file on the `llama-prism` image, still sits in `/srv/llama-server` on the HDD with its PV `llama-server-data`. It needed an 8 GiB memory limit and woke in 4 to 11 seconds.

## Placement

Static local PVs retain this data and pin Jellyfin and llama-server to `k3s-worker-64`. They cannot fail over to another node. The `gpu-local` no-provisioner StorageClass is owned by servarr's `jellyfin/storage.yaml`. No app uses dynamic local-path provisioning. Local PV capacity is a binding declaration, not a disk quota.

Jellyfin mounts `servarr-media` subdirectories for `/movies`, `/tvshows`, and `/animes`. Cache and transcodes use the `jellyfin-fast` claim, the `jellyfin` folder on the SSD at `/srv/llama-models`, which Strata's files share. Valkey's `/data` is also `emptyDir`; its cache and sessions do not survive pod replacement.

Jellyfin and llama-server each request one NVIDIA time-sliced GPU allocation and require the `nvidia` RuntimeClass. Merge and deploy the separate GPU-node/device-plugin change first. It also makes Alloy and node-exporter tolerate the GPU taint and moves GPU monitoring off TrueNAS. Open WebUI requests no GPU and disables its image's embedded Ollama process.

Memory limits on `k3s-worker-64` total 24 GiB on a 24 GiB node: Jellyfin 4 GiB and llama-server 20 GiB (equal to its request). CPU limits are 4 for llama-server.

Open WebUI keeps its SQLite database, uploads and vector index on `open-webui-data-pithari` (`truenas-iscsi`), so it can run on any general worker. Its Valkey container keeps no data. The volume has a nightly `stop` backup at 03:16 UTC (`2-k3s/_volume-backup`): it scales Open WebUI to 0 for the copy and back, which is why `app-ai.yaml` ignores the Deployment's replicas. The data moved off `/srv/open-webui` on `k3s-worker-64` on 2026-12-11. The old `gpu-local` PV `open-webui-data-pv` and claim `open-webui-data` stay as the rollback copy until a later cleanup.

## Endpoints and cutover checks

Jellyfin keeps `https://jellyfin.epaflix.com` and its existing Traefik middlewares. The canonical cluster endpoint is `http://jellyfin.servarr.svc.cluster.local:8096`. Argo prunes the old `jellyfin-truenas` Service and EndpointSlice.

llama-server is cluster-only at `http://llama-server.ai.svc.cluster.local:8080/v1`, an OpenAI-compatible API without a key. Clients ask for `qwen4-35b-a3b`. Paperless-gpt calls it directly. CLIProxy's `ollama` provider, set in its management panel, points at it and offers the model as `local-qwen4-35b-a3b` ("Qwen4 35B-A3B (local, Strata)"). No unauthenticated LAN endpoint is added.

Open WebUI uses Traefik's LAN-only `internal` entry point at `https://open-webui.epaflix.com`, with its own login. Pi-hole resolves the hostname to `192.168.10.102`. It replaces the old TrueNAS `:31028` endpoint. Its env files are stored as two SOPS-encrypted Secrets and loaded through ksops. Deployment env entries select llama-server and loopback Valkey without changing the encrypted source values. Valkey authentication uses the password from its Secret.

Jellysweep and Seerr's encrypted seeds now use the canonical Jellyfin Service. Jellysweep reads its seed on startup; Seerr seeds only when its config file is absent.

Three apps keep the old address in their own data. Change each one once, by hand, at cutover, after a backup of the file or row:

| App | Stored setting | New value |
| --- | --- | --- |
| Seerr | `jellyfin.ip` and `jellyfin.port` in `/app/config/settings.json` | `jellyfin.servarr.svc.cluster.local`, `8096` |
| Streamystats | `servers.url` in its database | `http://jellyfin.servarr.svc.cluster.local:8096` |
| Open WebUI | `ollama.enable`, `openai.enable`, `openai.api_base_urls` and `ui.default_models` in the `config` table of `webui.db` | `false`, `true`, `["http://llama-server.ai.svc.cluster.local:8080/v1"]`, `"qwen4-35b-a3b"` |

Open WebUI's stored settings override its environment, so the Deployment env alone does not move it.
