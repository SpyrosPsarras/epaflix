# whisper-asr

A GPU [whisper-asr-webservice](https://github.com/ahmetoner/whisper-asr-webservice) for HolyArrs' **Whisper Subtitles** plugin ([mandopatriot/whisper-subtitles](https://github.com/mandopatriot/whisper-subtitles)). It writes a subtitle in the audio's own language when no site has one (HolyArrs issue #327). A person's subtitle replaces it later.

- Engine `faster_whisper`, model `small`, float16 on the GPU (one time-slice on k3s-worker-64). In a CPU test on 2026-12-19, `small` matched `medium` and `large-v3-turbo` on error rate and timing at a third of the CPU. On the GPU on 2026-12-20 it ran about 11 times faster (1.85 s per audio minute against about 20 s) with the same error rate, and held up to 916 MiB of VRAM. The model unloads after every request (`MODEL_UNLOAD_AFTER_REQUEST`), so it holds VRAM only while one piece runs, and downloads again from Hugging Face after a pod restart, into an `emptyDir`. Nothing here needs a backup.
- The plugin reads the video from HolyArrs' own media mount and uploads 90-second audio pieces to `POST /asr`, so this pod mounts no media.
- Only HolyArrs pods reach it, on Service port 9000. The Service sends it through the gpu-arbiter sidecar (port 9001, see `31.nvidia-device-plugin/README.md`), so transcription waits while higher-weight GPU work is active. There is no Ingress.
- It waits behind Jellyfin, Immich ML and Strata by weight. It starts with uvicorn's lifespan off, so the model loads only on a request that came through the arbiter, never at start, and never while Strata holds its memory. `/health` therefore answers 503; the probes check the port. To go back to CPU, revert the commit that moved it to the GPU: the CPU image, `int8`, 4 CPU threads, 1 CPU / 2Gi requested, workers 61 or 63, never 62.

## Plugin settings

Add-ons → Whisper Subtitles, with HolyArrs 1.4 or later:

- **Whisper server address** `http://whisper-asr.servarr.svc.cluster.local:9000`, and the same name and port under **Also allow your own server**.
- **Write subtitles from the audio** on. The plugin writes a subtitle only in a language spoken in one of the video's audio tracks, and never translates.
- **Line up saved subtitles** on with **Check only** off, so sync re-times subtitles and keeps the original in holding. Re-timing has been on since 2026-12-20 by the owner's decision.
- All three score thresholds (shows, movies, movies scored before 1.4) at 0, so sync checks only the titles in **Check these titles** and leaves the server to the backlog.
- **Sync jobs at once** 1. Turn down, refresh and recheck off.
- Folders read-only: `/media/movies`, `/media/tvshows`, `/media/animes`.

Subtitle sites → add one of kind **Plugin** at `plugin://whisper-subtitles`, with the lowest priority. HolyArrs marks its files machine-made (**Written from the audio**), uses one only when no subtitle made by a person passes, and replaces it when a person's subtitle turns up. The site's **Downloads per day** caps how many it writes.

Greek-audio titles have title wishes without `el`, so Whisper never writes Greek. A new Greek title needs the same title wish before its first search.

To stop transcribing, turn the Plugin subtitle site off. To remove it all, remove the plugin under Add-ons, then this directory.
