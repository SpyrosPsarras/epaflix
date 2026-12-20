# whisper-asr

A CPU-only [whisper-asr-webservice](https://github.com/ahmetoner/whisper-asr-webservice) for HolyArrs' **Whisper Subtitles** plugin ([mandopatriot/whisper-subtitles](https://github.com/mandopatriot/whisper-subtitles)). It writes a subtitle in the audio's own language when no site has one (HolyArrs issue #327). A person's subtitle replaces it later.

- Engine `faster_whisper`, model `small`, int8, 4 CPU threads, no GPU. In a CPU test on 2026-12-19, `small` matched `medium` and `large-v3-turbo` on error rate and timing at a third of the CPU: about 8 minutes per 24-minute episode. The model unloads after 10 idle minutes and downloads again from Hugging Face after a pod restart, into an `emptyDir`. Nothing here needs a backup.
- The plugin reads the video from HolyArrs' own media mount and uploads 90-second audio pieces to `POST /asr`, so this pod mounts no media.
- Only HolyArrs pods reach it, on Service port 9000. The Service sends it through the gpu-arbiter sidecar (port 9001, see `31.nvidia-device-plugin/README.md`), so transcription waits while higher-weight GPU work is active. There is no Ingress.
- It runs on worker 61 or 63, preferring 63, never on 62, which has the least memory headroom.

## Plugin settings

Add-ons → Whisper Subtitles, with HolyArrs 1.4 or later:

- **Whisper server address** `http://whisper-asr.servarr.svc.cluster.local:9000`, and the same name and port under **Also allow your own server**.
- **Write subtitles from the audio** on. The plugin writes a subtitle only in a language spoken in one of the video's audio tracks, and never translates.
- **Line up saved subtitles** on with **Check only** on, so sync only reports what it would change. Letting it re-time subtitles needs the owner's decision.
- All three score thresholds (shows, movies, movies scored before 1.4) at 0, so sync checks only the titles in **Check these titles** and leaves the server to the backlog.
- **Sync jobs at once** 1. Turn down, refresh and recheck off.
- Folders read-only: `/media/movies`, `/media/tvshows`, `/media/animes`.

Subtitle sites → add one of kind **Plugin** at `plugin://whisper-subtitles`, with the lowest priority. HolyArrs marks its files machine-made (**Written from the audio**), uses one only when no subtitle made by a person passes, and replaces it when a person's subtitle turns up. The site's **Downloads per day** caps how many it writes.

Greek-audio titles have title wishes without `el`, so Whisper never writes Greek. A new Greek title needs the same title wish before its first search.

To stop transcribing, turn the Plugin subtitle site off. To remove it all, remove the plugin under Add-ons, then this directory.
